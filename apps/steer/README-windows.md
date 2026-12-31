# steer_windows.py (Windows)

`apps/steer/steer_windows.py` is a self-contained Windows fallback for the macOS
`steer` CLI documented in [README.md](README.md). It lets an agent observe the
screen, list and activate windows, and send mouse, keyboard, and clipboard input
from the command line.

It uses only the Python standard library (ctypes calls into Win32: `SendInput`,
`SetCursorPos`, `PrintWindow`, clipboard APIs, etc.) plus Pillow for
screenshots. It does not need `pyautogui`, `pywin32`, or any installation step.

## Requirements

- Windows 10 or 11 with an unlocked, interactive desktop.
- Python 3.10+ (tested with Python 3.11.9 and 3.12.10).
- Pillow (`pip install pillow`) for `screenshot`. All other commands work
  without it; `doctor` reports `pillow` and `screenshotAvailable`.

Run it with the Python executable you want:

```powershell
python apps\steer\steer_windows.py doctor
```

`python "$STEER_CLI" ...` works too when the agent runtime sets `STEER_CLI` to
the script's absolute path.

## Output and exit codes

- Every command prints exactly one JSON object on stdout and exits `0` on
  success. Example: `{"ok": true, "action": "cursor", "x": 640, "y": 360}`.
- Failures print `{"ok": false, "error": "..."}` and exit nonzero (`1`, or
  `130` on interrupt). Argument and usage errors use the same JSON shape.
- `--json` is accepted before or after the command for compatibility with the
  macOS CLI, but output is always JSON.
- `--help` and `--version` print plain text.

## Commands

| Command | Description |
| --- | --- |
| `doctor` | Platform, Python, Pillow, DPI awareness, screen metrics, monitors, input desktop, `lockedOrSecureDesktop`, foreground window, `version`. |
| `windows` / `list-windows` | Visible top-level windows in Z-order. Returns `count` and `windows[]` with `id`, `title`, `app` (executable name), `pid`, `x`, `y`, `width`, `height`, `minimized`, `foreground`. Cloaked, untitled, zero-size, and shell windows are omitted. |
| `active-window` | Info for the current foreground window under `window` (same fields; may be `null`). |
| `activate ID` | Restore a minimized window and bring it to the foreground using its `id` from `windows`. Returns the window info. Fails if Windows refuses the foreground change. |
| `screenshot [--window ID] [--out PATH]` | Capture all displays (`mode: "display"`, `method: "imagegrab"`) or one window (`mode: "window"`). Saves `.png` (default) or `.jpg`/`.jpeg`; if `PATH` has no extension, `.png` is appended. Returns `path`, `width`, `height`, `originX`, `originY`, plus `window`, `title`, `foreground`, and `method` for window captures. Without `--out`, saves a timestamped PNG in `<temp>\steer`. |
| `cursor` | Current cursor position as `x`, `y`. |
| `move X Y` | Move the cursor to absolute screen pixels. |
| `click [--button left\|right\|middle] [--double] [X Y]` | Click at `X Y`, or at the current cursor position when `X Y` are omitted. |
| `drag X1 Y1 X2 Y2 [--button ...] [--duration MS]` | Press, move along a path, and release. Default duration is `300` ms (max `10000`). |
| `scroll X Y AMOUNT` | Move to `X Y` and turn the wheel. `AMOUNT` is an integer number of notches: positive scrolls up, negative scrolls down (one notch is usually three lines). |
| `type TEXT [--clear]` | Type Unicode text into the focused control via `KEYEVENTF_UNICODE`, so any character works without keyboard-layout tricks. `\n`/`\r` are sent as Enter and `\t` as Tab. `--clear` sends Ctrl+A then Backspace first. Use `type -- "-text"` for text starting with `-`. |
| `key COMBO` | Press a key or chord, e.g. `enter`, `tab`, `esc`, `ctrl+s`, `shift+a`, `alt+tab`, `win+d`, `f5`, `ctrl++`. Parts are joined with `+`. |
| `hotkey KEY ...` | Same as `key` with space-separated parts: `hotkey ctrl c`, `hotkey alt tab`. |
| `clipboard [TEXT]` | With no argument, read the clipboard as text (`action: "read"`, `content`, `length`). With `TEXT` (including an empty string), replace the clipboard text (`action: "write"`). |

Supported key names (see `key --help`): letters `a`-`z`, digits `0`-`9`,
`f1`-`f24`; `enter`/`return`, `tab`, `esc`/`escape`, `space`, `backspace`,
`delete`/`del`, `insert`/`ins`, `home`, `end`, `pageup`/`pgup`,
`pagedown`/`pgdn`, `up`, `down`, `left`, `right`, `capslock`, `numlock`,
`scrolllock`, `printscreen`/`prtsc`, `pause`, `apps`/`menu`; and punctuation by
name: `minus`, `equals`, `comma`, `period`, `slash`, `backslash`, `semicolon`,
`apostrophe`, `backtick`, `leftbracket`, `rightbracket`, `plus` (numpad `+`),
`subtract`, `multiply`, `divide`, `decimal`. Modifiers: `ctrl`/`control`,
`shift`, `alt`/`option`, `win`/`windows`/`super`/`meta`. `cmd`/`command` are
accepted aliases for `ctrl`, matching macOS muscle memory.

