"""Local speech for Windows (and small POSIX fallbacks).

The upstream app uses GPT-Live's own voice and ElevenLabs prompt files. Neither
is available without a paid key and OmniRoute has no free TTS/STT endpoint, so
the local loop uses free engines that run on this computer:

* Text to speech. Pluggable engines selected with ``tts_engine`` in
  ``settings.json`` (or ``TTS_ENGINE``):

  - ``chatterbox``: Chatterbox Turbo (Resemble AI, MIT) in a persistent worker
    process using the GPU when available (``.tts-venv``, set up with
    ``just speech setup``). Best quality and expression; ~2-3 s per reply warm.
  - ``kokoro``: Kokoro-82M via ``kokoro-onnx`` on CPU with 54 built-in voices.
    Very fast (~0.2x real time on this PC) and a strong fallback.
  - ``piper``: optional local Piper CLI (``piper`` on PATH plus an ``.onnx``
    voice in ``.data/models/piper`` or ``tts_voice``).
  - ``sapi``: Windows SAPI through PowerShell ``System.Speech`` (macOS ``say``
    / ``espeak`` on other systems). Instant and always available.

  ``auto`` picks the first available engine in the order above. Every engine
  writes a normal PCM WAV file, played with the standard library ``winsound``
  module (or ``afplay`` / ``paplay``).

* Speech to text: the local ``whisper`` CLI with a cached model (tiny/base/small).
  ``faster-whisper`` is used instead when it is importable in the active venv.
  When CUDA is available it prefers ``large-v3-turbo`` (float16) on the GPU,
  otherwise ``small`` on CPU. Both paths are local and free.

Everything here is synchronous and called through ``asyncio.to_thread`` by the
session, except ``warmup()`` which callers run in a background thread so the
first reply is not slowed down by model load.
"""

from __future__ import annotations

import atexit
import importlib.util
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import wave
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA_DIR = HERE / ".data"
VOICES_DIR = DATA_DIR / "voices"
KOKORO_DIR = DATA_DIR / "models" / "kokoro"
PIPER_DIR = DATA_DIR / "models" / "piper"
CHATTERBOX_VENV = HERE / ".tts-venv"
TTS_WORKER = HERE / "tts_worker.py"

def _no_window_kwargs() -> dict:
    """Windows: keep console children (PowerShell, Piper, whisper) silent."""
    if os.name == "nt":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
    return {}


ENGINE_CHOICES = ("auto", "chatterbox", "kokoro", "piper", "sapi")
AUTO_ORDER = ("chatterbox", "kokoro", "piper", "sapi")
DEFAULT_KOKORO_VOICE = "af_heart"

# Voices shipped in Kokoro-82M v1.0 (voices-v1.0.bin), in the order returned by
# kokoro_onnx.Kokoro.get_voices(). Keep in sync with apps/dashboard/server.py.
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

