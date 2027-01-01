# Rust Rewrite Plan: Persian Dictation (Minimal Native Windows)

> Note: the Python app (v2.2.0) no longer uses the unofficial Google Web
> Speech endpoint or clipboard paste. It types with SendInput Unicode and
> uses offline Whisper plus optional Google Cloud Speech over OAuth. The
> hardcoded key was removed from `src/speech.rs`; it now reads the optional
> `PD_GOOGLE_API_KEY` environment variable at runtime. This plan is kept for
> reference and still describes the old clipboard phase.

## Goal

Rebuild the Python dictation app in Rust for lower resource use and a smaller binary. Keep the same user-facing behavior: Google Web Speech (primary) with offline Whisper fallback, global hotkey, system tray, editable chat box, and paste-to-active-app.

## Crate Choices (Windows-only, minimal deps)

| Concern | Crate | Notes |
|---|---|---|
| Win32 API | `windows` (features: Win32_UI_WindowsAndMessaging, Win32_System_Threading, Win32_Graphics_Gdi, Win32_UI_Shell, Win32_System_DataExchange, Win32_UI_Input_KeyboardAndMouse) | Direct bindings, no wrapper overhead |
| Audio capture | `cpal` | Cross-platform, WASAPI on Windows, 16 kHz mono |
| HTTP client | `reqwest` (blocking or tokio) | Google speech endpoint; rustls for TLS |
| FLAC encoding | `flacenc` | Pure Rust FLAC encoder for 16 kHz mono PCM |
| GUI | `egui` + `eframe` (native backend) | Lightweight, dark theme, minimal |
| Global hotkey | `global-hotkey` crate OR raw RegisterHotKey | Simpler to use crate |
| System tray | `tray-icon` crate OR raw Shell_NotifyIconW | Simpler to use crate |
| JSON config | `serde` + `serde_json` | Config load/save |
| Logging | `log` + `env_logger` or simple file append | Match existing log format |

## Architecture

```
src/
  main.rs          - entry point, single instance mutex, message pump
  config.rs        - load/save config.json (hotkey, language, mic, device, pos)
  hotkey.rs        - RegisterHotKey wrapper, WM_HOTKEY handler, parse/format
  tray.rs          - Shell_NotifyIconW wrapper, right-click menu (Open/Exit)
  audio.rs         - cpal InputStream, 16 kHz mono, VAD phrase endpointing
  speech.rs        - google_recognize (FLAC -> HTTP -> JSON), whisper fallback
  paste.rs         - clipboard set (CF_UNICODETEXT), SetForegroundWindow, SendInput Ctrl+V
  gui.rs           - egui dark floating window: status, chat box, mic button, settings, help
  app.rs           - App state, event pump, listening toggle, target hwnd capture
```

## Phases

### Phase 1: Skeleton + Config + Logging
- Cargo project with windows crate
- Config load/save (same keys: hotkey, language, mic, device, pos)
- Log file in app data dir (same fallback logic)
- Single instance mutex
- Compiles to a small binary

### Phase 2: Audio + VAD + Google Speech
- cpal capture at 16 kHz mono
- Energy VAD (same thresholds: 0.006, noise*2.5+0.002, 0.8s silence, 20s max, 0.25s min)
- FLAC encode via flacenc
- HTTP POST to Google speech endpoint, parse JSON transcripts
- clean_text normalization (Arabic ي/ك -> Persian ی/ک)
- Emit final text to GUI

### Phase 3: Hotkey + Tray
- RegisterHotKey with parse_hotkey (same format: ctrl+alt+d)
- Hidden message-pump window on dedicated thread
- WM_SHOW_EXISTING for second instance
- Shell_NotifyIconW tray icon with right-click menu (Open/Exit)
- X button hides to tray; tray unavailable -> exit

### Phase 4: GUI (egui)
- Dark floating window: top drag bar + X, status text, chat box (editable, rtl)
- Gear icon -> Settings dialog (shortcut record, mic select)
- Help dialog
- Mic button toggle listening
- System tray integration

### Phase 5: Paste-to-Active-App
- On hotkey press: capture GetForegroundWindow as target
- On phrase complete: SetForegroundWindow(target) with keybd_event trick + AttachThreadInput
- Set clipboard (CF_UNICODETEXT, GlobalAlloc/GlobalLock)
- SendInput Ctrl+V
- Flash "Pasted" status

### Phase 6: Whisper Fallback
- Optional: bundle faster-whisper via Python subprocess OR use whisper-rs
- For minimal version: skip Whisper initially, add later
- If Google fails: show "Google unavailable" notice, attempt Whisper

### Phase 7: Build + Package
- cargo build --release
- Target: < 20 MB binary (vs 314 MB Python)
- No Python runtime, no CUDA DLL bundling (use system CUDA if available)
- Installer: Inno Setup or NSIS

## Key Differences from Python Version

1. **No PyInstaller** — single native exe, ~10-20 MB
2. **No Python runtime** — faster startup, lower memory
3. **Audio via cpal** — replaces sounddevice
4. **FLAC via flacenc** — pure Rust, no soundfile dependency
5. **GUI via egui** — replaces Tkinter, cross-platform potential
6. **Hotkey/tray via crates** — replaces raw Win32 ctypes
7. **Whisper fallback** — optional, can use whisper-rs (C++ bindings) or skip for minimal

## Minimal First Milestone

Phase 1-3 + Phase 5 (paste) with Google speech only, no GUI (console output). This proves the core pipeline works in Rust before investing in GUI.

## Estimated Effort

- Phase 1-2: ~2-3 days (audio + speech)
- Phase 3: ~1 day (hotkey + tray)
- Phase 4: ~2-3 days (egui GUI)
- Phase 5: ~1 day (paste logic)
- Phase 6: ~2-3 days (Whisper integration)
- Phase 7: ~1 day (build + package)

Total: ~9-13 days for full parity with Python version.

## Open Questions

1. Should Whisper fallback use whisper-rs (Rust bindings to whisper.cpp) or spawn a Python subprocess?
2. egui vs native Win32 controls — egui is simpler but less "native" looking
3. Should the Rust version support the same config file format for migration?
4. CUDA DLL handling — Rust can dlopen at runtime like Python, or bundle minimal DLLs
