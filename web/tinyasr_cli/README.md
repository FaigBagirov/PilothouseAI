# tinyasr-cli (optional)

Small command-line program around the TinyASR library (Apache 2.0, https://github.com/dkaraush/tinyasr), run by the web server
as a separate process: `tinyasr-cli <model.tzf> <silero_vad.onnx> <language> <audio.f32> [threads]` -> one JSON line.
Nothing here is needed to run the page: without it the speech engine list has only the cloud engine.

## Build

1. Install Rust (rustup, https://rustup.rs) for your platform.
2. `python fetch.py` downloads the library sources of a pinned commit and the models into `tinyasr-src/` and `models/` next to
   this file, and checks them against `sources.sha256` / `models.sha256`.
3. `cargo build --release --locked --offline` (the build takes more than 10 minutes on a slow machine).
4. Copy `target/release/tinyasr-cli` (`tinyasr-cli.exe` on Windows) into the models folder and run `python fetch.py` again (it rewrites `SHA256SUMS.txt`).

## Switch it on

Set the environment variables (or the `[stt]` keys of `config.toml`): `STT_TINYASR_EXE` = full path of the program,
`STT_TINYASR_MODELS` = folder with `en-ru-uk.tzf`, `tr-az.tzf` and `silero_vad.onnx`, `STT_LOCAL_PYTHON` = a Python with PyAV
(`pip install av`) that converts the recording. There is no built-in default path.

The library picks its SIMD kernels at run time; no `target-cpu` flag is set, so the program runs on a baseline x86-64 CPU.

## Third-party code

No dependencies and no build script. A search of the sources found no network or process use; file access is reading the
model files given by the caller; environment variables only select a computation kernel (`TINYASR_KERNEL`, `TINYASR_INT8`,
`TINYASR_X86`, `INT8_DOT`).
