"""Local live loop: one OpenAI-compatible model sees the screen and calls tools.

GPT-Live is a WebRTC voice model and the backend was a second OpenAI model. This
module replaces both with a single loop over ``/v1/chat/completions`` so the app
can run on Windows with free OmniRoute models and no OpenAI key.

The event protocol written to ``events.jsonl`` is the same one ``live.py`` and
the dashboard already use (``config``, ``session.started``, transcript deltas,
``prompt``, ``session.delegation.created``, ``tool_call``, ``tool``,
``response.completed``, ``agent_update``, ``stats``, ``stopped``), so the
existing terminal output, folding and dashboard panels keep working. Extra
events (``reply``, ``model_error``, ``audio_error``, ``stt_error``,
``control_ask``, ``control_error``) are additive.

In local mode one model handles vision, conversation and tools. The effective
model is the ``live_model`` from settings (falling back to ``backend_model``);
the config event records it as the backend model too. See ``docs/windows-and-free-models.md``.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import re
import shutil
import tempfile
import time
import wave
from dataclasses import dataclass, field
from pathlib import Path

import httpx
from PIL import Image

import local_speech
import settings as agent_settings
from agents import clip, load
from console import Console
from live import NOTE_RETURNS, NOTE_TOOL, prompt
from media import RATE

HERE = Path(__file__).resolve().parent
LOCAL_SYSTEM_PROMPT = (
    HERE.parents[1] / "prompt_engineering" / "live-agent" / "local-system-prompt.md"
)

MAX_TOOL_ROUNDS = int(os.environ.get("LOCAL_MAX_TOOL_ROUNDS", "6"))
MAX_TOKENS = int(os.environ.get("LOCAL_MAX_TOKENS", "1600"))
HISTORY_TURNS = 6
# The dashboard's quick buttons send these aliases through control.jsonl.
LOCAL_PROMPTS = {
    "/explain": "Explain what is on screen, what the person is doing, and what visible details support your explanation. Separate anything uncertain.",
    "/changes": "What changed since my previous question? Describe the sequence and point out anything unexpected.",
    "/next": "What is the next useful check based on this screen? Give one reason. Do not take any action.",
}
FRAME_SIZE = (1280, 720)
FRAME_QUALITY = 75
SPEAKERS = {
    "session.input_transcript.delta": "you",
    "session.output_transcript.delta": "gpt-live",
}


class ModelCallError(RuntimeError):
    """An OmniRoute or other OpenAI-compatible endpoint returned an error."""


def to_chat_tools(specs):
    """Convert Responses-API function specs (agents.tool) to Chat Completions tools."""
    out = []
    for spec in specs:
        if spec.get("type") == "function" and "function" in spec:
            out.append(spec)
            continue
        function = {
            "name": spec["name"],
            "description": spec.get("description") or "",
            "parameters": spec.get("parameters")
            or {"type": "object", "properties": {}, "additionalProperties": False},
        }
        out.append({"type": "function", "function": function})
    return out


def _extract_error(response: httpx.Response) -> str:
    try:
        body = response.json()
        error = body.get("error")
        if isinstance(error, dict):
            message = error.get("message") or error.get("code") or str(error)
            return clip(message, 400)
        if error:
            return clip(error, 400)
        return clip(body, 400)
    except ValueError:
        return clip(response.text, 400)


def _content_text(content) -> str:
    if isinstance(content, list):
        return "".join(
            str(part.get("text") or "")
            for part in content
            if isinstance(part, dict) and part.get("type") in (None, "text", "output_text")
        )
    if content is None:
        return ""
    return str(content)


class OmniRouteClient:
    """Minimal async client for an OpenAI-compatible ``/chat/completions`` endpoint.

    Keeps one pooled ``httpx.AsyncClient`` alive for the session (warm TCP
    keep-alive instead of a new connection per turn, like BUA Dive's warm
    provider sessions) and supports SSE streaming so replies can be shown and
    synthesized sentence by sentence before the model finishes.
    """

    def __init__(
        self,
        base_url: str | None = None,
        api_key: str | None = None,
        timeout=None,
        transport=None,
    ):
        self.base_url = (base_url or agent_settings.load_settings()["base_url"]).rstrip("/")
        self.api_key = api_key or agent_settings.api_key()
        self.timeout = float(timeout or os.environ.get("OMNIROUTE_TIMEOUT", "120"))
        self.transport = transport  # httpx transport hook for tests
        self._client = None

    def _http(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            options = {
                "timeout": httpx.Timeout(self.timeout, connect=10.0),
                "limits": httpx.Limits(
                    max_connections=8, max_keepalive_connections=4, keepalive_expiry=300.0
                ),
            }
            if self.transport is not None:
                options["transport"] = self.transport
            self._client = httpx.AsyncClient(**options)
        return self._client

    async def aclose(self) -> None:
        client, self._client = self._client, None
        if client is not None and not client.is_closed:
            await client.aclose()

    def _headers(self) -> dict:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

    def _body(self, messages, model, tools=None, max_tokens=None, stream=False) -> dict:
        body = {
            "model": model,
            "messages": messages,
            "max_tokens": int(max_tokens or MAX_TOKENS),
        }
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"
        if stream:
            body["stream"] = True
        effort = (os.environ.get("OMNIROUTE_REASONING_EFFORT") or "").strip()
        if effort:
            body["reasoning_effort"] = effort
        return body

    async def chat(self, messages, model, tools=None, max_tokens=None):
        body = self._body(messages, model, tools=tools, max_tokens=max_tokens)
        try:
            response = await self._http().post(
                f"{self.base_url}/chat/completions", headers=self._headers(), json=body
            )
        except httpx.HTTPError as exc:
            raise ModelCallError(f"OmniRoute request failed: {type(exc).__name__}: {exc}") from exc
        if response.status_code >= 400:
            raise ModelCallError(
                f"OmniRoute HTTP {response.status_code}: {_extract_error(response)}"
            )
        try:
            return response.json()
        except ValueError as exc:
            raise ModelCallError("OmniRoute returned a non-JSON response") from exc

    async def chat_stream(
        self,
        messages,
        model,
        tools=None,
        max_tokens=None,
        on_text=None,
        on_tool_calls=None,
    ):
        """Stream an OpenAI-compatible chat completion and return the final response dict.

        ``on_text(accumulated_text)`` fires on every content delta; tool-call
        deltas are accumulated into a normal ``message.tool_calls`` array. If
        the endpoint ignores ``stream`` and returns plain JSON, that response is
        returned directly.
        """
        body = self._body(messages, model, tools=tools, max_tokens=max_tokens, stream=True)
        headers = {**self._headers(), "Accept": "text/event-stream"}
        content_text = ""
        tool_slots: dict[int, dict] = {}
        finish_reason = None
        usage: dict = {}
        saw_tool_calls = False
        try:
            async with self._http().stream(
                "POST",
                f"{self.base_url}/chat/completions",
                headers=headers,
                json=body,
            ) as response:
                if response.status_code >= 400:
                    await response.aread()
                    raise ModelCallError(
                        f"OmniRoute HTTP {response.status_code}: {_extract_error(response)}"
                    )
                content_type = (response.headers.get("content-type") or "").lower()
                if "text/event-stream" not in content_type:
                    raw = await response.aread()
                    try:
                        data = json.loads(raw)
                    except ValueError as exc:
                        raise ModelCallError("OmniRoute returned a non-JSON response") from exc
                    choices = data.get("choices") or []
                    message = (choices[0].get("message") if choices else None) or {}
                    has_calls = bool(message.get("tool_calls"))
                    if has_calls and on_tool_calls:
                        on_tool_calls()
                    text = _content_text(message.get("content"))
                    if text and on_text and not has_calls:
                        on_text(text)
                    return data
                async for raw_line in response.aiter_lines():
                    line = raw_line.strip()
                    if not line or not line.startswith("data:"):
                        continue
                    payload = line[5:].strip()
                    if payload == "[DONE]":
                        break
                    try:
                        event = json.loads(payload)
                    except ValueError:
                        continue
                    if not isinstance(event, dict):
                        continue
                    if isinstance(event.get("usage"), dict):
                        usage = event["usage"]
                    choices = event.get("choices") or []
                    if not choices and isinstance(event.get("error"), dict):
                        raise ModelCallError(
                            "OmniRoute stream error: " + clip(str(event["error"]), 300)
                        )
                    for choice in choices:
                        if not isinstance(choice, dict):
                            continue
                        delta = choice.get("delta") or choice.get("message") or {}
                        if not isinstance(delta, dict):
                            delta = {}
                        piece = _content_text(delta.get("content"))
                        if piece:
                            content_text += piece
                            if on_text:
                                try:
                                    on_text(content_text)
                                except Exception:
                                    pass
                        for raw_call in delta.get("tool_calls") or []:
                            if not isinstance(raw_call, dict):
                                continue
                            if not saw_tool_calls:
                                saw_tool_calls = True
                                if on_tool_calls:
                                    try:
                                        on_tool_calls()
                                    except Exception:
                                        pass
                            try:
                                index = int(raw_call.get("index", 0))
                            except (TypeError, ValueError):
                                index = 0
                            slot = tool_slots.setdefault(
                                index, {"id": None, "name": "", "arguments": ""}
                            )
                            if raw_call.get("id"):
                                slot["id"] = str(raw_call["id"])
                            function = raw_call.get("function") or {}
                            name = function.get("name")
                            if name:
                                piece_name = str(name)
                                if not slot["name"]:
                                    slot["name"] = piece_name
                                elif piece_name != slot["name"] and not piece_name.startswith(
                                    slot["name"]
                                ):
                                    slot["name"] += piece_name
                            arguments = function.get("arguments")
                            if isinstance(arguments, str):
                                slot["arguments"] += arguments
                            elif arguments is not None:
                                slot["arguments"] += json.dumps(arguments)
                        if choice.get("finish_reason"):
                            finish_reason = choice.get("finish_reason")
        except ModelCallError:
            raise
        except httpx.HTTPError as exc:
            raise ModelCallError(f"OmniRoute request failed: {type(exc).__name__}: {exc}") from exc
        message = {"role": "assistant", "content": content_text}
        if tool_slots:
            message["tool_calls"] = [
                {
                    "id": slot["id"] or f"call_{index + 1}",
                    "type": "function",
                    "function": {
                        "name": slot["name"],
                        "arguments": slot["arguments"] or "{}",
                    },
                }
                for index, slot in sorted(tool_slots.items())
                if slot["name"]
            ]
        if not finish_reason:
            finish_reason = "tool_calls" if message.get("tool_calls") else "stop"
        return {
            "choices": [{"message": message, "finish_reason": finish_reason}],
            "usage": usage,
        }


def normalize_response(response: dict) -> tuple[str, list[dict], dict]:
    """Return ``(text, tool_calls, usage)`` from a Chat Completions response.

    Tool calls are ``{id, name, arguments}`` with ``arguments`` always a JSON string.
    Usage is normalized to the Responses-style token names the dashboard folds.
    """
    choices = response.get("choices") or []
    if not choices:
        raise ModelCallError("The model response contained no choices")
    message = choices[0].get("message") or {}
    content = message.get("content")
    if isinstance(content, list):
        text = "".join(
            str(part.get("text") or "")
            for part in content
            if isinstance(part, dict) and part.get("type") in (None, "text", "output_text")
        )
    elif content is None:
        text = ""
    else:
        text = str(content)
    calls = []
    for index, raw in enumerate(message.get("tool_calls") or []):
        if not isinstance(raw, dict):
            continue
        function = raw.get("function") or {}
        name = function.get("name") or raw.get("name")
        if not name:
            continue
        arguments = function.get("arguments")
        if isinstance(arguments, dict):
            arguments = json.dumps(arguments)
        elif not isinstance(arguments, str):
            arguments = json.dumps(arguments if arguments is not None else {})
        calls.append(
            {
                "id": raw.get("id") or f"call_{index + 1}",
                "name": str(name),
                "arguments": arguments,
            }
        )
    usage = response.get("usage") or {}
    input_tokens = int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
    output_tokens = int(usage.get("completion_tokens") or usage.get("output_tokens") or 0)
    normalized = {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": int(usage.get("total_tokens") or (input_tokens + output_tokens)),
    }
    prompt_details = usage.get("prompt_tokens_details") or usage.get("input_tokens_details")
    if isinstance(prompt_details, dict):
        normalized["input_tokens_details"] = {
            "cached_tokens": int(prompt_details.get("cached_tokens") or 0),
            "cache_write_tokens": int(prompt_details.get("cache_write_tokens") or 0),
        }
    completion_details = usage.get("completion_tokens_details") or usage.get(
        "output_tokens_details"
    )
    if isinstance(completion_details, dict):
        normalized["output_tokens_details"] = {
            "reasoning_tokens": int(completion_details.get("reasoning_tokens") or 0)
        }
    return text.strip(), calls, normalized


def encode_frame(data: bytes, size=FRAME_SIZE, quality=FRAME_QUALITY) -> str:
    """Resize a captured JPEG/PNG and return a data URL for an image_url part."""
    if not data:
        raise RuntimeError("Screen capture returned no image data")
    with Image.open(io.BytesIO(data)) as image:
        image = image.convert("RGB")
        scale = min(1.0, size[0] / image.width, size[1] / image.height)
        if scale < 1.0:
            target = (max(2, int(image.width * scale) // 2 * 2), max(2, int(image.height * scale) // 2 * 2))
            image = image.resize(target)
        buffer = io.BytesIO()
        image.save(buffer, "JPEG", quality=quality)
    return "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")


@dataclass
class Question:
    text: str
    name: str | None = None
    source: str = "typed"
    future: asyncio.Future | None = field(default=None, repr=False)


class LocalScreen:
    """The small part of the Screen track the session uses: frame count and frame rate."""

    def __init__(self, fps):
        self.count = 0
        self.interval = 1 / fps


_SENTENCE_END = re.compile(r'[.!?]["\')\]]*\s+|\n+')


def _next_sentence_cut(text: str) -> int:
    match = _SENTENCE_END.search(text)
    if match:
        return match.end()
    if len(text) >= 180:
        cut = text.rfind(" ", 40, 175)
        return cut + 1 if cut > 0 else 170
    return 0


class SpeechPipeline:
    """Synthesize completed sentences while the model is still streaming.

    BUA Dive-style pipelining overlaps TTS generation with model generation so
    the first sentence is already audio-ready when the reply finishes. Segments
    live in a temporary folder and are joined into speech-N.wav by ``_say``;
    speculative segments from a tool-call round are discarded.
    """

    def __init__(self, session):
        self.session = session
        self.folder = Path(tempfile.mkdtemp(prefix=".speech-", dir=str(session.folder)))
        self.queue: asyncio.Queue = asyncio.Queue()
        self.segments: list[Path] = []
        self.info: dict = {}
        self.error: Exception | None = None
        self.discarded = False
        self.buffer = ""
        self.index = 0
        self.task = asyncio.create_task(self._run())

    def _enqueue(self, sentence: str) -> None:
        if not sentence or self.discarded:
            return
        path = self.folder / f"part-{self.index:03d}.wav"
        self.index += 1
        self.queue.put_nowait((sentence, path))

    def feed(self, delta: str) -> None:
        if self.discarded or not delta:
            return
        self.buffer += delta
        while True:
            cut = _next_sentence_cut(self.buffer)
            if not cut:
                break
            sentence = self.buffer[:cut].strip()
            self.buffer = self.buffer[cut:].strip()
            self._enqueue(sentence)

    async def _run(self) -> None:
        while True:
            item = await self.queue.get()
            if item is None:
                return
            if self.discarded:
                continue
            sentence, path = item
            try:
                _, info = await asyncio.to_thread(
                    local_speech.synthesize_with_info, sentence, path
                )
            except Exception as exc:
                self.error = exc
                return
            self.segments.append(path)
            self.info = dict(info or {})

    def discard(self) -> None:
        if self.discarded:
            return
        self.discarded = True
        self.buffer = ""
        try:
            self.queue.put_nowait(None)
        except Exception:
            pass

        async def _cleanup():
            try:
                await self.task
            except Exception:
                pass
            shutil.rmtree(self.folder, ignore_errors=True)

        asyncio.create_task(_cleanup())

    async def finish(self):
        if self.discarded:
            return None
        tail = self.buffer.strip()
        self.buffer = ""
        if tail:
            self._enqueue(tail)
        self.queue.put_nowait(None)
        try:
            await self.task
        except Exception as exc:
            if self.error is None:
                self.error = exc
        if self.error is not None or not self.segments:
            shutil.rmtree(self.folder, ignore_errors=True)
            return None
        return {"paths": list(self.segments), "info": dict(self.info), "dir": self.folder}


class LocalLive:
    """A full voice/typed session over an OpenAI-compatible chat model."""

    def __init__(
        self,
        grab,
        speaker=None,
        mode="pi",
        info=None,
        standby=0,
        fps=2,
        *,
        settings_path=None,
        client=None,
        synthesize=None,
        play=None,
        runs_dir=None,
    ):
        self.mode = str(mode).removesuffix("_mode")
        if self.mode not in ("pi", "herdr"):
            raise ValueError(f"Unknown agent mode {mode!r}")
        self.grab = grab
        self.speaker = speaker
        self.info = dict(info or {})
        self.standby = standby
        self.fps = fps
        self.settings_path = Path(settings_path) if settings_path else agent_settings.settings_path()
        self.client = client
        self.custom_synthesize = synthesize is not None
        self.synthesize_fn = synthesize or local_speech.synthesize
        self.play_fn = play or local_speech.play_audio
        self.tts_info: dict = {}
        self._warmup_task = None
        self.play_audio = bool(self.info.get("voice"))
        self.screen = LocalScreen(fps)
        self.start = time.monotonic()
        self.folder = Path(runs_dir or ".data/runs") / time.strftime("%Y%m%d-%H%M%S")
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.console = Console(RATE)
        self.console.tell(f"Recording {self.folder}", "setup")
        self.events_path = self.folder / "events.jsonl"
        self.control_path = self.folder / "control.jsonl"
        self.partial_path = self.folder / "partial.txt"
        self._partial_last_write = 0.0
        self._partial_written_len = 0
        self._control_offset = 0
        self._control_buffer = b""
        self.closing = False
        self.ready = asyncio.Event()
        self.stop_event = asyncio.Event()
        self.failure = asyncio.get_running_loop().create_future()
        self.loop = asyncio.get_running_loop()
        self.questions: asyncio.Queue[Question] = asyncio.Queue()
        self.updates: asyncio.Queue[str] = asyncio.Queue()
        self.turn_lock = asyncio.Lock()
        self.turn = 0
        self.audio_turns = 0
        self.samples = 0
        self.output = ""
        self.last_word = 0.0
        self.history: list[dict] = []
        self.last_frame: str | None = None
        self.audio_warned = False
        self.control_task = None
        self._worker_task = None
        self._update_task = None
        self._pulse_task = None
        # Load settings before building the first config event.
        self._load_model_settings(initial=True)
        agents = load(self.mode)
        self.agent_tools = agents.NAMES
        self.agents = agents.Agents(self.folder / "agents", self.agent_update)
        self._apply_agent_model()
        self.note("config", **self._config_fields())

    # ---- settings and models ----

    def _load_model_settings(self, initial=False):
        values = agent_settings.load_settings(self.settings_path)
        old = getattr(self, "_values", None)
        self._values = values
        self.provider = str(values.get("provider") or "omniroute")
        self.base_url = values["base_url"].rstrip("/")
        self.live_model = values["live_model"].strip()
        self._configured_backend_model = values["backend_model"].strip()
        # One model runs the local loop. Prefer the live selection; fall back to the
        # backend selection if a hand-edited file leaves it empty.
        self.model = self.live_model or self._configured_backend_model
        self.agent_model = (values.get("agent_model") or "").strip()
        self.tts_engine = str(values.get("tts_engine") or "auto")
        self.tts_voice = str(values.get("tts_voice") or "")
        self.tts_speed = values.get("tts_speed", 1.0)
        if self.client is None:
            self.client = OmniRouteClient(self.base_url)
        elif (
            not initial
            and old is not None
            and old.get("base_url") != values.get("base_url")
            and isinstance(self.client, OmniRouteClient)
        ):
            self.client = OmniRouteClient(self.base_url)
        if not initial and old is not None:
            changes = []
            if old.get("live_model") != values["live_model"]:
                changes.append(f"live model → {values['live_model']}")
            if old.get("agent_model") != values["agent_model"]:
                changes.append(f"agent model → {values['agent_model'] or 'pi default'}")
            if old.get("base_url") != values["base_url"]:
                changes.append(f"base URL → {values['base_url']}")
            if old.get("tts_engine") != values["tts_engine"]:
                changes.append(f"voice engine → {values['tts_engine']}")
            if old.get("tts_voice") != values["tts_voice"]:
                changes.append(f"voice → {values['tts_voice'] or 'default'}")
            if old.get("tts_speed") != values["tts_speed"]:
                changes.append(f"voice speed → {values['tts_speed']}x")
            if changes:
                self._reload_after_change(changes)

    def _reload_after_change(self, changes):
        # Recompute effective model and log a fresh full config event so the
        # dashboard's fold replaces its config instead of merging partial fields.
        self.live_model = self._values["live_model"].strip()
        self._configured_backend_model = self._values["backend_model"].strip()
        self.model = self.live_model or self._configured_backend_model
        self.agent_model = (self._values.get("agent_model") or "").strip()
        self.tts_engine = str(self._values.get("tts_engine") or "auto")
        self.tts_voice = str(self._values.get("tts_voice") or "")
        self.tts_speed = self._values.get("tts_speed", 1.0)
        self._apply_agent_model()
        self.note("config", **self._config_fields())
        self.console.tell("Settings applied: " + ", ".join(changes), "settings")

    def _apply_agent_model(self):
        # pi reads PI_AGENT_MODEL/PI_AGENT_PROVIDER when each new agent process
        # starts. Existing agents keep the model they were started with. In the
        # local loop an empty agent_model means "use the same free OmniRoute
        # model as this session", not pi's own (possibly paid) default provider.
        os.environ["PI_AGENT_MODEL"] = self.agent_model or self.model
        provider = "omniroute" if self.provider == "omniroute" else self.provider
        os.environ["PI_AGENT_PROVIDER"] = provider

    def _refresh_settings(self):
        """Pick up dashboard edits before each turn (cheap small JSON read)."""
        self._load_model_settings(initial=False)

    # ---- events ----

    def _config_fields(self):
        agents_module = load(self.mode)
        backend_tools = [NOTE_TOOL, *agents_module.TOOLS]
        returns = {"save_note": NOTE_RETURNS} | agents_module.RETURNS
        return {
            "wall": time.time(),
            "live_model": self.live_model,
            "backend_model": self.model,
            "backend_model_configured": self._configured_backend_model,
            "reasoning_effort": "provider default",
            "delegation": "local",
            "local_loop": True,
            "provider": self.provider,
            "base_url": self.base_url,
            "tts_engine": self.tts_engine,
            "tts_voice": self.tts_voice,
            "tts_speed": self.tts_speed,
            "agent_mode": self.mode,
            "tools": [spec["name"] for spec in backend_tools],
            "tool_specs": [
                {
                    "name": spec["name"],
                    "description": spec["description"],
                    "parameters": spec["parameters"],
                    "returns": returns.get(spec["name"]),
                }
                for spec in backend_tools
            ],
            "types": agents_module.TYPES,
            "rate": RATE,
            "fps": self.fps,
            "standby_seconds": self.standby or None,
            "settings_file": str(self.settings_path),
            **{"target": None, "voice": False, "minutes": None} | (self.info or {}),
        }

    def note(self, event, **fields):
        record = dict(t=round(time.monotonic() - self.start, 3), event=event, **fields)
        with self.events_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record) + "\n")
        return record

    def log(self, event, **fields):
        record = self.note(event, **fields)
        if "delta" in fields:
            self.console.speak(record["t"], SPEAKERS[event], fields["delta"])
        else:
            self.console.event(record)
        return record

    def fail(self, exc):
        if not self.failure.done():
            self.note("error", message=f"{type(exc).__name__}: {exc}")
            self.failure.set_result(exc)

    def save_note(self, text):
        stamp = round(time.monotonic() - self.start, 1)
        with (self.folder / "notes.md").open("a", encoding="utf-8") as handle:
            print(f"- {stamp}s {str(text)[:500]}", file=handle)
        return {"saved": True, "file": "notes.md"}

    # ---- tool loop ----

    def _tool_payload(self):
        agents_module = load(self.mode)
        return to_chat_tools([NOTE_TOOL, *agents_module.TOOLS])

    async def _run_tool(self, call_msg):
        name, call_id, arguments = call_msg["name"], call_msg["id"], call_msg["arguments"]
        began = time.monotonic()
        try:
            args = json.loads(arguments or "{}")
            if not isinstance(args, dict):
                raise TypeError("tool arguments must be a JSON object")
            if name == "save_note":
                result = self.save_note(**args)
            elif name in self.agent_tools:
                result = await self.agents.call(name, args)
            else:
                raise KeyError(name)
        except Exception as exc:  # always return an error to the model, never crash the turn
            result = {"error": f"{type(exc).__name__}: {exc}"}
        self.log(
            "tool",
            name=name,
            call_id=call_id,
            arguments=arguments,
            result=result,
            ms=round((time.monotonic() - began) * 1000),
        )
        return result

    def agent_update(self, name, outcome, detail):
        detail = clip(detail, 600)
        text = f"Agent {name} {outcome}. {detail}".strip()
        self.log("agent_update", agent=name, status=outcome, text=detail)
        if self.closing:
            return
        try:
            self.updates.put_nowait(clip(text, 500))
        except Exception:
            pass

    # ---- question handling ----

    def _system_prompt(self):
        try:
            text = LOCAL_SYSTEM_PROMPT.read_text(encoding="utf-8").strip()
        except OSError:
            text = prompt("system-prompt")
        return text

    async def _capture(self):
        data = await asyncio.to_thread(self.grab)
        try:
            frame = encode_frame(data)
        except Exception as exc:
            raise RuntimeError(f"Screen capture could not be decoded: {exc}") from exc
        self.screen.count += 1
        return frame

    def _user_content(self, text, frame):
        parts = []
        if self.last_frame and self.history:
            parts.append({"type": "text", "text": "Previous screen (for comparison with the current screen):"})
            parts.append({"type": "image_url", "image_url": {"url": self.last_frame}})
        parts.append({"type": "text", "text": f"Current screen:\n\n{text}"})
        parts.append({"type": "image_url", "image_url": {"url": frame}})
        return parts

    def _write_partial(self, text):
        """Expose the in-flight model text so the overlay can stream it live."""
        text = str(text or "").lstrip()
        if not text:
            self._clear_partial()
            return
        now = time.monotonic()
        if (
            len(text) - self._partial_written_len < 8
            and now - self._partial_last_write < 0.08
        ):
            return
        self._partial_last_write = now
        self._partial_written_len = len(text)
        try:
            temp = self.partial_path.with_suffix(".tmp")
            temp.write_text(text[-4000:], encoding="utf-8")
            os.replace(temp, self.partial_path)
        except OSError:
            pass

    def _clear_partial(self):
        self._partial_last_write = 0.0
        self._partial_written_len = 0
        try:
            self.partial_path.unlink(missing_ok=True)
        except OSError:
            pass

    async def _chat(self, messages, tools=None, on_text=None, on_tool_calls=None):
        stream = getattr(self.client, "chat_stream", None)
        if callable(stream) and on_text is not None:
            try:
                return await stream(
                    messages,
                    self.model,
                    tools=tools,
                    on_text=on_text,
                    on_tool_calls=on_tool_calls,
                )
            except TypeError:
                # Small test fakes may not accept the streaming keyword arguments.
                pass
            except ModelCallError as exc:
                message = str(exc)
                if not any(
                    code in message
                    for code in (
                        "HTTP 400",
                        "HTTP 404",
                        "HTTP 405",
                        "HTTP 415",
                        "HTTP 422",
                        "HTTP 501",
                    )
                ):
                    raise
                # The endpoint does not support streaming; fall back to one JSON response.
        try:
            return await self.client.chat(messages, self.model, tools=tools)
        except TypeError:
            # Allow very small test fakes that do not accept ``tools``.
            return await self.client.chat(messages, self.model)

    async def _answer(self, item: Question):
        self._refresh_settings()
        text = str(item.text or "").strip()
        self.turn += 1
        name = item.name or f"question-{self.turn}"
        self.log("prompt", name=name, frames=self.screen.count)
        self.log("session.input_transcript.delta", delta=text)
        self._clear_partial()
        try:
            frame = await self._capture()
        except Exception as exc:
            self.fail(exc)
            raise
        self.log("session.delegation.created", id=f"local-{self.turn}")
        messages = [{"role": "system", "content": self._system_prompt()}]
        messages.extend(self.history[-HISTORY_TURNS * 2 :])
        messages.append({"role": "user", "content": self._user_content(text, frame)})
        tools = self._tool_payload()
        final_text = ""
        final_pipeline = None
        round_pipeline = None
        use_stream = callable(getattr(self.client, "chat_stream", None))
        try:
            for _round in range(MAX_TOOL_ROUNDS):
                self._clear_partial()
                round_pipeline = (
                    SpeechPipeline(self)
                    if use_stream and self.play_audio and not self.custom_synthesize
                    else None
                )
                stream_text = ""
                tool_seen = False

                def on_text(accumulated):
                    nonlocal stream_text, tool_seen
                    if tool_seen:
                        return
                    value = str(accumulated or "")
                    if len(value) <= len(stream_text):
                        return
                    delta = value[len(stream_text) :]
                    stream_text = value
                    if round_pipeline is not None:
                        round_pipeline.feed(delta)
                    self._write_partial(stream_text)

                def on_tool_calls():
                    nonlocal tool_seen, round_pipeline
                    if tool_seen:
                        return
                    tool_seen = True
                    if round_pipeline is not None:
                        round_pipeline.discard()
                        round_pipeline = None
                    self._clear_partial()

                raw = await self._chat(
                    messages,
                    tools=tools,
                    on_text=on_text if use_stream else None,
                    on_tool_calls=on_tool_calls if use_stream else None,
                )
                reply_text, calls, usage = normalize_response(raw)
                if calls:
                    if round_pipeline is not None:
                        round_pipeline.discard()
                        round_pipeline = None
                    self._clear_partial()
                    # Log starts before the response so the dashboard keeps the
                    # delegation open while tools run (see fold.py).
                    for call in calls:
                        self.log(
                            "tool_call",
                            call_id=call["id"],
                            name=call["name"],
                            arguments=call["arguments"],
                        )
                    self.log(
                        "response.completed",
                        usage=usage,
                        delegation=f"local-{self.turn}",
                        text=reply_text,
                        calls=[
                            {"name": call["name"], "arguments": call["arguments"]} for call in calls
                        ],
                    )
                    messages.append(
                        {
                            "role": "assistant",
                            "content": reply_text or "",
                            "tool_calls": [
                                {
                                    "id": call["id"],
                                    "type": "function",
                                    "function": {
                                        "name": call["name"],
                                        "arguments": call["arguments"],
                                    },
                                }
                                for call in calls
                            ],
                        }
                    )
                    for call in calls:
                        if self.closing:
                            raise asyncio.CancelledError
                        result = await self._run_tool(call)
                        messages.append(
                            {
                                "role": "tool",
                                "tool_call_id": call["id"],
                                "name": call["name"],
                                "content": json.dumps(result, ensure_ascii=False)[:12000],
                            }
                        )
                    continue
                if round_pipeline is not None and stream_text.strip() != str(reply_text or "").strip():
                    # Streaming fell back to JSON without matching deltas.
                    round_pipeline.discard()
                    round_pipeline = None
                self._clear_partial()
                self.log(
                    "response.completed",
                    usage=usage,
                    delegation=f"local-{self.turn}",
                    text=reply_text,
                    calls=[],
                )
                final_text = reply_text
                final_pipeline = round_pipeline
                round_pipeline = None
                break
            if not final_text:
                final_text = "I stopped after several tool steps without a final answer."
        except asyncio.CancelledError:
            if round_pipeline is not None:
                round_pipeline.discard()
            if final_pipeline is not None:
                final_pipeline.discard()
            self._clear_partial()
            raise
        except Exception as exc:
            if round_pipeline is not None:
                round_pipeline.discard()
            if final_pipeline is not None:
                final_pipeline.discard()
            self._clear_partial()
            message = f"{type(exc).__name__}: {exc}"
            self.log("model_error", message=clip(message, 600))
            final_text = "Sorry, the model request failed: " + clip(message, 200)
        if final_text:
            speech = None
            if final_pipeline is not None:
                speech = await final_pipeline.finish()
            await self._say(final_text, source=item.source, speech=speech)
        # Remember a short text history plus the latest frame for "what changed".
        self.history.append({"role": "user", "content": text})
        self.history.append({"role": "assistant", "content": final_text or "Done."})
        self.history = self.history[-HISTORY_TURNS * 2 :]
        self.last_frame = frame
        return final_text

    def _log_reply(self, text, audio_file):
        extra = {}
        if audio_file.exists() and self.tts_info:
            extra = {
                "tts_engine": self.tts_info.get("engine"),
                "tts_voice": self.tts_info.get("voice"),
            }
            if self.tts_info.get("fallback_from"):
                extra["tts_fallback_from"] = self.tts_info.get("fallback_from")
        self.log(
            "reply",
            text=text,
            audio_samples=self.samples,
            audio_file=audio_file.name if audio_file.exists() else None,
            **extra,
        )

    async def _say(self, text, record_reply=True, source="local", speech=None):
        """Synthesize and log one reply; play it on the PC unless it came from remote.

        Questions from remote clients (the phone/Mac voice console or the
        ``/overlay`` widget) get the reply WAV served to that client, so the PC
        must not also play it (that was the double audio). The reply event is
        logged as soon as the WAV exists, before any local playback, so remote
        clients stream/play without waiting for PC speakers. When ``speech``
        contains sentence segments already synthesized while the model was
        streaming, they are joined instead of synthesizing the full text again.
        """
        self._clear_partial()
        text = str(text or "").strip()
        if not text:
            return
        self.output += text
        self.last_word = time.monotonic()
        self.log("session.output_transcript.delta", delta=text)
        self.audio_turns += 1
        audio_file = self.folder / f"speech-{self.audio_turns}.wav"
        audio_seconds = 0.0
        info: dict = {}
        remote_source = source in ("remote", "overlay")
        should_play = bool(self.play_audio and not remote_source)
        logged = False
        if self.play_audio:
            mic = getattr(self, "mic", None)
            if mic is not None:
                mic.muted = True
            speech_dir = speech.get("dir") if isinstance(speech, dict) else None
            try:
                used_pipeline = False
                if speech and speech.get("paths"):
                    try:
                        local_speech.concat_wavs(speech["paths"], audio_file)
                        info = dict(speech.get("info") or {})
                        used_pipeline = True
                    except Exception:
                        used_pipeline = False
                if not used_pipeline:
                    if self.custom_synthesize:
                        await asyncio.to_thread(self.synthesize_fn, text, audio_file)
                    else:
                        _, info = await asyncio.to_thread(
                            local_speech.synthesize_with_info, text, audio_file
                        )
                self.tts_info = info
                if info.get("fallback_from"):
                    self.console.tell(
                        f"Voice: {info['fallback_from']} failed; used {info.get('engine')} "
                        f"({clip(str(info.get('fallback_error', '')), 120)}).",
                        "audio",
                    )
                audio_seconds = local_speech.wav_seconds(audio_file)
                self.samples += int(audio_seconds * RATE)
                if record_reply:
                    self._log_reply(text, audio_file)
                    logged = True
                if should_play:
                    await asyncio.to_thread(self.play_fn, audio_file)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if not self.audio_warned:
                    self.audio_warned = True
                    self.note("audio_error", message=clip(f"{type(exc).__name__}: {exc}", 400))
                    self.console.tell(
                        f"Speech output unavailable ({clip(str(exc), 160)}). Continuing without audio.",
                        "audio",
                    )
            finally:
                if speech_dir:
                    shutil.rmtree(speech_dir, ignore_errors=True)
                if mic is not None:
                    mic.muted = False
        if record_reply and not logged:
            self._log_reply(text, audio_file)

    # ---- control file, worker, microphone ----

    def submit(self, text, name=None, source="typed"):
        """Queue a question from any source. Returns a Future with the answer."""
        future = self.loop.create_future()
        question = LOCAL_PROMPTS.get(str(text).strip(), str(text))
        self.questions.put_nowait(
            Question(text=question, name=name, source=source, future=future)
        )
        return future

    async def ask_local(self, text, name=None):
        return await self.submit(text, name=name, source="typed")

    def request_stop(self, reason="stop requested"):
        if not self.stop_event.is_set():
            self.console.tell(f"Stopping: {reason}", "session")
            self.stop_event.set()

    async def _control_loop(self):
        """Read dashboard commands appended to <run>/control.jsonl."""
        while not self.closing:
            try:
                if self.control_path.exists():
                    size = self.control_path.stat().st_size
                    if size < self._control_offset:
                        self._control_offset = 0
                        self._control_buffer = b""
                    if size > self._control_offset:
                        with self.control_path.open("rb") as handle:
                            handle.seek(self._control_offset)
                            chunk = handle.read()
                        self._control_offset += len(chunk)
                        data = self._control_buffer + chunk
                        *lines, self._control_buffer = data.split(b"\n")
                        for raw in lines:
                            raw = raw.strip()
                            if not raw:
                                continue
                            try:
                                command = json.loads(raw)
                            except ValueError:
                                self.note("control_error", message="invalid JSON in control.jsonl")
                                continue
                            self._handle_control(command)
            except OSError as exc:
                self.note("control_error", message=f"{type(exc).__name__}: {exc}")
            await asyncio.sleep(0.25)

    def _handle_control(self, command):
        kind = command.get("type")
        if kind == "stop":
            self.request_stop("dashboard stop")
        elif kind == "ask":
            text = str(command.get("text") or "").strip()
            if not text:
                return
            origin = str(command.get("from") or "").strip().lower()
            source = "remote" if origin in ("remote", "overlay") else "dashboard"
            self.submit(text[:1000], source=source)
            self.note("control_ask", text=text[:200])

    async def _worker(self):
        while True:
            item = await self.questions.get()
            try:
                async with self.turn_lock:
                    reply = await self._answer(item)
                if item.future and not item.future.done():
                    item.future.set_result(reply)
            except asyncio.CancelledError:
                if item.future and not item.future.done():
                    item.future.cancel()
                raise
            except Exception as exc:
                if item.future and not item.future.done():
                    item.future.set_exception(exc)

    async def _announce_updates(self):
        while True:
            text = await self.updates.get()
            if self.closing:
                continue
            async with self.turn_lock:
                await self._say(text, record_reply=True)

    async def _mic_worker(self, mic):
        """Transcribe complete microphone utterances and submit them as questions."""
        while not self.closing:
            pcm = await mic.queue.get()
            if self.closing:
                break
            if self.turn_lock.locked():
                # Do not queue speech captured while the model is talking.
                continue
            wav = self.folder / f"voice-{self.turn + 1}-{int(time.time() * 1000)}.wav"
            try:
                local_speech.write_wav(wav, pcm, rate=mic.sample_rate)
                text = await asyncio.to_thread(local_speech.transcribe_file, wav)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if not getattr(self, "_stt_warned", False):
                    self._stt_warned = True
                    self.note("stt_error", message=clip(f"{type(exc).__name__}: {exc}", 400))
                    self.console.tell(
                        f"Speech input unavailable ({clip(str(exc), 160)}). Type or use the dashboard.",
                        "audio",
                    )
                continue
            text = " ".join(text.split())
            if text:
                self.submit(text[:1000], source="voice")

    def start_microphone(self):
        """Attach the local microphone listener. Returns None if no device is available."""
        try:
            from local_speech import Microphone
        except Exception as exc:
            self.console.tell(f"Speech input unavailable ({exc}).", "audio")
            return None

        mic = Microphone(lambda pcm: self.loop.call_soon_threadsafe(mic.queue.put_nowait, pcm))
        mic.queue = asyncio.Queue()
        try:
            # Opening the stream can raise if there is no input device or permission.
            import sounddevice as sd

            stream = sd.InputStream(
                samplerate=mic.sample_rate,
                channels=1,
                dtype="int16",
                blocksize=mic.block,
                callback=mic._callback,
            )
            stream.start()
            mic.stream = stream
        except Exception as exc:
            self.note("stt_error", message=clip(f"{type(exc).__name__}: {exc}", 400))
            self.console.tell(
                f"Speech input unavailable ({clip(str(exc), 160)}). Type or use the dashboard.",
                "audio",
            )
            return None
        self.mic = mic
        self._mic_task = asyncio.create_task(self._mic_worker(mic))
        return mic

    def stop_microphone(self):
        mic = getattr(self, "mic", None)
        if mic is not None:
            mic.stop()
            self.mic = None
        task = getattr(self, "_mic_task", None)
        if task is not None:
            task.cancel()

    # ---- lifecycle ----

    async def pulse(self):
        while True:
            await asyncio.sleep(5)
            self.note("stats", frames=self.screen.count, samples=self.samples)

    def _finish_questions(self, error=None):
        while not self.questions.empty():
            item = self.questions.get_nowait()
            if item.future and not item.future.done():
                if error is not None:
                    item.future.set_exception(error)
                else:
                    item.future.cancel()

    def _warmup_tts(self):
        """Load speech models in the background so the first reply is fast."""
        try:
            local_speech.warm_transcriber()
        except Exception:
            pass
        try:
            info = local_speech.warmup()
            detail = ", ".join(
                f"{key}={value}" for key, value in info.items() if value is not None
            )
            self.console.tell(f"TTS ready ({detail})", "setup")
        except Exception as exc:
            self.console.tell(
                f"TTS warmup skipped ({clip(f'{type(exc).__name__}: {exc}', 140)})", "audio"
            )

    async def run(self, action=None):
        self.log("session.started", model=self.model)
        if self.play_audio and not self.custom_synthesize:
            self._warmup_task = asyncio.create_task(asyncio.to_thread(self._warmup_tts))
        self.ready.set()
        self._pulse_task = asyncio.create_task(self.pulse())
        self._worker_task = asyncio.create_task(self._worker())
        self._update_task = asyncio.create_task(self._announce_updates())
        self.control_task = asyncio.create_task(self._control_loop())

        async def work():
            if action is None:
                await self.stop_event.wait()
                return
            acting = asyncio.create_task(action(self))
            stopping = asyncio.create_task(self.stop_event.wait())
            try:
                done, _ = await asyncio.wait(
                    [acting, stopping], return_when=asyncio.FIRST_COMPLETED
                )
                if acting in done:
                    await acting
                    if not stopping.done():
                        stopping.cancel()
                else:
                    acting.cancel()
                    await asyncio.gather(acting, return_exceptions=True)
            finally:
                if not stopping.done():
                    stopping.cancel()

        task = asyncio.create_task(work())
        try:
            done, _ = await asyncio.wait(
                [task, self.failure], return_when=asyncio.FIRST_COMPLETED
            )
            if self.failure in done:
                raise self.failure.result()
            try:
                await task
            except Exception as exc:
                self.note("error", message=f"{type(exc).__name__}: {exc}")
                raise
        finally:
            self.closing = True
            self.stop_event.set()
            self.stop_microphone()
            for pending in (task, self._worker_task, self._update_task, self._pulse_task, self.control_task):
                if pending is not None:
                    pending.cancel()
            await asyncio.gather(
                *(
                    p
                    for p in (
                        task,
                        self._worker_task,
                        self._update_task,
                        self._pulse_task,
                        self.control_task,
                        getattr(self, "_mic_task", None),
                    )
                    if p is not None
                ),
                return_exceptions=True,
            )
            self._finish_questions(error=RuntimeError("Session ended"))
            if left := await self.agents.close():
                self.console.tell(left)
            closer = getattr(self.client, "aclose", None)
            if closer is not None:
                try:
                    await closer()
                except Exception:
                    pass
            if not self.custom_synthesize:
                await asyncio.to_thread(local_speech.shutdown)
            self._clear_partial()
            self.log("stopped", frames=self.screen.count, samples=self.samples)
            self.console.close()