SAPI_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech
$text = [System.IO.File]::ReadAllText($env:SAPI_TEXT_FILE, [System.Text.Encoding]::UTF8)
if (-not $text.Trim()) { exit 0 }
$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
try {
    $voice = $env:SAPI_VOICE
    if ($voice) {
        try { $synth.SelectVoice($voice) } catch { }
    }
    $synth.Rate = [int]$env:SAPI_RATE
    $synth.SetOutputToWaveFile($env:SAPI_WAV_FILE)
    $synth.Speak($text)
} finally {
    $synth.Dispose()
}
"""


class TTSError(RuntimeError):
    """Raised when a speech engine cannot synthesize the text."""


# ---- text and voice helpers ----


def clean_text(text: str) -> str:
    """Return plain speakable text from a model reply or CLI argument.

    Keeps punctuation and paralinguistic tags such as ``[chuckle]`` intact,
    removes markdown links and code fences, turns URLs into "link", and
    collapses whitespace so engines do not read symbols aloud.
    """
    original = str(text or "").strip()
    if not original:
        raise ValueError("No text to speak")
    cleaned = re.sub(r"```[a-zA-Z0-9_+-]*\s*", " ", original).replace("```", " ")
    cleaned = re.sub(r"\[([^\]]+)\]\((?:[^()]|\([^)]*\))+\)", r"\1", cleaned)
    cleaned = re.sub(r"https?://[^\s<>)\]]+", "link", cleaned)
    cleaned = cleaned.replace("`", " ")
    cleaned = re.sub(r"\[([^\]]{1,24})\]", r"[\1]", cleaned)  # keep [laugh] tags
    cleaned = re.sub(r"(?<!\w)[*_]+|[*_]+(?!\w)", "", cleaned)
    cleaned = re.sub(r"^\s{0,3}#{1,6}\s+", "", cleaned, flags=re.M)
    cleaned = re.sub(r"^\s*[-*•]\s+", "", cleaned, flags=re.M)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned or original


def _kokoro_label(voice: str) -> str:
    prefix = voice[:2]
    name = voice[3:].replace("_", " ").title()
    return f"{name} · {KOKORO_LANGUAGES.get(prefix, prefix)}"


def shipped_voices_dir() -> Path:
    return HERE / "voices"


def reference_voice_path(voice: str | None) -> Path | None:
    """Resolve a Chatterbox reference clip name or path. None means built-in."""
    name = str(voice or "").strip()
    if not name or name.lower() in ("default", "built-in", "builtin"):
        return None
    direct = Path(name).expanduser()
    if direct.is_file():
        return direct
    for folder in (VOICES_DIR, shipped_voices_dir()):
        for candidate in (folder / name, folder / f"{name}.wav"):
            if candidate.is_file():
                return candidate
    raise FileNotFoundError(f"Reference voice not found: {name}")


def list_voices(engine: str | None = None) -> list[dict]:
    """Voices the dashboard and CLI can offer for an engine."""
    engine = (engine or "auto").strip().lower()
    if engine not in ENGINE_CHOICES:
        engine = "auto"
    if engine == "auto":
        try:
            engine = resolve_engine("auto")
        except TTSError:
            engine = "sapi"
    if engine == "kokoro":
        return [
            {"id": voice, "label": _kokoro_label(voice), "group": KOKORO_LANGUAGES.get(voice[:2], "Other")}
            for voice in KOKORO_VOICES
        ]
    if engine == "chatterbox":
        voices = [{"id": "default", "label": "Built-in Turbo voice", "group": "Chatterbox Turbo"}]
        seen = set()
        for folder, group in ((VOICES_DIR, "Your voices"), (shipped_voices_dir(), "Included voices")):
            if not folder.is_dir():
                continue
            for path in sorted(folder.glob("*.wav")):
                if path.stem in seen:
                    continue
                seen.add(path.stem)
                label = path.stem.replace("_", " ").replace("-", " ").title()
                voices.append({"id": path.stem, "label": label, "group": group})
        return voices
    if engine == "piper":
        voices = []
        seen = set()
        env_model = os.environ.get("PIPER_MODEL", "")
        if env_model and Path(env_model).is_file():
            seen.add(Path(env_model).name)
            voices.append({"id": str(env_model), "label": Path(env_model).stem, "group": "Piper"})
        if PIPER_DIR.is_dir():
            for path in sorted(PIPER_DIR.glob("*.onnx")):
                if path.name in seen:
                    continue
                voices.append({"id": path.name, "label": path.stem, "group": "Piper"})
        return voices
    if engine == "sapi":
        voices = [{"id": "", "label": "System default voice", "group": "System"}]
        voices.extend({"id": name, "label": name, "group": "Installed voices"} for name in sapi_voices())
        return voices
    return []


def sapi_voices() -> list[str]:
    """Installed Windows SAPI voice names, or [] when they cannot be listed."""
    if os.name != "nt":
        return []
    script = (
        "Add-Type -AssemblyName System.Speech; "
        "(New-Object System.Speech.Synthesis.SpeechSynthesizer).GetInstalledVoices() | "
        "ForEach-Object { $_.VoiceInfo.Name }"
    )
    try:
        done = subprocess.run(
            [_powershell(), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
            **_no_window_kwargs(),
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if done.returncode != 0:
        return []
    return [line.strip() for line in done.stdout.splitlines() if line.strip()]


# ---- availability and engine selection ----


def worker_python() -> Path | None:
    """Interpreter of the Chatterbox Turbo worker venv, when installed."""
    override = os.environ.get("CHATTERBOX_PYTHON")
    if override and Path(override).is_file():
        return Path(override)
    for candidate in (
        CHATTERBOX_VENV / "Scripts" / "python.exe",
        CHATTERBOX_VENV / "bin" / "python",
    ):
        if candidate.is_file():
            return candidate
    return None


def kokoro_paths() -> tuple[Path, Path]:
    model = Path(os.environ.get("KOKORO_MODEL") or KOKORO_DIR / "kokoro-v1.0.onnx")
    voices = Path(os.environ.get("KOKORO_VOICES") or KOKORO_DIR / "voices-v1.0.bin")
    return model, voices


def _piper_command() -> str | None:
    override = os.environ.get("PIPER_CLI")
    if override and (Path(override).is_file() or shutil.which(override)):
        return override
    return shutil.which("piper") or shutil.which("piper.exe")


def availability() -> dict[str, bool]:
    """Which TTS engines look usable right now (cheap checks only)."""
    model, voices = kokoro_paths()
    return {
        "chatterbox": worker_python() is not None and TTS_WORKER.is_file(),
        "kokoro": (
            importlib.util.find_spec("kokoro_onnx") is not None
            and model.is_file()
            and voices.is_file()
        ),
        "piper": _piper_command() is not None,
        "sapi": (
            os.name == "nt"
            or sys.platform == "darwin"
            or bool(shutil.which("espeak-ng") or shutil.which("espeak"))
        ),
    }


def resolve_engine(engine: str | None = None) -> str:
    """Pick a concrete engine name from ``auto`` or an explicit choice."""
    choice = str(engine or "auto").strip().lower()
    if choice not in ENGINE_CHOICES:
        choice = "auto"
    available = availability()
    if choice == "auto":
        for name in AUTO_ORDER:
            if available.get(name):
                return name
        raise TTSError(
            "No local speech synthesizer is available. On Windows SAPI should work; "
            "else run `just speech setup` or install espeak-ng."
        )
    if not available.get(choice):
        detail = {
            "chatterbox": "Chatterbox Turbo is not installed (run `just speech setup`).",
            "kokoro": "Kokoro is not installed or its model files are missing (run `just speech setup`).",
            "piper": "Piper CLI not found on PATH (or set PIPER_CLI).",
            "sapi": "No system speech synthesizer is available on this platform.",
        }.get(choice, f"TTS engine {choice!r} is not available.")
        raise TTSError(detail)
    return choice


def _settings_values() -> dict:
    try:
        import settings as agent_settings

        return agent_settings.load_settings()
    except Exception:
        return {}


# ---- Chatterbox Turbo worker ----


def _log_tail(path: Path, limit: int = 500) -> str:
    try:
        data = path.read_bytes()[-4096:].decode("utf-8", "replace").strip()
    except OSError:
        return ""
    lines = [line for line in data.splitlines() if line.strip()]
    return lines[-1][:limit] if lines else ""


class _ChatterboxWorker:
    """One persistent ``tts_worker.py --engine chatterbox`` subprocess."""

    def __init__(self):
        self.lock = threading.RLock()
        self.proc: subprocess.Popen | None = None
        self.queue: queue.Queue | None = None
        self.log_path = DATA_DIR / "tts-worker.log"

    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def _start(self) -> None:
        python = worker_python()
        if python is None:
            raise TTSError("Chatterbox Turbo is not installed. Run `just speech setup`.")
        if not TTS_WORKER.is_file():
            raise TTSError(f"TTS worker script missing: {TTS_WORKER}")
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        env = os.environ.copy()
        env.setdefault("PYTHONUTF8", "1")
        env.setdefault("PYTHONIOENCODING", "utf-8")
        env.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
        env.setdefault("TQDM_DISABLE", "1")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        with self.log_path.open("ab", buffering=0) as log:
            log.write(f"\n--- start {time.strftime('%Y-%m-%d %H:%M:%S')} ---\n".encode())
            self.proc = subprocess.Popen(
                [str(python), "-u", str(TTS_WORKER), "--engine", "chatterbox"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=log,
                text=True,
                encoding="utf-8",
                bufsize=1,
                env=env,
                creationflags=flags,
            )
        self.queue = queue.Queue()
        proc, messages = self.proc, self.queue

        def reader() -> None:
            try:
                assert proc.stdout is not None
                for line in proc.stdout:
                    messages.put(line)
            except Exception:
                pass
            finally:
                messages.put(None)

        threading.Thread(target=reader, daemon=True, name="tts-worker-reader").start()

    def _kill(self) -> None:
        proc, self.proc = self.proc, None
        self.queue = None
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

    def request(self, payload: dict, timeout: float = 240.0) -> dict:
        deadline = time.monotonic() + timeout
        with self.lock:
            if not self.alive():
                self._kill()
                self._start()
            proc, messages = self.proc, self.queue
            assert proc is not None and messages is not None
            try:
                assert proc.stdin is not None
                proc.stdin.write(json.dumps(payload, separators=(",", ":")) + "\n")
                proc.stdin.flush()
            except (OSError, ValueError) as exc:
                self._kill()
                raise TTSError(f"Could not send to the Chatterbox worker: {exc}") from exc
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self._kill()
                    raise TTSError(f"Chatterbox worker timed out after {timeout:.0f} s")
                try:
                    line = messages.get(timeout=remaining)
                except queue.Empty:
                    self._kill()
                    raise TTSError(f"Chatterbox worker timed out after {timeout:.0f} s") from None
                if line is None:
                    tail = _log_tail(self.log_path)
                    self._kill()
                    raise TTSError(
                        "Chatterbox worker exited" + (f": {tail}" if tail else ".")
                    )
                line = line.strip()
                if not line:
                    continue
                try:
                    answer = json.loads(line)
                except ValueError:
                    continue
                if not answer.get("ok"):
                    raise TTSError(str(answer.get("error") or "Chatterbox synthesis failed"))
                return answer


_WORKER = _ChatterboxWorker()


def shutdown() -> None:
    """Stop the worker subprocess if this process started one."""
    _WORKER._kill()


atexit.register(shutdown)


def _synthesize_chatterbox(text: str, output: Path, voice: str | None, speed: float, timeout: float) -> dict:
    path = reference_voice_path(voice)
    payload = {
        "cmd": "synthesize",
        "text": text,
        "output": str(output.resolve()),
        "voice": str(path) if path is not None else "",
        "speed": float(speed or 1.0),
    }
    started = time.perf_counter()
    answer = _WORKER.request(payload, timeout=timeout)
    if not output.is_file() or output.stat().st_size < 44:
        raise TTSError("Chatterbox worker reported success but wrote no audio.")
    return {
        "engine": "chatterbox",
        "voice": path.stem if path is not None else "default",
        "device": answer.get("device", "unknown"),
        "load_seconds": answer.get("load_seconds"),
        "gen_seconds": round(float(answer.get("gen_seconds", time.perf_counter() - started)), 3),
        "duration": wav_seconds(output),
    }


def warmup(engine: str | None = None) -> dict:
    """Load the selected engine's model so the next reply is fast."""
    choice = resolve_engine(engine if engine is not None else _settings_values().get("tts_engine"))
    if choice == "chatterbox":
        started = time.perf_counter()
        answer = _WORKER.request({"cmd": "warmup"}, timeout=float(os.environ.get("CHATTERBOX_WARMUP_TIMEOUT", "300")))
        return {
            "engine": "chatterbox",
            "device": answer.get("device"),
            "load_seconds": answer.get("load_seconds"),
            "warmup_seconds": round(time.perf_counter() - started, 2),
        }
    if choice == "kokoro":
        started = time.perf_counter()
        _kokoro_model()
        return {"engine": "kokoro", "load_seconds": round(time.perf_counter() - started, 2)}
    return {"engine": choice, "load_seconds": 0.0}


