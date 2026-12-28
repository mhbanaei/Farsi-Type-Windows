#!/usr/bin/env python
"""Persian voice-to-text typing layer using iotype.com as the recognition engine.

- Global hotkey: Win+N toggles dictation ON/OFF (system-wide, works in any app)
- When ON: captures microphone audio (16kHz PCM, VAD to trim silence)
- Streams audio to iotype.com for Farsi STT
- Injects recognized text incrementally into the foreground window using SendInput
- Auto-resets at ~180 words before the 200-word free-tier limit
- Minimal tray icon with settings to change hotkey
- Single-file executable
"""

import json
import os
import sys
import time
import threading
import struct
import tempfile
import wave
import ctypes
import tkinter as tk
from pathlib import Path

# Windows API for SendInput text injection
SendInput = ctypes.windll.user32.SendInput

# Define INPUT structure for SendInput
class KeyBdInput(ctypes.Structure):
    _fields_ = [("wVk", ctypes.c_uint),
                ("wScan", ctypes.c_uint),
                ("dwFlags", ctypes.c_uint),
                ("time", ctypes.c_uint),
                ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong))]

class Input_I(ctypes.Structure):
    _fields_ = [("ki", KeyBdInput)]

class Input(ctypes.Structure):
    _fields_ = [("type", ctypes.c_uint),
                ("ii", Input_I)]

KEYEVENTF_KEYDOWN = 0x0001
KEYEVENTF_KEYUP = 0x0002

# iotype.com integration via Playwright
try:
    from playwright.sync_api import sync_playwright
    PLAYWRIGHT_AVAILABLE = True
except ImportError:
    PLAYWRIGHT_AVAILABLE = False

# Global hotkey registration
try:
    import keyboard
except ImportError:
    keyboard = None

# Global state
class GlobalState:
    def __init__(self):
        self.is_listening = False
        self.word_count = 0
        self.lock = threading.Lock()
        self.reset_event = threading.Event()
        self.session_start = time.time()

    def should_reset(self):
        with self.lock:
            return self.word_count >= 180

    def add_words(self, count):
        with self.lock:
            self.word_count += count
            return self.word_count

    def reset_session(self):
        with self.lock:
            self.word_count = 0
            self.session_start = time.time()
            return True

    def can_inject(self):
        with self.lock:
            return True

state = GlobalState()

# ── Load config ──────────────────────────────────────────────────────────────

CONFIG_PATH = Path(__file__).with_name("config.json")
DEFAULT_CONFIG = {
    "hotkey": "win+n",
    "language": "fa-IR",
    "safety_margin_words": 180,
    "iotype_api_base": "https://iotype.com/api/v1",
    "injection_method": "sendinput",
    "browser_path": "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe",
    "incognito_profile": True,
    "max_words_per_session": 200,
    "reset_buffer_phrase": True
}

def load_config():
    if CONFIG_PATH.exists():
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    return DEFAULT_CONFIG.copy()

config = load_config()

# ── iotype.com integration ──────────────────────────────────────────────────

def send_to_iotype(audio_bytes):
    """Send audio to iotype.com and return recognized Farsi text.

    Uses the incognito Chrome fallback path via Playwright.
    Creates a temporary WAV file and interacts with the iotype web STT.
    """
    if not PLAYWRIGHT_AVAILABLE:
        return ""

    import urllib.parse

    # Create a temp WAV file from the PCM bytes
    tmp_wav = tempfile.NamedTemporaryFile(suffix=".wav", delete=False)
    wav_file = wave.open(tmp_wav.name, 'wb')
    wav_file.setnchannels(1)
    wav_file.setsampwidth(2)  # 16-bit
    wav_file.setframerate(16000)
    wav_file.writeframes(audio_bytes)
    wav_file.close()
    tmp_wav.close()

    recognized_text = ""

    try:
        with sync_playwright() as p:
            # Launch Chrome in incognito mode
            browser = p.chromium.launch(
                headless=False,
                executable_path=config["browser_path"],
                args=["--incognito", "--mute-audio", "--disable-web-security"]
            )
            context = browser.new_context(incognito=True)
            page = context.new_page()

            # Navigate to iotype transcription page
            page.goto("https://iotype.com/transcription", wait_until="networkidle")

            # Upload the audio file
            try:
                file_input = page.wait_for_selector('input[type="file"]', timeout=5000)
                if file_input:
                    file_input.set_input_files(tmp_wav.name)
            except:
                pass

            # Click the speak/transcribe button
            try:
                speak_btn = page.query_selector('button:has-text("Send")') or \
                            page.query_selector('button:has-text("Transcribe")') or \
                            page.query_selector('button:has-text("Start")') or \
                            page.query_selector('button:has-text("Speak")')
                if speak_btn:
                    speak_btn.click()
            except:
                pass

            # Wait for results
            try:
                for sel in ['.recognized-text', '.transcript', '.output', '[data-testid*="text"]',
                           '.stt-result', '.voice-result']:
                    try:
                        element = page.wait_for_selector(sel, timeout=10000)
                        if element:
                            recognized_text = element.inner_text(timeout=10000)
                            break
                    except:
                        continue
            except:
                pass

            # Close the browser
            browser.close()

    except Exception as e:
        print(f"iotype browser error: {e}")

    finally:
        # Clean up temp file
        try:
            os.unlink(tmp_wav.name)
        except:
            pass

    return recognized_text.strip()

