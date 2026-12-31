"""Offline tests for the local OmniRoute loop, settings, and local speech.

The model client is faked so these run without OmniRoute, audio devices, or
network access. Real SAPI synthesis is exercised on Windows when PowerShell is
available.
"""

import asyncio
import base64
import io
import json
import os
import shutil
import sys
import tempfile
import types
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import httpx
from PIL import Image

import local_live
import local_speech
import pi_mode
import settings as agent_settings
from local_live import (
    LocalLive,
    ModelCallError,
    OmniRouteClient,
    encode_frame,
    normalize_response,
    to_chat_tools,
)
from media import RATE

ENV_KEYS = (
    "LIVE_MODEL",
    "BACKEND_MODEL",
    "AGENT_MODEL",
    "OMNIROUTE_BASE_URL",
    "PI_AGENT_MODEL",
    "PI_AGENT_PROVIDER",
    "LOCAL_LOOP",
    "TTS_ENGINE",
    "TTS_VOICE",
    "TTS_SPEED",
    "SAPI_VOICE",
    "SAPI_RATE",
    "KOKORO_MODEL",
    "KOKORO_VOICES",
    "PIPER_MODEL",
    "PIPER_CLI",
)


def frame_bytes(size=(64, 48), color="navy"):
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, "JPEG")
    return buffer.getvalue()


def text_reply(text, input_tokens=10, output_tokens=5):
    return {
        "choices": [{"message": {"role": "assistant", "content": text}}],
        "usage": {
            "prompt_tokens": input_tokens,
            "completion_tokens": output_tokens,
        },
    }


def tool_reply(name, arguments, call_id="call_1", input_tokens=12, output_tokens=3):
    return {
        "choices": [
            {
                "message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": call_id,
                            "type": "function",
                            "function": {
                                "name": name,
                                "arguments": json.dumps(arguments),
                            },
                        }
                    ],
                }
            }
        ],
        "usage": {
            "prompt_tokens": input_tokens,
            "completion_tokens": output_tokens,
        },
    }


class FakeClient:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    async def chat(self, messages, model, tools=None, max_tokens=None):
        self.calls.append({"messages": messages, "model": model, "tools": tools})
        reply = self.replies.pop(0)
        if callable(reply):
            return reply(messages, model, tools)
        if isinstance(reply, Exception):
            raise reply
        return reply


class FakeStreamClient:
    """Fake provider that streams content chunks and returns a normal response."""

    def __init__(self, chunks, tool_calls=None, hook=None):
        self.chunks = list(chunks)
        self.tool_calls = tool_calls or []
        self.hook = hook
        self.calls = []

    async def chat_stream(
        self, messages, model, tools=None, on_text=None, on_tool_calls=None, max_tokens=None
    ):
        self.calls.append({"messages": messages, "model": model, "tools": tools})
        if self.tool_calls and on_tool_calls:
            on_tool_calls()
        acc = ""
        for chunk in self.chunks:
            acc += chunk
            if on_text:
                on_text(acc)
            if self.hook:
                self.hook(acc)
        message = {"role": "assistant", "content": acc}
        if self.tool_calls:
            message["tool_calls"] = list(self.tool_calls)
        return {
            "choices": [{"message": message}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5},
        }


def write_settings(path, **changes):
    values = {**agent_settings.DEFAULTS, **changes}
    path.write_text(json.dumps(values), encoding="utf-8")


class SettingsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        env = patch.dict(os.environ, {key: "" for key in ENV_KEYS})
        env.start()
        self.addCleanup(env.stop)

    def test_missing_file_gives_defaults(self):
        values = agent_settings.load_settings(self.folder / "missing.json")
        for key, expected in agent_settings.DEFAULTS.items():
            self.assertEqual(values[key], expected)
        self.assertEqual(values["provider"], "omniroute")
        self.assertEqual(values["agent_mode"], "pi")

    def test_file_merges_with_defaults_and_env_wins(self):
        path = self.folder / "settings.json"
        path.write_text(
            json.dumps({"live_model": "auto/vision", "minutes": 15}),
            encoding="utf-8",
        )
        values = agent_settings.load_settings(path)
        self.assertEqual(values["live_model"], "auto/vision")
        self.assertEqual(values["minutes"], 15)
        self.assertEqual(values["backend_model"], "auto/best-free")
        with patch.dict(os.environ, {"LIVE_MODEL": "auto/coding:free"}):
            values = agent_settings.load_settings(path)
        self.assertEqual(values["live_model"], "auto/coding:free")

    def test_bad_values_are_sanitized(self):
        path = self.folder / "settings.json"
        path.write_text(
            json.dumps(
                {
                    "provider": "bogus",
                    "agent_mode": "tmux",
                    "base_url": "",
                    "live_model": " ",
                    "backend_model": None,
                    "agent_model": 7,
                    "target": "",
                    "minutes": 999,
                    "fps": 99,
                    "standby": 3,
                    "voice": 0,
                }
            ),
            encoding="utf-8",
        )
        values = agent_settings.load_settings(path)
        self.assertEqual(values["provider"], "omniroute")
        self.assertEqual(values["agent_mode"], "pi")
        self.assertEqual(values["base_url"], agent_settings.DEFAULTS["base_url"])
        self.assertEqual(values["live_model"], "auto/best-free")
        self.assertEqual(values["backend_model"], "auto/best-free")
        self.assertEqual(values["agent_model"], "")
        self.assertEqual(values["target"], "display")
        self.assertEqual(values["minutes"], 120)
        self.assertEqual(values["fps"], 4.0)
        self.assertEqual(values["standby"], 5)
        self.assertFalse(values["voice"])
        path.write_text(json.dumps({"minutes": 0, "fps": 0, "standby": 0}))
        values = agent_settings.load_settings(path)
        self.assertEqual((values["minutes"], values["fps"], values["standby"]), (1, 0.1, 0))

    def test_tts_settings_defaults_env_and_sanitizing(self):
        path = self.folder / "settings.json"
        values = agent_settings.load_settings(path)
        self.assertEqual(values["tts_engine"], "auto")
        self.assertEqual(values["tts_voice"], "")
        self.assertEqual(values["tts_speed"], 1.0)
        with patch.dict(
            os.environ,
            {"TTS_ENGINE": "kokoro", "TTS_VOICE": "am_michael", "TTS_SPEED": "1.25"},
        ):
            values = agent_settings.load_settings(path)
        self.assertEqual(
            (values["tts_engine"], values["tts_voice"], values["tts_speed"]),
            ("kokoro", "am_michael", 1.25),
        )
        path.write_text(
            json.dumps({"tts_engine": "elevenlabs", "tts_voice": 7, "tts_speed": 9}),
            encoding="utf-8",
        )
        values = agent_settings.load_settings(path)
        self.assertEqual(values["tts_engine"], "auto")
        self.assertEqual(values["tts_voice"], "")
        self.assertEqual(values["tts_speed"], 2.0)
        path.write_text(
            json.dumps({"tts_engine": "sapi", "tts_voice": "Microsoft Zira Desktop", "tts_speed": 0.1}),
            encoding="utf-8",
        )
        values = agent_settings.load_settings(path)
        self.assertEqual(values["tts_engine"], "sapi")
        self.assertEqual(values["tts_voice"], "Microsoft Zira Desktop")
        self.assertEqual(values["tts_speed"], 0.5)

    def test_api_key_prefers_omniroute_then_compatible_then_local(self):
        with patch.dict(
            os.environ,
            {"OMNIROUTE_API_KEY": "", "OPENAI_COMPATIBLE_API_KEY": "sk-test"},
        ):
            self.assertEqual(agent_settings.api_key(), "sk-test")
        with patch.dict(
            os.environ,
            {"OMNIROUTE_API_KEY": "omni", "OPENAI_COMPATIBLE_API_KEY": "sk-test"},
        ):
            self.assertEqual(agent_settings.api_key(), "omni")
        with patch.dict(
            os.environ, {"OMNIROUTE_API_KEY": "", "OPENAI_COMPATIBLE_API_KEY": ""}
        ):
            self.assertEqual(agent_settings.api_key(), "local")

    def test_local_loop_is_selected_for_omniroute_and_can_be_forced(self):
        self.assertTrue(agent_settings.use_local_loop({"provider": "omniroute"}))
        self.assertEqual(
            agent_settings.use_local_loop({"provider": "openai"}), os.name == "nt"
        )
        with patch.dict(os.environ, {"LOCAL_LOOP": "0"}):
            self.assertFalse(agent_settings.use_local_loop({"provider": "omniroute"}))
        with patch.dict(os.environ, {"LOCAL_LOOP": "1"}):
            self.assertTrue(agent_settings.use_local_loop({"provider": "openai"}))


