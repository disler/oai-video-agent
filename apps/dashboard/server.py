"""Serve the GPT-Live dashboard and its control API. Standard library only.

The page reads a run's snapshot over server-sent events (`GET /stream`) and can
change models, start or stop a session and ask the running session questions
through the `/api/*` endpoints. Shared settings live in
`apps/screen-agent/.data/settings.json`; a session started from the dashboard
appends `control.jsonl` lines to its run folder. The page itself never sends
anything to a third party, and the server binds 127.0.0.1 only.

    python server.py                      follow the newest run
    python server.py --replay latest      play a recorded run again, no paid call
"""

import argparse
import atexit
import hmac
import io
import json
import math
import os
import queue
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import wave
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

from fold import Fold

HERE = Path(__file__).resolve().parent
# Windows: never allocate a visible console for child processes (ffmpeg, whisper,
# PowerShell, pi agents or the live session); the dashboard usually runs under
# pythonw.exe with no console of its own.
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
SCREEN_AGENT = HERE.parent / "screen-agent"
DATA = SCREEN_AGENT / ".data"
RUNS = DATA / "runs"
REPLAYS = HERE / ".data" / "replays"
LOG = "events.jsonl"
CONTROL = "control.jsonl"
SETTINGS_NAME = "settings.json"
SESSION_LOG_NAME = "dashboard-session.log"
STATE_NAME = "dashboard.json"
SESSION_STATE_NAME = "session.json"
TOKEN_NAME = "dashboard-token.txt"
COOKIE_NAME = "gpt_live_token"
REMOTE_DIR_NAME = "remote"
MAX_REMOTE_AUDIO = 12 * 1024 * 1024
MAX_REMOTE_SECONDS = 60.0
MIN_REMOTE_SECONDS = 0.25
REMOTE_AUDIO_RE = re.compile(r"^speech-\d+\.wav$")
PAGE_PATHS = ("/", "/remote", "/overlay")
AUDIO_SUFFIXES = {
    "audio/webm": ".webm",
    "video/webm": ".webm",
    "audio/ogg": ".ogg",
    "audio/mp4": ".m4a",
    "audio/x-m4a": ".m4a",
    "audio/mpeg": ".mp3",
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
    "audio/wave": ".wav",
    "application/octet-stream": ".webm",
    "": ".webm",
}
STALL = 15  # seconds without the 5 second stats event before a run counts as stalled
STALL_OLD = 300  # the same for runs recorded before the stats event

# Shared settings schema and the defaults used when a key is absent.
SETTINGS_DEFAULTS = {
    "provider": "omniroute",
    "base_url": "http://127.0.0.1:20128/v1",
    "live_model": "auto/best-free",
    "backend_model": "auto/best-free",
    "agent_model": "",
    "agent_mode": "pi",
    "target": "display",
    "minutes": 120,
    "voice": True,
    "fps": 2,
    "standby": 0,
    "tts_engine": "auto",
    "tts_voice": "",
    "tts_speed": 1.0,
}
# Environment fallbacks, used when the file does not set the key.
ENV_SETTINGS = {
    "OMNIROUTE_BASE_URL": "base_url",
    "LIVE_MODEL": "live_model",
    "BACKEND_MODEL": "backend_model",
    "AGENT_MODEL": "agent_model",
    "TTS_ENGINE": "tts_engine",
    "TTS_VOICE": "tts_voice",
    "TTS_SPEED": "tts_speed",
}
KNOWN_SETTINGS = tuple(SETTINGS_DEFAULTS)
TTS_ENGINES = ("auto", "chatterbox", "kokoro", "piper", "sapi")
VOICE_ENGINES = ("chatterbox", "kokoro", "piper", "sapi")
MAX_VOICE_BYTES = 25 * 1024 * 1024
VOICE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.-]{0,48}$")
PREVIEW_TEXT = (
    "Hi, this is your screen agent. I can watch your screen, answer out loud, "
    "and run agents for you."
)
# Keep in sync with apps/screen-agent/local_speech.py (KOKORO_VOICES).
KOKORO_VOICES = (
    "af_alloy", "af_aoede", "af_bella", "af_heart", "af_jessica", "af_kore",
    "af_nicole", "af_nova", "af_river", "af_sarah", "af_sky",
    "am_adam", "am_echo", "am_eric", "am_fenrir", "am_liam", "am_michael",
    "am_onyx", "am_puck", "am_santa",
    "bf_alice", "bf_emma", "bf_isabella", "bf_lily",
    "bm_daniel", "bm_fable", "bm_george", "bm_lewis",
    "ef_dora", "em_alex", "em_santa", "ff_siwis",
    "hf_alpha", "hf_beta", "hm_omega", "hm_psi",
    "if_sara", "im_nicola", "jf_alpha", "jf_gongitsune", "jf_nezumi",
    "jf_tebukuro", "jm_kumo", "pf_dora", "pm_alex", "pm_santa",
    "zf_xiaobei", "zf_xiaoni", "zf_xiaoxiao", "zf_xiaoyi",
    "zm_yunjian", "zm_yunxi", "zm_yunxia", "zm_yunyang",
)
KOKORO_LANGUAGES = {
    "af": "US English · Female", "am": "US English · Male",
    "bf": "UK English · Female", "bm": "UK English · Male",
    "ef": "Spanish · Female", "em": "Spanish · Male",
    "ff": "French · Female", "hf": "Hindi · Female", "hm": "Hindi · Male",
    "if": "Italian · Female", "im": "Italian · Male",
    "jf": "Japanese · Female", "jm": "Japanese · Male",
    "pf": "Portuguese · Female", "pm": "Portuguese · Male",
    "zf": "Chinese · Female", "zm": "Chinese · Male",
}

MODEL_TTL = 60.0  # seconds a model catalog stays fresh in memory
MODEL_TIMEOUT = 15.0  # seconds to wait for OmniRoute
MODEL_CAP = 5000  # most models returned to the page
MAX_BODY = 64 * 1024  # largest accepted POST body
LIVE_RUN_WINDOW = 20.0  # seconds since a run's log changed for it to count as live
STOP_WAIT = 5.0  # seconds to let a dashboard-started session exit before signalling
MAX_ASK = 1000
MODEL_ID = re.compile(r"^[^\s\x00-\x1f\x7f]{1,200}$")
AUTO_ROUTERS = ("auto/best-free", "auto/coding:free")


# ---- settings ----


class SettingsError(ValueError):
    pass


def settings_path(data_dir=None):
    return (Path(data_dir) if data_dir else DATA) / SETTINGS_NAME


