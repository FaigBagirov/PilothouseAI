# Speech recognition engines: comparison

**Result:** TinyASR on a 4-core desktop CPU makes errors in 4.9 % of the words (its authors publish 5.1 %). That is slightly worse than both
Whisper models in the cloud, but on these 50 recordings the difference is not proven (the intervals overlap). There is no pass / fail
threshold: which engine to use is the operator's choice.

What this project offers: the **cloud** engine (the models of `[models] transcribe` and `transcribe_fallback`) always, and **TinyASR** only when
the `[stt]` keys of `config.toml` are set (see `web/tinyasr_cli/README.md`). With `[stt]` set, TinyASR is also an automatic step: it answers last when the whole cloud path
failed, and first when the gateway does not answer at all. It recognises Russian, English and Azerbaijani; "auto" is treated as Russian (there is no language detector).
The cloud path writes nothing to disk. TinyASR writes the recording and a converted copy to `[stt] local_tmp` (a private folder in the system temp directory when empty) and deletes both after recognition. Other cloud models (for example Whisper large v3) are not listed:
the server cannot know that your gateway has them. Set `[models] transcribe` to the model you want.

## Table (measured, Russian speech)

| engine | where it runs | word errors (WER) | 95 % interval | letter errors (CER) | seconds per recording, usual | seconds, worst case | memory |
|---|---|---|---|---|---|---|---|
| Whisper large v3 | cloud (Groq) | 3.0 % | 1.7-4.6 | 0.9 % | 2.3 | 9.9 | none on this computer |
| Whisper large v3 turbo (default model) | cloud (Groq) | 4.0 % | 2.4-5.8 | 0.9 % | 2.2 | 17.0 | none on this computer |
| TinyASR en-ru-uk | this computer, 2 threads | 4.9 % | 3.1-6.9 | 1.2 % | 2.3 | 5.0 | 115 MB per recognition |

Smaller is better. **WER** is the share of words with an error. The **95 % interval** is the range the error stays in for another sample of
recordings of the same size; the two Whisper intervals overlap, so this sample does not prove a difference between them.

**Where the TinyASR time goes:** the usual 2.3 s is audio conversion (about 1.2 s) plus recognition (1.1 s; 3.6 s in the worst case). The program
recognised 557 s of audio in 72 s (7.7 times faster than speech). A 2-minute recording through the page took 12 s.

## Whole-chain check (test server, real webm files)

| recording | TinyASR | Whisper turbo |
|---|---|---|
| speech: a short phrase and a 2-minute recording | text | text |
| 3 s of silence | empty | empty |
| 3 s of noise | empty | **invented text** |
| a 0.3 s fragment | empty | **invented text** |
| an empty or damaged file | clear error, server alive | clear error, server alive |

Invented text on noise is the existing behaviour of the cloud engine; the silence guard in `server.py` removes only the known stock phrases.

## Measurement conditions

- **CPU:** a 4-core desktop x86-64 processor released in 2014 (no hyper-threading); TinyASR with 2 threads, no other tests running. Whisper times were taken on a loaded computer (mostly network).
- **Recordings:** 50 Russian sentences from the public FLEURS set (test part, the first 50 different sentences). No private voice was used.
- **Scoring:** both sides are lower-cased, "yo" becomes "ye", punctuation is removed; numbers are not rewritten.
- **Interval:** repeated random samples of the same 50 recordings (bootstrap, Bisani and Ney, ICASSP 2004), 10 000 repeats.
- **Whisper:** through the project's gateway, language "ru" and the same Russian hint as the page; a 4 s pause between requests. The time includes the network.
- **Russian speech with English words:** no public set of such recordings was found, so this is not checked.
- **Published TinyASR value for Russian FLEURS:** WER 5.1 % (the model authors, on the whole set).

## Build of TinyASR

Library: github.com/dkaraush/tinyasr, commit `c2e03f26`, Apache 2.0. Models: Hugging Face TelegramMessenger/TinyASR, revision `0b8ad96c`.
Compiler: rustc 1.101, opt-level 3, no LTO, 16 codegen units. Details: `web/tinyasr_cli/README.md`.
