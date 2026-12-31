#!/usr/bin/env python
"""Persian voice-to-text typing layer using Google Docs voice typing as the engine.

- Global hotkey (default Win+N, chosen at first run) toggles dictation ON/OFF system-wide
- The engine runs inside a background Chrome window with Google Docs voice typing;
  Chrome captures the microphone and Google recognizes speech (Persian supported).
- Recognized text is scraped from the document and injected into the app that
  currently has focus via SendInput (UNICODE), exactly at the cursor position.
- Tray icon: Start/Stop, Change Hotkey, Exit.
- config.json persisted in %APPDATA%; no admin rights required.
"""

import json
import os
import sys
import time
import queue
import threading
import ctypes
import traceback
from pathlib import Path
from ctypes import (
    c_uint, c_long, c_ulong, c_ushort, c_size_t, c_int, c_bool, c_wchar,
    byref, sizeof, POINTER, wintypes,
)

# ═══════════════════════════════════════════════════════════════════════════
# Windows API: SendInput (UNICODE text injection)
# ═══════════════════════════════════════════════════════════════════════════

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

INPUT_KEYBOARD = 0
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = (("wVk", c_ushort), ("wScan", c_ushort),
                ("dwFlags", c_uint), ("time", c_uint),
                ("dwExtraInfo", c_size_t))


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = (("dx", c_long), ("dy", c_long), ("mouseData", c_ulong),
                ("dwFlags", c_ulong), ("time", c_ulong),
                ("dwExtraInfo", c_size_t))


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = (("uMsg", c_uint), ("wParamL", c_ushort), ("wParamH", c_ushort))


