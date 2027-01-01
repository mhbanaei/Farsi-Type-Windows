//! FLAC encoding and Google Web Speech recognition.

use anyhow::{anyhow, Result};
use flacenc::component::BitRepr;
use flacenc::error::Verify;
use std::time::Duration;

use crate::audio::SAMPLE_RATE;

pub const GOOGLE_ENDPOINT: &str = "https://www.google.com/speech-api/v2/recognize";

/// Optional speech key, read from the environment at runtime.
/// No credential is stored in the repository.
fn google_key() -> Result<String> {
    match std::env::var("PD_GOOGLE_API_KEY") {
        Ok(value) if !value.trim().is_empty() => Ok(value.trim().to_string()),
        _ => Err(anyhow!("PD_GOOGLE_API_KEY is not set")),
    }
}

/// Collapse whitespace and normalize Arabic yeh/kaf to Persian forms.
pub fn clean_text(text: &str) -> String {
    text.split_whitespace()
        .collect::<Vec<_>>()
        .join(" ")
        .chars()
        .map(|c| match c {
            '\u{064A}' => '\u{06CC}', // Arabic yeh -> Persian yeh
            '\u{0643}' => '\u{06A9}', // Arabic kaf -> Persian kaf
            other => other,
        })
        .collect()
}

/// Map the app language code to a Google language code.
pub fn lang_code(language: &str) -> &'static str {
    match language {
        "en" | "en-US" => "en-US",
        _ => "fa-IR",
    }
}

/// Encode 16 kHz mono float samples as 16-bit FLAC bytes.
pub fn encode_flac(audio: &[f32]) -> Result<Vec<u8>> {
    let samples: Vec<i32> = audio
        .iter()
        .map(|&x| (x * 32768.0).clamp(-32768.0, 32767.0).round() as i32)
        .collect();
    let mut config = flacenc::config::Encoder::default();
    config.multithread = false; // Short phrases: one thread is enough.
    let config = config
        .into_verified()
        .map_err(|(_, e)| anyhow!("flac config error: {e:?}"))?;
    let source =
        flacenc::source::MemSource::from_samples(&samples, 1, 16, SAMPLE_RATE as usize);
    let stream = flacenc::encode_with_fixed_block_size(&config, source, config.block_size)
        .map_err(|e| anyhow!("flac encode failed: {e:?}"))?;
    let mut sink = flacenc::bitsink::ByteSink::new();
    stream
        .write(&mut sink)
        .map_err(|e| anyhow!("flac write failed: {e:?}"))?;
    Ok(sink.as_slice().to_vec())
}

fn parse_google_response(raw: &str) -> String {
    let mut parts: Vec<String> = Vec::new();
    for line in raw.lines() {
        let line = line.trim();
        if line.is_empty() {
            continue;
        }
        let Ok(obj) = serde_json::from_str::<serde_json::Value>(line) else {
            continue;
        };
        let Some(results) = obj.get("result").and_then(|v| v.as_array()) else {
            continue;
        };
        for res in results {
            let Some(t) = res
                .get("alternative")
                .and_then(|a| a.as_array())
                .and_then(|a| a.first())
                .and_then(|a| a.get("transcript"))
                .and_then(|t| t.as_str())
            else {
                continue;
            };
            let t = clean_text(t);
            if !t.is_empty() && parts.last().map_or(true, |p| p != &t) {
                parts.push(t);
            }
        }
    }
    clean_text(&parts.join(" "))
}

pub struct GoogleRecognizer {
    client: reqwest::blocking::Client,
}

impl GoogleRecognizer {
    pub fn new() -> Result<Self> {
        let client = reqwest::blocking::Client::builder()
            .timeout(Duration::from_secs(20))
            .build()?;
        Ok(Self { client })
    }

    /// Recognize 16 kHz mono audio. Returns an empty string when nothing was recognized.
    pub fn recognize(&self, audio: &[f32], language: &str) -> Result<String> {
        if audio.len() < (0.2 * SAMPLE_RATE as f32) as usize {
            return Ok(String::new());
        }
        let flac = encode_flac(audio)?;
        self.recognize_flac(&flac, language)
    }

