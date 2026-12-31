#!/usr/bin/env python
"""Test clipboard + SendInput paste into a real text field."""
import sys, time, ctypes, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import tkinter as tk
from main import App

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32


def get_clipboard_text():
    CF_UNICODETEXT = 13
    user32.OpenClipboard.argtypes = [ctypes.c_void_p]
    user32.OpenClipboard.restype = ctypes.c_bool
    user32.GetClipboardData.argtypes = [ctypes.c_uint]
    user32.GetClipboardData.restype = ctypes.c_void_p
    user32.CloseClipboard.restype = ctypes.c_bool
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalUnlock.restype = ctypes.c_bool
    if not user32.OpenClipboard(None):
        return None
    h = user32.GetClipboardData(CF_UNICODETEXT)
    txt = None
    if h:
        ptr = kernel32.GlobalLock(h)
        if ptr:
            txt = ctypes.wstring_at(ptr)
            kernel32.GlobalUnlock(h)
    user32.CloseClipboard()
    return txt


def main():
    root = tk.Tk()
    root.title("PasteTarget")
    text = tk.Text(root, width=40, height=5, font=("Segoe UI", 12))
    text.pack(padx=10, pady=10)
    root.update_idletasks()
    root.deiconify()
    root.lift()
    root.focus_force()
    time.sleep(0.5)
    text.focus_set()
    root.update()
    time.sleep(0.3)

    target_hwnd = int(user32.FindWindowW(None, "PasteTarget"))
    print(f"target hwnd: {target_hwnd}")

    app = App()
    test_text = "سلام دنیا تست"
    ok = app._set_clipboard_text(test_text)
    print(f"clipboard set ok: {ok}")
    cb = get_clipboard_text()
    print(f"clipboard readback: {cb!r}")
    assert cb == test_text, f"clipboard mismatch: {cb!r} != {test_text!r}"

    app._focus_window(target_hwnd)
    time.sleep(0.2)
    app._send_paste_keys()
    time.sleep(0.5)
    root.update()
    content = text.get("1.0", "end-1c")
    print(f"target text after paste: {content!r}")
    if content.strip() == test_text:
        print("PASS: text pasted into target field")
    else:
        print("FAIL: text not pasted correctly")
    root.destroy()


if __name__ == "__main__":
    main()