# ---- Kokoro ----


_KOKORO_MODEL = None
_KOKORO_KEY = None
_KOKORO_LOCK = threading.Lock()


def _kokoro_model():
    global _KOKORO_MODEL, _KOKORO_KEY
    model_path, voices_path = kokoro_paths()
    key = (str(model_path), str(voices_path))
    with _KOKORO_LOCK:
        if _KOKORO_MODEL is not None and _KOKORO_KEY == key:
            return _KOKORO_MODEL
        try:
            from kokoro_onnx import Kokoro  # imported lazily: only when used
        except ImportError as exc:
            raise TTSError(
                "Kokoro TTS is not installed in the agent venv (run `just install`)."
            ) from exc
        if not (model_path.is_file() and voices_path.is_file()):
            raise TTSError(
                "Kokoro model files are missing. Run `just speech setup` to download them."
            )
        started = time.perf_counter()
        _KOKORO_MODEL = Kokoro(str(model_path), str(voices_path))
        _KOKORO_KEY = key
        _KOKORO_MODEL.load_seconds = round(time.perf_counter() - started, 2)
        return _KOKORO_MODEL


def _synthesize_kokoro(text: str, output: Path, voice: str | None, speed: float) -> dict:
    import numpy as np

    model = _kokoro_model()
    chosen = str(voice or "").strip() or DEFAULT_KOKORO_VOICE
    if chosen not in KOKORO_VOICES:
        chosen = DEFAULT_KOKORO_VOICE
    rate = max(0.5, min(2.0, float(speed or 1.0)))
    started = time.perf_counter()
    try:
        samples, sr = model.create(text, voice=chosen, speed=rate, lang="en-us")
    except Exception as exc:
        raise TTSError(f"Kokoro synthesis failed: {exc}") from exc
    pcm = np.clip(np.asarray(samples, dtype=np.float32) * 32767.0, -32768, 32767).astype("<i2").tobytes()
    write_wav(output, pcm, rate=int(sr), channels=1, width=2)
    return {
        "engine": "kokoro",
        "voice": chosen,
        "device": "cpu",
        "load_seconds": getattr(model, "load_seconds", None),
        "gen_seconds": round(time.perf_counter() - started, 3),
        "duration": wav_seconds(output),
    }


