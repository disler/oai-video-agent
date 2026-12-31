"""Command line, diagnostics and JSON-line server for local speech engines.

Run with the agent venv (``uv run --locked python tts_cli.py ...``):

    doctor [--json]                 engines, models, selected voice, devices
    voices [--engine ENGINE]        voice ids the dashboard can offer
    say TEXT OUT [--engine E] [--voice V] [--speed S]
    bench [--engine E ...]          latency / real-time factor table
    serve                           JSON-line worker used by the dashboard

``serve`` keeps models loaded between preview requests: one JSON request per
line on stdin, one JSON response per line on stdout. Library output is sent to
stderr so stdout stays a clean protocol stream.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import local_speech  # noqa: E402

BENCH_TEXTS = (
    "The screen shows a terminal and a browser. Everything is running locally on your machine.",
    "Done. I saved the note and started a pi agent to check the tests.",
    "I found the issue: the gateway is offline, so I switched to the best free router and retried the request.",
)


def doctor() -> dict:
    available = local_speech.availability()
    try:
        auto = local_speech.resolve_engine("auto")
        auto_error = ""
    except Exception as exc:
        auto = ""
        auto_error = f"{type(exc).__name__}: {exc}"
    model, voices = local_speech.kokoro_paths()
    worker = local_speech.worker_python()
    values = local_speech._settings_values()
    return {
        "ok": bool(auto),
        "platform": sys.platform,
        "python": sys.version.split()[0],
        "available": available,
        "auto_engine": auto,
        "auto_error": auto_error,
        "settings": {
            "tts_engine": values.get("tts_engine", "auto"),
            "tts_voice": values.get("tts_voice", ""),
            "tts_speed": values.get("tts_speed", 1.0),
        },
        "chatterbox": {
            "available": available["chatterbox"],
            "venv_python": str(worker) if worker else None,
            "worker": str(local_speech.TTS_WORKER),
            "device_default": os.environ.get("CHATTERBOX_DEVICE") or "auto (cuda when available)",
            "log": str(local_speech.DATA_DIR / "tts-worker.log"),
        },
        "kokoro": {
            "available": available["kokoro"],
            "model": str(model),
            "model_exists": model.is_file(),
            "voices": str(voices),
            "voices_exists": voices.is_file(),
            "voice_count": len(local_speech.KOKORO_VOICES),
        },
        "piper": {"available": available["piper"], "cli": local_speech._piper_command()},
        "sapi": {"available": available["sapi"], "voices": local_speech.sapi_voices()},
    }


def _print_doctor(info: dict) -> None:
    print(f"Local speech doctor ({info['platform']}, Python {info['python']})")
    print(f"  auto engine: {info['auto_engine'] or 'none'} {('- ' + info['auto_error']) if info['auto_error'] else ''}".rstrip())
    print(f"  settings:    engine={info['settings']['tts_engine']} voice={info['settings']['tts_voice'] or '(default)'} speed={info['settings']['tts_speed']}")
    for name in local_speech.AUTO_ORDER:
        state = "ready" if info["available"].get(name) else "unavailable"
        print(f"  {name:<11} {state}")
    cb = info["chatterbox"]
    if cb["available"]:
        print(f"              venv: {cb['venv_python']}")
        print(f"              log:  {cb['log']}")
    ko = info["kokoro"]
    print(f"              kokoro model: {'yes' if ko['model_exists'] else 'MISSING'} ({ko['model']})")
    if info["sapi"]["voices"]:
        print(f"              SAPI voices: {', '.join(info['sapi']['voices'])}")


def cmd_say(args) -> int:
    output = Path(args.output)
    started = time.perf_counter()
    path, info = local_speech.synthesize_with_info(
        args.text,
        output,
        engine=args.engine,
        voice=args.voice if args.voice is not None else None,
        speed=args.speed if args.speed is not None else None,
    )
    payload = {"ok": True, "path": str(path), "wall_seconds": round(time.perf_counter() - started, 3), **info}
    if args.json:
        print(json.dumps(payload))
    else:
        print(
            f"{path}  engine={info.get('engine')} voice={info.get('voice')} "
            f"gen={info.get('gen_seconds')}s audio={info.get('duration', 0):.2f}s"
        )
    return 0


def cmd_transcribe(args) -> int:
    source = Path(args.path)
    if not source.is_file():
        raise FileNotFoundError(f"Audio file not found: {source}")
    started = time.perf_counter()
    text = local_speech.transcribe_file(source, args.model or None)
    status = local_speech.transcriber_status()
    payload = {
        "ok": True,
        "path": str(source),
        "text": text,
        "model": status.get("model") or args.model or os.environ.get("WHISPER_MODEL") or "base",
        "device": status.get("device"),
        "seconds": round(time.perf_counter() - started, 3),
    }
    if args.json:
        print(json.dumps(payload))
    else:
        print(text)
    return 0


def cmd_voices(args) -> int:
    voices = local_speech.list_voices(args.engine)
    if args.json:
        print(json.dumps({"ok": True, "engine": args.engine, "voices": voices}))
    else:
        for voice in voices:
            print(f"{voice['id'] or '(default)':<20} {voice['group']:<22} {voice['label']}")
    return 0


def _sapi_rate(speed: float) -> str:
    return local_speech._sapi_rate(speed)


def run_bench(engines: list[str], repeats: int = 1, voice: str | None = None) -> dict:
    results = []
    for engine in engines:
        if not local_speech.availability().get(engine):
            results.append({"engine": engine, "available": False})
            continue
        entry: dict = {"engine": engine, "available": True, "texts": []}
        try:
            started = time.perf_counter()
            warm = local_speech.warmup(engine)
            entry["warmup"] = dict(warm, wall_seconds=round(time.perf_counter() - started, 3))
        except Exception as exc:
            entry["warmup_error"] = f"{type(exc).__name__}: {exc}"
        for index, text in enumerate(BENCH_TEXTS):
            for _ in range(max(1, repeats)):
                started = time.perf_counter()
                try:
                    path, info = local_speech.synthesize_with_info(
                        text, Path(f".data/bench-{engine}-{index}.wav"), engine=engine, voice=voice
                    )
                    wall = time.perf_counter() - started
                    duration = local_speech.wav_seconds(path)
                    entry["texts"].append(
                        {
                            "index": index,
                            "wall_seconds": round(wall, 3),
                            "duration": round(duration, 3),
                            "rtf": round(wall / duration, 3) if duration else None,
                            "gen_seconds": info.get("gen_seconds"),
                            "voice": info.get("voice"),
                            "device": info.get("device"),
                        }
                    )
                    try:
                        path.unlink()
                    except OSError:
                        pass
                except Exception as exc:
                    entry["texts"].append({"index": index, "error": f"{type(exc).__name__}: {exc}"})
        ok = [t for t in entry["texts"] if "wall_seconds" in t]
        if ok:
            entry["mean_wall_seconds"] = round(sum(t["wall_seconds"] for t in ok) / len(ok), 3)
            entry["mean_rtf"] = round(sum(t["rtf"] for t in ok if t["rtf"] is not None) / len(ok), 3)
            entry["mean_duration"] = round(sum(t["duration"] for t in ok) / len(ok), 3)
        results.append(entry)
    return {"ok": True, "results": results}


def cmd_bench(args) -> int:
    engines = args.engine or [e for e in local_speech.AUTO_ORDER if local_speech.availability().get(e)]
    payload = run_bench(engines, repeats=args.repeats, voice=args.voice)
    if args.json:
        print(json.dumps(payload, indent=2))
        return 0
    print("| Engine | Warmup / load | Mean wall | Mean audio | RTF | Voice | Device |")
    print("|---|---|---|---|---|---|---|")
    for entry in payload["results"]:
        if not entry.get("available"):
            print(f"| {entry['engine']} | unavailable | | | | | |")
            continue
        warm = entry.get("warmup", {})
        warm_text = ""
        if warm:
            parts = []
            for key in ("load_seconds", "warmup_seconds", "wall_seconds"):
                if warm.get(key) is not None:
                    parts.append(f"{key.replace('_seconds', '')} {warm[key]:.2f}s")
            warm_text = ", ".join(parts)
        voice = next((t.get("voice") for t in entry["texts"] if t.get("voice")), "-")
        device = next((t.get("device") for t in entry["texts"] if t.get("device")), "-")
        print(
            f"| {entry['engine']} | {warm_text or '-'} | {entry.get('mean_wall_seconds', '-')} s | "
            f"{entry.get('mean_duration', '-')} s | {entry.get('mean_rtf', '-')} | {voice} | {device} |"
        )
    return 0


def serve() -> int:
    """JSON-line server used by the dashboard for voice previews."""
    proto = sys.stdout
    sys.stdout = sys.stderr  # keep library output off the protocol stream

    def respond(payload: dict) -> None:
        proto.write(json.dumps(payload, separators=(",", ":")) + "\n")
        proto.flush()

    # Prewarm local Whisper (faster-whisper) in the background so the first
    # transcription request is warm instead of paying the model load.
    def _preload_transcriber() -> None:
        try:
            local_speech.warm_transcriber()
        except Exception:
            pass

    threading.Thread(target=_preload_transcriber, daemon=True, name="whisper-preload").start()

    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            request = json.loads(line)
        except ValueError as exc:
            respond({"ok": False, "error": f"Invalid JSON request: {exc}"})
            continue
        if not isinstance(request, dict):
            respond({"ok": False, "error": "Request must be a JSON object."})
            continue
        command = request.get("cmd")
        try:
            if command == "ping":
                respond({"ok": True, "auto_engine": doctor()["auto_engine"], "pid": os.getpid()})
            elif command == "doctor":
                respond({"ok": True, **doctor()})
            elif command == "voices":
                respond({"ok": True, "engine": request.get("engine", "auto"), "voices": local_speech.list_voices(request.get("engine"))})
            elif command == "warmup":
                info = local_speech.warmup(request.get("engine"))
                respond({"ok": True, **info})
            elif command == "warm":
                model = request.get("model") or os.environ.get("WHISPER_MODEL") or None
                started = time.perf_counter()
                warmed = local_speech.warm_transcriber(model)
                status = local_speech.transcriber_status()
                respond(
                    {
                        "ok": True,
                        "warmed": bool(warmed),
                        "model": status.get("model") or model or "",
                        "device": status.get("device"),
                        "compute_type": status.get("compute_type"),
                        "seconds": round(time.perf_counter() - started, 3),
                    }
                )
            elif command == "transcribe":
                source = request.get("path")
                if not isinstance(source, str) or not Path(source).is_file():
                    raise ValueError("path must be an existing audio file")
                model = request.get("model") or os.environ.get("WHISPER_MODEL") or None
                started = time.perf_counter()
                text = local_speech.transcribe_file(Path(source), model)
                status = local_speech.transcriber_status()
                respond(
                    {
                        "ok": True,
                        "text": text,
                        "model": status.get("model") or model or "base",
                        "device": status.get("device"),
                        "seconds": round(time.perf_counter() - started, 3),
                    }
                )
            elif command == "synthesize":
                text = request.get("text")
                output = request.get("output")
                if not isinstance(text, str) or not text.strip():
                    raise ValueError("text must be a non-empty string")
                if not isinstance(output, str) or not output.strip():
                    raise ValueError("output must be a path")
                path, info = local_speech.synthesize_with_info(
                    text,
                    Path(output),
                    engine=request.get("engine"),
                    voice=request.get("voice"),
                    speed=request.get("speed"),
                )
                respond({"ok": True, "path": str(path), **info})
            elif command == "shutdown":
                respond({"ok": True})
                break
            else:
                respond({"ok": False, "error": f"Unknown command: {command!r}"})
        except Exception as exc:
            respond({"ok": False, "error": f"{type(exc).__name__}: {exc}"})
    local_speech.shutdown()
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Local speech diagnostics and worker.")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("doctor", help="show available engines and models")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=lambda a: _doctor(a))

    p = sub.add_parser("voices", help="list voices for an engine")
    p.add_argument("--engine", default="auto")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_voices)

    p = sub.add_parser("transcribe", help="transcribe an audio file locally with Whisper")
    p.add_argument("path")
    p.add_argument("--model", default=None)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_transcribe)

    p = sub.add_parser("say", help="synthesize text to a WAV file")
    p.add_argument("text")
    p.add_argument("output")
    p.add_argument("--engine", default=None)
    p.add_argument("--voice", default=None)
    p.add_argument("--speed", type=float, default=None)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_say)

    p = sub.add_parser("bench", help="benchmark engines on fixed sentences")
    p.add_argument("--engine", action="append", choices=list(local_speech.AUTO_ORDER))
    p.add_argument("--repeats", type=int, default=1)
    p.add_argument("--voice", default=None)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_bench)

    p = sub.add_parser("serve", help="run the JSON-line preview worker")
    p.set_defaults(func=lambda a: serve())

    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except Exception as exc:
        if getattr(args, "json", False):
            print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}))
        else:
            print(f"error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


def _doctor(args) -> int:
    info = doctor()
    if args.json:
        print(json.dumps(info, indent=2))
    else:
        _print_doctor(info)
    return 0 if info["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
