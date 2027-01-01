# Persian Dictation

Persian (Farsi) voice typing for Windows. Click the blue mic (or press
`Ctrl+Alt+D`), speak, and when you pause the finished phrase is typed
directly into the focused field of the window you were using — no manual
copy/paste and no clipboard changes. The same text is added to the app's
dark, editable chat box so you can read or edit it.

## Speech recognition

Two engines are available. **Offline Whisper is the default and works with
no account and no API key.**

- **Offline Whisper (local, default)** — `faster-whisper` with
  `large-v3-turbo`. It is free, has no usage limit, needs no account and
  works without internet. The model is downloaded on first use into
  `%LOCALAPPDATA%\PersianDictation\models` (about 1.6 GB). It uses an NVIDIA
  GPU when CUDA is available, otherwise CPU (int8).
- **Google Cloud Speech-to-Text (optional, online)** — used only when the
  build is configured with a Google OAuth client and the user signs in with
  a Google account. Requests use the user's OAuth 2.0 token; **no API key is
  stored in the app or the source**. If Google Cloud fails or refuses the
  request, the app automatically uses offline Whisper for the rest of that
  listening session and shows a notice.

Why no free keyless online API is the default: there is no official,
public, free and keyless Persian speech API. The previous version used the
undocumented Google Web Speech endpoint with a shared embedded key. That
key is now removed from the code because it is a credential in a public
repository and the endpoint is unofficial and unstable. Current options:

| Option | Official | Cost / limit | Needs key or account | Notes |
|---|---|---|---|---|
| Offline faster-whisper | yes (open model) | free, unlimited | no | works offline, private; large download, slower on CPU |
| Google Cloud Speech-to-Text v1 | yes | 60 min/month free, then paid | OAuth (no API key in app) | good Persian quality, needs internet and a Cloud project |
| Groq / OpenAI / Azure / Deepgram | yes | free tier or credit | API key | key must be kept on a server, not in a desktop app |
| Google Web Speech `speech-api/v2` | no (unofficial) | free | shared embedded key | removed from this project |
| Puter.js | third-party wrapper | user's own Puter account | no key | browser/JS only, not for a native Windows app |

A proxy server that hides a provider key was **not** added: it costs money
to host and is not needed because offline Whisper already covers every user
for free. If you want online speech for a wide public release, the clean
option is such a small backend (service account on the server, Google
sign-in on the client).

## Google sign-in and security

- **No API key, client secret or token is in the source code.** The OAuth
  client ID (public identifier) and optional project ID/client secret are
  read at runtime from environment variables or a local `oauth.json` in the
  app data folder (`%LOCALAPPDATA%\PersianDictation\oauth.json`). The file is
  ignored by git.
- Sign-in uses OAuth 2.0 Authorization Code with **PKCE (S256)** and a
  **loopback redirect** on `127.0.0.1` with a random port. The system browser
  handles the login; the app never sees the password. The `state` value is
  checked on the redirect.
- Tokens are encrypted with **Windows DPAPI** (`CryptProtectData`, current
  user) and stored in `%LOCALAPPDATA%\PersianDictation\auth.dat`. Tokens are
  never written to the log. Sign-out revokes the token at Google and deletes
  the file. Deleting `auth.dat` also signs out.
- Access tokens refresh automatically when expired; an invalid refresh token
  clears the stored session and falls back to offline Whisper.
- Access control: offline speech uses no service. Google Cloud requests work
  only for Google accounts that have permission on the configured Cloud
  project (IAM roles such as `Service Usage Consumer` on that project). So
  unauthorized users cannot use the project's quota. Requests carry
  `x-goog-user-project: <project_id>` so usage is billed to that project.
- The old embedded Google Web Speech key is gone from `main.py` and from
  the Rust prototype (`rust/src/speech.rs` now reads an optional key from
  `PD_GOOGLE_API_KEY` at runtime). The old key still exists in older git
  commits and old release binaries; treat it as public and do not reuse it.

### Enabling Google Cloud speech (for the project owner)

1. In Google Cloud Console create a project, enable **Cloud Speech-to-Text
   API**, and make sure billing is active (60 free minutes per month on v1,
   then paid).
