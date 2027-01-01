//! Microphone capture with cpal (16 kHz mono) and energy VAD phrase endpointing.

use anyhow::{anyhow, Result};
use cpal::traits::{DeviceTrait, HostTrait, StreamTrait};
use cpal::{
    FromSample, Sample, SampleFormat, SampleRate, SizedSample, Stream, StreamConfig,
};
use std::collections::VecDeque;
use std::sync::mpsc::Sender;

pub const SAMPLE_RATE: u32 = 16000;
pub const BLOCK: usize = 512; // 32 ms at 16 kHz

// Same VAD thresholds as the Python app.
const PRE_ROLL_SECS: f32 = 0.3;
const SILENCE_SECS: f32 = 0.8;
const MAX_PHRASE_SECS: f32 = 20.0;
const MIN_SPEECH_SECS: f32 = 0.25;
const NOISE_INIT: f32 = 0.003;

/// Energy-based VAD that groups speech into phrases.
pub struct Vad {
    block_dur: f32,
    pre_roll_max: usize,
    pre_roll: VecDeque<Vec<f32>>,
    pending: Vec<f32>,
    buf: Vec<f32>,
    speaking: bool,
    silence_blocks: usize,
    speech_blocks: usize,
    noise: f32,
}

impl Default for Vad {
    fn default() -> Self {
        Self::new()
    }
}

impl Vad {
    pub fn new() -> Self {
        let block_dur = BLOCK as f32 / SAMPLE_RATE as f32;
        let pre_roll_max = ((PRE_ROLL_SECS / block_dur) as usize + 1).max(2);
        Self {
            block_dur,
            pre_roll_max,
            pre_roll: VecDeque::with_capacity(pre_roll_max),
            pending: Vec::new(),
            buf: Vec::new(),
            speaking: false,
            silence_blocks: 0,
            speech_blocks: 0,
            noise: NOISE_INIT,
        }
    }

    /// Feed 16 kHz mono samples. Finished phrases are appended to `phrases`.
    pub fn push(&mut self, samples: &[f32], phrases: &mut Vec<Vec<f32>>) {
        if samples.is_empty() {
            return;
        }
        self.pending.extend_from_slice(samples);
        while self.pending.len() >= BLOCK {
            let rest = self.pending.split_off(BLOCK);
            let block = std::mem::replace(&mut self.pending, rest);
            self.process_block(block, phrases);
        }
    }

    fn process_block(&mut self, block: Vec<f32>, phrases: &mut Vec<Vec<f32>>) {
        let rms = (block.iter().map(|x| x * x).sum::<f32>() / block.len() as f32).sqrt();
        let threshold = 0.006f32.max(self.noise * 2.5 + 0.002);

        if !self.speaking {
            if rms > threshold {
                self.speaking = true;
                self.buf.clear();
                for b in self.pre_roll.drain(..) {
                    self.buf.extend_from_slice(&b);
                }
                self.buf.extend_from_slice(&block);
                self.silence_blocks = 0;
                self.speech_blocks = 1;
            } else {
                if self.pre_roll.len() == self.pre_roll_max {
                    self.pre_roll.pop_front();
                }
                self.pre_roll.push_back(block);
                self.noise = self.noise * 0.96 + rms * 0.04;
            }
            return;
        }

        self.buf.extend_from_slice(&block);
        if rms > threshold {
            self.speech_blocks += 1;
            self.silence_blocks = 0;
        } else {
            self.silence_blocks += 1;
        }

        let duration = self.buf.len() as f32 / SAMPLE_RATE as f32;
        if (self.silence_blocks as f32) * self.block_dur >= SILENCE_SECS
            || duration >= MAX_PHRASE_SECS
        {
            if (self.speech_blocks as f32) * self.block_dur >= MIN_SPEECH_SECS {
                phrases.push(std::mem::take(&mut self.buf));
            }
            self.reset_phrase();
        }
    }

    fn reset_phrase(&mut self) {
        self.buf.clear();
        self.speaking = false;
        self.silence_blocks = 0;
        self.speech_blocks = 0;
        self.pre_roll.clear();
    }

    /// Flush a phrase that is still open (used when listening stops).
    #[allow(dead_code)]
    pub fn flush(&mut self, phrases: &mut Vec<Vec<f32>>) {
        if self.speaking && (self.speech_blocks as f32) * self.block_dur >= 0.2 {
            phrases.push(std::mem::take(&mut self.buf));
        }
        self.pending.clear();
        self.reset_phrase();
    }
}

/// Streaming linear resampler: interleaved input at any rate to 16 kHz mono.
pub struct Resampler {
    in_rate: u32,
    channels: usize,
    ratio: f64,
    next_pos: f64,
    buffer: Vec<f32>,
}

impl Resampler {
    pub fn new(in_rate: u32, channels: usize) -> Self {
        Self {
            in_rate,
            channels: channels.max(1),
            ratio: in_rate as f64 / SAMPLE_RATE as f64,
            next_pos: 0.0,
            buffer: Vec::new(),
        }
    }

    pub fn process<T: SizedSample>(&mut self, input: &[T], out: &mut Vec<f32>)
    where
        f32: FromSample<T>,
    {
        let channels = self.channels;
        if self.in_rate == SAMPLE_RATE {
            for frame in input.chunks_exact(channels) {
                out.push(f32::from_sample(frame[0]));
            }
            return;
        }
        self.buffer.reserve(input.len() / channels);
        for frame in input.chunks_exact(channels) {
            self.buffer.push(f32::from_sample(frame[0]));
        }
        while self.next_pos + 1.0 < self.buffer.len() as f64 {
            let i = self.next_pos as usize;
            let frac = (self.next_pos - i as f64) as f32;
            out.push(self.buffer[i] * (1.0 - frac) + self.buffer[i + 1] * frac);
            self.next_pos += self.ratio;
        }
        let drop_n = self.next_pos.floor() as usize;
        if drop_n > 0 {
            self.buffer.drain(..drop_n);
            self.next_pos -= drop_n as f64;
        }
    }
}

