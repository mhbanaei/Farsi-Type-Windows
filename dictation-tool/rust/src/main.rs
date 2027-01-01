//! Persian Dictation - Rust rewrite
//!
//! Phase 1: Config, logging, single instance.
//! Phase 2: Audio capture, VAD, FLAC, Google speech recognition.

mod audio;
mod speech;

use anyhow::Result;
use std::path::PathBuf;
use std::time::{Duration, Instant};
use windows::core::PCWSTR;
use windows::Win32::Foundation::{CloseHandle, GetLastError, ERROR_ALREADY_EXISTS};
use windows::Win32::System::Threading::CreateMutexW;

// ── Config ──────────────────────────────────────────────────────────────────

#[derive(serde::Serialize, serde::Deserialize, Clone, Debug)]
struct Config {
    hotkey: String,
    language: String,
    mic: String,
    device: String,
    pos: Option<(i32, i32)>,
}

impl Default for Config {
    fn default() -> Self {
        Self {
            hotkey: "ctrl+alt+d".to_string(),
            language: "fa".to_string(),
            mic: String::new(),
            device: "auto".to_string(),
            pos: None,
        }
    }
}

// ── Paths ───────────────────────────────────────────────────────────────────

fn app_data_dir() -> PathBuf {
    if let Ok(la) = std::env::var("LOCALAPPDATA") {
        let p = PathBuf::from(la).join("PersianDictation");
        if std::fs::create_dir_all(&p).is_ok() {
            // test writable
            let probe = p.join(".write_test");
            if std::fs::write(&probe, "ok").is_ok() {
                let _ = std::fs::remove_file(&probe);
                return p;
            }
        }
    }
    // fallback to exe dir
    let base = std::env::current_exe()
        .ok()
        .and_then(|p| p.parent().map(|d| d.to_path_buf()))
        .unwrap_or_else(|| PathBuf::from("."));
    base.join("PersianDictationData")
}

fn log_path() -> PathBuf {
    app_data_dir().join("persian_dictation.log")
}

fn log_msg(msg: &str) {
    let line = format!("[{}] {}", chrono_free_timestamp(), msg);
    println!("{}", line);
    let _ = std::fs::create_dir_all(app_data_dir());
    let _ = std::fs::OpenOptions::new()
        .create(true)
        .append(true)
        .open(log_path())
        .and_then(|mut f| {
            use std::io::Write;
            writeln!(f, "{}", line)
        });
}

fn chrono_free_timestamp() -> String {
    // Simple HH:MM:SS without chrono dependency
    use std::time::SystemTime;
    let secs = SystemTime::now()
        .duration_since(SystemTime::UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs();
    let h = (secs / 3600) % 24;
    let m = (secs / 60) % 60;
    let s = secs % 60;
    format!("{:02}:{:02}:{:02}", h, m, s)
}

// ── Single instance ─────────────────────────────────────────────────────────

fn acquire_single_instance() -> bool {
    unsafe {
        let name: Vec<u16> = "PersianDictation_SingleInstance_Mutex\0"
            .encode_utf16()
            .collect();
        match CreateMutexW(None, false, PCWSTR(name.as_ptr())) {
            Ok(handle) => {
                let err = GetLastError();
                if err == ERROR_ALREADY_EXISTS {
                    let _ = CloseHandle(handle);
                    return false;
                }
                // The HANDLE wrapper has no Drop; the mutex stays open for
                // the process lifetime without closing.
                true
            }
            Err(_) => false,
        }
    }
}

// ── Config load/save ────────────────────────────────────────────────────────

fn load_config() -> Config {
    let path = app_data_dir().join("config.json");
    if path.exists() {
        if let Ok(data) = std::fs::read_to_string(&path) {
            if let Ok(cfg) = serde_json::from_str::<Config>(&data) {
                return cfg;
            }
        }
    }
    Config::default()
}

#[allow(dead_code)]
fn save_config(cfg: &Config) {
    let path = app_data_dir().join("config.json");
    let _ = std::fs::create_dir_all(app_data_dir());
    if let Ok(json) = serde_json::to_string_pretty(cfg) {
        let tmp = path.with_extension("tmp");
        if std::fs::write(&tmp, &json).is_ok() {
            let _ = std::fs::rename(&tmp, &path);
        } else {
            let _ = std::fs::write(&path, &json);
        }
    }
}

// ── Main ────────────────────────────────────────────────────────────────────

fn main() -> Result<()> {
    env_logger::init();
    log_msg("starting Persian Dictation (Rust) - phase 2");

    if !acquire_single_instance() {
        log_msg("another instance is already running");
        // TODO (phase 3): PostMessage WM_SHOW_EXISTING to running instance
        return Ok(());
    }

    let cfg = load_config();
    log_msg(&format!("loaded config: hotkey={}", cfg.hotkey));

    // Dev options: --once exits after the first text, --seconds N exits after N s.
    let args: Vec<String> = std::env::args().skip(1).collect();
    let once = args.iter().any(|a| a == "--once");
    let seconds = args
        .iter()
        .position(|a| a == "--seconds")
        .and_then(|i| args.get(i + 1))
        .and_then(|v| v.parse::<u64>().ok());

    let recognizer = speech::GoogleRecognizer::new()?;
    let (phrase_tx, phrase_rx) = std::sync::mpsc::channel::<Vec<f32>>();
    let _stream = match audio::start_capture(phrase_tx) {
        Ok(stream) => stream,
        Err(e) => {
            log_msg(&format!("capture failed: {e}"));
            return Ok(());
        }
    };
    let language = speech::lang_code(&cfg.language);
    log_msg(&format!(
        "listening on default microphone (language={language}) - speak now"
    ));
    let deadline = seconds.map(|s| Instant::now() + Duration::from_secs(s));

    loop {
        let phrase = match deadline {
            Some(dl) => {
                let remaining = dl.saturating_duration_since(Instant::now());
                if remaining.is_zero() {
                    break;
                }
                match phrase_rx.recv_timeout(remaining) {
                    Ok(p) => p,
                    Err(_) => break,
                }
            }
            None => match phrase_rx.recv() {
                Ok(p) => p,
                Err(_) => break,
            },
        };
        let t0 = Instant::now();
        match recognizer.recognize(&phrase, &cfg.language) {
            Ok(text) => {
                log_msg(&format!(
                    "google in {:.2}s ({} samples): {:?}",
                    t0.elapsed().as_secs_f32(),
                    phrase.len(),
                    text
                ));
                if once && !text.is_empty() {
                    break;
                }
            }
            Err(e) => log_msg(&format!("google error: {e}")),
        }
    }

    log_msg("shutting down (phase 2)");
    Ok(())
}
