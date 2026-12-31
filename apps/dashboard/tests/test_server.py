import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
import urllib.error
import urllib.request
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import server as dashboard_server
from server import (
    LOG,
    SETTINGS_DEFAULTS,
    Dashboard,
    SettingsError,
    Tail,
    fetch_models,
    find_runs,
    normalise_model,
    read_settings,
    replay,
    resolve,
    validate_patch,
    write_settings,
)

FIXTURES = HERE.parent / "fixtures"


def write(path, *events, mode="w"):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open(mode, encoding="utf-8") as f:
        for event in events:
            f.write(json.dumps(event) + "\n")


class RunFolderTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def run_log(self, name, *events, age=0):
        log = self.root / name / LOG
        write(log, *events)
        stamp = time.time() - age
        os.utime(log, (stamp, stamp))
        return log

    def test_newest_run_comes_first_and_empty_folders_are_skipped(self):
        self.run_log("20260101-000000", {"t": 0, "event": "session.started"}, age=50)
        self.run_log("20260102-000000", {"t": 0, "event": "session.started"}, age=5)
        (self.root / "20260103-000000").mkdir()
        runs = find_runs([self.root, self.root / "missing"])
        self.assertEqual(
            [r["id"] for r in runs], ["20260102-000000", "20260101-000000"]
        )

    def test_tail_reads_only_whole_new_lines(self):
        log = self.run_log("a", {"t": 1, "event": "session.started", "model": "m"})
        tail = Tail(find_runs([self.root])[0])
        self.assertEqual(tail.read(), 1)
        self.assertEqual(tail.read(), 0)
        with log.open("a", encoding="utf-8") as f:
            f.write('{"t": 2, "event": "session.delegation.created"}\n{"t": 3, "eve')
        self.assertEqual(tail.read(), 1)
        with log.open("a", encoding="utf-8") as f:
            f.write('nt": "stopped", "frames": 9, "samples": 0}\nnot json\n')
        self.assertEqual(tail.read(), 1)
        state = tail.snapshot()
        self.assertEqual((state["run"], state["session"]["state"]), ("a", "closed"))
        self.assertEqual(state["session"]["events"], 3)

    def test_tail_starts_over_when_the_file_is_replaced(self):
        log = self.run_log("a", {"t": 1, "event": "x"}, {"t": 2, "event": "y"})
        tail = Tail(find_runs([self.root])[0])
        tail.read()
        write(log, {"t": 1, "event": "z"})
        self.assertEqual(tail.read(), 1)
        self.assertEqual(tail.fold.count, 1)

    def test_live_clock_runs_between_events(self):
        self.run_log("a", {"t": 10, "event": "session.started", "model": "m"}, age=4)
        tail = Tail(find_runs([self.root])[0])
        tail.read()
        state = tail.snapshot()
        self.assertEqual(state["session"]["state"], "live")
        self.assertAlmostEqual(state["session"]["clock"], 14, delta=0.5)

    def test_a_silent_run_without_a_close_event_is_stalled(self):
        started = {"t": 10, "event": "session.started", "model": "m"}
        stats = {"t": 15, "event": "stats", "frames": 5, "samples": 0}
        self.run_log("with-stats", started, stats, age=20)
        self.run_log("old-format", started, age=20)
        self.run_log("old-format-dead", started, age=400)
        states = {}
        for run in find_runs([self.root]):
            tail = Tail(run)
            tail.read()
            states[run["id"]] = tail.snapshot()["session"]
        self.assertEqual(states["with-stats"]["state"], "stalled")
        self.assertEqual(states["with-stats"]["clock"], 15)
        self.assertEqual(states["old-format"]["state"], "live")
        self.assertEqual(states["old-format-dead"]["state"], "stalled")

    def test_resolve_takes_an_id_latest_or_a_path(self):
        log = self.run_log("20260101-000000", {"t": 0, "event": "x"})
        self.assertEqual(resolve("latest", [self.root]), ("20260101-000000", log))
        self.assertEqual(resolve("20260101-000000", [self.root])[1], log)
        self.assertEqual(resolve(str(log.parent), [self.root])[0], "20260101-000000")
        name = resolve(str(FIXTURES / "herdr-voice-agent.jsonl"), [self.root])[0]
        self.assertEqual(name, "herdr-voice-agent")
        with self.assertRaises(SystemExit):
            resolve("nope", [self.root])

    def test_replay_copies_every_event_and_marks_the_run(self):
        source = FIXTURES / "herdr-voice-agent.jsonl"
        target = self.root / "replay" / LOG
        replay(source, target, 2000, name="herdr-voice-agent")
        lines = [json.loads(x) for x in target.read_text(encoding="utf-8").splitlines()]
        original = [json.loads(x) for x in source.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(
            lines[0]["replay"], {"speed": 2000, "source": "herdr-voice-agent"}
        )
        self.assertEqual(lines[0]["wall"], original[0]["wall"])
        self.assertEqual(lines[0]["backend_model"], "gpt-6.3-astra")
        self.assertEqual(lines[1:], original[1:])
        self.assertEqual(
            source.read_text(encoding="utf-8"), "".join(json.dumps(e) + "\n" for e in original)
        )

    def test_replay_of_an_old_run_states_the_assumed_model(self):
        source = FIXTURES / "recorded-voice-agents.jsonl"
        target = self.root / "replay" / LOG
        replay(source, target, 5000, "gpt-6.3-astra", name="recorded")
        tail = Tail({"id": "replay", "path": target})
        tail.read()
        state = tail.snapshot()
        self.assertEqual(state["replay"]["source"], "recorded")
        self.assertAlmostEqual(state["cost"]["backend"], 0.449, delta=0.002)
        self.assertEqual(state["session"]["state"], "closed")


class HttpTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        # Isolate from the real .data folder (including any dashboard-token.txt).
        self.server = Dashboard(
            ("127.0.0.1", 0),
            [self.root],
            data_dir=self.root / "data",
            screen_agent=self.root / "screen-agent",
        )
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.server.stopping.set)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def first(self, query=""):
        with urllib.request.urlopen(
            self.url + "/stream" + query, timeout=5
        ) as response:
            self.assertEqual(response.headers["Content-Type"], "text/event-stream")
            line = response.readline().decode()
        self.assertTrue(line.startswith("data: "))
        return json.loads(line[6:])

    def test_page_is_self_contained(self):
        with urllib.request.urlopen(self.url + "/", timeout=5) as response:
            page = response.read().decode()
        self.assertIn("EventSource", page)
        for remote in ("http://", "https://", "//cdn", "@import"):
            self.assertNotIn(remote, page.replace("http://www.w3.org", ""))
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(self.url + "/server.py", timeout=5)
        caught.exception.close()

    def test_every_section_has_a_title_to_collapse_it_by(self):
        page = (HERE.parent / "index.html").read_text(encoding="utf-8")
        sections = page.count("<section class=")
        self.assertGreaterEqual(sections, 10)
        self.assertEqual(sections, page.count("</h2>"))  # one title each
        for needed in (
            "section.panel.collapsed > :not(h2) { display: none; }",
            'localStorage.setItem("folded"',
            "aria-expanded",
        ):
            self.assertIn(needed, page)

    def test_a_collapsed_section_gives_up_its_space(self):
        """An inline size on a section beats the collapse rule and leaves an empty box."""
        import re

        page = (HERE.parent / "index.html").read_text(encoding="utf-8")
        self.assertEqual(re.findall(r"<section[^>]*style=", page), [])
        self.assertIn("section.panel.collapsed { flex: none; }", page)
        # The Tools section keeps its own key, apart from the older table of the same name.
        self.assertIn(
            '<section class="panel grow big" id="definitions"><h2>Tools', page
        )

    def test_tool_definitions_sit_in_code_blocks_under_a_title(self):
        page = (HERE.parent / "index.html").read_text(encoding="utf-8")
        for needed in (
            '<div class="name"',
            '<div class="code">',
            ".defs .code {",
            "--code:",
        ):
            self.assertIn(needed, page)

    def test_no_text_is_smaller_than_16px(self):
        """Every font size the page sets, in its styles and in the timeline it draws."""
        import re

        page = (HERE.parent / "index.html").read_text(encoding="utf-8")
        sizes = [int(n) for n in re.findall(r"font-size: (\d+)px", page)]
        sizes += [int(n) for n in re.findall(r"font: (?:\d+ )?(\d+)px", page)]
        self.assertGreater(len(sizes), 15)
        self.assertGreaterEqual(min(sizes), 16)
        title = re.search(r"\.panel > h2 \{[^}]*font-size: (\d+)px", page)
        self.assertGreaterEqual(int(title.group(1)), 19)  # section titles stand out

    def test_sections_have_gradients_and_a_chevron_tile_to_collapse_them(self):
        page = (HERE.parent / "index.html").read_text(encoding="utf-8")
        self.assertIn("--panel: linear-gradient(", page)
        self.assertIn("background: var(--panel);", page)
        self.assertNotIn("\u25be", page)  # the small caret is gone
        self.assertIn(
            "section.panel.collapsed > h2::before { transform: rotate(-90deg); }", page
        )

    def test_icon_is_embedded_for_the_tab_and_the_title(self):
        """The page carries its own icon, so an older running server still shows it."""
        import base64
        import re

        page = (HERE.parent / "index.html").read_text(encoding="utf-8")
        # Compare LF-normalised bytes so a CRLF checkout on Windows matches too.
        icon = (HERE.parent / "icon.svg").read_bytes().replace(b"\r\n", b"\n")
        found = re.findall(r'(?:href|src)="data:image/svg\+xml;base64,([^"]+)"', page)
        self.assertEqual(len(found), 2)  # the tab icon and the mark left of the title
        for data in found:
            self.assertEqual(base64.b64decode(data).replace(b"\r\n", b"\n"), icon)
        self.assertNotIn('"icon.svg"', page)

    def test_run_selector_labels_are_opaque_and_keep_run_values(self):
        page = (HERE.parent / "index.html").read_text(encoding="utf-8")
        self.assertIn("function sessionLabel(id)", page)
        self.assertIn(
            '<option value="latest"${want === "latest" ? " selected" : ""}>Newest run${want === "latest" ? ": " + esc(sessionLabel(s.run)) : ""}</option>',
            page,
        )
        self.assertIn(
            '<option value="${esc(r)}"${want === r ? " selected" : ""}>${esc(sessionLabel(r))}</option>',
            page,
        )

    def test_date_stamped_run_ids_are_masked_across_non_transcript_ui(self):
        page = (HERE.parent / "index.html").read_text(encoding="utf-8")
        for needed in (
            "const maskRunIds =",
            "Replay of ${maskRunIds(s.replay.source)}",
            "const args = maskRunIds(t.arguments), result = maskRunIds(t.result);",
            'const text = e.kind === "person" || e.kind === "model" ? e.text : maskRunIds(e.text);',
            "const detail = maskRunIds(a.detail);",
            'maskRunIds(se.error)',
        ):
            self.assertIn(needed, page)

    def test_stream_says_when_there_are_no_runs(self):
        state = self.first()
        self.assertIsNone(state["run"])
        self.assertEqual(state["runs"], [])

    def test_stream_follows_the_newest_run_and_serves_a_named_one(self):
        old = self.root / "20260101-000000" / LOG
        write(old, {"t": 1, "event": "session.started", "model": "old"})
        stamp = time.time() - 60
        os.utime(old, (stamp, stamp))
        write(
            self.root / "20260102-000000" / LOG,
            {"t": 1, "event": "session.started", "model": "new"},
        )
        newest = self.first()
        self.assertEqual(newest["run"], "20260102-000000")
        self.assertEqual(newest["session"]["live_model"], "new")
        self.assertEqual(newest["runs"], ["20260102-000000", "20260101-000000"])
        self.assertEqual(
            self.first("?run=20260101-000000")["session"]["live_model"], "old"
        )
        # An id that is not a known run never reaches the file system.
        self.assertEqual(self.first("?run=../../etc")["run"], "20260102-000000")

    def test_a_new_run_takes_over_an_open_stream(self):
        write(
            self.root / "a" / LOG,
            {"t": 1, "event": "stopped", "frames": 1, "samples": 0},
        )
        with urllib.request.urlopen(self.url + "/stream", timeout=10) as response:
            self.assertEqual(json.loads(response.readline()[6:])["run"], "a")
            write(
                self.root / "b" / LOG,
                {"t": 1, "event": "session.started", "model": "m"},
            )
            deadline = time.time() + 8
            seen = None
            while time.time() < deadline and seen != "b":
                line = response.readline()
                if line.startswith(b"data: "):
                    seen = json.loads(line[6:])["run"]
        self.assertEqual(seen, "b")


