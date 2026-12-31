"""Fold a run's events.jsonl into the state the dashboard shows.

No file access and no clock in here. The caller passes events in order and
says what time it is, so a live run and a recorded run fold the same way.
"""

import json
from collections import Counter, deque

# Dollars per minute of a GPT-Live session.
# GPT-Live per minute: $0.05 active audio, $0.07 active audio and video, $0.02 standby.
LIVE_RATES = {"audio": 0.05, "video": 0.02, "standby": 0.02}
ACTIVE_RATE = LIVE_RATES["audio"] + LIVE_RATES["video"]
STANDBY_SHARE = (
    LIVE_RATES["standby"] / LIVE_RATES["audio"]
)  # how the server counts standby time

# Dollars per 1M tokens, keyed by backend model. A model that is not listed is
# shown as "price unknown". Nothing is guessed.
PRICES = {
    "gpt-6.3-astra": {
        "input": 8.0,
        "cached": 0.40,
        "cache_write": 10.0,
        "output": 40.0,
    },
    "gpt-6-luna": {"input": 0.10, "cached": 0.01, "cache_write": 0.125, "output": 0.50},
}
# Free models through OmniRoute: anything tagged ":free" or routed by "auto/".
FREE_PRICE = {"input": 0.0, "cached": 0.0, "cache_write": 0.0, "output": 0.0}


def price_for(model):
    """Dollars per 1M tokens for a backend model. None means price unknown."""
    if not isinstance(model, str) or not model:
        return None
    if model in PRICES:
        return PRICES[model]
    name = model.lower()
    if ":free" in name or name.startswith("auto/"):
        return FREE_PRICE
    return None

DONE = ("response.completed", "response.done")
SPEAKING = 2.0  # seconds a speaker counts as speaking after a transcript delta
JOIN = 2.5  # deltas closer than this join one line of speech
TRAIL = 1.0  # late fragments of the person's transcript arrive within this
WINDOW = 90  # seconds of timeline sent to the page
QUIET = {"stats", "reply", "config"}  # counted, but not shown in the stream
# Steps of a backend response that a Server row leaves out. They are still counted. The
# Backend and Tool rows already show the arguments of a tool call.
STEPS = {
    "in_progress",
    "output_item.added",
    "output_item.done",
    "content_part.added",
    "content_part.done",
    "function_call_arguments.done",
}


FULL = 4000  # the event stream shows whole messages. This only stops a runaway line.


def clip(text, size=120):
    text = " ".join(str(text if text is not None else "").split())
    return text if len(text) <= size else text[: size - 1] + "…"


def whole(text, size=FULL):
    """A whole message for the event stream. Line breaks stay. Blank lines and runs of
    spaces do not."""
    lines = (" ".join(line.split()) for line in str(text or "").splitlines())
    text = "\n".join(line for line in lines if line)
    return text if len(text) <= size else text[: size - 1] + "…"


def raw_text(parts):
    """A burst of server events as text. An event that carried something gets its own
    line with what it carried. The ones that did not share a line."""
    lines, bare = [], []
    for kind, count, said in parts:
        name = kind if count == 1 else f"{kind} ×{count}"
        if said:
            if bare:
                lines.append(", ".join(bare))
                bare = []
            lines.append(f"{name}: {said}")
        else:
            bare.append(name)
    if bare:
        lines.append(", ".join(bare))
    return "\n".join(lines)