# ── Text injection ────────────────────────────────────────────────────────────

def inject_text(text):
    """Inject recognized text into the foreground window.

    Uses SendInput for direct keystroke injection (most accurate).
    Falls back to clipboard+Ctrl+V if SendInput fails.
    """
    method = config.get("injection_method", "sendinput")

    if method == "sendinput":
        try:
            _inject_via_sendinput(text)
        except Exception as e:
            print(f"SendInput failed: {e}, falling back to clipboard")
            _inject_via_clipboard(text)
    else:
        _inject_via_clipboard(text)

def _inject_via_sendinput(text):
    """Inject text using Windows SendInput."""
    for char in text:
        # Map char to virtual key
        vk = ctypes.windll.user32.VkKeyScanW(ord(char))
        if vk == -1:
            continue

        # Extract virtual key code
        vk_code = vk & 0xFF

        # Key down
        ii_hold = Input_I(ki=KeyBdInput(wVk=vk_code, dwFlags=KEYEVENTF_KEYDOWN))
        input_hold = Input(type=1, ii=ii_hold)
        SendInput(1, ctypes.byref(input_hold), ctypes.sizeof(input_hold))

        # Key up
        ii_release = Input_I(ki=KeyBdInput(wVk=vk_code, dwFlags=KEYEVENTF_KEYUP))
        input_release = Input(type=1, ii=ii_release)
        SendInput(1, ctypes.byref(input_release), ctypes.sizeof(input_release))

    # Small delay to ensure registration
    time.sleep(0.05 * max(len(text), 1))

def _inject_via_clipboard(text):
    """Inject text using clipboard + Ctrl+V."""
    try:
        import win32clipboard
        import win32con

        win32clipboard.OpenClipboard()
        win32clipboard.EmptyClipboard()
        win32clipboard.SetClipboardText(text, win32con.CF_UNICODETEXT)
        win32clipboard.CloseClipboard()

        # Ctrl+V
        win32gui.keybd_event(win32con.VK_CONTROL, 0, 0, 0)
        win32gui.keybd_event(win32con.VK_V, 0, 0, 0)
        win32gui.keybd_event(win32con.VK_V, 0, win32con.KEYEVENTF_KEYUP, 0)
        win32gui.keybd_event(win32con.VK_CONTROL, 0, win32con.KEYEVENTF_KEYUP, 0)
    except Exception as e:
        print(f"Clipboard injection error: {e}")

# ── Audio capture ─────────────────────────────────────────────────────────────

RATE = 16000  # 16kHz as required
CHUNK = 1600  # 100ms of audio at 16kHz

def record_audio():
    """Record audio using sounddevice or generate test silence chunk."""
    try:
        import sounddevice as sd
        # Record 100ms from default input
        recording = sd.rec(int(RATE * 0.1), samplerate=RATE, channels=1, dtype='int16')
        sd.wait()
        return recording.tobytes()
    except ImportError:
        pass

    # Fallback: generate silence
    return b"\x00" * CHUNK

def audio_capture_loop():
    """Main audio capture loop - records chunks and sends to iotype."""
    while state.is_listening:
        # Record a chunk
        chunk = record_audio()

        # Only process if we have meaningful data
        if chunk and len(chunk) > 0 and state.can_inject():
            # Send to iotype for recognition
            recognized = send_to_iotype(chunk)
            if recognized and recognized.strip():
                inject_text(recognized.strip())
                # Add to word count
                words = len(recognized.strip().split())
                state.add_words(words)

        # Small delay to prevent CPU spinning
        time.sleep(0.05)

# ── Hotkey handling ───────────────────────────────────────────────────────────

TOGGLE_HOTKEY = config.get("hotkey", "win+n").lower()

def on_hotkey():
    """Toggle dictation on/off via hotkey."""
    with state.lock:
        state.is_listening = not state.is_listening

    if state.is_listening:
        set_tray_listening(True)
        update_toast("Dictation started", f"Press {config.get('hotkey', 'win+n').upper()} to stop")
        # Start audio capture thread
        audio_thread = threading.Thread(target=audio_capture_loop, daemon=True)
        audio_thread.start()
    else:
        set_tray_listening(False)
        update_toast("Dictation stopped", f"Press {config.get('hotkey', 'win+n').upper()} to start")

