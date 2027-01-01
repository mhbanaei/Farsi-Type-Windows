"""Direct Unicode typing into Windows apps with SendInput.

The Windows clipboard is never opened or changed. Text is sent as
KEYEVENTF_UNICODE key events (VK_PACKET) into the focused control of the
foreground window, so Persian letters, ZWNJ and punctuation arrive as
logical Unicode characters in Win32, Qt, Electron/Chromium, browsers and
most other Windows text fields.
"""

import ctypes
import time
from ctypes import wintypes

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

DEFAULT_CHUNK_UNITS = 10
DEFAULT_DELAY = 0.008


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_size_t)]


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", ctypes.c_long), ("dy", ctypes.c_long),
                ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_size_t)]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD),
                ("wParamH", wintypes.WORD)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT),
                ("hi", _HARDWAREINPUT)]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


def _setup():
    user32.SendInput.argtypes = [wintypes.UINT, ctypes.c_void_p,
                                 ctypes.c_int]
    user32.SendInput.restype = wintypes.UINT
    user32.GetForegroundWindow.argtypes = []
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.IsWindow.argtypes = [wintypes.HWND]
    user32.IsWindow.restype = wintypes.BOOL
    kernel32.GetLastError.argtypes = []
    kernel32.GetLastError.restype = wintypes.DWORD


_setup()


def foreground_window():
    """HWND of the current foreground window, or 0."""
    try:
        return int(user32.GetForegroundWindow() or 0)
    except Exception:
        return 0


def utf16_units(text):
    """Encode text to UTF-16 code units (surrogate pairs included)."""
    raw = str(text).encode("utf-16-le")
    return [raw[i] | (raw[i + 1] << 8) for i in range(0, len(raw), 2)]


def send_text(text, target_hwnd=None, chunk_units=DEFAULT_CHUNK_UNITS,
              delay=DEFAULT_DELAY):
    """Type text as Unicode into the focused control.

    target_hwnd: if given, typing stops as soon as another window becomes
    foreground, so text never lands in the wrong app.
    Returns (units_sent, ok, error_message). The clipboard is not touched.
    """
    if not text:
        return 0, True, ""
    if target_hwnd and not user32.IsWindow(target_hwnd):
        return 0, False, "Target window is gone"
    units = utf16_units(text)
    total = len(units)
    if total == 0:
        return 0, True, ""
    chunk_units = max(1, int(chunk_units))
    sent = 0
    while sent < total:
        if target_hwnd and foreground_window() != int(target_hwnd):
            return sent, False, "Target window lost focus"
        chunk = units[sent:sent + chunk_units]
        events = (_INPUT * (len(chunk) * 2))()
        for index, unit in enumerate(chunk):
            down = events[index * 2]
            down.type = INPUT_KEYBOARD
            down.u.ki.wVk = 0
            down.u.ki.wScan = unit
            down.u.ki.dwFlags = KEYEVENTF_UNICODE
            up = events[index * 2 + 1]
            up.type = INPUT_KEYBOARD
            up.u.ki.wVk = 0
            up.u.ki.wScan = unit
            up.u.ki.dwFlags = KEYEVENTF_UNICODE | KEYEVENTF_KEYUP
        kernel32.SetLastError(0)
        injected = int(user32.SendInput(
            len(events), ctypes.cast(events, ctypes.c_void_p),
            ctypes.sizeof(_INPUT)))
        if injected != len(events):
            err = int(kernel32.GetLastError())
            if err == 5:
                return sent, False, ("Windows blocked input (target app may "
                                     "be running as administrator)")
            return sent, False, f"Windows blocked input (error {err})"
        sent += len(chunk)
        if sent < total and delay > 0:
            time.sleep(delay)
    return sent, True, ""
