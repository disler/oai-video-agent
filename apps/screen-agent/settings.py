"""Shared settings for the screen agent and the dashboard control surface.

The dashboard writes ``apps/screen-agent/.data/settings.json``. The agent reads the
same file before every turn, so model changes made in the UI apply without
restarting the session. Environment variables still win when they are set, which
keeps the upstream command-line workflows and tests predictable.

No API key is stored in this file. The key is resolved from the environment by
the callers that need it.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SETTINGS_PATH = HERE / ".data" / "settings.json"

# Keep these in sync with apps/dashboard/server.py (SETTINGS_DEFAULTS).
DEFAULTS = {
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

ENV_KEYS = {
    "base_url": "OMNIROUTE_BASE_URL",
    "live_model": "LIVE_MODEL",
    "backend_model": "BACKEND_MODEL",
    "agent_model": "AGENT_MODEL",
    "tts_engine": "TTS_ENGINE",
    "tts_voice": "TTS_VOICE",
    "tts_speed": "TTS_SPEED",
}

TTS_ENGINES = ("auto", "chatterbox", "kokoro", "piper", "sapi")


def load_dotenv(path: Path | None = None) -> None:
    """Load simple KEY=VALUE lines from the repo .env without overriding the environment.

    ``just`` does this for its recipes; this makes ``python agent.py`` and direct
    dashboard launches behave the same way. Malformed lines and comments are ignored.
    """
    path = path or (ROOT / ".env")
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export ") :].lstrip()
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key and key not in os.environ:
            os.environ[key] = value


def settings_path() -> Path:
    return SETTINGS_PATH


def load_settings(path: Path | str | None = None) -> dict:
    """Return the merged settings: defaults, JSON file, then env overrides."""
    load_dotenv()
    target = Path(path) if path else settings_path()
    values = dict(DEFAULTS)
    try:
        stored = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        stored = {}
    if isinstance(stored, dict):
        for key in DEFAULTS:
            if key in stored:
                values[key] = stored[key]
    for key, env_key in ENV_KEYS.items():
        override = os.environ.get(env_key)
        if override:
            values[key] = override
    # Keep types sane even if a hand-edited file has bad values.
    if not isinstance(values.get("base_url"), str) or not values["base_url"].strip():
        values["base_url"] = DEFAULTS["base_url"]
    for key in ("live_model", "backend_model"):
        if not isinstance(values.get(key), str) or not values[key].strip():
            values[key] = DEFAULTS[key]
    if not isinstance(values.get("agent_model"), str):
        values["agent_model"] = ""
    if values.get("provider") not in ("omniroute", "openai"):
        values["provider"] = DEFAULTS["provider"]
    if values.get("agent_mode") not in ("pi", "herdr"):
        values["agent_mode"] = DEFAULTS["agent_mode"]
    if not isinstance(values.get("target"), str) or not values["target"].strip():
        values["target"] = DEFAULTS["target"]
    try:
        values["minutes"] = max(1, min(120, int(values["minutes"])))
    except (TypeError, ValueError):
        values["minutes"] = DEFAULTS["minutes"]
    try:
        values["fps"] = max(0.1, min(4.0, float(values["fps"])))
    except (TypeError, ValueError):
        values["fps"] = DEFAULTS["fps"]
    try:
        standby = int(values["standby"])
        values["standby"] = 0 if standby == 0 else max(5, min(60, standby))
    except (TypeError, ValueError):
        values["standby"] = DEFAULTS["standby"]
    values["voice"] = bool(values["voice"])
    if values.get("tts_engine") not in TTS_ENGINES:
        values["tts_engine"] = DEFAULTS["tts_engine"]
    if not isinstance(values.get("tts_voice"), str):
        values["tts_voice"] = ""
    values["tts_voice"] = "".join(
        ch for ch in values["tts_voice"] if ord(ch) >= 32 and ord(ch) != 127
    ).strip()[:200]
    try:
        values["tts_speed"] = max(0.5, min(2.0, float(values["tts_speed"])))
    except (TypeError, ValueError):
        values["tts_speed"] = DEFAULTS["tts_speed"]
    return values


def api_key() -> str:
    """OmniRoute bearer token. Never write this value to a log or the settings file."""
    load_dotenv()
    return (
        os.environ.get("OMNIROUTE_API_KEY")
        or os.environ.get("OPENAI_COMPATIBLE_API_KEY")
        or "local"
    )


def use_local_loop(values: dict | None = None) -> bool:
    """Whether this session should use the OpenAI-compatible local loop.

    ``LOCAL_LOOP=0`` forces the upstream GPT-Live WebRTC path, ``LOCAL_LOOP=1``
    forces the local loop. Otherwise the local loop is used when the provider is
    ``omniroute`` (the default in this fork) or when running on Windows, where
    GPT-Live's WebRTC client is not available.
    """
    values = values if values is not None else load_settings()
    forced = (os.environ.get("LOCAL_LOOP") or "").strip().lower()
    if forced:
        return forced not in ("0", "false", "no", "off")
    return os.name == "nt" or values.get("provider") == "omniroute"
