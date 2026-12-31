#!/usr/bin/env python
"""Persian Dictation - Persian voice typing for Windows.

Pipeline
--------
microphone (sounddevice, 16 kHz mono) -> energy VAD (phrase endpointing)
-> Google Web Speech (same free engine behind Google Docs voice typing)
   with automatic offline faster-whisper fallback on failure
-> the complete text of each finished phrase is inserted into the app's
   dark, editable chat box.

UI: compact dark floating window (drag by the top bar), tray icon, and a
global hotkey (default Ctrl+Alt+D, changeable in Settings).
"""

import ctypes
import io
import json
import math
import os
import queue
import sys
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from ctypes import (
    c_uint, c_int, c_ushort, c_size_t, c_long, c_ulong, c_bool, c_void_p,
    byref, sizeof, POINTER, wintypes,
)
from pathlib import Path


# ── Config, paths, logging ──────────────────────────────────────────────────

def _dir_writable(path):
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".write_test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True
    except Exception:
        return False


def _data_dir_candidates():
    out = []
    la = os.environ.get("LOCALAPPDATA")
    if la:
        out.append(Path(la) / "PersianDictation")
    try:
        base = Path(sys.executable).parent if getattr(sys, "frozen", False) \
            else Path(__file__).resolve().parent
        out.append(base / "PersianDictationData")
    except Exception:
        pass
    return out


_DATA_DIR = None


def app_data_dir():
    global _DATA_DIR
    if _DATA_DIR is not None:
        return _DATA_DIR
    for d in _data_dir_candidates():
        if _dir_writable(d):
            _DATA_DIR = d
            return d
    _DATA_DIR = _data_dir_candidates()[0]
    return _DATA_DIR


def find_models_dir(data_dir):
    own = data_dir / "models"
    if own.is_dir() and any(own.iterdir()):
        return own
    for d in _data_dir_candidates():
        m = d / "models"
        try:
            if m.is_dir() and any(m.iterdir()):
                return m
        except Exception:
            continue
    return own


LOG_PATH = app_data_dir() / "persian_dictation.log"
CONFIG_PATH = app_data_dir() / "config.json"
MODELS_DIR = find_models_dir(app_data_dir())

FALLBACK_MODEL = "large-v3-turbo"
_MODEL_REPOS = {
    "large-v3-turbo": "mobiuslabsgmbh/faster-whisper-large-v3-turbo",
    "large-v3": "Systran/faster-whisper-large-v3",
    "small": "Systran/faster-whisper-small",
}


def cached_model_root(key):
    """Return a models folder that already holds `key`, or None."""
    repo = _MODEL_REPOS.get(key, key).replace("/", "--")
    roots = [MODELS_DIR, app_data_dir() / "models"]
    for d in _data_dir_candidates():
        m = d / "models"
        if m not in roots:
            roots.append(m)
    for m in roots:
        folder = m / f"models--{repo}"
        try:
            if folder.is_dir() and any(folder.glob("snapshots/*/model.bin")):
                return m
        except Exception:
            continue
    return None


def writable_models_dir():
    """Pick the first models folder we can download into."""
    for d in (MODELS_DIR, app_data_dir() / "models"):
        if _dir_writable(d):
            return d
    return app_data_dir() / "models"


def log(msg):
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    try:
        if sys.stdout is not None:
            print(line, flush=True)
    except Exception:
        pass
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def setup_cuda_dlls():
    """Add pip-installed NVIDIA DLL folders (cuBLAS/cuDNN) to the DLL search path."""
    dirs = []
    try:
        import site
        for sp in site.getsitepackages():
            nv = Path(sp) / "nvidia"
            if nv.is_dir():
                for sub in ("cublas/bin", "cudnn/bin", "cuda_runtime/bin"):
                    d = nv / sub
                    if d.is_dir():
                        dirs.append(str(d))
    except Exception:
        pass
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        base = Path(sys._MEIPASS)
        for sub in ("nvidia/cublas/bin", "nvidia/cudnn/bin", "nvidia/cuda_runtime/bin"):
            d = base / sub
            if d.is_dir():
                dirs.append(str(d))
    # Frozen EXE: also look for NVIDIA DLLs installed by pip in a local Python.
    if getattr(sys, "frozen", False):
        import glob as _glob
        patterns = [
            os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "Python",
                         "Python3*", "Lib", "site-packages", "nvidia"),
            os.path.join(os.environ.get("ProgramFiles", ""), "Python3*",
                         "Lib", "site-packages", "nvidia"),
            r"C:\Python3*\Lib\site-packages\nvidia",
        ]
        found = []
        for pat in patterns:
            found.extend(_glob.glob(pat))
        for nv in found:
            for sub in ("cublas/bin", "cudnn/bin", "cuda_runtime/bin"):
                d = Path(nv) / sub
                if d.is_dir() and str(d) not in dirs:
                    dirs.append(str(d))
    for d in dirs:
        try:
            os.add_dll_directory(d)
            os.environ["PATH"] = d + os.pathsep + os.environ.get("PATH", "")
            log(f"cuda dll dir: {d}")
        except Exception as e:
            log(f"could not add dll dir {d}: {e}")


DEFAULT_CONFIG = {
    "hotkey": "ctrl+alt+d",
    "language": "fa",
    "mic": "",
    "device": "auto",
    "pos": None,
}


def load_config():
    cfg = dict(DEFAULT_CONFIG)
    if CONFIG_PATH.exists():
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                for k in DEFAULT_CONFIG:
                    if k in data:
                        cfg[k] = data[k]
        except Exception as e:
            log(f"config load error: {e}")
    return cfg