# ---- Piper (optional CLI) ----


def _piper_model(voice: str | None) -> Path:
    candidates: list[Path] = []
    name = str(voice or "").strip()
    if name:
        direct = Path(name).expanduser()
        if direct.is_file():
            return direct
        for folder in (PIPER_DIR, HERE / "voices", VOICES_DIR):
            for candidate in (folder / name, folder / f"{name}.onnx"):
                if candidate.is_file():
                    return candidate
    env_model = os.environ.get("PIPER_MODEL")
    if env_model and Path(env_model).is_file():
        candidates.append(Path(env_model))
    if PIPER_DIR.is_dir():
        candidates.extend(sorted(PIPER_DIR.glob("*.onnx")))
    if not candidates:
        raise TTSError(
            "No Piper voice model found. Put an .onnx voice in .data/models/piper or set PIPER_MODEL."
        )
    return candidates[0]


def _synthesize_piper(text: str, output: Path, voice: str | None, speed: float) -> dict:
    command = _piper_command()
    if not command:
        raise TTSError("Piper CLI not found on PATH (or set PIPER_CLI).")
    model = _piper_model(voice)
    rate = max(0.5, min(2.0, float(speed or 1.0)))
    args = [command, "--model", str(model), "--output_file", str(output)]
    if abs(rate - 1.0) > 1e-3:
        args += ["--length_scale", f"{1.0 / rate:.3f}"]
    started = time.perf_counter()
    try:
        done = subprocess.run(
            args,
            input=text,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
            **_no_window_kwargs(),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise TTSError(f"Could not run Piper: {exc}") from exc
    if done.returncode != 0 or not output.is_file() or output.stat().st_size < 44:
        detail = (done.stderr or done.stdout or "").strip()[:300]
        raise TTSError(f"Piper failed: {detail or f'exit code {done.returncode}'}")
    return {
        "engine": "piper",
        "voice": model.stem,
        "device": "cpu",
        "load_seconds": 0.0,
        "gen_seconds": round(time.perf_counter() - started, 3),
        "duration": wav_seconds(output),
    }


# ---- Windows SAPI / system voices ----


def _powershell() -> str:
    return shutil.which("powershell.exe") or shutil.which("powershell") or "powershell.exe"


def _sapi_rate(speed: float | None) -> str:
    """SAPI rate -10..10. Default follows the existing SAPI_RATE env (1)."""
    if speed is None or abs(float(speed) - 1.0) < 1e-6:
        return os.environ.get("SAPI_RATE", "1")
    return str(max(-10, min(10, int(round((float(speed) - 1.0) * 5)))))


def _synthesize_system(text: str, output: Path, voice: str | None, speed: float | None) -> dict:
    started = time.perf_counter()
    if os.name == "nt":
        text_file = output.with_suffix(".tts.txt")
        text_file.write_text(text, encoding="utf-8")
        env = os.environ.copy()
        env["SAPI_TEXT_FILE"] = str(text_file)
        env["SAPI_WAV_FILE"] = str(output)
        env["SAPI_RATE"] = _sapi_rate(speed)
        chosen = str(voice or "").strip() or os.environ.get("SAPI_VOICE", "")
        if chosen:
            env["SAPI_VOICE"] = chosen
        else:
            env.pop("SAPI_VOICE", None)
        try:
            done = subprocess.run(
                [
                    _powershell(),
                    "-NoLogo",
                    "-NoProfile",
                    "-NonInteractive",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-Command",
                    SAPI_SCRIPT,
                ],
                env=env,
                capture_output=True,
                text=True,
                timeout=90,
                check=False,
                **_no_window_kwargs(),
            )
        finally:
            try:
                text_file.unlink()
            except OSError:
                pass
        if done.returncode != 0 or not output.is_file() or output.stat().st_size < 44:
            detail = (done.stderr or done.stdout or "").strip()[:300]
            raise TTSError(f"Windows speech synthesis failed: {detail or 'unknown error'}")
        return {
            "engine": "sapi",
            "voice": chosen or "system default",
            "device": "system",
            "load_seconds": 0.0,
            "gen_seconds": round(time.perf_counter() - started, 3),
            "duration": wav_seconds(output),
        }
    if sys.platform == "darwin":
        subprocess.run(["say", "-o", str(output), "--", text], check=True, timeout=90)
    else:
        ran = False
        for command in (("espeak-ng", "-w", str(output), text), ("espeak", "-w", str(output), text)):
            if shutil.which(command[0]):
                subprocess.run(list(command), check=True, timeout=90)
                ran = True
                break
        if not ran:
            raise TTSError("No local speech synthesizer found. Install espeak-ng or run on Windows.")
    return {
        "engine": "sapi",
        "voice": "system default",
        "device": "system",
        "load_seconds": 0.0,
        "gen_seconds": round(time.perf_counter() - started, 3),
        "duration": wav_seconds(output),
    }


# ---- public synthesis API ----


def synthesize_with_info(
    text: str,
    output: Path,
    engine: str | None = None,
    voice: str | None = None,
    speed: float | None = None,
    timeout: float = 240.0,
) -> tuple[Path, dict]:
    """Write ``text`` as a spoken WAV at ``output``. Returns ``(path, info)``.

    ``engine``, ``voice`` and ``speed`` default to the shared settings
    (``tts_engine``, ``tts_voice``, ``tts_speed``). ``auto`` tries Chatterbox
    Turbo, Kokoro, Piper then the system voice, falling back if an engine fails.
    """
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    text = str(text or "").strip()
    if not text:
        raise ValueError("No text to speak")
    values = _settings_values()
    requested = str(
        engine if engine is not None else values.get("tts_engine") or "auto"
    ).strip().lower()
    if requested not in ENGINE_CHOICES:
        requested = "auto"
    chosen_voice = str(voice if voice is not None else values.get("tts_voice") or "").strip()
    raw_speed = speed if speed is not None else values.get("tts_speed", 1.0)
    try:
        speed_value = max(0.5, min(2.0, float(raw_speed)))
    except (TypeError, ValueError):
        speed_value = 1.0
    speakable = clean_text(text)

    available = availability()
    if requested == "auto":
        order = [name for name in AUTO_ORDER if available.get(name)]
        # With auto, a voice id picks its engine: Kokoro voices go to Kokoro and
        # Chatterbox reference clips go to Chatterbox Turbo first.
        if chosen_voice in KOKORO_VOICES and "kokoro" in order:
            order = ["kokoro"] + [name for name in order if name != "kokoro"]
        elif chosen_voice:
            try:
                if reference_voice_path(chosen_voice) is not None and "chatterbox" in order:
                    order = ["chatterbox"] + [name for name in order if name != "chatterbox"]
            except FileNotFoundError:
                pass
    else:
        order = [requested]
    if not order:
        raise TTSError("No local speech synthesizer is available. Run `just speech setup`.")

    errors: list[tuple[str, str]] = []
    for name in order:
        if not available.get(name):
            detail = {
                "chatterbox": "Chatterbox Turbo is not installed (run `just speech setup`).",
                "kokoro": "Kokoro is not installed or its model files are missing (run `just speech setup`).",
                "piper": "Piper CLI not found on PATH (or set PIPER_CLI).",
                "sapi": "No system speech synthesizer is available on this platform.",
            }.get(name, f"TTS engine {name!r} is not available.")
            errors.append((name, detail))
            continue
        try:
            if output.exists():
                output.unlink()
            call_voice = chosen_voice
            if name == "chatterbox":
                try:
                    reference_voice_path(chosen_voice)
                except FileNotFoundError:
                    if requested == "auto":
                        call_voice = ""  # use the built-in Turbo voice
                    else:
                        raise
                info = _synthesize_chatterbox(
                    speakable, output, call_voice, speed_value, timeout=float(os.environ.get("CHATTERBOX_TIMEOUT", str(timeout)))
                )
            elif name == "kokoro":
                if call_voice not in KOKORO_VOICES:
                    call_voice = DEFAULT_KOKORO_VOICE
                info = _synthesize_kokoro(speakable, output, call_voice, speed_value)
            elif name == "piper":
                info = _synthesize_piper(speakable, output, call_voice, speed_value)
            else:
                info = _synthesize_system(speakable, output, call_voice, speed_value)
            if not output.is_file() or output.stat().st_size < 44:
                raise TTSError(f"{name} wrote no audio.")
            info = dict(info)
            info["requested_engine"] = requested
            if errors:
                info["fallback_from"] = errors[0][0]
                info["fallback_error"] = errors[0][1]
            return output, info
        except Exception as exc:  # try the next engine when auto
            errors.append((name, f"{type(exc).__name__}: {exc}"))
            try:
                output.unlink(missing_ok=True)
            except OSError:
                pass
            if requested != "auto":
                break
    detail = "; ".join(f"{name}: {message}" for name, message in errors)
    raise TTSError(f"Local speech synthesis failed: {detail}")


def synthesize(text: str, output: Path) -> Path:
    """Write ``text`` as a spoken WAV at ``output``. Returns the path."""
    return synthesize_with_info(text, output)[0]


# ---- WAV helpers, playback, transcription ----


def wav_seconds(path: Path) -> float:
    """Duration of a PCM WAV file in seconds, or 0 when it cannot be read."""
    try:
        with wave.open(str(path), "rb") as audio:
            rate = audio.getframerate() or 0
            return audio.getnframes() / rate if rate else 0.0
    except (OSError, wave.Error, EOFError):
        return 0.0


def play_audio(path: Path) -> None:
    """Play a synthesized file on the default output device."""
    path = Path(path)
    if os.name == "nt":
        import winsound

        winsound.PlaySound(str(path), winsound.SND_FILENAME | winsound.SND_NODEFAULT)
        return
    if sys.platform == "darwin":
        subprocess.run(["afplay", str(path)], check=True, timeout=120)
        return
    for player in ("paplay", "aplay", "ffplay"):
        exe = shutil.which(player)
        if exe:
            args = [exe, str(path)]
            if player == "ffplay":
                args = [exe, "-nodisp", "-autoexit", "-loglevel", "quiet", str(path)]
            subprocess.run(args, check=True, timeout=120)
            return
    raise RuntimeError("No audio player found on PATH.")


def write_wav(path: Path, pcm: bytes, rate: int = 16000, channels: int = 1, width: int = 2) -> Path:
    """Write raw little-endian PCM as a WAV file."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as audio:
        audio.setnchannels(channels)
        audio.setsampwidth(width)
        audio.setframerate(rate)
        audio.writeframes(pcm)
    return path


def concat_wavs(paths, output: Path) -> Path:
    """Join PCM WAV segments with identical format into one WAV file."""
    files = [Path(path) for path in paths if Path(path).is_file()]
    if not files:
        raise ValueError("No audio segments to join.")
    with wave.open(str(files[0]), "rb") as first:
        channels = first.getnchannels()
        width = first.getsampwidth()
        rate = first.getframerate()
        comptype = first.getcomptype()
        frames = [first.readframes(first.getnframes())]
    for path in files[1:]:
        with wave.open(str(path), "rb") as audio:
            if (
                audio.getnchannels(),
                audio.getsampwidth(),
                audio.getframerate(),
                audio.getcomptype(),
            ) != (channels, width, rate, comptype):
                raise ValueError("Audio segments have different WAV formats.")
            frames.append(audio.readframes(audio.getnframes()))
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(output), "wb") as joined:
        joined.setnchannels(channels)
        joined.setsampwidth(width)
        joined.setframerate(rate)
        for chunk in frames:
            joined.writeframes(chunk)
    return output


def _whisper_command() -> list[str] | None:
    """Find the local Whisper CLI, including the current user's Python installs."""
    found = shutil.which("whisper")
    candidates = [Path(found)] if found else []
    local = os.environ.get("LOCALAPPDATA")
    if local:
        base = Path(local) / "Programs" / "Python"
        for python_dir in sorted(base.glob("Python3*"), reverse=True):
            for name in ("whisper.exe", "whisper"):
                candidates.append(python_dir / "Scripts" / name)
    for candidate in candidates:
        if candidate.is_file():
            return [str(candidate)]
    return None


def _faster_whisper_audio(path: Path):
    """Load a 16 kHz mono 16-bit PCM WAV as float32 samples for faster-whisper.

    This bypasses faster-whisper's own PyAV decoder, which can be incompatible
    with the PyAV version pinned for the upstream WebRTC helpers. Returns None
    when the file is not a format we can decode here (the CLI path handles it).
    """
    try:
        import numpy as np

        with wave.open(str(path), "rb") as audio:
            if audio.getsampwidth() != 2 or audio.getframerate() != 16000:
                return None
            channels = audio.getnchannels()
            frames = audio.readframes(audio.getnframes())
        samples = np.frombuffer(frames, dtype="<i2").astype("float32") / 32768.0
        if channels > 1:
            samples = samples.reshape(-1, channels).mean(axis=1)
        return samples
    except Exception:
        return None


DEFAULT_WHISPER_MODEL_GPU = "large-v3-turbo"
DEFAULT_WHISPER_MODEL_CPU = "small"
_CUDA_DLL_HANDLES = []
_CUDA_DLL_CHECKED = False


def _register_cuda_dll_dirs() -> None:
    """Expose pip-installed NVIDIA cuBLAS/cuDNN DLLs to CTranslate2 on Windows."""
    global _CUDA_DLL_CHECKED
    if os.name != "nt" or _CUDA_DLL_CHECKED:
        return
    _CUDA_DLL_CHECKED = True
    try:
        import sysconfig

        roots = []
        for key in ("purelib", "platlib"):
            path = sysconfig.get_paths().get(key)
            if path:
                roots.append(Path(path) / "nvidia")
        roots.append(Path(sys.prefix) / "Lib" / "site-packages" / "nvidia")
        seen = set()
        for root in roots:
            if not root.is_dir():
                continue
            for bin_dir in sorted(root.glob("*/bin")):
                marker = str(bin_dir)
                if marker in seen or not bin_dir.is_dir():
                    continue
                seen.add(marker)
                try:
                    _CUDA_DLL_HANDLES.append(os.add_dll_directory(marker))
                except (AttributeError, OSError):
                    pass
                os.environ["PATH"] = marker + os.pathsep + os.environ.get("PATH", "")
    except Exception:
        pass


def _cuda_device_count() -> int:
    try:
        import ctranslate2  # type: ignore

        return int(ctranslate2.get_cuda_device_count())
    except Exception:
        return 0


def _whisper_attempts(model: str | None = None):
    """Return ordered (model, device, compute_type) candidates for faster-whisper.

    ``WHISPER_MODEL`` picks an explicit model. Without it, auto mode uses
    ``large-v3-turbo`` on CUDA (the accuracy and latency sweet spot on a GPU)
    and ``small`` on CPU-only machines. ``WHISPER_DEVICE=cpu`` skips CUDA and
    ``WHISPER_COMPUTE_TYPE`` overrides the GPU compute type.
    """
    requested = (model or os.environ.get("WHISPER_MODEL") or "").strip()
    device_pref = (os.environ.get("WHISPER_DEVICE") or "auto").strip().lower()
    compute_pref = (os.environ.get("WHISPER_COMPUTE_TYPE") or "").strip()
    attempts = []
    if device_pref in ("auto", "cuda", "gpu"):
        _register_cuda_dll_dirs()
        if _cuda_device_count() > 0:
            gpu_model = requested or DEFAULT_WHISPER_MODEL_GPU
            gpu_types = [compute_pref] if compute_pref else ["float16", "int8_float16"]
            for ctype in gpu_types:
                attempts.append((gpu_model, "cuda", ctype))
    cpu_model = requested or DEFAULT_WHISPER_MODEL_CPU
    cpu_compute = compute_pref if compute_pref in ("int8", "float32", "int8_float32") else "int8"
    attempts.append((cpu_model, "cpu", cpu_compute))
    if cpu_model != DEFAULT_WHISPER_MODEL_CPU:
        attempts.append((DEFAULT_WHISPER_MODEL_CPU, "cpu", "int8"))
    unique = []
    for item in attempts:
        if item not in unique:
            unique.append(item)
    return unique


def warm_transcriber(model: str | None = None) -> bool:
    """Load the faster-whisper model into this process so the next STT is warm.

    Used by the persistent ``tts_cli.py serve`` worker at startup / prewarm so
    the first voice command does not pay the model load. Returns False when
    faster-whisper is unavailable or fails to load (the CLI fallback still
    works).
    """
    global _FASTER_MODEL, _FASTER_KEY, _FASTER_INFO, _FASTER_DISABLED
    if _FASTER_DISABLED:
        return False
    try:
        from faster_whisper import WhisperModel  # type: ignore
    except ImportError:
        _FASTER_DISABLED = True
        return False
    attempts = _whisper_attempts(model)
    with _FASTER_LOCK:
        for name, device, ctype in attempts:
            key = (name, device, ctype)
            if _FASTER_MODEL is not None and _FASTER_KEY == key:
                return True
            loaded = None
            try:
                loaded = WhisperModel(name, device=device, compute_type=ctype, local_files_only=True)
            except Exception:
                # A CPU model that is not cached yet may be downloaded on first
                # use; GPU candidates stay local-only so a missing cache never
                # blocks startup on a slow network.
                if device == "cpu" and os.environ.get("HF_HUB_OFFLINE", "").lower() not in ("1", "true"):
                    try:
                        loaded = WhisperModel(name, device=device, compute_type=ctype)
                    except Exception:
                        loaded = None
            if loaded is None:
                continue
            _FASTER_MODEL = loaded
            _FASTER_KEY = key
            _FASTER_INFO = {"model": name, "device": device, "compute_type": ctype}
            return True
        _FASTER_DISABLED = True
        return False


def transcriber_status() -> dict:
    """Describe the loaded faster-whisper model for diagnostics."""
    return {
        "model": _FASTER_INFO.get("model"),
        "device": _FASTER_INFO.get("device"),
        "compute_type": _FASTER_INFO.get("compute_type"),
        "disabled": bool(_FASTER_DISABLED),
    }


def transcribe_file(path: Path, model: str | None = None) -> str:
    """Transcribe a WAV/audio file using local Whisper (or faster-whisper when installed)."""
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(path)
    # faster-whisper is optional; it is not in the locked venv but may be installed
    # by a user. It keeps the model loaded in this process, so after the first call
    # a short utterance transcribes in a fraction of a second instead of reloading
    # the whisper CLI model (~4 s).
    global _FASTER_DISABLED
    if not _FASTER_DISABLED:
        samples = _faster_whisper_audio(path)
        if samples is not None and warm_transcriber(model):
            try:
                segments, _info = _FASTER_MODEL.transcribe(
                    samples,
                    language=(os.environ.get("WHISPER_LANGUAGE") or "en").strip() or "en",
                    task="transcribe",
                    beam_size=5,
                    best_of=5,
                    vad_filter=True,
                    condition_on_previous_text=False,
                    without_timestamps=True,
                )
                return " ".join(segment.text.strip() for segment in segments).strip()
            except Exception:
                # Missing model download, a broken optional install, etc.: fall
                # back to the whisper CLI so voice still works.
                _FASTER_DISABLED = True
    cli_model = (model or os.environ.get("WHISPER_MODEL") or "base").strip()
    command = _whisper_command()
    if not command:
        raise RuntimeError(
            "Local speech-to-text needs the whisper CLI (pip install openai-whisper) "
            "or faster-whisper in the agent venv."
        )
    with tempfile.TemporaryDirectory(prefix="oai-whisper-") as tmp:
        env = os.environ.copy()
        env.setdefault("PYTHONIOENCODING", "utf-8")
        done = subprocess.run(
            [
                *command,
                str(path),
                "--model",
                cli_model,
                "--output_format",
                "txt",
                "--output_dir",
                tmp,
                "--language",
                "en",
                "--fp16",
                "False",
                "--verbose",
                "False",
            ],
            env=env,
            capture_output=True,
            text=True,
            timeout=240,
            check=False,
            **_no_window_kwargs(),
        )
        transcript = Path(tmp) / f"{path.stem}.txt"
        if done.returncode == 0 and transcript.is_file():
            return transcript.read_text(encoding="utf-8", errors="replace").strip()
        detail = (done.stderr or done.stdout or "").strip().splitlines()
        raise RuntimeError(
            "Local speech-to-text failed: "
            + (detail[-1][:300] if detail else f"exit code {done.returncode}")
        )


_FASTER_MODEL = None
_FASTER_KEY = None
_FASTER_INFO = {}
_FASTER_DISABLED = False
_FASTER_LOCK = threading.Lock()


class Microphone:
    """Energy-based microphone capture that yields complete utterances.

    Blocks are 100 ms of 16 kHz mono int16. A short pre-roll keeps the start of
    the first word. The caller can mute the listener while speech is playing.
    """

    def __init__(self, on_utterance, threshold: float | None = None, sample_rate: int = 16000):
        self.on_utterance = on_utterance
        self.threshold = float(
            threshold if threshold is not None else os.environ.get("MIC_THRESHOLD", "350")
        )
        self.sample_rate = sample_rate
        self.block = sample_rate // 10  # 100 ms
        self.muted = False
        self.stream = None
        self.error = ""
        self._pre = []
        self._active = False
        self._buffer = bytearray()
        self._silence_blocks = 0
        self._voiced_blocks = 0

    def start(self) -> None:
        import sounddevice as sd  # imported lazily so typing-only sessions do not need audio

        try:
            self.stream = sd.InputStream(
                samplerate=self.sample_rate,
                channels=1,
                dtype="int16",
                blocksize=self.block,
                callback=self._callback,
            )
            self.stream.start()
        except Exception as exc:  # no device, permission, exclusive mode...
            self.stream = None
            self.error = f"{type(exc).__name__}: {exc}"

    def stop(self) -> None:
        stream, self.stream = self.stream, None
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass

    @staticmethod
    def _rms(pcm: bytes) -> float:
        import array
        import math

        samples = array.array("h")
        samples.frombytes(pcm[: len(pcm) // 2 * 2])
        if not samples:
            return 0.0
        return math.sqrt(sum(value * value for value in samples) / len(samples))

    def _callback(self, indata, frames, time_info, status) -> None:
        if self.muted:
            self._pre.clear()
            self._active = False
            self._buffer.clear()
            return
        pcm = bytes(indata)
        loud = self._rms(pcm) >= self.threshold
        if not self._active:
            self._pre.append(pcm)
            self._pre = self._pre[-4:]
            if loud:
                self._voiced_blocks += 1
                if self._voiced_blocks >= 2:
                    self._active = True
                    self._buffer = bytearray(b"".join(self._pre))
                    self._pre.clear()
                    self._silence_blocks = 0
            else:
                self._voiced_blocks = 0
            return
        self._buffer.extend(pcm)
        if loud:
            self._silence_blocks = 0
        else:
            self._silence_blocks += 1
        too_long = len(self._buffer) >= self.block * 150  # 15 seconds
        ended = self._silence_blocks >= 8 and len(self._buffer) >= self.block * 5
        if ended or too_long:
            audio = bytes(self._buffer)
            self._active = False
            self._buffer.clear()
            self._pre.clear()
            self._silence_blocks = 0
            self._voiced_blocks = 0
            if len(audio) >= self.block * 3:
                self.on_utterance(audio)