def brief(value, size=120):
    """One line for a tool's arguments or result."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return clip(value, size)
    if isinstance(value, dict):
        parts = []
        for key, item in value.items():
            if item is None or item == "" or item == []:
                continue
            if isinstance(item, (dict, list)):
                item = f"{len(item)} items"
            parts.append(f"{key}={item}")
        return clip(", ".join(parts), size)
    return clip(value, size)


def response_cost(usage, price):
    """Dollars for one backend response."""
    details = usage.get("input_tokens_details") or {}
    cached = details.get("cached_tokens") or 0
    write = details.get("cache_write_tokens") or 0
    fresh = max(0, (usage.get("input_tokens") or 0) - cached - write)
    output = usage.get("output_tokens") or 0
    return (
        fresh * price["input"]
        + cached * price["cached"]
        + write * price["cache_write"]
        + output * price["output"]
    ) / 1_000_000


def ts_type(schema):
    """A JSON Schema fragment written as a TypeScript type."""
    if not isinstance(schema, dict):
        return "unknown"
    if "enum" in schema:
        return " | ".join(json.dumps(value) for value in schema["enum"])
    kind = schema.get("type")
    if isinstance(kind, list):
        return " | ".join(ts_type({**schema, "type": one}) for one in kind)
    if kind == "array":
        inner = ts_type(schema.get("items") or {})
        return f"({inner})[]" if " | " in inner else f"{inner}[]"
    if kind == "object":
        fields = schema.get("properties") or {}
        required = set(schema.get("required") or [])
        inside = "; ".join(
            f"{name}{'' if name in required else '?'}: {ts_type(field)}"
            for name, field in fields.items()
        )
        return f"{{ {inside} }}" if inside else "{}"
    plain = {"string": "string", "integer": "number", "number": "number"}
    return plain.get(kind) or (
        "boolean" if kind == "boolean" else "null" if kind == "null" else "unknown"
    )


def definitions(config):
    """The tools of both models as function definitions: GPT-Live's built-in delegate, then
    the backend model's tools with their parameters and what each returns."""
    groups = []
    if config.get("delegation"):
        groups.append(
            {
                "owner": "model",
                "title": f"{config.get('live_model') or 'GPT-Live'}, built in",
                "note": "Its only tool. OpenAI does not document its arguments.",
                "tools": [
                    {
                        "name": "delegate",
                        "about": "Hands the request to the backend model and speaks its answer.",
                        "params": [
                            {
                                "name": "request",
                                "type": "string",
                                "optional": False,
                                "about": "What the person asked, in GPT-Live's words.",
                            }
                        ],
                        "returns": "string",
                    }
                ],
            }
        )
    specs = config.get("tool_specs")
    tools = []
    for spec in specs or []:
        schema = spec.get("parameters") or {}
        required = set(schema.get("required") or [])
        tools.append(
            {
                "name": spec.get("name"),
                "about": spec.get("description") or "",
                "params": [
                    {
                        "name": name,
                        "type": ts_type(field),
                        "optional": name not in required,
                        "about": (field or {}).get("description") or "",
                    }
                    for name, field in (schema.get("properties") or {}).items()
                ],
                "returns": spec.get("returns") or "unknown",
            }
        )
    if not specs:
        # Runs recorded before tool specs were logged only carry the names.
        tools = [
            {"name": name, "about": "", "params": None, "returns": None}
            for name in config.get("tools") or []
        ]
    if tools:
        groups.append(
            {
                "owner": "backend",
                "title": f"{config.get('backend_model') or 'backend model'}, run by live.py",
                "note": "A failed call returns { error: string }."
                if specs
                else "This run did not record parameters.",
                "tools": tools,
            }
        )
    types = [
        {"name": name, "body": body}
        for name, body in (config.get("types") or {}).items()
    ]
    return {
        "groups": groups,
        "types": types,
        "count": sum(len(g["tools"]) for g in groups),
    }


def spread(values):
    """Last, average and longest of a list of seconds."""
    if not values:
        return {"n": 0, "last": None, "avg": None, "max": None, "recent": []}
    return {
        "n": len(values),
        "last": round(values[-1], 3),
        "avg": round(sum(values) / len(values), 3),
        "max": round(max(values), 3),
        "recent": [round(v, 3) for v in values[-16:]],
    }