fn select_config(device: &cpal::Device) -> Result<(StreamConfig, SampleFormat)> {
    // Prefer a real 16 kHz mono config when the device offers one.
    if let Ok(ranges) = device.supported_input_configs() {
        for range in ranges {
            if range.channels() == 1
                && range.min_sample_rate().0 <= SAMPLE_RATE
                && range.max_sample_rate().0 >= SAMPLE_RATE
            {
                if let Some(cfg) = range.try_with_sample_rate(SampleRate(SAMPLE_RATE)) {
                    return Ok((cfg.config(), cfg.sample_format()));
                }
            }
        }
    }
    // Otherwise use the device default and convert in the callback.
    let default = device.default_input_config()?;
    Ok((default.config(), default.sample_format()))
}

fn build_stream<T>(
    device: &cpal::Device,
    config: &StreamConfig,
    tx: Sender<Vec<f32>>,
) -> Result<Stream>
where
    T: SizedSample,
    f32: FromSample<T>,
{
    let mut resampler = Resampler::new(config.sample_rate.0, config.channels as usize);
    let mut vad = Vad::new();
    let mut mono_out = Vec::new();
    let mut phrases_out = Vec::new();
    let stream = device.build_input_stream(
        config,
        move |data: &[T], _: &cpal::InputCallbackInfo| {
            mono_out.clear();
            resampler.process(data, &mut mono_out);
            phrases_out.clear();
            vad.push(&mono_out, &mut phrases_out);
            for phrase in phrases_out.drain(..) {
                let _ = tx.send(phrase);
            }
        },
        |err| crate::log_msg(&format!("audio stream error: {err}")),
        None,
    )?;
    stream.play()?;
    Ok(stream)
}

/// Start the default microphone. Finished 16 kHz mono phrases are sent on `tx`.
pub fn start_capture(tx: Sender<Vec<f32>>) -> Result<Stream> {
    let host = cpal::default_host();
    let device = host
        .default_input_device()
        .ok_or_else(|| anyhow!("no input device"))?;
    let name = device.name().unwrap_or_else(|_| "input".to_string());
    let (config, format) = select_config(&device)?;
    let in_rate = config.sample_rate.0;
    let channels = config.channels;

    let stream = match format {
        SampleFormat::F32 => build_stream::<f32>(&device, &config, tx)?,
        SampleFormat::I16 => build_stream::<i16>(&device, &config, tx)?,
        SampleFormat::U16 => build_stream::<u16>(&device, &config, tx)?,
        SampleFormat::I32 => build_stream::<i32>(&device, &config, tx)?,
        other => return Err(anyhow!("unsupported sample format: {other:?}")),
    };
    crate::log_msg(&format!(
        "capture started: {name} ({in_rate} Hz, {channels} ch, {format:?})"
    ));
    Ok(stream)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn tone(secs: f32, amp: f32) -> Vec<f32> {
        let n = (SAMPLE_RATE as f32 * secs) as usize;
        (0..n)
            .map(|i| {
                let t = i as f32 / SAMPLE_RATE as f32;
                amp * (2.0 * std::f32::consts::PI * 220.0 * t).sin()
            })
            .collect()
    }

    #[test]
    fn vad_splits_phrases_on_silence() {
        let mut audio = Vec::new();
        audio.extend(tone(0.4, 0.0));
        audio.extend(tone(0.5, 0.1));
        audio.extend(tone(1.0, 0.0));
        audio.extend(tone(0.4, 0.1));
        audio.extend(tone(1.0, 0.0));

        let mut vad = Vad::new();
        let mut phrases = Vec::new();
        // Push in odd-sized chunks to exercise re-blocking.
        for chunk in audio.chunks(160) {
            vad.push(chunk, &mut phrases);
        }
        vad.flush(&mut phrases);
        assert_eq!(phrases.len(), 2, "samples: {:?}", phrases.iter().map(|p| p.len()).collect::<Vec<_>>());
        for p in &phrases {
            let secs = p.len() as f32 / SAMPLE_RATE as f32;
            assert!(secs > 1.0 && secs < 2.0, "phrase length {secs}");
        }
    }

    #[test]
    fn vad_ignores_short_blip() {
        let mut audio = Vec::new();
        audio.extend(tone(0.1, 0.0));
        audio.extend(tone(0.08, 0.1));
        audio.extend(tone(1.0, 0.0));

        let mut vad = Vad::new();
        let mut phrases = Vec::new();
        vad.push(&audio, &mut phrases);
        assert!(phrases.is_empty(), "got {} phrase(s)", phrases.len());
    }

    #[test]
    fn resampler_converts_48k_to_16k() {
        let mut r = Resampler::new(48000, 1);
        let mut out = Vec::new();
        let input: Vec<f32> = (0..4800).map(|i| (i % 3) as f32).collect();
        for chunk in input.chunks(480) {
            r.process(chunk, &mut out);
        }
        assert!((out.len() as i32 - 1600).abs() <= 2, "len {}", out.len());
        assert!((out[0] - 0.0).abs() < 1e-6);
        assert!((out[1] - 0.0).abs() < 1e-6);
        assert!((out[2] - 0.0).abs() < 1e-6);
    }

    #[test]
    fn resampler_passthrough_at_16k() {
        let mut r = Resampler::new(16000, 1);
        let mut out = Vec::new();
        let input: Vec<f32> = (0..100).map(|i| i as f32).collect();
        r.process(&input, &mut out);
        assert_eq!(out, input);
    }
}
