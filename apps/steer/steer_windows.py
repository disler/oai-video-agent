#!/usr/bin/env python3
"""steer_windows.py - Windows desktop automation helper for pi agents.

A standalone Windows fallback for the macOS-only Swift `steer` CLI. Uses only
the Python standard library (ctypes Win32 APIs) plus Pillow (PIL) for
screenshots; pyautogui and pywin32 are not required.

Every command prints one JSON object to stdout and exits 0 on success.
Failures print {"ok": false, "error": "..."} to stdout and exit nonzero.
`--help` and `--version` print plain text.

All coordinates are physical screen pixels with the origin at the top-left of
the primary display (the virtual screen can have negative coordinates).
"""

from __future__ import annotations

import argparse
import datetime
import json
import math
import os
import platform
import sys
import tempfile
import time

VERSION = "1.0.0"

if sys.platform != "win32":
    sys.stdout.write(json.dumps({
        "ok": False,
        "error": "steer_windows.py only runs on Windows. On macOS use apps/steer/.build/release/steer instead.",
    }) + "\n")
    sys.exit(1)

import ctypes  # noqa: E402
import ctypes.wintypes as wintypes  # noqa: E402


class SteerError(Exception):
    """A user-facing failure; main() reports it as JSON and exits nonzero."""


# ---------------------------------------------------------------------------
# Win32 bindings (ctypes, no pywin32)
# ---------------------------------------------------------------------------

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
try:
    dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
except OSError:
    dwmapi = None
try:
    shcore = ctypes.WinDLL("shcore", use_last_error=True)
except OSError:
    shcore = None

ULONG_PTR = ctypes.c_size_t
HDC = ctypes.c_void_p
HBITMAP = ctypes.c_void_p
HGLOBAL = ctypes.c_void_p

# Mouse / keyboard input flags
INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_ABSOLUTE = 0x8000
MOUSEEVENTF_VIRTUALDESK = 0x4000
WHEEL_DELTA = 120

# System metrics
SM_CXSCREEN = 0
SM_CYSCREEN = 1
SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

# Window / GDI / clipboard constants
SW_RESTORE = 9
PW_RENDERFULLCONTENT = 2
DWMWA_CLOAKED = 14
BI_RGB = 0
DIB_RGB_COLORS = 0
CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002
DESKTOP_READOBJECTS = 0x0001
UOI_NAME = 2
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", INPUTUNION)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]


class MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    ]


WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
MONITORENUMPROC = ctypes.WINFUNCTYPE(
    wintypes.BOOL, wintypes.HANDLE, HDC, ctypes.POINTER(wintypes.RECT), wintypes.LPARAM
)


def _proto(func, restype, *argtypes):
    func.restype = restype
    func.argtypes = list(argtypes)
    return func


