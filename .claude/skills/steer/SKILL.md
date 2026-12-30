---
name: steer
description: Operate this computer (macOS or Windows) through screenshots, mouse and keyboard events, windows and clipboard. Use for any task that involves apps, windows or anything on screen.
---

# Steer

Use Steer to observe and operate the user's computer. The backend depends on the OS: **macOS** uses the `steer` Swift binary; **Windows** uses the Python helper `apps/steer/steer_windows.py`. Follow the section for the current OS. On both platforms, observe first, take one action, then capture and verify the result before the next dependent action. `ok: true` means the event was dispatched; it does not prove the intended UI changed.

## macOS

Use Steer to observe and operate this Mac. It requires macOS 14+ and uses ScreenCaptureKit.

The binary is `apps/steer/.build/release/steer` in this repository, whose root is three folders above this skill's folder. Every `steer` command below means that binary, so call it by its absolute path. If it does not exist, run `swift build -c release --package-path <repository root>/apps/steer`.

### Check capabilities

Run `steer doctor --json` before UI actions.

`doctor` reports Accessibility and Screen Recording separately. `doctor --request --json` asks macOS for missing permissions. If user interaction is needed, name the blocked capability. Never modify TCC databases or treat a permission prompt as granted.

- Default `see` requires Screen Recording. A denied capture fails with JSON and a nonzero exit, without a misleading fallback image.
- `see --ax-only --json` explicitly reads Accessibility without taking a screenshot. Use when it satisfies the user’s task; report this evidence accurately. For a visual-only evaluation, capture access remains required.
- `see --ocr` adds Apple Vision OCR to the tree. This is useful when controls expose incomplete text. Electron apps vary; do not assume their Accessibility trees are always empty.

### Observe, act, verify

1. Read `steer help <command>` before using unfamiliar flags. Use `--json` for machine-readable results.
2. Check `screens` and `apps`; inspect the relevant display(s). Activate the intended app and verify its current state.
3. Read the returned screenshot using an image viewer. Also inspect the Accessibility/OCR elements when available.
4. Perform one UI action, then capture and inspect the result before the next dependent action. `ok: true` means the event was dispatched; it does not prove the intended UI change.
5. Prefer IDs from a fresh snapshot and pass `--snapshot ID`. An empty observation invalidates old targets; missing explicit snapshots and ambiguous labels fail.
6. Before typing or clearing, confirm the intended field with `focus`. After focusing a different field, check focus again. Use `type --into ID` only for an observed editable target, then verify the resulting content.
7. Report what was actually observed, including any remaining blocker. Distinguish screenshot reading, Apple Vision OCR, Accessibility text, and values calculated from displayed figures.

Use temporary artifacts for tests. Preserve the user's data and clipboard; restore test state where practical. A UI-control request is not authorization to change unrelated settings.

### Process lifecycle and cleanup

Each `steer` command is one-shot and must exit when its work finishes or fails. Capture and app-launch operations enforce a 15-second timeout (`ScreenCaptureKit`/`replayd`), and `steer` terminates explicitly via `Foundation.exit` after flushing output so AppKit/ReplayKit runloops cannot keep the process alive in the background.

If a `steer` command is interrupted, check for a leftover process with `pgrep -fl steer` and end that specific PID. If `see` or `ocr` times out repeatedly, inspect the CPU usage of `/usr/libexec/replayd`.

### Coordinates

Element coordinates and bare `click --x/--y` are **global screen points**, with a top-left origin. Negative coordinates are valid for other displays.

Screenshot pixels are different, especially on Retina displays and cropped app captures:

- `click --x PIXEL_X --y PIXEL_Y --snapshot ID` converts original screenshot pixels using that capture's saved geometry.
- `click --x PIXEL_X --y PIXEL_Y --screen INDEX` converts full-display pixels using current display geometry.
- `click --on O1 --snapshot ID` uses an already-converted OCR target. Do not rescale it again.
- `drag` supports the same mapping. Do not combine `--screen` with a pixel `--snapshot`.
- If the image viewer resized a screenshot, scale your measured position back to its original `pixelWidth`/`pixelHeight` first.

Offline `ocr --image path` returns image pixels, never live click targets. Capture again after windows move, displays change, or the user intervenes.

### Common commands

```bash
steer doctor --json
steer screens --json
steer apps --json
steer apps activate "System Settings" --json
steer see --app "System Settings" --json
steer click --on B3 --snapshot SNAPSHOT_ID --json
steer focus --json
steer type 'search text' --into T1 --snapshot SNAPSHOT_ID --json
steer hotkey return --json
steer ocr --app "System Settings" --store --json
steer find 'Storage' --snapshot SNAPSHOT_ID --json
steer wait --for 'Storage' --app "System Settings" --timeout 10 --json
```

`window`, `scroll`, `drag`, and `clipboard` are available; consult their help. `wait` searches Accessibility labels and values and does not create a new screenshot. Capture and OCR return a `screenshot` path.

For building and the tested command contract, see `apps/steer/README.md`.

## Windows

The macOS Swift binary does not build on Windows. Use the bundled Python helper `apps/steer/steer_windows.py` instead (Python 3.10+; standard library only, plus Pillow for `screenshot`). The backend starts pi with `STEER_CLI` set to the helper's absolute path:

```bash
python "$STEER_CLI" <command> ...
```

