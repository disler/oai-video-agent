import os
import sys
from pathlib import Path

import httpx

from local_speech import transcribe_file


def transcribe(source: Path, output: Path):
    """Transcribe ``source`` into ``output``.

    Uses ElevenLabs when ELEVENLABS_API_KEY is set. Otherwise falls back to the
    free local Whisper CLI (or faster-whisper when installed).
    """
    key = os.getenv("ELEVENLABS_API_KEY")
    source = Path(source)
    output = Path(output)
    if source.resolve() == output.resolve():
        raise SystemExit("Choose a separate transcript file")
    if key:
        with source.open("rb") as audio:
            response = httpx.post(
                "https://api.elevenlabs.io/v1/speech-to-text",
                headers={"xi-api-key": key},
                files={"file": (source.name, audio)},
                data={"model_id": "scribe_v2"},
                timeout=120,
            )
        response.raise_for_status()
        text = response.json()["text"].strip()
    else:
        try:
            text = transcribe_file(source).strip()
        except (RuntimeError, FileNotFoundError) as exc:
            raise SystemExit(f"Local transcription failed: {exc}")
    if not text:
        raise SystemExit("No speech detected")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(text + "\n", encoding="utf-8")
    print(output, text)


if __name__ == "__main__":
    transcribe(*map(Path, sys.argv[1:]))
