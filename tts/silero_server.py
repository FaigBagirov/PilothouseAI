"""Optional local text to speech for PilothouseAI: Silero (Russian, v5.5) behind an OpenAI-compatible endpoint.

    POST /v1/audio/speech   {"input": "...", "voice": "baya", "speed": 1.0}  ->  audio/mpeg
    GET  /v1/voices         ->  {"voices": [...], "models": [...]}
    GET  /health            ->  {"status": "ok", "device": "cpu"|"cuda", ...}

Listens on 127.0.0.1 only. Started by `python run.py start` when [tts] enabled = true (see config.example.toml).

Settings (environment variables, set by run.py from [tts]):
    SILERO_PORT        default 8002
    SILERO_DEVICE      auto (default: CUDA if torch sees a GPU, else CPU) | cpu | cuda
    SILERO_MODEL_DIR   where v5_5_ru.pt lives (downloaded on first start when missing); default ./models
    SILERO_MODEL_URL   override the download address

    python silero_server.py --download     only fetch the model and exit
    python silero_server.py --selftest     synthesize one sentence to selftest.mp3 and exit

The Silero models are published under CC BY-NC 4.0 (non-commercial use); see https://github.com/snakers4/silero-models .
Needs: torch, lameenc (see requirements-tts.txt). Only the Russian model is bundled; the web page's text normaliser targets Russian too.
"""
import io
import json
import os
import re
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
MODEL_NAME = "v5_5_ru.pt"
MODEL_URL = os.environ.get("SILERO_MODEL_URL") or "https://models.silero.ai/models/tts/ru/" + MODEL_NAME
MODEL_DIR = os.environ.get("SILERO_MODEL_DIR") or os.path.join(HERE, "models")
MODEL_PATH = os.path.join(MODEL_DIR, MODEL_NAME)
MODEL_MIN_BYTES = 100 * 1024 * 1024
PORT = int(os.environ.get("SILERO_PORT", "8002"))
SAMPLE_RATE = 24000
VOICES = ["aidar", "baya", "eugene", "kseniya", "xenia"]       # aidar / eugene male, the others female
DEFAULT_VOICE = "baya"
MAX_CHUNK = 800
LOCK = threading.Lock()                                          # one synthesis chunk at a time