class Fold:
    def __init__(self, backend_model=None):
        # Runs recorded before the config event do not name the backend model.
        # The caller may state it. It is then marked as assumed.
        self.assumed_backend = backend_model
        self.config = {}
        self.count = 0
        self.last_t = 0.0
        self.counts = Counter()
        self.live_model = None
        self.started = None
        self.ended = None
        self.error = None
        self.usage = None  # the server's own count of billed seconds
        self.standby = False  # True between session.paused and session.resumed
        self.pauses = 0
        self.usage_t = 0.0
        self.usage_final = False
        self.context_ratio = None  # share of GPT-Live's context window in use
        self.frames = 0
        self.samples = 0
        self.tokens = {
            "input": 0,
            "cached": 0,
            "cache_write": 0,
            "output": 0,
            "reasoning": 0,
        }
        self.responses = 0
        self.backend_cost = 0.0
        self.last_response = None
        self.delegations = []
        self.requested = False  # a tool was asked for since the last response
        self.reopenable = None  # delegation closed by the latest response
        self.tools = []
        self.open_calls = {}
        self.agents = {}
        self.voice = []
        self.waiting_since = None  # the person's last word, until the model speaks
        self.last_in = None
        self.last_out = None
        self.speech = {"person": [], "model": []}
        self.stream = deque(maxlen=200)

    # ---- folding ----

    def add(self, event):
        name = str(event.get("event") or "unknown")
        try:
            t = float(event.get("t") or 0)
        except (TypeError, ValueError):
            t = self.last_t
        self.count += 1
        self.last_t = max(self.last_t, t)
        # Backend stream events arrive wrapped as response.event:<type>.
        raw = str(event.get("type")).replace("response.event:", "")
        self.counts[f"raw {raw}" if name == "raw" else name] += 1

        if name == "config":
            self.config = {k: v for k, v in event.items() if k not in ("t", "event")}
            self.live_model = self.config.get("live_model") or self.live_model
        elif name == "session.started":
            self.started = t
            self.live_model = event.get("model") or self.live_model
            self.line(t, "session", f"session started on {self.live_model or '?'}")
        elif name == "prompt":
            self.frames = max(self.frames, event.get("frames") or 0)
            self.line(
                t, "session", f"typed question sent as speech ({event.get('name')})"
            )
        elif name == "session.input_transcript.delta":
            self.last_in = t
            # A transcript fragment that lands just after the model began its
            # reply is the tail of the turn already answered, not a new turn.
            if self.last_out is None or t - self.last_out > TRAIL:
                self.waiting_since = t
            self.say(t, "person", event.get("delta") or "")
        elif name == "session.output_transcript.delta":
            if self.waiting_since is not None:
                if 0 <= t - self.waiting_since <= 60:
                    self.voice.append(t - self.waiting_since)
                self.waiting_since = None
            self.last_out = t
            self.say(t, "model", event.get("delta") or "")
        elif name == "session.delegation.created":
            self.delegations.append(
                {
                    "t": t,
                    "id": event.get("id"),
                    "done": None,
                    "responses": 0,
                    "tools": 0,
                }
            )
            self.reopenable = None
            self.line(t, "backend", "handed to the backend model")
        elif name == "tool_call":
            self.tool_call(t, event)
        elif name == "tool":
            self.tool_result(t, event)
        elif name in DONE:
            self.response(
                t,
                event.get("usage") or {},
                event.get("delegation"),
                event.get("text"),
                event.get("calls"),
            )
        elif name == "agent_update":
            # The status is the outcome: finished, failed or needs input.
            agent, status = event.get("agent"), event.get("status")
            self.agent(t, agent, status, event.get("text"))
            self.line(
                t, "agent", f"agent {agent} {status}: {clip(event.get('text'), FULL)}"
            )
        elif name == "stats":
            self.frames = event.get("frames") or self.frames
            self.samples = event.get("samples") or self.samples
        elif name == "reply":
            self.samples = max(self.samples, event.get("audio_samples") or 0)
        elif name == "session.usage.updated":
            # Sent by the server about every 15 seconds.
            if isinstance(event.get("usage"), dict):
                self.usage, self.usage_t = event["usage"], t
            if isinstance(event.get("context_ratio"), (int, float)):
                self.context_ratio = event["context_ratio"]
        elif name in ("session.paused", "session.resumed") or (
            name == "raw" and event.get("type") in ("session.paused", "session.resumed")
        ):
            # Standby is billed at the lower rate until speech wakes the session.
            self.standby = (event.get("type") or name) == "session.paused"
            self.pauses += self.standby
            rate = LIVE_RATES["standby"] if self.standby else ACTIVE_RATE
            what = "standby started" if self.standby else "active again"
            self.line(t, "session", f"{what}: billed ${rate:.2f} a minute")
        elif name == "raw":
            # The backend sends a burst of these per response. One line per burst.
            kind = str(event.get("type")).replace("response.event:response.", "")
            said = clip(event.get("detail"), 600)
            if kind == "output_text.done":
                kind, said = "text", said.removeprefix("text=")
            last = self.stream[-1] if self.stream else None
            joins = last and last["kind"] == "raw" and t - last["last"] <= JOIN
            if kind in STEPS:
                if joins:
                    last["last"] = t  # the burst is still going
                return
            if joins:
                parts = last["parts"]
                if parts[-1][0] == kind and parts[-1][2] == said:
                    parts[-1][1] += 1
                else:
                    parts.append([kind, 1, said])
            else:
                self.line(t, "raw", "")
                last = self.stream[-1]
                parts = last["parts"] = [[kind, 1, said]]
            last["last"] = t
            last["text"] = raw_text(parts)
        elif name == "error":
            self.error = clip(event.get("message") or "The session failed.", 300)
            self.line(t, "error", self.error)
        elif name == "session.closed":
            if isinstance(event.get("usage"), dict):
                self.usage, self.usage_t, self.usage_final = event["usage"], t, True
            self.ended = t if self.ended is None else self.ended
            self.line(t, "session", "session closed by the server")
        elif name == "stopped":
            self.frames = event.get("frames") or self.frames
            self.samples = event.get("samples") or self.samples
            self.ended = t if self.ended is None else self.ended
            self.line(t, "session", "app stopped")
        else:
            fields = {k: v for k, v in event.items() if k not in ("t", "event")}
            self.line(t, "other", f"{name} {brief(fields, 300)}".strip())

    def line(self, t, kind, text, meta=None):
        """One row of the event stream. The meta is shown dimmed after the text."""
        self.stream.append({"t": round(t, 2), "kind": kind, "text": text, "meta": meta})

    def say(self, t, who, delta):
        spans = self.speech[who]
        if spans and t - spans[-1]["b"] <= JOIN:
            span = spans[-1]
            # A new sentence after a pause often arrives without a leading space.
            if t - span["b"] >= 0.8 and delta[:1].isalnum():
                delta = " " + delta
            span["b"] = t
            span["line"]["text"] += delta
            span["text"] = span["line"]["text"]
        else:
            self.line(t, who, delta)
            spans.append({"a": t, "b": t, "text": delta, "line": self.stream[-1]})

    def waiting(self):
        """The oldest delegation that has not had its final response."""
        return next((d for d in self.delegations if d["done"] is None), None)

    def tool_call(self, t, event):
        entry = {
            "t": t,
            "name": event.get("name"),
            "arguments": event.get("arguments"),
            "call_id": event.get("call_id"),
            "state": "running",
            "result": None,
            "ms": None,
            "end": None,
        }
        self.tools.append(entry)
        if entry["call_id"] is not None:
            self.open_calls[entry["call_id"]] = entry
        self.requested = True
        if delegation := self.waiting():
            delegation["tools"] += 1
        self.line(
            t, "tool", f"{entry['name']} called: {brief(entry['arguments'], 400)}"
        )

    def tool_result(self, t, event):
        entry = self.open_calls.pop(event.get("call_id"), None)
        if entry is None:
            # A run recorded before tool_call existed. The start is unknown.
            entry = {
                "t": t,
                "name": event.get("name"),
                "arguments": event.get("arguments"),
                "call_id": event.get("call_id"),
                "ms": None,
            }
            self.tools.append(entry)
            if self.reopenable and self.reopenable is self.delegations[-1]:
                # The response before this result asked for the tool, so it was
                # not the final one after all.
                self.reopenable["done"] = None
                self.reopenable = None
            else:
                self.requested = True
            if delegation := self.waiting():
                delegation["tools"] += 1
        else:
            entry["ms"] = round((t - entry["t"]) * 1000)
        if isinstance(event.get("ms"), (int, float)):
            entry["ms"] = round(event["ms"])
        result = event.get("result")
        failed = isinstance(result, dict) and bool(result.get("error"))
        entry.update(result=result, end=t, state="error" if failed else "ok")
        self.learn(t, result)
        took = f" in {entry['ms']} ms" if entry["ms"] is not None else ""
        self.line(
            t,
            "error" if failed else "tool",
            f"{entry['name']} returned{took}: {brief(result, 400)}",
        )

    def response(self, t, usage, delegation_id=None, text=None, calls=None):
        details = usage.get("input_tokens_details") or {}
        self.responses += 1
        self.tokens["input"] += usage.get("input_tokens") or 0
        self.tokens["cached"] += details.get("cached_tokens") or 0
        self.tokens["cache_write"] += details.get("cache_write_tokens") or 0
        self.tokens["output"] += usage.get("output_tokens") or 0
        self.tokens["reasoning"] += (usage.get("output_tokens_details") or {}).get(
            "reasoning_tokens"
        ) or 0
        price = price_for(self.backend_model())
        cost = response_cost(usage, price) if price is not None else None
        if cost is not None:
            self.backend_cost += cost
        self.last_response = {
            "t": round(t, 2),
            "input": usage.get("input_tokens") or 0,
            "output": usage.get("output_tokens") or 0,
            "cost": None if cost is None else round(cost, 4),
        }
        self.reopenable = None
        # Pair by id when the run has ids. Older runs fall back to the oldest
        # delegation that is still waiting.
        delegation = None
        if delegation_id is not None:
            delegation = next(
                (d for d in self.delegations if d["id"] == delegation_id), None
            )
        delegation = delegation or self.waiting()
        if delegation:
            delegation["responses"] += 1
            if self.requested:
                self.requested = False
                delegation["done"] = None
            else:
                delegation["done"] = t
                self.reopenable = delegation
        spent = "" if cost is None else f", ${cost:.4f}"
        # What the backend wrote. A response that only asks for a tool has no text,
        # and runs recorded before the text was logged have neither.
        asked = "\n".join(
            # Newer runs log each call with its arguments, older ones the name only.
            f"asks for {call.get('name')}: {brief(call.get('arguments'), 600)}"
            if isinstance(call, dict)
            else f"asks for {call}"
            for call in calls or []
        )
        self.line(
            t,
            "backend",
            whole(text) or asked or "backend response",
            f"{usage.get('input_tokens') or 0:,} in, "
            f"{usage.get('output_tokens') or 0:,} out{spent}",
        )

    def agent(self, t, name, status, detail=None, **facts):
        if not name:
            return
        record = self.agents.setdefault(str(name), {"name": str(name), "detail": ""})
        record["t"] = round(t, 2)
        if status:
            record["status"] = str(status)
        if detail:
            record["detail"] = clip(detail, 140)
        record.update({k: v for k, v in facts.items() if v is not None})

    def learn(self, t, result):
        """Agent tools return the agents they touched."""
        if not isinstance(result, dict):
            return
        many = result.get("agents")
        listed = set()
        for item in many if isinstance(many, list) else [result]:
            if not isinstance(item, dict):
                continue
            name = item.get("agent") or item.get("name")
            if not isinstance(name, str):
                continue
            listed.add(name)
            if item.get("deleted"):
                # Its pane is closed, so it leaves the panel. The tool call stays in Tool calls.
                self.agents.pop(name, None)
                continue
            status = item.get("status")
            detail = (
                item.get("last_message") or item.get("delivery") or item.get("task")
            )
            cost = item.get("cost_usd")
            self.agent(
                t,
                name,
                status,
                detail,
                kind=item.get("kind"),
                voice=item.get("started_by_voice"),
                workspace=item.get("workspace"),
                model=item.get("model"),
                cost=cost if isinstance(cost, (int, float)) else None,
            )
        if isinstance(many, list):
            # A list names every agent that exists. Ones it leaves out are gone.
            for name, record in list(self.agents.items()):
                if name not in listed:
                    del self.agents[name]

    # ---- reading ----

    def backend_model(self):
        return self.config.get("backend_model") or self.assumed_backend

    def state(self, lost=False):
        if self.error:
            return "failed"
        if self.ended is not None:
            return "closed"
        if lost:
            return "stalled"
        if self.standby:
            return "standby"
        return "live" if self.started is not None else "connecting"

    def live_cost(self, end):
        """Billed time and cost of GPT-Live so far.

        The server counts active time in real seconds. It counts standby at 0.4 of real time,
        which is the standby price over the audio price: in run 20261221-114117, 28.5 seconds
        of standby came back as paused_seconds 11. So standby is turned back into real seconds
        here and priced at the standby rate, which matches the published price per minute.
        """
        if self.usage and "active_seconds" in self.usage:
            active = self.usage.get("active_seconds") or 0
            paused = (self.usage.get("paused_seconds") or 0) / STANDBY_SHARE
            if not self.usage_final:
                # The server reports every 15 seconds. Count on from its figure, at the
                # rate that is being billed right now.
                extra = max(0.0, end - self.usage_t)
                active, paused = (
                    (active, paused + extra)
                    if self.standby
                    else (active + extra, paused)
                )
        else:
            active = max(0.0, end - self.started) if self.started is not None else 0.0
            paused = 0.0
        return {
            "audio": active / 60 * LIVE_RATES["audio"],
            "video": active / 60 * LIVE_RATES["video"],
            "standby": paused / 60 * LIVE_RATES["standby"],
            "seconds": round(active + paused, 1),
            "active_seconds": round(active, 1),
            "paused_seconds": round(paused, 1),
        }

    def snapshot(self, now=None, lost=False):
        """Everything the page shows. `now` is in the run's own seconds."""
        running = self.ended is None and not self.error and not lost
        end = max(now, self.last_t) if running and now is not None else self.last_t
        if self.ended is not None:
            end = max(self.ended, self.last_t)
        config = self.config
        rate = config.get("rate") or 48000

        person = running and self.last_in is not None and end - self.last_in <= SPEAKING
        model = (
            running and self.last_out is not None and end - self.last_out <= SPEAKING
        )
        backend = running and self.waiting() is not None
        tool = running and bool(self.open_calls)
        label = (
            "tool running"
            if tool
            else "delegating to backend"
            if backend
            else "model speaking"
            if model
            else "person speaking"
            if person
            else "idle"
            if running
            else self.state(lost)
        )

        local_loop = bool(config.get("local_loop"))
        live = self.live_cost(end)
        if local_loop:
            # The local free loop bills nothing for GPT-Live; only the backend counts.
            live = {
                "audio": 0.0,
                "video": 0.0,
                "standby": 0.0,
                "seconds": live["seconds"],
                "active_seconds": live["active_seconds"],
                "paused_seconds": live["paused_seconds"],
            }
        live_total = live["audio"] + live["video"] + live["standby"]
        model_name = self.backend_model()
        priced = price_for(model_name) is not None
        backend_total = self.backend_cost if priced else None
        total = live_total + (backend_total or 0)
        minutes = live["seconds"] / 60

        durations = [
            d["done"] - d["t"] for d in self.delegations if d["done"] is not None
        ]
        tool_times = [x["ms"] / 1000 for x in self.tools if x["ms"] is not None]
        start = max(0.0, end - WINDOW)

        def lane(spans):
            out = []
            for span in spans:
                b = end if span["b"] is None else span["b"]
                if b >= start:
                    out.append(
                        {
                            "a": round(max(span["a"], start), 2),
                            "b": round(b, 2),
                            "text": clip(span.get("text"), 160),
                            "open": span["b"] is None and running,
                        }
                    )
            return out[-80:]

        limit = config.get("minutes")
        tokens = self.tokens
        return {
            "session": {
                "state": self.state(lost),
                "live_model": self.live_model,
                "local_loop": local_loop,
                "provider": config.get("provider"),
                "clock": round(end, 1),
                "wall": config.get("wall"),
                "frames": self.frames,
                "fps": round(self.frames / end, 1) if end > 0 else None,
                "audio_seconds": round(self.samples / rate, 1),
                "limit_seconds": limit * 60
                if isinstance(limit, (int, float))
                else None,
                "events": self.count,
                "error": self.error,
                "context_ratio": self.context_ratio,
            },
            "modes": {
                "agent_mode": config.get("agent_mode"),
                "delegation": config.get("delegation"),
                "input": None
                if "voice" not in config
                else "voice and typed"
                if config["voice"]
                else "typed",
                "target": config.get("target"),
                "provider": config.get("provider"),
                "local_loop": local_loop,
                "tts_engine": config.get("tts_engine"),
                "tts_voice": config.get("tts_voice"),
                "tts_speed": config.get("tts_speed"),
                "tools": config.get("tools") or [],
                "definitions": definitions(config),
                "has_config": any(
                    key in config
                    for key in (
                        "agent_mode",
                        "delegation",
                        "voice",
                        "target",
                        "provider",
                        "local_loop",
                    )
                ),
            },
            "activity": {
                "person": bool(person),
                "model": bool(model),
                "backend": bool(backend),
                "tool": bool(tool),
                "label": label,
            },
            "times": {
                "voice": spread(self.voice),
                "delegation": spread(durations),
                "tool": spread(tool_times),
            },
            "tools": [
                {
                    "t": round(x["t"], 2),
                    "name": x["name"],
                    "arguments": brief(x["arguments"], 200),
                    "result": brief(x["result"], 200)
                    if x["state"] != "running"
                    else "",
                    "ms": x["ms"]
                    if x["state"] != "running"
                    else round((end - x["t"]) * 1000)
                    if running
                    else None,
                    # A call still open when the run ended never got a result.
                    "state": x["state"]
                    if running or x["state"] != "running"
                    else "unfinished",
                }
                for x in self.tools[-40:]
            ],
            "backend": {
                "model": model_name,
                "assumed": bool(model_name)
                and bool(
                    config.get("backend_model_assumed")
                    or not config.get("backend_model")
                ),
                "effort": config.get("reasoning_effort"),
                "priced": priced,
                "responses": self.responses,
                "tokens": dict(tokens),
                "cache_hit": round(tokens["cached"] / tokens["input"], 3)
                if tokens["input"]
                else None,
                "last": self.last_response,
            },
            "cost": {
                "live": round(live_total, 4),
                "audio": round(live["audio"], 4),
                "video": round(live["video"], 4),
                "standby": round(live["standby"], 4),
                "active_seconds": live["active_seconds"],
                "paused_seconds": live["paused_seconds"],
                "local_loop": local_loop,
                "active_rate": 0 if local_loop else ACTIVE_RATE,
                "standby_rate": 0 if local_loop else LIVE_RATES["standby"],
                # What is being billed right now: active, standby, or nothing once it
                # ended or when GPT-Live runs through the free local loop.
                "billing": None
                if local_loop or not running
                else "standby"
                if self.standby
                else "active",
                "standby_after": config.get("standby_seconds"),
                "seconds": live["seconds"],
                "backend": None if backend_total is None else round(backend_total, 4),
                "total": round(total, 4),
                "per_minute": round(total / minutes, 3) if minutes >= 0.25 else None,
            },
            # Started by voice first.
            "agents": sorted(self.agents.values(), key=lambda a: not a.get("voice")),
            "timeline": {
                "start": round(start, 2),
                "end": round(start + WINDOW, 2),
                "now": round(end, 2),
                "person": lane(self.speech["person"]),
                "model": lane(self.speech["model"]),
                "backend": lane(
                    [
                        {
                            "a": d["t"],
                            "b": d["done"],
                            "text": f"{d['responses']} responses, {d['tools']} tools",
                        }
                        for d in self.delegations
                    ]
                ),
                "tool": lane(
                    [
                        {
                            "a": x["t"],
                            "b": None if x["state"] == "running" else x["end"],
                            "text": x["name"],
                        }
                        for x in self.tools
                    ]
                ),
            },
            "stream": [
                {
                    "t": s["t"],
                    "kind": s["kind"],
                    "text": whole(s["text"]),
                    "meta": s.get("meta"),
                }
                for s in list(self.stream)[-70:]
            ],
            "counts": self.counts.most_common(14),
            "replay": config.get("replay"),
        }


def fold(events, backend_model=None):
    state = Fold(backend_model)
    for event in events:
        state.add(event)
    return state
