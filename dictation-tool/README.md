# Persian Voice-to-Text Typing Layer

A minimal Windows desktop tool for Persian dictation. A global hotkey toggles
voice typing on/off system-wide. Two recognition engines are available, both
free:

- **No-login (default)** — Chrome's built-in Web Speech API (`fa-IR`). Works
  out of the box with **no account and no sign-in**. Best for quick use.
- **Google Docs sign-in (fallback)** — Google Docs voice typing in a
  background Chrome window, using the same Google recognizer but with higher
  quality and continuous mode. Requires signing in to a Google account in the
  background window.

Recognized Persian text is injected at the cursor of whatever app you focus
(`SendInput`, UNICODE keystrokes). No admin rights, no API keys.

## How it works

1. A global hotkey (chosen at first run, remembered afterward) toggles dictation.
2. A background, minimized Chrome runs the selected engine:
   - *No-login*: an in-app page uses `SpeechRecognition` (`lang=fa-IR`,
     final transcripts only), auto-restarting across silent gaps.
   - *Google Docs*: a document with "Voice typing" enabled and the mic granted.
3. As you speak, Google writes the recognized Persian text.
4. The tool polls for new text, types it into the focused app, then clears it.

## Setup

```bash
cd dictation-tool

# Install Python dependencies
pip install -r requirements.txt
```

The tool finds your system Chrome automatically. If it cannot, set
`chrome_path` in the config file.

- **No-login mode** needs nothing else — just allow microphone access when
  Windows asks.
- **Google Docs mode** needs a one-time Google sign-in: start the app, then
  right-click the tray icon > **Sign in to Google** and sign in in the
  window that appears. The profile is remembered.

### Config

Stored at `%APPDATA%\PersianDictation\config.json`:

| key | meaning | default |
|-----|---------|---------|
| `hotkey` | key combination that toggles dictation | chosen at first run |
| `engine` | recognition engine | `webspeech` (or `gdocs`) |
| `language` | recognition language | `fa` |
| `chrome_path` | path to chrome.exe (auto-detected if empty) | auto |
| `profile_dir` | Chrome profile for the engine | `%APPDATA%\PersianDictation\chrome_profile` |

## Usage

- **First run**: a dialog asks which key combination to use (e.g. `win+n`,
  `ctrl+alt+t`, `f9`). It is saved and remembered.
- **Toggle**: press the hotkey, or right-click the tray icon > Start/Stop.
- **Switch engine**: right-click the tray icon > "Engine: No-login (Chrome)"
  or "Engine: Google Docs (sign-in)".
- **Sign in** (Google Docs engine only): right-click the tray icon >
  "Sign in to Google".
- **Change hotkey**: double-click the tray icon, or right-click > Change Hotkey.
- **Quit**: right-click the tray icon > Exit.

The tray icon is green while listening and gray when idle.

> **Quality note:** the no-login engine transcribes in final-chunk segments
> and is slightly less accurate than Google Docs continuous mode. If you need
> the highest quality, use the Google Docs engine and sign in once.

## Build the .exe (PyInstaller)

```bash
pip install pyinstaller
pyinstaller --onefile --windowed --name "PersianDictation" \
  --collect-all playwright --collect-all pystray main.py
```

The executable is written to `dist\`. It bundles everything; just double-click
to run. Note the background Chrome must be able to sign in to Google for the
first run, and a microphone must be available.

## Notes

- Windows 11 compatible; runs without admin rights.
- Google Docs voice typing requires the system language to support Persian;
  set the "listening" language to Persian in Google Docs settings if it is not
  auto-detected.
- The recognized text is typed into the focused window via simulated keystrokes.