- In PowerShell use `python "$env:STEER_CLI" ...`; in cmd.exe use `python "%STEER_CLI%" ...`.
- If `STEER_CLI` is unset, use `python apps/steer/steer_windows.py <command> ...` from the repository root (or the helper's absolute path).

Every command prints one JSON object on stdout and exits 0 on success; failures print `{"ok":false,"error":"..."}` and exit nonzero. `--json` is accepted everywhere, but output is always JSON. `--help` is plain text.

### Check capabilities

Run `python "$STEER_CLI" doctor` before UI actions. It reports `dpiAwareness`, `screen` and `monitors`, `pillow`/`screenshotAvailable`, the `foregroundWindow`, and `inputDesktop` / `lockedOrSecureDesktop`. If `lockedOrSecureDesktop` is true or `inputDesktop.accessible` is false (for example the input desktop is `Winlogon`), the screen is locked or on a UAC secure desktop: say the screen is locked and stop.

### Windows commands

| Command | Purpose |
|---|---|
| `doctor` | Platform, DPI awareness, displays, input desktop, foreground window |
| `windows` (alias `list-windows`) | Visible top-level app windows in Z-order: `id`, `title`, `app`, `pid`, `x`, `y`, `width`, `height`, `minimized`, `foreground` |
| `active-window` | Foreground window info (same fields under `window`; may be null) |
| `activate ID` | Restore if minimized and bring window `ID` to the foreground |
| `screenshot [--window ID] [--out PATH]` | Capture all displays, or one window, to PNG/JPEG (default: new PNG in the temp `steer` folder) |
| `cursor` | Cursor position `x`, `y` |
| `move X Y` | Move the cursor to absolute screen pixels |
| `click [--button left\|right\|middle] [--double] [X Y]` | Click at `X Y`; omit `X Y` to click at the current cursor |
| `drag X1 Y1 X2 Y2 [--button ...] [--duration MS]` | Press, move, release |
| `scroll X Y AMOUNT` | Wheel at `X Y`; `AMOUNT` is wheel notches, positive = up, negative = down (1 notch is usually 3 lines) |
| `type TEXT [--clear]` | Type Unicode text into the focused control; `--clear` sends Ctrl+A then Backspace first |
| `key COMBO` | Press a key or combo: `enter`, `tab`, `esc`, `ctrl+s`, `shift+a`, `alt+tab`, `win+d`, `f5`, `f11` |
| `hotkey ...` | Same as `key` with space-separated parts: `hotkey ctrl c`, `hotkey alt tab` |
| `clipboard [TEXT]` | Read clipboard text (no argument) or set it (`clipboard "some text"`) |

Examples:

```bash
python "$STEER_CLI" doctor
python "$STEER_CLI" windows
python "$STEER_CLI" screenshot
python "$STEER_CLI" screenshot --window 123456 --out window.png
python "$STEER_CLI" activate 123456
python "$STEER_CLI" click --double 640 360
python "$STEER_CLI" drag 100 200 400 200
python "$STEER_CLI" scroll 640 360 -3
python "$STEER_CLI" type "hello world"
python "$STEER_CLI" key ctrl+s
python "$STEER_CLI" hotkey alt tab
python "$STEER_CLI" clipboard "text to paste"
```

Notes for Windows:

- **Coordinates:** all positions are physical screen pixels, origin at the primary display's top-left. Displays to the left or above have negative coordinates. The helper sets per-monitor DPI awareness so coordinates match screenshot pixels. Screenshot JSON includes `originX`, `originY`: `globalX = originX + pixelX`, `globalY = originY + pixelY`. Full-display captures use the virtual-screen origin (usually 0, 0); window captures use the window's top-left.
- **Window captures:** `mode` is `"window"`; `method` is `"printwindow"` or `"screen_crop"`. `screen_crop` (used when PrintWindow fails or is entirely black) grabs that screen region, so overlapping windows can appear unless the window is foreground; capture the full display instead or `activate ID` first. Minimized windows cannot be captured until restored with `activate ID`. `windows` lists minimized windows with off-screen geometry (`x`/`y` near -32000), so `activate ID` before clicking their coordinates.
- **Observation:** there is no Accessibility tree or OCR in the Windows helper; read state from screenshots, `windows`, and `active-window`. The macOS-only commands `see`, `ocr`, `focus`, `find`, `screens`, `apps`, and `wait` do not exist here.
- **Focus:** `type` and `key` go to whatever has keyboard focus. Click the intended field or `activate ID` first, then verify with a fresh screenshot. `type --clear` works where Ctrl+A selects all. `type` takes one argument; use `--` before text that starts with `-`.
- **Key names:** letters, digits, `f1`-`f24`, `enter`/`return`, `tab`, `esc`/`escape`, `space`, `backspace`, `delete`/`del`, `insert`/`ins`, `home`, `end`, `pageup`/`pgup`, `pagedown`/`pgdn`, `up`, `down`, `left`, `right`, `capslock`, `numlock`, `scrolllock`, `printscreen`/`prtsc`, `pause`, `apps`; punctuation by name: `minus`, `equals`, `comma`, `period`, `slash`, `backslash`, `semicolon`, `apostrophe`, `backtick`, `leftbracket`, `rightbracket`, `plus` (numpad +), `subtract`, `multiply`, `divide`. Modifiers: `ctrl`, `shift`, `alt`, `win` (`cmd`/`command` are accepted aliases for `ctrl`). `python "$STEER_CLI" key --help` prints this list. Newlines in `type` are sent as Enter and tabs as Tab.
- **Safety:** interact with one action, then capture and verify, as on macOS. `clipboard TEXT` overwrites the user's clipboard; preserve it when practical. Input and capture need an unlocked interactive desktop. Elevated (administrator) windows ignore synthetic input from a non-elevated helper; run elevated only if the task requires it. OS-reserved combos such as Ctrl+Alt+Del and Win+L cannot be injected. A UAC prompt cannot be operated; report it to the user and stop.

See `apps/steer/README-windows.md` for implementation details and limitations.
