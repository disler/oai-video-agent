"""Windows screen stream helper for ``media.Feed``.

Writes the same 4-byte length-prefixed JPEG records as the macOS ``screen.swift``
helper, so the rest of the app (Feed, restart logic, capture backpressure) does
not need a separate code path. Uses Pillow's ImageGrab on the primary display.

Usage: python screen_windows.py [fps]
"""

from __future__ import annotations

import io
import sys
import time

from PIL import ImageGrab


def frames(fps: float):
    interval = 1.0 / max(0.1, fps)
    while True:
        began = time.monotonic()
        try:
            image = ImageGrab.grab(all_screens=False)
            buffer = io.BytesIO()
            image.convert("RGB").save(buffer, "JPEG", quality=82)
            data = buffer.getvalue()
        except Exception as exc:  # noqa: BLE001 - reported to Feed.stderr
            print(f"Screen capture failed: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
            raise SystemExit(1)
        sys.stdout.buffer.write(len(data).to_bytes(4, "big") + data)
        sys.stdout.buffer.flush()
        time.sleep(max(0.0, interval - (time.monotonic() - began)))


if __name__ == "__main__":
    try:
        rate = float(sys.argv[1]) if len(sys.argv) > 1 else 2.0
    except ValueError:
        rate = 2.0
    try:
        frames(rate)
    except KeyboardInterrupt:
        pass