## Coordinates and DPI

- All coordinates are **physical screen pixels** with the origin at the
  top-left of the primary display. Coordinates on displays left of or above the
  primary display are negative; points outside the virtual screen are rejected.
- Input is limited to the virtual screen bounds reported by `doctor`
  (`screen.virtualX/virtualY/virtualWidth/virtualHeight`).
- The script enables per-monitor DPI awareness before doing anything else, so
  coordinates match screenshot pixels even on scaled displays.
- Screenshot JSON includes `originX`/`originY`. To click a point seen in a
  screenshot: `globalX = originX + pixelX`, `globalY = originY + pixelY`.
  Full-display captures report the virtual-screen origin (usually `0, 0`);
  window captures report the window rectangle's top-left corner.
- Fractional coordinates are rounded to the nearest pixel.

## Window capture

`screenshot --window ID` first renders the window off-screen with
`PrintWindow(..., PW_RENDERFULLCONTENT)` and falls back to flag `0`. If that
fails or produces an all-black image, it crops the window's screen region with
`ImageGrab` (`method: "screen_crop"`). A crop shows whatever is on screen in
that rectangle, so overlapping windows can appear unless the window is in the
foreground; the result carries a `note` when that applies. Minimized windows
cannot be captured (`activate ID` first). Some GPU-accelerated or protected apps
may return black for `PrintWindow`; when both paths fail the command returns an
error.

## Safety and permissions

- **No administrator rights are required** for normal desktop use, and the
  script installs nothing, opens no network connections, and reads no files
  beyond saving screenshots. Running elevated is only needed to drive windows of
  elevated (administrator) processes.
- **UIPI / integrity levels:** Windows blocks synthetic input from a
  lower-integrity process to a higher-integrity window (for example, a UAC
  prompt or an elevated app). The command may report success for dispatching,
  but the target ignores it. A UAC secure-desktop prompt cannot be automated:
  ask the user to handle it.
- **Locked screen / secure desktop:** `doctor` reports `inputDesktop` and
  `lockedOrSecureDesktop`. If the desktop is locked or the input desktop is not
  `Default`, stop and tell the user rather than retrying. Do not try to bypass
  the lock screen.
- **Verify after acting:** `ok: true` means the events were sent, not that the
  UI changed. Take a screenshot after each action and confirm the result before
  the next dependent step.
- **Clipboard:** `clipboard TEXT` replaces the user's clipboard text (and drops
  other clipboard formats). Read the clipboard first and restore it when
  practical. `clipboard` reads text only; if the clipboard holds no text it
  returns an empty string.
- **Foreground changes:** `activate ID` sends a harmless Alt key tap and calls
  `SetForegroundWindow`, which respects the Windows foreground lock. It can
  still fail when another app owns the foreground or the target is hung; the
  command then exits nonzero. Move the cursor back when finished if you moved
  it far.
- **Reserved combinations:** `SendInput` cannot inject OS-reserved chords such
  as Ctrl+Alt+Del or Win+L; do not rely on them.
- **Unicode text:** use `type` for arbitrary characters. `key`/`hotkey` send
  virtual keys with no modifiers other than the ones you list, so shifted
  punctuation must be written as e.g. `shift+1` for `!`.

## Limitations

- No Accessibility tree, UI Automation, or OCR. There are no `see`, `ocr`,
  `focus`, `find`, `screens`, `apps`, or `wait` commands; use `windows`,
  `active-window`, and `screenshot` plus your own reading of the image. The
  macOS commands in `apps/steer/README.md` are not available here.
- `windows` only lists visible, titled, non-cloaked top-level windows. Child
  controls, tooltips, and some UWP surfaces are not listed individually.
- `type` types into the focused control; it does not target a specific window
  or control ID. Focus the field first (click it or `activate ID`) and verify.
- `key` uses virtual-key codes; letters and digits do not depend on the active
  keyboard layout, but punctuation named keys follow the current layout.
- Multi-monitor capture (`screenshot` with no `--window`) captures the whole
  virtual desktop in one image; `originX`/`originY` can be negative.
- `doctor`'s `lockedOrSecureDesktop` is a heuristic based on the input desktop
  name and availability; if it is `null`, the desktop could not be queried.
- Over RDP, in a disconnected session, or with no interactive desktop, input
  injection and capture fail or affect the session's desktop only.

## Tested

Tested on Windows with Python 3.11.9 (Pillow 12.3.0) and Python 3.12.10
(Pillow 13.0.0): `doctor`, `windows`/`list-windows`, `active-window`, `cursor`,
`clipboard` read/write/restore, full-display and window screenshots (PNG/JPEG,
`PrintWindow` and `screen_crop` fallback), `activate` (including restoring a
minimized window), `move`, `click` (left/right/middle/double), `drag`, `scroll`,
`type` (ASCII, Unicode/emoji, `--clear`, newlines/tabs), `key`, and `hotkey`
against a throwaway tkinter window, plus usage and validation errors.