def download_model():
    if os.path.isfile(MODEL_PATH) and os.path.getsize(MODEL_PATH) >= MODEL_MIN_BYTES:
        return
    os.makedirs(MODEL_DIR, exist_ok=True)
    tmp = MODEL_PATH + ".part"
    print("downloading %s -> %s (about 140 MB) ..." % (MODEL_URL, MODEL_PATH), flush=True)
    with urllib.request.urlopen(MODEL_URL, timeout=60) as r, open(tmp, "wb") as f:
        done = 0
        while True:
            b = r.read(1 << 20)
            if not b:
                break
            f.write(b)
            done += len(b)
    if done < MODEL_MIN_BYTES:
        os.remove(tmp)
        raise RuntimeError("model download is incomplete (%d bytes)" % done)
    os.replace(tmp, MODEL_PATH)
    print("model downloaded (%d MB)" % (done // 2 ** 20), flush=True)


def clean(text):
    text = re.sub(r"```.*?```", " ", text, flags=re.S)             # code blocks
    text = re.sub(r"<[^>]+>", " ", text)                              # html tags
    text = re.sub(r"https?://\S+", " ", text)
    text = text.replace("*", " ").replace("_", " ").replace("~", " ").replace("#", " ")
    text = re.sub(r"[«»“”„\"]", "", text)
    text = re.sub(r"[–—]", ", ", text)
    return re.sub(r"\s+", " ", text).strip()


def chunks(text):
    buf = ""
    for s in re.split(r"(?<=[.!?…])\s+", text):
        while len(s) > MAX_CHUNK:                                    # a very long sentence: cut at a comma or space
            cut = max(s.rfind(",", 0, MAX_CHUNK), s.rfind(" ", 0, MAX_CHUNK))
            cut = cut if cut > 0 else MAX_CHUNK
            yield s[:cut + 1]
            s = s[cut + 1:]
        if len(buf) + len(s) + 1 > MAX_CHUNK and buf:
            yield buf
            buf = ""
        buf = (buf + " " + s).strip()
    if buf:
        yield buf


def rate_for(speed):
    if speed <= 0.7:
        return "x-slow"
    if speed <= 0.9:
        return "slow"
    if speed < 1.15:
        return None
    if speed < 1.4:
        return "fast"
    return "x-fast"


class Engine:
    def __init__(self):
        import torch                                                 # imported here so --download works without torch
        self.torch = torch
        want = (os.environ.get("SILERO_DEVICE") or "auto").strip().lower()
        use_cuda = want == "cuda" or (want == "auto" and torch.cuda.is_available())
        if use_cuda and not torch.cuda.is_available():
            print("SILERO_DEVICE=cuda but torch has no CUDA: using the CPU", flush=True)
            use_cuda = False
        self.device = "cuda" if use_cuda else "cpu"
        torch.set_num_threads(max(1, min(4, os.cpu_count() or 1)))
        t0 = time.time()
        print("loading %s on %s ..." % (MODEL_PATH, self.device), flush=True)
        try:
            self.model = self._load(self.device)
        except Exception as e:
            if self.device == "cpu":
                raise
            print("cuda load failed (%r): using the CPU" % (e,), flush=True)
            self.device = "cpu"
            self.model = self._load("cpu")
        with torch.inference_mode():
            self.model.apply_tts(text="Прогрев модели.", speaker=DEFAULT_VOICE, sample_rate=SAMPLE_RATE)   # the first call is slow
        print("ready in %.1fs; torch %s, device %s" % (time.time() - t0, torch.__version__, self.device), flush=True)

    def _load(self, device):
        m = self.torch.package.PackageImporter(MODEL_PATH).load_pickle("tts_models", "model")
        m.to(self.torch.device(device))
        return m

    def synthesize(self, text, voice, speed):
        torch = self.torch
        voice = voice if voice in VOICES else DEFAULT_VOICE
        rate = rate_for(float(speed or 1))
        silence = torch.zeros(int(SAMPLE_RATE * 0.25))
        pieces = []
        for part in chunks(clean(text)):
            if not re.search(r"[А-Яа-яЁё0-9A-Za-z]", part):
                continue
            with LOCK:
                try:
                    with torch.inference_mode():
                        if rate:
                            audio = self.model.apply_tts(ssml_text='<speak><prosody rate="%s">%s</prosody></speak>' % (rate, part),
                                                         speaker=voice, sample_rate=SAMPLE_RATE)
                        else:
                            audio = self.model.apply_tts(text=part, speaker=voice, sample_rate=SAMPLE_RATE)
                        audio = audio.detach().cpu().clone()
                except Exception as e:                               # one bad chunk must not kill the reply
                    print("chunk skipped: %r: %s" % (e, part[:60]), flush=True)
                    continue
            pieces += [audio, silence]
        if not pieces:
            pieces = [silence]
        pcm = (torch.cat(pieces).clamp(-1, 1) * 32767).to(torch.int16).numpy().tobytes()
        import lameenc
        enc = lameenc.Encoder()
        enc.set_bit_rate(64)
        enc.set_in_sample_rate(SAMPLE_RATE)
        enc.set_channels(1)
        enc.set_quality(2)
        return enc.encode(pcm) + enc.flush()


ENGINE = None


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.startswith("/health"):
            self._send(200, json.dumps({"status": "ok", "device": ENGINE.device}).encode(), "application/json")
        elif self.path.startswith("/v1/voices") or self.path.startswith("/v1/models"):
            self._send(200, json.dumps({"voices": VOICES, "models": ["silero-v5_5_ru"]}).encode(), "application/json")
        else:
            self._send(404, b"not found", "text/plain")

    def do_POST(self):
        if not self.path.startswith("/v1/audio/speech"):
            return self._send(404, b"not found", "text/plain")
        try:
            n = int(self.headers.get("Content-Length", 0))
            if n > 1_000_000:
                return self._send(413, b"request too large", "text/plain")
            req = json.loads(self.rfile.read(n) or b"{}")
            t = time.time()
            mp3 = ENGINE.synthesize(str(req.get("input", "")), req.get("voice", DEFAULT_VOICE), req.get("speed", 1))
            print("tts %d chars voice=%s -> %d KB in %.1fs (%s)" % (len(str(req.get("input", ""))), req.get("voice"), len(mp3) // 1024,
                                                                  time.time() - t, ENGINE.device), flush=True)
            self._send(200, mp3, "audio/mpeg")
        except Exception as e:
            print("error: %r" % (e,), flush=True)
            self._send(500, str(e).encode("utf-8", "replace"), "text/plain")

    def log_message(self, *args):
        pass


def main(argv):
    global ENGINE
    download_model()
    if "--download" in argv:
        return 0
    ENGINE = Engine()
    if "--selftest" in argv:
        mp3 = ENGINE.synthesize("Проверка синтеза речи.", DEFAULT_VOICE, 1.0)
        out = os.path.join(MODEL_DIR, "selftest.mp3")
        with open(out, "wb") as f:
            f.write(mp3)
        print("selftest ok: %d bytes -> %s" % (len(mp3), out))
        return 0 if len(mp3) > 2600 else 1
    print("Silero TTS on http://127.0.0.1:%d  voices: %s" % (PORT, ", ".join(VOICES)), flush=True)
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
