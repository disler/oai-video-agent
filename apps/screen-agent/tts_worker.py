"""Persistent local TTS worker for Chatterbox Turbo.

``local_speech.py`` starts this script with the Chatterbox virtual environment
(``apps/screen-agent/.tts-venv``) and keeps it alive so the model loads once per
session. The protocol is one JSON object per line on stdin and one JSON object
per line on stdout:

    {"cmd": "ping"}
    {"cmd": "warmup"}
    {"cmd": "synthesize", "text": "...", "output": "C:/.../speech.wav", "voice": "nova"}

Library output and progress bars are redirected to stderr (``.data/tts-worker.log``)
so stdout carries only protocol responses. Voices are cached conditionals: the
built-in Turbo voice is the default, and any reference clip longer than five
seconds (shipped in ``voices/`` or uploaded to ``.data/voices/``) selects a
cloned voice.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))


def run_chatterbox(proto) -> int:
    state: dict = {
        "model": None,
        "device": None,
        "load_seconds": None,
        "default_conds": None,
        "conds": {},
    }

    def respond(payload: dict) -> None:
        proto.write(json.dumps(payload, separators=(",", ":")) + "\n")
        proto.flush()

    def ensure_model() -> None:
        if state["model"] is not None:
            return
        import torch
        from chatterbox.tts_turbo import ChatterboxTurboTTS

        device = os.environ.get("CHATTERBOX_DEVICE") or (
            "cuda" if torch.cuda.is_available() else "cpu"
        )
        print(f"loading Chatterbox Turbo on {device}", file=sys.stderr, flush=True)
        started = time.perf_counter()
        model = ChatterboxTurboTTS.from_pretrained(device=device)
        state["model"] = model
        state["device"] = device
        state["load_seconds"] = round(time.perf_counter() - started, 3)
        state["default_conds"] = model.conds
        state["conds"] = {}
        print(
            f"loaded Chatterbox Turbo in {state['load_seconds']}s on {device}",
            file=sys.stderr,
            flush=True,
        )

    def synthesize(req: dict) -> dict:
        import soundfile as sf

        text = str(req.get("text") or "").strip()
        if not text:
            raise ValueError("No text to synthesize")
        output = str(req.get("output") or "").strip()
        if not output:
            raise ValueError("No output path")
        voice = str(req.get("voice") or "").strip()
        ensure_model()
        model = state["model"]
        # Picking a voice only computes conditionals when that voice is new.
        key = voice or "__default__"
        conds = state["conds"]
        started = time.perf_counter()
        if key not in conds:
            if voice:
                reference = Path(voice)
                if not reference.is_file():
                    raise FileNotFoundError(f"Reference voice not found: {reference}")
                model.prepare_conditionals(str(reference))
                conds[key] = model.conds
            else:
                conds[key] = state["default_conds"]
        model.conds = conds[key]
        wav = model.generate(text)
        gen_seconds = time.perf_counter() - started
        target = Path(output)
        target.parent.mkdir(parents=True, exist_ok=True)
        sf.write(
            str(target),
            wav.squeeze(0).detach().cpu().numpy(),
            model.sr,
            subtype="PCM_16",
        )
        return {
            "ok": True,
            "engine": "chatterbox",
            "device": state["device"],
            "load_seconds": state["load_seconds"],
            "gen_seconds": round(gen_seconds, 3),
            "sample_rate": model.sr,
            "samples": int(wav.shape[-1]),
            "voice": Path(voice).stem if voice else "default",
        }

    def warmup() -> dict:
        ensure_model()
        model = state["model"]
        model.conds = state["default_conds"]
        started = time.perf_counter()
        # One short generation warms CUDA kernels and the watermarker so the
        # first real reply does not pay the ~15 s first-call cost.
        model.generate("Ready.")
        state["conds"]["__default__"] = state["default_conds"]
        return {
            "ok": True,
            "engine": "chatterbox",
            "device": state["device"],
            "load_seconds": state["load_seconds"],
            "warmup_seconds": round(time.perf_counter() - started, 3),
        }

    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            request = json.loads(line)
        except ValueError as exc:
            respond({"ok": False, "error": f"Invalid JSON request: {exc}"})
            continue
        command = request.get("cmd") if isinstance(request, dict) else None
        try:
            if command == "synthesize":
                respond(synthesize(request))
            elif command == "warmup":
                respond(warmup())
            elif command == "ping":
                respond(
                    {
                        "ok": True,
                        "engine": "chatterbox",
                        "device": state["device"],
                        "loaded": state["model"] is not None,
                    }
                )
            else:
                respond({"ok": False, "error": f"Unknown command: {command!r}"})
        except Exception as exc:  # report the error, keep the worker alive
            traceback.print_exc(file=sys.stderr)
            respond({"ok": False, "error": f"{type(exc).__name__}: {exc}"})
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Persistent local TTS worker.")
    parser.add_argument("--engine", default="chatterbox", choices=("chatterbox",))
    args = parser.parse_args()
    proto = sys.stdout
    # Keep library prints and progress bars off the protocol stream.
    sys.stdout = sys.stderr
    try:
        return run_chatterbox(proto)
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