# user32
_proto(user32.SetProcessDPIAware, wintypes.BOOL)
_proto(user32.GetSystemMetrics, ctypes.c_int, ctypes.c_int)
_proto(user32.EnumWindows, wintypes.BOOL, WNDENUMPROC, wintypes.LPARAM)
_proto(user32.IsWindow, wintypes.BOOL, wintypes.HWND)
_proto(user32.IsWindowVisible, wintypes.BOOL, wintypes.HWND)
_proto(user32.IsIconic, wintypes.BOOL, wintypes.HWND)
_proto(user32.GetWindowTextW, ctypes.c_int, wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
_proto(user32.GetClassNameW, ctypes.c_int, wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
_proto(user32.GetWindowThreadProcessId, wintypes.DWORD, wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
_proto(user32.GetWindowRect, wintypes.BOOL, wintypes.HWND, ctypes.POINTER(wintypes.RECT))
_proto(user32.GetForegroundWindow, wintypes.HWND)
_proto(user32.SetForegroundWindow, wintypes.BOOL, wintypes.HWND)
_proto(user32.BringWindowToTop, wintypes.BOOL, wintypes.HWND)
_proto(user32.ShowWindow, wintypes.BOOL, wintypes.HWND, ctypes.c_int)
_proto(user32.GetCursorPos, wintypes.BOOL, ctypes.POINTER(wintypes.POINT))
_proto(user32.SetCursorPos, wintypes.BOOL, ctypes.c_int, ctypes.c_int)
_proto(user32.SendInput, wintypes.UINT, wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
_proto(user32.MapVirtualKeyW, wintypes.UINT, wintypes.UINT, wintypes.UINT)
_proto(user32.OpenClipboard, wintypes.BOOL, wintypes.HWND)
_proto(user32.CloseClipboard, wintypes.BOOL)
_proto(user32.EmptyClipboard, wintypes.BOOL)
_proto(user32.GetClipboardData, wintypes.HANDLE, wintypes.UINT)
_proto(user32.SetClipboardData, wintypes.HANDLE, wintypes.UINT, wintypes.HANDLE)
_proto(user32.GetDC, HDC, wintypes.HWND)
_proto(user32.ReleaseDC, ctypes.c_int, wintypes.HWND, HDC)
_proto(user32.PrintWindow, wintypes.BOOL, wintypes.HWND, HDC, wintypes.UINT)
_proto(user32.EnumDisplayMonitors, wintypes.BOOL, HDC, ctypes.c_void_p, MONITORENUMPROC, wintypes.LPARAM)
_proto(user32.GetMonitorInfoW, wintypes.BOOL, wintypes.HANDLE, ctypes.POINTER(MONITORINFO))
_proto(user32.OpenInputDesktop, wintypes.HANDLE, wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
_proto(user32.CloseDesktop, wintypes.BOOL, wintypes.HANDLE)
_proto(user32.GetUserObjectInformationW, wintypes.BOOL, wintypes.HANDLE, ctypes.c_int,
       ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD))

# kernel32
_proto(kernel32.OpenProcess, wintypes.HANDLE, wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
_proto(kernel32.QueryFullProcessImageNameW, wintypes.BOOL, wintypes.HANDLE, wintypes.DWORD,
       wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD))
_proto(kernel32.CloseHandle, wintypes.BOOL, wintypes.HANDLE)
_proto(kernel32.GlobalAlloc, HGLOBAL, wintypes.UINT, ctypes.c_size_t)
_proto(kernel32.GlobalLock, ctypes.c_void_p, HGLOBAL)
_proto(kernel32.GlobalUnlock, wintypes.BOOL, HGLOBAL)
_proto(kernel32.GlobalFree, HGLOBAL, HGLOBAL)

# gdi32
_proto(gdi32.CreateCompatibleDC, HDC, HDC)
_proto(gdi32.CreateCompatibleBitmap, HBITMAP, HDC, ctypes.c_int, ctypes.c_int)
_proto(gdi32.SelectObject, ctypes.c_void_p, HDC, ctypes.c_void_p)
_proto(gdi32.DeleteObject, wintypes.BOOL, ctypes.c_void_p)
_proto(gdi32.DeleteDC, wintypes.BOOL, HDC)
_proto(gdi32.GetDIBits, ctypes.c_int, HDC, HBITMAP, wintypes.UINT, wintypes.UINT,
       ctypes.c_void_p, ctypes.POINTER(BITMAPINFO), wintypes.UINT)

if dwmapi is not None:
    _proto(dwmapi.DwmGetWindowAttribute, ctypes.c_long, wintypes.HWND, wintypes.DWORD,
           ctypes.c_void_p, wintypes.DWORD)

# ---------------------------------------------------------------------------
# DPI awareness and small helpers
# ---------------------------------------------------------------------------

def _enable_dpi_awareness() -> None:
    """Match screen coordinates to physical pixels (call before any metrics)."""
    try:
        fn = user32.SetProcessDpiAwarenessContext
        _proto(fn, wintypes.BOOL, ctypes.c_void_p)
        if fn(ctypes.c_void_p(-4)):  # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2
            return
    except Exception:
        pass
    if shcore is not None:
        try:
            fn = shcore.SetProcessDpiAwareness
            _proto(fn, ctypes.c_long, ctypes.c_int)
            if fn(2) == 0:  # PROCESS_PER_MONITOR_DPI_AWARE
                return
        except Exception:
            pass
    try:
        user32.SetProcessDPIAware()
    except Exception:
        pass


def _dpi_awareness_name() -> str:
    names = {0: "unaware", 1: "system-aware", 2: "per-monitor-aware"}
    try:
        ctx_fn = user32.GetThreadDpiAwarenessContext
        _proto(ctx_fn, ctypes.c_void_p)
        aw_fn = user32.GetAwarenessFromDpiAwarenessContext
        _proto(aw_fn, ctypes.c_int, ctypes.c_void_p)
        aw = aw_fn(ctx_fn())
        return names.get(aw, f"unknown({aw})")
    except Exception:
        pass
    if shcore is not None:
        try:
            val = ctypes.c_int(-1)
            if shcore.GetProcessDpiAwareness(None, ctypes.byref(val)) == 0:
                return names.get(val.value, f"unknown({val.value})")
        except Exception:
            pass
    return "unknown"


def _virtual_bounds() -> tuple[int, int, int, int]:
    vx = user32.GetSystemMetrics(SM_XVIRTUALSCREEN)
    vy = user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
    vw = user32.GetSystemMetrics(SM_CXVIRTUALSCREEN)
    vh = user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)
    if vw <= 0 or vh <= 0:
        vx, vy = 0, 0
        vw = max(1, user32.GetSystemMetrics(SM_CXSCREEN))
        vh = max(1, user32.GetSystemMetrics(SM_CYSCREEN))
    return vx, vy, vw, vh


def _to_pixel(value, name: str) -> int:
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise SteerError(f"{name} must be a number")
    if not math.isfinite(number):
        raise SteerError(f"{name} must be a finite number")
    return int(round(number))


def _check_point(x: int, y: int) -> None:
    vx, vy, vw, vh = _virtual_bounds()
    if not (vx <= x < vx + vw and vy <= y < vy + vh):
        raise SteerError(
            f"Point ({x}, {y}) is outside the virtual screen "
            f"({vx}, {vy}) to ({vx + vw - 1}, {vy + vh - 1})"
        )


# ---------------------------------------------------------------------------
# Input injection (SendInput)
# ---------------------------------------------------------------------------

def _send_inputs(items: list[INPUT]) -> None:
    count = len(items)
    if count == 0:
        return
    array = (INPUT * count)(*items)
    sent = user32.SendInput(count, array, ctypes.sizeof(INPUT))
    if sent != count:
        err = ctypes.get_last_error()
        raise SteerError(
            f"SendInput failed ({sent}/{count} events, winerror {err}). "
            "The target window may be elevated (UIPI), the desktop locked, or input blocked."
        )


def _mouse_input(flags: int, dx: int = 0, dy: int = 0, data: int = 0) -> INPUT:
    item = INPUT()
    item.type = INPUT_MOUSE
    item.u.mi = MOUSEINPUT(int(dx), int(dy), int(data) & 0xFFFFFFFF, int(flags), 0, 0)
    return item


def _key_input(vk: int = 0, scan: int = 0, flags: int = 0) -> INPUT:
    item = INPUT()
    item.type = INPUT_KEYBOARD
    item.u.ki = KEYBDINPUT(int(vk) & 0xFFFF, int(scan) & 0xFFFF, int(flags), 0, 0)
    return item


def get_cursor_pos() -> tuple[int, int]:
    point = wintypes.POINT()
    if not user32.GetCursorPos(ctypes.byref(point)):
        raise SteerError(f"GetCursorPos failed (winerror {ctypes.get_last_error()})")
    return int(point.x), int(point.y)


def _send_abs_move(x: int, y: int) -> None:
    vx, vy, vw, vh = _virtual_bounds()
    nx = 0 if vw <= 1 else int(round((x - vx) * 65535 / (vw - 1)))
    ny = 0 if vh <= 1 else int(round((y - vy) * 65535 / (vh - 1)))
    nx = max(0, min(65535, nx))
    ny = max(0, min(65535, ny))
    _send_inputs([_mouse_input(
        MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, nx, ny
    )])


def move_cursor(x: int, y: int) -> tuple[int, int]:
    _check_point(x, y)
    ok = bool(user32.SetCursorPos(x, y))
    time.sleep(0.02)
    if not ok:
        _send_abs_move(x, y)
        time.sleep(0.03)
    cx, cy = get_cursor_pos()
    if abs(cx - x) > 1 or abs(cy - y) > 1:
        raise SteerError(
            f"Could not move cursor to ({x}, {y}); cursor is at ({cx}, {cy})"
        )
    return cx, cy


BUTTON_FLAGS = {
    "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
    "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
    "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
}


def click_at(x: int, y: int, button: str = "left", double: bool = False) -> None:
    move_cursor(x, y)
    down, up = BUTTON_FLAGS[button]
    clicks = 2 if double else 1
    for index in range(clicks):
        _send_inputs([_mouse_input(down)])
        time.sleep(0.03)
        _send_inputs([_mouse_input(up)])
        if index + 1 < clicks:
            time.sleep(0.06)


def drag_path(x1: int, y1: int, x2: int, y2: int, button: str = "left",
              duration_ms: int = 300) -> None:
    _check_point(x1, y1)
    _check_point(x2, y2)
    down, up = BUTTON_FLAGS[button]
    move_cursor(x1, y1)
    pressed = False
    try:
        _send_inputs([_mouse_input(down)])
        pressed = True
        time.sleep(0.05)
        steps = max(2, min(60, duration_ms // 15 if duration_ms > 0 else 2))
        interval = (duration_ms / 1000.0) / steps if duration_ms > 0 else 0.0
        for index in range(1, steps + 1):
            t = index / steps
            px = int(round(x1 + (x2 - x1) * t))
            py = int(round(y1 + (y2 - y1) * t))
            _send_abs_move(px, py)
            if interval:
                time.sleep(interval)
        user32.SetCursorPos(x2, y2)  # land exactly on the end pixel
        time.sleep(0.05)
    finally:
        if pressed:
            try:
                _send_inputs([_mouse_input(up)])
            except SteerError:
                pass


def scroll_at(x: int, y: int, amount: int) -> None:
    move_cursor(x, y)
    _send_inputs([_mouse_input(MOUSEEVENTF_WHEEL, data=amount * WHEEL_DELTA)])


# ---------------------------------------------------------------------------
# Keyboard mapping
# ---------------------------------------------------------------------------

MODIFIERS = {
    "ctrl": 0xA2, "control": 0xA2, "cmd": 0xA2, "command": 0xA2,
    "shift": 0xA0,
    "alt": 0xA4, "option": 0xA4, "opt": 0xA4,
    "win": 0x5B, "windows": 0x5B, "super": 0x5B, "meta": 0x5B,
}

VK = {
    "backspace": 0x08, "back": 0x08, "tab": 0x09, "enter": 0x0D, "return": 0x0D,
    "pause": 0x13, "capslock": 0x14, "esc": 0x1B, "escape": 0x1B,
    "space": 0x20, "spacebar": 0x20,
    "pageup": 0x21, "pgup": 0x21, "pagedown": 0x22, "pgdn": 0x22, "pgdown": 0x22,
    "end": 0x23, "home": 0x24, "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
    "printscreen": 0x2C, "prtsc": 0x2C, "prtscr": 0x2C, "prtscn": 0x2C,
    "insert": 0x2D, "ins": 0x2D, "delete": 0x2E, "del": 0x2E,
    "win": 0x5B, "lwin": 0x5B, "windows": 0x5B, "super": 0x5B, "meta": 0x5B,
    "rwin": 0x5C, "apps": 0x5D, "menu": 0x5D, "contextmenu": 0x5D,
    "plus": 0x6B, "add": 0x6B, "numpadplus": 0x6B, "subtract": 0x6D, "numpadminus": 0x6D,
    "multiply": 0x6A, "divide": 0x6F, "decimal": 0x6E,
    "numlock": 0x90, "scrolllock": 0x91, "scroll": 0x91,
    "lshift": 0xA0, "rshift": 0xA1, "lctrl": 0xA2, "rctrl": 0xA3,
    "lalt": 0xA4, "altgr": 0xA5, "ralt": 0xA5,
    "volumemute": 0xAD, "volmute": 0xAD, "volumedown": 0xAE, "voldown": 0xAE,
    "volumeup": 0xAF, "volup": 0xAF, "nexttrack": 0xB0, "prevtrack": 0xB1, "playpause": 0xB3,
    "semicolon": 0xBA, "equals": 0xBB, "equal": 0xBB, "comma": 0xBC, "minus": 0xBD,
    "period": 0xBE, "dot": 0xBE, "slash": 0xBF, "backtick": 0xC0, "grave": 0xC0,
    "tilde": 0xC0, "leftbracket": 0xDB, "bracketleft": 0xDB, "openbracket": 0xDB,
    "backslash": 0xDC, "rightbracket": 0xDD, "bracketright": 0xDD, "closebracket": 0xDD,
    "apostrophe": 0xDE, "quote": 0xDE, "singlequote": 0xDE,
}
for _i in range(1, 25):
    VK[f"f{_i}"] = 0x6F + _i  # F1 = 0x70 ... F24 = 0x87
for _i in range(10):
    VK[f"numpad{_i}"] = 0x60 + _i
del _i

CHAR_VK = {
    ";": 0xBA, "=": 0xBB, ",": 0xBC, "-": 0xBD, ".": 0xBE, "/": 0xBF,
    "`": 0xC0, "[": 0xDB, "\\": 0xDC, "]": 0xDD, "'": 0xDE, "+": 0x6B,
}

EXTENDED_VKS = {
    0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28,  # PgUp/PgDn/End/Home/arrows
    0x2C, 0x2D, 0x2E, 0x5B, 0x5C, 0x5D, 0x6F, 0x90,  # PrtSc/Ins/Del/Win/Apps/NumLock
    0xA3, 0xA5, 0xAD, 0xAE, 0xAF, 0xB0, 0xB1, 0xB3,  # right Ctrl/Alt, media keys
}


def _split_combo(combo: str) -> list[str]:
    raw = combo.strip()
    if not raw:
        raise SteerError("Empty key combo")
    if "+" not in raw:
        return [raw.lower()]
    parts = raw.split("+")
    if raw.endswith("+"):
        # "ctrl++" and "+" refer to the plus key.
        if len(parts) >= 3 and parts[-1] == "" and parts[-2] == "":
            parts = parts[:-2] + ["plus"]
        else:
            parts = parts[:-1] + ["plus"]
    return [p.strip().lower() for p in parts if p.strip()]


def _resolve_key(name: str) -> int:
    if name in VK:
        return VK[name]
    if len(name) == 1:
        ch = name
        if "a" <= ch <= "z":
            return ord(ch.upper())
        if "0" <= ch <= "9":
            return ord(ch)
        if ch in CHAR_VK:
            return CHAR_VK[ch]
    raise SteerError(
        f"Unknown key: {name!r}. Use a letter, digit, punctuation name (e.g. minus, plus, slash), "
        "or a named key (enter, tab, esc, space, backspace, delete, insert, home, end, "
        "pageup, pagedown, up, down, left, right, f1-f12, capslock, printscreen, apps)."
    )


def _key_event(vk: int, up: bool = False) -> INPUT:
    flags = 0
    if vk in EXTENDED_VKS:
        flags |= KEYEVENTF_EXTENDEDKEY
    if up:
        flags |= KEYEVENTF_KEYUP
    scan = user32.MapVirtualKeyW(vk, 0) & 0xFF
    return _key_input(vk, scan, flags)


def send_combo(combo: str) -> str:
    parts = _split_combo(combo)
    if not parts:
        raise SteerError(f"Empty key combo: {combo!r}")
    if all(p in MODIFIERS for p in parts):
        mods = [MODIFIERS[p] for p in parts]
        key_vk = None
    else:
        mods = []
        for part in parts[:-1]:
            if part not in MODIFIERS:
                raise SteerError(
                    f"Unknown modifier {part!r} in combo {combo!r}. "
                    "Modifiers: ctrl, shift, alt, win (cmd/command are aliases for ctrl)."
                )
            mods.append(MODIFIERS[part])
        key_vk = _resolve_key(parts[-1])
    pressed: list[int] = []
    key_down = False
    try:
        for vk in mods:
            _send_inputs([_key_event(vk)])
            pressed.append(vk)
            time.sleep(0.01)
        if key_vk is not None:
            _send_inputs([_key_event(key_vk)])
            key_down = True
            time.sleep(0.03)
            _send_inputs([_key_event(key_vk, up=True)])
            key_down = False
        else:
            time.sleep(0.03)
    finally:
        if key_down and key_vk is not None:
            try:
                _send_inputs([_key_event(key_vk, up=True)])
            except SteerError:
                pass
        for vk in reversed(pressed):
            try:
                _send_inputs([_key_event(vk, up=True)])
            except SteerError:
                pass
    return "+".join(parts)


def _unicode_input(unit: int, up: bool) -> INPUT:
    flags = KEYEVENTF_UNICODE | (KEYEVENTF_KEYUP if up else 0)
    return _key_input(0, unit, flags)


def _tap_key(vk: int) -> None:
    _send_inputs([_key_event(vk)])
    time.sleep(0.02)
    _send_inputs([_key_event(vk, up=True)])


def type_text(text: str) -> None:
    """Type arbitrary Unicode text via KEYEVENTF_UNICODE.

    Newlines are sent as Enter and tabs as Tab so multi-line fields behave
    predictably. Surrogate pairs (non-BMP characters) are sent as UTF-16 units.
    """
    delay = 0.003
    index = 0
    length = len(text)
    while index < length:
        ch = text[index]
        if ch == "\r":
            if index + 1 < length and text[index + 1] == "\n":
                index += 1  # CRLF -> one Enter
            _tap_key(0x0D)
            time.sleep(delay)
        elif ch == "\n":
            _tap_key(0x0D)
            time.sleep(delay)
        elif ch == "\t":
            _tap_key(0x09)
            time.sleep(delay)
        else:
            data = ch.encode("utf-16-le")
            for offset in range(0, len(data), 2):
                unit = data[offset] | (data[offset + 1] << 8)
                _send_inputs([_unicode_input(unit, False), _unicode_input(unit, True)])
            time.sleep(delay)
        index += 1


def clear_focused() -> None:
    send_combo("ctrl+a")
    time.sleep(0.05)
    _tap_key(0x08)  # Backspace
    time.sleep(0.05)


# ---------------------------------------------------------------------------
# Clipboard
# ---------------------------------------------------------------------------

def _open_clipboard() -> None:
    last = 0
    for _ in range(20):
        if user32.OpenClipboard(None):
            return
        last = ctypes.get_last_error()
        time.sleep(0.025)
    raise SteerError(f"Could not open clipboard (winerror {last}); another app may be holding it")


def clipboard_get() -> str:
    _open_clipboard()
    try:
        handle = user32.GetClipboardData(CF_UNICODETEXT)
        if not handle:
            return ""
        pointer = kernel32.GlobalLock(handle)
        if not pointer:
            raise SteerError("GlobalLock failed while reading clipboard")
        try:
            return ctypes.wstring_at(pointer)
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()


def clipboard_set(text: str) -> None:
    data = text.encode("utf-16-le") + b"\x00\x00"
    handle = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
    if not handle:
        raise SteerError("GlobalAlloc failed for clipboard text")
    try:
        pointer = kernel32.GlobalLock(handle)
        if not pointer:
            raise SteerError("GlobalLock failed while writing clipboard")
        try:
            ctypes.memmove(pointer, data, len(data))
        finally:
            kernel32.GlobalUnlock(handle)
        _open_clipboard()
        try:
            if not user32.EmptyClipboard():
                raise SteerError("EmptyClipboard failed")
            if not user32.SetClipboardData(CF_UNICODETEXT, handle):
                raise SteerError(f"SetClipboardData failed (winerror {ctypes.get_last_error()})")
            handle = None  # ownership transferred to the clipboard
        finally:
            user32.CloseClipboard()
    finally:
        if handle:
            kernel32.GlobalFree(handle)


# ---------------------------------------------------------------------------
# Window listing and activation
# ---------------------------------------------------------------------------

SHELL_CLASSES = {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"}


def _get_window_title(hwnd) -> str:
    buffer = ctypes.create_unicode_buffer(1024)
    length = user32.GetWindowTextW(hwnd, buffer, len(buffer))
    return buffer.value[:length] if length > 0 else ""


def _get_class_name(hwnd) -> str:
    buffer = ctypes.create_unicode_buffer(256)
    length = user32.GetClassNameW(hwnd, buffer, len(buffer))
    return buffer.value[:length] if length > 0 else ""


def _get_window_rect(hwnd) -> wintypes.RECT:
    rect = wintypes.RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        raise SteerError(
            f"GetWindowRect failed for window {hwnd} (winerror {ctypes.get_last_error()})"
        )
    return rect


def _is_cloaked(hwnd) -> bool:
    if dwmapi is None:
        return False
    cloaked = wintypes.DWORD(0)
    hr = dwmapi.DwmGetWindowAttribute(
        hwnd, DWMWA_CLOAKED,
        ctypes.cast(ctypes.byref(cloaked), ctypes.c_void_p), ctypes.sizeof(cloaked),
    )
    return hr == 0 and cloaked.value != 0


def _process_name(pid_value: int, cache: dict) -> str:
    if pid_value in cache:
        return cache[pid_value]
    name = "unknown"
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid_value)
    if handle:
        try:
            buffer = ctypes.create_unicode_buffer(1024)
            size = wintypes.DWORD(len(buffer))
            if kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
                name = os.path.basename(buffer.value) or "unknown"
        finally:
            kernel32.CloseHandle(handle)
    cache[pid_value] = name
    return name


def _window_info(hwnd, foreground=None, app_cache=None) -> dict:
    if foreground is None:
        foreground = user32.GetForegroundWindow()
    if app_cache is None:
        app_cache = {}
    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    rect = _get_window_rect(hwnd)
    return {
        "id": int(hwnd),
        "title": _get_window_title(hwnd),
        "app": _process_name(int(pid.value), app_cache),
        "pid": int(pid.value),
        "x": int(rect.left),
        "y": int(rect.top),
        "width": int(rect.right - rect.left),
        "height": int(rect.bottom - rect.top),
        "minimized": bool(user32.IsIconic(hwnd)),
        "foreground": bool(hwnd == foreground),
    }


def list_windows() -> list[dict]:
    """Visible, titled, non-cloaked top-level app windows in Z-order (top first)."""
    foreground = user32.GetForegroundWindow()
    app_cache: dict = {}
    windows: list[dict] = []

    @WNDENUMPROC
    def callback(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        if _get_class_name(hwnd) in SHELL_CLASSES:
            return True
        if not _get_window_title(hwnd):
            return True
        if _is_cloaked(hwnd):
            return True
        rect = _get_window_rect(hwnd)
        if rect.right - rect.left <= 0 or rect.bottom - rect.top <= 0:
            return True
        windows.append(_window_info(hwnd, foreground, app_cache))
        return True

    if not user32.EnumWindows(callback, 0):
        raise SteerError(f"EnumWindows failed (winerror {ctypes.get_last_error()})")
    return windows


def active_window_info() -> dict | None:
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return None
    return _window_info(hwnd, foreground=hwnd)


def activate_window(hwnd: int) -> None:
    if not user32.IsWindow(hwnd):
        raise SteerError(f"Window {hwnd} not found (list windows with 'windows')")
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)
        time.sleep(0.05)
    if user32.GetForegroundWindow() == hwnd:
        return
    # A synthetic Alt tap makes this process the last input provider, which
    # lets SetForegroundWindow through the Windows foreground lock. Avoid
    # AttachThreadInput: attaching to a busy target thread can deadlock.
    _tap_key(0xA4)  # VK_LMENU
    time.sleep(0.02)
    user32.BringWindowToTop(hwnd)
    user32.SetForegroundWindow(hwnd)
    time.sleep(0.15)
    if user32.GetForegroundWindow() != hwnd:
        user32.SetForegroundWindow(hwnd)
        time.sleep(0.15)
    actual = user32.GetForegroundWindow()
    if actual != hwnd:
        actual_title = _get_window_title(actual) if actual else "(none)"
        raise SteerError(
            f"Could not bring window {hwnd} to the foreground (Windows foreground lock; "
            f"foreground is now {actual_title!r}). Click the window first."
        )


# ---------------------------------------------------------------------------
# Monitors, input desktop, screenshots
# ---------------------------------------------------------------------------

def list_monitors() -> list[dict]:
    monitors: list[dict] = []

    @MONITORENUMPROC
    def callback(hmonitor, _hdc, _rect, _lparam):
        info = MONITORINFO()
        info.cbSize = ctypes.sizeof(MONITORINFO)
        if user32.GetMonitorInfoW(hmonitor, ctypes.byref(info)):
            monitors.append({
                "primary": bool(info.dwFlags & 1),
                "x": int(info.rcMonitor.left),
                "y": int(info.rcMonitor.top),
                "width": int(info.rcMonitor.right - info.rcMonitor.left),
                "height": int(info.rcMonitor.bottom - info.rcMonitor.top),
            })
        return True

    if not user32.EnumDisplayMonitors(None, None, callback, 0):
        raise SteerError(f"EnumDisplayMonitors failed (winerror {ctypes.get_last_error()})")
    return monitors


def _input_desktop_info() -> dict:
    """Name of the current input desktop; 'Winlogon' means lock/UAC secure desktop."""
    handle = user32.OpenInputDesktop(0, False, DESKTOP_READOBJECTS)
    if not handle:
        return {
            "accessible": False,
            "name": None,
            "error": f"OpenInputDesktop failed (winerror {ctypes.get_last_error()})",
        }
    try:
        buffer = ctypes.create_unicode_buffer(256)
        needed = wintypes.DWORD(0)
        ok = user32.GetUserObjectInformationW(
            handle, UOI_NAME, ctypes.cast(buffer, ctypes.c_void_p),
            ctypes.sizeof(buffer), ctypes.byref(needed),
        )
        return {"accessible": True, "name": buffer.value if ok else None}
    finally:
        user32.CloseDesktop(handle)


def _import_pil():
    try:
        from PIL import Image, ImageGrab
        return Image, ImageGrab
    except Exception as exc:
        raise SteerError(
            f"Pillow (PIL) is required for screenshots: {exc}. Install with: pip install pillow"
        ) from exc


def _default_screenshot_path() -> str:
    base = os.path.join(tempfile.gettempdir(), "steer")
    os.makedirs(base, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f")[:-3]
    return os.path.join(base, f"screenshot-{stamp}.png")


def _save_image(image, out_path: str | None) -> str:
    if not out_path:
        out_path = _default_screenshot_path()
    try:
        path = os.path.abspath(os.path.expandvars(os.path.expanduser(out_path)))
        ext = os.path.splitext(path)[1].lower()
        if ext == "":
            path += ".png"
            ext = ".png"
        if ext not in (".png", ".jpg", ".jpeg"):
            raise SteerError(f"Unsupported screenshot extension {ext!r}; use .png or .jpg")
        if os.path.isdir(path):
            raise SteerError(f"Output path is a directory: {path}")
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        if ext in (".jpg", ".jpeg"):
            image.convert("RGB").save(path, format="JPEG", quality=92)
        else:
            image.save(path, format="PNG")
        return path
    except SteerError:
        raise
    except Exception as exc:
        raise SteerError(f"Could not save screenshot to {out_path!r}: {exc}") from exc


def _printwindow_image(hwnd, width: int, height: int, Image):
    """Render a window into a DIB with PrintWindow; returns a PIL image or None."""
    hdc_screen = user32.GetDC(None)
    if not hdc_screen:
        return None
    hdc_mem = None
    hbmp = None
    old = None
    try:
        hdc_mem = gdi32.CreateCompatibleDC(hdc_screen)
        if not hdc_mem:
            return None
        hbmp = gdi32.CreateCompatibleBitmap(hdc_screen, width, height)
        if not hbmp:
            return None
        old = gdi32.SelectObject(hdc_mem, hbmp)
        rendered = False
        for flags in (PW_RENDERFULLCONTENT, 0):
            if user32.PrintWindow(hwnd, hdc_mem, flags):
                rendered = True
                break
        if not rendered:
            return None
        bmi = BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = width
        bmi.bmiHeader.biHeight = -height  # top-down DIB
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = BI_RGB
        buffer = ctypes.create_string_buffer(width * height * 4)
        rows = gdi32.GetDIBits(
            hdc_mem, hbmp, 0, height, ctypes.cast(buffer, ctypes.c_void_p),
            ctypes.byref(bmi), DIB_RGB_COLORS,
        )
        if rows == 0:
            return None
        return Image.frombuffer("RGB", (width, height), buffer.raw, "raw", "BGRX", 0, 1).copy()
    finally:
        if hdc_mem is not None and old:
            gdi32.SelectObject(hdc_mem, old)
        if hbmp:
            gdi32.DeleteObject(hbmp)
        if hdc_mem:
            gdi32.DeleteDC(hdc_mem)
        user32.ReleaseDC(None, hdc_screen)


def _crop_window_image(rect, ImageGrab):
    bbox = (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))
    try:
        return ImageGrab.grab(bbox=bbox, all_screens=True)
    except TypeError:
        return ImageGrab.grab(bbox=bbox)


def _capture_window(hwnd: int, out_path: str | None, Image, ImageGrab) -> dict:
    if not user32.IsWindow(hwnd):
        raise SteerError(f"Window {hwnd} not found (list windows with 'windows')")
    rect = _get_window_rect(hwnd)
    width, height = int(rect.right - rect.left), int(rect.bottom - rect.top)
    if width <= 0 or height <= 0:
        raise SteerError(f"Window {hwnd} has no visible area ({width}x{height})")
    if user32.IsIconic(hwnd):
        raise SteerError(
            f"Window {hwnd} is minimized; activate/restore it first or capture the full display"
        )
    title = _get_window_title(hwnd)
    foreground = user32.GetForegroundWindow()
    printwindow = None
    try:
        printwindow = _printwindow_image(hwnd, width, height, Image)
    except Exception:
        printwindow = None

    image = None
    method = None
    warning = None
    if printwindow is not None and printwindow.getbbox() is not None:
        image, method = printwindow, "printwindow"
    else:
        crop = None
        crop_error = None
        try:
            crop = _crop_window_image(rect, ImageGrab)
        except Exception as exc:
            crop_error = exc
        if crop is not None and (crop.getbbox() is not None or printwindow is None):
            image, method = crop, "screen_crop"
        elif printwindow is not None:
            image, method = printwindow, "printwindow"
            warning = "captured image is entirely black; the app may block PrintWindow"
        else:
            raise SteerError(
                f"Window capture failed for {hwnd}: {crop_error or 'PrintWindow and screen crop both failed'}"
            )

    path = _save_image(image, out_path)
    result = {
        "ok": True, "action": "screenshot", "mode": "window", "method": method,
        "path": path, "width": image.width, "height": image.height,
        "originX": int(rect.left), "originY": int(rect.top),
        "window": int(hwnd), "title": title,
        "foreground": bool(hwnd == foreground),
    }
    if method == "screen_crop" and hwnd != foreground:
        result["note"] = "screen_crop of a non-foreground window may include overlapping windows"
    if warning:
        result["warning"] = warning
    return result


def take_screenshot(window: int | None, out_path: str | None) -> dict:
    Image, ImageGrab = _import_pil()
    if window is not None:
        return _capture_window(window, out_path, Image, ImageGrab)
    try:
        image = ImageGrab.grab(all_screens=True)
    except Exception as exc:
        raise SteerError(
            f"Screen capture failed: {exc}. Is the desktop locked or unavailable?"
        ) from exc
    vx, vy, vw, vh = _virtual_bounds()
    path = _save_image(image, out_path)
    result = {
        "ok": True, "action": "screenshot", "mode": "display", "method": "imagegrab",
        "path": path, "width": image.width, "height": image.height,
        "originX": vx, "originY": vy,
    }
    if (image.width, image.height) != (vw, vh):
        result["warning"] = (
            f"capture size {image.width}x{image.height} differs from virtual screen {vw}x{vh}"
        )
    return result


# ---------------------------------------------------------------------------
# Doctor
# ---------------------------------------------------------------------------

def collect_doctor() -> dict:
    try:
        import PIL
        pillow = getattr(PIL, "__version__", "unknown")
    except Exception:
        pillow = None
    vx, vy, vw, vh = _virtual_bounds()
    try:
        monitors = list_monitors()
    except Exception:
        monitors = []
    desktop = _input_desktop_info()
    desktop_name = (desktop.get("name") or "").lower()
    if not desktop.get("accessible") or not desktop.get("name"):
        locked = None
    else:
        locked = desktop_name != "default"
    try:
        foreground = active_window_info()
    except Exception:
        foreground = None
    return {
        "ok": True, "action": "doctor", "version": VERSION,
        "platform": "win32", "platformVersion": platform.platform(),
        "python": platform.python_version(), "script": os.path.abspath(__file__),
        "pillow": pillow, "screenshotAvailable": pillow is not None,
        "dpiAwareness": _dpi_awareness_name(),
        "screen": {
            "primaryWidth": int(user32.GetSystemMetrics(SM_CXSCREEN)),
            "primaryHeight": int(user32.GetSystemMetrics(SM_CYSCREEN)),
            "virtualX": vx, "virtualY": vy, "virtualWidth": vw, "virtualHeight": vh,
        },
        "monitors": monitors,
        "inputDesktop": desktop,
        "lockedOrSecureDesktop": locked,
        "foregroundWindow": foreground,
    }


# ---------------------------------------------------------------------------
# Command handlers
# ---------------------------------------------------------------------------

def _parse_hwnd(value) -> int:
    try:
        hwnd = int(str(value), 0)
    except (TypeError, ValueError):
        raise SteerError(f"Invalid window ID: {value!r} (expected the numeric id from 'windows')")
    if hwnd <= 0:
        raise SteerError(f"Invalid window ID: {value!r}")
    return hwnd


def cmd_doctor(_args) -> dict:
    return collect_doctor()


def cmd_windows(_args) -> dict:
    windows = list_windows()
    return {"ok": True, "action": "windows", "count": len(windows), "windows": windows}


def cmd_active_window(_args) -> dict:
    return {"ok": True, "action": "active-window", "window": active_window_info()}


def cmd_activate(args) -> dict:
    hwnd = _parse_hwnd(args.id)
    activate_window(hwnd)
    return {"ok": True, "action": "activate", "window": _window_info(hwnd, foreground=hwnd)}


def cmd_screenshot(args) -> dict:
    hwnd = _parse_hwnd(args.window) if args.window is not None else None
    return take_screenshot(hwnd, args.out)


def cmd_cursor(_args) -> dict:
    x, y = get_cursor_pos()
    return {"ok": True, "action": "cursor", "x": x, "y": y}


def cmd_move(args) -> dict:
    x, y = _to_pixel(args.x, "X"), _to_pixel(args.y, "Y")
    cx, cy = move_cursor(x, y)
    return {"ok": True, "action": "move", "x": x, "y": y, "cursorX": cx, "cursorY": cy}


def cmd_click(args) -> dict:
    if (args.x is None) != (args.y is None):
        raise SteerError("Provide both X and Y, or neither to click at the current cursor position")
    if args.x is None:
        x, y = get_cursor_pos()
    else:
        x, y = _to_pixel(args.x, "X"), _to_pixel(args.y, "Y")
    click_at(x, y, args.button, bool(args.double))
    return {
        "ok": True, "action": "click", "x": x, "y": y,
        "button": args.button, "double": bool(args.double),
    }


def cmd_drag(args) -> dict:
    x1 = _to_pixel(args.x1, "X1")
    y1 = _to_pixel(args.y1, "Y1")
    x2 = _to_pixel(args.x2, "X2")
    y2 = _to_pixel(args.y2, "Y2")
    if not (0 <= args.duration <= 10000):
        raise SteerError("--duration must be between 0 and 10000 milliseconds")
    drag_path(x1, y1, x2, y2, args.button, args.duration)
    return {
        "ok": True, "action": "drag",
        "fromX": x1, "fromY": y1, "toX": x2, "toY": y2, "button": args.button,
    }


def cmd_scroll(args) -> dict:
    x, y = _to_pixel(args.x, "X"), _to_pixel(args.y, "Y")
    amount_raw = args.amount
    if not math.isfinite(amount_raw) or amount_raw != int(amount_raw):
        raise SteerError("AMOUNT must be an integer number of wheel notches (negative scrolls down)")
    amount = int(amount_raw)
    if amount == 0:
        raise SteerError("AMOUNT must be nonzero (positive scrolls up, negative scrolls down)")
    if abs(amount) > 1000:
        raise SteerError("AMOUNT must be between -1000 and 1000")
    scroll_at(x, y, amount)
    return {"ok": True, "action": "scroll", "x": x, "y": y, "amount": amount}


def cmd_type(args) -> dict:
    if args.clear:
        clear_focused()
    type_text(args.text)
    return {
        "ok": True, "action": "type", "text": args.text,
        "cleared": bool(args.clear), "length": len(args.text),
    }


def cmd_key(args) -> dict:
    combo = send_combo(args.combo)
    return {"ok": True, "action": "key", "combo": combo}


def cmd_hotkey(args) -> dict:
    combo = send_combo("+".join(args.keys))
    return {"ok": True, "action": "hotkey", "combo": combo}


def cmd_clipboard(args) -> dict:
    if args.text is None:
        content = clipboard_get()
        return {
            "ok": True, "action": "read", "type": "text",
            "content": content, "length": len(content),
        }
    clipboard_set(args.text)
    return {
        "ok": True, "action": "write", "type": "text",
        "content": args.text, "length": len(args.text),
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

_KEY_HELP = (
    "Keys: a-z, 0-9, f1-f24; enter/return, tab, esc/escape, space, backspace, delete/del, "
    "insert/ins, home, end, pageup/pgup, pagedown/pgdn, up, down, left, right, capslock, "
    "numlock, scrolllock, printscreen/prtsc, pause, apps/menu; punctuation names: minus, "
    "equals, comma, period, slash, backslash, semicolon, apostrophe, backtick, leftbracket, "
    "rightbracket, plus (numpad +), subtract, multiply, divide, decimal.\n"
    "Modifiers: ctrl, shift, alt, win. cmd and command are accepted as aliases for ctrl.\n"
    "Join combo parts with '+', or use 'hotkey' with space-separated parts."
)

_KEY_EXAMPLES = (
    "\nexamples:\n"
    "  python steer_windows.py key ctrl+s\n"
    "  python steer_windows.py key enter\n"
    "  python steer_windows.py key alt+tab\n"
    "  python steer_windows.py key win+d\n"
    "  python steer_windows.py hotkey ctrl c\n"
)


class SteerParser(argparse.ArgumentParser):
    def error(self, message):
        raise SteerError(message)


def build_parser() -> SteerParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--json", action="store_true",
        help="Accepted for compatibility; output is always JSON",
    )
    parser = SteerParser(
        prog="steer_windows.py",
        description=(
            "Windows desktop automation for AI agents (fallback for the macOS steer CLI). "
            "Every command prints one JSON object."
        ),
        epilog=(
            "examples:\n"
            "  python steer_windows.py doctor\n"
            "  python steer_windows.py windows\n"
            "  python steer_windows.py screenshot --out shot.png\n"
            "  python steer_windows.py screenshot --window 123456 --out window.png\n"
            "  python steer_windows.py click --double 640 360\n"
            "  python steer_windows.py type \"hello world\"\n"
            "  python steer_windows.py key ctrl+s\n"
            "  python steer_windows.py hotkey alt tab\n"
            "  python steer_windows.py clipboard \"hello\"\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        parents=[common],
    )
    parser.add_argument("--version", action="version", version=f"steer_windows {VERSION}")
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")

    def add(name, func, help_text, **kwargs):
        description = kwargs.pop("description", help_text)
        kwargs.setdefault("formatter_class", argparse.RawDescriptionHelpFormatter)
        child = sub.add_parser(name, parents=[common], help=help_text,
                               description=description, **kwargs)
        child.set_defaults(func=func)
        return child

    add("doctor", cmd_doctor,
        "Report platform, DPI awareness, displays, input desktop, and foreground window")
    add("windows", cmd_windows,
        "List visible top-level windows in Z-order (alias: list-windows)",
        aliases=["list-windows"])
    add("active-window", cmd_active_window, "Show info for the current foreground window")

    child = add("activate", cmd_activate, "Restore and bring a window to the foreground by ID")
    child.add_argument("id", metavar="ID", help="Window ID from 'windows'")

    child = add("screenshot", cmd_screenshot,
                "Capture all displays or one window to PNG/JPEG; print path and dimensions")
    child.add_argument("--window", metavar="ID",
                       help="Capture only this window ID (default: all displays)")
    child.add_argument("--out", metavar="PATH",
                       help="Output .png or .jpg path (default: new PNG in the temp steer folder)")

    add("cursor", cmd_cursor, "Print the current cursor position")

    child = add("move", cmd_move, "Move the cursor to absolute screen pixel coordinates")
    child.add_argument("x", type=float, metavar="X")
    child.add_argument("y", type=float, metavar="Y")

    child = add("click", cmd_click,
                "Click at X Y (or at the current cursor position when X Y are omitted)")
    child.add_argument("x", nargs="?", type=float, metavar="X")
    child.add_argument("y", nargs="?", type=float, metavar="Y")
    child.add_argument("--button", choices=("left", "right", "middle"), default="left",
                       help="Mouse button (default: left)")
    child.add_argument("--double", action="store_true", help="Double-click")

    child = add("drag", cmd_drag, "Drag with a mouse button from X1 Y1 to X2 Y2")
    child.add_argument("x1", type=float, metavar="X1")
    child.add_argument("y1", type=float, metavar="Y1")
    child.add_argument("x2", type=float, metavar="X2")
    child.add_argument("y2", type=float, metavar="Y2")
    child.add_argument("--button", choices=("left", "right", "middle"), default="left",
                       help="Mouse button (default: left)")
    child.add_argument("--duration", type=int, default=300, metavar="MS",
                       help="Drag duration in milliseconds (default: 300)")

    child = add("scroll", cmd_scroll,
                "Scroll the mouse wheel at X Y; positive AMOUNT scrolls up, negative scrolls down")
    child.add_argument("x", type=float, metavar="X")
    child.add_argument("y", type=float, metavar="Y")
    child.add_argument("amount", type=float, metavar="AMOUNT",
                       help="Wheel notches; negative scrolls down (1 notch is usually 3 lines)")

    child = add("type", cmd_type, "Type Unicode text into the currently focused control")
    child.add_argument("text", metavar="TEXT",
                       help="Text to type (use -- before text that starts with '-')")
    child.add_argument("--clear", action="store_true",
                       help="Select all (Ctrl+A) and delete before typing")

    child = add("key", cmd_key,
                "Press a key or key combo such as ctrl+s, enter, tab, esc, alt+tab",
                epilog=_KEY_HELP + _KEY_EXAMPLES)
    child.add_argument("combo", metavar="COMBO")

    child = add("hotkey", cmd_hotkey,
                "Press a key combination given as separate arguments, e.g. 'hotkey ctrl c'",
                epilog=_KEY_HELP + _KEY_EXAMPLES)
    child.add_argument("keys", nargs="+", metavar="KEY")

    child = add("clipboard", cmd_clipboard,
                "Read clipboard text, or set it when TEXT is given")
    child.add_argument("text", nargs="?", metavar="TEXT",
                       help="Text to copy to the clipboard (omit to read)")

    return parser


def _emit(payload: dict) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def main(argv: list[str] | None = None) -> int:
    _enable_dpi_awareness()
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
        func = getattr(args, "func", None)
        if func is None:
            raise SteerError("No command given; run with --help to list commands")
        result = func(args)
        _emit(result)
        return 0
    except SteerError as exc:
        _emit({"ok": False, "error": str(exc)})
        return 1
    except SystemExit:
        raise
    except KeyboardInterrupt:
        _emit({"ok": False, "error": "Interrupted"})
        return 130
    except Exception as exc:
        _emit({"ok": False, "error": f"Unexpected error: {type(exc).__name__}: {exc}"})
        return 1


if __name__ == "__main__":
    for _stream in (sys.stdout, sys.stderr):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    sys.exit(main())
