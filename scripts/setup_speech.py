"""Install the optional local speech models used by the screen agent.

Run from the repository root with any Python 3.10+:

    python scripts\\setup_speech.py            # Kokoro files + Chatterbox Turbo venv
    python scripts\\setup_speech.py --warmup   # also load and warm Chatterbox once
    python scripts\\setup_speech.py --cpu      # force CPU PyTorch (no NVIDIA GPU)
    python scripts\\setup_speech.py --force    # rebuild the Chatterbox venv

What it sets up:

* Kokoro-82M files in ``apps/screen-agent/.data/models/kokoro/`` (downloaded from
  the kokoro-onnx GitHub release). The ``kokoro-onnx`` Python package itself is a
  regular agent dependency (installed by ``just install``).
* A dedicated ``apps/screen-agent/.tts-venv`` with PyTorch 2.6 (CUDA 12.4 on
  Windows/Linux with an NVIDIA GPU, CPU otherwise) and Chatterbox Turbo
  (``chatterbox-tts==0.1.7`` with the minimal inference dependencies). Keeping it
  separate keeps the main agent venv small and avoids dependency conflicts.

The script is idempotent: completed pieces are skipped on the next run.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "apps" / "screen-agent"
DATA = APP / ".data"
KOKORO_DIR = DATA / "models" / "kokoro"
TTS_VENV = APP / ".tts-venv"
MARKER = TTS_VENV / ".gpt-live-tts.json"

KOKORO_FILES = {
    "kokoro-v1.0.onnx": (
        "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.1/kokoro-v1.0.onnx",
        300_000_000,
    ),
    "voices-v1.0.bin": (
        "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.1/voices-v1.0.bin",
        25_000_000,
    ),
}

CHATTERBOX_DEPS = [
    "numpy<2.0.0,>=1.24.0",
    "librosa==0.11.0",
    "s3tokenizer",
    "transformers==5.2.0",
    "diffusers==0.29.0",
    "resemble-perth>=1.0.0",
    "conformer==0.3.2",
    "safetensors==0.5.3",
    "pyloudnorm",
    "omegaconf",
    "huggingface_hub",
    "soundfile",
]
MARKER_VERSION = 1


def log(message: str) -> None:
    print(f"[speech setup] {message}", flush=True)


def run(command: list[str], cwd: Path | None = None, env: dict | None = None) -> int:
    log("$ " + " ".join(command))
    proc = subprocess.run(command, cwd=str(cwd) if cwd else None, env=env)
    if proc.returncode != 0:
        raise SystemExit(f"command failed with exit code {proc.returncode}: {' '.join(command)}")
    return proc.returncode


def find_uv() -> str:
    uv = shutil.which("uv")
    if not uv:
        raise SystemExit("uv is required (https://docs.astral.sh/uv/). Install it and rerun.")
    return uv


def has_nvidia() -> bool:
    if shutil.which("nvidia-smi"):
        return True
    for candidate in (
        Path(r"C:\Windows\System32\nvidia-smi.exe"),
        Path("/usr/lib/wsl/lib/nvidia-smi"),
    ):
        if candidate.is_file():
            return True
    return False


def ensure_agent_venv(uv: str) -> Path:
    python = APP / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if not python.is_file():
        log("syncing the agent venv with uv")
        run([uv, "sync", "--locked", "--python", "3.12"], cwd=APP)
    else:
        log(f"agent venv present: {python}")
    return python


def download_file(url: str, target: Path, minimum: int) -> None:
    if target.is_file() and target.stat().st_size >= minimum:
        log(f"already downloaded: {target.name} ({target.stat().st_size / 1e6:.0f} MB)")
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_suffix(target.suffix + ".part")
    log(f"downloading {target.name} ...")
    started = time.perf_counter()
    with urllib.request.urlopen(url, timeout=120) as response, partial.open("wb") as out:
        total = int(response.headers.get("Content-Length") or 0)
        done = 0
        last = 0.0
        while True:
            chunk = response.read(1 << 20)
            if not chunk:
                break
            out.write(chunk)
            done += len(chunk)
            now = time.perf_counter()
            if now - last > 2.0:
                last = now
                pct = f"{done / total * 100:5.1f}%" if total else f"{done / 1e6:.0f} MB"
                log(f"  {target.name}: {pct} ({done / 1e6:.0f} MB)")
    if partial.stat().st_size < minimum:
        partial.unlink(missing_ok=True)
        raise SystemExit(f"download looks incomplete: {url}")
    partial.replace(target)
    log(f"downloaded {target.name} in {time.perf_counter() - started:.0f}s")


def setup_kokoro() -> None:
    for name, (url, minimum) in KOKORO_FILES.items():
        download_file(url, KOKORO_DIR / name, minimum)


def torch_index(cpu: bool) -> str | None:
    if sys.platform == "darwin":
        return None  # default PyPI wheels provide MPS on macOS
    if cpu or not has_nvidia():
        return "https://download.pytorch.org/whl/cpu"
    return "https://download.pytorch.org/whl/cu124"


def setup_chatterbox(uv: str, force: bool, cpu: bool) -> None:
    python = TTS_VENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    index = torch_index(cpu)
    desired = {"version": MARKER_VERSION, "torch_index": index or "pypi"}
    if python.is_file() and MARKER.is_file() and not force:
        try:
            current = json.loads(MARKER.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            current = {}
        if current == desired:
            log(f"Chatterbox Turbo venv already set up ({python})")
            return
    if force and TTS_VENV.exists():
        log("removing existing .tts-venv (--force)")
        shutil.rmtree(TTS_VENV, ignore_errors=True)
    log("creating the Chatterbox Turbo venv (PyTorch 2.6 + chatterbox-tts 0.1.7)")
    if not python.is_file():
        run([uv, "venv", "--python", "3.12", str(TTS_VENV)])
    torch_cmd = [uv, "pip", "install", "--python", str(python)]
    if index:
        torch_cmd += ["--index-url", index]
    torch_cmd += ["torch==2.6.0", "torchaudio==2.6.0"]
    run(torch_cmd)
    run([uv, "pip", "install", "--python", str(python), "--no-deps", "chatterbox-tts==0.1.7"])
    run([uv, "pip", "install", "--python", str(python), *CHATTERBOX_DEPS])
    # A tiny import check catches missing packages before the first session.
    log("verifying imports ...")
    run(
        [
            str(python),
            "-c",
            "import torch, torchaudio, soundfile; "
            "from chatterbox.tts_turbo import ChatterboxTurboTTS; "
            "print('torch', torch.__version__, 'cuda', torch.cuda.is_available())",
        ]
    )
    MARKER.write_text(json.dumps(desired, indent=2), encoding="utf-8")
    log("Chatterbox Turbo venv ready")


def warmup(python: Path) -> None:
    log("warming Chatterbox Turbo (first run downloads ~2 GB of model weights and takes ~1 minute)")
    uv = find_uv()
    code = (
        "import sys; sys.path.insert(0, r'%s'); import local_speech; "
        "print(local_speech.warmup('chatterbox'))" % APP
    )
    env = os.environ.copy()
    env.setdefault("PYTHONUTF8", "1")
    run([str(python), "-c", code], cwd=APP, env=env)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Set up local TTS engines (Kokoro + Chatterbox Turbo).")
    parser.add_argument("--force", action="store_true", help="rebuild the Chatterbox venv")
    parser.add_argument("--cpu", action="store_true", help="install CPU PyTorch even with an NVIDIA GPU")
    parser.add_argument("--skip-kokoro", action="store_true")
    parser.add_argument("--skip-chatterbox", action="store_true")
    parser.add_argument("--warmup", action="store_true", help="load and warm Chatterbox after setup")
    args = parser.parse_args(argv)
    uv = find_uv()
    agent_python = ensure_agent_venv(uv)
    if not args.skip_kokoro:
        setup_kokoro()
    if not args.skip_chatterbox:
        setup_chatterbox(uv, args.force, args.cpu)
    if args.warmup:
        warmup(agent_python)
    log("done. Check with: just speech doctor")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