def save_config(cfg):
    payload = json.dumps(cfg, ensure_ascii=False, indent=2)
    tmp = CONFIG_PATH.with_suffix(".tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(payload)
        tmp.replace(CONFIG_PATH)
        return
    except Exception as e:
        log(f"config atomic save failed ({e}); falling back to direct write")
    try:
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            f.write(payload)
    except Exception as e:
        log(f"config direct save failed ({e})")


# ── Hotkeys ─────────────────────────────────────────────────────────────────

MOD_ALT, MOD_CTRL, MOD_SHIFT, MOD_WIN = 0x1, 0x2, 0x4, 0x8
HOTKEY_ID = 1
WM_HOTKEY = 0x0312
WM_SHOW_EXISTING = 0x8002

_MODS = {"alt": MOD_ALT, "ctrl": MOD_CTRL, "shift": MOD_SHIFT, "win": MOD_WIN}
_SPECIAL_VK = {
    "space": 0x20, "tab": 0x09, "enter": 0x0D, "return": 0x0D,
    "esc": 0x1B, "escape": 0x1B, "backspace": 0x08, "delete": 0x2E,
    "insert": 0x2D, "home": 0x24, "end": 0x23,
    "pageup": 0x21, "pagedown": 0x22,
    "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
}


def parse_hotkey(hotkey_str):
    """Parse 'ctrl+alt+d' -> (mods, vk). None if invalid."""
    if not hotkey_str:
        return None
    parts = [p.strip() for p in hotkey_str.lower().split("+")]
    key = parts[-1]
    if not key or key in _MODS:
        return None
    mods = 0
    for p in parts[:-1]:
        if p in _MODS:
            mods |= _MODS[p]
        elif p:
            return None
    if len(key) == 1 and key in "abcdefghijklmnopqrstuvwxyz":
        vk = ord(key.upper())
    elif key.isdigit() and len(key) == 1:
        vk = ord(key)
    elif key.startswith("f") and key[1:].isdigit() and 1 <= int(key[1:]) <= 24:
        vk = 0x70 + (int(key[1:]) - 1)
    elif key in _SPECIAL_VK:
        vk = _SPECIAL_VK[key]
    else:
        return None
    if mods == 0 and vk < 0x70:
        return None
    return mods, vk


def format_hotkey(hotkey_str):
    names = {"ctrl": "Ctrl", "alt": "Alt", "shift": "Shift", "win": "Win"}
    out = []
    for p in hotkey_str.split("+"):
        p = p.strip().lower()
        out.append(names.get(p, p.upper() if len(p) == 1 else p.capitalize()))
    return "+".join(out)


user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
shell32 = ctypes.windll.shell32
WNDPROC = ctypes.WINFUNCTYPE(c_long, wintypes.HWND, c_uint,
                             wintypes.WPARAM, wintypes.LPARAM)


class _WNDCLASSEXW(ctypes.Structure):
    _fields_ = (("cbSize", c_uint), ("style", c_uint),
                ("lpfnWndProc", WNDPROC), ("cbClsExtra", c_int),
                ("cbWndExtra", c_int), ("hInstance", wintypes.HINSTANCE),
                ("hIcon", wintypes.HANDLE), ("hCursor", wintypes.HANDLE),
                ("hbrBackground", wintypes.HANDLE),
                ("lpszMenuName", wintypes.LPCWSTR),
                ("lpszClassName", wintypes.LPCWSTR),
                ("hIconSm", wintypes.HANDLE))


class _Job:
    def __init__(self):
        self.event = threading.Event()
        self.ok = False


class HotkeyManager:
    """Hidden Win32 window + message pump on one dedicated thread."""

    CLASS_NAME = "PersianDictationHotkeyWindow"

    def __init__(self, on_hotkey, on_show=None):
        self.on_hotkey = on_hotkey
        self.on_show = on_show
        self._jobs = queue.Queue()
        self._stop = threading.Event()
        self._ready = threading.Event()
        self.hwnd = None
        self.current = ""
        self.error = ""
        self._wndproc_ref = None
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        self._ready.wait(5)

    @classmethod
    def show_existing(cls):
        """Ask the running instance to show its window. True if it exists."""
        try:
            user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
            user32.FindWindowW.restype = wintypes.HWND
            hwnd = user32.FindWindowW(cls.CLASS_NAME, None)
            if hwnd:
                user32.PostMessageW.argtypes = [wintypes.HWND, c_uint,
                                                wintypes.WPARAM, wintypes.LPARAM]
                user32.PostMessageW.restype = c_bool
                user32.PostMessageW(hwnd, WM_SHOW_EXISTING, 0, 0)
                return True
        except Exception as e:
            log(f"show_existing failed: {e}")
        return False

    def _setup_winapi(self):
        user32.DefWindowProcW.argtypes = [wintypes.HWND, c_uint,
                                          wintypes.WPARAM, wintypes.LPARAM]
        user32.DefWindowProcW.restype = c_long
        user32.RegisterClassExW.argtypes = [POINTER(_WNDCLASSEXW)]
        user32.RegisterClassExW.restype = c_ushort
        user32.CreateWindowExW.argtypes = [c_uint, wintypes.LPCWSTR,
                                           wintypes.LPCWSTR, c_uint,
                                           c_int, c_int, c_int, c_int,
                                           wintypes.HWND, wintypes.HMENU,
                                           wintypes.HINSTANCE, wintypes.LPVOID]
        user32.CreateWindowExW.restype = wintypes.HWND
        user32.LoadCursorW.argtypes = [wintypes.HANDLE, wintypes.LPCWSTR]
        user32.LoadCursorW.restype = wintypes.HANDLE
        user32.GetDesktopWindow.restype = wintypes.HWND
        user32.RegisterHotKey.argtypes = [wintypes.HWND, c_int, c_uint, c_uint]
        user32.RegisterHotKey.restype = c_bool
        user32.UnregisterHotKey.argtypes = [wintypes.HWND, c_int]
        user32.UnregisterHotKey.restype = c_bool
        user32.PeekMessageW.argtypes = [POINTER(wintypes.MSG), wintypes.HWND,
                                        c_uint, c_uint, c_uint]
        user32.PeekMessageW.restype = c_bool
        user32.TranslateMessage.argtypes = [POINTER(wintypes.MSG)]
        user32.DispatchMessageW.argtypes = [POINTER(wintypes.MSG)]
        user32.PostQuitMessage.argtypes = [c_int]
        kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        kernel32.GetModuleHandleW.restype = wintypes.HINSTANCE

    def _run(self):
        self._setup_winapi()

        @WNDPROC
        def wnd_proc(hwnd, msg, w_param, l_param):
            if msg == WM_HOTKEY:
                try:
                    self.on_hotkey()
                except Exception:
                    log("hotkey handler error:\n" + traceback.format_exc())
                return 0
            if msg == WM_SHOW_EXISTING:
                try:
                    if self.on_show is not None:
                        self.on_show()
                except Exception:
                    log("show handler error:\n" + traceback.format_exc())
                return 0
            return user32.DefWindowProcW(hwnd, msg, w_param, l_param)

        self._wndproc_ref = wnd_proc
        wc = _WNDCLASSEXW()
        wc.cbSize = sizeof(_WNDCLASSEXW)
        wc.lpfnWndProc = wnd_proc
        wc.hInstance = kernel32.GetModuleHandleW(None)
        wc.hCursor = user32.LoadCursorW(None, None)
        wc.lpszClassName = self.CLASS_NAME
        if not user32.RegisterClassExW(byref(wc)):
            self.error = "could not register hotkey window class"
            log(self.error)
            self._ready.set()
            return

        self.hwnd = user32.CreateWindowExW(
            0, self.CLASS_NAME, "PersianDictation", 0, 0, 0, 0, 0,
            user32.GetDesktopWindow(), wintypes.HMENU(0), wc.hInstance, None)
        if not self.hwnd:
            self.error = f"could not create hotkey window (err {kernel32.GetLastError()})"
            log(self.error)
            self._ready.set()
            return
        self._ready.set()

        while not self._stop.is_set():
            while True:
                try:
                    job = self._jobs.get_nowait()
                except queue.Empty:
                    break
                if job[0] == "set":
                    self._apply_with_result(job[1], job[2])
            msg = wintypes.MSG()
            if user32.PeekMessageW(byref(msg), self.hwnd, 0, 0, 1):
                user32.TranslateMessage(byref(msg))
                user32.DispatchMessageW(byref(msg))
            else:
                time.sleep(0.02)

    def _apply_with_result(self, hotkey_str, res):
        parsed = parse_hotkey(hotkey_str)
        if not parsed:
            res.ok = False
            res.event.set()
            return
        mods, vk = parsed
        old = self.current
        if old:
            user32.UnregisterHotKey(self.hwnd, HOTKEY_ID)
            self.current = ""
        if user32.RegisterHotKey(self.hwnd, HOTKEY_ID, mods, vk):
            self.current = hotkey_str
            res.ok = True
            res.event.set()
            return
        log(f"RegisterHotKey failed for {hotkey_str} (err {kernel32.GetLastError()})")
        if old:
            p = parse_hotkey(old)
            if p and user32.RegisterHotKey(self.hwnd, HOTKEY_ID, p[0], p[1]):
                self.current = old
        res.ok = False
        res.event.set()

    def set_hotkey(self, hotkey_str):
        if not parse_hotkey(hotkey_str) or not self.hwnd or self._stop.is_set():
            return False
        res = _Job()
        self._jobs.put(("set", hotkey_str, res))
        if not res.event.wait(3):
            return False
        return res.ok

    def stop(self):
        self._stop.set()
        if self.hwnd:
            try:
                user32.UnregisterHotKey(self.hwnd, HOTKEY_ID)
            except Exception:
                pass


# ── System tray (Win32 Shell_NotifyIconW) ───────────────────────────────────

class _NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = (
        ("cbSize", c_uint),
        ("hWnd", c_void_p),
        ("uID", c_uint),
        ("uFlags", c_uint),
        ("uCallbackMessage", c_uint),
        ("hIcon", c_void_p),
        ("szTip", ctypes.c_wchar * 128),
        ("dwState", c_uint),
        ("dwStateMask", c_uint),
        ("szInfo", ctypes.c_wchar * 256),
        ("uVersion", c_uint),
        ("szInfoTitle", ctypes.c_wchar * 64),
        ("dwInfoFlags", c_uint),
        ("guidItem", ctypes.c_byte * 16),
        ("hBalloonIcon", c_void_p),
    )


NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP = 0x1, 0x2, 0x4


class TrayIcon:
    """Tray icon with its own hidden window and right-click menu."""

    CLASS_NAME = "PersianDictationTrayWindow"
    WM_TRAY = 0x8001
    WM_LBUTTONUP = 0x0202
    WM_LBUTTONDBLCLK = 0x0203
    WM_RBUTTONUP = 0x0205

    def __init__(self, ico_path, tooltip, on_open, on_exit):
        self.ico_path = ico_path or ""
        self.tooltip = (tooltip or "Persian Dictation")[:120]
        self.on_open = on_open
        self.on_exit = on_exit
        self.hwnd = None
        self.hicon = None
        self.available = False
        self._nid = None
        self._wm_taskbar = 0
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._wndproc_ref = None
        threading.Thread(target=self._run, daemon=True).start()
        self._ready.wait(5)

    def _setup_winapi(self):
        user32.DefWindowProcW.argtypes = [wintypes.HWND, c_uint,
                                          wintypes.WPARAM, wintypes.LPARAM]
        user32.DefWindowProcW.restype = c_long
        user32.RegisterClassExW.argtypes = [POINTER(_WNDCLASSEXW)]
        user32.RegisterClassExW.restype = c_ushort
        user32.CreateWindowExW.argtypes = [c_uint, wintypes.LPCWSTR,
                                           wintypes.LPCWSTR, c_uint,
                                           c_int, c_int, c_int, c_int,
                                           wintypes.HWND, wintypes.HMENU,
                                           wintypes.HINSTANCE, wintypes.LPVOID]
        user32.CreateWindowExW.restype = wintypes.HWND
        user32.LoadCursorW.argtypes = [wintypes.HANDLE, wintypes.LPCWSTR]
        user32.LoadCursorW.restype = wintypes.HANDLE
        user32.GetDesktopWindow.restype = wintypes.HWND
        user32.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
        user32.RegisterWindowMessageW.restype = c_uint
        user32.LoadImageW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR,
                                      c_uint, c_int, c_int, c_uint]
        user32.LoadImageW.restype = c_void_p
        user32.LoadIconW.argtypes = [wintypes.HINSTANCE, c_void_p]
        user32.LoadIconW.restype = c_void_p
        user32.PeekMessageW.argtypes = [POINTER(wintypes.MSG), wintypes.HWND,
                                        c_uint, c_uint, c_uint]
        user32.PeekMessageW.restype = c_bool
        user32.TranslateMessage.argtypes = [POINTER(wintypes.MSG)]
        user32.DispatchMessageW.argtypes = [POINTER(wintypes.MSG)]
        shell32.Shell_NotifyIconW.argtypes = [c_uint, c_void_p]
        shell32.Shell_NotifyIconW.restype = c_bool
        kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        kernel32.GetModuleHandleW.restype = wintypes.HINSTANCE

    def _add_icon(self):
        nid = _NOTIFYICONDATAW()
        nid.cbSize = sizeof(_NOTIFYICONDATAW)
        nid.hWnd = self.hwnd
        nid.uID = 1
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = self.WM_TRAY
        nid.hIcon = self.hicon or 0
        nid.szTip = self.tooltip
        ok = shell32.Shell_NotifyIconW(NIM_ADD, byref(nid))
        err = kernel32.GetLastError()
        self._nid = nid
        self.available = bool(ok)
        log(f"tray icon {'added' if ok else 'failed'} (hwnd={self.hwnd} err={err})")

    def _menu(self, hwnd):
        user32.CreatePopupMenu.restype = c_void_p
        user32.AppendMenuW.argtypes = [c_void_p, c_uint, c_size_t, wintypes.LPCWSTR]
        user32.AppendMenuW.restype = c_bool
        user32.GetCursorPos.argtypes = [POINTER(wintypes.POINT)]
        user32.GetCursorPos.restype = c_bool
        user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        user32.SetForegroundWindow.restype = c_bool
        user32.TrackPopupMenu.argtypes = [c_void_p, c_uint, c_int, c_int, c_int,
                                          wintypes.HWND, c_void_p]
        user32.TrackPopupMenu.restype = c_int
        user32.DestroyMenu.argtypes = [c_void_p]
        user32.DestroyMenu.restype = c_bool
        user32.PostMessageW.argtypes = [wintypes.HWND, c_uint,
                                        wintypes.WPARAM, wintypes.LPARAM]
        user32.PostMessageW.restype = c_bool
        menu = user32.CreatePopupMenu()
        if not menu:
            return
        user32.AppendMenuW(menu, 0x0000, 1, "Open Persian Dictation")
        user32.AppendMenuW(menu, 0x0000, 2, "Exit")
        pt = wintypes.POINT()
        user32.GetCursorPos(byref(pt))
        user32.SetForegroundWindow(hwnd)
        cmd = user32.TrackPopupMenu(menu, 0x0002 | 0x0100, pt.x, pt.y, 0, hwnd, None)
        user32.DestroyMenu(menu)
        user32.PostMessageW(hwnd, 0, 0, 0)
        if cmd == 1:
            try:
                self.on_open()
            except Exception:
                log("tray open error:\n" + traceback.format_exc())
        elif cmd == 2:
            try:
                self.on_exit()
            except Exception:
                log("tray exit error:\n" + traceback.format_exc())

    def _run(self):
        self._setup_winapi()

        @WNDPROC
        def wnd_proc(hwnd, msg, w_param, l_param):
            if self._wm_taskbar and msg == self._wm_taskbar:
                self._add_icon()
                return 0
            if msg == self.WM_TRAY:
                event = int(l_param) & 0xFFFF
                if event in (self.WM_LBUTTONUP, self.WM_LBUTTONDBLCLK):
                    try:
                        self.on_open()
                    except Exception:
                        log("tray open error:\n" + traceback.format_exc())
                elif event == self.WM_RBUTTONUP:
                    self._menu(hwnd)
                return 0
            return user32.DefWindowProcW(hwnd, msg, w_param, l_param)

        self._wndproc_ref = wnd_proc
        wc = _WNDCLASSEXW()
        wc.cbSize = sizeof(_WNDCLASSEXW)
        wc.lpfnWndProc = wnd_proc
        wc.hInstance = kernel32.GetModuleHandleW(None)
        wc.hCursor = user32.LoadCursorW(None, None)
        wc.lpszClassName = self.CLASS_NAME
        if not user32.RegisterClassExW(byref(wc)):
            log("could not register tray window class")
            self._ready.set()
            return
        self.hwnd = user32.CreateWindowExW(
            0, self.CLASS_NAME, "PersianDictationTray", 0, 0, 0, 0, 0,
            user32.GetDesktopWindow(), wintypes.HMENU(0), wc.hInstance, None)
        if not self.hwnd:
            log("could not create tray window")
            self._ready.set()
            return
        self._wm_taskbar = user32.RegisterWindowMessageW("TaskbarCreated")
        hicon = 0
        try:
            if self.ico_path and os.path.exists(self.ico_path):
                hicon = user32.LoadImageW(None, self.ico_path, 1, 32, 32, 0x0010)
        except Exception:
            hicon = 0
        if not hicon:
            try:
                hicon = user32.LoadIconW(None, c_void_p(32512))
            except Exception:
                hicon = 0
        self.hicon = hicon
        self._add_icon()
        self._ready.set()

        while not self._stop.is_set():
            msg = wintypes.MSG()
            if user32.PeekMessageW(byref(msg), self.hwnd, 0, 0, 1):
                user32.TranslateMessage(byref(msg))
                user32.DispatchMessageW(byref(msg))
            else:
                time.sleep(0.02)

    def remove(self):
        try:
            if self._nid is not None:
                shell32.Shell_NotifyIconW(NIM_DELETE, byref(self._nid))
                self._nid = None
                self.available = False
        except Exception:
            pass

    def stop(self):
        self._stop.set()
        self.remove()
        if self.hwnd:
            try:
                user32.DestroyWindow(self.hwnd)
            except Exception:
                pass


