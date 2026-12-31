# Persian Dictation

Persian (Farsi) voice typing for Windows. Click the blue mic (or press
`Ctrl+Alt+D`), speak, and when you pause the complete sentence is added to
the app's dark chat box. You can then edit the text in the box like a normal
text field (type, delete, select, copy, paste).

There are no speed/quality modes to choose. One speech path is used:

- **Google Web Speech (online)** - the same free engine behind Chrome / Google
  Docs voice typing. No account or API key is needed, but it needs internet.
- **Offline Whisper (automatic fallback)** - if Google fails (no internet or
  timeout), the app switches to local **faster-whisper** for that listening
  session and shows "Google unavailable - using offline Whisper". It uses an
  NVIDIA GPU when CUDA is available, otherwise CPU (int8).

## How it works

1. While listening is on, the microphone is captured at 16 kHz mono.
2. A simple energy VAD groups speech into phrases (ends after ~0.8 s of
   silence, max 20 s). Clicking the mic to stop also finishes the current
   phrase.
3. Each finished phrase is transcribed as one complete text.
4. The text is appended to the editable chat box (logical Persian text, so
   copying and editing stay natural).

## GUI

A compact dark floating window (drag it by the top bar):

- status + shortcut at top-left, drag handle, **X** hides the window to the
  system tray
- editable chat box (placeholder "Tap the mic and speak...")
- **gear** (Settings): shortcut (**Record** captures the keys you press),
  microphone, Clear text, Done
- blue **mic** button toggles listening; a blue ring pulses with your voice
- **?** opens quick help

Tray icon: left click / double click opens the window; right click opens a
menu with **Open Persian Dictation** and **Exit**.

## Install (from source)

Requires Windows 10/11 and Python 3.11 x64.

```bash
cd dictation-tool
pip install -r requirements.txt
python main.py
```

No-login start: just allow the microphone the first time.

### Optional: NVIDIA GPU speed-up for the offline fallback

```bash
pip install nvidia-cublas-cu12 nvidia-cudnn-cu12 nvidia-cuda-runtime-cu12
```

The app adds those DLL folders to the search path on start. If CUDA fails at
warm-up, it uses CPU automatically.

The offline model is downloaded on first use into
`%LOCALAPPDATA%\PersianDictation\models` (Turbo is about 1.6 GB). Google
recognition does not need a model.

### Config

`%LOCALAPPDATA%\PersianDictation\config.json`:

| key | meaning | default |
|-----|---------|---------|
| `hotkey` | global toggle shortcut | `ctrl+alt+d` |
| `language` | language code | `fa` |
| `mic` | microphone device index (empty = system default) | empty |
| `device` | `auto`, `cuda`, or `cpu` | `auto` |
| `pos` | last window position `[x, y]` | last used |

Log file: `%LOCALAPPDATA%\PersianDictation\persian_dictation.log`.

## Build the .exe (PyInstaller)

```bash
pip install pyinstaller
pyinstaller --noconfirm --clean --distpath dist --workpath build PersianDictation.spec
```

The result is one app folder: `dist\PersianDictation\PersianDictation.exe`
(plus its `_internal` folder). Start it from there; the folder can be moved
as a whole. If `%LOCALAPPDATA%` is not writable, settings and log go to a
`PersianDictationData` folder next to the exe.

## Notes

- Single instance: launching again shows the window of the running copy.
- The shortcut is saved and reused; if it is taken by another app, Settings
  shows "This key is used by another app" and you can record a new one.
- Microphone permission is requested by Windows on first capture.
- The Google engine is an unofficial free endpoint; if Google changes or
  blocks it, offline Whisper is used instead.
