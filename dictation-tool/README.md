# Persian Dictation

Persian (Farsi) voice typing for Windows. Click the blue mic (or press
`Ctrl+Alt+D`), speak, and when you pause the complete sentence is added to
the app's dark chat box. Click any editable field in another app, press the
shortcut and speak: the finished text is pasted automatically at the caret
(clicked position) of that field — no manual copy/paste. You can also edit
the text in the app's box like a normal text field.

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
4. The text is inserted at the caret of the editable chat box (logical
   Persian text, so copying and editing stay natural).
5. If listening was started by the shortcut while another app's field was
   focused, that window is remembered. The app window is not shown or raised
   and focus stays in your field. Each finished phrase is put on the
   clipboard and pasted there with `Ctrl+V`, so it lands exactly at your
   caret.

## GUI

A compact dark floating window (drag it by the top bar):

- status + shortcut at top-left, drag handle, **X** hides the window to the
  system tray
- editable chat box (placeholder "Tap the mic and speak...")
- **gear** (Settings): shortcut (**Record** captures the keys you press),
  microphone, **Install updates automatically** checkbox, **Check for
  updates** button, Clear text, Done
- blue **mic** button toggles listening; a blue ring pulses with your voice
- **?** opens quick help

Tray icon: left click / double click opens the window; right click opens a
menu with **Open Persian Dictation** and **Exit**.

## Install (Windows installer)

Download `PersianDictation-Setup-<version>.exe` from the GitHub Releases
page and run it. No administrator rights are needed.

- Installs for the current user to
  `%LOCALAPPDATA%\Programs\PersianDictation`.
- Creates a **Persian Dictation** shortcut in the Start Menu (and optionally
  on the desktop). Right-click the shortcut to **Pin to Start** or **Pin to
  taskbar**.
- Adds an uninstaller under Windows Settings → Apps.
- Silent update flags are supported (`/VERYSILENT /SUPPRESSMSGBOXES
  /NORESTART`), and silent installs restart the app after updating.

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
| `auto_update` | check GitHub Releases at startup | `true` |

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

## Build the installer (Inno Setup)

Install Inno Setup 6 once:

```bash
winget install --id JRSoftware.InnoSetup -e
```

Then build the app and the installer in one step (run with Python 3.11):

```bash
cd dictation-tool
python build_installer.py
```

This runs PyInstaller with `PersianDictation.spec` and then `ISCC.exe` with
`installer.iss`. The result is
`dist_installer\PersianDictation-Setup-<version>.exe`. The version comes from
`APP_VERSION` in `main.py`. Use `python build_installer.py --skip-app` to
rebuild only the installer from an existing `dist\PersianDictation` folder.

## Updates (GitHub Releases)

The app reads `APP_VERSION` from `main.py` and checks:

`https://api.github.com/repos/mhbanaei/FarsiVoice/releases/latest`

- **Settings → Check for updates** (always available) asks GitHub and shows
  the result. If a newer version exists and the release has an `.exe` asset
  (preferred name: `PersianDictation-Setup-<version>.exe`), the app asks to
  download and install it.
- **Install updates automatically** (on by default, saved as `auto_update`)
  makes the app check once at startup. Turn it off to stop automatic checks;
  manual checks still work.
- The downloaded installer runs silently
  (`/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /CLOSEAPPLICATIONS
  /RESTARTAPPLICATIONS`), the app exits, and the installer starts the new
  version again. Settings and models in `%LOCALAPPDATA%\PersianDictation`
  are kept.
- If no release exists yet, a manual check shows "No published release
  found"; automatic checks stay silent in the log.

### Publishing a release

1. Bump `APP_VERSION` in `dictation-tool/main.py` and `version` in
   `dictation-tool/pyproject.toml` (same version, for example `2.2.0`).
2. Commit and push the changes.
3. Push a tag with the same version, for example `v2.2.0`:

   ```bash
   git tag v2.2.0
   git push origin v2.2.0
   ```

   The workflow `.github/workflows/release.yml` checks that `APP_VERSION`
   matches the tag, builds the app and installer on Windows, and publishes a
   GitHub Release with `PersianDictation-Setup-<version>.exe` attached.

You can also publish manually: run `python build_installer.py`, create a
GitHub Release with tag `v<version>`, and upload
`dist_installer\PersianDictation-Setup-<version>.exe` as an asset. Installed
copies will find it on their next check.

## Notes

- Single instance: launching again shows the window of the running copy.
- The shortcut is saved and reused; if it is taken by another app, Settings
  shows "This key is used by another app" and you can record a new one.
- Microphone permission is requested by Windows on first capture.
- The Google engine is an unofficial free endpoint; if Google changes or
  blocks it, offline Whisper is used instead.