def read_settings(data_dir=None):
    """Effective settings: defaults, then settings.json, then env fallbacks."""
    stored = {}
    try:
        raw = json.loads(settings_path(data_dir).read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            stored = raw
    except (OSError, ValueError):
        stored = {}
    settings = dict(SETTINGS_DEFAULTS)
    for key in KNOWN_SETTINGS:
        if key in stored:
            settings[key] = stored[key]
    for env, key in ENV_SETTINGS.items():
        value = os.environ.get(env)
        if value and (key not in stored or stored[key] in (None, "")):
            settings[key] = value
    return settings


def write_settings(settings, data_dir=None):
    """Write settings.json atomically: a temp file in the same folder, then replace."""
    path = settings_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = (json.dumps({key: settings[key] for key in KNOWN_SETTINGS}, indent=2) + "\n").encode(
        "utf-8"
    )
    fd, temp = tempfile.mkstemp(prefix=".settings.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    except BaseException:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise
    return path


def _text(key, value, low, high, spaces=True):
    if not isinstance(value, str):
        raise SettingsError(f"{key} must be a string.")
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise SettingsError(f"{key} must not contain control characters.")
    if not spaces and any(c.isspace() for c in value):
        raise SettingsError(f"{key} must not contain spaces.")
    if len(value) < low or len(value) > high:
        raise SettingsError(f"{key} must be {low} to {high} characters.")
    return value


def _number(key, value, low, high, integer=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SettingsError(f"{key} must be a number.")
    if not math.isfinite(value):
        raise SettingsError(f"{key} must be a finite number.")
    if value < low or value > high:
        raise SettingsError(f"{key} must be between {low:g} and {high:g}.")
    if integer:
        if float(value) != int(value):
            raise SettingsError(f"{key} must be a whole number.")
        return int(value)
    return int(value) if float(value).is_integer() else float(value)


def _model_id(key, value):
    if not isinstance(value, str) or not MODEL_ID.fullmatch(value):
        raise SettingsError(
            f"{key} must be a non-empty model id of at most 200 characters with no spaces."
        )
    return value


def validate_patch(patch):
    """Check known settings keys in a JSON object. Unknown keys are ignored."""
    if not isinstance(patch, dict):
        raise SettingsError("Settings must be a JSON object.")
    out = {}
    for key, value in patch.items():
        if key == "provider":
            out[key] = _text("provider", value.strip() if isinstance(value, str) else value, 1, 100, spaces=False)
        elif key == "base_url":
            text = _text("base_url", value.strip() if isinstance(value, str) else value, 1, 500, spaces=False)
            if not (text.startswith("http://") or text.startswith("https://")):
                raise SettingsError("base_url must start with http:// or https://.")
            out[key] = text
        elif key in ("live_model", "backend_model"):
            out[key] = _model_id(key, value)
        elif key == "agent_model":
            if not isinstance(value, str):
                raise SettingsError("agent_model must be a string.")
            text = value.strip()
            if len(text) > 200 or any(ord(c) < 32 or ord(c) == 127 for c in text):
                raise SettingsError(
                    "agent_model must be at most 200 characters with no control characters."
                )
            out[key] = text
        elif key == "agent_mode":
            if value not in ("pi", "herdr"):
                raise SettingsError("agent_mode must be 'pi' or 'herdr'.")
            out[key] = value
        elif key == "target":
            if not isinstance(value, str):
                raise SettingsError("target must be a string.")
            text = value.strip()
            if not text or len(text) > 200 or any(ord(c) < 32 or ord(c) == 127 for c in text):
                raise SettingsError("target must be 1 to 200 characters.")
            out[key] = text
        elif key == "minutes":
            out[key] = _number("minutes", value, 1, 120, integer=True)
        elif key == "fps":
            out[key] = _number("fps", value, 0.1, 4)
        elif key == "standby":
            number = _number("standby", value, 0, 60, integer=True)
            if number != 0 and not 5 <= number <= 60:
                raise SettingsError("standby must be 0 or between 5 and 60 seconds.")
            out[key] = number
        elif key == "voice":
            if not isinstance(value, bool):
                raise SettingsError("voice must be true or false.")
            out[key] = value
        elif key == "tts_engine":
            if value not in TTS_ENGINES:
                raise SettingsError(
                    "tts_engine must be auto, chatterbox, kokoro, piper or sapi."
                )
            out[key] = value
        elif key == "tts_voice":
            if not isinstance(value, str):
                raise SettingsError("tts_voice must be a string.")
            text = value.strip()
            if len(text) > 200 or any(ord(c) < 32 or ord(c) == 127 for c in text):
                raise SettingsError(
                    "tts_voice must be at most 200 characters with no control characters."
                )
            out[key] = text
        elif key == "tts_speed":
            out[key] = _number("tts_speed", value, 0.5, 2)
    return out


# ---- OmniRoute model catalog ----


def omniroute_key():
    """Bearer token for OmniRoute. Never stored, returned or printed."""
    return (
        os.environ.get("OMNIROUTE_API_KEY")
        or os.environ.get("OPENAI_COMPATIBLE_API_KEY")
        or "local"
    )


def _is_free(model_id, pricing, auto):
    lower = model_id.lower()
    if auto:
        return "free" in lower or model_id in AUTO_ROUTERS
    if ":free" in lower or model_id in AUTO_ROUTERS:
        return True
    if isinstance(pricing, dict) and "prompt" in pricing and "completion" in pricing:
        if pricing.get("prompt") in (0, "0") and pricing.get("completion") in (0, "0"):
            return True
    return False


def normalise_model(raw):
    """One model from OmniRoute's /models payload, in the shape the page uses."""
    if not isinstance(raw, dict):
        return None
    model_id = raw.get("id")
    if not isinstance(model_id, str) or not model_id.strip():
        return None
    model_id = model_id.strip()
    pricing = raw.get("pricing") if isinstance(raw.get("pricing"), dict) else None
    auto = model_id.startswith("auto/")
    capabilities = raw.get("capabilities") if isinstance(raw.get("capabilities"), dict) else {}
    modalities = raw.get("input_modalities")
    if not isinstance(modalities, list):
        architecture = raw.get("architecture") if isinstance(raw.get("architecture"), dict) else {}
        modalities = architecture.get("input_modalities")
    if not isinstance(modalities, list):
        modalities = []
    provider = raw.get("provider")
    if not isinstance(provider, str) or not provider.strip():
        provider = (
            "omniroute"
            if auto
            else model_id.split("/", 1)[0]
            if "/" in model_id
            else ""
        )
    context = raw.get("context_length")
    if isinstance(context, bool) or not isinstance(context, (int, float)):
        context = None
    name = raw.get("name")
    return {
        "id": model_id,
        "name": name if isinstance(name, str) and name else model_id,
        "provider": provider,
        "free": _is_free(model_id, pricing, auto),
        "auto": auto,
        "vision": "image" in modalities or bool(capabilities.get("vision")),
        "tools": bool(capabilities.get("tool_calling")),
        "context": context,
        "price": pricing,
    }


def _model_group(model):
    """0 free auto routers, 1 free models, 2 local ollama, 3 everything else."""
    if model["auto"] and model["free"]:
        return 0
    if model["free"]:
        return 1
    provider = str(model.get("provider") or "").lower()
    lower = model["id"].lower()
    if provider == "ollama" or "ollama" in lower:
        return 2
    return 3


def sort_models(models):
    return sorted(models, key=lambda m: (_model_group(m), m["id"].lower()))


def fetch_models(base_url, timeout=MODEL_TIMEOUT):
    """GET {base_url}/models with the OmniRoute bearer key. Raises RuntimeError."""
    url = base_url.rstrip("/") + "/models"
    request = urllib.request.Request(
        url,
        headers={
            "Authorization": "Bearer " + omniroute_key(),
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read(8 * 1024 * 1024)
    except urllib.error.HTTPError as exc:
        code = exc.code
        exc.close()
        raise RuntimeError(f"HTTP {code}") from None
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", None) or exc
        raise RuntimeError(str(reason) or "unreachable") from None
    except (TimeoutError, OSError) as exc:
        raise RuntimeError(str(exc) or "unreachable") from None
    try:
        payload = json.loads(body.decode("utf-8", "replace"))
    except ValueError:
        raise RuntimeError("OmniRoute returned invalid JSON") from None
    items = payload.get("data") if isinstance(payload, dict) else payload
    if not isinstance(items, list):
        raise RuntimeError("OmniRoute returned no model list")
    models, seen = [], set()
    for raw in items:
        model = normalise_model(raw)
        if model and model["id"] not in seen:
            seen.add(model["id"])
            models.append(model)
    return sort_models(models)[:MODEL_CAP]


# ---- runs and control files ----


def find_runs(roots):
    """Run folders that hold an event log, newest first."""
    found = []
    for root in roots:
        if not root.is_dir():
            continue
        for log in root.glob(f"*/{LOG}"):
            try:
                changed = log.stat().st_mtime
            except OSError:
                continue
            found.append({"id": log.parent.name, "path": log, "changed": changed})
    return sorted(found, key=lambda run: (run["changed"], run["id"]), reverse=True)


def append_control(folder, payload):
    """Append one JSON line to a scanned run's control.jsonl."""
    path = Path(folder) / CONTROL
    try:
        with path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
    except OSError:
        return False
    return True


def last_line_is_stopped(path):
    """True when the last non-empty line of an event log is an event named stopped."""
    try:
        with Path(path).open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - 262144))
            data = handle.read()
    except OSError:
        return False
    for raw in reversed(data.splitlines()):
        if raw.strip():
            try:
                event = json.loads(raw)
            except ValueError:
                return False
            return isinstance(event, dict) and event.get("event") == "stopped"
    return False


def freefall_present():
    """Best effort check for a Freefall install."""
    try:
        if os.name == "nt":
            local = os.environ.get("LOCALAPPDATA")
            if local:
                exe = Path(local) / "Programs" / "Freefall" / "freefall-app.exe"
                if exe.is_file():
                    return True
        if shutil.which("freefall"):
            return True
    except Exception:
        return False
    return False


# ---- local TTS voices, uploads and previews ----


def agent_python(screen_agent):
    """Command prefix for the screen-agent venv Python, or None."""
    agent_dir = Path(screen_agent)
    venv = agent_dir / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if venv.is_file():
        return [str(venv)]
    uv = shutil.which("uv")
    if uv:
        return [uv, "run", "--locked", "python"]
    return None


def tts_availability(server):
    """Cheap availability check for the dashboard UI (no imports of heavy libs)."""
    agent = Path(server.screen_agent)
    data = Path(server.data_dir)
    cb_python = agent / ".tts-venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    kokoro_dir = data / "models" / "kokoro"
    piper_cli = os.environ.get("PIPER_CLI") or shutil.which("piper") or shutil.which("piper.exe")
    return {
        "chatterbox": cb_python.is_file() and (agent / "tts_worker.py").is_file(),
        "kokoro": (kokoro_dir / "kokoro-v1.0.onnx").is_file()
        and (kokoro_dir / "voices-v1.0.bin").is_file(),
        "piper": bool(piper_cli),
        "sapi": os.name == "nt"
        or sys.platform == "darwin"
        or bool(shutil.which("espeak-ng") or shutil.which("espeak")),
    }


def sapi_voice_names(server):
    """Installed Windows SAPI voice names, cached on the server for five minutes."""
    now = time.time()
    cached = getattr(server, "sapi_voice_cache", None)
    if cached and now - cached["at"] < 300:
        return list(cached["names"])
    names = []
    if os.name == "nt":
        exe = shutil.which("powershell.exe") or shutil.which("powershell")
        if exe:
            script = (
                "Add-Type -AssemblyName System.Speech; "
                "(New-Object System.Speech.Synthesis.SpeechSynthesizer).GetInstalledVoices() | "
                "ForEach-Object { $_.VoiceInfo.Name }"
            )
            try:
                done = subprocess.run(
                    [exe, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script],
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=False,
                    creationflags=NO_WINDOW,
                )
                if done.returncode == 0:
                    names = [line.strip() for line in done.stdout.splitlines() if line.strip()]
            except (OSError, subprocess.SubprocessError):
                names = []
    server.sapi_voice_cache = {"at": now, "names": names}
    return names


def _kokoro_voice_entries():
    return [
        {
            "id": voice,
            "label": f"{voice[3:].replace('_', ' ').title()} · {KOKORO_LANGUAGES.get(voice[:2], voice[:2])}",
            "group": "Kokoro voices",
        }
        for voice in KOKORO_VOICES
    ]


def _chatterbox_file_voices(server):
    voices = []
    seen = set()
    for folder, group in (
        (Path(server.data_dir) / "voices", "Your voices"),
        (Path(server.screen_agent) / "voices", "Included voices"),
    ):
        if not folder.is_dir():
            continue
        for path in sorted(folder.glob("*.wav")):
            if path.stem in seen:
                continue
            seen.add(path.stem)
            label = path.stem.replace("_", " ").replace("-", " ").title()
            voices.append({"id": path.stem, "label": label, "group": group})
    return voices


def voices_payload(server, engine=None):
    """Voice choices for one engine (or every engine for ``auto``)."""
    choice = str(engine or "auto").strip().lower()
    if choice not in TTS_ENGINES:
        choice = "auto"
    voices = []
    if choice in ("auto", "chatterbox"):
        voices.append({"id": "", "label": "Built-in Turbo voice", "group": "Chatterbox Turbo"})
        voices.extend(_chatterbox_file_voices(server))
    if choice in ("auto", "kokoro"):
        voices.extend(_kokoro_voice_entries())
    if choice == "piper":
        piper_dir = Path(server.data_dir) / "models" / "piper"
        if piper_dir.is_dir():
            for path in sorted(piper_dir.glob("*.onnx")):
                voices.append({"id": path.name, "label": path.stem, "group": "Piper voices"})
    if choice == "sapi":
        voices.append({"id": "", "label": "System default voice", "group": "Windows SAPI"})
        voices.extend(
            {"id": name, "label": name, "group": "Windows SAPI"}
            for name in sapi_voice_names(server)
        )
    return {
        "ok": True,
        "engine": choice,
        "voices": voices,
        "available": tts_availability(server),
    }


def voice_stem(name):
    """Validate a voice file name (without .wav) and return its stem."""
    text = str(name or "").strip()
    if text.lower().endswith(".wav"):
        text = text[:-4]
    if not VOICE_NAME_RE.match(text) or text.lower() in ("default", "built-in", "builtin"):
        raise ValueError(
            "Voice name must be 1-49 letters, digits, spaces, '.', '_' or '-', "
            "and not 'default'."
        )
    return text


def inspect_voice_wav(raw):
    """Validate a reference clip for Chatterbox and return its properties."""
    if len(raw) < 44 or raw[:4] != b"RIFF" or raw[8:12] != b"WAVE":
        raise ValueError("Voice file must be a WAV (RIFF/WAVE) file.")
    try:
        with wave.open(io.BytesIO(raw), "rb") as audio:
            channels = audio.getnchannels()
            width = audio.getsampwidth()
            rate = audio.getframerate()
            frames = audio.getnframes()
    except (wave.Error, EOFError) as exc:
        raise ValueError(f"Could not read the WAV file: {exc}") from exc
    if channels not in (1, 2):
        raise ValueError("Voice file must be mono or stereo.")
    if width != 2:
        raise ValueError("Voice file must be 16-bit PCM WAV.")
    if rate < 8000:
        raise ValueError("Voice sample rate is too low (need at least 8 kHz).")
    duration = frames / rate if rate else 0.0
    if duration < 5.0:
        raise ValueError("Reference clip must be at least 5 seconds long (Chatterbox needs >5 s).")
    if duration > 120.0:
        raise ValueError("Reference clip must be 120 seconds or shorter.")
    return {"duration": round(duration, 2), "sample_rate": rate, "channels": channels}


def save_voice(server, name, raw):
    """Validate and store an uploaded reference clip under ``<data>/voices``."""
    stem = voice_stem(name)
    info = inspect_voice_wav(raw)
    folder = Path(server.data_dir) / "voices"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{stem}.wav"
    fd, temp = tempfile.mkstemp(prefix=".voice.", suffix=".tmp", dir=str(folder))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, target)
    except BaseException:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise
    return {
        "id": stem,
        "label": stem.replace("_", " ").replace("-", " ").title(),
        "group": "Your voices",
        **info,
    }


# ---- remote voice console: token auth, audio conversion, replies ----


def auth_token(data_dir=None):
    """Access token for remote use. Empty means auth is disabled (localhost mode)."""
    env = (os.environ.get("DASHBOARD_TOKEN") or "").strip()
    if env:
        return env
    path = (Path(data_dir) if data_dir else DATA) / TOKEN_NAME
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def token_matches(expected, supplied):
    if not expected or not supplied:
        return False
    return hmac.compare_digest(expected.encode("utf-8"), supplied.encode("utf-8"))


def cookie_header(token):
    return f"{COOKIE_NAME}={token}; HttpOnly; SameSite=Lax; Path=/; Max-Age=2592000"


def login_page(next_path="/"):
    """Small self-contained token login page shown when DASHBOARD_TOKEN is set."""
    safe_next = next_path if next_path in PAGE_PATHS else "/"
    next_js = json.dumps(safe_next)
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Unlock · GPT-Live Screen Agent</title>
<style>
:root {{ color-scheme: dark; }}
* {{ box-sizing: border-box; }}
body {{ margin: 0; min-height: 100vh; display: grid; place-items: center; padding: 22px;
  background: radial-gradient(700px 420px at 20% 0%, rgba(255,107,61,.16), transparent 62%), #08090c;
  color: #f6f5f3; font: 16px/1.5 "Segoe UI Variable Text", "Segoe UI", system-ui, sans-serif; }}
.card {{ width: min(420px, 100%); padding: 26px 24px; border-radius: 18px; border: 1px solid rgba(255,255,255,.1);
  background: linear-gradient(158deg, #1c1f27, #12141a); box-shadow: 0 22px 60px rgba(0,0,0,.45); }}
.orb {{ width: 46px; height: 46px; border-radius: 50%; margin-bottom: 14px;
  background: radial-gradient(circle at 34% 30%, #ffd7b8, #ff9159 34%, #ff5d31 72%, #cf3d17);
  box-shadow: 0 0 0 5px rgba(255,107,61,.12), 0 0 30px rgba(255,107,61,.35); }}
h1 {{ margin: 0 0 6px; font-size: 22px; letter-spacing: -.01em; }}
p {{ margin: 0 0 18px; color: #b9b7b2; font-size: .9rem; }}
label {{ display: block; font-size: .75rem; font-weight: 650; letter-spacing: .08em; text-transform: uppercase; color: #9b9a96; margin-bottom: 6px; }}
input {{ width: 100%; height: 44px; padding: 0 12px; border-radius: 11px; border: 1px solid rgba(255,255,255,.14);
  background: #0b0d12; color: #fff; font: inherit; }}
input:focus {{ outline: none; border-color: rgba(255,107,61,.6); box-shadow: 0 0 0 3px rgba(255,107,61,.14); }}
button {{ margin-top: 14px; width: 100%; height: 44px; border: 0; border-radius: 11px; cursor: pointer;
  background: linear-gradient(180deg, #ff8d5c, #f56436); color: #1c0c06; font: 650 16px/1 inherit; }}
button:disabled {{ opacity: .55; cursor: default; }}
#err {{ margin: 12px 0 0; min-height: 1.2em; color: #fca5a5; font-size: .85rem; }}
</style></head>
<body>
<form class="card" id="login">
  <div class="orb" aria-hidden="true"></div>
  <h1>Unlock screen agent</h1>
  <p>Enter the dashboard token from <code>just remote token</code> on the host PC.</p>
  <label for="token">Dashboard token</label>
  <input id="token" name="token" type="password" autocomplete="current-password" autofocus>
  <button id="submit" type="submit">Unlock dashboard</button>
  <p id="err" role="alert"></p>
</form>
<script>
const form = document.getElementById("login");
const input = document.getElementById("token");
const err = document.getElementById("err");
const button = document.getElementById("submit");
form.addEventListener("submit", async (event) => {{
  event.preventDefault();
  const token = input.value.trim();
  if (!token) {{ err.textContent = "Enter the dashboard token."; return; }}
  button.disabled = true;
  try {{
    const response = await fetch("/api/auth", {{
      method: "POST",
      headers: {{ "Content-Type": "application/json" }},
      body: JSON.stringify({{ token }}),
    }});
    const data = await response.json();
    if (response.ok && data.ok) {{ location.replace({next_js}); return; }}
    err.textContent = data.error || "That token was not accepted.";
  }} catch (error) {{
    err.textContent = "Could not reach the dashboard server.";
  }} finally {{
    button.disabled = false;
  }}
}});
</script>
</body></html>
"""


def convert_to_wav(source, target, timeout=60):
    """Decode a browser recording to 16 kHz mono 16-bit PCM WAV with ffmpeg."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError(
            "ffmpeg is not on PATH; it is needed to convert browser recordings to WAV."
        )
    try:
        done = subprocess.run(
            [
                ffmpeg,
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                str(source),
                "-vn",
                "-af",
                "highpass=f=80",
                "-ar",
                "16000",
                "-ac",
                "1",
                "-c:a",
                "pcm_s16le",
                str(target),
            ],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            creationflags=NO_WINDOW,
        )
    except subprocess.TimeoutExpired as exc:
        raise ValueError("Audio conversion timed out.") from exc
    target = Path(target)
    if done.returncode != 0 or not target.is_file() or target.stat().st_size < 44:
        detail = (done.stderr or done.stdout or "").strip()[:300]
        raise ValueError("Could not decode the recording: " + (detail or f"ffmpeg exit {done.returncode}"))
    return target


def wav_duration(path):
    try:
        with wave.open(str(path), "rb") as audio:
            rate = audio.getframerate() or 0
            return audio.getnframes() / rate if rate else 0.0
    except (OSError, wave.Error, EOFError):
        return 0.0


def run_audio_path(server, run_id, filename):
    """Resolve an allowed reply WAV inside a known run folder."""
    runs = server.runs()
    known = {run["id"]: run for run in runs}
    if not isinstance(run_id, str) or run_id not in known:
        raise FileNotFoundError("Run not found.")
    if not isinstance(filename, str) or not REMOTE_AUDIO_RE.match(filename):
        raise ValueError("Only reply audio files (speech-N.wav) are served.")
    folder = known[run_id]["path"].parent.resolve()
    target = (folder / filename).resolve()
    if target.parent != folder:
        raise ValueError("Audio path is outside the run folder.")
    if not target.is_file():
        raise FileNotFoundError("Audio file not found.")
    return target


def run_replies(server, wanted="latest"):
    """Recent reply events for a run, with URLs for their speech WAVs."""
    runs = server.runs()
    known = {run["id"]: run for run in runs}
    run = None
    if isinstance(wanted, str) and wanted in known:
        run = known[wanted]
    elif runs:
        run = runs[0]
    if run is None:
        return {"ok": True, "run": None, "replies": []}
    data = b""
    try:
        with run["path"].open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - 512 * 1024))
            data = handle.read()
    except OSError:
        data = b""
    folder = run["path"].parent
    start_at = None
    try:
        start_at = time.mktime(time.strptime(str(run["id"]), "%Y%m%d-%H%M%S"))
    except (ValueError, OverflowError):
        start_at = None
    replies = []
    for raw in data.splitlines():
        try:
            event = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(event, dict) or event.get("event") != "reply":
            continue
        audio_file = event.get("audio_file")
        audio_url = None
        if isinstance(audio_file, str) and REMOTE_AUDIO_RE.match(audio_file):
            audio_path = folder / audio_file
            if audio_path.is_file():
                audio_url = (
                    f"/api/audio?run={quote(run['id'])}&file={quote(audio_file)}"
                    f"&v={int(audio_path.stat().st_mtime * 1000)}"
                )
        event_t = event.get("t")
        event_at = None
        if start_at is not None:
            try:
                event_at = round(start_at + float(event_t), 3)
            except (TypeError, ValueError):
                event_at = None
        replies.append(
            {
                "t": event_t,
                "at": event_at,
                "text": str(event.get("text") or ""),
                "audio_file": audio_file,
                "audio_url": audio_url,
                "audio_samples": event.get("audio_samples"),
                "tts_engine": event.get("tts_engine"),
                "tts_voice": event.get("tts_voice"),
            }
        )
    partial = ""
    try:
        partial_path = folder / "partial.txt"
        if time.time() - partial_path.stat().st_mtime <= 15.0:
            partial = partial_path.read_text(encoding="utf-8", errors="replace").strip()[-4000:]
    except OSError:
        partial = ""
    return {
        "ok": True,
        "run": run["id"],
        "total": len(replies),
        "partial": partial,
        "replies": replies[-30:],
    }


def live_run_for_question(server, wanted=None):
    """Resolve the run for a remote question; require that it still looks live."""
    runs = server.runs()
    known = {run["id"]: run for run in runs}
    run = None
    if isinstance(wanted, str) and wanted in known:
        run = known[wanted]
    elif server.pinned and server.pinned != "latest" and server.pinned in known:
        run = known[server.pinned]
    elif runs:
        run = runs[0]
    if run is None:
        raise LookupError("No run yet. Start a session first.")
    session = server.session.status(runs)
    fresh = (time.time() - run["changed"]) <= LIVE_RUN_WINDOW
    if last_line_is_stopped(run["path"]) or not (fresh or session.get("running")):
        raise RuntimeError("No live session is running. Start a session first.")
    return run


class TtsPreviewService:
    """One persistent ``tts_cli.py serve`` process for voice previews and STT.

    The worker loads Chatterbox/Kokoro once and keeps the models warm, so the
    first preview after starting the dashboard pays the model load and later
    previews take a couple of seconds.
    """

    def __init__(self, server):
        self.server = server
        self.lock = threading.RLock()
        self.proc = None
        self.messages = None
        self.last_info = {}

    def _alive(self):
        return self.proc is not None and self.proc.poll() is None

    def _log_path(self):
        return Path(self.server.data_dir) / "tts-preview.log"

    def _preview_paths(self):
        folder = Path(self.server.data_dir) / "preview"
        folder.mkdir(parents=True, exist_ok=True)
        return folder, folder / "voice-preview.wav"

    def _start(self):
        screen_agent = Path(self.server.screen_agent)
        python = agent_python(screen_agent)
        if python is None:
            raise RuntimeError(
                "No Python found: expected apps/screen-agent/.venv or uv on PATH."
            )
        worker = screen_agent / "tts_cli.py"
        if not worker.is_file():
            raise RuntimeError(f"Speech CLI not found: {worker}")
        self._preview_paths()
        log_path = self._log_path()
        log_path.parent.mkdir(parents=True, exist_ok=True)
        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        env["PYTHONUNBUFFERED"] = "1"
        env.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
        env.setdefault("TQDM_DISABLE", "1")
        flags = NO_WINDOW
        with log_path.open("ab", buffering=0) as log:
            log.write(f"\n--- start {time.strftime('%Y-%m-%d %H:%M:%S')} ---\n".encode())
            self.proc = self.server.popen(
                python + [str(worker), "serve"],
                cwd=str(screen_agent),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=log,
                text=True,
                encoding="utf-8",
                bufsize=1,
                env=env,
                creationflags=flags,
            )
        self.messages = queue.Queue()
        proc, messages = self.proc, self.messages

        def reader():
            try:
                for line in proc.stdout:
                    messages.put(line)
            except Exception:
                pass
            finally:
                messages.put(None)

        threading.Thread(target=reader, daemon=True, name="tts-preview-reader").start()

    def _kill(self):
        proc, self.proc = self.proc, None
        self.messages = None
        if proc is None:
            return
        try:
            if proc.poll() is None:
                proc.kill()
        except OSError:
            pass
        for stream in (proc.stdin, proc.stdout):
            try:
                if stream is not None:
                    stream.close()
            except OSError:
                pass
        try:
            proc.wait(timeout=5)
        except Exception:
            pass

    def close(self):
        with self.lock:
            self._kill()

    def request(self, payload, timeout=360.0):
        deadline = time.monotonic() + timeout
        with self.lock:
            if not self._alive():
                self._kill()
                self._start()
            proc, messages = self.proc, self.messages
            try:
                proc.stdin.write(json.dumps(payload, separators=(",", ":")) + "\n")
                proc.stdin.flush()
            except (OSError, ValueError) as exc:
                self._kill()
                raise RuntimeError(f"Could not send to the speech worker: {exc}") from exc
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self._kill()
                    raise RuntimeError(f"Speech preview timed out after {timeout:.0f} s")
                try:
                    line = messages.get(timeout=remaining)
                except queue.Empty:
                    self._kill()
                    raise RuntimeError(f"Speech preview timed out after {timeout:.0f} s") from None
                if line is None:
                    detail = ""
                    try:
                        lines = [
                            l for l in self._log_path().read_bytes()[-4096:].decode("utf-8", "replace").splitlines()
                            if l.strip()
                        ]
                        detail = lines[-1][:400] if lines else ""
                    except OSError:
                        pass
                    self._kill()
                    raise RuntimeError(
                        "Speech worker exited" + (f": {detail}" if detail else ".")
                    )
                line = line.strip()
                if not line:
                    continue
                try:
                    answer = json.loads(line)
                except ValueError:
                    continue
                if not answer.get("ok"):
                    raise RuntimeError(str(answer.get("error") or "Speech preview failed"))
                return answer

    def synthesize(self, text=None, engine=None, voice=None, speed=None):
        text = (PREVIEW_TEXT if text is None else str(text)).strip()
        if not text:
            raise ValueError("Preview text cannot be empty.")
        if len(text) > 300:
            raise ValueError("Preview text must be 300 characters or fewer.")
        engine = engine if engine in TTS_ENGINES else "auto"
        voice = "" if voice is None else str(voice).strip()
        if len(voice) > 200 or any(ord(c) < 32 or ord(c) == 127 for c in voice):
            raise ValueError("Voice must be at most 200 characters with no control characters.")
        try:
            speed_value = max(0.5, min(2.0, float(speed if speed is not None else 1.0)))
        except (TypeError, ValueError):
            speed_value = 1.0
        folder, final = self._preview_paths()
        temp = folder / f"voice-{time.time_ns()}.wav"
        payload = {
            "cmd": "synthesize",
            "text": text,
            "output": str(temp),
            "engine": engine,
            "voice": voice,
            "speed": speed_value,
        }
        try:
            answer = self.request(payload, timeout=float(os.environ.get("TTS_PREVIEW_TIMEOUT", "360")))
            if not temp.is_file() or temp.stat().st_size < 44:
                raise RuntimeError("Speech worker reported success but wrote no audio.")
            os.replace(temp, final)
        finally:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass
        self.last_info = dict(answer)
        return {
            "ok": True,
            "url": f"/api/tts/preview.wav?v={int(time.time() * 1000)}",
            "engine": answer.get("engine"),
            "voice": answer.get("voice"),
            "requested_engine": answer.get("requested_engine", engine),
            "fallback_from": answer.get("fallback_from"),
            "duration": answer.get("duration"),
            "gen_seconds": answer.get("gen_seconds"),
            "load_seconds": answer.get("load_seconds"),
            "device": answer.get("device"),
            "text": text,
        }

    def transcribe(self, path, model=None):
        """Transcribe a 16 kHz WAV with the screen-agent venv's local Whisper."""
        payload = {
            "cmd": "transcribe",
            "path": str(path),
            "model": model or os.environ.get("WHISPER_MODEL") or "",
        }
        answer = self.request(
            payload, timeout=float(os.environ.get("TTS_TRANSCRIBE_TIMEOUT", "240"))
        )
        return {
            "text": str(answer.get("text") or "").strip(),
            "model": answer.get("model"),
            "seconds": answer.get("seconds"),
        }

    def warm(self, model=None):
        """Start the persistent worker and preload faster-whisper before the first voice turn."""
        payload = {
            "cmd": "warm",
            "model": model or os.environ.get("WHISPER_MODEL") or "",
        }
        try:
            return self.request(payload, timeout=float(os.environ.get("TTS_WARM_TIMEOUT", "180")))
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def _fmt_number(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if not math.isfinite(number):
        return str(value)
    return str(int(number)) if number.is_integer() else f"{number:g}"


def _wait_exit(process, seconds):
    """Wait up to `seconds` for a process to exit. True when it has."""
    deadline = time.monotonic() + max(0.0, seconds)
    while True:
        if process.poll() is not None:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.05)


def _pid_alive(pid):
    """True when an OS process with this pid is still running."""
    if not isinstance(pid, int) or pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes

            kernel32 = ctypes.windll.kernel32
            kernel32.OpenProcess.restype = ctypes.c_void_p
            kernel32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
            kernel32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
            kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
            # PROCESS_QUERY_LIMITED_INFORMATION
            handle = kernel32.OpenProcess(0x1000, 0, int(pid))
            if not handle:
                return False
            try:
                code = ctypes.c_ulong()
                if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return False
                return code.value == 259  # STILL_ACTIVE
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return False
    try:
        os.kill(int(pid), 0)
    except OSError:
        return False
    return True


def _pid_created_at(pid):
    """Windows process creation time as an epoch timestamp (None on failure)."""
    if os.name != "nt" or not isinstance(pid, int) or pid <= 0:
        return None
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.windll.kernel32
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
        kernel32.GetProcessTimes.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(wintypes.FILETIME),
            ctypes.POINTER(wintypes.FILETIME),
            ctypes.POINTER(wintypes.FILETIME),
            ctypes.POINTER(wintypes.FILETIME),
        ]
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        handle = kernel32.OpenProcess(0x1000, 0, int(pid))
        if not handle:
            return None
        try:
            created = wintypes.FILETIME()
            exited = wintypes.FILETIME()
            kernel = wintypes.FILETIME()
            user = wintypes.FILETIME()
            if not kernel32.GetProcessTimes(
                handle,
                ctypes.byref(created),
                ctypes.byref(exited),
                ctypes.byref(kernel),
                ctypes.byref(user),
            ):
                return None
            ticks = (created.dwHighDateTime << 32) | created.dwLowDateTime
            return ticks / 10_000_000 - 11_644_473_600
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return None


def _wait_pid(pid, seconds):
    """Wait up to ``seconds`` for an adopted pid to exit."""
    deadline = time.monotonic() + max(0.0, seconds)
    while True:
        if not _pid_alive(pid):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.05)


def _terminate_pid(pid):
    """Force-stop an adopted session tree when there is no Popen handle."""
    if not isinstance(pid, int) or pid <= 0:
        return
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                capture_output=True,
                timeout=10,
                check=False,
                creationflags=NO_WINDOW,
            )
        except (OSError, subprocess.SubprocessError):
            pass
    else:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass


class SessionManager:
    """Starts, tracks and stops the screen-agent process launched from the dashboard.

    The session pid/run is persisted in ``.data/session.json`` so a dashboard
    reload (in-place code reload or server restart) adopts a still-running
    session instead of reporting it stopped and spawning duplicates on the next
    voice command.
    """

    def __init__(self, dashboard):
        self.dashboard = dashboard
        self.lock = threading.Lock()
        self.process = None
        self.pid = None
        self.started_at = None
        self.run_id = None
        self.exit_code = None
        self.message = ""
        self.known_runs = set()
        self.stop_wait = STOP_WAIT
        self.state_path = Path(dashboard.data_dir) / SESSION_STATE_NAME
        self._load_state()

    def _load_state(self):
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return
        pid = data.get("pid")
        if not isinstance(pid, int) or not _pid_alive(pid):
            self._clear_state()
            return
        started = data.get("started_at")
        started_at = float(started) if isinstance(started, (int, float)) else None
        if os.name == "nt":
            # Guard against pid reuse after a reboot: only adopt when the OS
            # process creation time matches the recorded session start.
            created = _pid_created_at(pid)
            if started_at is None or created is None or abs(created - started_at) > 20.0:
                self._clear_state()
                return
        self.pid = pid
        self.started_at = started_at
        run_id = data.get("run_id")
        self.run_id = run_id if isinstance(run_id, str) and run_id else None
        known = data.get("known_runs")
        self.known_runs = {item for item in known if isinstance(item, str)} if isinstance(known, list) else set()
        self.message = "Session adopted after dashboard restart."

    def _save_state(self):
        if self.pid is None:
            return
        payload = {
            "pid": self.pid,
            "run_id": self.run_id,
            "started_at": self.started_at,
            "known_runs": sorted(self.known_runs)[-80:],
            "saved_at": round(time.time(), 3),
        }
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            fd, temp = tempfile.mkstemp(prefix=".session.", suffix=".tmp", dir=str(self.state_path.parent))
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    json.dump(payload, handle)
                os.replace(temp, self.state_path)
            except BaseException:
                try:
                    os.unlink(temp)
                except OSError:
                    pass
                raise
        except OSError:
            pass

    def _clear_state(self):
        try:
            self.state_path.unlink(missing_ok=True)
        except OSError:
            pass

    def _running(self):
        if self.process is not None:
            return self.process.poll() is None
        return self.pid is not None and _pid_alive(self.pid)

    def _refresh(self, runs=None):
        """Update run id and exit info. The lock must be held."""
        if self.process is None:
            # Session adopted from a previous dashboard process.
            if self.pid is not None and not _pid_alive(self.pid):
                if self.exit_code is None:
                    self.exit_code = 0
                self.message = "Session ended."
                self.pid = None
                self._clear_state()
                return
            if self.run_id is None and self.started_at is not None and self.pid is not None:
                if runs is None:
                    runs = self.dashboard.runs()
                for run in runs:
                    if run["changed"] >= self.started_at - 1.0 and run["id"] not in self.known_runs:
                        self.run_id = run["id"]
                        self._save_state()
                        break
            return
        if self.process.poll() is not None and self.exit_code is None:
            self.exit_code = self.process.returncode
            if not self.message:
                if self.exit_code == 0:
                    self.message = "Session exited."
                else:
                    self.message = (
                        f"Session exited with code {self.exit_code}. Open the log tail for details."
                    )
            self._clear_state()
        if self.run_id is None and self.started_at is not None:
            if runs is None:
                runs = self.dashboard.runs()
            for run in runs:
                if run["changed"] >= self.started_at - 1.0 and run["id"] not in self.known_runs:
                    self.run_id = run["id"]
                    if self.process.poll() is None:
                        self._save_state()
                    break

    def status(self, runs=None):
        with self.lock:
            self._refresh(runs)
            return {
                "running": self._running(),
                "pid": self.pid,
                "run_id": self.run_id,
                "started_at": self.started_at,
                "exit_code": self.exit_code,
                "message": self.message,
            }

    def command(self, settings):
        """The screen-agent command line, or None when no Python is available."""
        agent_dir = self.dashboard.screen_agent
        if os.name == "nt":
            venv = agent_dir / ".venv" / "Scripts" / "python.exe"
        else:
            venv = agent_dir / ".venv" / "bin" / "python"
        if venv.is_file():
            python = [str(venv)]
        else:
            uv = shutil.which("uv")
            if not uv:
                return None
            python = [uv, "run", "--locked", "python"]
        target = str(settings.get("target", SETTINGS_DEFAULTS["target"]))
        minutes = _fmt_number(settings.get("minutes", SETTINGS_DEFAULTS["minutes"]))
        agent_mode = str(settings.get("agent_mode", SETTINGS_DEFAULTS["agent_mode"]))
        fps = _fmt_number(settings.get("fps", SETTINGS_DEFAULTS["fps"]))
        standby = _fmt_number(settings.get("standby", SETTINGS_DEFAULTS["standby"]))
        return python + [
            str(agent_dir / "agent.py"),
            "live",
            target,
            minutes,
            "--agents",
            agent_mode,
            "--fps",
            fps,
            "--standby",
            standby,
        ]

    def start(self, body):
        dashboard = self.dashboard
        with self.lock:
            self._refresh()
            if self._running():
                return 409, {
                    "ok": False,
                    "error": "A session started from the dashboard is already running.",
                }
            try:
                patch = validate_patch(body)
            except SettingsError as exc:
                return 400, {"ok": False, "error": str(exc)}
            merged = {**dashboard.settings(), **patch}
            command = self.command(merged)
            if command is None:
                return 400, {
                    "ok": False,
                    "error": "No Python found: expected apps/screen-agent/.venv or uv on PATH.",
                }
            try:
                write_settings(merged, dashboard.data_dir)
            except OSError as exc:
                return 500, {"ok": False, "error": f"Could not write settings: {exc}"}
            self.known_runs = {run["id"] for run in dashboard.runs()}
            log_path = dashboard.data_dir / SESSION_LOG_NAME
            env = os.environ.copy()
            env["PYTHONUNBUFFERED"] = "1"
            kwargs = {
                "cwd": str(dashboard.screen_agent),
                "stdin": subprocess.DEVNULL,
                "stderr": subprocess.STDOUT,
                "env": env,
            }
            if os.name == "nt":
                kwargs["creationflags"] = NO_WINDOW | getattr(
                    subprocess, "CREATE_NEW_PROCESS_GROUP", 0
                )
            else:
                kwargs["start_new_session"] = True
            try:
                log_path.parent.mkdir(parents=True, exist_ok=True)
                with log_path.open("wb") as log:
                    kwargs["stdout"] = log
                    process = dashboard.popen(command, **kwargs)
            except OSError as exc:
                self.pid = None
                self.started_at = None
                self.run_id = None
                self.exit_code = None
                self.message = f"Could not start the session: {exc}"
                return 500, {"ok": False, "error": self.message}
            self.process = process
            self.pid = process.pid
            self.started_at = time.time()
            self.run_id = None
            self.exit_code = None
            self.message = ""
            self._save_state()
            return 200, {"ok": True, "pid": self.pid, "run_id": self.run_id}

    def stop(self):
        dashboard = self.dashboard
        runs = dashboard.runs()
        now = time.time()
        live = None
        for run in runs:
            if now - run["changed"] <= LIVE_RUN_WINDOW and not last_line_is_stopped(run["path"]):
                live = run
                break
        wrote = False
        if live is not None:
            wrote = append_control(live["path"].parent, {"type": "stop"})
        with self.lock:
            self._refresh(runs)
            if self.run_id is None and live is not None and self.pid is not None:
                self.run_id = live["id"]
            run_id = live["id"] if live is not None else self.run_id
            process = self.process
            pid = self.pid
            running = self._running()
            if running and pid is not None:
                self._save_state()
        forced = False
        if running:
            exited = (
                _wait_exit(process, self.stop_wait)
                if process is not None
                else _wait_pid(pid, self.stop_wait)
            )
            if not exited:
                forced = True
                if process is not None:
                    try:
                        process.terminate()
                    except OSError:
                        pass
                    if not _wait_exit(process, 2.0):
                        try:
                            process.kill()
                        except OSError:
                            pass
                        _wait_exit(process, 1.0)
                else:
                    _terminate_pid(pid)
                    _wait_pid(pid, 2.0)
            with self.lock:
                self._refresh()
                code = process.poll() if process is not None else (0 if not _pid_alive(pid) else None)
                if code is not None:
                    self.exit_code = code
                    self.message = (
                        "Session stopped."
                        if code == 0
                        else f"Session stopped (exit code {code}). Open the log tail for details."
                    )
                    self._clear_state()
                    if process is None:
                        self.pid = None
        alive = process.poll() is None if process is not None else _pid_alive(pid)
        if wrote:
            message = "Stop requested for the live run."
        elif live is not None:
            message = "Found a live run but could not write the stop request."
        else:
            message = "No live run to stop."
        if running:
            if forced:
                message += " The dashboard-started session was terminated."
            elif not alive:
                message += " The dashboard-started session exited."
            else:
                message += " The dashboard-started session is still shutting down."
        elif process is not None:
            message += " The dashboard-started session is not running."
        return 200, {
            "ok": True,
            "stopped": wrote or running,
            "run_id": run_id,
            "message": message,
        }


# ---- detail helpers ----


class Tail:
    """Reads new lines from one event log and folds them."""

    def __init__(self, run, backend_model=None):
        self.run = run["id"]
        self.path = run["path"]
        self.backend_model = backend_model
        self.reset()

    def reset(self):
        self.offset = 0
        self.rest = b""
        self.changed = 0.0
        self.fold = Fold(self.backend_model)

    def read(self):
        """Fold any new events. Returns how many arrived."""
        try:
            stat = self.path.stat()
        except OSError:
            return 0
        if stat.st_size < self.offset:
            self.reset()  # the file was replaced
        if stat.st_size == self.offset:
            return 0
        with self.path.open("rb") as f:
            f.seek(self.offset)
            data = f.read()
        self.offset += len(data)
        self.changed = stat.st_mtime
        *lines, self.rest = (self.rest + data).split(b"\n")
        count = 0
        for line in lines:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict):
                self.fold.add(event)
                count += 1
        return count

    def snapshot(self, now=None):
        fold = self.fold
        now = time.time() if now is None else now
        speed = (fold.config.get("replay") or {}).get("speed") or 1
        quiet = max(0.0, now - self.changed)
        limit = STALL if fold.counts["stats"] else STALL_OLD
        lost = fold.ended is None and quiet > max(limit, limit / speed)
        state = fold.snapshot(fold.last_t + quiet * speed, lost)
        state["run"] = self.run
        state["quiet"] = round(quiet, 1)
        return state


def replay(source, target, speed, backend_model=None, ready=None, name=None):
    """Write a recorded run to a new log at its recorded pace."""
    events = []
    for line in source.read_text(encoding="utf-8").splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            events.append(event)
    note = {"speed": speed, "source": name or source.parent.name}
    if events and events[0].get("event") == "config":
        head = events.pop(0)
    else:
        head = {"t": 0, "event": "config"}
        if backend_model:
            head.update(backend_model=backend_model, backend_model_assumed=True)
    head["replay"] = note
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8") as f:
        f.write(json.dumps(head) + "\n")
        f.flush()
        if ready:
            ready.wait(10)  # start when the page is watching
        begun = time.monotonic()
        for event in events:
            due = float(event.get("t") or 0) / speed
            time.sleep(max(0.0, due - (time.monotonic() - begun)))
            f.write(json.dumps(event) + "\n")
            f.flush()


class Dashboard(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(
        self,
        address,
        roots,
        backend_model=None,
        pinned=None,
        data_dir=None,
        screen_agent=None,
        popen=None,
    ):
        super().__init__(address, Handler)
        self.roots = roots
        self.backend_model = backend_model
        self.pinned = pinned  # a run id to show instead of the newest
        self.watching = threading.Event()
        self.stopping = threading.Event()
        self.data_dir = Path(data_dir) if data_dir else DATA
        self.screen_agent = Path(screen_agent) if screen_agent else SCREEN_AGENT
        self.popen = popen or subprocess.Popen
        self.model_cache = {}  # base_url -> latest catalog probe
        self.model_lock = threading.Lock()
        self.sapi_voice_cache = None
        self.preview = TtsPreviewService(self)
        self.session = SessionManager(self)

    def server_close(self):
        try:
            self.preview.close()
        finally:
            super().server_close()

    def runs(self):
        return find_runs(self.roots)

    def settings(self):
        return read_settings(self.data_dir)

    def update_settings(self, patch):
        merged = dict(self.settings())
        merged.update(validate_patch(patch))
        write_settings(merged, self.data_dir)
        return merged

    def models(self, refresh=False):
        """OmniRoute catalog, cached 60 s per base_url. Returns (base_url, entry)."""
        base_url = str(self.settings().get("base_url") or SETTINGS_DEFAULTS["base_url"])
        now = time.time()
        with self.model_lock:
            cached = self.model_cache.get(base_url)
            if not refresh and cached and now - cached["at"] < MODEL_TTL:
                return base_url, dict(cached)
        models, error = None, None
        try:
            models = fetch_models(base_url)
        except Exception as exc:  # offline, bad URL, bad JSON: shown in the UI
            error = str(exc) or exc.__class__.__name__
        with self.model_lock:
            previous = self.model_cache.get(base_url)
            if models is None:
                models = list(previous["models"]) if previous else []
            entry = {"at": time.time(), "models": models, "error": error, "ok": error is None}
            self.model_cache[base_url] = entry
            return base_url, dict(entry)

    def omni_status(self, refresh=False):
        base_url, entry = self.models(refresh=refresh)
        return {
            "ok": bool(entry.get("ok")),
            "base_url": base_url,
            "model_count": len(entry.get("models") or []),
            "error": entry.get("error"),
            "checked_at": round(entry["at"], 3),
        }

    def models_payload(self, refresh=False):
        base_url, entry = self.models(refresh=refresh)
        return {
            "ok": bool(entry.get("ok")),
            "base_url": base_url,
            "models": entry.get("models") or [],
            "error": entry.get("error"),
            "checked_at": round(entry["at"], 3),
        }


def state_payload(server):
    runs = server.runs()
    known = {run["id"] for run in runs}
    if server.pinned and server.pinned != "latest":
        active = server.pinned if server.pinned in known else (runs[0]["id"] if runs else None)
    else:
        active = runs[0]["id"] if runs else None
    return {
        "ok": True,
        "settings": server.settings(),
        "omni": server.omni_status(),
        "session": server.session.status(runs),
        "runs": [run["id"] for run in runs],
        "active_run": active,
        "freefall": {"present": freefall_present()},
        "tts": {
            "available": tts_availability(server),
            "engines": list(TTS_ENGINES),
        },
    }


def ask_run(server, body):
    if not isinstance(body, dict):
        return 400, {"ok": False, "error": "Expected a JSON object."}
    text = body.get("text")
    if not isinstance(text, str):
        return 400, {"ok": False, "error": "text must be a string."}
    text = text.strip()
    if not text:
        return 400, {"ok": False, "error": "Write a question first."}
    if len(text) > MAX_ASK:
        return 400, {"ok": False, "error": "text must be 1000 characters or fewer."}
    runs = server.runs()
    known = {run["id"]: run for run in runs}
    wanted = body.get("run")
    run = None
    if isinstance(wanted, str) and wanted in known:
        run = known[wanted]
    elif server.pinned and server.pinned != "latest" and server.pinned in known:
        run = known[server.pinned]
    elif runs:
        run = runs[0]
    if run is None:
        return 400, {"ok": False, "error": "No run yet. Start a session first."}
    origin = body.get("from")
    source = origin if origin in ("dashboard", "remote", "overlay") else "dashboard"
    written = append_control(
        run["path"].parent,
        {
            "type": "ask",
            "text": text,
            "from": source,
            "at": round(time.time(), 3),
        },
    )
    if not written:
        return 500, {"ok": False, "error": "Could not write to the run's control file."}
    return 200, {"ok": True, "run": run["id"]}


def session_log(server):
    path = server.data_dir / SESSION_LOG_NAME
    try:
        with path.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - 8192))
            data = handle.read()
    except OSError:
        return {"ok": False, "error": "No session log yet."}
    return {"ok": True, "path": SESSION_LOG_NAME, "text": data.decode("utf-8", "replace")}


def write_state(data_dir, url, port):
    """Remember the running server's URL and pid for the desktop launcher."""
    path = Path(data_dir) / STATE_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "url": url,
        "port": port,
        "pid": os.getpid(),
        "started_at": round(time.time(), 3),
    }
    fd, temp = tempfile.mkstemp(prefix=".dashboard.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    except BaseException:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise
    return path


def clear_state(data_dir):
    """Remove the state file when it belongs to this process."""
    path = Path(data_dir) / STATE_NAME
    try:
        current = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if current.get("pid") == os.getpid():
        try:
            path.unlink()
        except OSError:
            pass


def _browser_apps():
    """Chromium-based browser executables that support a frameless app window."""
    candidates = []
    if os.name == "nt":
        for env in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
            base = os.environ.get(env)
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


def open_app_window(url):
    """Open the dashboard in a chromeless app window, falling back to a browser tab."""
    if os.environ.get("GPT_LIVE_BROWSER_TAB"):
        webbrowser.open(url)
        return
    for exe in _browser_apps():
        try:
            flags = 0
            if os.name == "nt":
                flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
                    subprocess, "CREATE_NEW_PROCESS_GROUP", 0
                ) | NO_WINDOW
            subprocess.Popen(
                [str(exe), f"--app={url}", "--window-size=1440,980"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=flags,
            )
            return
        except OSError:
            continue
    webbrowser.open(url)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, status, kind, body, headers=None):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for name, value in headers or ():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def reply_json(self, status, payload, headers=None):
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        self.reply(status, "application/json; charset=utf-8", body, headers)

    def _cookie_token(self):
        raw = self.headers.get("Cookie") or ""
        for part in raw.split(";"):
            name, _, value = part.strip().partition("=")
            if name == COOKIE_NAME:
                return value.strip().strip('"')
        return ""

    def _supplied_token(self, query):
        header = self.headers.get("Authorization") or ""
        if header.lower().startswith("bearer "):
            candidate = header[7:].strip()
            if candidate:
                return candidate
        direct = self.headers.get("X-Dashboard-Token")
        if direct:
            return direct.strip()
        return (query.get("token") or [""])[0] or self._cookie_token()

    def _discard_body(self, max_bytes=MAX_REMOTE_AUDIO + 1024):
        """Drain an upload body before replying so clients receive the JSON error cleanly."""
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return
        remaining = min(max(0, length), max_bytes)
        while remaining > 0:
            chunk = self.rfile.read(min(65536, remaining))
            if not chunk:
                break
            remaining -= len(chunk)

    def _auth_gate(self, path, query):
        """True when the request may proceed; otherwise sends the auth response."""
        expected = auth_token(self.server.data_dir)
        if not expected:
            return True
        supplied = self._supplied_token(query)
        if token_matches(expected, supplied):
            if path in PAGE_PATHS and (query.get("token") or [""])[0] == supplied:
                self.send_response(302)
                self.send_header("Location", path)
                self.send_header("Set-Cookie", cookie_header(supplied))
                self.send_header("Content-Length", "0")
                self.end_headers()
                return False
            return True
        if self.command == "POST":
            self._discard_body()
        if path in PAGE_PATHS:
            self.reply(401, "text/html; charset=utf-8", login_page(path).encode("utf-8"))
        else:
            self.reply_json(
                401, {"ok": False, "error": "Unauthorized. Enter the dashboard token."}
            )
        return False

    def read_json(self):
        """Read a JSON object body. Returns (body, (status, error) or None)."""
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return None, (400, {"ok": False, "error": "Invalid Content-Length."})
        if length < 0 or length > MAX_BODY:
            return None, (413, {"ok": False, "error": "Request body is too large."})
        raw = self.rfile.read(length) if length else b""
        if not raw.strip():
            return {}, None
        try:
            body = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return None, (400, {"ok": False, "error": "Body must be valid JSON."})
        if not isinstance(body, dict):
            return None, (400, {"ok": False, "error": "Body must be a JSON object."})
        return body, None

    def do_GET(self):
        url = urlparse(self.path)
        path = url.path
        query = parse_qs(url.query)
        try:
            if path == "/api/health":
                self.reply_json(200, {"ok": True, "app": "gpt-live-dashboard"})
                return
            if not self._auth_gate(path, query):
                return
            if path == "/":
                page = (HERE / "index.html").read_bytes()
                self.reply(200, "text/html; charset=utf-8", page)
            elif path == "/remote":
                remote = HERE / "remote.html"
                if remote.is_file():
                    self.reply(200, "text/html; charset=utf-8", remote.read_bytes())
                else:
                    self.reply(404, "text/plain", b"Remote page not found")
            elif path == "/overlay":
                overlay = HERE / "overlay.html"
                if overlay.is_file():
                    self.reply(200, "text/html; charset=utf-8", overlay.read_bytes())
                else:
                    self.reply(404, "text/plain", b"Overlay page not found")
            elif path == "/stream":
                want = (parse_qs(url.query).get("run") or ["latest"])[0]
                try:
                    self.stream(want)
                except (BrokenPipeError, ConnectionError, OSError):
                    pass
            elif path == "/api/state":
                self.reply_json(200, state_payload(self.server))
            elif path == "/api/models":
                query = parse_qs(url.query)
                refresh = (query.get("refresh") or [""])[0] in ("1", "true", "yes")
                self.reply_json(200, self.server.models_payload(refresh=refresh))
            elif path == "/api/session":
                info = self.server.session.status()
                self.reply_json(200, {"ok": True, **info})
            elif path == "/api/session/log":
                self.reply_json(200, session_log(self.server))
            elif path == "/api/tts/voices":
                engine = (parse_qs(url.query).get("engine") or ["auto"])[0]
                self.reply_json(200, voices_payload(self.server, engine))
            elif path == "/api/tts/preview.wav":
                preview = Path(self.server.data_dir) / "preview" / "voice-preview.wav"
                if preview.is_file():
                    self.reply(200, "audio/wav", preview.read_bytes())
                else:
                    self.reply_json(404, {"ok": False, "error": "No voice preview yet."})
            elif path == "/api/audio":
                run_id = (query.get("run") or [""])[0]
                filename = (query.get("file") or [""])[0]
                try:
                    target = run_audio_path(self.server, run_id, filename)
                except FileNotFoundError as exc:
                    self.reply_json(404, {"ok": False, "error": str(exc)})
                except ValueError as exc:
                    self.reply_json(400, {"ok": False, "error": str(exc)})
                else:
                    self.reply(200, "audio/wav", target.read_bytes())
            elif path == "/api/remote/replies":
                want = (query.get("run") or ["latest"])[0]
                self.reply_json(200, run_replies(self.server, want))
            elif path.startswith("/api/"):
                self.reply_json(404, {"ok": False, "error": "Not found."})
            else:
                self.reply(404, "text/plain", b"Not found")
        except (BrokenPipeError, ConnectionError):
            pass
        except Exception as exc:  # keep the page's API responses JSON
            try:
                self.reply_json(500, {"ok": False, "error": f"Server error: {exc}"})
            except OSError:
                pass

    def do_POST(self):
        url = urlparse(self.path)
        path = url.path
        query = parse_qs(url.query)
        server = self.server
        if path == "/api/auth":
            body, bad = self.read_json()
            if bad:
                self.reply_json(bad[0], bad[1])
                return
            expected = auth_token(server.data_dir)
            if not expected:
                self.reply_json(200, {"ok": True, "auth_required": False})
                return
            supplied = body.get("token")
            if isinstance(supplied, str) and token_matches(expected, supplied.strip()):
                self.reply_json(
                    200,
                    {"ok": True, "auth_required": True},
                    headers=[("Set-Cookie", cookie_header(supplied.strip()))],
                )
            else:
                self.reply_json(401, {"ok": False, "error": "That token was not accepted."})
            return
        if not self._auth_gate(path, query):
            return
        if path == "/api/voices":
            try:
                status, payload = self._post_voice(server, query)
            except Exception as exc:
                status, payload = 500, {"ok": False, "error": f"Server error: {exc}"}
            self.reply_json(status, payload)
            return
        if path == "/api/remote/voice":
            try:
                status, payload = self._post_remote_voice(server, query)
            except Exception as exc:
                status, payload = 500, {"ok": False, "error": f"Server error: {exc}"}
            self.reply_json(status, payload)
            return
        if path == "/api/remote/transcribe":
            try:
                status, payload = self._post_remote_transcribe(server)
            except Exception as exc:
                status, payload = 500, {"ok": False, "error": f"Server error: {exc}"}
            self.reply_json(status, payload)
            return
        if path not in (
            "/api/settings",
            "/api/session/start",
            "/api/session/stop",
            "/api/ask",
            "/api/tts/preview",
        ):
            self.reply_json(404, {"ok": False, "error": "Not found."})
            return
        body, bad = self.read_json()
        if bad:
            self.reply_json(bad[0], bad[1])
            return
        try:
            if path == "/api/settings":
                status, payload = self._post_settings(server, body)
            elif path == "/api/session/start":
                status, payload = server.session.start(body)
            elif path == "/api/session/stop":
                status, payload = server.session.stop()
            elif path == "/api/tts/preview":
                status, payload = self._post_tts_preview(server, body)
            else:
                status, payload = ask_run(server, body)
        except Exception as exc:
            status, payload = 500, {"ok": False, "error": f"Server error: {exc}"}
        try:
            self.reply_json(status, payload)
        except (BrokenPipeError, ConnectionError):
            pass

    def _read_remote_upload(self):
        """Consume and validate a remote microphone upload.

        Returns (raw, content_type, error); error is a (status, payload) pair.
        """
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return None, None, (400, {"ok": False, "error": "Invalid Content-Length."})
        if length <= 0:
            return None, None, (400, {"ok": False, "error": "Upload a microphone recording."})
        if length > MAX_REMOTE_AUDIO:
            return None, None, (413, {"ok": False, "error": "Recording is too large (12 MB maximum)."})
        # Consume the upload before any early return so the client gets clean JSON.
        raw = self.rfile.read(length)
        if len(raw) != length:
            return None, None, (400, {"ok": False, "error": "Upload was truncated."})
        content_type = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        return raw, content_type, None

    def _transcribe_remote_upload(self, server, raw, content_type):
        """Convert an uploaded recording with ffmpeg and transcribe it locally.

        Returns (info, error); error is a (status, payload) pair.
        """
        suffix = AUDIO_SUFFIXES.get(content_type, ".webm")
        folder = Path(server.data_dir) / REMOTE_DIR_NAME
        folder.mkdir(parents=True, exist_ok=True)
        stamp = time.time_ns()
        source = folder / f"input-{stamp}{suffix}"
        wav = folder / f"input-{stamp}-16k.wav"
        try:
            source.write_bytes(raw)
            try:
                convert_to_wav(source, wav)
            except ValueError as exc:
                return None, (400, {"ok": False, "error": str(exc)})
            except RuntimeError as exc:
                return None, (503, {"ok": False, "error": str(exc)})
            duration = wav_duration(wav)
            if duration < MIN_REMOTE_SECONDS:
                return None, (
                    400,
                    {"ok": False, "error": "Recording is too short. Speak a little longer, then try again."},
                )
            if duration > MAX_REMOTE_SECONDS:
                return None, (413, {"ok": False, "error": "Keep recordings to 60 seconds or less."})
            try:
                answer = server.preview.transcribe(wav)
            except Exception as exc:
                return None, (502, {"ok": False, "error": f"Speech recognition failed: {exc}"})
            text = " ".join(str(answer.get("text") or "").split())
            if not text:
                return None, (
                    422,
                    {"ok": False, "error": "I couldn't hear any speech in that recording. Try again."},
                )
            if len(text) > MAX_ASK:
                return None, (
                    413,
                    {"ok": False, "error": "Transcript is longer than 1000 characters. Keep recordings shorter."},
                )
            return {
                "text": text,
                "duration": round(duration, 2),
                "stt_seconds": answer.get("seconds"),
                "stt_model": answer.get("model"),
            }, None
        finally:
            for temp_path in (source, wav):
                try:
                    temp_path.unlink(missing_ok=True)
                except OSError:
                    pass

    def _post_remote_voice(self, server, query):
        """Decode a remote microphone recording, transcribe it and ask the live run."""
        raw, content_type, error = self._read_remote_upload()
        if error:
            return error
        try:
            run = live_run_for_question(server, (query.get("run") or [""])[0] or None)
        except LookupError as exc:
            return 400, {"ok": False, "error": str(exc)}
        except RuntimeError as exc:
            return 409, {"ok": False, "error": str(exc)}
        info, error = self._transcribe_remote_upload(server, raw, content_type)
        if error:
            return error
        written = append_control(
            run["path"].parent,
            {
                "type": "ask",
                "text": info["text"],
                "from": "remote",
                "at": round(time.time(), 3),
            },
        )
        if not written:
            return 500, {"ok": False, "error": "Could not write to the run's control file."}
        return 200, {"ok": True, "run": run["id"], **info}

    def _post_remote_transcribe(self, server):
        """Transcribe a remote recording without asking the agent.

        The overlay's wake-word mode segments speech locally, sends each
        utterance here for local Whisper transcription, and only asks the agent
        once the trigger phrase matched.
        """
        raw, content_type, error = self._read_remote_upload()
        if error:
            return error
        info, error = self._transcribe_remote_upload(server, raw, content_type)
        if error:
            return error
        return 200, {"ok": True, **info}

    def _post_voice(self, server, query):
        """Store an uploaded Chatterbox reference clip (raw WAV body)."""
        name = (query.get("name") or [self.headers.get("X-Voice-Name") or ""])[0]
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return 400, {"ok": False, "error": "Invalid Content-Length."}
        if length <= 0:
            return 400, {"ok": False, "error": "Upload a 16-bit WAV reference clip."}
        if length > MAX_VOICE_BYTES:
            return 413, {"ok": False, "error": "Voice file must be 25 MB or smaller."}
        raw = self.rfile.read(length)
        if len(raw) != length:
            return 400, {"ok": False, "error": "Upload was truncated."}
        try:
            voice = save_voice(server, name, raw)
        except ValueError as exc:
            return 400, {"ok": False, "error": str(exc)}
        except OSError as exc:
            return 500, {"ok": False, "error": f"Could not save the voice: {exc}"}
        return 200, {"ok": True, "voice": voice}

    def _post_tts_preview(self, server, body):
        settings = server.settings()
        engine = body.get("engine", settings.get("tts_engine", "auto"))
        voice = body.get("voice", settings.get("tts_voice", ""))
        speed = body.get("speed", settings.get("tts_speed", 1.0))
        text = body.get("text", PREVIEW_TEXT)
        if not isinstance(engine, str) or engine not in TTS_ENGINES:
            return 400, {"ok": False, "error": "engine must be auto, chatterbox, kokoro, piper or sapi."}
        if not isinstance(voice, str):
            return 400, {"ok": False, "error": "voice must be a string."}
        if isinstance(speed, bool) or not isinstance(speed, (int, float)) or not (0.5 <= float(speed) <= 2.0):
            return 400, {"ok": False, "error": "speed must be between 0.5 and 2.0."}
        if not isinstance(text, str) or not text.strip() or len(text) > 300:
            return 400, {"ok": False, "error": "text must be 1 to 300 characters."}
        try:
            return 200, server.preview.synthesize(text=text, engine=engine, voice=voice, speed=float(speed))
        except ValueError as exc:
            return 400, {"ok": False, "error": str(exc)}
        except Exception as exc:
            return 502, {"ok": False, "error": str(exc)}

    def _post_settings(self, server, body):
        try:
            patch = validate_patch(body)
        except SettingsError as exc:
            return 400, {"ok": False, "error": str(exc)}
        merged = dict(server.settings())
        merged.update(patch)
        if patch:
            try:
                write_settings(merged, server.data_dir)
            except OSError as exc:
                return 500, {"ok": False, "error": f"Could not write settings: {exc}"}
        return 200, {"ok": True, "settings": merged}

    def send(self, payload):
        self.wfile.write(b"data: " + json.dumps(payload).encode() + b"\n\n")
        self.wfile.flush()

    def stream(self, want):
        server = self.server
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        tail = None
        sent = looked = 0.0
        runs = []
        while not server.stopping.is_set():
            now = time.time()
            changed = False
            if now - looked >= 1:
                looked = now
                runs = server.runs()
                wanted = server.pinned if want == "latest" else want
                known = {run["id"]: run for run in runs}
                # An unknown id falls back to the newest run. Ids never reach a path.
                run = known.get(wanted) or (runs[0] if runs else None)
                if run and (tail is None or tail.path != run["path"]):
                    tail = Tail(run, server.backend_model)
                    changed = True
            if tail:
                changed = tail.read() > 0 or changed
                if tail.run == server.pinned:
                    server.watching.set()
            active = tail is not None and tail.fold.ended is None
            if changed or now - sent >= (0.5 if active else 3):
                state = (
                    tail.snapshot(now)
                    if tail
                    else {"run": None, "where": str(server.roots[0])}
                )
                state["runs"] = [run["id"] for run in runs[:30]]
                self.send(state)
                sent = now
            time.sleep(0.15)


CODE = ("server.py", "fold.py")  # what runs inside this process


def code_stamp(folder=HERE):
    """When the server's own code was last edited."""
    return max((folder / name).stat().st_mtime for name in CODE)


def code_compiles(folder=HERE):
    """False while an edit is half saved, so a restart never lands on broken code."""
    try:
        for name in CODE:
            compile((folder / name).read_text(encoding="utf-8"), name, "exec")
    except (OSError, SyntaxError, UnicodeDecodeError):
        return False
    return True


def serve(port, roots, backend_model=None, pinned=None, host="127.0.0.1"):
    """Bind the first free port from `port` upward."""
    for candidate in range(port, port + 20):
        try:
            return Dashboard((host, candidate), roots, backend_model, pinned)
        except OSError:
            continue
    raise SystemExit(f"No free port from {port} to {port + 19}.")


def resolve(name, roots):
    """A run named by id, by "latest", or by a path to a folder or a log file."""
    path = Path(name).expanduser()
    if path.is_dir():
        path = path / LOG
    if path.is_file():
        path = path.resolve()
        return (path.parent.name if path.name == LOG else path.stem), path
    runs = find_runs(roots)
    if name == "latest" and runs:
        return runs[0]["id"], runs[0]["path"]
    for run in runs:
        if run["id"] == name:
            return run["id"], run["path"]
    raise SystemExit(f"No run named {name!r} in {', '.join(map(str, roots))}.")


def _keep_argv(argv, port):
    keep = [a for a in argv if a != "--no-open"]
    if "--port" not in keep:
        keep += ["--port", str(port)]
    return keep + ["--no-open"]


def _reload_in_place(argv):
    """Run this server again in the same process with freshly loaded code (Windows)."""
    import importlib
    import runpy

    sys.argv = [sys.argv[0], *argv]
    module = sys.modules.get("fold")
    if module is not None:
        importlib.reload(module)
    runpy.run_path(str(Path(__file__).resolve()), run_name="__main__")


def run_once(argv):
    """Run one server instance. Returns (port, restart_requested)."""
    parser = argparse.ArgumentParser(description="GPT-Live dashboard and control surface.")
    parser.add_argument("--runs", type=Path, default=RUNS, help="folder of run folders")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-open", action="store_true", help="do not open a browser")
    parser.add_argument("--replay", metavar="RUN", help="run id, latest, or a path")
    parser.add_argument("--speed", type=float, default=1.0, help="replay speed")
    parser.add_argument(
        "--backend-model",
        help="backend model to assume for runs recorded without a config event",
    )
    args = parser.parse_args(argv)
    if args.speed <= 0:
        raise SystemExit("Speed must be above 0.")
    roots = [args.runs.expanduser().resolve()]
    pinned = folder = None
    if args.replay:
        name, source = resolve(args.replay, roots)
        pinned = f"replay-{name}-{time.strftime('%H%M%S')}"
        folder = REPLAYS / pinned
        roots.append(REPLAYS)
    server = serve(args.port, roots, args.backend_model or None, pinned)
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    try:
        write_state(server.data_dir, url, server.server_address[1])
    except OSError:
        pass
    if not folder and os.environ.get("GPT_LIVE_NO_PREWARM") != "1":
        # Warm the persistent speech worker (faster-whisper) in the background so
        # the first remote/overlay voice turn does not pay the model load.
        threading.Thread(target=server.preview.warm, daemon=True, name="preview-warm").start()
    if folder:
        threading.Thread(
            target=replay,
            args=(
                source,
                folder / LOG,
                args.speed,
                args.backend_model,
                server.watching,
                name,
            ),
            daemon=True,
        ).start()
        print(f"Replaying {name} at {args.speed:g}x.")
    print(f"Dashboard at {url}  (Ctrl+C to stop)", flush=True)
    if not args.no_open:
        open_app_window(url)

    def stop(*_):
        raise KeyboardInterrupt

    # The page is read from disk on every request, but the folding runs in this process. When
    # its code is edited, restart in place on the same port. The open page reconnects by itself.
    started, restart = code_stamp(), threading.Event()

    def watch_code():
        while not server.stopping.wait(1.0):
            if code_stamp() != started and code_compiles():
                restart.set()
                server.shutdown()
                return

    threading.Thread(target=watch_code, daemon=True).start()
    signal.signal(signal.SIGTERM, stop)  # so a plain kill also cleans up
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.stopping.set()
        server.server_close()
        clear_state(server.data_dir)
        if folder:
            shutil.rmtree(folder, ignore_errors=True)  # only this replay's copy
    return server.server_address[1], restart.is_set()


def main():
    argv = list(sys.argv[1:])
    while True:
        port, restart = run_once(argv)
        if not restart:
            return
        print("Dashboard code changed. Restarting.", flush=True)
        keep = _keep_argv(argv, port)
        if os.name == "nt":
            # Windows has no exec: reload the modules and main() in this same process.
            _reload_in_place(keep)
            return
        os.execv(sys.executable, [sys.executable, sys.argv[0], *keep])


if __name__ == "__main__":
    main()
