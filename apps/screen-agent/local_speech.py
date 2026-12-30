"""Local speech for Windows (and small POSIX fallbacks).

The upstream app uses GPT-Live's own voice and ElevenLabs prompt files. Neither
is available without a paid key and OmniRoute has no free TTS/STT endpoint, so
the local loop uses:

* Text to speech: Windows SAPI through PowerShell ``System.Speech``. Output is a
  normal WAV file, played with the standard library ``winsound`` module.
* Speech to text: the local ``whisper`` CLI with a cached model (tiny/base/small).
  ``faster-whisper`` is used instead when it is importable in the active venv.
  Both paths are local and free.

Everything here is synchronous and called through ``asyncio.to_thread`` by the
session.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

HERE = Path(__file__).resolve().parent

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


def _powershell() -> str:
    return shutil.which("powershell.exe") or shutil.which("powershell") or "powershell.exe"


def synthesize(text: str, output: Path) -> Path:
    """Write ``text`` as a spoken WAV/AIFF file at ``output``. Returns the path."""
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    text = str(text or "").strip()
    if not text:
        raise ValueError("No text to speak")
    if output.exists():
        output.unlink()
    if os.name == "nt":
        text_file = output.with_suffix(".tts.txt")
        text_file.write_text(text, encoding="utf-8")
        env = os.environ.copy()
        env["SAPI_TEXT_FILE"] = str(text_file)
        env["SAPI_WAV_FILE"] = str(output)
        env.setdefault("SAPI_RATE", "1")
        if os.environ.get("SAPI_VOICE"):
            env["SAPI_VOICE"] = os.environ["SAPI_VOICE"]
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
            )
        finally:
            try:
                text_file.unlink()
            except OSError:
                pass
        if done.returncode != 0 or not output.is_file() or output.stat().st_size < 44:
            detail = (done.stderr or done.stdout or "").strip()[:300]
            raise RuntimeError(f"Windows speech synthesis failed: {detail or 'unknown error'}")
        return output
    if sys.platform == "darwin":
        subprocess.run(["say", "-o", str(output), "--", text], check=True, timeout=90)
        return output
    for command in (("espeak-ng", "-w", str(output), text), ("espeak", "-w", str(output), text)):
        if shutil.which(command[0]):
            subprocess.run(list(command), check=True, timeout=90)
            return output
    raise RuntimeError("No local speech synthesizer found. Install espeak-ng or run on Windows.")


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


def transcribe_file(path: Path, model: str | None = None) -> str:
    """Transcribe a WAV/audio file using local Whisper (or faster-whisper when installed)."""
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(path)
    model = model or os.environ.get("WHISPER_MODEL", "base")
    # faster-whisper is optional; it is not in the locked venv but may be installed
    # by a user. It accepts a file path directly, so no numpy is required here.
    try:
        from faster_whisper import WhisperModel  # type: ignore

        global _FASTER_MODEL, _FASTER_MODEL_NAME
        if _FASTER_MODEL is None or _FASTER_MODEL_NAME != model:
            _FASTER_MODEL = WhisperModel(model, device="cpu", compute_type="int8")
            _FASTER_MODEL_NAME = model
        segments, _info = _FASTER_MODEL.transcribe(str(path), language="en", vad_filter=True)
        return " ".join(segment.text.strip() for segment in segments).strip()
    except ImportError:
        pass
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
                model,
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
_FASTER_MODEL_NAME = None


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