class _INPUTUNION(ctypes.Union):
    _fields_ = (("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT), ("hi", _HARDWAREINPUT))


class _INPUT(ctypes.Structure):
    _fields_ = (("type", c_uint), ("u", _INPUTUNION))


# ── Win32 hotkey window structures (ctypes.wintypes has no WNDCLASSEXW) ─────

WNDPROC = ctypes.WINFUNCTYPE(c_long, wintypes.HWND, c_uint,
                             wintypes.WPARAM, wintypes.LPARAM)


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = (("cbSize", c_uint), ("style", c_uint),
                ("lpfnWndProc", WNDPROC), ("cbClsExtra", c_int),
                ("cbWndExtra", c_int), ("hInstance", wintypes.HINSTANCE),
                ("hIcon", wintypes.HANDLE), ("hCursor", wintypes.HANDLE),
                ("hbrBackground", wintypes.HANDLE),
                ("lpszMenuName", wintypes.LPCWSTR),
                ("lpszClassName", wintypes.LPCWSTR),
                ("hIconSm", wintypes.HANDLE))


def make_key_event(vk, scan, flags):
    inp = _INPUT()
    inp.type = INPUT_KEYBOARD
    inp.u.ki = _KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=flags, time=0, dwExtraInfo=0)
    return inp


def type_text(text, per_char_delay=0.005):
    """Inject text as UNICODE keystrokes into the focused window."""
    if not text:
        return
    arr = (_INPUT * (2 * len(text)))()
    for i, ch in enumerate(text):
        code = ord(ch)
        arr[2 * i] = make_key_event(0, code, KEYEVENTF_UNICODE)
        arr[2 * i + 1] = make_key_event(0, code, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP)
        user32.SendInput(2, byref(arr[i * 2]), sizeof(_INPUT) * 2)
        if per_char_delay:
            time.sleep(per_char_delay)


# ── RegisterHotKey (no external hotkey library needed) ──────────────────────

MOD_ALT, MOD_CTRL, MOD_SHIFT, MOD_WIN = 0x1, 0x2, 0x4, 0x8
HOTKEY_ID = 1

_MODS = {"alt": MOD_ALT, "ctrl": MOD_CTRL, "shift": MOD_SHIFT, "win": MOD_WIN}


def parse_hotkey(hotkey_str):
    """Parse 'win+ctrl+n' -> (mods, vk) for RegisterHotKey. None if invalid."""
    if not hotkey_str:
        return None
    parts = [p.strip() for p in hotkey_str.lower().split("+")]
    key = parts[-1]
    if key in _MODS:
        return None
    mods = 0
    for p in parts[:-1]:
        if p in _MODS:
            mods |= _MODS[p]
        elif p:
            return None
    if key in "abcdefghijklmnopqrstuvwxyz":
        vk = ord(key.upper())
    elif key.isdigit() and len(key) == 1:
        vk = ord(key)
    elif key.startswith("f") and key[1:].isdigit() and 1 <= int(key[1:]) <= 12:
        vk = 0x70 + (int(key[1:]) - 1)
    else:
        return None
    return mods, vk


def register_hotkey(hwnd, hotkey_str):
    parsed = parse_hotkey(hotkey_str)
    if not parsed:
        log(f"Invalid hotkey '{hotkey_str}'")
        return False
    mods, vk = parsed
    ok = bool(user32.RegisterHotKey(hwnd, HOTKEY_ID, mods, vk))
    if not ok:
        log(f"RegisterHotKey failed: {kernel32.GetLastError()}")
    return ok


def unregister_hotkey(hwnd):
    user32.UnregisterHotKey(hwnd, HOTKEY_ID)


def create_hidden_window():
    """Create an invisible Win32 message window that receives WM_HOTKEY."""
    WM_HOTKEY = 0x0312
    WM_DESTROY = 0x0002

    user32.DefWindowProcW.argtypes = [wintypes.HWND, c_uint,
                                      wintypes.WPARAM, wintypes.LPARAM]
    user32.DefWindowProcW.restype = c_long
    user32.RegisterClassExW.argtypes = [POINTER(WNDCLASSEXW)]
    user32.RegisterClassExW.restype = c_uint
    user32.CreateWindowExW.argtypes = [c_uint, wintypes.LPCWSTR, wintypes.LPCWSTR,
                                       c_uint, c_int, c_int, c_int, c_int,
                                       wintypes.HWND, wintypes.HMENU,
                                       wintypes.HINSTANCE, wintypes.LPVOID]
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.LoadCursorW.argtypes = [wintypes.HANDLE, wintypes.LPCWSTR]
    user32.LoadCursorW.restype = wintypes.HANDLE
    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetModuleHandleW.restype = wintypes.HINSTANCE
    user32.GetDesktopWindow.restype = wintypes.HWND
    user32.PeekMessageW.argtypes = [POINTER(wintypes.MSG), wintypes.HWND,
                                   c_uint, c_uint, c_uint]
    user32.PeekMessageW.restype = c_bool

    handler = {}

    @WNDPROC
    def wnd_proc(hwnd, msg, w_param, l_param):
        if msg == WM_HOTKEY:
            handler["on_hotkey"]()
            return 0
        if msg == WM_DESTROY:
            user32.PostQuitMessage(0)
            return 0
        return user32.DefWindowProcW(hwnd, msg, w_param, l_param)

    wnd_proc_ref = WNDPROC(wnd_proc)

    wc = WNDCLASSEXW()
    wc.cbSize = sizeof(WNDCLASSEXW)
    wc.lpfnWndProc = wnd_proc_ref
    wc.hInstance = kernel32.GetModuleHandleW(None)
    wc.hCursor = user32.LoadCursorW(None, None)
    wc.lpszClassName = "PersianDictationHotkeyWindow"

    ok = user32.RegisterClassExW(byref(wc))
    if not ok:
        return None  # already registered by another instance

    hwnd = user32.CreateWindowExW(
        0, wc.lpszClassName, "PersianDictation", 0, 0, 0, 0, 0,
        user32.GetDesktopWindow(), wintypes.HMENU(0), wc.hInstance, None)
    if not hwnd:
        return None

    handler["hwnd"] = hwnd
    handler["_wndproc_ref"] = wnd_proc_ref  # keep the C callback alive
    return handler


def hotkey_message_pump(handler, stop_event):
    """Win32 message pump (secondary thread) that receives WM_HOTKEY."""
    user32.PeekMessageW.argtypes = [POINTER(wintypes.MSG), wintypes.HWND, c_uint, c_uint, c_uint]
    user32.PeekMessageW.restype = c_bool
    user32.TranslateMessage.argtypes = [POINTER(wintypes.MSG)]
    user32.DispatchMessageW.argtypes = [POINTER(wintypes.MSG)]
    hwnd = handler["hwnd"]
    while not stop_event.is_set():
        msg = wintypes.MSG()
        if user32.PeekMessageW(byref(msg), hwnd, 0, 0, 1):
            user32.TranslateMessage(byref(msg))
            user32.DispatchMessageW(byref(msg))
            time.sleep(0.001)
        else:
            time.sleep(0.05)


# ═══════════════════════════════════════════════════════════════════════════
# Config
# ═══════════════════════════════════════════════════════════════════════════

def app_data_dir():
    # Use LOCALAPPDATA (not Roaming) — the onefile PyInstaller EXE is
    # sometimes blocked from writing to the Roaming ACL on Windows.
    local_appdata = os.environ.get("LOCALAPPDATA")
    base = Path(local_appdata) if local_appdata else Path.home()
    d = base / "PersianDictation"
    d.mkdir(parents=True, exist_ok=True)
    return d


# ═══════════════════════════════════════════════════════════════════════════
# Logging (defined before config so load/save errors can be recorded)
# ═══════════════════════════════════════════════════════════════════════════

LOG_PATH = app_data_dir() / "persian_dictation.log"


def log(msg):
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    # In a --windowed exe, sys.stdout is None; guard the console print so the
    # first log call cannot crash the app before it reaches the main loop.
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


CONFIG_PATH = app_data_dir() / "config.json"

DEFAULT_CONFIG = {
    "hotkey": "win+n",
    "language": "fa",
    "chrome_path": "",
    "profile_dir": "",
    "engine": "webspeech",  # "webspeech" (no login) or "gdocs" (Google sign-in, higher quality)
}


def load_config():
    cfg = dict(DEFAULT_CONFIG)
    if CONFIG_PATH.exists():
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                cfg.update(json.load(f))
        except Exception as e:
            log(f"config load error: {e}")
    return cfg


def save_config(cfg):
    """Persist config atomically. Never raise: a transient AV/permission block
    on the .tmp write must not take the whole app down with it."""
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
        log(f"config direct save also failed ({e}); will retry next launch")


def find_chrome():
    candidates = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
    ]
    for c in candidates:
        if c and os.path.isfile(c):
            return c
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe") as k:
            v, _ = winreg.QueryValueEx(k, "")
            if v and os.path.isfile(v):
                return v
    except OSError:
        pass
    return ""