# ── Speech helpers ──────────────────────────────────────────────────────────

SAMPLE_RATE = 16000
BLOCK = 512  # 32 ms

_TRANS = str.maketrans({"\u064a": "\u06cc", "\u0643": "\u06a9"})

GOOGLE_ENDPOINT = "https://www.google.com/speech-api/v2/recognize"
GOOGLE_KEY = "AIzaSyBOti4mM-6x9WDnZIjIeyEU21OpBXqWBgw"
GOOGLE_LANG = {"fa": "fa-IR", "en": "en-US"}


def clean_text(text):
    text = " ".join(str(text).split())
    return text.translate(_TRANS).strip()


def list_input_devices():
    out = []
    try:
        import sounddevice as sd
        for i, d in enumerate(sd.query_devices()):
            if int(d.get("max_input_channels", 0)) > 0:
                out.append((i, str(d.get("name", f"mic {i}"))))
    except Exception as e:
        log(f"could not list microphones: {e}")
    return out


def _flac_bytes(audio):
    import soundfile as sf
    buf = io.BytesIO()
    sf.write(buf, audio, SAMPLE_RATE, format="FLAC", subtype="PCM_16")
    return buf.getvalue()


def google_recognize(audio, language="fa-IR", timeout=20):
    """Call Google Web Speech (same free engine behind Chrome/Docs voice typing)."""
    if len(audio) < int(0.2 * SAMPLE_RATE):
        return ""
    flac = _flac_bytes(audio)
    params = urllib.parse.urlencode({
        "client": "chromium", "lang": language, "key": GOOGLE_KEY, "pFilter": 0,
    })
    req = urllib.request.Request(
        GOOGLE_ENDPOINT + "?" + params, data=flac,
        headers={"Content-Type": "audio/x-flac; rate=16000",
                 "User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", "replace")
    parts = []
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except Exception:
            continue
        for res in obj.get("result", []):
            alts = res.get("alternative") or []
            if alts and alts[0].get("transcript"):
                t = clean_text(alts[0]["transcript"])
                if t and (not parts or parts[-1] != t):
                    parts.append(t)
    return clean_text(" ".join(parts))


# ── Speech engine (final phrase text; Google with offline Whisper fallback) ─

class DictationEngine:
    def __init__(self, config, notify):
        self.cfg = config
        self.notify = notify
        self.model = None
        self.model_key = None
        self.device = None
        self.loading = False
        self.error = None
        self.listening = False
        self._model_gen = 0
        self._audio_q = queue.Queue()
        self._utterances = queue.Queue()
        self._stream = None
        self._capture_lock = threading.Lock()
        self._stop = threading.Event()
        self._prefer_whisper = False
        threading.Thread(target=self._audio_loop, daemon=True).start()
        threading.Thread(target=self._worker_loop, daemon=True).start()

    # ── offline Whisper model (fallback) ────────────────────────────────────
    def _load_model_sync(self, key, gen):
        try:
            import numpy as np
            setup_cuda_dlls()
            from faster_whisper import WhisperModel
            models_root = cached_model_root(key) or writable_models_dir()
            models_root.mkdir(parents=True, exist_ok=True)
            log(f"models dir: {models_root}")
            prefer = str(self.cfg.get("device", "auto") or "auto").lower()
            attempts = []
            if prefer in ("auto", "cuda"):
                attempts.append("cuda")
            if prefer in ("auto", "cpu"):
                attempts.append("cpu")
            if not attempts:
                attempts = ["cpu"]
            last_err = None
            for dev in attempts:
                if gen != self._model_gen or self._stop.is_set():
                    return False
                try:
                    ctype = "float16" if dev == "cuda" else "int8"
                    log(f"loading offline model '{key}' on {dev} ({ctype})")
                    m = WhisperModel(key, device=dev, compute_type=ctype,
                                     download_root=str(models_root))
                    # Warm-up runs a real encode; if CUDA/cuBLAS is missing,
                    # fall back to CPU here instead of failing mid-speech.
                    try:
                        rng = np.random.RandomState(0)
                        audio = rng.uniform(-0.02, 0.02, SAMPLE_RATE // 2).astype(np.float32)
                        list(m.transcribe(audio, language=self.cfg.get("language", "fa"),
                                          beam_size=1, vad_filter=False))
                    except Exception as e:
                        raise RuntimeError(f"warm-up failed on {dev}: {e}")
                    if gen != self._model_gen or self._stop.is_set():
                        return False
                    self.model = m
                    self.device = dev
                    self.model_key = key
                    self.loading = False
                    self.error = None
                    log(f"offline model ready on {dev}")
                    self.notify("ready", dev)
                    return True
                except Exception as e:
                    last_err = e
                    log(f"model load on {dev} failed: {e}")
            if gen != self._model_gen:
                return False
            self.loading = False
            self.error = str(last_err)
            self.notify("error", str(last_err))
            return False
        except Exception as e:
            if gen != self._model_gen:
                return False
            self.loading = False
            self.error = str(e)
            log("model load error:\n" + traceback.format_exc())
            self.notify("error", str(e))
            return False

    def _load_model_cpu_fallback(self, key, gen):
        """Load the same model on CPU after a CUDA runtime failure."""
        model = None
        try:
            from faster_whisper import WhisperModel
            models_root = cached_model_root(key) or writable_models_dir()
            models_root.mkdir(parents=True, exist_ok=True)
            log(f"reloading model '{key}' on cpu (int8)")
            m = WhisperModel(key, device="cpu", compute_type="int8",
                             download_root=str(models_root))
            if gen != self._model_gen or self._stop.is_set():
                return False
            model = m
            self.model = m
            self.device = "cpu"
            self.model_key = key
            self.loading = False
            self.error = None
            log("offline model ready on cpu")
            self.notify("ready", "cpu")
            return True
        except Exception as e:
            self.loading = False
            self.error = str(e)
            log(f"cpu fallback failed: {e}")
            self.notify("error", str(e))
            return False

    def _ensure_whisper_model(self):
        key = FALLBACK_MODEL
        if self.model is not None and self.model_key == key:
            return self.model
        self._model_gen += 1
        gen = self._model_gen
        self.loading = True
        self.error = None
        if not self.listening:
            self.notify("state", "loading")
        ok = self._load_model_sync(key, gen)
        if not ok or self.model is None:
            raise RuntimeError(self.error or "could not load offline model")
        return self.model

    # ── microphone ──────────────────────────────────────────────────────────
    def _mic_device(self):
        val = str(self.cfg.get("mic", "") or "").strip()
        if not val or val == "-1":
            return None
        try:
            return int(val)
        except ValueError:
            for i, name in list_input_devices():
                if name == val:
                    return i
            return None

    def _audio_cb(self, indata, frames, time_info, status):
        try:
            self._audio_q.put(indata[:, 0].copy())
        except Exception:
            pass

    def _drain_audio(self):
        while True:
            try:
                self._audio_q.get_nowait()
            except queue.Empty:
                return

    def start_capture(self):
        with self._capture_lock:
            if self._stream is not None:
                return
            import sounddevice as sd
            self._drain_audio()
            kwargs = {}
            dev = self._mic_device()
            if dev is not None:
                kwargs["device"] = dev
            stream = sd.InputStream(
                samplerate=SAMPLE_RATE, channels=1, dtype="float32",
                blocksize=BLOCK, callback=self._audio_cb, **kwargs)
            stream.start()
            self._stream = stream
            log(f"capture started (device={dev})")

    def stop_capture(self):
        with self._capture_lock:
            stream = self._stream
            self._stream = None
            if stream is not None:
                try:
                    stream.stop()
                    stream.close()
                except Exception:
                    pass
                self._audio_q.put(None)
                log("capture stopped")

    def restart_capture(self):
        if not self.listening:
            return
        self.stop_capture()
        time.sleep(0.05)
        try:
            self.start_capture()
        except Exception as e:
            log(f"capture restart failed: {e}")
            self.notify("capture_error", str(e))

    def set_listening(self, on):
        if on == self.listening:
            return
        if on:
            try:
                self.start_capture()
            except Exception as e:
                log(f"could not start capture: {e}")
                self.notify("capture_error", str(e))
                return
            self._prefer_whisper = False
            self.listening = True
            self.notify("state", "listening")
        else:
            self.listening = False
            self.stop_capture()
            self.notify("level", 0.0)
            self.notify("state", "idle")

    # ── audio processing / VAD ──────────────────────────────────────────────
    def _audio_loop(self):
        import numpy as np
        block_dur = BLOCK / SAMPLE_RATE
        pre_roll = deque(maxlen=max(2, int(0.3 / block_dur) + 1))
        buf = []
        speaking = False
        silence_blocks = 0
        speech_blocks = 0
        noise = 0.003
        level_tick = 0
        while not self._stop.is_set():
            try:
                block = self._audio_q.get(timeout=0.1)
            except queue.Empty:
                continue
            if block is None or not self.listening:
                if buf and speaking and speech_blocks * block_dur >= 0.2:
                    self._utterances.put(np.concatenate(buf).astype(np.float32))
                pre_roll.clear()
                buf = []
                speaking = False
                silence_blocks = 0
                speech_blocks = 0
                continue
            rms = float(np.sqrt(np.mean(block * block)))
            level_tick += 1
            if level_tick >= 4:
                level_tick = 0
                self.notify("level", min(1.0, rms * 10.0))
            threshold = max(0.006, noise * 2.5 + 0.002)
            if not speaking:
                if rms > threshold:
                    speaking = True
                    buf = list(pre_roll)
                    pre_roll.clear()
                    buf.append(block)
                    silence_blocks = 0
                    speech_blocks = 1
                else:
                    pre_roll.append(block)
                    noise = noise * 0.96 + rms * 0.04
                continue
            buf.append(block)
            if rms > threshold:
                speech_blocks += 1
                silence_blocks = 0
            else:
                silence_blocks += 1
            if silence_blocks * block_dur >= 0.8 or len(buf) * block_dur >= 20.0:
                if speech_blocks * block_dur >= 0.25:
                    self._utterances.put(np.concatenate(buf).astype(np.float32))
                pre_roll.clear()
                buf = []
                speaking = False
                silence_blocks = 0
                speech_blocks = 0

    # ── recognition worker ──────────────────────────────────────────────────
    def _transcribe_whisper(self, audio):
        model = self._ensure_whisper_model()
        t0 = time.time()
        segments, _info = model.transcribe(
            audio,
            language=self.cfg.get("language", "fa"),
            beam_size=5,
            vad_filter=True,
            condition_on_previous_text=False,
            without_timestamps=True,
        )
        text = clean_text(" ".join(seg.text for seg in segments))
        log(f"whisper in {time.time()-t0:.2f}s: {text!r}")
        return text

    def _transcribe(self, audio):
        if not self._prefer_whisper:
            lang = GOOGLE_LANG.get(self.cfg.get("language", "fa"), "fa-IR")
            t0 = time.time()
            try:
                text = google_recognize(audio, lang, timeout=20)
                log(f"google in {time.time()-t0:.2f}s: {text!r}")
                return text
            except Exception as e:
                self._prefer_whisper = True
                log(f"google failed ({e}); falling back to offline Whisper")
                self.notify("notice", "Google unavailable - using offline Whisper")
        return self._transcribe_whisper(audio)

    def _safe_transcribe(self, audio):
        try:
            return self._transcribe(audio)
        except Exception as e:
            if self.device == "cuda" and any(
                    k in str(e).lower() for k in ("cublas", "cudnn", "cuda")):
                # CUDA runtime vanished mid-run: reload once on CPU.
                log("CUDA runtime unavailable; reloading model on CPU")
                self._model_gen += 1
                gen = self._model_gen
                old = self.cfg.get("device", "auto")
                self.cfg["device"] = "cpu"
                try:
                    if self._load_model_cpu_fallback(self.model_key, gen):
                        return self._transcribe(audio)
                finally:
                    self.cfg["device"] = old
            raise

    def _worker_loop(self):
        while not self._stop.is_set():
            try:
                audio = self._utterances.get(timeout=0.2)
            except queue.Empty:
                continue
            if audio is None:
                continue
            if len(audio) < int(0.2 * SAMPLE_RATE):
                continue
            try:
                text = self._safe_transcribe(audio)
            except Exception:
                log("transcribe error:\n" + traceback.format_exc())
                self.notify("error", "Transcription failed")
                continue
            if text:
                self.notify("text", text)

    def shutdown(self):
        self._stop.set()
        self.listening = False
        self.stop_capture()
        self._utterances.put(None)
        self.model = None


# ── GUI (dark minimalist floating bar + editable chat box) ──────────────────

BG = "#262626"
CHAT_BG = "#1c1c1c"
TEXT = "#f2f2f2"
MUTED = "#8a8a8a"
ACCENT = "#5bc0f8"
AMBER = "#f0b45a"
RED = "#ff6b6b"
GREEN = "#5dd39e"
BTN_BG = "#333333"
BTN_HOVER = "#3f3f3f"
ENTRY_BG = "#333333"

WIN_W, WIN_H = 400, 330
CHAT_W, CHAT_H = WIN_W - 28, 164
TOP_H = 34
CTRL_H = 100

ERROR_ALREADY_EXISTS = 183


# ── icon drawing (Pillow, supersampled) ─────────────────────────────────────

def _down(img, size):
    from PIL import Image
    return img.resize((size, size), Image.LANCZOS)


def gear_icon(size=26, color=(242, 242, 242, 255)):
    from PIL import Image, ImageDraw
    ss = 4
    n = size * ss
    img = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    cx = cy = n / 2.0
    r_out, r_root, hole = n * 0.47, n * 0.34, n * 0.155
    teeth = 8
    pts = []
    for i in range(teeth):
        base = 2 * math.pi * i / teeth
        half = math.pi / teeth
        for frac, r in ((-0.64, r_root), (-0.30, r_out), (0.30, r_out), (0.64, r_root)):
            ang = base + frac * half
            pts.append((cx + r * math.cos(ang), cy + r * math.sin(ang)))
    d.polygon(pts, fill=color)
    alpha = img.getchannel("A")
    ad = ImageDraw.Draw(alpha)
    ad.ellipse([cx - hole, cy - hole, cx + hole, cy + hole], fill=0)
    ad.ellipse([cx - hole * 1.75, cy - hole * 1.75, cx + hole * 1.75, cy + hole * 1.75],
               outline=255, width=int(n * 0.06))
    img.putalpha(alpha)
    return _down(img, size)


def help_icon(size=26, color=(242, 242, 242, 255)):
    from PIL import Image, ImageDraw, ImageFont
    ss = 4
    n = size * ss
    img = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    m = n * 0.06
    d.ellipse([m, m, n - m, n - m], outline=color, width=int(n * 0.075))
    try:
        f = ImageFont.truetype("C:/Windows/Fonts/segoeuib.ttf", int(n * 0.56))
    except Exception:
        f = ImageFont.load_default()
    box = d.textbbox((0, 0), "?", font=f)
    w, h = box[2] - box[0], box[3] - box[1]
    d.text(((n - w) / 2 - box[0], (n - h) / 2 - box[1] - n * 0.02),
           "?", font=f, fill=color)
    return _down(img, size)


def _draw_mic(d, cx, cy, h, color):
    lw = max(2, int(h * 0.065))
    w = h * 0.34
    d.rounded_rectangle([cx - w / 2, cy - h * 0.46, cx + w / 2, cy + h * 0.05],
                        radius=w / 2, fill=color)
    d.arc([cx - h * 0.31, cy - h * 0.24, cx + h * 0.31, cy + h * 0.26],
          start=0, end=180, fill=color, width=lw)
    d.rounded_rectangle([cx - lw / 2, cy + h * 0.24, cx + lw / 2, cy + h * 0.42],
                        radius=lw / 2, fill=color)
    d.rounded_rectangle([cx - h * 0.17, cy + h * 0.39, cx + h * 0.17, cy + h * 0.39 + lw],
                        radius=lw / 2, fill=color)


def mic_button(size=72, active=False, hover=False):
    from PIL import Image, ImageDraw
    ss = 4
    n = size * ss
    img = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    fill = (47, 58, 68, 255) if active else ((52, 52, 52, 255) if hover else (38, 38, 38, 255))
    ring = ACCENT if active else ((95, 95, 95, 255) if hover else (72, 72, 72, 255))
    d.ellipse([2, 2, n - 3, n - 3], fill=fill, outline=ring, width=int(n * 0.022))
    _draw_mic(d, n / 2, n / 2, n * 0.52,
              (127, 214, 255, 255) if active else (91, 192, 248, 255))
    return _down(img, size)


def rounded_card(w, h, radius=14, fill=(28, 28, 28, 255),
                 border=(58, 58, 58, 255)):
    from PIL import Image, ImageDraw
    ss = 4
    img = Image.new("RGBA", (w * ss, h * ss), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([0, 0, w * ss - 1, h * ss - 1], radius=radius * ss,
                        fill=fill, outline=border, width=ss)
    return img.resize((w, h), Image.LANCZOS)


def make_tray_ico(path):
    from PIL import Image, ImageDraw
    ss = 4
    n = 64 * ss
    img = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse([2 * ss, 2 * ss, n - 2 * ss - 1, n - 2 * ss - 1],
              fill=(38, 38, 38, 255), outline=(91, 192, 248, 255), width=3 * ss)
    _draw_mic(d, n / 2, n / 2, n * 0.46, (91, 192, 248, 255))
    img = img.resize((64, 64), Image.LANCZOS)
    img.save(str(path), format="ICO",
             sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64)])


class App:
    def __init__(self):
        self.cfg = load_config()
        self.root = None
        self.engine = None
        self.hotkeys = None
        self.tray = None
        self.mutex_handle = None
        self._ui_q = queue.Queue()
        self._state = "loading"
        self._listening = False
        self._devices = []
        self._closing = False
        self._device = ""
        self._level = 0.0
        self._drag_offset = None
        self._status_item = None
        self._status_override = None
        self._flash_after_id = None
        self._mic_img_id = None
        self._mic_ring = None
        self._mic_hover = False
        self._images = {}
        self._img_refs = []
        self._target_hwnd = None
        self._root_hwnd = 0
        # widgets
        self.top_canvas = None
        self.chat_canvas = None
        self.chat = None
        self.placeholder_label = None
        self.placeholder_item = None
        self.controls = None
        self.settings_win = None
        self.help_win = None
        self.record_win = None
        self.mic_combo = None
        self.hotkey_entry = None
        self.hotkey_hint = None
        self.settings_info = None
        self._mic_name_to_id = {}

    # ── single instance ─────────────────────────────────────────────────────
    def acquire_single_instance(self):
        kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, c_bool, wintypes.LPCWSTR]
        kernel32.CreateMutexW.restype = wintypes.HANDLE
        self.mutex_handle = kernel32.CreateMutexW(
            None, False, "PersianDictation_SingleInstance_Mutex")
        return kernel32.GetLastError() != ERROR_ALREADY_EXISTS

    # ── thread-safe UI messaging ────────────────────────────────────────────
    def _post(self, fn):
        self._ui_q.put(fn)

    def _notify(self, kind, payload):
        self._ui_q.put((kind, payload))

    def _pump(self):
        try:
            while True:
                item = self._ui_q.get_nowait()
                if callable(item):
                    item()
                else:
                    kind, payload = item
                    self._handle_event(kind, payload)
        except queue.Empty:
            pass
        if not self._closing and self.root is not None:
            self.root.after(40, self._pump)

    def _handle_event(self, kind, payload):
        if kind == "state":
            state = "ready" if payload == "idle" else payload
            if state == "loading" and self._listening:
                # Offline fallback model is loading while listening.
                return
            self._set_state(state)
        elif kind == "ready":
            self._device = str(payload)
            if not self._listening:
                self._set_state("ready")
            self._update_settings_info()
        elif kind == "error":
            if self.engine is not None and self.engine.listening:
                self.engine.set_listening(False)
            self._listening = False
            self._set_state("error")
            self._flash_status("Error: " + str(payload)[:44], RED, 6000)
            self._refresh_mic_visual()
            self._update_settings_info()
        elif kind == "capture_error":
            if self.engine is not None and self.engine.listening:
                self.engine.set_listening(False)
            self._listening = False
            self._set_state("error")
            self._flash_status("Microphone error: " + str(payload)[:36], RED, 6000)
            self._refresh_mic_visual()
        elif kind == "notice":
            self._flash_status(str(payload), AMBER, 4500)
        elif kind == "text":
            text = str(payload)
            self._insert_text(text)
            self._paste_to_target(text)
        elif kind == "level":
            self._set_level(float(payload))

    # ── status + mic visual ─────────────────────────────────────────────────
    def _refresh_status_text(self):
        if self.top_canvas is None or self._status_item is None:
            return
        if self._status_override is not None:
            txt, color = self._status_override
        else:
            base, color = {
                "loading": ("Loading offline model...", AMBER),
                "ready": ("Ready", MUTED),
                "listening": ("Listening", ACCENT),
                "error": ("Error", RED),
            }.get(self._state, (self._state.capitalize(), MUTED))
            hot = format_hotkey(self.cfg.get("hotkey", ""))
            txt = f"{base}  ·  {hot}" if hot else base
        self.top_canvas.itemconfig(self._status_item, text=txt, fill=color)

    def _flash_status(self, msg, color=AMBER, ms=4500):
        self._status_override = (msg, color)
        if self._flash_after_id is not None:
            try:
                self.root.after_cancel(self._flash_after_id)
            except Exception:
                pass
        self._refresh_status_text()
        self._flash_after_id = self.root.after(ms, self._clear_flash)

    def _clear_flash(self):
        self._flash_after_id = None
        self._status_override = None
        self._refresh_status_text()

    def _set_state(self, state):
        self._state = state
        self._refresh_status_text()
        self._refresh_mic_visual()
        self._update_placeholder()
        self._update_settings_info()

    def _refresh_mic_visual(self):
        if self.controls is None or self._mic_img_id is None:
            return
        if self._listening:
            key = "mic_active"
        elif self._mic_hover:
            key = "mic_hover"
        else:
            key = "mic_idle"
        self.controls.itemconfig(self._mic_img_id, image=self._images[key])
        if self._listening:
            w = 2 + int(7 * max(0.0, min(1.0, self._level)))
            self.controls.itemconfig(self._mic_ring, outline=ACCENT, width=w)
        else:
            self.controls.itemconfig(self._mic_ring, outline="", width=0)

    def _set_level(self, value):
        self._level = value
        if self._listening and self.controls is not None:
            w = 2 + int(7 * max(0.0, min(1.0, value)))
            self.controls.itemconfig(self._mic_ring, outline=ACCENT, width=w)

    def _set_mic_hover(self, on):
        if self._mic_hover == on:
            return
        self._mic_hover = on
        self._refresh_mic_visual()

    # ── editable chat box ───────────────────────────────────────────────────
    def _chat_text(self):
        if self.chat is None:
            return ""
        return self.chat.get("1.0", "end-1c")

    def _update_placeholder(self):
        if self.chat_canvas is None or self.placeholder_item is None:
            return
        content = self._chat_text().strip()
        try:
            focused = self.root.focus_get() is self.chat
        except Exception:
            focused = False
        if content or focused:
            self.chat_canvas.itemconfigure(self.placeholder_item, state="hidden")
        else:
            self.placeholder_label.config(
                text="Listening..." if self._listening else "Tap the mic and speak...")
            self.chat_canvas.itemconfigure(self.placeholder_item, state="normal")

    def _on_chat_focus_in(self, _event=None):
        if self.chat_canvas is not None:
            self.chat_canvas.itemconfigure(self.placeholder_item, state="hidden")

    def _on_chat_key(self, _event=None):
        if self.chat is not None:
            self.chat.tag_add("rtl", "1.0", "end")
        self._update_placeholder()

    def _insert_text(self, text):
        text = clean_text(text)
        if not text or self.chat is None:
            return
        cur = self._chat_text()
        prefix = " " if cur and not cur.endswith((" ", "\n")) else ""
        self.chat.insert("end", prefix + text)
        self.chat.tag_add("rtl", "1.0", "end")
        self.chat.see("end")
        try:
            self.chat.edit_separator()
        except Exception:
            pass
        self._update_placeholder()

    def _clear_transcript(self):
        if self.chat is None:
            return
        self.chat.delete("1.0", "end")
        try:
            self.chat.edit_reset()
        except Exception:
            pass
        self._update_placeholder()

    # ── actions ─────────────────────────────────────────────────────────────
    def _on_hotkey_pressed(self):
        """Capture the target window on the hotkey thread, then toggle."""
        try:
            fg = user32.GetForegroundWindow()
        except Exception:
            fg = None
        target = fg if (fg and fg != self._root_hwnd) else None
        def _do():
            self._target_hwnd = target
            self.toggle_listening(target_hwnd=target, capture=False)
        self._post(_do)

    def toggle_listening(self, target_hwnd=None, capture=True):
        if self._closing:
            return
        if self._listening:
            self._listening = False
            self._target_hwnd = None
            if self.engine is not None:
                self.engine.set_listening(False)
            self._refresh_mic_visual()
            self._update_placeholder()
            return
        if capture and target_hwnd is None:
            try:
                fg = user32.GetForegroundWindow()
                root_hwnd = self._root_hwnd or (int(self.root.winfo_id()) if self.root is not None else 0)
                target_hwnd = fg if fg and fg != root_hwnd else None
            except Exception:
                target_hwnd = None
        self._target_hwnd = target_hwnd
        self._listening = True
        self._show_window(focus=False)
        if self._target_hwnd:
            try:
                self._focus_window(self._target_hwnd)
            except Exception:
                pass
        if self.engine is not None:
            self.engine.set_listening(True)
        self._refresh_mic_visual()
        self._update_placeholder()

    def _focus_window(self, hwnd):
        if not hwnd:
            return False
        try:
            user32.IsWindow.argtypes = [wintypes.HWND]
            user32.IsWindow.restype = c_bool
            if not user32.IsWindow(hwnd):
                return False
        except Exception:
            pass
        try:
            user32.ShowWindow.argtypes = [wintypes.HWND, c_int]
            user32.ShowWindow.restype = c_bool
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        except Exception:
            pass
        try:
            user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, c_void_p]
            user32.GetWindowThreadProcessId.restype = c_uint
            kernel32.GetCurrentThreadId.restype = c_uint
            user32.keybd_event(0, 0, 0, 0)
            time.sleep(0.02)
            fg = user32.GetForegroundWindow()
            fg_thread = user32.GetWindowThreadProcessId(fg, None)
            cur_thread = kernel32.GetCurrentThreadId()
            attached = False
            if fg_thread and fg_thread != cur_thread:
                user32.AttachThreadInput.argtypes = [c_uint, c_uint, c_bool]
                user32.AttachThreadInput.restype = c_bool
                attached = bool(user32.AttachThreadInput(fg_thread, cur_thread, True))
            user32.SetForegroundWindow.argtypes = [wintypes.HWND]
            user32.SetForegroundWindow.restype = c_bool
            user32.SetForegroundWindow(hwnd)
            if attached:
                user32.AttachThreadInput(fg_thread, cur_thread, False)
            return True
        except Exception as e:
            log(f"focus window failed: {e}")
            return False

    def _set_clipboard_text(self, text):
        CF_UNICODETEXT = 13
        GMEM_MOVEABLE = 0x0002
        GMEM_ZEROINIT = 0x0040
        user32.OpenClipboard.argtypes = [wintypes.HWND]
        user32.OpenClipboard.restype = c_bool
        user32.EmptyClipboard.restype = c_bool
        user32.SetClipboardData.argtypes = [c_uint, wintypes.HANDLE]
        user32.SetClipboardData.restype = wintypes.HANDLE
        user32.CloseClipboard.restype = c_bool
        kernel32.GlobalAlloc.argtypes = [c_uint, c_size_t]
        kernel32.GlobalAlloc.restype = wintypes.HANDLE
        kernel32.GlobalLock.argtypes = [wintypes.HANDLE]
        kernel32.GlobalLock.restype = c_void_p
        kernel32.GlobalUnlock.argtypes = [wintypes.HANDLE]
        kernel32.GlobalUnlock.restype = c_bool
        try:
            kernel32.GlobalFree.argtypes = [wintypes.HANDLE]
            kernel32.GlobalFree.restype = wintypes.HANDLE
        except Exception:
            pass
        h = kernel32.GlobalAlloc(GMEM_MOVEABLE | GMEM_ZEROINIT,
                                 (len(text) + 1) * 2)
        if not h:
            return False
        ptr = kernel32.GlobalLock(h)
        if ptr:
            ctypes.memmove(ptr, text.encode("utf-16-le"), len(text) * 2)
            kernel32.GlobalUnlock(h)
        opened = False
        for _ in range(5):
            if user32.OpenClipboard(None):
                opened = True
                break
            time.sleep(0.02)
        if not opened:
            try:
                kernel32.GlobalFree(h)
            except Exception:
                pass
            return False
        user32.EmptyClipboard()
        res = user32.SetClipboardData(CF_UNICODETEXT, h)
        user32.CloseClipboard()
        if not res:
            try:
                kernel32.GlobalFree(h)
            except Exception:
                pass
            return False
        return True

    def _send_paste_keys(self):
        INPUT_KEYBOARD = 1
        KEYEVENTF_KEYUP = 0x0002
        VK_CONTROL, VK_V = 0x11, 0x56

        class KEYBDINPUT(ctypes.Structure):
            _fields_ = [("wVk", c_ushort), ("wScan", c_ushort),
                        ("dwFlags", c_uint), ("time", c_uint),
                        ("dwExtraInfo", c_size_t)]

        class MOUSEINPUT(ctypes.Structure):
            _fields_ = [("dx", c_long), ("dy", c_long),
                        ("mouseData", c_uint), ("dwFlags", c_uint),
                        ("time", c_uint), ("dwExtraInfo", c_size_t)]

        class HARDWAREINPUT(ctypes.Structure):
            _fields_ = [("uMsg", c_uint), ("wParamL", c_ushort),
                        ("wParamH", c_ushort)]

        class _INPUT_U(ctypes.Union):
            _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT),
                        ("hi", HARDWAREINPUT)]

        class INPUT(ctypes.Structure):
            _fields_ = [("type", c_uint), ("u", _INPUT_U)]

        arr = (INPUT * 4)()
        arr[0].type = INPUT_KEYBOARD
        arr[0].u.ki.wVk = VK_CONTROL
        arr[1].type = INPUT_KEYBOARD
        arr[1].u.ki.wVk = VK_V
        arr[2].type = INPUT_KEYBOARD
        arr[2].u.ki.wVk = VK_V
        arr[2].u.ki.dwFlags = KEYEVENTF_KEYUP
        arr[3].type = INPUT_KEYBOARD
        arr[3].u.ki.wVk = VK_CONTROL
        arr[3].u.ki.dwFlags = KEYEVENTF_KEYUP
        user32.SendInput.argtypes = [c_uint, ctypes.POINTER(INPUT), c_int]
        user32.SendInput.restype = c_uint
        user32.SendInput(4, arr, ctypes.sizeof(INPUT))

    def _paste_to_target(self, text):
        hwnd = getattr(self, "_target_hwnd", None)
        if not hwnd or not text:
            return
        try:
            user32.IsWindow.argtypes = [wintypes.HWND]
            user32.IsWindow.restype = c_bool
            if not user32.IsWindow(hwnd):
                self._target_hwnd = None
                return
        except Exception:
            pass
        try:
            self._focus_window(hwnd)
            time.sleep(0.1)
            if self._set_clipboard_text(text):
                self._send_paste_keys()
                self._flash_status("Pasted", GREEN, 1500)
            else:
                self._flash_status("Clipboard failed", RED, 3000)
        except Exception as e:
            log(f"paste to target failed: {e}")

    def _show_window(self, focus=True):
        if self.root is None:
            return
        self.root.deiconify()
        self.root.lift()
        if focus:
            self.root.focus_force()

    def _on_close_click(self):
        """X button: hide to the system tray (exit if tray is unavailable)."""
        if self.tray is not None and self.tray.available:
            try:
                self.root.withdraw()
                log("window hidden to tray")
                return
            except Exception:
                pass
        self._exit_app()

    def _apply_hotkey(self, hotkey_str):
        hotkey_str = hotkey_str.strip().lower()
        if not parse_hotkey(hotkey_str):
            if self.hotkey_hint is not None:
                self.hotkey_hint.config(text="Invalid combination", fg=RED)
            return False
        if self.hotkeys is None or not self.hotkeys.set_hotkey(hotkey_str):
            if self.hotkey_hint is not None:
                self.hotkey_hint.config(text="This key is used by another app", fg=RED)
            return False
        self.cfg["hotkey"] = hotkey_str
        save_config(self.cfg)
        if self.hotkey_entry is not None:
            self.hotkey_entry.config(state="normal")
            self.hotkey_entry.delete(0, "end")
            self.hotkey_entry.insert(0, format_hotkey(hotkey_str))
            self.hotkey_entry.config(state="readonly")
        if self.hotkey_hint is not None:
            self.hotkey_hint.config(text="Saved", fg=GREEN)
        self._refresh_status_text()
        return True

    def _capture_hotkey(self):
        if self.record_win is not None and self.record_win.winfo_exists():
            self.record_win.lift()
            return
        import tkinter as tk
        top = self._blank_window(340, 190)
        self.record_win = top
        bg = BG
        tk.Label(top, text="Press the key combination now", bg=bg, fg=TEXT,
                 font=("Segoe UI", 11, "bold")).pack(pady=(26, 4))
        tk.Label(top, text="For example Ctrl+Alt+D or F9   (Esc = cancel)",
                 bg=bg, fg=MUTED, font=("Segoe UI", 9)).pack()
        preview = tk.Label(top, text="", bg=bg, fg=GREEN, font=("Segoe UI", 11))
        preview.pack(pady=(16, 0))
        result = {"value": None}
        modifier_names = {
            "Control_L", "Control_R", "Shift_L", "Shift_R", "Alt_L", "Alt_R",
            "Win_L", "Win_R", "Super_L", "Super_R",
        }
        aliases = {"return": "enter", "prior": "pageup", "next": "pagedown",
                   "escape": "esc"}

        def close(_event=None):
            try:
                top.grab_release()
            except Exception:
                pass
            top.destroy()
            self.record_win = None

        def on_key(event):
            ks = event.keysym
            if ks == "Escape":
                close()
                return "break"
            if ks in modifier_names:
                return "break"
            state = event.state
            mods = []
            if state & 0x0004:
                mods.append("ctrl")
            if state & 0x0008:
                mods.append("alt")
            if state & 0x0001:
                mods.append("shift")
            key = aliases.get(ks.lower(), ks.lower())
            candidate = "+".join(mods + [key])
            if parse_hotkey(candidate):
                result["value"] = candidate
                close()
            else:
                preview.config(text="Not valid. Add Ctrl/Alt or use F1-F12", fg=RED)
            return "break"

        top.bind("<KeyPress>", on_key)
        top.protocol("WM_DELETE_WINDOW", close)
        self._center_window(top, 340, 190)
        top.update_idletasks()
        top.deiconify()
        top.lift()
        top.focus_force()
        try:
            top.grab_set()
        except Exception:
            pass
        self.root.wait_window(top)
        if result["value"]:
            self._apply_hotkey(result["value"])

    def _on_mic_selected(self, _event=None):
        if self.mic_combo is None:
            return
        name = self.mic_combo.get()
        device = self._mic_name_to_id.get(name, "-1")
        self.cfg["mic"] = "" if device == "-1" else str(device)
        save_config(self.cfg)
        if self.engine is not None:
            self.engine.restart_capture()

    def _update_settings_info(self):
        if self.settings_info is None:
            return
        try:
            if not self.settings_info.winfo_exists():
                return
        except Exception:
            return
        if self.engine is not None and self.engine.model is not None:
            dev = "GPU (CUDA)" if self.engine.device == "cuda" else "CPU"
            txt = f"Google speech (online)  ·  offline fallback ready on {dev}"
        elif self.engine is not None and self.engine.error:
            txt = "Google speech (online)  ·  offline fallback error"
        else:
            txt = "Google speech (online)  ·  offline Whisper starts if needed"
        self.settings_info.config(text=txt)

    # ── windows (borderless dark, rounded) ──────────────────────────────────
    def _blank_window(self, w, h):
        import tkinter as tk
        top = tk.Toplevel(self.root)
        top.withdraw()
        top.overrideredirect(True)
        top.configure(bg=BG)
        top.geometry(f"{w}x{h}")
        self._apply_round_region(top, w, h, 16)
        return top

    def _apply_round_region(self, win, w, h, radius=18):
        try:
            win.update_idletasks()
            hwnd = user32.GetParent(win.winfo_id()) or win.winfo_id()
            gdi32 = ctypes.windll.gdi32
            gdi32.CreateRoundRectRgn.restype = c_void_p
            gdi32.CreateRoundRectRgn.argtypes = [c_int, c_int, c_int, c_int, c_int, c_int]
            rgn = gdi32.CreateRoundRectRgn(0, 0, w + 1, h + 1, radius, radius)
            user32.SetWindowRgn.argtypes = [wintypes.HWND, c_void_p, c_bool]
            user32.SetWindowRgn(hwnd, rgn, True)
        except Exception as e:
            log(f"round region failed: {e}")

    def _center_window(self, win, w, h):
        try:
            x = self.root.winfo_rootx() + (self.root.winfo_width() - w) // 2
            y = self.root.winfo_rooty() + (self.root.winfo_height() - h) // 2
            sw = win.winfo_screenwidth()
            sh = win.winfo_screenheight()
            x = max(0, min(x, sw - w))
            y = max(0, min(y, sh - h))
            win.geometry(f"{w}x{h}+{x}+{y}")
        except Exception:
            win.geometry(f"{w}x{h}")

    def _make_dark_dialog(self, w, h, title):
        """Create a borderless dark dialog with a header: title + X + drag."""
        import tkinter as tk
        top = self._blank_window(w, h)
        header = tk.Canvas(top, width=w, height=40, bg=BG, highlightthickness=0)
        header.pack(fill="x")
        header.create_text(18, 20, text=title, anchor="w", fill=TEXT,
                           font=("Segoe UI", 13, "bold"))
        header.create_line(w - 25, 14, w - 13, 26, fill="#e6e6e6", width=2, tags="x")
        header.create_line(w - 13, 14, w - 25, 26, fill="#e6e6e6", width=2, tags="x")
        header.tag_bind("x", "<Button-1>", lambda e: self._close_dialog(top))
        header.tag_bind("x", "<Enter>", lambda e: header.configure(cursor="hand2"))
        header.tag_bind("x", "<Leave>", lambda e: header.configure(cursor=""))
        self._bind_window_drag(header, top)
        body = tk.Frame(top, bg=BG)
        body.pack(fill="both", expand=True, padx=20, pady=(2, 14))
        self._center_window(top, w, h)
        top.deiconify()
        top.lift()
        top.focus_force()
        return top, header, body

    def _close_dialog(self, top):
        try:
            top.destroy()
        except Exception:
            pass
        if top is self.settings_win:
            self.settings_win = None
            self.mic_combo = None
            self.hotkey_entry = None
            self.hotkey_hint = None
            self.settings_info = None
        elif top is self.help_win:
            self.help_win = None
        elif top is self.record_win:
            self.record_win = None

    def _bind_window_drag(self, widget, win):
        def start(e):
            win._drag_off = (e.x_root - win.winfo_x(), e.y_root - win.winfo_y())

        def move(e):
            off = getattr(win, "_drag_off", None)
            if off:
                win.geometry(f"+{e.x_root - off[0]}+{e.y_root - off[1]}")

        def end(e):
            win._drag_off = None

        widget.bind("<ButtonPress-1>", start)
        widget.bind("<B1-Motion>", move)
        widget.bind("<ButtonRelease-1>", end)

    def _dark_combobox_style(self, top):
        from tkinter import ttk
        top.option_add("*TCombobox*Listbox.background", "#333333")
        top.option_add("*TCombobox*Listbox.foreground", "#f0f0f0")
        top.option_add("*TCombobox*Listbox.selectBackground", "#4a90c2")
        top.option_add("*TCombobox*Listbox.selectForeground", "#ffffff")
        style = ttk.Style(top)
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure(
            "Dark.TCombobox", fieldbackground=ENTRY_BG, background="#3a3a3a",
            foreground=TEXT, arrowcolor=TEXT, bordercolor="#4a4a4a",
            lightcolor=ENTRY_BG, darkcolor=ENTRY_BG, padding=4)
        style.map(
            "Dark.TCombobox",
            fieldbackground=[("readonly", ENTRY_BG)],
            foreground=[("readonly", TEXT)],
            selectbackground=[("readonly", ENTRY_BG)],
            selectforeground=[("readonly", TEXT)],
            arrowcolor=[("readonly", TEXT)])

    def _open_settings(self):
        import tkinter as tk
        from tkinter import ttk
        if self.settings_win is not None and self.settings_win.winfo_exists():
            self.settings_win.lift()
            self.settings_win.focus_force()
            return
        sw, sh = 384, 312
        top, header, body = self._make_dark_dialog(sw, sh, "Settings")
        self.settings_win = top
        self._dark_combobox_style(top)
        body.columnconfigure(1, weight=1)

        def label(row, text, pady=(12, 0)):
            tk.Label(body, text=text, bg=BG, fg=MUTED, font=("Segoe UI", 9),
                     anchor="w").grid(row=row, column=0, sticky="w",
                                      padx=(0, 10), pady=pady)

        # shortcut
        label(0, "Shortcut")
        sframe = tk.Frame(body, bg=BG)
        sframe.grid(row=0, column=1, sticky="ew", pady=(12, 0))
        self.hotkey_entry = tk.Entry(
            sframe, font=("Segoe UI", 10), relief="flat", bd=0,
            bg=ENTRY_BG, fg=TEXT, justify="center", insertbackground=TEXT)
        self.hotkey_entry.insert(0, format_hotkey(self.cfg["hotkey"]))
        self.hotkey_entry.config(state="readonly", readonlybackground=ENTRY_BG)
        self.hotkey_entry.pack(side="left", fill="x", expand=True, ipady=5, padx=(0, 6))
        tk.Button(sframe, text="Record", command=self._capture_hotkey,
                  bg="#3b3b3b", fg=TEXT, activebackground="#4a4a4a",
                  activeforeground=TEXT, relief="flat", bd=0, padx=10, pady=5,
                  cursor="hand2", font=("Segoe UI", 9)).pack(side="right")
        self.hotkey_hint = tk.Label(body, text="", bg=BG, fg=MUTED,
                                    font=("Segoe UI", 8), anchor="w")
        self.hotkey_hint.grid(row=1, column=1, sticky="w", padx=(2, 0), pady=(2, 0))

        # microphone
        label(2, "Microphone")
        self._devices = list_input_devices()
        self._mic_name_to_id = {}
        mic_names = ["System default"]
        for idx, name in self._devices:
            lbl = f"{name} ({idx})"
            self._mic_name_to_id[lbl] = idx
            mic_names.append(lbl)
        self.mic_combo = ttk.Combobox(
            body, state="readonly", style="Dark.TCombobox",
            font=("Segoe UI", 8), values=mic_names)
        selected_mic = None
        cur_mic = str(self.cfg.get("mic", "") or "")
        for lbl, idx in self._mic_name_to_id.items():
            if str(idx) == cur_mic:
                selected_mic = lbl
        self.mic_combo.set(selected_mic or "System default")
        self.mic_combo.grid(row=2, column=1, sticky="ew", pady=(12, 0))
        self.mic_combo.bind("<<ComboboxSelected>>", self._on_mic_selected)

        note = tk.Label(
            body, bg=BG, fg=MUTED, font=("Segoe UI", 8), justify="left",
            wraplength=336, anchor="w",
            text="Speech is recognized online with Google (like Google Docs "
                 "voice typing). If Google is unavailable, offline Whisper "
                 "starts automatically.")
        note.grid(row=3, column=0, columnspan=2, sticky="w", pady=(14, 0))

        self.settings_info = tk.Label(body, text="", bg=BG, fg="#b8c7d9",
                                      font=("Segoe UI", 8), anchor="w",
                                      justify="left", wraplength=336)
        self.settings_info.grid(row=4, column=0, columnspan=2, sticky="w", pady=(6, 0))

        btns = tk.Frame(body, bg=BG)
        btns.grid(row=5, column=0, columnspan=2, sticky="ew", pady=(16, 0))
        tk.Button(btns, text="Clear text", command=self._clear_transcript,
                  bg=BTN_BG, fg=TEXT, activebackground=BTN_HOVER,
                  activeforeground=TEXT, relief="flat", bd=0, padx=12, pady=6,
                  cursor="hand2", font=("Segoe UI", 9)).pack(side="left")
        tk.Button(btns, text="Done", command=lambda: self._close_dialog(top),
                  bg="#3b6f96", fg="#ffffff", activebackground="#4a84b0",
                  activeforeground="#ffffff", relief="flat", bd=0, padx=18, pady=6,
                  cursor="hand2", font=("Segoe UI", 9, "bold")).pack(side="right")
        self._update_settings_info()

    def _open_help(self):
        import tkinter as tk
        if self.help_win is not None and self.help_win.winfo_exists():
            self.help_win.lift()
            self.help_win.focus_force()
            return
        hw, hh = 372, 292
        top, header, body = self._make_dark_dialog(hw, hh, "How to use")
        self.help_win = top
        lines = [
            "1. Click the blue mic (or press the shortcut) and speak.",
            "2. When you pause, the full text is added to the box.",
            "3. Click the box to edit the text normally.",
            "4. Gear: change the shortcut or the microphone.",
            "5. X hides the window to the system tray; the tray icon",
            "    opens it again or exits the app.",
        ]
        for line in lines:
            tk.Label(body, text=line, bg=BG, fg="#d6d6d6", font=("Segoe UI", 10),
                     anchor="w", justify="left").pack(fill="x", pady=(4, 0))
        tk.Label(body, bg=BG, fg=MUTED, font=("Segoe UI", 8), justify="left",
                 anchor="w", wraplength=330,
                 text="Google speech works online. Offline Whisper starts "
                      "automatically if Google is unavailable.").pack(
            fill="x", pady=(12, 0))
        tk.Button(body, text="Got it", command=lambda: self._close_dialog(top),
                  bg="#3b6f96", fg="#ffffff", activebackground="#4a84b0",
                  activeforeground="#ffffff", relief="flat", bd=0,
                  padx=18, pady=6, cursor="hand2",
                  font=("Segoe UI", 9, "bold")).pack(side="bottom", anchor="e")

    # ── main window ─────────────────────────────────────────────────────────
    def _build_ui(self):
        import tkinter as tk
        from PIL import ImageTk

        self.root = tk.Tk()
        self.root.title("Persian Dictation")
        self.root.configure(bg=BG)
        self.root.overrideredirect(True)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close_click)

        # window position
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        pos = self.cfg.get("pos")
        x = y = None
        if isinstance(pos, (list, tuple)) and len(pos) == 2:
            try:
                x, y = int(pos[0]), int(pos[1])
            except Exception:
                x = y = None
        if x is None or y is None:
            x = max(20, sw - WIN_W - 28)
            y = max(20, sh - WIN_H - 90)
        x = max(0, min(x, sw - WIN_W))
        y = max(0, min(y, sh - WIN_H))
        self.root.geometry(f"{WIN_W}x{WIN_H}+{x}+{y}")

        # image assets
        self._images = {
            "gear": ImageTk.PhotoImage(gear_icon(26)),
            "help": ImageTk.PhotoImage(help_icon(26)),
            "mic_idle": ImageTk.PhotoImage(mic_button(72, False, False)),
            "mic_hover": ImageTk.PhotoImage(mic_button(72, False, True)),
            "mic_active": ImageTk.PhotoImage(mic_button(72, True, False)),
            "chat_bg": ImageTk.PhotoImage(rounded_card(CHAT_W, CHAT_H, 14)),
        }
        self._img_refs = list(self._images.values())

        # top strip: status, drag handle, close X
        self.top_canvas = tk.Canvas(self.root, width=WIN_W, height=TOP_H,
                                    bg=BG, highlightthickness=0)
        self.top_canvas.pack(fill="x")
        self._status_item = self.top_canvas.create_text(
            16, 17, text="", anchor="w", fill=MUTED, font=("Segoe UI", 9))
        cx = WIN_W // 2
        self.top_canvas.create_line(cx - 21, 16, cx + 21, 16, width=4,
                                    capstyle="round", fill="#8a8a8a")
        self.top_canvas.create_line(WIN_W - 25, 11, WIN_W - 13, 23, width=2,
                                    fill="#e6e6e6", tags="close_btn")
        self.top_canvas.create_line(WIN_W - 13, 11, WIN_W - 25, 23, width=2,
                                    fill="#e6e6e6", tags="close_btn")
        self.top_canvas.tag_bind("close_btn", "<Button-1>",
                                 lambda e: self._on_close_click())
        self.top_canvas.tag_bind("close_btn", "<Enter>",
                                 lambda e: self.top_canvas.itemconfig("close_btn", fill=RED))
        self.top_canvas.tag_bind("close_btn", "<Leave>",
                                 lambda e: self.top_canvas.itemconfig("close_btn", fill="#e6e6e6"))

        def drag_start(e):
            current = self.top_canvas.find_withtag("current")
            if current and "close_btn" in self.top_canvas.gettags(current[0]):
                return
            self._drag_offset = (e.x_root - self.root.winfo_x(),
                                 e.y_root - self.root.winfo_y())

        def drag_move(e):
            if self._drag_offset:
                nx = e.x_root - self._drag_offset[0]
                ny = e.y_root - self._drag_offset[1]
                self.root.geometry(f"+{nx}+{ny}")

        def drag_end(e):
            if self._drag_offset:
                self._drag_offset = None
                self.cfg["pos"] = [self.root.winfo_x(), self.root.winfo_y()]
                save_config(self.cfg)

        self.top_canvas.bind("<ButtonPress-1>", drag_start)
        self.top_canvas.bind("<B1-Motion>", drag_move)
        self.top_canvas.bind("<ButtonRelease-1>", drag_end)
        self.top_canvas.bind("<Enter>", lambda e: self.top_canvas.configure(cursor="fleur"))
        self.top_canvas.bind("<Leave>", lambda e: self.top_canvas.configure(cursor=""))

        # chat box (editable)
        self.chat_canvas = tk.Canvas(self.root, width=CHAT_W, height=CHAT_H,
                                     bg=BG, highlightthickness=0)
        self.chat_canvas.pack(padx=14, pady=(2, 0))
        self.chat_canvas.create_image(0, 0, anchor="nw", image=self._images["chat_bg"])
        self.chat = tk.Text(
            self.chat_canvas, bg=CHAT_BG, fg=TEXT, relief="flat", bd=0,
            highlightthickness=0, wrap="word", font=("Segoe UI", 12),
            padx=10, pady=8, spacing1=2, spacing3=2, insertwidth=2,
            insertbackground=TEXT, cursor="xterm", undo=True)
        self.chat.tag_configure("rtl", justify="right", foreground=TEXT,
                                font=("Segoe UI", 12))
        self.chat_canvas.create_window(4, 4, anchor="nw", width=CHAT_W - 8,
                                       height=CHAT_H - 8, window=self.chat)
        self.placeholder_label = tk.Label(
            self.chat_canvas, text="Tap the mic and speak...", bg=CHAT_BG,
            fg="#6f6f6f", font=("Segoe UI", 10), cursor="xterm")
        self.placeholder_item = self.chat_canvas.create_window(
            CHAT_W // 2, CHAT_H // 2, window=self.placeholder_label, anchor="center")
        self.placeholder_label.bind("<Button-1>", lambda e: self.chat.focus_set())
        self.chat.bind("<KeyRelease>", self._on_chat_key)
        self.chat.bind("<FocusIn>", self._on_chat_focus_in)
        self.chat.bind("<FocusOut>", lambda e: self._update_placeholder())

        # controls: gear, mic circle, help
        self.controls = tk.Canvas(self.root, width=WIN_W, height=CTRL_H,
                                  bg=BG, highlightthickness=0)
        self.controls.pack(fill="x")
        ccx, ccy = WIN_W // 2, CTRL_H // 2
        self._mic_ring = self.controls.create_oval(
            ccx - 39, ccy - 39, ccx + 39, ccy + 39, outline="", width=0)
        self.controls.create_image(50, ccy, image=self._images["gear"], tags="gear_btn")
        self.controls.create_image(WIN_W - 50, ccy, image=self._images["help"],
                                   tags="help_btn")
        self._mic_img_id = self.controls.create_image(
            ccx, ccy, image=self._images["mic_idle"], tags="mic_btn")

        self.controls.tag_bind("gear_btn", "<Button-1>",
                               lambda e: self._open_settings())
        self.controls.tag_bind("help_btn", "<Button-1>",
                               lambda e: self._open_help())
        self.controls.tag_bind("mic_btn", "<Button-1>",
                               lambda e: self.toggle_listening())
        self.controls.tag_bind("mic_btn", "<Enter>", lambda e: self._set_mic_hover(True))
        self.controls.tag_bind("mic_btn", "<Leave>", lambda e: self._set_mic_hover(False))

        def controls_motion(e):
            items = self.controls.find_withtag("current")
            if items and set(self.controls.gettags(items[0])) & {
                    "gear_btn", "help_btn", "mic_btn"}:
                self.controls.configure(cursor="hand2")
            else:
                self.controls.configure(cursor="")

        self.controls.bind("<Motion>", controls_motion)

        self.root.update_idletasks()
        self._apply_round_region(self.root, WIN_W, WIN_H, 20)
        self.root.deiconify()
        self._refresh_status_text()
        self._update_placeholder()

    # ── tray ────────────────────────────────────────────────────────────────
    def _start_tray(self):
        ico_path = ""
        try:
            ico = app_data_dir() / "tray.ico"
            make_tray_ico(ico)
            ico_path = str(ico)
        except Exception as e:
            log(f"could not create tray icon file: {e}")
        self.tray = TrayIcon(
            ico_path, "Persian Dictation - click to open",
            lambda: self._post(self._show_window),
            lambda: self._post(self._exit_app))
        if not self.tray.available:
            log("tray icon not available")

    # ── startup / exit ──────────────────────────────────────────────────────
    def _startup(self):
        log("starting Persian Dictation")
        try:
            self._root_hwnd = int(self.root.winfo_id())
        except Exception:
            self._root_hwnd = 0
        self.hotkeys = HotkeyManager(
            self._on_hotkey_pressed,
            lambda: self._post(self._show_window))
        if self.hotkeys.error:
            log(f"hotkey service error: {self.hotkeys.error}")
        else:
            ok = self.hotkeys.set_hotkey(self.cfg["hotkey"])
            if not ok:
                log(f"could not register initial hotkey {self.cfg['hotkey']}")
                self._flash_status("Shortcut unavailable - open Settings", RED, 6000)

        self._start_tray()
        self.engine = DictationEngine(self.cfg, self._notify)
        self._set_state("ready")
        self._pump()

    def _exit_app(self):
        if self._closing:
            return
        self._closing = True
        log("shutting down")
        try:
            if self.engine is not None:
                self.engine.shutdown()
        except Exception:
            pass
        try:
            if self.hotkeys is not None:
                self.hotkeys.stop()
        except Exception:
            pass
        try:
            if self.tray is not None:
                self.tray.stop()
        except Exception:
            pass
        try:
            if self.root is not None:
                self.root.destroy()
        except Exception:
            pass
        os._exit(0)

    def run(self):
        if not self.acquire_single_instance():
            if not HotkeyManager.show_existing():
                try:
                    user32.MessageBoxW(
                        None,
                        "Persian Dictation is already running.\nUse the tray icon to open it.",
                        "Persian Dictation", 0x40)
                except Exception:
                    pass
            return 0
        self._build_ui()
        self.root.after(100, self._startup)
        try:
            self.root.mainloop()
        except Exception:
            log("ui error:\n" + traceback.format_exc())
        if not self._closing:
            self._exit_app()
        return 0


if __name__ == "__main__":
    try:
        sys.exit(App().run())
    except SystemExit:
        raise
    except Exception:
        log("FATAL:\n" + traceback.format_exc())
        raise