class ProtocolTests(unittest.TestCase):
    def test_tool_specs_convert_to_chat_completions_shape(self):
        specs = [
            {
                "type": "function",
                "name": "create_agent",
                "description": "Make one.",
                "parameters": {"type": "object", "properties": {}},
                "strict": True,
            },
            {
                "type": "function",
                "function": {"name": "already", "parameters": {}},
            },
        ]
        converted = to_chat_tools(specs)
        self.assertEqual(converted[0]["type"], "function")
        self.assertEqual(converted[0]["function"]["name"], "create_agent")
        self.assertEqual(converted[0]["function"]["description"], "Make one.")
        self.assertEqual(converted[0]["function"]["parameters"], specs[0]["parameters"])
        self.assertNotIn("strict", converted[0]["function"])
        self.assertEqual(converted[1], specs[1])

    def test_every_local_loop_tool_converts(self):
        from agents import load
        from live import NOTE_TOOL

        for mode in ("pi", "herdr"):
            tools = to_chat_tools([NOTE_TOOL, *load(mode).TOOLS])
            self.assertEqual(len(tools), len(load(mode).TOOLS) + 1)
            self.assertEqual(tools[0]["function"]["name"], "save_note")
            for tool in tools:
                self.assertEqual(set(tool), {"type", "function"})
                self.assertTrue(tool["function"]["name"])
                self.assertEqual(tool["function"]["parameters"]["type"], "object")

    def test_normalize_response_text_tools_and_usage(self):
        raw = {
            "choices": [
                {
                    "message": {
                        "content": [
                            {"type": "text", "text": "Hello"},
                            {"type": "image", "url": "ignored"},
                        ],
                        "tool_calls": [
                            {
                                "id": "abc",
                                "function": {
                                    "name": "save_note",
                                    "arguments": {"text": "hi"},
                                },
                            },
                            {
                                "function": {"name": "list_agents"},
                            },
                        ],
                    }
                }
            ],
            "usage": {
                "prompt_tokens": 21,
                "completion_tokens": 4,
                "total_tokens": 25,
                "prompt_tokens_details": {"cached_tokens": 8},
                "completion_tokens_details": {"reasoning_tokens": 2},
            },
        }
        text, calls, usage = normalize_response(raw)
        self.assertEqual(text, "Hello")
        self.assertEqual(
            calls,
            [
                {"id": "abc", "name": "save_note", "arguments": '{"text": "hi"}'},
                {"id": "call_2", "name": "list_agents", "arguments": "{}"},
            ],
        )
        self.assertEqual(
            usage,
            {
                "input_tokens": 21,
                "output_tokens": 4,
                "total_tokens": 25,
                "input_tokens_details": {"cached_tokens": 8, "cache_write_tokens": 0},
                "output_tokens_details": {"reasoning_tokens": 2},
            },
        )

    def test_normalize_response_rejects_empty_choices(self):
        with self.assertRaises(ModelCallError):
            normalize_response({"choices": []})

    def test_encode_frame_resizes_and_returns_jpeg_data_url(self):
        url = encode_frame(frame_bytes((2560, 1440)))
        self.assertTrue(url.startswith("data:image/jpeg;base64,"))
        data = base64.b64decode(url.split(",", 1)[1])
        self.assertTrue(data.startswith(b"\xff\xd8"))
        with Image.open(io.BytesIO(data)) as image:
            self.assertEqual(image.format, "JPEG")
            self.assertEqual(image.size, (1280, 720))
        small = encode_frame(frame_bytes()).split(",", 1)[1]
        with Image.open(io.BytesIO(base64.b64decode(small))) as image:
            self.assertEqual(image.size, (64, 48))
        with self.assertRaises(RuntimeError):
            encode_frame(b"")