config = load_config()

# ═══════════════════════════════════════════════════════════════════════════
# Single-instance lock (pure ctypes - no pywin32 needed)
# ═══════════════════════════════════════════════════════════════════════════

ERROR_ALREADY_EXISTS = 183


class App:
    def __init__(self):
        self.mutex_handle = None
        self.root = None
        self._handler = None        # Win32 hotkey window handler dict
        self.engine = None
        self.tray = None
        self.stop_event = threading.Event()
        self.is_listening = False
        self.word_count = 0
        self._lock = threading.Lock()
        self._tk_queue = queue.Queue()  # thread-safe queue for Tk callbacks

    # ── single instance ─────────────────────────────────────────────────────
    def acquire_single_instance(self):
        self.mutex_handle = kernel32.CreateMutexW(None, False,
                                                   "PersianDictation_SingleInstance_Mutex")
        return kernel32.GetLastError() != ERROR_ALREADY_EXISTS

    # ── toast ───────────────────────────────────────────────────────────────
    def toast(self, title, message):
        try:
            from plyer import notification
            notification.notify(title=title, message=message,
                                app_name="Persian Dictation", timeout=5)
        except Exception:
            pass

    def _post_tk(self, fn):
        """Thread-safe: schedule a callable on the Tk main thread."""
        self._tk_queue.put(fn)

    # ── dictation toggle (hotkey handler) ───────────────────────────────────
    def on_toggle(self):
        with self._lock:
            self.is_listening = not self.is_listening
            on = self.is_listening
        try:
            if self.engine is not None:
                self.engine.set_listening(on)
        except Exception as e:
            log(f"toggle error: {e}")
        self.update_tray()
        self.toast("Dictation " + ("started" if on else "stopped"),
                   f"Press {config['hotkey'].upper()} to {'stop' if on else 'start'}")

    def _drain_tk_queue(self):
        """Pump the Tk queue; called periodically from mainloop."""
        try:
            while True:
                self._tk_queue.get_nowait()()
        except queue.Empty:
            pass
        self.root.after(100, self._drain_tk_queue)

    # ── tray ────────────────────────────────────────────────────────────────
    def update_tray(self):
        if self.tray is None:
            return
        try:
            self.tray.icon = self._tray_image()
            self.tray.tooltip = ("Persian Dictation - Listening"
                                 if self.is_listening
                                 else "Persian Dictation - Idle")
        except Exception:
            pass

    def _tray_image(self):
        from PIL import Image, ImageDraw
        img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        color = (46, 204, 113, 255) if self.is_listening else (127, 140, 141, 255)
        d.ellipse([8, 8, 56, 56], fill=color)
        d.rounded_rectangle([26, 16, 38, 38], radius=5, fill=(255, 255, 255, 255))
        d.arc([19, 30, 45, 52], start=0, end=180, fill=(255, 255, 255, 255), width=3)
        d.line([32, 48, 32, 54], fill=(255, 255, 255, 255), width=3)
        return img

    # ── hotkey dialogs ──────────────────────────────────────────────────────
    def _ask_hotkey(self, current, intro=""):
        """Prompt for a hotkey; returns a valid, parseable string or None."""
        from tkinter import simpledialog
        msg = (intro or "Which key combination should toggle voice typing on/off?\n\n"
               "Examples: win+n, ctrl+alt+t, f9\n\n"
               "This is saved and remembered. You can change it later by "
               "double-clicking the tray icon or right-click > Change Hotkey.")
        picked = simpledialog.askstring("Persian Dictation - Hotkey", msg,
                                        parent=self.root,
                                        initialvalue=current or "win+n")
        if picked is None:
            return None
        picked = picked.strip()
        return picked if parse_hotkey(picked) else None

    def _open_engine_window(self):
        """Bring the active engine's browser to the front so the user can sign in."""
        if self.engine is None:
            return
        try:
            self.engine.show_window()
        except Exception as e:
            log(f"could not bring engine window forward: {e}")

    def change_hotkey(self):
        import tkinter as tk
        from tkinter import simpledialog, messagebox
        parent = self.root
        parent.update_idletasks()
        new = simpledialog.askstring(
            "Change Hotkey",
            f"Current hotkey: {config['hotkey']}\n"
            "Enter new hotkey (e.g. win+n, ctrl+alt+t, f9).\n"
            "Modifiers: win, ctrl, alt, shift.",
            parent=parent, initialvalue=config["hotkey"])
        if new is None:
            return
        new = new.strip()
        if not new:
            messagebox.showwarning("Invalid", "Hotkey cannot be empty.", parent=parent)
            return
        if not parse_hotkey(new):
            messagebox.showwarning(
                "Invalid", "Unrecognized hotkey. Use e.g. win+n or ctrl+alt+t.",
                parent=parent)
            return
        config["hotkey"] = new
        save_config(config)
        hwnd = self._handler["hwnd"]
        unregister_hotkey(hwnd)
        if not register_hotkey(hwnd, new):
            messagebox.showwarning("Hotkey", "Could not register that hotkey (in use?).",
                                   parent=parent)
            return
        self.toast("Hotkey changed", f"New hotkey: {new.upper()}")

    # ═══════════════════════════════════════════════════════════════════════
    # Engine: Google Docs voice typing via Chrome
    # ═══════════════════════════════════════════════════════════════════════

    def _make_engine(self):
        kind = config.get("engine", "webspeech")
        if kind == "gdocs":
            return Engine(config)
        return WebSpeechEngine(config)

    def engine_loop(self):
        """Runs in a daemon thread: launch the chosen engine, then poll text."""
        eng = self._make_engine()
        self.engine = eng
        try:
            eng.start()
        except Exception as e:
            log(f"engine start failed: {e}")
            self.toast("Dictation engine", f"Could not start browser engine: {e}")
            self.engine = None
            return

        last_text = ""
        poll = 0.5
        while not self.stop_event.is_set():
            time.sleep(poll)
            # A live switch swaps self.engine and stops this one; bail out.
            if eng is not self.engine or eng.is_stopped:
                break
            eng.drain_jobs()
            if not eng.listening:
                continue
            try:
                text = eng.get_text()
            except Exception as e:
                log(f"poll error: {e}")
                time.sleep(2)
                continue
            if text == last_text:
                continue
            if last_text.startswith(text):
                # text was cleared externally; resync
                last_text = text
                continue
            new_part = text[len(last_text):] if text.startswith(last_text) else text
            last_text = text
            if new_part.strip():
                type_text(new_part)
                with self._lock:
                    self.word_count += len(new_part.split())
                eng.clear_text()
                last_text = eng.get_text()

    def _restart_engine(self, kind):
        """Switch backend (webspeech <-> gdocs) without restarting the app.

        Runs on the Tk thread. Safe: the old engine_loop detects that
        self.engine no longer points at it and exits on its own.
        """
        if kind == config.get("engine"):
            return
        config["engine"] = kind
        save_config(config)
        log(f"switching engine to {kind}")
        old = self.engine
        self.engine = None
        if old:
            try:
                old.is_stopped = True
                old.close()
            except Exception:
                pass
        threading.Thread(target=self.engine_loop, daemon=True).start()

    def start(self):
        import tkinter as tk

        if not self.acquire_single_instance():
            log("Another instance is running - exiting.")
            return 0

        self.root = tk.Tk()
        self.root.withdraw()
        self.root.title("Persian Dictation")

        # Invisible Win32 hotkey window
        self._handler = create_hidden_window()
        if self._handler is None:
            raise RuntimeError("Could not create hotkey window")
        self._handler["on_hotkey"] = self.on_toggle

        # Choose a hotkey. On first run (or a missing value) ask the user; the
        # rest of the sessions reuse the stored one.
        first_run = not CONFIG_PATH.exists()
        fresh = first_run or not config.get("hotkey")
        if fresh:
            picked = self._ask_hotkey(config.get("hotkey", ""))
            config["hotkey"] = picked or "win+n"

        # Try to register. If a freshly chosen key is taken, ask for another.
        if not register_hotkey(self._handler["hwnd"], config["hotkey"]) and fresh:
            retry = self._ask_hotkey(
                config["hotkey"],
                intro=f"'{config['hotkey']}' is already in use by another app or "
                      f"the system.\nPick a different combination:\n\n")
            if retry:
                config["hotkey"] = retry
        save_config(config)

        # Final attempt. On a normal launch of a stored hotkey we do not nag —
        # just notify, since it can be changed later from the tray icon.
        if not register_hotkey(self._handler["hwnd"], config["hotkey"]):
            log(f"failed to register hotkey {config['hotkey']}")
            self.toast("Hotkey not registered",
                      f"Could not register {config['hotkey']}. It may be in use by "
                      f"another app. Change it later via the tray icon.")

        # Message pump for WM_HOTKEY on the hidden window
        threading.Thread(target=hotkey_message_pump,
                         args=(self._handler, self.stop_event), daemon=True).start()

        # Tray
        try:
            self._start_tray()
        except Exception as e:
            log(f"tray start failed: {e}")

        # Engine (browser + polling)
        threading.Thread(target=self.engine_loop, daemon=True).start()

        # Queue pump
        self._drain_tk_queue()

        chrome = config.get("chrome_path") or find_chrome()
        log(f"started. hotkey={config['hotkey']} chrome={chrome}")
        self.toast("Persian Dictation started",
                   f"Hotkey: {config['hotkey'].upper()}. "
                   "Sign in to Google in the background window if prompted.")

        try:
            self.root.mainloop()
        except Exception:
            pass
        self.shutdown()
        return 0

    def _start_tray(self):
        import pystray
        menu = pystray.Menu(
            pystray.MenuItem("Start Dictation",
                             lambda icon, item: self._post_tk(self.on_toggle)
                             if not self.is_listening else None),
            pystray.MenuItem("Stop Dictation",
                             lambda icon, item: self._post_tk(self.on_toggle)
                             if self.is_listening else None),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Engine: No-login (Chrome)",
                             lambda icon, item: self._post_tk(lambda: self._restart_engine("webspeech")),
                             enabled=lambda mi: config.get("engine", "webspeech") != "webspeech"),
            pystray.MenuItem("Engine: Google Docs (sign-in)",
                             lambda icon, item: self._post_tk(lambda: self._restart_engine("gdocs")),
                             enabled=lambda mi: config.get("engine", "webspeech") != "gdocs"),
            pystray.MenuItem("Sign in to Google...",
                             lambda icon, item: self._post_tk(self._open_engine_window)),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Change Hotkey...",
                             lambda icon, item: self._post_tk(self.change_hotkey)),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Exit",
                             lambda icon, item: self._post_tk(self.request_exit)),
        )
        self.tray = pystray.Icon("PersianDictation", self._tray_image(),
                                 "Persian Dictation", menu,
                                 on_doubleclick=lambda icon, item: self._post_tk(self.change_hotkey))
        threading.Thread(target=self.tray.run, daemon=True).start()

    def request_exit(self):
        self.stop_event.set()
        if self.root:
            self.root.destroy()

    def shutdown(self):
        log("shutting down")
        if self.tray:
            try:
                self.tray.stop()
            except Exception:
                pass
        if self.engine:
            self.engine.close()
        if self._handler:
            unregister_hotkey(self._handler["hwnd"])
        if self.root:
            try:
                self.root.destroy()
            except Exception:
                pass
        os._exit(0)


