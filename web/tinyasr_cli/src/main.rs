//! tinyasr-cli <model.tzf> <silero_vad.onnx> <language> <audio.f32> [threads]
//!
//! audio.f32: raw mono 16 kHz 32-bit float little-endian samples in [-1, 1].
//! Prints one JSON line: {"text":...,"audio_seconds":...,"run_seconds":...}. Errors go to stderr, exit code 1.

use std::time::Instant;

fn json_string(s: &str) -> String {
    let mut out = String::from("\"");
    for c in s.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            c if (c as u32) < 0x20 => out.push_str(&format!("\\u{:04x}", c as u32)),
            c => out.push(c),
        }
    }
    out.push('"');
    out
}

fn run() -> Result<String, String> {
    let args: Vec<String> = std::env::args().skip(1).collect();
    if args.len() < 4 {
        return Err("usage: tinyasr-cli <model.tzf> <silero_vad.onnx> <language> <audio.f32> [threads]".into());
    }
    let threads: usize = match args.get(4) {
        Some(t) => t.parse().map_err(|_| "threads: not a number")?,
        None => 1,
    };
    let start = Instant::now();
    let bytes = std::fs::read(&args[3]).map_err(|e| format!("audio: {e}"))?;
    if bytes.len() % 4 != 0 {
        return Err("audio: length is not a multiple of 4 bytes".into());
    }
    let pcm: Vec<f32> = bytes.chunks_exact(4).map(|b| f32::from_le_bytes([b[0], b[1], b[2], b[3]])).collect();
    // whole files in one read each: the library's load_file reads tensor by tensor, which took over 90 s from a busy hard disk
    let asr = std::fs::read(&args[0]).map_err(|e| format!("model: {e}"))?;
    let vad = std::fs::read(&args[1]).map_err(|e| format!("vad: {e}"))?;
    let mut models = tinyasr::Models::load(tinyasr::Files { asr: &asr, vad: &vad }).map_err(String::from)?;
    drop(asr);
    models.set_threads(threads);
    let mut t = tinyasr::Transcription::new(&models, &args[2], tinyasr::DEFAULT_BEAM)?;
    let mut text = String::new();
    // fed in one-second pieces so the library's sliding window keeps memory flat on long recordings
    for piece in pcm.chunks(tinyasr::SAMPLE_RATE as usize) {
        t.push(piece);
        for words in t.by_ref() {
            append(&mut text, words);
        }
    }
    t.finish();
    for words in t.by_ref() {
        append(&mut text, words);
    }
    Ok(format!(
        "{{\"text\":{},\"audio_seconds\":{:.3},\"run_seconds\":{:.3}}}",
        json_string(text.trim()),
        pcm.len() as f64 / tinyasr::SAMPLE_RATE as f64,
        start.elapsed().as_secs_f64()
    ))
}

fn append(text: &mut String, words: Vec<tinyasr::Word>) {
    for w in words {
        if !w.join && !text.is_empty() {
            text.push(' ');
        }
        text.push_str(&w.text);
    }
}

fn main() {
    match run() {
        Ok(line) => println!("{line}"),
        Err(e) => {
            eprintln!("{e}");
            std::process::exit(1);
        }
    }
}
