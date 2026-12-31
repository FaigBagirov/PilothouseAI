# Third-party notices

PilothouseAI itself is under the PolyForm Noncommercial License 1.0.0 (see `LICENSE`). The files below are third-party code and keep their own licences.

## Mermaid 11.17.2 (`web/ui/mermaid.min.js`)

Draws the diagrams of ` ```mermaid ` code blocks in the chat pages and the Markdown viewer. The file is the unmodified minified browser bundle of the
`mermaid` npm package, served from this server (no request to a CDN). Home page: <https://mermaid.js.org/>. Licence: MIT.

```
MIT License

Copyright (c) 2014 - 2022 Knut Sveidqvist

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

The bundle contains other libraries, each with its licence notice kept inside the file (`@license` and copyright comments): among them
DOMPurify (Apache License 2.0 or Mozilla Public License 2.0, Cure53 and contributors), and parts under the MIT and ISC licences (for example d3,
dagre, khroma, lodash, KaTeX). Do not strip those comments if you minify or repack the file.

## TinyASR (optional, not bundled)

`web/tinyasr_cli/` holds only the build files of a small command-line program around the TinyASR library (Apache License 2.0,
https://github.com/dkaraush/tinyasr) and its models (Hugging Face, TelegramMessenger/TinyASR). `fetch.py` downloads them on request and checks
their SHA-256; nothing of the library or the models is part of this repository. The TinyASR models are published under the Apache License 2.0.
The models folder also holds `silero_vad.onnx`, the Silero VAD voice-activity model (Silero Team, <https://github.com/snakers4/silero-vad>, MIT licence), which
TinyASR needs; it is downloaded the same way and is not part of this repository.

## Silero text-to-speech model (optional, not bundled)

`tts/silero_server.py` is the project's own code. It downloads the Russian speech model `v5_5_ru.pt` on first start (from
`https://models.silero.ai/models/tts/ru/`, unless you set another address) and uses it unchanged; the model file is not part of this repository.

* Author: Silero Team. Source: Silero Models, <https://github.com/snakers4/silero-models>.
* Licence: the Silero Models repository labels its models CC BY-NC 4.0 in its README ("All of the models are published under the main repo license (i.e. CC-NC-BY)"), but the licence text in its `LICENSE` file is
  Creative Commons Attribution-NonCommercial-ShareAlike 4.0 International (CC BY-NC-SA 4.0), <https://creativecommons.org/licenses/by-nc-sa/4.0/>. Both are non-commercial;
  treat the stricter one (CC BY-NC-SA 4.0) as the terms. Non-commercial use only, with attribution; the model is used unchanged here. No endorsement by the licensor is implied.
* The licence of the model is separate from the licence of PilothouseAI (PolyForm Noncommercial 1.0.0).