2. Configure the OAuth consent screen. For a public app the
   `cloud-platform` scope is sensitive; while the app is in **Testing** mode
   only added test users can sign in (up to 100).
3. Create an OAuth client ID of type **Desktop app**.
4. Give the app the client settings in one of these ways:
   - environment variables `PD_GOOGLE_CLIENT_ID`,
     `PD_GOOGLE_CLIENT_SECRET` (only if your client needs it),
     `PD_GOOGLE_PROJECT_ID`, or
   - `%LOCALAPPDATA%\PersianDictation\oauth.json`:

     ```json
     {
       "client_id": "xxxxxxxx.apps.googleusercontent.com",
       "client_secret": "",
       "project_id": "your-project-id"
     }
     ```

5. Grant the Google accounts that may use the project access in IAM (for
   example the role *Service Usage Consumer*). Add the same accounts as test
   users while the consent screen is in testing mode.
6. Start the app, sign in with Google (first-run dialog or Settings), and
   speak. Without these settings the first-run dialog says sign-in is not
   set up and the app uses offline Whisper.

No credentials are shipped in the repository or the installer. If no
`oauth.json` or environment variable is present, Google sign-in stays
disabled and offline Whisper is used.

## Direct typing in Windows apps

When listening starts from the global shortcut while another app has focus,
that top-level window is remembered. The app window is not raised. For each
finished phrase the app checks that the target window is foreground, then
sends the text as **Unicode key events with `SendInput`
(`KEYEVENTF_UNICODE`)** in small chunks, and stops immediately if another
window becomes foreground. The clipboard is never opened or changed.

### Injection methods compared

| Method | Unicode / Persian / ZWNJ | App support | Latency | Privileges | Limits |
|---|---|---|---|---|---|
| **SendInput `KEYEVENTF_UNICODE` (chosen)** | direct UTF-16 code units, logical text, ZWNJ and punctuation preserved | Win32 edits, RichEdit, Notepad, Office, Qt apps (Telegram Desktop, TeamSpeak), Electron/Chromium browsers, UWP text boxes | fast (~1 ms per 10 chars with small delay) | no admin; UIPI blocks sending to higher-integrity windows | no real characters in console/terminal, games with raw input, or UAC secure desktop; elevated target apps need an elevated sender |
| Windows Text Services Framework (TSF) | full, via `ITfRange::SetText` | only TSF-aware text services; needs a registered COM text service | medium | COM registration, C++/Rust DLL | too invasive for this Python app, many legacy apps are not TSF-aware |
| UI Automation | only `ValuePattern.SetValue` (whole value) | some Win32/UWP edits | slow | none | no caret insertion; replaces the whole field and loses formatting; not reliable in browsers/contenteditable |
| Clipboard + `Ctrl+V` | full | broad | fast | none | **forbidden here**: changes user clipboard and races with other apps |
| WinRT `InputInjector` | full | UWP packaged apps only | fast | special `inputInjectionBrokered` capability | not usable by a normal desktop app |

SendInput Unicode was chosen because it matches or beats the other methods
for compatibility and typing quality, needs no extra components or
registration, and works for logical Persian text with ZWNJ (U+200C) and
punctuation. TSF and UIA add complexity without covering the remaining
SendInput limits. There is intentionally **no clipboard fallback**, so the
no-clipboard guarantee always holds.

### Compatibility checked

Real `SendInput` typing was tested with Persian letters, ZWNJ, Persian
digits, quotes, parentheses and question/exclamation marks:

- Tkinter `Text` control (Win32 GDI text input) — exact text matched.
- Win32 `EDIT` control in a **separate process** — exact text matched.
- Microsoft Edge (Chromium) textarea in an app window — text read back from
  the page matched exactly, and the clipboard sentinel stayed unchanged.

Not tested live: Microsoft Word, Telegram Desktop, TeamSpeak, UWP apps,
elevated windows, terminals and games (see limits above).

### Other limits

- If the target app runs **as administrator** and Persian Dictation does
  not, Windows blocks `SendInput` (UIPI). The status bar shows that Windows
  blocked input and no text is typed into another window.
- Console windows and Windows Terminal do not accept Unicode typing this
  way; games using DirectInput/raw input and UAC password prompts are not
  supported.
- Focus is checked before start and before each chunk. If focus moves, the
  remaining text is not typed into the wrong window.