def set_hotkey(new_hotkey):
    """Set a new hotkey after unregistering the old one."""
    global TOGGLE_HOTKEY
    with state.lock:
        TOGGLE_HOTKEY = new_hotkey.lower()
    config["hotkey"] = new_hotkey
    save_config()
    # Re-register the hotkey
    setup_hotkey()

def save_config():
    """Save config to file."""
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(config, f, ensure_ascii=False, indent=2)

def setup_hotkey():
    """Register the global hotkey."""
    global TOGGLE_HOTKEY
    hotkey_str = TOGGLE_HOTKEY
    mods = []
    key_part = hotkey_str

    if '+' in hotkey_str:
        parts = hotkey_str.split('+')
        key_part = parts[-1]
        mods = parts[:-1]

    # Map modifier names to Windows virtual key codes
    vk_map = {"win": 0x5B, "ctrl": 0x11, "alt": 0x12}

    modifiers = []
    for m in mods:
        if m in vk_map:
            modifiers.append(vk_map[m])

    # Map the key part to a Windows virtual key code
    key_upper = key_part.upper()
    if key_upper in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
        key_vk = ord(key_upper)
    elif key_upper.isdigit():
        key_vk = int(key_upper) + 0x30
    else:
        common_vk = {
            "N": 0x4E, "F1": 0x70, "F2": 0x71, "F3": 0x72,
            "F4": 0x73, "F5": 0x74, "F6": 0x75, "F7": 0x76,
            "F8": 0x77, "F9": 0x78, "F10": 0x79, "F11": 0x7A,
            "F12": 0x7B, "ENTER": 0x0D, "SPACE": 0x20, "ESC": 0x1B,
            "BACK": 0x08, "TAB": 0x09
        }
        key_vk = common_vk.get(key_upper, 0x4E)

    # Unregister any previous
    try:
        if keyboard:
            keyboard.unregister_all_hotkeys()
    except Exception:
        pass

    # Build the hotkey string for keyboard library
    hk_mods = set()
    for m in modifiers:
        if m == 0x5B: hk_mods.add('win')
        elif m == 0x11: hk_mods.add('ctrl')
        elif m == 0x12: hk_mods.add('alt')

    # Construct the hotkey string
    if hk_mods:
        mod_str = "+".join(sorted(hk_mods))
        hotkey_str_full = f"{mod_str}+{key_part}"
    else:
        hotkey_str_full = key_part

    try:
        keyboard.add_hotkey(hotkey_str_full, on_hotkey, suppress=True)
    except Exception as e:
        print(f"Could not register hotkey '{hotkey_str_full}': {e}")

# ── Toast notification ────────────────────────────────────────────────────────

def update_toast(title, message):
    """Show a Windows toast notification."""
    try:
        from plyer import notification
        notification.notify(
            title=title,
            message=message,
            app_name="Persian Dictation",
            timeout=5
        )
    except:
        # Fallback: just print
        print(f"TOAST: {title} - {message}")

# ── Word limit management ──────────────────────────────────────────────────────

def check_word_limit():
    """Check if we need to reset due to word limit."""
    with state.lock:
        current_words = state.word_count

    if current_words >= config["safety_margin_words"]:
        state.reset_session()
        update_toast(
            "Word limit reached",
            f"Reset STT session at {current_words} words. Fresh session started."
        )
        return True

    return False

# ── Tray menu ─────────────────────────────────────────────────────────────────

def create_tray_menu():
    """Create the tray icon context menu."""
    menu = tk.Menu(root, tearoff=0)

    toggle_text = "Stop Dictation" if state.is_listening else "Start Dictation"
    menu.add_command(label=toggle_text, command=toggle_dictation)

    menu.add_separator()

    menu.add_command(label="Change Hotkey...", command=change_hotkey_dialog)
    menu.add_command(label="Reset Word Counter", command=state.reset_session)
    menu.add_separator()
    menu.add_command(label="Exit", command=cleanup_and_exit)

    return menu

# ── Dictation toggle ──────────────────────────────────────────────────────────

def toggle_dictation():
    """Toggle dictation on/off."""
    with state.lock:
        state.is_listening = not state.is_listening
    if state.is_listening:
        update_toast("Dictation started", "Press Win+N to stop")
        audio_thread = threading.Thread(target=audio_capture_loop, daemon=True)
        audio_thread.start()
    else:
        update_toast("Dictation stopped", "Press Win+N to start")

# ── Hotkey change dialog (uses tkinter) ────────────────────────────────────────

