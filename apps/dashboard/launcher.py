"""Desktop launcher for the GPT-Live Screen Agent dashboard.

Run this with ``pythonw.exe`` (the desktop shortcut does) so no console window
appears. It starts ``server.py`` in the background when needed, remembers the
URL in ``apps/screen-agent/.data/dashboard.json`` (written by the server), and
opens the dashboard in a chromeless Edge/Chrome app window. Standard library
only; no venv required.

    pythonw launcher.py            start if needed and open the app window
    python launcher.py --no-open   ensure the server is running (no window)
    python launcher.py --status    JSON status; exit 0 when running
    python launcher.py --stop      stop the background dashboard server
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCREEN_AGENT = HERE.parent / "screen-agent"
DATA = SCREEN_AGENT / ".data"
STATE_PATH = DATA / "dashboard.json"
LOG_PATH = DATA / "dashboard-server.log"
DEFAULT_PORT = 8765
SERVER = HERE / "server.py"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def emit(payload: dict, text: str | None = None) -> None:
    """Write to stdout/stderr only when a console or redirect exists (pythonw has none)."""
    try:
        if sys.stdout is not None:
            print(text if text is not None else json.dumps(payload))
    except Exception:
        pass


def report_error(message: str) -> None:
    try:
        if sys.stderr is not None:
            print(message, file=sys.stderr)
    except Exception:
        pass
    if os.name == "nt":
        try:
            import ctypes

            ctypes.windll.user32.MessageBoxW(0, message, "GPT-Live Screen Agent", 0x10)
        except Exception:
            pass


def read_state() -> dict:
    try:
        data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def healthy(url: str, timeout: float = 1.2, attempts: int = 1) -> bool:
    if not isinstance(url, str) or not url.startswith("http://127.0.0.1"):
        return False
    # /api/health stays open when DASHBOARD_TOKEN protects the rest of the API.
    target = url.rstrip("/") + "/api/health"
    for attempt in range(max(1, attempts)):
        try:
            with urllib.request.urlopen(target, timeout=timeout) as response:
                payload = json.loads(response.read(131072).decode("utf-8"))
                if response.status == 200 and bool(payload.get("ok")):
                    return True
        except Exception:
            pass
        if attempt + 1 < attempts:
            time.sleep(0.15)
    return False


def find_server() -> dict | None:
    """Return info for a running dashboard (state file first, then nearby ports)."""
    state = read_state()
    url = state.get("url")
    # Retry the state URL once: the server may be in its brief in-place reload.
    if isinstance(url, str) and healthy(url, timeout=1.2, attempts=2):
        return {"url": url, "port": state.get("port"), "pid": state.get("pid")}
    for port in range(DEFAULT_PORT, DEFAULT_PORT + 10):
        candidate = f"http://127.0.0.1:{port}/"
        if healthy(candidate, timeout=0.25):
            pid = state.get("pid") if state.get("port") == port else None
            return {"url": candidate, "port": port, "pid": pid}
    return None


def log_tail(limit: int = 800) -> str:
    try:
        data = LOG_PATH.read_bytes()[-4096:].decode("utf-8", "replace").strip()
    except OSError:
        return ""
    lines = [line for line in data.splitlines() if line.strip()]
    return "\n".join(lines[-5:])[-limit:]


def start_server(port: int = DEFAULT_PORT) -> str:
    """Start server.py hidden in the background and wait until it answers."""
    if not SERVER.is_file():
        raise RuntimeError(f"Dashboard server not found: {SERVER}")
    DATA.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env.setdefault("PYTHONUTF8", "1")
    env.setdefault("PYTHONUNBUFFERED", "1")
    flags = 0
    if os.name == "nt":
        flags = NO_WINDOW | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open("ab") as log:
        log.write(f"\n--- launcher start {time.strftime('%Y-%m-%d %H:%M:%S')} ---\n".encode())
        log.flush()
        proc = subprocess.Popen(
            [sys.executable, str(SERVER), "--port", str(port), "--no-open"],
            cwd=str(HERE),
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            env=env,
            creationflags=flags,
            close_fds=True,
        )
    deadline = time.monotonic() + 20.0
    while time.monotonic() < deadline:
        state = read_state()
        if isinstance(state.get("url"), str) and healthy(state["url"]):
            return state["url"]
        for candidate in range(port, port + 20):
            url = f"http://127.0.0.1:{candidate}/"
            if healthy(url, timeout=0.3):
                return url
        if proc.poll() is not None:
            detail = log_tail()
            raise RuntimeError(
                "The dashboard server exited before it was ready."
                + (f"\n\n{detail}" if detail else f" (exit code {proc.returncode})")
            )
        time.sleep(0.25)
    raise RuntimeError("The dashboard did not start within 20 seconds." + (f"\n\n{log_tail()}" if log_tail() else ""))


def _browser_apps():
    candidates = []
    if os.name == "nt":
        for env_name in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
            base = os.environ.get(env_name)
            if base:
                candidates += [
                    Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
                    Path(base) / "Google" / "Chrome" / "Application" / "chrome.exe",
                ]
        for name in ("msedge", "chrome"):
            found = shutil.which(name)
            if found:
                candidates.append(Path(found))
    elif sys.platform == "darwin":
        candidates += [
            Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
            Path("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"),
            Path("/Applications/Chromium.app/Contents/MacOS/Chromium"),
        ]
    else:
        for name in ("google-chrome", "chromium", "chromium-browser", "microsoft-edge"):
            found = shutil.which(name)
            if found:
                candidates.append(Path(found))
    seen = set()
    for path in candidates:
        key = str(path)
        if key not in seen and Path(path).is_file():
            seen.add(key)
            yield Path(path)


def open_window(url: str) -> bool:
    """Open a frameless app window in Edge/Chrome; fall back to the default browser."""
    for exe in _browser_apps():
        try:
            flags = 0
            if os.name == "nt":
                flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
                    subprocess, "CREATE_NEW_PROCESS_GROUP", 0
                )
            subprocess.Popen(
                [str(exe), f"--app={url}", "--window-size=1440,980"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=flags,
            )
            return True
        except OSError:
            continue
    try:
        return bool(webbrowser.open(url))
    except Exception:
        return False


def stop_server() -> dict:
    info = find_server()
    if not info:
        return {"ok": True, "stopped": False, "message": "Dashboard server is not running."}
    state = read_state()
    pid = state.get("pid") if state.get("url") == info["url"] else None
    if not pid:
        return {
            "ok": False,
            "stopped": False,
            "error": "The dashboard is running but its PID is unknown; close the server console or stop it manually.",
        }
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            capture_output=True,
            timeout=15,
            check=False,
            creationflags=NO_WINDOW,
        )
    else:
        try:
            os.kill(int(pid), signal.SIGTERM)
        except OSError:
            pass
    deadline = time.monotonic() + 6.0
    while time.monotonic() < deadline and healthy(info["url"], timeout=0.3):
        time.sleep(0.2)
    if healthy(info["url"], timeout=0.3):
        return {"ok": False, "stopped": False, "error": "The dashboard server did not stop."}
    try:
        if read_state().get("url") == info["url"]:
            STATE_PATH.unlink(missing_ok=True)
    except OSError:
        pass
    return {"ok": True, "stopped": True, "pid": pid, "url": info["url"]}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Open or manage the GPT-Live Screen Agent dashboard.")
    parser.add_argument("--status", action="store_true", help="print JSON status and exit")
    parser.add_argument("--stop", action="store_true", help="stop the background dashboard server")
    parser.add_argument("--no-open", action="store_true", help="start the server without opening a window")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    args = parser.parse_args(argv)
    try:
        if args.status:
            info = find_server()
            payload = {"ok": bool(info), "running": bool(info), **(info or {})}
            emit(payload)
            return 0 if info else 1
        if args.stop:
            result = stop_server()
            emit(result)
            return 0 if result.get("ok") else 1
        info = find_server()
        url = info["url"] if info else start_server(args.port)
        opened = False if args.no_open else open_window(url)
        emit({"ok": True, "url": url, "opened": opened, "running": True})
        return 0
    except Exception as exc:
        message = str(exc) or f"{type(exc).__name__}"
        report_error(message)
        emit({"ok": False, "error": message})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