- Text is always inserted at the current caret of the focused control.

## How it works

1. While listening is on, the microphone is captured at 16 kHz mono.
2. A simple energy VAD groups speech into phrases (ends after ~0.8 s of
   silence, max 20 s). Clicking the mic to stop also finishes the current
   phrase.
3. Each finished phrase is transcribed as one complete text: Google Cloud
   Speech when signed in, otherwise offline Whisper, with automatic fallback
   from Cloud to Whisper.
4. Text is normalized: Arabic yeh/kaf become Persian yeh/kaf, whitespace is
   collapsed; ZWNJ and punctuation are kept.
5. The text is inserted at the caret of the editable chat box and typed
   directly into the remembered target window with SendInput Unicode.

## GUI

A compact dark floating window (drag it by the top bar):

- status + shortcut at top-left, drag handle, **X** hides the window to the
  system tray; the app keeps working from the tray and hotkey
- editable chat box (placeholder "Tap the mic and speak...")
- **gear** (Settings): shortcut (**Record** captures keys), microphone,
  Google account status/sign-in/sign-out, **Install updates automatically**,
  **Check for updates**, Clear text, Done
- blue **mic** button toggles listening; a blue ring pulses with your voice
- **?** opens quick help

Tray icon: left click / double click opens the window; right click opens a
menu with **Open Persian Dictation** and **Exit**.

On the first run a **Google account** dialog opens once: it offers
sign-in when the build has a Google OAuth client, or explains that offline
speech is used when sign-in is not set up. You can reopen it or sign out
from Settings. The app can stay hidden in the tray; you do not need to keep
the main window open to dictate.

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

No account is needed: allow the microphone on first use and the offline
model downloads on first dictation.

### Optional: NVIDIA GPU speed-up for offline Whisper

```bash
pip install nvidia-cublas-cu12 nvidia-cudnn-cu12 nvidia-cuda-runtime-cu12
```

The app adds those DLL folders to the search path on start. If CUDA fails at
warm-up, it uses CPU automatically.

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
| `prefer_cloud` | use Google Cloud speech when signed in | `true` |
| `first_run_done` | first-run account dialog was shown | `false` |

Other files in `%LOCALAPPDATA%\PersianDictation`: `auth.dat` (DPAPI-encrypted
Google tokens), `oauth.json` (optional local OAuth client settings, not in
git), `models` (offline Whisper model), `persian_dictation.log` (log, no
tokens).

## Build the .exe (PyInstaller)

```bash
pip install pyinstaller
pyinstaller --noconfirm --clean --distpath dist --workpath build PersianDictation.spec
```

The result is one app folder: `dist\PersianDictation\PersianDictation.exe`
(plus its `_internal` folder). Start it from there; the folder can be moved
as a whole. If `%LOCALAPPDATA%` is not writable, settings and log go to a
`PersianDictationData` folder next to the exe. New modules (`auth.py`,
`injector.py`, `cloud_speech.py`) are imported by `main.py`, so PyInstaller
includes them automatically.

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
  version again. Settings, models and sign-in in
  `%LOCALAPPDATA%\PersianDictation` are kept.
- If no release exists yet, a manual check shows "No published release
  found"; automatic checks stay silent in the log.

### Publishing a release

1. Bump `APP_VERSION` in `dictation-tool/main.py` and `version` in
   `dictation-tool/pyproject.toml` (same version, for example `2.3.0`).
2. Commit and push the changes.
3. Push a tag with the same version, for example `v2.3.0`:

   ```bash
   git tag v2.3.0
   git push origin v2.3.0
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
- Live Google sign-in and Cloud speech could not be tested here because no
  Google Cloud project/OAuth client was available; they are covered by
  automated tests with a local mock OAuth/token/speech server. Offline
  Whisper was tested on CPU: the `large-v3-turbo` model loaded in about 90 s
  and recognized a synthesized Persian sentence
  (\"سلام دنیا، حال شما چطور است؟ امروز هوا خیلی خوب است.\") correctly with
  punctuation (the comma was dropped).
- The Rust prototype in `dictation-tool/rust` still describes the old
  clipboard approach in `rust-plan.md`; only its hardcoded key was removed
  (`PD_GOOGLE_API_KEY` from the environment).