# ═══════════════════════════════════════════════════════════════════════════
# Browser engine
# ═══════════════════════════════════════════════════════════════════════════

class Engine:
    """Google Docs voice typing engine.

    All Playwright calls happen on a single worker thread (Playwright's sync
    API is not thread-safe). Other threads submit jobs through _jobs.
    """

    def __init__(self, cfg):
        self.cfg = dict(cfg)
        self.p = None
        self.ctx = None
        self.page = None
        self.cdp = None
        self.listening = False
        self.is_stopped = False
        self._jobs = queue.Queue()
        self._chrome = cfg.get("chrome_path") or find_chrome()
        if not self._chrome:
            raise RuntimeError("Google Chrome not found - install it or set chrome_path in config.json")
        self._profile = Path(cfg.get("profile_dir") or app_data_dir() / "chrome_profile")
        self._profile.mkdir(parents=True, exist_ok=True)

    # ── cross-thread entry points ───────────────────────────────────────────
    def set_listening(self, on):
        """Thread-safe: enqueue the voice-typing toggle for the worker thread."""
        self.listening = on
        self._jobs.put(("toggle", on))

    def show_window(self):
        """Thread-safe: bring the (minimized) browser to the front for sign-in."""
        self._jobs.put(("show_window", None))

    # ── worker-thread API ───────────────────────────────────────────────────
    def start(self):
        """Launch browser and navigate to a new document (worker thread only)."""
        from playwright.sync_api import sync_playwright
        self.p = sync_playwright().start()
        self.ctx = self.p.chromium.launch_persistent_context(
            user_data_dir=str(self._profile),
            executable_path=self._chrome,
            headless=False,
            args=["--no-first-run", "--no-default-browser-check"],
        )
        try:
            self.ctx.grant_permissions(["microphone"], origin="https://docs.google.com")
        except Exception as e:
            log(f"mic permission pre-grant failed (Chrome may ask on first run): {e}")
        self.page = self.ctx.pages[0] if self.ctx.pages else self.ctx.new_page()
        self.page.goto("https://docs.google.com/document/create",
                       wait_until="domcontentloaded", timeout=90_000)
        self._wait_editor()
        self._minimize()
        log("engine ready")

    def drain_jobs(self):
        """Process queued jobs (worker thread only)."""
        while True:
            try:
                kind, val = self._jobs.get_nowait()
            except queue.Empty:
                return
            if kind == "toggle":
                try:
                    if val:
                        self._start_voice_typing()
                    else:
                        self._stop_voice_typing()
                        self.clear_doc()
                except Exception as e:
                    log(f"toggle job failed: {e}")
            elif kind == "show_window":
                self._show()

    def get_doc_text(self):
        fr = self._editor_frame()
        if fr is None:
            raise RuntimeError("editor iframe not found")
        return fr.evaluate(
            "() => { const el = document.getElementById('textarea'); "
            "return el ? el.innerText : ''; }")

    def _wait_editor(self, timeout=60):
        """Wait until the document editor iframe is present (sign-in may show first)."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self._editor_frame() is not None:
                return
            time.sleep(1)
        log("editor iframe not found yet (user may still be signing in); will keep waiting")

    def _editor_frame(self):
        for fr in self.page.frames:
            try:
                if fr.evaluate("!!document.getElementById('textarea')"):
                    return fr
            except Exception:
                continue
        return None

    def _minimize(self):
        try:
            self.cdp = self.ctx.new_cdp_session(self.page)
            wid = self.cdp.send("Target.getWindowForTarget")["windowId"]
            self.cdp.send("Browser.setWindowBounds",
                          {"windowId": wid, "bounds": {"windowState": "minimized"}})
        except Exception as e:
            log(f"could not minimize browser: {e}")

    def _show(self):
        """Restore the browser window so the user can sign in (worker thread)."""
        try:
            if self.cdp is None:
                self._minimize()  # ensure cdp is created
            wid = self.cdp.send("Target.getWindowForTarget")["windowId"]
            self.cdp.send("Browser.setWindowBounds",
                          {"windowId": wid, "bounds": {"windowState": "normal"}})
            log("engine window restored for sign-in")
        except Exception as e:
            log(f"could not restore engine window: {e}")

    def _start_voice_typing(self):
        try:
            pg = self.page
            mic = pg.locator('button[aria-label="Voice typing"], [data-tooltip="Voice typing"]')
            if mic.count():
                mic.first.click(timeout=5000)
            # Panel: click "Start listening" when visible
            for sel in ('button[aria-label="Start listening"]',
                       'button[data-tooltip="Start listening"]'):
                try:
                    btn = pg.locator(sel)
                    if btn.count():
                        btn.first.click(timeout=5000)
                        break
                except Exception:
                    continue
            log("voice typing started")
        except Exception as e:
            log(f"start voice typing failed: {e}")

    def _stop_voice_typing(self):
        try:
            for sel in ('button[aria-label="Stop listening"]',
                       'button[data-tooltip="Stop listening"]'):
                btn = self.page.locator(sel)
                if btn.count():
                    btn.first.click(timeout=3000)
                    break
        except Exception:
            pass

    def get_doc_text_safe(self):
        try:
            return self.get_doc_text()
        except Exception:
            return ""

    def clear_doc(self):
        fr = self._editor_frame()
        if fr is None:
            return
        try:
            fr.evaluate("document.getElementById('textarea').focus()")
            fr.keyboard.press("Control+a")
            fr.keyboard.press("Delete")
        except Exception as e:
            log(f"clear_doc failed: {e}")

    # ── common text interface (shared with WebSpeechEngine) ────────────────
    def get_text(self):
        return self.get_doc_text()

    def clear_text(self):
        self.clear_doc()

    def close(self):
        self.is_stopped = True
        try:
            if self.ctx:
                self.ctx.close()
        except Exception:
            pass
        try:
            if self.p:
                self.p.stop()
        except Exception:
            pass


# ═══════════════════════════════════════════════════════════════════════════
# No-login engine: Chrome's built-in Web Speech API (Persian)
# ═══════════════════════════════════════════════════════════════════════════

class WebSpeechEngine:
    """Background Chrome window running the Web Speech API recognizer.

    Same Google backend that Docs uses, but through the browser's local
    interface - no Google sign-in required. Quality is slightly lower than
    the GDocs engine and results are per-utterance (final only).
    """

    _PAGE = """<!doctype html><html dir="rtl"><head><meta charset="utf-8">
    <title>pd-mic</title></head>
    <body style="font-family:sans-serif;padding:8px;color:#333">
      <div id="status" style="opacity:.6;font-size:12px">ready</div>
      <div id="out" style="white-space:pre-wrap;min-height:24px;border:1px solid #ccc;padding:6px;margin-top:6px;direction:rtl"></div>
      <div style="margin-top:8px">
        <button id="start">Start</button>
        <button id="stop">Stop</button>
      </div>
      <script>
        const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
        const status = document.getElementById('status');
        const out    = document.getElementById('out');
        if (!SR) { status.textContent = 'Web Speech API not available in this browser'; }
        let rec = null, active = false;
        function make() {
          rec = new SR();
          rec.lang = 'fa-IR';
          rec.continuous = true;
          rec.interimResults = false;   // final transcripts only - no churn
          rec.maxAlternatives = 1;
          rec.onstart = () => { status.textContent = 'listening…'; };
          rec.onresult = e => {
            for (let i = e.resultIndex; i < e.results.length; i++) {
              const r = e.results[i];
              if (r.isFinal) { out.textContent += r[0].transcript; }
            }
            status.textContent = 'listening…';
          };
          rec.onerror = e => { status.textContent = 'error: ' + e.error; };
          rec.onend = () => {
            if (active) {
              // Chrome auto-stops after a quiet gap; restart to keep it going
              try { rec.start(); } catch (_) { active = false; status.textContent = 'stopped'; }
            } else {
              status.textContent = 'stopped';
            }
          };
          try { rec.start(); } catch (_) {}
        }
        window.pdStart = () => {
          if (!rec) make();
          active = true;
          out.textContent = '';
          try { rec.start(); } catch (_) {}
        };
        window.pdStop = () => {
          active = false;
          try { rec.stop(); } catch (_) {}
        };
        window.pdClear = () => { out.textContent = ''; };
        document.getElementById('start').onclick = () => window.pdStart();
        document.getElementById('stop').onclick  = () => window.pdStop();
      </script>
    </body></html>"""

    def __init__(self, cfg):
        self.cfg = dict(cfg)
        self.p = None
        self.ctx = None
        self.page = None
        self.listening = False
        self.is_stopped = False
        self._jobs = queue.Queue()
        self._httpd = None
        self._chrome = cfg.get("chrome_path") or find_chrome()
        if not self._chrome:
            raise RuntimeError("Google Chrome not found - install it or set chrome_path in config.json")
        # Best-effort profile dir; never fatal. If it can't be created we fall
        # back to a fresh ephemeral profile (no persistent sign-in needed here).
        self._profile = None
        try:
            self._profile = Path(cfg.get("profile_dir") or app_data_dir() / "chrome_profile_ws")
            self._profile.mkdir(parents=True, exist_ok=True)
        except Exception as e:
            log(f"webspeech: could not create profile dir ({e}); using ephemeral profile")

    # ── cross-thread ────────────────────────────────────────────────────────
    def set_listening(self, on):
        self.listening = on
        self._jobs.put(("toggle", on))

    def show_window(self):
        self._jobs.put(("show_window", None))

    # ── worker-thread API ───────────────────────────────────────────────────
    def start(self):
        import http.server
        from playwright.sync_api import sync_playwright

        # Serve the recognizer page in-memory over a real http://127.0.0.1
        # origin: it is a secure context, so the microphone permission is not
        # "opaque" (unlike file://), and we never have to write a file to disk.
        page_html = self._PAGE

        class _InMemoryHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                body = page_html.encode("utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args, **kwargs):
                pass  # keep the console quiet

        httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _InMemoryHandler)
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self._httpd = httpd
        origin = f"http://127.0.0.1:{port}"
        url = f"{origin}/ws.html"

        user_data_dir = str(self._profile) if self._profile else None
        if user_data_dir is None:
            import tempfile
            user_data_dir = tempfile.mkdtemp(prefix="pd_ws_")
        self.p = sync_playwright().start()
        browser_args = ["--no-first-run", "--no-default-browser-check",
                        "--use-fake-ui-for-media-stream"]
        self.ctx = self.p.chromium.launch_persistent_context(
            user_data_dir=user_data_dir,
            executable_path=self._chrome,
            headless=False,
            args=browser_args,
        )
        try:
            self.ctx.grant_permissions(["microphone"], origin=origin)
        except Exception as e:
            log(f"mic grant fell back to flag auto-approve: {e}")
        self.page = self.ctx.pages[0] if self.ctx.pages else self.ctx.new_page()
        self.page.goto(url, wait_until="domcontentloaded")
        self._minimize()
        log(f"webspeech engine ready at {url}")

    def drain_jobs(self):
        while True:
            try:
                kind, val = self._jobs.get_nowait()
            except queue.Empty:
                return
            if kind == "toggle":
                try:
                    if val:
                        self.page.evaluate("window.pdStart")
                        self.page.evaluate("window.pdClear")
                        log("webspeech started")
                    else:
                        self.page.evaluate("window.pdStop")
                        log("webspeech stopped")
                except Exception as e:
                    log(f"webspeech toggle failed: {e}")
            elif kind == "show_window":
                self._show()

    def _minimize(self):
        try:
            cdp = self.ctx.new_cdp_session(self.page)
            wid = cdp.send("Target.getWindowForTarget")["windowId"]
            cdp.send("Browser.setWindowBounds",
                     {"windowId": wid, "bounds": {"windowState": "minimized"}})
        except Exception as e:
            log(f"could not minimize: {e}")

    def _show(self):
        try:
            cdp = self.ctx.new_cdp_session(self.page)
            wid = cdp.send("Target.getWindowForTarget")["windowId"]
            cdp.send("Browser.setWindowBounds",
                     {"windowId": wid, "bounds": {"windowState": "normal"}})
        except Exception as e:
            log(f"could not restore window: {e}")

    def get_text(self):
        try:
            return self.page.evaluate("document.getElementById('out').textContent")
        except Exception:
            return ""

    def clear_text(self):
        try:
            self.page.evaluate("window.pdClear")
        except Exception:
            pass

    def close(self):
        self.is_stopped = True
        try:
            if self.ctx:
                self.ctx.close()
        except Exception:
            pass
        try:
            if self.p:
                self.p.stop()
        except Exception:
            pass
        try:
            if getattr(self, "_httpd", None):
                self._httpd.shutdown()
                self._httpd.server_close()
        except Exception:
            pass


if __name__ == "__main__":
    try:
        sys.exit(App().start())
    except SystemExit:
        raise
    except Exception:
        log("FATAL:\n" + traceback.format_exc())
        raise