    pub fn recognize_flac(&self, flac: &[u8], language: &str) -> Result<String> {
        let key = google_key()?;
        let url = format!(
            "{}?client=chromium&lang={}&key={}&pFilter=0",
            GOOGLE_ENDPOINT,
            lang_code(language),
            key
        );
        let resp = self
            .client
            .post(&url)
            .header("Content-Type", "audio/x-flac; rate=16000")
            .header("User-Agent", "Mozilla/5.0")
            .body(flac.to_vec())
            .send()?;
        let status = resp.status();
        let raw = resp.text()?;
        if !status.is_success() {
            return Err(anyhow!("Google HTTP {status}"));
        }
        Ok(parse_google_response(&raw))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::path::Path;

    #[test]
    fn clean_text_normalizes_arabic_and_spaces() {
        assert_eq!(clean_text("  سلام   دنيا  "), "سلام دنیا");
        assert_eq!(clean_text("كتاب"), "کتاب");
    }

    #[test]
    fn language_codes() {
        assert_eq!(lang_code("fa"), "fa-IR");
        assert_eq!(lang_code("en"), "en-US");
        assert_eq!(lang_code("unknown"), "fa-IR");
    }

    #[test]
    fn parses_ndjson_response() {
        let raw = "{}\n{\"result\":[{\"alternative\":[{\"transcript\":\"hello world\"}]}]}\n";
        assert_eq!(parse_google_response(raw), "hello world");
        let raw = "{\"result\":[{\"alternative\":[{\"transcript\":\"سلام\"}]}]}\n\
                   {\"result\":[{\"alternative\":[{\"transcript\":\"سلام\"}]}]}\n";
        assert_eq!(parse_google_response(raw), "سلام");
    }

    #[test]
    fn flac_encoding_has_header_and_audio() {
        let audio: Vec<f32> = (0..16000)
            .map(|i| 0.1 * (2.0 * std::f32::consts::PI * 220.0 * i as f32 / 16000.0).sin())
            .collect();
        let flac = encode_flac(&audio).unwrap();
        assert!(flac.starts_with(b"fLaC"), "bad header: {:?}", &flac[..4.min(flac.len())]);
        assert!(flac.len() > 1000, "too small: {}", flac.len());
    }

    #[cfg(test)]
    fn read_wav_mono16(path: &Path) -> Result<Vec<f32>> {
        let data = std::fs::read(path)?;
        anyhow::ensure!(
            data.len() > 12 && &data[0..4] == b"RIFF" && &data[8..12] == b"WAVE",
            "not a WAV file"
        );
        let mut pos = 12;
        let mut channels = 1usize;
        let mut rate = 16000u32;
        let mut bits = 16u16;
        let mut format = 1u16;
        let mut samples = Vec::new();
        while pos + 8 <= data.len() {
            let id = &data[pos..pos + 4];
            let size = u32::from_le_bytes([
                data[pos + 4],
                data[pos + 5],
                data[pos + 6],
                data[pos + 7],
            ]) as usize;
            let body = &data[pos + 8..(pos + 8 + size).min(data.len())];
            match id {
                b"fmt " => {
                    format = u16::from_le_bytes([body[0], body[1]]);
                    channels = u16::from_le_bytes([body[2], body[3]]) as usize;
                    rate = u32::from_le_bytes([body[4], body[5], body[6], body[7]]);
                    bits = u16::from_le_bytes([body[14], body[15]]);
                }
                b"data" => {
                    anyhow::ensure!(
                        format == 1 && bits == 16 && channels >= 1,
                        "test WAV must be PCM16"
                    );
                    for frame in body.chunks_exact(2 * channels) {
                        let s = i16::from_le_bytes([frame[0], frame[1]]);
                        samples.push(s as f32 / 32768.0);
                    }
                }
                _ => {}
            }
            pos += 8 + size + (size & 1);
        }
        anyhow::ensure!(rate == SAMPLE_RATE, "test WAV must be 16 kHz, got {rate}");
        Ok(samples)
    }

    #[test]
    #[ignore]
    fn google_recognizes_real_speech() {
        let path = std::env::var("PD_TEST_WAV").expect("set PD_TEST_WAV to a 16 kHz mono WAV");
        let audio = read_wav_mono16(Path::new(&path)).unwrap();
        assert!(!audio.is_empty());

        // Run the same VAD as the live capture path (plus trailing silence
        // so the phrase ends at the file boundary).
        let mut vad = crate::audio::Vad::new();
        let mut phrases = Vec::new();
        for chunk in audio.chunks(512) {
            vad.push(chunk, &mut phrases);
        }
        let silence = vec![0.0f32; SAMPLE_RATE as usize * 2];
        vad.push(&silence, &mut phrases);
        vad.flush(&mut phrases);
        assert!(!phrases.is_empty(), "expected at least one phrase");

        let recognizer = GoogleRecognizer::new().unwrap();
        let mut texts = Vec::new();
        for phrase in &phrases {
            let flac = encode_flac(phrase).unwrap();
            assert!(flac.starts_with(b"fLaC"));
            texts.push(recognizer.recognize_flac(&flac, "en").unwrap());
        }
        let text = texts.join(" ");
        println!("phrases: {}, recognized: {text}", phrases.len());
        assert!(!text.is_empty(), "empty transcript");
        assert!(
            text.to_lowercase().contains("hello"),
            "unexpected transcript: {text}"
        );
    }
}