class ClientTests(unittest.IsolatedAsyncioTestCase):
    async def test_chat_posts_openai_compatible_body_and_headers(self):
        seen = {}

        def handler(request):
            seen["url"] = str(request.url)
            seen["auth"] = request.headers.get("authorization")
            seen["body"] = json.loads(request.content)
            return httpx.Response(200, json=text_reply("OK"))

        client = OmniRouteClient(
            base_url="http://127.0.0.1:9/v1/",
            api_key="secret",
            transport=httpx.MockTransport(handler),
        )
        result = await client.chat(
            [{"role": "user", "content": "hi"}],
            "auto/best-free",
            tools=[{"type": "function", "function": {"name": "x"}}],
        )
        self.assertEqual(result["choices"][0]["message"]["content"], "OK")
        self.assertEqual(seen["url"], "http://127.0.0.1:9/v1/chat/completions")
        self.assertEqual(seen["auth"], "Bearer secret")
        self.assertEqual(seen["body"]["model"], "auto/best-free")
        self.assertEqual(seen["body"]["tool_choice"], "auto")
        self.assertEqual(seen["body"]["tools"][0]["function"]["name"], "x")
        self.assertGreater(seen["body"]["max_tokens"], 0)

    async def test_chat_error_carries_status_and_message(self):
        def handler(request):
            return httpx.Response(429, json={"error": {"message": "cooldown"}})

        client = OmniRouteClient(
            base_url="http://127.0.0.1:9/v1",
            api_key="secret",
            transport=httpx.MockTransport(handler),
        )
        with self.assertRaisesRegex(ModelCallError, "HTTP 429.*cooldown"):
            await client.chat([{"role": "user", "content": "hi"}], "m")

    async def test_chat_network_error_is_wrapped(self):
        def handler(request):
            raise httpx.ConnectError("connection refused", request=request)

        client = OmniRouteClient(
            base_url="http://127.0.0.1:9/v1",
            api_key="secret",
            transport=httpx.MockTransport(handler),
        )
        with self.assertRaisesRegex(ModelCallError, "OmniRoute request failed"):
            await client.chat([{"role": "user", "content": "hi"}], "m")

    async def test_chat_stream_accumulates_content_and_tool_call_deltas(self):
        import json as _json

        seen = {}
        chunks = [
            {"choices": [{"delta": {"role": "assistant", "content": "Hel"}}]},
            {"choices": [{"delta": {"content": "lo"}}]},
            {
                "choices": [
                    {
                        "delta": {
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "id": "call_1",
                                    "type": "function",
                                    "function": {"name": "save_note", "arguments": '{"text":'},
                                }
                            ]
                        }
                    }
                ]
            },
            {
                "choices": [
                    {
                        "delta": {
                            "tool_calls": [
                                {"index": 0, "function": {"arguments": '"hi"}'}}
                            ]
                        },
                        "finish_reason": "tool_calls",
                    }
                ]
            },
            {"choices": [], "usage": {"prompt_tokens": 12, "completion_tokens": 4}},
            {"choices": []},
        ]

        def handler(request):
            body = _json.loads(request.content)
            seen["body"] = body
            lines = ["data: " + _json.dumps(chunk) + "\n\n" for chunk in chunks]
            lines.append("data: [DONE]\n\n")
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                content="".join(lines).encode("utf-8"),
            )

        client = OmniRouteClient(
            base_url="http://127.0.0.1:9/v1",
            api_key="secret",
            transport=httpx.MockTransport(handler),
        )
        texts, tools = [], []
        try:
            result = await client.chat_stream(
                [{"role": "user", "content": "hi"}],
                "auto/best-free",
                tools=[{"type": "function", "function": {"name": "save_note"}}],
                on_text=texts.append,
                on_tool_calls=lambda: tools.append(True),
            )
        finally:
            await client.aclose()
        self.assertTrue(seen["body"]["stream"])
        self.assertEqual(texts, ["Hel", "Hello"])
        self.assertEqual(tools, [True])
        message = result["choices"][0]["message"]
        self.assertEqual(message["content"], "Hello")
        self.assertEqual(message["tool_calls"][0]["id"], "call_1")
        self.assertEqual(message["tool_calls"][0]["function"]["name"], "save_note")
        self.assertEqual(message["tool_calls"][0]["function"]["arguments"], '{"text":"hi"}')
        self.assertEqual(result["usage"]["prompt_tokens"], 12)
        self.assertEqual(result["choices"][0]["finish_reason"], "tool_calls")

    async def test_chat_stream_http_error_carries_status_and_message(self):
        def handler(request):
            return httpx.Response(400, json={"error": {"message": "streaming unsupported"}})

        client = OmniRouteClient(
            base_url="http://127.0.0.1:9/v1",
            api_key="secret",
            transport=httpx.MockTransport(handler),
        )
        try:
            with self.assertRaisesRegex(ModelCallError, "HTTP 400.*streaming unsupported"):
                await client.chat_stream(
                    [{"role": "user", "content": "hi"}], "m", on_text=lambda text: None
                )
        finally:
            await client.aclose()

    async def test_chat_stream_falls_back_when_endpoint_returns_plain_json(self):
        def handler(request):
            body = json.loads(request.content)
            self.assertTrue(body["stream"])
            return httpx.Response(200, json=text_reply("Plain answer."))

        client = OmniRouteClient(
            base_url="http://127.0.0.1:9/v1",
            api_key="secret",
            transport=httpx.MockTransport(handler),
        )
        texts = []
        try:
            result = await client.chat_stream(
                [{"role": "user", "content": "hi"}],
                "m",
                on_text=texts.append,
            )
        finally:
            await client.aclose()
        self.assertEqual(result["choices"][0]["message"]["content"], "Plain answer.")
        self.assertEqual(texts, ["Plain answer."])


class LocalLiveTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.settings_path = self.folder / "settings.json"
        write_settings(self.settings_path)
        self.runs = self.folder / "runs"
        env = patch.dict(os.environ, {key: "" for key in ENV_KEYS})
        env.start()
        self.addCleanup(env.stop)
        self.out = io.StringIO()
        self.enterContext(redirect_stdout(self.out))

    def make_session(self, client, voice=False, synthesize=None, play=None, **settings):
        if settings:
            write_settings(self.settings_path, **settings)
        self.synthesized, self.played = [], []
        if synthesize is None:

            def synthesize(text, path):
                self.synthesized.append((text, Path(path)))
                local_speech.write_wav(path, b"\x00\x00" * 16000)

        if play is None:

            def play(path):
                self.played.append(Path(path))

        return LocalLive(
            lambda: frame_bytes(),
            None,
            "pi",
            {"target": "display", "voice": voice, "minutes": 5},
            0,
            2,
            settings_path=self.settings_path,
            client=client,
            synthesize=synthesize,
            play=play,
            runs_dir=self.runs,
        )

    def events(self, session):
        path = session.folder / "events.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text().splitlines() if line]

    async def test_answer_logs_protocol_events_and_speaks_reply(self):
        client = FakeClient([text_reply("A blue square.")])
        session = self.make_session(client, voice=True)
        reply_value = None

        async def action(live):
            nonlocal reply_value
            reply_value = await live.ask_local("What is on screen?")

        await session.run(action)
        self.assertEqual(reply_value, "A blue square.")
        events = self.events(session)
        names = [e["event"] for e in events]
        self.assertEqual(names[0], "config")
        self.assertEqual(names[1], "session.started")
        config = events[0]
        self.assertTrue(config["local_loop"])
        self.assertEqual(config["delegation"], "local")
        self.assertEqual(config["live_model"], "auto/best-free")
        self.assertEqual(config["backend_model"], "auto/best-free")
        self.assertEqual(config["provider"], "omniroute")
        self.assertEqual(config["agent_mode"], "pi")
        self.assertEqual(config["target"], "display")
        self.assertTrue(config["voice"])
        self.assertEqual(config["minutes"], 5)
        self.assertIn("save_note", config["tools"])
        self.assertIn("create_agent", config["tools"])
        self.assertEqual(len(config["tool_specs"]), 7)
        self.assertIn("types", config)
        for name in (
            "prompt",
            "session.input_transcript.delta",
            "session.delegation.created",
            "response.completed",
            "session.output_transcript.delta",
            "reply",
            "stopped",
        ):
            self.assertIn(name, names)
        self.assertLess(names.index("prompt"), names.index("session.delegation.created"))
        self.assertLess(
            names.index("session.delegation.created"), names.index("response.completed")
        )
        self.assertLess(
            names.index("response.completed"), names.index("reply")
        )
        self.assertEqual(events[-1]["event"], "stopped")
        input_delta = next(e for e in events if e["event"] == "session.input_transcript.delta")
        self.assertEqual(input_delta["delta"], "What is on screen?")
        completed = next(e for e in events if e["event"] == "response.completed")
        self.assertEqual(completed["usage"]["input_tokens"], 10)
        self.assertEqual(completed["usage"]["output_tokens"], 5)
        self.assertEqual(completed["text"], "A blue square.")
        self.assertEqual(completed["calls"], [])
        reply_event = next(e for e in events if e["event"] == "reply")
        self.assertEqual(reply_event["text"], "A blue square.")
        self.assertEqual(reply_event["audio_file"], "speech-1.wav")
        self.assertEqual(reply_event["audio_samples"], RATE)
        self.assertEqual(session.screen.count, 1)
        self.assertEqual(self.played, [session.folder / "speech-1.wav"])
        self.assertTrue((session.folder / "speech-1.wav").is_file())
        self.assertEqual(len(client.calls), 1)
        call = client.calls[0]
        self.assertEqual(call["model"], "auto/best-free")
        self.assertEqual(len(call["tools"]), 7)
        messages = call["messages"]
        self.assertEqual([m["role"] for m in messages], ["system", "user"])
        self.assertIn("live screen companion", messages[0]["content"])
        parts = messages[1]["content"]
        self.assertEqual(parts[0]["type"], "text")
        self.assertIn("What is on screen?", parts[0]["text"])
        self.assertEqual(parts[1]["type"], "image_url")
        self.assertTrue(parts[1]["image_url"]["url"].startswith("data:image/jpeg;base64,"))
        # No audio is needed for the transcript path; the speech file was played.
        self.assertIn("A blue square.", self.out.getvalue())

    async def test_tool_call_round_trip_saves_note_and_logs_order(self):
        client = FakeClient(
            [
                tool_reply("save_note", {"text": "buy milk"}),
                text_reply("Saved that note."),
            ]
        )
        session = self.make_session(client)

        async def action(live):
            await live.ask_local("Note that I need milk.")

        await session.run(action)
        self.assertIn("buy milk", (session.folder / "notes.md").read_text())
        events = self.events(session)
        names = [e["event"] for e in events]
        self.assertEqual(
            names,
            [
                "config",
                "session.started",
                "prompt",
                "session.input_transcript.delta",
                "session.delegation.created",
                "tool_call",
                "response.completed",
                "tool",
                "response.completed",
                "session.output_transcript.delta",
                "reply",
                "stopped",
            ],
        )
        tool_call = next(e for e in events if e["event"] == "tool_call")
        self.assertEqual(tool_call["name"], "save_note")
        self.assertEqual(json.loads(tool_call["arguments"]), {"text": "buy milk"})
        tool = next(e for e in events if e["event"] == "tool")
        self.assertEqual(tool["name"], "save_note")
        self.assertEqual(tool["result"], {"saved": True, "file": "notes.md"})
        self.assertGreaterEqual(tool["ms"], 0)
        completed = [e for e in events if e["event"] == "response.completed"]
        self.assertEqual(len(completed), 2)
        self.assertEqual(completed[0]["calls"][0]["name"], "save_note")
        self.assertEqual(completed[1]["text"], "Saved that note.")
        self.assertEqual(completed[1]["calls"], [])
        # Tool results are fed back to the model with assistant tool_calls.
        self.assertEqual(len(client.calls), 2)
        messages = client.calls[1]["messages"]
        self.assertEqual(
            [m["role"] for m in messages], ["system", "user", "assistant", "tool"]
        )
        self.assertEqual(messages[2]["tool_calls"][0]["id"], "call_1")
        self.assertEqual(messages[3]["tool_call_id"], "call_1")
        self.assertEqual(json.loads(messages[3]["content"])["saved"], True)
        # Typed sessions without voice still log the reply, but synthesize nothing.
        self.assertEqual(self.played, [])
        self.assertEqual(self.synthesized, [])

    async def test_failed_tool_is_returned_to_the_model(self):
        client = FakeClient(
            [
                tool_reply("view_agent", {"agent": "ghost"}),
                text_reply("There is no agent named ghost."),
            ]
        )
        session = self.make_session(client)

        async def action(live):
            await live.ask_local("Check ghost.")

        await session.run(action)
        tool = next(e for e in self.events(session) if e["event"] == "tool")
        self.assertEqual(tool["name"], "view_agent")
        self.assertIn("LookupError", tool["result"]["error"])
        self.assertIn("ghost", tool["result"]["error"])
        sent = json.loads(client.calls[1]["messages"][-1]["content"])
        self.assertIn("error", sent)
        reply = next(e for e in self.events(session) if e["event"] == "reply")
        self.assertEqual(reply["text"], "There is no agent named ghost.")

    async def test_unknown_tool_and_bad_arguments_become_tool_errors(self):
        client = FakeClient(
            [
                tool_reply("no_such_tool", {}),
                {
                    "choices": [
                        {
                            "message": {
                                "content": "",
                                "tool_calls": [
                                    {
                                        "id": "bad",
                                        "function": {
                                            "name": "save_note",
                                            "arguments": "[1, 2]",
                                        },
                                    }
                                ],
                            }
                        }
                    ]
                },
                text_reply("Both failed."),
            ]
        )
        session = self.make_session(client)

        async def action(live):
            await live.ask_local("Do the impossible.")

        await session.run(action)
        tools = [e for e in self.events(session) if e["event"] == "tool"]
        self.assertEqual([t["name"] for t in tools], ["no_such_tool", "save_note"])
        self.assertIn("KeyError", tools[0]["result"]["error"])
        self.assertIn("TypeError", tools[1]["result"]["error"])
        self.assertEqual(client.replies, [])

    async def test_model_error_is_logged_and_spoken_without_crashing(self):
        client = FakeClient([ModelCallError("HTTP 503: overloaded")])
        session = self.make_session(client)

        async def action(live):
            await live.ask_local("Hello?")

        await session.run(action)
        events = self.events(session)
        error = next(e for e in events if e["event"] == "model_error")
        self.assertIn("HTTP 503", error["message"])
        reply = next(e for e in events if e["event"] == "reply")
        self.assertIn("Sorry, the model request failed", reply["text"])
        self.assertIn("HTTP 503", reply["text"])

    async def test_settings_edits_apply_before_the_next_turn(self):
        client = FakeClient([text_reply("First."), text_reply("Second.")])
        session = self.make_session(client)

        async def action(live):
            await live.ask_local("First question.")
            write_settings(
                self.settings_path,
                live_model="auto/vision",
                agent_model="openrouter/openrouter/free",
            )
            await live.ask_local("Second question.")

        await session.run(action)
        self.assertEqual(
            [call["model"] for call in client.calls], ["auto/best-free", "auto/vision"]
        )
        # Second call sees the first question and answer in history.
        second = client.calls[1]["messages"]
        self.assertEqual(
            [m["role"] for m in second], ["system", "user", "assistant", "user"]
        )
        self.assertEqual(second[2]["content"], "First.")
        # The second turn includes the previous and current screen images.
        parts = second[3]["content"]
        self.assertEqual(
            [part["type"] for part in parts], ["text", "image_url", "text", "image_url"]
        )
        self.assertIn("Previous screen", parts[0]["text"])
        self.assertIn("Second question.", parts[2]["text"])
        self.assertEqual(os.environ["PI_AGENT_MODEL"], "openrouter/openrouter/free")
        self.assertEqual(os.environ["PI_AGENT_PROVIDER"], "omniroute")
        configs = [e for e in self.events(session) if e["event"] == "config"]
        self.assertEqual(len(configs), 2)
        self.assertEqual(configs[1]["live_model"], "auto/vision")
        self.assertEqual(configs[1]["backend_model"], "auto/vision")
        self.assertIn("Settings applied", self.out.getvalue())

    async def test_empty_agent_model_inherits_the_session_model(self):
        client = FakeClient([text_reply("Okay.")])
        session = self.make_session(client, live_model="auto/vision")

        async def action(live):
            await live.ask_local("Hi.")

        await session.run(action)
        self.assertEqual(os.environ["PI_AGENT_MODEL"], "auto/vision")
        self.assertEqual(os.environ["PI_AGENT_PROVIDER"], "omniroute")

    async def test_dashboard_control_file_asks_and_stops(self):
        client = FakeClient([text_reply("Answer from the control file.")])
        session = self.make_session(client)
        task = asyncio.create_task(session.run())
        await asyncio.wait_for(session.ready.wait(), 5)
        self.control(session, "not json\n")
        # Let the control loop consume and log the malformed line first.
        for _ in range(100):
            if any(e["event"] == "control_error" for e in self.events(session)):
                break
            await asyncio.sleep(0.05)
        self.control(
            session, json.dumps({"type": "ask", "text": "From the dashboard"}) + "\n"
        )
        for _ in range(100):
            if any(e["event"] == "reply" for e in self.events(session)):
                break
            await asyncio.sleep(0.05)
        else:
            self.fail("dashboard question was not answered")
        self.control(session, json.dumps({"type": "stop"}) + "\n")
        await asyncio.wait_for(task, 5)
        names = [e["event"] for e in self.events(session)]
        self.assertIn("control_error", names)
        self.assertIn("control_ask", names)
        self.assertIn("reply", names)
        self.assertEqual(names[-1], "stopped")
        prompt = next(e for e in self.events(session) if e["event"] == "prompt")
        self.assertEqual(prompt["name"], "question-1")
        content = client.calls[0]["messages"][-1]["content"]
        self.assertEqual(content[0]["text"], "Current screen:\n\nFrom the dashboard")
        self.assertIn("Answer from the control file.", self.out.getvalue())

    def control(self, session, text):
        with session.control_path.open("a", encoding="utf-8") as handle:
            handle.write(text)

    async def test_remote_question_logs_audio_without_playing_on_the_pc(self):
        client = FakeClient([text_reply("Remote answer.")])
        session = self.make_session(client, voice=True)
        task = asyncio.create_task(session.run())
        await asyncio.wait_for(session.ready.wait(), 5)
        self.control(
            session,
            json.dumps({"type": "ask", "text": "From remote", "from": "remote"}) + "\n",
        )
        for _ in range(100):
            if any(e["event"] == "reply" for e in self.events(session)):
                break
            await asyncio.sleep(0.05)
        else:
            self.fail("remote question was not answered")
        self.control(session, json.dumps({"type": "stop"}) + "\n")
        await asyncio.wait_for(task, 5)
        events = self.events(session)
        reply = next(e for e in events if e["event"] == "reply")
        self.assertEqual(reply["text"], "Remote answer.")
        self.assertEqual(reply["audio_file"], "speech-1.wav")
        self.assertEqual(reply["audio_samples"], RATE)
        self.assertTrue((session.folder / "speech-1.wav").is_file())
        # The WAV is synthesized for the remote client, but the PC stays silent.
        self.assertEqual(self.synthesized, [("Remote answer.", session.folder / "speech-1.wav")])
        self.assertEqual(self.played, [])

    async def test_microphone_utterance_is_transcribed_and_asked(self):
        client = FakeClient([text_reply("I hear you.")])
        session = self.make_session(client)

        class FakeMic:
            sample_rate = 16000

            def __init__(self):
                self.queue = asyncio.Queue()

        mic = FakeMic()

        async def action(live):
            worker = asyncio.create_task(live._mic_worker(mic))
            await mic.queue.put(b"\x01\x00" * 1600)
            for _ in range(100):
                if any(e["event"] == "reply" for e in self.events(live)):
                    break
                await asyncio.sleep(0.05)
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)

        with patch(
            "local_speech.transcribe_file", return_value="what is on the screen"
        ) as transcribe:
            await session.run(action)
        transcribe.assert_called_once()
        wav = transcribe.call_args[0][0]
        self.assertTrue(Path(wav).is_file())
        self.assertEqual(Path(wav).parent, session.folder)
        events = self.events(session)
        prompt = next(e for e in events if e["event"] == "prompt")
        self.assertEqual(prompt["name"], "question-1")
        content = client.calls[0]["messages"][-1]["content"]
        self.assertEqual(content[0]["text"], "Current screen:\n\nwhat is on the screen")
        reply = next(e for e in events if e["event"] == "reply")
        self.assertEqual(reply["text"], "I hear you.")

    async def test_audio_failure_keeps_the_reply(self):
        client = FakeClient([text_reply("Still here.")])

        def broken_synth(text, path):
            raise RuntimeError("no voice installed")

        session = self.make_session(client, voice=True, synthesize=broken_synth)

        async def action(live):
            await live.ask_local("Hello?")

        await session.run(action)
        events = self.events(session)
        audio = next(e for e in events if e["event"] == "audio_error")
        self.assertIn("no voice installed", audio["message"])
        reply = next(e for e in events if e["event"] == "reply")
        self.assertEqual(reply["text"], "Still here.")
        self.assertIsNone(reply["audio_file"])
        self.assertEqual(reply["audio_samples"], 0)
        self.assertEqual(self.played, [])

    async def test_streaming_pipeline_synthesizes_sentences_and_joins_audio(self):
        client = FakeStreamClient(["First sentence. ", "Second sentence."])
        played = []
        session = LocalLive(
            lambda: frame_bytes(),
            None,
            "pi",
            {"target": "display", "voice": True, "minutes": 5},
            0,
            2,
            settings_path=self.settings_path,
            client=client,
            play=played.append,
            runs_dir=self.runs,
        )
        synth_calls = []
        observed = {}
        client.hook = lambda acc: observed.setdefault(
            "partial", session.partial_path.read_text(encoding="utf-8")
            if session.partial_path.exists()
            else ""
        )

        def fake_synthesize(text, output, **kwargs):
            synth_calls.append(text)
            local_speech.write_wav(Path(output), b"\x00\x00" * 16000)
            return Path(output), {"engine": "chatterbox", "voice": "nova"}

        async def action(live):
            await live.ask_local("Hi.")

        with patch.object(local_speech, "synthesize_with_info", side_effect=fake_synthesize), \
             patch.object(local_speech, "warmup", return_value={}), \
             patch.object(local_speech, "warm_transcriber", return_value=True), \
             patch.object(local_speech, "shutdown", return_value=None):
            await session.run(action)
        # One first sentence streamed while the model kept going; partial.txt was
        # visible mid-stream and removed before the reply was logged.
        self.assertIn("First sentence.", observed.get("partial", ""))
        self.assertFalse(session.partial_path.exists())
        # Pipeline synthesized each sentence separately (overlapping generation)
        # and _say joined them into the normal speech-1.wav instead of resynthesis.
        self.assertEqual(synth_calls, ["First sentence.", "Second sentence."])
        audio = session.folder / "speech-1.wav"
        self.assertTrue(audio.is_file())
        self.assertAlmostEqual(local_speech.wav_seconds(audio), 2.0, places=2)
        self.assertEqual(played, [audio])
        events = self.events(session)
        reply = next(e for e in events if e["event"] == "reply")
        self.assertEqual(reply["text"], "First sentence. Second sentence.")
        self.assertEqual(reply["audio_file"], "speech-1.wav")
        self.assertEqual(reply["tts_engine"], "chatterbox")
        self.assertEqual(reply["audio_samples"], int(2.0 * RATE))

    async def test_dashboard_quick_button_alias_expands_to_a_prompt(self):
        client = FakeClient([text_reply("Explained.")])
        session = self.make_session(client)

        async def action(live):
            await live.ask_local("/explain")

        await session.run(action)
        content = client.calls[0]["messages"][-1]["content"]
        self.assertIn("Explain what is on screen", content[0]["text"])

    async def test_typed_session_without_voice_skips_synthesis(self):
        client = FakeClient([text_reply("Quiet reply.")])
        session = self.make_session(client, voice=False)

        async def action(live):
            await live.ask_local("Hello?")

        await session.run(action)
        self.assertEqual(self.synthesized, [])
        self.assertEqual(self.played, [])
        reply = next(e for e in self.events(session) if e["event"] == "reply")
        self.assertEqual(reply["text"], "Quiet reply.")
        self.assertIsNone(reply["audio_file"])


class LocalSpeechTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)

    def reset_faster_globals(self):
        old = (
            local_speech._FASTER_MODEL,
            local_speech._FASTER_KEY,
            local_speech._FASTER_INFO,
            local_speech._FASTER_DISABLED,
        )

        def restore():
            (
                local_speech._FASTER_MODEL,
                local_speech._FASTER_KEY,
                local_speech._FASTER_INFO,
                local_speech._FASTER_DISABLED,
            ) = old

        self.addCleanup(restore)
        local_speech._FASTER_MODEL = None
        local_speech._FASTER_KEY = None
        local_speech._FASTER_INFO = {}
        local_speech._FASTER_DISABLED = False

    def test_transcriber_prefers_gpu_turbo_with_accuracy_options(self):
        self.reset_faster_globals()
        loaded = []
        transcribe_calls = []

        class FakeModel:
            def __init__(self, name, device="cpu", compute_type="int8", **kwargs):
                loaded.append((name, device, compute_type, kwargs))

            def transcribe(self, audio, **kwargs):
                transcribe_calls.append(kwargs)
                return iter(
                    [
                        types.SimpleNamespace(text=" hey live "),
                        types.SimpleNamespace(text="what is on screen"),
                    ]
                ), {}

        local_speech.write_wav(
            self.folder / "clip.wav", b"\x00\x00" * 16000, rate=16000
        )
        env = {"WHISPER_MODEL": "", "WHISPER_DEVICE": "auto", "WHISPER_COMPUTE_TYPE": ""}
        with patch.dict(sys.modules, {"faster_whisper": types.SimpleNamespace(WhisperModel=FakeModel)}), \
             patch.dict(os.environ, env), \
             patch.object(local_speech, "_cuda_device_count", return_value=1), \
             patch.object(local_speech, "_register_cuda_dll_dirs", return_value=None):
            text = local_speech.transcribe_file(self.folder / "clip.wav")
        self.assertEqual(text, "hey live what is on screen")
        self.assertEqual(loaded[0][:3], ("large-v3-turbo", "cuda", "float16"))
        self.assertTrue(loaded[0][3].get("local_files_only"))
        call = transcribe_calls[0]
        self.assertEqual(call["language"], "en")
        self.assertTrue(call["vad_filter"])
        self.assertEqual(call["beam_size"], 5)
        self.assertFalse(call["condition_on_previous_text"])
        self.assertTrue(call["without_timestamps"])
        self.assertEqual(local_speech.transcriber_status()["model"], "large-v3-turbo")
        self.assertEqual(local_speech.transcriber_status()["device"], "cuda")

    def test_transcriber_falls_back_to_cpu_small_when_cuda_fails(self):
        self.reset_faster_globals()
        loaded = []

        class FakeModel:
            def __init__(self, name, device="cpu", compute_type="int8", **kwargs):
                loaded.append((name, device, compute_type))
                if device == "cuda":
                    raise RuntimeError("Library cublas64_12.dll is not found")

        env = {"WHISPER_MODEL": "", "WHISPER_DEVICE": "auto", "WHISPER_COMPUTE_TYPE": ""}
        with patch.dict(sys.modules, {"faster_whisper": types.SimpleNamespace(WhisperModel=FakeModel)}), \
             patch.dict(os.environ, env), \
             patch.object(local_speech, "_cuda_device_count", return_value=1), \
             patch.object(local_speech, "_register_cuda_dll_dirs", return_value=None):
            self.assertTrue(local_speech.warm_transcriber())
        self.assertEqual(
            loaded,
            [
                ("large-v3-turbo", "cuda", "float16"),
                ("large-v3-turbo", "cuda", "int8_float16"),
                ("small", "cpu", "int8"),
            ],
        )
        self.assertEqual(
            local_speech.transcriber_status(),
            {"model": "small", "device": "cpu", "compute_type": "int8", "disabled": False},
        )

    def test_transcriber_uses_cpu_small_without_cuda_and_honors_explicit_model(self):
        self.reset_faster_globals()
        loaded = []

        class FakeModel:
            def __init__(self, name, device="cpu", compute_type="int8", **kwargs):
                loaded.append((name, device, compute_type))

        env = {"WHISPER_MODEL": "", "WHISPER_DEVICE": "auto", "WHISPER_COMPUTE_TYPE": ""}
        with patch.dict(sys.modules, {"faster_whisper": types.SimpleNamespace(WhisperModel=FakeModel)}), \
             patch.dict(os.environ, env), \
             patch.object(local_speech, "_cuda_device_count", return_value=0):
            self.assertTrue(local_speech.warm_transcriber())
            self.assertEqual(loaded, [("small", "cpu", "int8")])
            self.assertTrue(local_speech.warm_transcriber("base"))
            self.assertEqual(loaded[-1], ("base", "cpu", "int8"))
        # WHISPER_DEVICE=cpu skips CUDA even when a GPU is reported.
        with patch.dict(os.environ, {"WHISPER_DEVICE": "cpu", "WHISPER_MODEL": ""}), \
             patch.object(local_speech, "_cuda_device_count", return_value=1):
            attempts = local_speech._whisper_attempts()
        self.assertTrue(all(device == "cpu" for _, device, _ in attempts))

    def test_write_wav_and_duration(self):
        path = self.folder / "a.wav"
        local_speech.write_wav(path, b"\x00\x00" * 8000, rate=16000)
        self.assertAlmostEqual(local_speech.wav_seconds(path), 0.5, places=3)
        self.assertEqual(local_speech.wav_seconds(self.folder / "missing.wav"), 0.0)

    def test_synthesize_rejects_empty_text(self):
        with self.assertRaises(ValueError):
            local_speech.synthesize("  ", self.folder / "a.wav")

    @unittest.skipUnless(
        os.name == "nt" and (shutil.which("powershell.exe") or shutil.which("powershell")),
        "Windows SAPI test",
    )
    def test_windows_sapi_synthesizes_a_wav(self):
        path = self.folder / "hello.wav"
        out, info = local_speech.synthesize_with_info(
            "Hello from the screen agent.", path, engine="sapi"
        )
        self.assertEqual(out, path)
        self.assertEqual(info["engine"], "sapi")
        self.assertTrue(path.is_file())
        self.assertGreater(path.stat().st_size, 44)
        self.assertGreater(local_speech.wav_seconds(path), 0.3)

    def test_clean_text_strips_markdown_but_keeps_paralinguistic_tags(self):
        cleaned = local_speech.clean_text(
            "## Done\n- Saved **notes** in `notes.md` [docs](http://example.test/x) "
            "https://example.test/y [chuckle]"
        )
        self.assertEqual(cleaned, "Done Saved notes in notes.md docs link [chuckle]")
        with self.assertRaises(ValueError):
            local_speech.clean_text("   ")

    def test_reference_voice_lookup_and_voice_lists(self):
        self.assertIsNone(local_speech.reference_voice_path(""))
        self.assertIsNone(local_speech.reference_voice_path("default"))
        nova = local_speech.reference_voice_path("nova")
        self.assertIsNotNone(nova)
        self.assertTrue(nova.is_file())
        with self.assertRaises(FileNotFoundError):
            local_speech.reference_voice_path("definitely-missing-voice")
        chatterbox = local_speech.list_voices("chatterbox")
        self.assertEqual(chatterbox[0]["id"], "default")
        self.assertIn("nova", [voice["id"] for voice in chatterbox])
        kokoro = local_speech.list_voices("kokoro")
        self.assertEqual(len(kokoro), 54)
        self.assertIn("Heart · US English · Female", [voice["label"] for voice in kokoro])

    def test_auto_engine_order_and_voice_routing(self):
        all_ready = {"chatterbox": True, "kokoro": True, "piper": False, "sapi": True}
        with patch.object(local_speech, "availability", return_value=all_ready):
            self.assertEqual(local_speech.resolve_engine("auto"), "chatterbox")
            self.assertEqual(local_speech.resolve_engine("kokoro"), "kokoro")
            with patch.object(
                local_speech,
                "availability",
                return_value={"chatterbox": False, "kokoro": False, "piper": False, "sapi": False},
            ):
                with self.assertRaises(local_speech.TTSError):
                    local_speech.resolve_engine("auto")
            with patch.object(
                local_speech,
                "availability",
                return_value={"chatterbox": False, "kokoro": False, "piper": False, "sapi": True},
            ):
                with self.assertRaises(local_speech.TTSError) as caught:
                    local_speech.resolve_engine("chatterbox")
                self.assertIn("not installed", str(caught.exception))

        calls = []

        def fake_chatterbox(text, output, voice, speed, timeout):
            calls.append(("chatterbox", voice))
            local_speech.write_wav(output, b"\x00\x00" * 8000, rate=16000)
            return {"engine": "chatterbox", "voice": voice or "default", "duration": 0.5}

        def fake_kokoro(text, output, voice, speed):
            calls.append(("kokoro", voice))
            local_speech.write_wav(output, b"\x00\x00" * 8000, rate=16000)
            return {"engine": "kokoro", "voice": voice, "duration": 0.5}

        with patch.object(local_speech, "availability", return_value=all_ready), \
             patch.object(local_speech, "_synthesize_chatterbox", side_effect=fake_chatterbox), \
             patch.object(local_speech, "_synthesize_kokoro", side_effect=fake_kokoro):
            # A Kokoro voice id under auto goes to Kokoro first.
            _, info = local_speech.synthesize_with_info(
                "Hello.", self.folder / "k.wav", engine="auto", voice="am_michael"
            )
            self.assertEqual(calls[-1], ("kokoro", "am_michael"))
            self.assertEqual(info["engine"], "kokoro")
            # A Chatterbox reference clip goes to Chatterbox first.
            _, info = local_speech.synthesize_with_info(
                "Hello.", self.folder / "c.wav", engine="auto", voice="nova"
            )
            self.assertEqual(calls[-1], ("chatterbox", "nova"))
            self.assertEqual(info["engine"], "chatterbox")
            # Empty voice uses the first engine in auto order.
            _, info = local_speech.synthesize_with_info(
                "Hello.", self.folder / "d.wav", engine="auto", voice=""
            )
            self.assertEqual(info["engine"], "chatterbox")

    def test_auto_falls_back_when_an_engine_fails(self):
        ready = {"chatterbox": True, "kokoro": True, "piper": False, "sapi": True}

        def broken(*args, **kwargs):
            raise RuntimeError("cuda out of memory")

        def fake_kokoro(text, output, voice, speed):
            local_speech.write_wav(output, b"\x00\x00" * 8000, rate=16000)
            return {"engine": "kokoro", "voice": voice, "duration": 0.5}

        with patch.object(local_speech, "availability", return_value=ready), \
             patch.object(local_speech, "_synthesize_chatterbox", side_effect=broken), \
             patch.object(local_speech, "_synthesize_kokoro", side_effect=fake_kokoro) as kokoro:
            _, info = local_speech.synthesize_with_info(
                "Hello.", self.folder / "fallback.wav", engine="auto", voice=""
            )
        kokoro.assert_called_once()
        self.assertEqual(info["engine"], "kokoro")
        self.assertEqual(info["fallback_from"], "chatterbox")
        self.assertIn("cuda out of memory", info["fallback_error"])

    def test_explicit_engine_failure_does_not_fall_back(self):
        ready = {"chatterbox": True, "kokoro": True, "piper": False, "sapi": True}
        with patch.object(local_speech, "availability", return_value=ready), \
             patch.object(local_speech, "_synthesize_chatterbox", side_effect=RuntimeError("nope")), \
             patch.object(local_speech, "_synthesize_kokoro") as kokoro:
            with self.assertRaises(local_speech.TTSError) as caught:
                local_speech.synthesize_with_info(
                    "Hello.", self.folder / "x.wav", engine="chatterbox"
                )
        self.assertIn("nope", str(caught.exception))
        kokoro.assert_not_called()

    def test_chatterbox_worker_protocol_round_trip_error_and_restart(self):
        script = self.folder / "fake_worker.py"
        script.write_text(
            "import json, sys\n"
            "for line in sys.stdin:\n"
            "    req = json.loads(line)\n"
            "    cmd = req.get('cmd')\n"
            "    if cmd == 'die': sys.exit(4)\n"
            "    if cmd == 'boom':\n"
            "        print(json.dumps({'ok': False, 'error': 'boom'}), flush=True); continue\n"
            "    print(json.dumps({'ok': True, 'echo': req}), flush=True)\n",
            encoding="utf-8",
        )
        worker = local_speech._ChatterboxWorker()
        worker.log_path = self.folder / "worker.log"
        with patch.object(local_speech, "TTS_WORKER", script), \
             patch.object(local_speech, "worker_python", return_value=Path(os.sys.executable)):
            try:
                answer = worker.request({"cmd": "ping", "n": 1}, timeout=10)
                self.assertEqual(answer["echo"]["cmd"], "ping")
                with self.assertRaises(local_speech.TTSError) as caught:
                    worker.request({"cmd": "boom"}, timeout=10)
                self.assertIn("boom", str(caught.exception))
                # The worker stays alive after a reported error.
                self.assertEqual(worker.request({"cmd": "ping"}, timeout=10)["echo"]["cmd"], "ping")
                with self.assertRaises(local_speech.TTSError) as caught:
                    worker.request({"cmd": "die"}, timeout=10)
                self.assertIn("exited", str(caught.exception))
                # A dead worker is restarted on the next request.
                self.assertEqual(worker.request({"cmd": "ping"}, timeout=10)["echo"]["cmd"], "ping")
            finally:
                worker._kill()

    def test_microphone_segments_loud_speech_between_silence(self):
        heard = []
        mic = local_speech.Microphone(heard.append, threshold=350)
        block = mic.block * 2  # bytes of int16 samples
        quiet = b"\x00" * block
        loud = (1000).to_bytes(2, "little", signed=True) * (block // 2)

        def feed(pcm):
            mic._callback(pcm, mic.block, None, None)

        for _ in range(3):
            feed(quiet)
        self.assertEqual(heard, [])
        feed(loud)  # first loud block arms
        feed(loud)  # second loud block starts the utterance
        self.assertEqual(heard, [])
        for _ in range(8):
            feed(quiet)
        self.assertEqual(len(heard), 1)
        self.assertGreaterEqual(len(heard[0]), block * 8)
        self.assertGreater(local_speech.Microphone._rms(loud), 350)
        self.assertEqual(local_speech.Microphone._rms(quiet), 0)
        # Muted input is dropped, and the next utterance still works.
        mic.muted = True
        feed(loud)
        feed(loud)
        feed(quiet)
        self.assertEqual(len(heard), 1)
        mic.muted = False
        feed(loud)
        feed(loud)
        for _ in range(8):
            feed(quiet)
        self.assertEqual(len(heard), 2)

    def test_microphone_stop_without_start_is_safe(self):
        mic = local_speech.Microphone(lambda pcm: None)
        mic.stop()
        self.assertIsNone(mic.stream)


class PlatformTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows process launch test")
    def test_windows_cmd_launcher_is_wrapped_for_cmd_exe(self):
        with patch("pi_mode.shutil.which", return_value=r"C:\npm\pi.CMD"):
            command = pi_mode.launch_command(["pi", "--mode", "rpc"])
        self.assertEqual(command[:4], ["cmd.exe", "/d", "/s", "/c"])
        self.assertIn("pi.CMD", command[4])
        self.assertIn("--mode rpc", command[4])
        with patch("pi_mode.shutil.which", return_value=r"C:\bin\fake_pi.exe"):
            self.assertEqual(
                pi_mode.launch_command(["fake_pi", "--mode", "rpc"]),
                [r"C:\bin\fake_pi.exe", "--mode", "rpc"],
            )

    def test_pi_command_adds_provider_only_when_a_model_is_set(self):
        with patch.dict(os.environ, {"PI_AGENT_MODEL": "", "PI_AGENT_PROVIDER": ""}):
            self.assertNotIn("--model", pi_mode.pi_command("scout", Path("/tmp/s")))
        with patch.dict(
            os.environ,
            {
                "PI_AGENT_MODEL": "auto/best-free",
                "PI_AGENT_PROVIDER": "omniroute",
            },
        ):
            command = pi_mode.pi_command("scout", Path("/tmp/s"))
        self.assertEqual(command[command.index("--provider") + 1], "omniroute")
        self.assertEqual(command[command.index("--model") + 1], "auto/best-free")

    def test_agent_helpers_avoid_macos_helpers_on_windows(self):
        import agent

        self.assertEqual(agent.select_window("display"), None)
        if os.name == "nt":
            with self.assertRaises(RuntimeError):
                agent.calculator("window")
            with self.assertRaises(RuntimeError):
                agent.select_window("calculator")
            self.assertIsInstance(agent.list_windows_windows(), str)
            with self.assertRaisesRegex(RuntimeError, "not available on Windows"):
                asyncio.run(agent.demo(None))
            from agent import options

            self.assertEqual(options().parse_args(["live", "display"]).agents, "pi")


if __name__ == "__main__":
    unittest.main()