class RestartTests(unittest.TestCase):
    def test_server_restarts_itself_when_its_code_changes(self):
        """The folding runs inside the server, so an edit to it must not need a manual restart."""
        import shutil
        import socket
        import subprocess

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        app = Path(temp.name) / "dashboard"
        app.mkdir()
        for name in ("server.py", "fold.py", "index.html"):
            shutil.copy(HERE.parent / name, app / name)
        (Path(temp.name) / "runs").mkdir()
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        proc = subprocess.Popen(
            [
                sys.executable,
                "server.py",
                "--no-open",
                "--port",
                str(port),
                "--runs",
                str(Path(temp.name) / "runs"),
            ],
            cwd=app,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        self.addCleanup(proc.stdout.close)
        self.addCleanup(proc.wait, 10)
        self.addCleanup(proc.terminate)

        def page():
            for _ in range(60):
                try:
                    with urllib.request.urlopen(
                        f"http://127.0.0.1:{port}/", timeout=2
                    ) as response:
                        return response.status
                except OSError:
                    time.sleep(0.1)
            return None

        self.assertEqual(page(), 200)
        # A half-saved edit must not restart it. A complete one must. The server
        # reads code as UTF-8, so write the edits as UTF-8 on every platform.
        (app / "fold.py").write_text(
            (app / "fold.py").read_text(encoding="utf-8") + "\ndef broken(:\n",
            encoding="utf-8",
        )
        time.sleep(1.6)
        self.assertIsNone(proc.poll())
        (app / "fold.py").write_text(
            (HERE.parent / "fold.py").read_text(encoding="utf-8") + "\nEDITED = True\n",
            encoding="utf-8",
        )
        lines = []
        for _ in range(3):
            lines.append(proc.stdout.readline())
            if "Restarting" in lines[-1]:
                break
        self.assertIn("Dashboard code changed. Restarting.", "".join(lines))
        self.assertEqual(page(), 200)  # same port, new code
        self.assertIsNone(proc.poll())  # same process id, replaced in place


# ---- control API tests (all offline: a fake OmniRoute and a fake process) ----


CATALOG = [
    {
        "id": "vendor/paid",
        "name": "Paid",
        "provider": "vendor",
        "context_length": 128000,
        "pricing": {"prompt": 0.5, "completion": 1.5},
        "capabilities": {"tool_calling": True, "vision": False},
        "input_modalities": ["text"],
    },
    {"id": "auto/smart", "name": "Auto Smart"},
    {"id": "vendor/free-tag:free", "name": "Free Tag"},
    {"id": "vendor/zero-priced", "pricing": {"prompt": 0, "completion": "0"}},
    {"id": "vendor/half-priced", "pricing": {"prompt": 0}},
    {"id": "ollama/qwen3", "provider": "ollama", "context_length": 32768},
    {"id": "auto/coding:free", "name": "Coding"},
    {"id": "auto/best-free", "name": "Best Free"},
    {
        "id": "vision/model",
        "input_modalities": ["text", "image"],
        "capabilities": {"tool_calling": True, "vision": True},
    },
    {"id": "vendor/paid", "name": "duplicate id is ignored"},
    {"id": ""},
    {"name": "no id"},
    "not a dict",
]
EXPECTED_IDS = [
    "auto/best-free",
    "auto/coding:free",
    "vendor/free-tag:free",
    "vendor/zero-priced",
    "ollama/qwen3",
    "auto/smart",
    "vendor/half-priced",
    "vendor/paid",
    "vision/model",
]


class FakeOmni:
    """A tiny stand-in for an OmniRoute /v1/models server."""

    def __init__(self, models=None, status=200, body=None, delay=0.0):
        self.models = models if models is not None else []
        self.status = status
        self.body = body
        self.delay = delay
        self.requests = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                if outer.delay:
                    time.sleep(outer.delay)
                outer.requests.append((self.path, self.headers.get("Authorization")))
                if outer.status != 200:
                    payload = b'{"error":"nope"}'
                elif outer.body is not None:
                    payload = outer.body
                else:
                    payload = json.dumps({"data": outer.models}).encode("utf-8")
                try:
                    self.send_response(outer.status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                except OSError:
                    pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/v1"
        self.thread = threading.Thread(
            target=self.httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )
        self.thread.start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(5)


class FakeProcess:
    def __init__(self, pid):
        self.pid = pid
        self.returncode = None
        self.terminated = False
        self.killed = False
        self.exit_after = None
        self.exit_code = -15
        self.started = time.monotonic()

    def poll(self):
        if self.returncode is None and self.exit_after is not None:
            if time.monotonic() - self.started >= self.exit_after:
                self.returncode = self.exit_code
        return self.returncode

    def terminate(self):
        self.terminated = True
        if self.returncode is None:
            self.returncode = -15

    def kill(self):
        self.killed = True
        if self.returncode is None:
            self.returncode = -9


class SettingsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.data = Path(temp.name) / "data"

    def test_defaults_and_env_fallbacks(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(read_settings(self.data), SETTINGS_DEFAULTS)
        env = {
            "OMNIROUTE_BASE_URL": "http://127.0.0.1:9/v1",
            "LIVE_MODEL": "env/live",
            "BACKEND_MODEL": "env/backend",
            "AGENT_MODEL": "env/agent",
        }
        with mock.patch.dict(os.environ, env, clear=True):
            settings = read_settings(self.data)
            self.assertEqual(settings["base_url"], env["OMNIROUTE_BASE_URL"])
            self.assertEqual(settings["live_model"], "env/live")
            self.assertEqual(settings["backend_model"], "env/backend")
            self.assertEqual(settings["agent_model"], "env/agent")
            self.assertEqual(settings["provider"], "omniroute")
            self.assertEqual(settings["minutes"], 120)
            # The file wins for keys it sets, and empty values fall back to env.
            write_settings(
                {
                    **SETTINGS_DEFAULTS,
                    "live_model": "file/live",
                    "backend_model": "",
                    "minutes": 15,
                },
                self.data,
            )
            settings = read_settings(self.data)
            self.assertEqual(settings["live_model"], "file/live")
            self.assertEqual(settings["backend_model"], "env/backend")
            self.assertEqual(settings["agent_model"], "env/agent")
            self.assertEqual(settings["minutes"], 15)
        with mock.patch.dict(os.environ, {}, clear=True):
            settings = read_settings(self.data)
            self.assertEqual(settings["live_model"], "file/live")
            self.assertEqual(settings["backend_model"], "")
            self.assertEqual(settings["agent_model"], "")

    def test_missing_or_corrupt_file_falls_back_to_defaults(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(read_settings(self.data), SETTINGS_DEFAULTS)
            self.data.mkdir(parents=True, exist_ok=True)
            (self.data / "settings.json").write_text("{broken json", encoding="utf-8")
            self.assertEqual(read_settings(self.data), SETTINGS_DEFAULTS)
            (self.data / "settings.json").write_text("[1, 2, 3]", encoding="utf-8")
            self.assertEqual(read_settings(self.data), SETTINGS_DEFAULTS)

    def test_write_settings_is_atomic_full_and_creates_parents(self):
        nested = self.data / "nested" / "dir"
        path = write_settings(
            {**SETTINGS_DEFAULTS, "live_model": "x/y", "extra": "dropped"}, nested
        )
        self.assertEqual(path, nested / "settings.json")
        saved = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(set(saved), set(SETTINGS_DEFAULTS))
        self.assertEqual(saved["live_model"], "x/y")
        self.assertNotIn("extra", saved)
        self.assertEqual(list(nested.glob(".settings.*")), [])
        write_settings({**SETTINGS_DEFAULTS, "live_model": "new/model"}, nested)
        saved = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(saved["live_model"], "new/model")
        self.assertEqual(list(nested.glob(".settings.*")), [])
        # A failed replace cleans up the temp file and leaves the old file intact.
        bad = self.data / "blocked"
        bad.mkdir(parents=True)
        (bad / "settings.json").mkdir()
        with self.assertRaises(OSError):
            write_settings(SETTINGS_DEFAULTS, bad)
        self.assertEqual(list(bad.glob(".settings.*")), [])

    def test_validation_accepts_edges_and_drops_unknown_keys(self):
        patch = {
            "provider": "omniroute",
            "base_url": " https://example.test/v1 ",
            "live_model": "a" * 200,
            "backend_model": "vendor/free:free",
            "agent_model": "  pi/model  ",
            "agent_mode": "herdr",
            "target": "  display  ",
            "minutes": 120.0,
            "voice": False,
            "fps": 4,
            "standby": 60,
            "unknown": "ignored",
        }
        out = validate_patch(patch)
        self.assertEqual(
            out,
            {
                "provider": "omniroute",
                "base_url": "https://example.test/v1",
                "live_model": "a" * 200,
                "backend_model": "vendor/free:free",
                "agent_model": "pi/model",
                "agent_mode": "herdr",
                "target": "display",
                "minutes": 120,
                "voice": False,
                "fps": 4,
                "standby": 60,
            },
        )
        self.assertNotIn("unknown", out)
        self.assertEqual(
            validate_patch(
                {
                    "minutes": 1,
                    "fps": 0.1,
                    "standby": 0,
                    "voice": True,
                    "agent_model": "",
                    "target": "x" * 200,
                    "agent_mode": "pi",
                }
            ),
            {
                "minutes": 1,
                "fps": 0.1,
                "standby": 0,
                "voice": True,
                "agent_model": "",
                "target": "x" * 200,
                "agent_mode": "pi",
            },
        )
        self.assertEqual(validate_patch({"unknown_only": 1}), {})
        self.assertEqual(validate_patch({"standby": 5})["standby"], 5)
        self.assertEqual(
            validate_patch(
                {
                    "tts_engine": "chatterbox",
                    "tts_voice": " nova ",
                    "tts_speed": 1.25,
                }
            ),
            {"tts_engine": "chatterbox", "tts_voice": "nova", "tts_speed": 1.25},
        )
        self.assertEqual(
            validate_patch({"tts_engine": "auto", "tts_voice": "", "tts_speed": 0.5}),
            {"tts_engine": "auto", "tts_voice": "", "tts_speed": 0.5},
        )
        self.assertEqual(validate_patch({"tts_speed": 2})["tts_speed"], 2.0)

    def test_validation_rejects_bad_values(self):
        bad = {
            "provider": [5, "", "two words"],
            "base_url": [
                "",
                "example.test",
                "ftp://example.test",
                "http://example.test/a b",
                "x" * 501,
                7,
            ],
            "live_model": ["", "has space", "tab\tname", "x" * 201, 7],
            "backend_model": ["", "line\nbreak", "x" * 201],
            "agent_model": [7, "bad\nname", "x" * 201],
            "agent_mode": ["other", None, 1],
            "target": ["", "   ", "x" * 201, "bad\ntarget", 5],
            "minutes": [True, False, 0, 121, 1.5, "10", float("nan"), float("inf")],
            "fps": [True, 0.05, 4.1, "2", float("nan"), float("inf")],
            "standby": [True, 4, 61, 2.5, "10"],
            "voice": ["true", 1, 0, None],
            "tts_engine": ["elevenlabs", "", None, 1],
            "tts_voice": [7, "bad\nname", "x" * 201, None],
            "tts_speed": [True, 0.4, 2.1, "1", float("nan"), float("inf")],
        }
        for key, values in bad.items():
            for value in values:
                with self.subTest(key=key, value=value):
                    with self.assertRaises(SettingsError) as caught:
                        validate_patch({key: value})
                    self.assertIn(key, str(caught.exception))
        for not_object in ([], "text", None, 5):
            with self.subTest(not_object=not_object):
                with self.assertRaises(SettingsError):
                    validate_patch(not_object)


class ModelCatalogTests(unittest.TestCase):
    def test_omniroute_key_precedence_and_default(self):
        with mock.patch.dict(
            os.environ,
            {"OMNIROUTE_API_KEY": "first", "OPENAI_COMPATIBLE_API_KEY": "second"},
        ):
            self.assertEqual(dashboard_server.omniroute_key(), "first")
        with mock.patch.dict(
            os.environ,
            {"OMNIROUTE_API_KEY": "", "OPENAI_COMPATIBLE_API_KEY": "second"},
        ):
            self.assertEqual(dashboard_server.omniroute_key(), "second")
        with mock.patch.dict(
            os.environ, {"OMNIROUTE_API_KEY": "", "OPENAI_COMPATIBLE_API_KEY": ""}
        ):
            self.assertEqual(dashboard_server.omniroute_key(), "local")

    def test_normalise_model_handles_shapes(self):
        for bad in (None, 5, {}, {"id": ""}, {"id": "   "}):
            self.assertIsNone(normalise_model(bad), bad)
        model = normalise_model({"id": " vendor/paid ", "provider": "vendor"})
        self.assertEqual(
            model,
            {
                "id": "vendor/paid",
                "name": "vendor/paid",
                "provider": "vendor",
                "free": False,
                "auto": False,
                "vision": False,
                "tools": False,
                "context": None,
                "price": None,
            },
        )
        auto = normalise_model({"id": "auto/best-free"})
        self.assertEqual((auto["auto"], auto["free"], auto["provider"]), (True, True, "omniroute"))
        smart = normalise_model({"id": "auto/smart"})
        self.assertEqual((smart["auto"], smart["free"]), (True, False))
        free = normalise_model({"id": "Vendor/Thing:FREE", "provider": "Vendor"})
        self.assertTrue(free["free"])
        zero = normalise_model(
            {"id": "v/z", "pricing": {"prompt": 0, "completion": "0"}}
        )
        self.assertTrue(zero["free"])
        self.assertEqual(zero["price"], {"prompt": 0, "completion": "0"})
        half = normalise_model({"id": "v/h", "pricing": {"prompt": 0}})
        self.assertFalse(half["free"])
        arch = normalise_model({"id": "v/img", "architecture": {"input_modalities": ["image"]}})
        self.assertTrue(arch["vision"])
        caps = normalise_model(
            {"id": "v/caps", "capabilities": {"vision": True, "tool_calling": True}}
        )
        self.assertEqual((caps["vision"], caps["tools"]), (True, True))
        odd = normalise_model(
            {
                "id": "v/odd",
                "context_length": True,
                "input_modalities": "image",
                "capabilities": {"vision": 0, "tool_calling": 0},
                "pricing": ["bad"],
                "name": "",
            }
        )
        self.assertEqual(odd["context"], None)
        self.assertEqual(odd["price"], None)
        self.assertEqual(odd["name"], "v/odd")
        self.assertFalse(odd["vision"])
        self.assertFalse(odd["tools"])

    def test_fetch_models_sends_bearer_key_sorts_and_dedupes(self):
        omni = FakeOmni(CATALOG)
        try:
            with mock.patch.dict(os.environ, {"OMNIROUTE_API_KEY": "k-123"}):
                models = fetch_models(omni.url + "/")
            self.assertEqual(omni.requests, [("/v1/models", "Bearer k-123")])
            self.assertEqual([m["id"] for m in models], EXPECTED_IDS)
            by_id = {m["id"]: m for m in models}
            self.assertEqual(by_id["vendor/paid"]["price"], {"prompt": 0.5, "completion": 1.5})
            self.assertEqual(by_id["vendor/paid"]["context"], 128000)
            self.assertTrue(by_id["vendor/paid"]["tools"])
            self.assertFalse(by_id["vendor/paid"]["vision"])
            self.assertEqual(by_id["vision/model"]["provider"], "vision")
            self.assertEqual(by_id["vendor/free-tag:free"]["provider"], "vendor")
            self.assertEqual(by_id["ollama/qwen3"]["context"], 32768)
        finally:
            omni.close()

    def test_fetch_models_errors_are_clear(self):
        cases = [
            ({"status": 500}, "HTTP 500"),
            ({"body": b"<html>not json</html>"}, "JSON"),
            ({"body": json.dumps({"data": {"x": 1}}).encode()}, "model list"),
        ]
        for options, needle in cases:
            with self.subTest(options=options):
                omni = FakeOmni(**options)
                try:
                    with self.assertRaises(RuntimeError) as caught:
                        fetch_models(omni.url)
                    self.assertIn(needle, str(caught.exception))
                finally:
                    omni.close()
        omni = FakeOmni(body=json.dumps([{"id": "only/model"}]).encode())
        try:
            self.assertEqual([m["id"] for m in fetch_models(omni.url)], ["only/model"])
        finally:
            omni.close()
        import inspect

        self.assertEqual(inspect.signature(fetch_models).parameters["timeout"].default, 15.0)
        self.assertEqual(dashboard_server.MODEL_TTL, 60.0)

    def test_fetch_models_times_out_and_reports_unreachable(self):
        omni = FakeOmni(CATALOG, delay=0.4)
        try:
            with self.assertRaises(RuntimeError):
                fetch_models(omni.url, timeout=0.1)
        finally:
            omni.close()
        import socket

        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        with self.assertRaises(RuntimeError):
            fetch_models(f"http://127.0.0.1:{port}/v1", timeout=1)


class ApiTestCase(unittest.TestCase):
    pinned = None

    def setUp(self):
        env = mock.patch.dict(
            os.environ,
            {
                "OMNIROUTE_BASE_URL": "",
                "LIVE_MODEL": "",
                "BACKEND_MODEL": "",
                "AGENT_MODEL": "",
                "OMNIROUTE_API_KEY": "",
                "OPENAI_COMPATIBLE_API_KEY": "",
                "TTS_ENGINE": "",
                "TTS_VOICE": "",
                "TTS_SPEED": "",
                "PIPER_CLI": "",
                "DASHBOARD_TOKEN": "",
                "WHISPER_MODEL": "",
            },
        )
        env.start()
        self.addCleanup(env.stop)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name)
        self.runs = self.temp / "runs"
        self.runs.mkdir()
        self.screen = self.temp / "screen-agent"
        self.screen.mkdir()
        self.data = self.screen / ".data"
        self.log_path = self.data / "dashboard-session.log"
        self.spawned = []
        self.omni = FakeOmni(CATALOG)
        self.addCleanup(self.omni.close)
        self.write_settings_file({"base_url": self.omni.url})
        self.start_server()

    def start_server(self, pinned=None, roots=None):
        outer = self

        def popen(command, **kwargs):
            proc = FakeProcess(4000 + len(outer.spawned) + 1)
            outer.spawned.append({"command": command, "kwargs": kwargs, "process": proc})
            return proc

        server = Dashboard(
            ("127.0.0.1", 0),
            [self.runs] if roots is None else roots,
            pinned=pinned,
            data_dir=self.data,
            screen_agent=self.screen,
            popen=popen,
        )
        server.session.stop_wait = 0.15
        thread = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.addCleanup(server.stopping.set)
        self.server = server
        self.url = f"http://127.0.0.1:{server.server_address[1]}"
        return server

    def write_settings_file(self, settings):
        self.data.mkdir(parents=True, exist_ok=True)
        (self.data / "settings.json").write_text(json.dumps(settings), encoding="utf-8")

    def make_run(self, run_id, *events, age=0):
        log = self.runs / run_id / LOG
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("w", encoding="utf-8") as f:
            for event in events:
                f.write(json.dumps(event) + "\n")
        stamp = time.time() - age
        os.utime(log, (stamp, stamp))
        return log

    def create_venv_python(self):
        rel = (
            Path(".venv/Scripts/python.exe")
            if os.name == "nt"
            else Path(".venv/bin/python")
        )
        path = self.screen / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        return path

    def get_raw(self, path):
        try:
            with urllib.request.urlopen(self.url + path, timeout=10) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, exc.read()

    def get_json(self, path):
        status, raw = self.get_raw(path)
        return status, json.loads(raw.decode("utf-8"))

    def post_raw(self, path, data):
        request = urllib.request.Request(
            self.url + path,
            data=data,
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, exc.read()

    def post(self, path, body=None):
        data = json.dumps({} if body is None else body).encode("utf-8")
        status, raw = self.post_raw(path, data)
        return status, json.loads(raw.decode("utf-8"))


class ApiStateTests(ApiTestCase):
    def test_state_reports_settings_omni_runs_session_and_freefall(self):
        self.make_run("20260101-000001", {"t": 0, "event": "session.started"}, age=50)
        self.make_run("20260102-000002", {"t": 0, "event": "session.started"}, age=0)
        status, state = self.get_json("/api/state")
        self.assertEqual(status, 200)
        self.assertIs(state["ok"], True)
        self.assertEqual(set(state["settings"]), set(SETTINGS_DEFAULTS))
        self.assertEqual(state["settings"]["base_url"], self.omni.url)
        self.assertEqual(
            set(state["omni"]), {"ok", "base_url", "model_count", "error", "checked_at"}
        )
        self.assertIs(state["omni"]["ok"], True)
        self.assertEqual(state["omni"]["model_count"], len(EXPECTED_IDS))
        self.assertIsNone(state["omni"]["error"])
        self.assertEqual(state["omni"]["base_url"], self.omni.url)
        self.assertIsInstance(state["omni"]["checked_at"], (int, float))
        self.assertEqual(
            set(state["session"]),
            {"running", "pid", "run_id", "started_at", "exit_code", "message"},
        )
        self.assertEqual(
            state["session"],
            {
                "running": False,
                "pid": None,
                "run_id": None,
                "started_at": None,
                "exit_code": None,
                "message": "",
            },
        )
        self.assertEqual(state["runs"], ["20260102-000002", "20260101-000001"])
        self.assertEqual(state["active_run"], "20260102-000002")
        self.assertEqual(set(state["freefall"]), {"present"})
        self.assertIsInstance(state["freefall"]["present"], bool)
        # The state check reused the cached catalog instead of asking again.
        self.assertEqual(len(self.omni.requests), 1)
        self.get_json("/api/state")
        self.assertEqual(len(self.omni.requests), 1)
        with mock.patch.object(dashboard_server, "freefall_present", return_value=True):
            _, state = self.get_json("/api/state")
        self.assertIs(state["freefall"]["present"], True)

    def test_state_active_run_respects_a_pinned_run(self):
        self.make_run("a", {"t": 0, "event": "session.started"}, age=20)
        self.make_run("b", {"t": 0, "event": "session.started"}, age=0)
        self.start_server(pinned="a")
        _, state = self.get_json("/api/state")
        self.assertEqual(state["active_run"], "a")
        self.assertEqual(state["runs"], ["b", "a"])
        server = self.server
        server.pinned = "latest"
        _, state = self.get_json("/api/state")
        self.assertEqual(state["active_run"], "b")
        server.pinned = "missing"
        _, state = self.get_json("/api/state")
        self.assertEqual(state["active_run"], "b")

    def test_models_endpoint_lists_sorted_models_and_caches(self):
        with mock.patch.dict(os.environ, {"OMNIROUTE_API_KEY": "test-secret"}):
            status, first = self.get_json("/api/models")
            self.assertEqual(status, 200)
            self.assertIs(first["ok"], True)
            self.assertEqual(first["base_url"], self.omni.url)
            self.assertIsNone(first["error"])
            self.assertEqual([m["id"] for m in first["models"]], EXPECTED_IDS)
            self.assertEqual(
                self.omni.requests, [("/v1/models", "Bearer test-secret")]
            )
            _, second = self.get_json("/api/models")
            self.assertEqual([m["id"] for m in second["models"]], EXPECTED_IDS)
            self.assertEqual(len(self.omni.requests), 1)  # cached for 60 s
            _, refreshed = self.get_json("/api/models?refresh=1")
            self.assertEqual([m["id"] for m in refreshed["models"]], EXPECTED_IDS)
            self.assertEqual(len(self.omni.requests), 2)
        by_id = {m["id"]: m for m in first["models"]}
        for key in ("id", "name", "provider", "free", "auto", "vision", "tools", "context", "price"):
            self.assertIn(key, by_id["vendor/paid"])
        self.assertEqual(
            (by_id["auto/best-free"]["auto"], by_id["auto/best-free"]["free"]),
            (True, True),
        )
        self.assertEqual(
            (by_id["auto/smart"]["auto"], by_id["auto/smart"]["free"]),
            (True, False),
        )
        self.assertTrue(by_id["vendor/free-tag:free"]["free"])
        self.assertTrue(by_id["vendor/zero-priced"]["free"])
        self.assertFalse(by_id["vendor/half-priced"]["free"])
        self.assertEqual(
            by_id["vendor/paid"]["price"], {"prompt": 0.5, "completion": 1.5}
        )
        self.assertEqual(by_id["vendor/paid"]["context"], 128000)
        self.assertTrue(by_id["vendor/paid"]["tools"])
        self.assertFalse(by_id["vendor/paid"]["vision"])
        self.assertTrue(by_id["vision/model"]["vision"])
        self.assertEqual(by_id["vision/model"]["provider"], "vision")

    def test_models_errors_keep_cached_models_and_cache_the_error(self):
        _, ok = self.get_json("/api/models")
        self.assertTrue(ok["ok"])
        self.assertEqual(len(self.omni.requests), 1)
        self.omni.status = 500
        status, failed = self.get_json("/api/models?refresh=1")
        self.assertEqual(status, 200)
        self.assertIs(failed["ok"], False)
        self.assertEqual(failed["error"], "HTTP 500")
        self.assertEqual(failed["base_url"], self.omni.url)
        self.assertEqual([m["id"] for m in failed["models"]], EXPECTED_IDS)
        self.assertEqual(len(self.omni.requests), 2)
        # The failure is cached too: no new request until the TTL or a refresh.
        _, again = self.get_json("/api/models")
        self.assertIs(again["ok"], False)
        self.assertEqual(again["error"], "HTTP 500")
        self.assertEqual(len(self.omni.requests), 2)
        _, state = self.get_json("/api/state")
        self.assertIs(state["omni"]["ok"], False)
        self.assertEqual(state["omni"]["error"], "HTTP 500")
        self.assertEqual(state["omni"]["model_count"], len(EXPECTED_IDS))
        self.assertEqual(len(self.omni.requests), 2)

        broken = FakeOmni(body=b"not json at all")
        self.addCleanup(broken.close)
        self.write_settings_file({"base_url": broken.url})
        _, failed = self.get_json("/api/models")
        self.assertIs(failed["ok"], False)
        self.assertEqual(failed["models"], [])
        self.assertIn("JSON", failed["error"])
        self.assertEqual(len(broken.requests), 1)

        gone = FakeOmni(status=503)
        self.addCleanup(gone.close)
        self.write_settings_file({"base_url": gone.url})
        _, failed = self.get_json("/api/models")
        self.assertIs(failed["ok"], False)
        self.assertEqual(failed["models"], [])
        self.assertEqual(failed["error"], "HTTP 503")
        self.assertEqual(failed["base_url"], gone.url)

    def test_models_network_failure_is_reported_in_state(self):
        with mock.patch.object(
            dashboard_server, "fetch_models", side_effect=RuntimeError("unreachable")
        ):
            _, state = self.get_json("/api/state")
        self.assertIs(state["omni"]["ok"], False)
        self.assertEqual(state["omni"]["error"], "unreachable")
        self.assertEqual(state["omni"]["model_count"], 0)
        _, failed = self.get_json("/api/models")
        self.assertIs(failed["ok"], False)
        self.assertEqual(failed["error"], "unreachable")
        self.assertEqual(failed["models"], [])

    def test_model_cache_is_keyed_by_base_url(self):
        other = FakeOmni([{"id": "other/model"}])
        self.addCleanup(other.close)
        self.write_settings_file({"base_url": other.url})
        _, first = self.get_json("/api/models")
        self.assertEqual([m["id"] for m in first["models"]], ["other/model"])
        self.assertEqual(len(other.requests), 1)
        self.assertEqual(len(self.omni.requests), 0)
        self.write_settings_file({"base_url": self.omni.url})
        _, second = self.get_json("/api/models")
        self.assertEqual([m["id"] for m in second["models"]], EXPECTED_IDS)
        self.assertEqual(len(self.omni.requests), 1)
        self.assertEqual(len(other.requests), 1)
        self.write_settings_file({"base_url": other.url})
        _, third = self.get_json("/api/models")
        self.assertEqual([m["id"] for m in third["models"]], ["other/model"])
        self.assertEqual(len(other.requests), 1)  # still cached for this base_url
        _, refreshed = self.get_json("/api/models?refresh=1")
        self.assertEqual(len(other.requests), 2)  # refresh forces a new request


class ApiSettingsTests(ApiTestCase):
    def test_settings_post_merges_writes_full_file_and_reports_changes(self):
        with mock.patch.dict(
            os.environ,
            {"OMNIROUTE_API_KEY": "super-secret", "OPENAI_COMPATIBLE_API_KEY": "x"},
        ):
            status, body = self.post(
                "/api/settings",
                {
                    "live_model": "vendor/paid",
                    "backend_model": "vendor/free:free",
                    "agent_model": "pi/model",
                    "agent_mode": "herdr",
                    "target": "  monitor  ",
                    "minutes": 45,
                    "voice": False,
                    "fps": 1.5,
                    "standby": 12,
                    "base_url": " https://example.test/v1 ",
                    "unknown": "ignored",
                },
            )
        self.assertEqual(status, 200)
        self.assertIs(body["ok"], True)
        expected = {
            **SETTINGS_DEFAULTS,
            "live_model": "vendor/paid",
            "backend_model": "vendor/free:free",
            "agent_model": "pi/model",
            "agent_mode": "herdr",
            "target": "monitor",
            "minutes": 45,
            "voice": False,
            "fps": 1.5,
            "standby": 12,
            "base_url": "https://example.test/v1",
        }
        self.assertEqual(body["settings"], expected)
        self.assertEqual(set(body["settings"]), set(SETTINGS_DEFAULTS))
        raw = (self.data / "settings.json").read_text(encoding="utf-8")
        self.assertEqual(json.loads(raw), expected)
        self.assertNotIn("super-secret", raw)
        self.assertEqual(list(self.data.glob(".settings.*")), [])
        # A later partial update keeps everything else.
        status, body = self.post("/api/settings", {"minutes": 5})
        self.assertEqual(status, 200)
        self.assertEqual(body["settings"], {**expected, "minutes": 5})
        # Values come back from /api/state as persisted.
        _, state = self.get_json("/api/state")
        self.assertEqual(state["settings"], {**expected, "minutes": 5})

    def test_settings_post_accepts_boundary_values(self):
        for patch in (
            {"live_model": "a" * 200},
            {"agent_model": "free text model name"},
            {"agent_model": "a" * 200},
            {"fps": 0.1},
            {"fps": 4},
            {"standby": 0},
            {"standby": 5},
            {"standby": 60},
            {"minutes": 1},
            {"minutes": 120},
            {"agent_model": ""},
            {"target": "x" * 200},
            {"agent_mode": "herdr"},
            {"voice": True},
        ):
            with self.subTest(patch=patch):
                status, body = self.post("/api/settings", patch)
                self.assertEqual(status, 200, body)
                self.assertIs(body["ok"], True)
        # Unknown keys alone are ignored and do not change anything.
        before = (self.data / "settings.json").read_bytes()
        status, body = self.post("/api/settings", {"not_a_setting": 1})
        self.assertEqual(status, 200)
        self.assertIs(body["ok"], True)
        self.assertEqual((self.data / "settings.json").read_bytes(), before)

    def test_settings_post_rejects_bad_inputs_without_touching_the_file(self):
        before = (self.data / "settings.json").read_bytes()
        bad_bodies = [
            [],
            "text",
            {"provider": ""},
            {"provider": "two words"},
            {"base_url": "ftp://example.test"},
            {"base_url": "not a url"},
            {"base_url": ""},
            {"base_url": "http://example.test/a b"},
            {"live_model": ""},
            {"live_model": "has space"},
            {"live_model": "x" * 201},
            {"live_model": 7},
            {"backend_model": "bad\tname"},
            {"agent_model": "bad\nname"},
            {"agent_model": "x" * 201},
            {"agent_model": 7},
            {"agent_mode": "claude"},
            {"target": ""},
            {"target": "   "},
            {"target": "x" * 201},
            {"target": "bad\ntarget"},
            {"minutes": True},
            {"minutes": 0},
            {"minutes": 121},
            {"minutes": 1.5},
            {"minutes": "10"},
            {"fps": True},
            {"fps": 0.05},
            {"fps": 4.1},
            {"fps": "2"},
            {"standby": True},
            {"standby": 4},
            {"standby": 61},
            {"standby": 2.5},
            {"voice": "true"},
            {"voice": 1},
        ]
        for body in bad_bodies:
            with self.subTest(body=body):
                status, reply = self.post("/api/settings", body)
                self.assertEqual(status, 400, reply)
                self.assertIs(reply["ok"], False)
                self.assertIsInstance(reply["error"], str)
                self.assertTrue(reply["error"])
        for raw in (b"{not json", b"\xff\xfe", b"null"):
            with self.subTest(raw=raw):
                status, data = self.post_raw("/api/settings", raw)
                self.assertEqual(status, 400)
                self.assertIs(json.loads(data.decode("utf-8"))["ok"], False)
        self.assertEqual((self.data / "settings.json").read_bytes(), before)

    def test_settings_env_fallbacks_are_used_and_persisted(self):
        (self.data / "settings.json").unlink()
        with mock.patch.dict(
            os.environ,
            {
                "OMNIROUTE_BASE_URL": self.omni.url,
                "LIVE_MODEL": "env/live",
                "BACKEND_MODEL": "env/backend",
                "AGENT_MODEL": "env/agent",
            },
        ):
            _, state = self.get_json("/api/state")
            self.assertEqual(state["settings"]["base_url"], self.omni.url)
            self.assertEqual(state["settings"]["live_model"], "env/live")
            self.assertEqual(state["settings"]["backend_model"], "env/backend")
            self.assertEqual(state["settings"]["agent_model"], "env/agent")
            status, body = self.post("/api/settings", {"target": "monitor"})
            self.assertEqual(status, 200)
            self.assertEqual(body["settings"]["live_model"], "env/live")
            saved = json.loads((self.data / "settings.json").read_text(encoding="utf-8"))
            self.assertEqual(saved, body["settings"])
            self.assertEqual(saved["base_url"], self.omni.url)
        # Empty strings in the file still fall back to env.
        self.write_settings_file({"base_url": self.omni.url, "live_model": ""})
        with mock.patch.dict(os.environ, {"LIVE_MODEL": "env2/live"}):
            _, state = self.get_json("/api/state")
            self.assertEqual(state["settings"]["live_model"], "env2/live")
            self.assertEqual(
                state["settings"]["backend_model"], SETTINGS_DEFAULTS["backend_model"]
            )
            self.assertEqual(state["settings"]["agent_model"], "")

    def test_responses_and_files_never_contain_api_keys(self):
        self.make_run("run-secret", {"t": 0, "event": "session.started"})
        with mock.patch.dict(
            os.environ,
            {
                "OMNIROUTE_API_KEY": "topsecret-key-123",
                "OPENAI_COMPATIBLE_API_KEY": "other-secret-456",
            },
        ):
            raw = []
            for path in ("/", "/api/state", "/api/models", "/api/models?refresh=1"):
                status, data = self.get_raw(path)
                self.assertEqual(status, 200, path)
                raw.append(data)
            bodies = [
                self.post("/api/settings", {"target": "monitor"}),
                self.post("/api/ask", {"text": "hello"}),
                self.get_json("/api/session"),
            ]
            raw.append(json.dumps(bodies).encode("utf-8"))
            self.omni.status = 500
            status, data = self.get_raw("/api/models?refresh=1")
            self.assertEqual(status, 200)
            raw.append(data)
        self.assertEqual(
            self.omni.requests[0], ("/v1/models", "Bearer topsecret-key-123")
        )
        blob = b"\n".join(raw) + (self.data / "settings.json").read_bytes()
        for secret in (b"topsecret-key-123", b"other-secret-456"):
            self.assertNotIn(secret, blob)


class ApiSessionTests(ApiTestCase):
    def test_session_start_builds_command_writes_settings_and_truncates_log(self):
        venv = self.create_venv_python()
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self.log_path.write_text("old session output\n", encoding="utf-8")
        status, body = self.post(
            "/api/session/start",
            {
                "target": " monitor ",
                "minutes": 45,
                "voice": False,
                "agent_mode": "herdr",
                "fps": 1.5,
                "standby": 10,
                "live_model": "auto/best-free",
                "backend_model": "vendor/free:free",
                "agent_model": "pi/model",
            },
        )
        self.assertEqual(status, 200, body)
        self.assertEqual(len(self.spawned), 1)
        call = self.spawned[0]
        expected = [
            str(venv),
            str(self.screen / "agent.py"),
            "live",
            "monitor",
            "45",
            "--agents",
            "herdr",
            "--fps",
            "1.5",
            "--standby",
            "10",
        ]
        self.assertEqual(call["command"], expected)
        kwargs = call["kwargs"]
        self.assertEqual(kwargs["cwd"], str(self.screen))
        self.assertIs(kwargs["stdin"], subprocess.DEVNULL)
        self.assertIs(kwargs["stderr"], subprocess.STDOUT)
        self.assertEqual(kwargs["stdout"].name, str(self.log_path))
        self.assertEqual(kwargs["env"]["PYTHONUNBUFFERED"], "1")
        if os.name == "nt":
            self.assertEqual(
                kwargs["creationflags"],
                getattr(subprocess, "CREATE_NO_WINDOW", 0)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
            )
        else:
            self.assertIs(kwargs["start_new_session"], True)
        self.assertEqual(self.log_path.read_bytes(), b"")  # truncated on start
        self.assertEqual(set(body), {"ok", "pid", "run_id"})
        self.assertIs(body["ok"], True)
        self.assertEqual(body["pid"], call["process"].pid)
        self.assertIsNone(body["run_id"])
        saved = json.loads((self.data / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(
            saved,
            {
                **SETTINGS_DEFAULTS,
                "base_url": self.omni.url,
                "target": "monitor",
                "minutes": 45,
                "voice": False,
                "agent_mode": "herdr",
                "fps": 1.5,
                "standby": 10,
                "live_model": "auto/best-free",
                "backend_model": "vendor/free:free",
                "agent_model": "pi/model",
            },
        )
        status, session = self.get_json("/api/session")
        self.assertEqual(status, 200)
        self.assertIs(session["ok"], True)
        self.assertIs(session["running"], True)
        self.assertEqual(session["pid"], call["process"].pid)
        self.assertIsNone(session["run_id"])
        self.assertLess(abs(session["started_at"] - time.time()), 5)
        self.assertIsNone(session["exit_code"])
        self.assertEqual(session["message"], "")

    def test_session_start_uv_fallback_and_missing_interpreter(self):
        before = (self.data / "settings.json").read_bytes()
        with mock.patch.object(dashboard_server.shutil, "which", return_value=None):
            status, body = self.post("/api/session/start", {"target": "display"})
        self.assertEqual(status, 400)
        self.assertIs(body["ok"], False)
        self.assertIn("uv", body["error"])
        self.assertEqual(self.spawned, [])
        self.assertEqual((self.data / "settings.json").read_bytes(), before)
        fake_uv = str(self.temp / "bin" / "uv")
        with mock.patch.object(
            dashboard_server.shutil, "which", return_value=fake_uv
        ) as which:
            status, body = self.post("/api/session/start", {"target": "display"})
        self.assertEqual(status, 200, body)
        which.assert_called_once_with("uv")
        self.assertEqual(
            self.spawned[0]["command"],
            [
                fake_uv,
                "run",
                "--locked",
                "python",
                str(self.screen / "agent.py"),
                "live",
                "display",
                "120",
                "--agents",
                "pi",
                "--fps",
                "2",
                "--standby",
                "0",
            ],
        )
        saved = json.loads((self.data / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["base_url"], self.omni.url)
        self.assertEqual(saved["target"], "display")
        self.assertEqual(saved["minutes"], 120)
        self.assertEqual(saved["agent_mode"], "pi")

    def test_session_start_validates_and_rejects_a_second_start(self):
        self.create_venv_python()
        status, body = self.post("/api/session/start", {"minutes": 0})
        self.assertEqual(status, 400)
        self.assertIs(body["ok"], False)
        self.assertEqual(self.spawned, [])
        status, body = self.post("/api/session/start", ["not", "an", "object"])
        self.assertEqual(status, 400)
        status, body = self.post("/api/session/start", {})
        self.assertEqual(status, 200, body)
        proc = self.spawned[0]["process"]
        status, body = self.post("/api/session/start", {})
        self.assertEqual(status, 409)
        self.assertIs(body["ok"], False)
        self.assertIn("already running", body["error"])
        self.assertEqual(len(self.spawned), 1)
        _, session = self.get_json("/api/session")
        self.assertIs(session["running"], True)
        # Exits with a non-zero code: reported, and a new session can start.
        proc.returncode = 3
        _, session = self.get_json("/api/session")
        self.assertIs(session["running"], False)
        self.assertEqual(session["exit_code"], 3)
        self.assertIn("code 3", session["message"])
        self.assertIn("log", session["message"])
        status, body = self.post("/api/session/start", {})
        self.assertEqual(status, 200)
        self.assertEqual(len(self.spawned), 2)

    def test_session_state_persists_and_is_adopted_after_dashboard_reload(self):
        self.create_venv_python()
        status, body = self.post("/api/session/start", {})
        self.assertEqual(status, 200, body)
        proc = self.spawned[0]["process"]
        self.make_run("run-adopt", {"t": 1, "event": "session.started"})
        _, session = self.get_json("/api/session")
        self.assertEqual(session["run_id"], "run-adopt")
        saved = json.loads((self.data / "session.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["pid"], proc.pid)
        self.assertEqual(saved["run_id"], "run-adopt")
        # Simulate a dashboard reload: a fresh manager reads session.json, adopts
        # the still-running pid and refuses to spawn a duplicate session.
        with mock.patch.object(
            dashboard_server, "_pid_alive", side_effect=lambda pid: pid == proc.pid
        ), mock.patch.object(
            dashboard_server, "_pid_created_at", return_value=saved["started_at"]
        ):
            reloaded = dashboard_server.SessionManager(self.server)
            adopted = reloaded.status([])
            self.assertIs(adopted["running"], True)
            self.assertEqual(adopted["pid"], proc.pid)
            self.assertEqual(adopted["run_id"], "run-adopt")
            status, body = reloaded.start({})
            self.assertEqual(status, 409)
            self.assertIn("already running", body["error"])
            self.assertEqual(len(self.spawned), 1)
            with mock.patch.object(dashboard_server, "_pid_alive", return_value=False):
                ended = reloaded.status([])
            self.assertIs(ended["running"], False)
            self.assertFalse((self.data / "session.json").exists())

    def test_session_tracks_the_new_run_and_clean_exit(self):
        self.create_venv_python()
        status, body = self.post("/api/session/start", {})
        self.assertEqual(status, 200)
        proc = self.spawned[0]["process"]
        _, session = self.get_json("/api/session")
        self.assertIsNone(session["run_id"])
        self.make_run("20260105-000005", {"t": 1, "event": "session.started", "model": "m"})
        _, session = self.get_json("/api/session")
        self.assertEqual(session["run_id"], "20260105-000005")
        _, state = self.get_json("/api/state")
        self.assertEqual(state["session"]["run_id"], "20260105-000005")
        self.assertIs(state["session"]["running"], True)
        proc.returncode = 0
        _, session = self.get_json("/api/session")
        self.assertIs(session["running"], False)
        self.assertEqual(session["exit_code"], 0)
        self.assertEqual(session["message"], "Session exited.")
        # A run that existed before the session started is never claimed by it.
        self.start_server()
        self.make_run("old-run", {"t": 1, "event": "session.started", "model": "m"})
        self.post("/api/session/start", {})
        _, session = self.get_json("/api/session")
        self.assertIsNone(session["run_id"])

    def test_session_stop_writes_control_and_terminates_the_started_process(self):
        self.create_venv_python()
        self.post("/api/session/start", {})
        proc = self.spawned[0]["process"]
        self.make_run("run-1", {"t": 1, "event": "session.started", "model": "m"})
        started = time.monotonic()
        status, body = self.post("/api/session/stop")
        elapsed = time.monotonic() - started
        self.assertEqual(status, 200, body)
        self.assertIs(body["ok"], True)
        self.assertIs(body["stopped"], True)
        self.assertEqual(body["run_id"], "run-1")
        self.assertIn("Stop requested", body["message"])
        self.assertIn("terminated", body["message"])
        self.assertGreaterEqual(elapsed, 0.1)  # waited before forcing it
        control = self.runs / "run-1" / "control.jsonl"
        lines = [json.loads(x) for x in control.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(lines, [{"type": "stop"}])
        self.assertTrue(proc.terminated)
        self.assertFalse(proc.killed)
        _, session = self.get_json("/api/session")
        self.assertIs(session["running"], False)
        self.assertEqual(session["exit_code"], -15)
        self.assertIn("code -15", session["message"])

    def test_session_stop_waits_for_a_graceful_exit(self):
        self.create_venv_python()
        self.post("/api/session/start", {})
        proc = self.spawned[0]["process"]
        self.make_run("run-2", {"t": 1, "event": "session.started", "model": "m"})
        proc.exit_after = 0.05
        proc.exit_code = 0
        proc.started = time.monotonic()
        status, body = self.post("/api/session/stop")
        self.assertEqual(status, 200, body)
        self.assertIs(body["stopped"], True)
        self.assertEqual(body["run_id"], "run-2")
        self.assertIn("Stop requested", body["message"])
        self.assertIn("exited", body["message"])
        self.assertFalse(proc.terminated)
        _, session = self.get_json("/api/session")
        self.assertIs(session["running"], False)
        self.assertEqual(session["exit_code"], 0)
        self.assertEqual(session["message"], "Session stopped.")

    def test_session_stop_skips_stale_and_stopped_runs(self):
        status, body = self.post("/api/session/stop")
        self.assertEqual(status, 200)
        self.assertIs(body["ok"], True)
        self.assertIs(body["stopped"], False)
        self.assertIsNone(body["run_id"])
        self.assertIsInstance(body["message"], str)
        stale = self.make_run(
            "stale", {"t": 1, "event": "session.started"}, age=30
        )
        status, body = self.post("/api/session/stop")
        self.assertIs(body["stopped"], False)
        self.assertIsNone(body["run_id"])
        self.assertFalse((stale.parent / "control.jsonl").exists())
        stopped = self.make_run(
            "already-stopped", {"t": 1, "event": "stopped", "frames": 1, "samples": 0}
        )
        status, body = self.post("/api/session/stop")
        self.assertIs(body["stopped"], False)
        self.assertFalse((stopped.parent / "control.jsonl").exists())

    def test_session_stop_finds_the_newest_live_run_behind_a_stopped_one(self):
        newer = self.make_run(
            "newer-stopped", {"t": 1, "event": "stopped", "frames": 1, "samples": 0}
        )
        older = self.make_run("older-live", {"t": 1, "event": "session.started"}, age=2)
        status, body = self.post("/api/session/stop")
        self.assertEqual(status, 200)
        self.assertIs(body["stopped"], True)
        self.assertEqual(body["run_id"], "older-live")
        self.assertFalse((newer.parent / "control.jsonl").exists())
        lines = (older.parent / "control.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual([json.loads(x) for x in lines], [{"type": "stop"}])


class ApiAskTests(ApiTestCase):
    def test_ask_without_runs_explains_what_to_do(self):
        status, body = self.post("/api/ask", {"text": "hello"})
        self.assertEqual(status, 400)
        self.assertEqual(
            body, {"ok": False, "error": "No run yet. Start a session first."}
        )

    def test_ask_appends_to_the_newest_run_control_file(self):
        self.make_run("old", {"t": 1, "event": "session.started"}, age=20)
        log = self.make_run("new", {"t": 1, "event": "session.started"}, age=0)
        control = log.parent / "control.jsonl"
        control.write_text('{"type":"ask","text":"earlier"}\n', encoding="utf-8")
        before = time.time()
        status, body = self.post("/api/ask", {"text": "  go left\nnow ☕  "})
        self.assertEqual(status, 200, body)
        self.assertEqual(body, {"ok": True, "run": "new"})
        lines = [json.loads(x) for x in control.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[0], {"type": "ask", "text": "earlier"})
        ask = lines[1]
        self.assertEqual(set(ask), {"type", "text", "from", "at"})
        self.assertEqual(ask["type"], "ask")
        self.assertEqual(ask["text"], "go left\nnow ☕")
        self.assertEqual(ask["from"], "dashboard")
        self.assertIsInstance(ask["at"], (int, float))
        self.assertGreaterEqual(ask["at"], before - 1)
        self.assertLessEqual(ask["at"], time.time() + 1)
        self.assertFalse((self.runs / "old" / "control.jsonl").exists())
        self.assertEqual(
            sorted(p.name for p in log.parent.iterdir()), ["control.jsonl", "events.jsonl"]
        )

    def test_ask_accepts_remote_origin_for_remote_audio_suppression(self):
        log = self.make_run("run-remote", {"t": 1, "event": "session.started"})
        status, body = self.post("/api/ask", {"text": "from overlay", "from": "remote"})
        self.assertEqual(status, 200, body)
        ask = json.loads((log.parent / "control.jsonl").read_text(encoding="utf-8").strip())
        self.assertEqual(ask["from"], "remote")
        status, body = self.post("/api/ask", {"text": "second", "from": "not-a-source"})
        self.assertEqual(status, 200, body)
        asks = [
            json.loads(line)
            for line in (log.parent / "control.jsonl").read_text(encoding="utf-8").splitlines()
        ]
        self.assertEqual(asks[-1]["from"], "dashboard")

    def test_ask_chooses_explicit_pinned_or_newest_and_validates_run(self):
        self.make_run("run-a", {"t": 1, "event": "session.started"}, age=10)
        self.make_run("run-b", {"t": 1, "event": "session.started"}, age=0)
        status, body = self.post("/api/ask", {"text": "one", "run": "run-a"})
        self.assertEqual((status, body), (200, {"ok": True, "run": "run-a"}))
        self.assertTrue((self.runs / "run-a" / "control.jsonl").exists())
        # Unknown or path-like run ids fall back to the newest scanned run.
        for wanted in ("missing", "../../escape", 5, None):
            with self.subTest(wanted=wanted):
                status, body = self.post("/api/ask", {"text": "two", "run": wanted})
                self.assertEqual((status, body), (200, {"ok": True, "run": "run-b"}))
        self.assertFalse((self.temp / "escape").exists())
        self.assertFalse((self.runs / "escape").exists())
        # A pinned dashboard prefers its pinned run unless a valid run is named.
        self.start_server(pinned="run-a")
        status, body = self.post("/api/ask", {"text": "three"})
        self.assertEqual((status, body), (200, {"ok": True, "run": "run-a"}))
        status, body = self.post("/api/ask", {"text": "four", "run": "run-b"})
        self.assertEqual((status, body), (200, {"ok": True, "run": "run-b"}))
        status, body = self.post("/api/ask", {"text": "five", "run": "nope"})
        self.assertEqual((status, body), (200, {"ok": True, "run": "run-a"}))
        lines = [
            json.loads(x)
            for x in (self.runs / "run-a" / "control.jsonl")
            .read_text(encoding="utf-8")
            .splitlines()
        ]
        self.assertEqual([x["text"] for x in lines], ["one", "three", "five"])
        lines_b = [
            json.loads(x)
            for x in (self.runs / "run-b" / "control.jsonl")
            .read_text(encoding="utf-8")
            .splitlines()
        ]
        self.assertEqual([x["text"] for x in lines_b], ["two", "two", "two", "two", "four"])

    def test_ask_validates_text(self):
        log = self.make_run("run", {"t": 1, "event": "session.started"})
        control = log.parent / "control.jsonl"
        bad = [
            {},
            {"text": ""},
            {"text": "   \n\t "},
            {"text": 5},
            {"text": None},
            {"text": ["hello"]},
            {"text": "x" * 1001},
        ]
        for body in bad:
            with self.subTest(body=body):
                status, reply = self.post("/api/ask", body)
                self.assertEqual(status, 400, reply)
                self.assertIs(reply["ok"], False)
                self.assertIsInstance(reply["error"], str)
                self.assertFalse(control.exists())
        for raw in (b"{broken", b"[]", b'"text"', b""):
            with self.subTest(raw=raw):
                status, data = self.post_raw("/api/ask", raw)
                self.assertEqual(status, 400)
                self.assertIs(json.loads(data.decode("utf-8"))["ok"], False)
        self.assertFalse(control.exists())
        status, body = self.post("/api/ask", {"text": "x" * 1000})
        self.assertEqual((status, body), (200, {"ok": True, "run": "run"}))
        self.assertEqual(
            json.loads(control.read_text(encoding="utf-8"))["text"], "x" * 1000
        )


class ApiMiscTests(ApiTestCase):
    def test_session_log_tail(self):
        status, body = self.get_json("/api/session/log")
        self.assertEqual(status, 200)
        self.assertIs(body["ok"], False)
        self.assertIn("error", body)
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self.log_path.write_bytes(b"HEAD\n" + b"x" * 9000 + b"\nTAIL\n")
        status, body = self.get_json("/api/session/log")
        self.assertEqual(status, 200)
        self.assertIs(body["ok"], True)
        self.assertEqual(body["path"], "dashboard-session.log")
        self.assertTrue(body["text"].endswith("TAIL\n"))
        self.assertNotIn("HEAD", body["text"])
        self.assertLessEqual(len(body["text"].encode("utf-8")), 8192 + 16)
        self.log_path.write_bytes(b"bad \xff bytes")
        _, body = self.get_json("/api/session/log")
        self.assertIn("\ufffd", body["text"])

    def test_unknown_routes_and_non_json_pages(self):
        for path in ("/api/nope", "/api/session/nope"):
            status, body = self.get_json(path)
            self.assertEqual(status, 404)
            self.assertEqual(body, {"ok": False, "error": "Not found."})
            status, body = self.post(path, {})
            self.assertEqual(status, 404)
            self.assertEqual(body, {"ok": False, "error": "Not found."})
        status, raw = self.get_raw("/server.py")
        self.assertEqual(status, 404)
        self.assertNotIn(b"def ", raw)
        status, body = self.post("/api/settings", None)
        self.assertEqual(status, 200)
        self.assertIs(body["ok"], True)

    def test_freefall_present_checks_windows_install_and_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(dashboard_server.os, "name", "nt"), mock.patch.dict(
                os.environ, {"LOCALAPPDATA": tmp}
            ), mock.patch.object(dashboard_server.shutil, "which", return_value=None):
                self.assertFalse(dashboard_server.freefall_present())
                exe = Path(tmp) / "Programs" / "Freefall" / "freefall-app.exe"
                exe.parent.mkdir(parents=True)
                exe.write_text("x", encoding="utf-8")
                self.assertTrue(dashboard_server.freefall_present())
            with mock.patch.object(
                dashboard_server.os, "name", "posix"
            ), mock.patch.object(
                dashboard_server.shutil, "which", return_value="/usr/bin/freefall"
            ) as which:
                self.assertTrue(dashboard_server.freefall_present())
                which.assert_called_with("freefall")
            with mock.patch.object(
                dashboard_server.os, "name", "posix"
            ), mock.patch.object(dashboard_server.shutil, "which", return_value=None):
                self.assertFalse(dashboard_server.freefall_present())


def make_wav(seconds=6.0, rate=16000, channels=1, width=2):
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as audio:
        audio.setnchannels(channels)
        audio.setsampwidth(width)
        audio.setframerate(rate)
        audio.writeframes(b"\x00" * int(seconds * rate) * channels * width)
    return buffer.getvalue()


class TtsApiTests(ApiTestCase):
    def post_voice(self, name, raw, content_type="audio/wav"):
        request = urllib.request.Request(
            f"{self.url}/api/voices?name={name}",
            data=raw,
            method="POST",
            headers={"Content-Type": content_type},
        )
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, json.loads(exc.read().decode("utf-8"))

    def test_state_reports_tts_availability(self):
        status, state = self.get_json("/api/state")
        self.assertEqual(status, 200)
        self.assertEqual(set(state["tts"]["available"]), {"chatterbox", "kokoro", "piper", "sapi"})
        self.assertIn("chatterbox", state["tts"]["engines"])
        self.assertFalse(state["tts"]["available"]["chatterbox"])
        self.assertFalse(state["tts"]["available"]["kokoro"])
        cb = self.screen / ".tts-venv" / "Scripts" / "python.exe"
        cb.parent.mkdir(parents=True)
        cb.write_text("x", encoding="utf-8")
        (self.screen / "tts_worker.py").write_text("# worker", encoding="utf-8")
        kokoro = self.data / "models" / "kokoro"
        kokoro.mkdir(parents=True)
        (kokoro / "kokoro-v1.0.onnx").write_bytes(b"model")
        (kokoro / "voices-v1.0.bin").write_bytes(b"voices")
        status, state = self.get_json("/api/state")
        self.assertTrue(state["tts"]["available"]["chatterbox"])
        self.assertTrue(state["tts"]["available"]["kokoro"])

    def test_tts_voices_endpoint_lists_engine_voices(self):
        status, kokoro = self.get_json("/api/tts/voices?engine=kokoro")
        self.assertEqual(status, 200)
        self.assertEqual(kokoro["engine"], "kokoro")
        self.assertEqual(len(kokoro["voices"]), 54)
        self.assertIn("af_heart", [v["id"] for v in kokoro["voices"]])
        self.assertEqual(kokoro["voices"][0]["group"], "Kokoro voices")

        shipped = self.screen / "voices"
        shipped.mkdir(parents=True)
        (shipped / "nova.wav").write_bytes(b"RIFF")
        custom = self.data / "voices"
        custom.mkdir(parents=True)
        (custom / "my_voice.wav").write_bytes(b"RIFF")
        status, chatterbox = self.get_json("/api/tts/voices?engine=chatterbox")
        self.assertEqual(status, 200)
        ids = [v["id"] for v in chatterbox["voices"]]
        self.assertEqual(ids[0], "")
        self.assertIn("my_voice", ids)
        self.assertIn("nova", ids)
        self.assertLess(ids.index("my_voice"), ids.index("nova"))

        with mock.patch.object(
            dashboard_server, "sapi_voice_names", return_value=["Microsoft Zira Desktop"]
        ) as names:
            status, sapi = self.get_json("/api/tts/voices?engine=sapi")
        self.assertEqual(status, 200)
        self.assertEqual([v["id"] for v in sapi["voices"]], ["", "Microsoft Zira Desktop"])
        names.assert_called_once()

        status, unknown = self.get_json("/api/tts/voices?engine=bogus")
        self.assertEqual(status, 200)
        self.assertEqual(unknown["engine"], "auto")
        auto_ids = [v["id"] for v in unknown["voices"]]
        self.assertIn("af_heart", auto_ids)
        self.assertIn("nova", auto_ids)
        self.assertIn("", auto_ids)

    def test_voice_upload_validates_and_stores_reference_wav(self):
        raw = make_wav(6.0)
        status, body = self.post_voice("my_voice", raw)
        self.assertEqual(status, 200, body)
        self.assertIs(body["ok"], True)
        self.assertEqual(body["voice"]["id"], "my_voice")
        self.assertEqual(body["voice"]["label"], "My Voice")
        self.assertEqual(body["voice"]["group"], "Your voices")
        self.assertAlmostEqual(body["voice"]["duration"], 6.0, places=1)
        self.assertEqual(body["voice"]["sample_rate"], 16000)
        target = self.data / "voices" / "my_voice.wav"
        self.assertEqual(target.read_bytes(), raw)
        _, listed = self.get_json("/api/tts/voices?engine=chatterbox")
        self.assertIn("my_voice", [v["id"] for v in listed["voices"]])
        # The uploaded voice is a valid settings value and previews with it.
        status, body = self.post("/api/settings", {"tts_engine": "chatterbox", "tts_voice": "my_voice"})
        self.assertEqual(status, 200)
        self.assertEqual(body["settings"]["tts_voice"], "my_voice")

        status, body = self.post_voice("short", make_wav(1.0))
        self.assertEqual(status, 400)
        self.assertIn("5 seconds", body["error"])
        self.assertFalse((self.data / "voices" / "short.wav").exists())

        status, body = self.post_voice("not_wav", b"hello world" * 20)
        self.assertEqual(status, 400)
        self.assertIn("RIFF", body["error"])

        status, body = self.post_voice("default", raw)
        self.assertEqual(status, 400)
        status, body = self.post_voice("..%2Fevil", raw)
        self.assertEqual(status, 400)
        status, body = self.post_voice("eight_bit", make_wav(6.0, width=1))
        self.assertEqual(status, 400)
        self.assertIn("16-bit", body["error"])
        status, body = self.post_voice("", raw)
        self.assertEqual(status, 400)

    def test_voice_upload_rejects_oversized_body_before_reading(self):
        request = urllib.request.Request(
            f"{self.url}/api/voices?name=big",
            data=b"",
            method="POST",
            headers={"Content-Length": str(dashboard_server.MAX_VOICE_BYTES + 1)},
        )
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(request, timeout=5)
        caught.exception.close()
        self.assertEqual(caught.exception.code, 413)

    def test_tts_preview_endpoint_and_wav_serving(self):
        data_dir = self.data

        class FakePreview:
            def __init__(self):
                self.calls = []

            def close(self):
                pass

            def synthesize(self, text=None, engine=None, voice=None, speed=None):
                self.calls.append({"text": text, "engine": engine, "voice": voice, "speed": speed})
                folder = data_dir / "preview"
                folder.mkdir(parents=True, exist_ok=True)
                (folder / "voice-preview.wav").write_bytes(make_wav(0.5))
                return {"ok": True, "url": "/api/tts/preview.wav?v=1", "engine": "kokoro", "voice": voice, "duration": 0.5, "text": text}

        fake = FakePreview()
        self.server.preview = fake
        status, body = self.post("/api/tts/preview", {})
        self.assertEqual(status, 200, body)
        self.assertIs(body["ok"], True)
        call = fake.calls[-1]
        self.assertEqual(call["engine"], "auto")
        self.assertEqual(call["voice"], "")
        self.assertEqual(call["speed"], 1.0)
        self.assertEqual(call["text"], dashboard_server.PREVIEW_TEXT)

        status, body = self.post(
            "/api/tts/preview",
            {"engine": "kokoro", "voice": "am_michael", "speed": 1.2, "text": "Hello there"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(fake.calls[-1], {"text": "Hello there", "engine": "kokoro", "voice": "am_michael", "speed": 1.2})

        status, raw = self.get_raw("/api/tts/preview.wav")
        self.assertEqual(status, 200)
        with wave.open(io.BytesIO(raw), "rb") as audio:
            self.assertAlmostEqual(audio.getnframes() / audio.getframerate(), 0.5, places=2)

        for bad in (
            {"engine": "nope"},
            {"engine": "kokoro", "voice": 7},
            {"engine": "kokoro", "speed": 9},
            {"engine": "kokoro", "speed": True},
            {"engine": "kokoro", "text": ""},
            {"engine": "kokoro", "text": "x" * 301},
        ):
            with self.subTest(bad=bad):
                before = len(fake.calls)
                status, body = self.post("/api/tts/preview", bad)
                self.assertEqual(status, 400, body)
                self.assertEqual(len(fake.calls), before)

        # Settings supply defaults when the body leaves fields out.
        self.write_settings_file({**SETTINGS_DEFAULTS, "tts_engine": "kokoro", "tts_voice": "af_heart", "tts_speed": 1.3})
        status, body = self.post("/api/tts/preview", {})
        self.assertEqual(status, 200)
        self.assertEqual(fake.calls[-1]["engine"], "kokoro")
        self.assertEqual(fake.calls[-1]["voice"], "af_heart")
        self.assertEqual(fake.calls[-1]["speed"], 1.3)

        status, body = self.post("/api/tts/preview", {"engine": "sapi", "voice": "", "speed": 1.0})
        fake.synthesize = lambda **kwargs: (_ for _ in ()).throw(RuntimeError("worker exited"))
        status, body = self.post("/api/tts/preview", {"engine": "sapi"})
        self.assertEqual(status, 502)
        self.assertIn("worker exited", body["error"])

    def test_tts_preview_wav_missing(self):
        status, body = self.get_json("/api/tts/preview.wav")
        self.assertEqual(status, 404)
        self.assertIs(body["ok"], False)

    def test_preview_service_persistent_worker_round_trip(self):
        fake_screen = self.temp / "preview-screen"
        fake_screen.mkdir()
        script = fake_screen / "tts_cli.py"
        script.write_text(
            "import json, os, sys, time, wave\n"
            "def wav(path):\n"
            "    with wave.open(path, 'wb') as w:\n"
            "        w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000); w.writeframes(b'\\x00\\x00' * 8000)\n"
            "for line in sys.stdin:\n"
            "    req = json.loads(line)\n"
            "    if req.get('voice') == 'boom':\n"
            "        print(json.dumps({'ok': False, 'error': 'bad voice'}), flush=True); continue\n"
            "    wav(req['output'])\n"
            "    print(json.dumps({'ok': True, 'engine': req.get('engine'), 'voice': req.get('voice') or 'default', 'duration': 0.5, 'gen_seconds': 0.01, 'load_seconds': 0.0, 'device': 'test', 'pid': os.getpid(), 'speed': req.get('speed')}), flush=True)\n",
            encoding="utf-8",
        )
        fake_server = types.SimpleNamespace(
            screen_agent=fake_screen,
            data_dir=self.temp / "preview-data",
            popen=subprocess.Popen,
        )
        service = dashboard_server.TtsPreviewService(fake_server)
        self.addCleanup(service.close)
        with mock.patch.object(dashboard_server, "agent_python", return_value=[sys.executable]):
            result = service.synthesize(text="Hello there", engine="kokoro", voice="af_heart", speed=1.1)
            self.assertIs(result["ok"], True)
            self.assertEqual(result["engine"], "kokoro")
            self.assertEqual(result["voice"], "af_heart")
            self.assertIn("/api/tts/preview.wav?v=", result["url"])
            self.assertEqual(result["duration"], 0.5)
            preview = self.temp / "preview-data" / "preview" / "voice-preview.wav"
            self.assertTrue(preview.is_file())
            with wave.open(str(preview), "rb") as audio:
                self.assertAlmostEqual(audio.getnframes() / 16000, 0.5)
            first_pid = service.proc.pid
            result2 = service.synthesize(text="Again", engine="sapi", voice="", speed=1.0)
            self.assertEqual(service.proc.pid, first_pid)  # same warm worker on the second request
            self.assertEqual(result2["engine"], "sapi")
            with self.assertRaises(RuntimeError) as caught:
                service.synthesize(text="Boom", engine="kokoro", voice="boom", speed=1.0)
            self.assertIn("bad voice", str(caught.exception))
            self.assertTrue(preview.is_file())  # the previous good preview stays intact
            self.assertEqual(service.synthesize(text="Ok", engine="kokoro", voice="af_heart", speed=1.0)["engine"], "kokoro")
            # Validation happens before the worker starts.
            with self.assertRaises(ValueError):
                service.synthesize(text="", engine="kokoro")
            with self.assertRaises(ValueError):
                service.synthesize(text="x" * 301, engine="kokoro")
        service.close()
        self.assertIsNone(service.proc)


class AuthTests(ApiTestCase):
    def raw_request(self, path, method="GET", data=None, headers=None):
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *args, **kwargs):
                return None

        opener = urllib.request.build_opener(NoRedirect)
        request = urllib.request.Request(
            self.url + path, data=data, method=method, headers=dict(headers or {})
        )
        try:
            with opener.open(request, timeout=10) as response:
                return response.status, response.headers, response.read()
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, exc.headers, exc.read()

    def test_health_is_open_but_token_gates_the_rest(self):
        status, body = self.get_json("/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(body["ok"], True)
        self.assertEqual(body["app"], "gpt-live-dashboard")
        with mock.patch.dict(os.environ, {"DASHBOARD_TOKEN": "s3cret"}):
            status, body = self.get_json("/api/health")
            self.assertEqual(status, 200)
            status, raw = self.get_raw("/api/state")
            self.assertEqual(status, 401)
            self.assertIn("Unauthorized", json.loads(raw)["error"])
            for page in ("/", "/remote", "/overlay"):
                status, raw = self.get_raw(page)
                self.assertEqual(status, 401)
                self.assertIn(b"Unlock screen agent", raw)
                self.assertIn(b'id="token"', raw)
                self.assertIn(b"/api/auth", raw)
                self.assertIn(("location.replace(\"%s\")" % page).encode("utf-8"), raw)
                self.assertNotIn(b"https://", raw)
            status, _, raw = self.raw_request(
                "/api/state", headers={"Authorization": "Bearer s3cret"}
            )
            self.assertEqual(status, 200)
            self.assertIs(json.loads(raw)["ok"], True)
            status, _, raw = self.raw_request("/api/state", headers={"X-Dashboard-Token": "s3cret"})
            self.assertEqual(status, 200)
            status, _, raw = self.raw_request("/api/state?token=s3cret")
            self.assertEqual(status, 200)
            status, body = self.get_json("/api/state?token=wrong")
            self.assertEqual(status, 401)
            # POST auth sets the HttpOnly cookie.
            status, headers, raw = self.raw_request(
                "/api/auth",
                method="POST",
                data=json.dumps({"token": "wrong"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(status, 401)
            status, headers, raw = self.raw_request(
                "/api/auth",
                method="POST",
                data=json.dumps({"token": "s3cret"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(status, 200)
            cookie = headers.get("Set-Cookie") or ""
            self.assertIn("gpt_live_token=s3cret", cookie)
            self.assertIn("HttpOnly", cookie)
            self.assertIn("SameSite=Lax", cookie)
            status, _, raw = self.raw_request(
                "/api/state", headers={"Cookie": "gpt_live_token=s3cret"}
            )
            self.assertEqual(status, 200)
            # Visiting a page with ?token= sets the cookie and strips the token.
            for page in ("/", "/remote", "/overlay"):
                status, headers, raw = self.raw_request(page + "?token=s3cret")
                self.assertEqual(status, 302)
                self.assertEqual(headers.get("Location"), page)
                self.assertIn("gpt_live_token=s3cret", headers.get("Set-Cookie") or "")
            status, headers, raw = self.raw_request(
                "/remote", headers={"Cookie": "gpt_live_token=s3cret"}
            )
            self.assertEqual(status, 200)
            self.assertIn(b"Remote voice", raw)
            status, headers, raw = self.raw_request(
                "/overlay", headers={"Cookie": "gpt_live_token=s3cret"}
            )
            self.assertEqual(status, 200)
            self.assertIn(b"GPT-Live Overlay", raw)
            # Only known pages are kept as the post-login destination.
            self.assertIn('location.replace("/overlay")', dashboard_server.login_page("/overlay"))
            self.assertIn('location.replace("/")', dashboard_server.login_page("/elsewhere"))
            # Write paths are gated before reading bodies.
            status, raw = self.post_raw("/api/settings", b"{}")
            self.assertEqual(status, 401)
            status, raw = self.post_raw("/api/tts/preview", b"{}")
            self.assertEqual(status, 401)
            status, raw = self.post_raw("/api/remote/voice?run=latest", b"x")
            self.assertEqual(status, 401)
            status, raw = self.post_raw("/api/remote/transcribe", b"x")
            self.assertEqual(status, 401)

    def test_token_file_and_env_precedence(self):
        token_path = self.data / "dashboard-token.txt"
        token_path.parent.mkdir(parents=True, exist_ok=True)
        token_path.write_text("file-token\n", encoding="utf-8")
        with mock.patch.dict(os.environ, {"DASHBOARD_TOKEN": ""}):
            self.assertEqual(dashboard_server.auth_token(self.data), "file-token")
            status, _, raw = self.raw_request(
                "/api/state", headers={"Authorization": "Bearer file-token"}
            )
            self.assertEqual(status, 200)
            status, _, raw = self.raw_request("/api/state")
            self.assertEqual(status, 401)
        with mock.patch.dict(os.environ, {"DASHBOARD_TOKEN": "env-token"}):
            self.assertEqual(dashboard_server.auth_token(self.data), "env-token")
            status, _, raw = self.raw_request(
                "/api/state", headers={"Authorization": "Bearer env-token"}
            )
            self.assertEqual(status, 200)
            status, _, raw = self.raw_request(
                "/api/state", headers={"Authorization": "Bearer file-token"}
            )
            self.assertEqual(status, 401)
        # Auth disabled again when neither env nor file is present.
        token_path.unlink()
        status, body = self.get_json("/api/state")
        self.assertEqual(status, 200)

    def test_auth_endpoint_reports_disabled_when_no_token(self):
        status, body = self.post("/api/auth", {"token": "anything"})
        self.assertEqual(status, 200)
        self.assertEqual(body, {"ok": True, "auth_required": False})
        self.assertEqual(dashboard_server.cookie_header("t"), "gpt_live_token=t; HttpOnly; SameSite=Lax; Path=/; Max-Age=2592000")


class RemoteVoiceTests(ApiTestCase):
    class FakeSpeech:
        def __init__(self, text="what is on the screen", error=None):
            self.text = text
            self.error = error
            self.calls = []

        def close(self):
            pass

        def transcribe(self, path, model=None):
            self.calls.append((str(path), model))
            if self.error:
                raise self.error
            return {"text": self.text, "model": model or "base", "seconds": 0.25}

    def post_bytes(self, path, data, content_type="audio/webm;codecs=opus", headers=None):
        request = urllib.request.Request(
            self.url + path,
            data=data,
            method="POST",
            headers={"Content-Type": content_type, **(headers or {})},
        )
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, json.loads(exc.read().decode("utf-8"))

    def live_run(self, run_id="20260101-000001"):
        self.make_run(run_id, {"t": 0, "event": "session.started", "model": "auto/best-free"})
        return run_id

    def patch_convert(self, seconds=1.0):
        def convert(source, target, timeout=60):
            Path(target).write_bytes(make_wav(seconds, rate=16000))
            return Path(target)

        return mock.patch.object(dashboard_server, "convert_to_wav", side_effect=convert)

    def test_voice_upload_transcribes_and_asks_the_live_run(self):
        run_id = self.live_run()
        fake = self.FakeSpeech("  What is   on the screen?  ")
        self.server.preview = fake
        with self.patch_convert(1.0):
            status, body = self.post_bytes("/api/remote/voice?run=" + run_id, b"fake-webm-audio")
        self.assertEqual(status, 200, body)
        self.assertEqual(body["ok"], True)
        self.assertEqual(body["text"], "What is on the screen?")
        self.assertEqual(body["run"], run_id)
        self.assertEqual(body["duration"], 1.0)
        self.assertEqual(body["stt_seconds"], 0.25)
        self.assertEqual(body["stt_model"], "base")
        self.assertEqual(len(fake.calls), 1)
        self.assertTrue(fake.calls[0][0].endswith("-16k.wav"))
        control = self.runs / run_id / "control.jsonl"
        line = json.loads(control.read_text(encoding="utf-8").strip())
        self.assertEqual(line["type"], "ask")
        self.assertEqual(line["text"], "What is on the screen?")
        self.assertEqual(line["from"], "remote")
        self.assertEqual(list((self.data / "remote").glob("*")), [])

    def test_voice_upload_requires_a_live_run(self):
        fake = self.FakeSpeech("hello")
        self.server.preview = fake
        with self.patch_convert(1.0):
            status, body = self.post_bytes("/api/remote/voice", b"audio")
            self.assertEqual(status, 400)
            self.assertIn("No run yet", body["error"])
            # Stopped run.
            self.make_run("20260101-000002", {"t": 0, "event": "session.started"}, {"t": 3, "event": "stopped"})
            status, body = self.post_bytes("/api/remote/voice", b"audio")
            self.assertEqual(status, 409)
            self.assertIn("No live session", body["error"])
            # Old run with no running dashboard process.
            self.make_run("20260101-000003", {"t": 0, "event": "session.started"}, age=120)
            status, body = self.post_bytes("/api/remote/voice", b"audio")
            self.assertEqual(status, 409)

    def test_voice_upload_validation_and_errors(self):
        run_id = self.live_run()
        self.server.preview = self.FakeSpeech("hello")
        with self.patch_convert(1.0):
            status, body = self.post_bytes("/api/remote/voice?run=" + run_id, b"")
            self.assertEqual(status, 400)
            self.assertIn("Upload a microphone recording", body["error"])
        request = urllib.request.Request(
            f"{self.url}/api/remote/voice?run={run_id}",
            data=b"",
            method="POST",
            headers={"Content-Length": str(dashboard_server.MAX_REMOTE_AUDIO + 1)},
        )
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(request, timeout=5)
        caught.exception.close()
        self.assertEqual(caught.exception.code, 413)
        with mock.patch.object(
            dashboard_server, "convert_to_wav", side_effect=ValueError("bad audio")
        ):
            status, body = self.post_bytes("/api/remote/voice?run=" + run_id, b"audio")
            self.assertEqual(status, 400)
            self.assertIn("bad audio", body["error"])
        with mock.patch.object(
            dashboard_server, "convert_to_wav", side_effect=RuntimeError("ffmpeg missing")
        ):
            status, body = self.post_bytes("/api/remote/voice?run=" + run_id, b"audio")
            self.assertEqual(status, 503)
            self.assertIn("ffmpeg missing", body["error"])
        with self.patch_convert(0.1):
            status, body = self.post_bytes("/api/remote/voice?run=" + run_id, b"audio")
            self.assertEqual(status, 400)
            self.assertIn("too short", body["error"])
        with self.patch_convert(1.0), mock.patch.object(
            dashboard_server, "wav_duration", return_value=61.0
        ):
            status, body = self.post_bytes("/api/remote/voice?run=" + run_id, b"audio")
            self.assertEqual(status, 413)
            self.assertIn("60 seconds", body["error"])
        self.server.preview = self.FakeSpeech(error=RuntimeError("stt down"))
        with self.patch_convert(1.0):
            status, body = self.post_bytes("/api/remote/voice?run=" + run_id, b"audio")
            self.assertEqual(status, 502)
            self.assertIn("stt down", body["error"])
        self.server.preview = self.FakeSpeech("   ")
        with self.patch_convert(1.0):
            status, body = self.post_bytes("/api/remote/voice?run=" + run_id, b"audio")
            self.assertEqual(status, 422)
            self.assertIn("couldn't hear", body["error"])
        self.server.preview = self.FakeSpeech("word " * 250)
        with self.patch_convert(1.0):
            status, body = self.post_bytes("/api/remote/voice?run=" + run_id, b"audio")
            self.assertEqual(status, 413)
            self.assertIn("1000 characters", body["error"])
        self.assertFalse((self.runs / run_id / "control.jsonl").exists())

    def test_transcribe_endpoint_returns_text_without_asking_the_agent(self):
        fake = self.FakeSpeech("  Hey   Live, open the report  ")
        self.server.preview = fake
        with self.patch_convert(1.4):
            status, body = self.post_bytes("/api/remote/transcribe", b"fake-webm-audio")
        self.assertEqual(status, 200, body)
        self.assertEqual(body["ok"], True)
        self.assertEqual(body["text"], "Hey Live, open the report")
        self.assertEqual(body["duration"], 1.4)
        self.assertEqual(body["stt_seconds"], 0.25)
        self.assertEqual(body["stt_model"], "base")
        self.assertNotIn("run", body)
        self.assertEqual(len(fake.calls), 1)
        # No live run is required and nothing is queued for the agent.
        self.assertEqual(list(self.runs.glob("*/control.jsonl")), [])
        self.assertEqual(list((self.data / "remote").glob("*")), [])

    def test_transcribe_endpoint_validates_audio(self):
        self.server.preview = self.FakeSpeech("hello")
        with self.patch_convert(1.0):
            status, body = self.post_bytes("/api/remote/transcribe", b"")
            self.assertEqual(status, 400)
            self.assertIn("Upload a microphone recording", body["error"])
        with mock.patch.object(
            dashboard_server, "convert_to_wav", side_effect=RuntimeError("ffmpeg missing")
        ):
            status, body = self.post_bytes("/api/remote/transcribe", b"audio")
            self.assertEqual(status, 503)
            self.assertIn("ffmpeg missing", body["error"])
        self.server.preview = self.FakeSpeech("   ")
        with self.patch_convert(1.0):
            status, body = self.post_bytes("/api/remote/transcribe", b"audio")
            self.assertEqual(status, 422)
            self.assertIn("couldn't hear", body["error"])

    def test_remote_replies_and_audio_serving(self):
        run_id = "20260101-000010"
        events = [
            {"t": 0, "event": "session.started", "model": "auto/best-free"},
            {"t": 2.0, "event": "reply", "text": "First answer.", "audio_file": "speech-1.wav", "tts_engine": "chatterbox", "tts_voice": "nova", "audio_samples": 100},
            {"t": 3.0, "event": "stats", "frames": 1, "samples": 100},
            {"t": 4.0, "event": "reply", "text": "No audio reply.", "audio_file": "speech-2.wav"},
        ]
        self.make_run(run_id, *events)
        raw_audio = make_wav(0.5, rate=24000)
        (self.runs / run_id / "speech-1.wav").write_bytes(raw_audio)
        status, body = self.get_json(f"/api/remote/replies?run={run_id}")
        self.assertEqual(status, 200)
        self.assertEqual(body["run"], run_id)
        self.assertEqual(body["total"], 2)
        self.assertEqual(len(body["replies"]), 2)
        first, second = body["replies"]
        self.assertEqual(first["text"], "First answer.")
        self.assertEqual(first["tts_engine"], "chatterbox")
        self.assertEqual(first["tts_voice"], "nova")
        start_at = time.mktime(time.strptime(run_id, "%Y%m%d-%H%M%S"))
        self.assertAlmostEqual(first["at"], start_at + 2.0, places=3)
        self.assertAlmostEqual(second["at"], start_at + 4.0, places=3)
        self.assertIn(f"/api/audio?run={run_id}&file=speech-1.wav&v=", first["audio_url"])
        self.assertIsNone(second["audio_url"])
        status, served = self.get_raw(first["audio_url"])
        self.assertEqual(status, 200)
        self.assertEqual(served, raw_audio)
        for path, expected in (
            (f"/api/audio?run={run_id}&file=../events.jsonl", 400),
            (f"/api/audio?run={run_id}&file=notes.md", 400),
            (f"/api/audio?run={run_id}&file=speech-9.wav", 404),
            ("/api/audio?run=unknown&file=speech-1.wav", 404),
        ):
            with self.subTest(path=path):
                status, body = self.get_json(path)
                self.assertEqual(status, expected)
        status, body = self.get_json("/api/remote/replies")
        self.assertEqual(status, 200)
        self.assertEqual(body["run"], run_id)
        status, body = self.get_json("/api/remote/replies?run=unknown")
        self.assertEqual(body["run"], run_id)
        # In-flight partial text is exposed while fresh; stale partial files are ignored.
        partial_path = self.runs / run_id / "partial.txt"
        partial_path.write_text("Streaming partial text", encoding="utf-8")
        status, body = self.get_json(f"/api/remote/replies?run={run_id}")
        self.assertEqual(body["partial"], "Streaming partial text")
        stale = time.time() - 60
        os.utime(partial_path, (stale, stale))
        status, body = self.get_json(f"/api/remote/replies?run={run_id}")
        self.assertEqual(body["partial"], "")
        partial_path.unlink()

    def test_remote_replies_with_no_runs(self):
        status, body = self.get_json("/api/remote/replies")
        self.assertEqual(status, 200)
        self.assertEqual(body, {"ok": True, "run": None, "replies": []})

    def test_preview_service_transcribe_round_trip(self):
        fake_screen = self.temp / "stt-screen"
        fake_screen.mkdir()
        (fake_screen / "tts_cli.py").write_text(
            "import json, sys\n"
            "for line in sys.stdin:\n"
            "    req = json.loads(line)\n"
            "    if req.get('cmd') == 'transcribe':\n"
            "        print(json.dumps({'ok': True, 'text': 'hello from whisper', 'model': req.get('model'), 'seconds': 0.42}), flush=True)\n"
            "    else:\n"
            "        print(json.dumps({'ok': False, 'error': 'unexpected'}), flush=True)\n",
            encoding="utf-8",
        )
        source = self.temp / "clip.wav"
        source.write_bytes(b"RIFF")
        fake_server = types.SimpleNamespace(
            screen_agent=fake_screen,
            data_dir=self.temp / "stt-data",
            popen=subprocess.Popen,
        )
        service = dashboard_server.TtsPreviewService(fake_server)
        self.addCleanup(service.close)
        with mock.patch.object(dashboard_server, "agent_python", return_value=[sys.executable]):
            result = service.transcribe(source, "base")
        self.assertEqual(result, {"text": "hello from whisper", "model": "base", "seconds": 0.42})

    def test_preview_service_warm_round_trip(self):
        fake_screen = self.temp / "warm-screen"
        fake_screen.mkdir()
        (fake_screen / "tts_cli.py").write_text(
            "import json, sys\n"
            "for line in sys.stdin:\n"
            "    req = json.loads(line)\n"
            "    if req.get('cmd') == 'warm':\n"
            "        print(json.dumps({'ok': True, 'warmed': True, 'model': req.get('model'), 'seconds': 0.01}), flush=True)\n"
            "    else:\n"
            "        print(json.dumps({'ok': False, 'error': 'unexpected'}), flush=True)\n",
            encoding="utf-8",
        )
        fake_server = types.SimpleNamespace(
            screen_agent=fake_screen,
            data_dir=self.temp / "warm-data",
            popen=subprocess.Popen,
        )
        service = dashboard_server.TtsPreviewService(fake_server)
        self.addCleanup(service.close)
        with mock.patch.object(dashboard_server, "agent_python", return_value=[sys.executable]):
            result = service.warm("base")
        self.assertEqual(
            result, {"ok": True, "warmed": True, "model": "base", "seconds": 0.01}
        )

    def test_remote_page_is_self_contained_and_has_voice_controls(self):
        import base64
        import re

        page = (HERE.parent / "remote.html").read_text(encoding="utf-8")
        for needed in (
            "getUserMedia",
            "MediaRecorder",
            "AudioContext",
            "/api/remote/voice?run=",
            "/api/remote/replies?run=",
            '"/api/auth"',
            'id="talkBtn"',
            'id="startBtn"',
            'id="stopBtn"',
            'id="chat"',
            'id="authOverlay"',
            'href="/"',
            "Tap to speak",
        ):
            with self.subTest(needed=needed):
                self.assertIn(needed, page)
        for remote in ("http://", "https://", "//cdn", "@import"):
            self.assertNotIn(remote, page.replace("http://www.w3.org", ""))
        icon = (HERE.parent / "icon.svg").read_bytes().replace(b"\r\n", b"\n")
        found = re.findall(r'(?:href|src)="data:image/svg\+xml;base64,([^"]+)"', page)
        self.assertEqual(len(found), 2)
        for data in found:
            self.assertEqual(base64.b64decode(data).replace(b"\r\n", b"\n"), icon)

    def test_overlay_page_is_self_contained_and_has_widget_controls(self):
        page = (HERE.parent / "overlay.html").read_text(encoding="utf-8")
        for needed in (
            'id="widget"',
            'id="orb"',
            'id="eq"',
            'class="galaxy-nebula"',
            'class="galaxy-swirl"',
            'class="galaxy-swirl swirl-b"',
            'class="galaxy-ring"',
            'class="galaxy-stars"',
            'class="galaxy-dust"',
            'class="galaxy-spark"',
            'id="expandBtn"',
            'id="muteBtn"',
            'id="clearChatBtn"',
            'id="bubbleCloseBtn"',
            'class="mute-btn"',
            'class="bubble-close"',
            'id="textBubble"',
            'id="summaryText"',
            'id="statusLine"',
            'id="panel"',
            'id="autoToggle"',
            'id="wakeToggle"',
            'id="wakePhrase"',
            'id="listenHint"',
            'id="chat"',
            'id="askInput"',
            'id="askBtn"',
            'id="startBtn"',
            'id="stopBtn"',
            'id="hideBtn"',
            "window.webkit.messageHandlers.overlay",
            'type: "resize"',
            'type: "drag"',
            'type: "dragEnd"',
            'type: "hide"',
            'type: "openMicSettings"',
            'data-mic-action="retry"',
            'data-mic-action="settings"',
            "window.gptLiveOverlay",
            "window.__overlayDiag",
            "getUserMedia",
            "MediaRecorder",
            "AudioContext",
            "startAutoListen",
            "setAutoListen",
            "requestMicAccess",
            "matchWake",
            "kickEq",
            "drawEq",
            "function clearChat",
            "clearChatBtn",
            "function dismissBubble",
            "scheduleNoticeHide",
            "NOTICE_LINGER_MS",
            "function runLocalCommand",
            "function showNotice",
            "partialActive",
            "data.partial",
            'from: "remote"',
            "/api/remote/voice?run=",
            "/api/remote/transcribe",
            "/api/remote/replies?run=",
            "/api/session/start",
            "/api/session/stop",
            "/api/ask",
            'class="stamp"',
            "formatClock",
            'href="/"',
            "Dashboard ↗",
            "min-width: 0",
        ):
            with self.subTest(needed=needed):
                self.assertIn(needed, page)
        for gone in ("drag to move", "Session stopped"):
            with self.subTest(gone=gone):
                self.assertNotIn(gone, page)
        for remote in ("http://", "https://", "//cdn", "@import"):
            self.assertNotIn(remote, page.replace("http://www.w3.org", ""))


class ControlPageTests(unittest.TestCase):
    def setUp(self):
        self.page = (HERE.parent / "index.html").read_text(encoding="utf-8")

    def test_control_panel_has_models_session_and_ask_controls(self):
        for needed in (
            '<section class="panel" id="control">',
            'id="omniDot"',
            'id="omniText"',
            'id="refreshModels"',
            'id="liveModel"',
            'id="liveModelInput"',
            'id="backendModel"',
            'id="backendModelInput"',
            'id="agentModelInput"',
            'id="startBtn"',
            'id="stopBtn"',
            'id="sessionInfo"',
            'id="askInput"',
            'id="askBtn"',
            'data-ask="/explain"',
            'data-ask="/changes"',
            'data-ask="/next"',
            'id="logBtn"',
            'id="logTail"',
            'id="ttsEngineInput"',
            'id="ttsVoiceSelect"',
            'id="ttsSpeedInput"',
            'id="ttsSpeedValue"',
            'id="ttsPreviewBtn"',
            'id="voiceUploadInput"',
            'id="ttsAudio"',
            'id="ttsMsg"',
            'id="ttsAvail"',
            '"/api/tts/voices?engine="',
            '"/api/tts/preview"',
            '"/api/voices?name="',
            "function previewVoice(",
            "function uploadVoice(",
            "function loadVoices(",
            "Free routers",
            "Free models",
            "Local Ollama",
            "All models",
            '"/api/state"',
            '"/api/models"',
            '"/api/settings"',
            '"/api/session/start"',
            '"/api/session/stop"',
            '"/api/ask"',
            "setInterval(pollState, 3000)",
            "function saveSettings(",
            "function startSession(",
            "function stopSession(",
            "function sendAsk(",
            "applies next turn",
        ):
            with self.subTest(needed=needed):
                self.assertIn(needed, self.page)

    def test_empty_overlay_only_covers_the_main_area(self):
        self.assertNotIn("#empty { position: fixed", self.page)
        self.assertIn("#empty { position: absolute; inset: 0;", self.page)
        self.assertIn("Pick models above and press <b>Start session</b>", self.page)
        self.assertIn('<select id="agentModeInput"><option value="pi">pi</option><option value="herdr">herdr</option></select>', self.page)
        self.assertIn('<input id="voiceInput" type="checkbox">', self.page)

    def test_control_panel_keeps_selections_and_caps_the_full_list(self):
        for needed in (
            "buckets.all.slice(0, 400)",
            "if (current && !shown.has(current)) rest.push({ id: current });",
            "if (document.activeElement === sel) return;",
            "if (!force && (document.activeElement === el || dirty.has(key))) return;",
            "modelsBusy",
            "stateBusy",
        ):
            with self.subTest(needed=needed):
                self.assertIn(needed, self.page)


if __name__ == "__main__":
    unittest.main()