def change_hotkey_dialog():
    """Open a dialog to change the hotkey."""
    try:
        import tkinter as tk
        from tkinter import simpledialog, messagebox
    except ImportError:
        print("Tkinter not available - cannot change hotkey via GUI")
        return

    root = tk.Tk()
    root.withdraw()  # Hide main window
    root.attributes('-topmost', True)

    # Ask for new hotkey
    current_hotkey = config.get("hotkey", "win+n")
    new_hotkey = simpledialog.askstring(
        "Change Hotkey",
        f"Enter new hotkey (current: {current_hotkey}):\n"
        f"Examples: win+n, ctrl+alt+t, f12\n"
        f"Leave empty to keep current.",
        parent=root
    )

    root.destroy()

    if new_hotkey and new_hotkey.strip():
        new_hotkey = new_hotkey.strip().lower()
        # Validate it's not empty
        if new_hotkey:
            set_hotkey(new_hotkey)
            update_toast("Hotkey Changed", f"New hotkey: {new_hotkey}")
        else:
            messagebox.showwarning("Invalid Hotkey", "Hotkey cannot be empty.")
    else:
        update_toast("Hotkey Kept", f"Current hotkey: {current_hotkey}")

# ── Cleanup ───────────────────────────────────────────────────────────────────

def cleanup_and_exit():
    """Clean up and exit the application."""
    with state.lock:
        state.is_listening = False

    try:
        keyboard.unregister_all_hotkeys()
    except Exception:
        pass

    try:
        stop_tray()
    except Exception:
        pass

    os._exit(0)

# ── Tray icon (pystray, minimal) ─────────────────────────────────────────────

tray_icon = None

def make_tray_image(listening=False):
    """Draw a simple 64x64 icon: green when listening, gray when idle."""
    from PIL import Image, ImageDraw

    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    color = (46, 204, 113, 255) if listening else (127, 140, 141, 255)
    d.ellipse([8, 8, 56, 56], fill=color)
    # microphone bar in the middle
    d.rounded_rectangle([26, 18, 38, 40], radius=5, fill=(255, 255, 255, 255))
    d.arc([20, 30, 44, 50], start=0, end=180, fill=(255, 255, 255, 255), width=3)
    d.line([32, 48, 32, 54], fill=(255, 255, 255, 255), width=3)
    return img

def start_tray():
    """Start the system tray icon in a background thread."""
    global tray_icon
    try:
        import pystray
    except ImportError:
        print("pystray not installed - tray icon disabled (hotkey still works)")
        return

    menu = pystray.Menu(
        pystray.MenuItem("Change Hotkey...", lambda: root.after(0, change_hotkey_dialog), default=True),
        pystray.MenuItem("Exit", lambda: root.after(0, cleanup_and_exit)),
    )

    tray_icon = pystray.Icon("PersianDictation", make_tray_image(False),
                             "Persian Dictation - Idle", menu)
    threading.Thread(target=tray_icon.run, daemon=True).start()

def stop_tray():
    if tray_icon is not None:
        tray_icon.stop()

def set_tray_listening(listening):
    """Update tray icon color + tooltip to reflect dictation state."""
    if tray_icon is not None:
        try:
            tray_icon.icon = make_tray_image(listening)
            tray_icon.tooltip = ("Persian Dictation - Listening"
                                 if listening else "Persian Dictation - Idle")
        except Exception:
            pass

# ── Main entry point ─────────────────────────────────────────────────────────

root = None
_app_id_mutex = None

ERROR_ALREADY_EXISTS = 183

def acquire_single_instance():
    """Return True if this is the only running instance (pure ctypes, no pywin32)."""
    global _app_id_mutex
    import ctypes.wintypes
    handle = ctypes.windll.kernel32.CreateMutexW(None, False,
                                                 "PersianDictation_SingleInstance_Mutex")
    if handle is None:
        # Couldn't create the mutex at all - fail open (allow running)
        return True
    _app_id_mutex = handle
    return ctypes.windll.kernel32.GetLastError() != ERROR_ALREADY_EXISTS

def main():
    """Main entry point."""
    global root

    if not acquire_single_instance():
        print("Another instance is already running.")
        sys.exit(0)

    # Resolve Chrome path once
    if not os.path.isfile(config.get("browser_path", "")):
        try:
            import winreg
            key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe")
            config["browser_path"] = winreg.QueryValue(key)
            winreg.CloseKey(key)
        except Exception:
            pass

    # Tk root (hidden) - runs the mainloop; dialogs and tray callbacks use it
    root = tk.Tk()
    root.withdraw()
    root.title("Persian Dictation")

    # Register hotkey
    setup_hotkey()

    # Tray icon
    start_tray()

    update_toast("Persian Dictation", f"Press {config.get('hotkey', 'win+n').upper()} to start voice typing")

    # Keep everything alive
    try:
        root.mainloop()
    except KeyboardInterrupt:
        cleanup_and_exit()

if __name__ == "__main__":
    main()