"""Read-aloud (text to speech) with the local Silero voice: voice / speed validation, the audio cache key, the /api/tts and /api/tts/warm wiring,
and (only when the model file and torch are present) a real synthesis.

Method:
  * tts_voice.validate: equivalence classes and boundary values. Valid classes: missing values (None / "") -> defaults; every allowed voice;
    speed at both edges (0.8, 1.5), inside, as a form string, float noise of the edge. Invalid classes (negative controls): unknown voice,
    wrong case, trailing space, path text, non-string types; speed just outside each edge (0.79, 1.51), far outside, non-numbers, NaN, inf, bool.
    Basis: the contract in web/tts_voice.py (range 0.8-1.5) and the speakers of the Silero v5 Russian model listed in tts/silero_server.py.
  * cache_key: property checks (stable for equal input; differs by voice, by every speed step, by text; 1 == 1.0; 32 hex characters).
    Basis: the docstring of tts_voice.cache_key (voice and speed are part of the key, so the cache never mixes voices).
  * /api/tts and /api/tts/warm in process with a fake speech service (httpx replaced; no network): the chosen voice and speed reach the
    service; a bad voice / speed answers 400 with the clear text and never calls the service (negative control); a second identical request
    is served from the cache without a call; a service error comes back as ok=false with its text; TTS off (no URL) -> one clear error;
    warm calls the service at most once per 60 s (basis: the rate limit written in server.tts_warm).
  * Limits, boundary values: text of TTS_MAX_TEXT characters passes the length check, one more -> 400 with no service call (basis: the
    20 pieces x 600 characters the synthesis loop handles, server.TTS_MAX_CHUNKS x TTS_CHUNK_CHARS); a text that normalises to more than
    TTS_MAX_CHUNKS pieces -> a clear "too long" error and no call (nothing is cut silently); rate limit: TTS_RATE_PER_MIN requests in a
    minute pass, the next one -> 429, after 60 s it passes again; another client is not affected (basis: the [tts] rate_per_min contract).
  * Live synthesis (skipped unless v5_5_ru.pt is already in SILERO_MODEL_DIR or tts/models AND torch + lameenc import): the bundled engine
    makes mp3 bytes above 2600 bytes for a short sentence (basis: the same lower bound tts/silero_server.py --selftest and the server's
    cache check use), and the slow rate (speed 0.8) gives longer audio than the fast one (1.5) for the same text (basis: SSML prosody rate).
    The test never downloads the model.

Usage:  python web/test_tts_engine.py <empty temp dir>     (needs requirements.txt; the live part also torch + lameenc)
"""
import asyncio, json, os, re, shutil, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
tmp = Path(sys.argv[1] if len(sys.argv) > 1 else HERE / "_tmp_tts").resolve()
shutil.rmtree(tmp, ignore_errors=True); tmp.mkdir(parents=True)
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, str(HERE))
import tts_voice as tv  # noqa: E402

fails, passed, skipped = [], 0, []


def check(cond, what, extra=""):
    global passed
    if cond:
        passed += 1
    else:
        fails.append(what); print("FAIL " + what + ("  " + str(extra)[:300] if extra != "" else ""))


# ---------------------------------------------------------------- 1. validate: equivalence classes and boundaries
check(tv.validate(None, None) == ("baya", 1.0, None), "missing voice and speed -> defaults")
check(tv.validate("", "") == ("baya", 1.0, None), "empty strings -> defaults")
for v in ["aidar", "eugene", "baya", "kseniya", "xenia"]:
    check(tv.validate(v, 1.0)[0] == v, "voice %s accepted" % v)
check(sorted(tv.VOICES) == sorted(["aidar", "baya", "eugene", "kseniya", "xenia"]), "the voice list is the speakers of the bundled model")
check(tv.validate("baya", 0.8) == ("baya", 0.8, None), "speed at the lower edge 0.8")
check(tv.validate("baya", 1.5) == ("baya", 1.5, None), "speed at the upper edge 1.5")
check(tv.validate("baya", "1.1") == ("baya", 1.1, None), "speed as a form string")
check(tv.validate("baya", 0.1 * 8) == ("baya", 0.8, None), "float noise of the edge (0.7999...) accepted and rounded")
for bad in ["zzz", "Baya", "baya ", "../x", 5, ["baya"], {"a": 1}]:
    v, s, e = tv.validate(bad, 1.0)
    check(v is None and s is None and e and "unknown voice" in e and "aidar" in e, "bad voice %r refused with the allowed list" % (bad,), e)
for bad in [0.79, 1.51, 0, -1, 99, "fast", "nan", float("nan"), True, [1], float("inf")]:
    v, s, e = tv.validate("baya", bad)
    check(v is None and e and "speed" in e, "bad speed %r refused" % (bad,), e)

# ---------------------------------------------------------------- 2. cache key properties
k = tv.cache_key("baya", 1.0, "Привет.")
check(k == tv.cache_key("baya", 1.0, "Привет."), "key stable for equal input")
check(len({tv.cache_key(v, 1.0, "Привет.") for v in tv.VOICES}) == len(tv.VOICES), "key differs by voice")
check(len({tv.cache_key("baya", s, "Привет.") for s in (0.8, 0.9, 1.0, 1.1, 1.2, 1.3, 1.4, 1.5)}) == 8, "key differs by every speed step")
check(k != tv.cache_key("baya", 1.0, "Пока."), "key differs by text")
check(tv.cache_key("baya", 1, "x") == tv.cache_key("baya", 1.0, "x"), "1 and 1.0 give the same key")
check(re.fullmatch(r"[0-9a-f]{32}", k) is not None, "key is 32 hex characters")

# ---------------------------------------------------------------- 3. /api/tts and /api/tts/warm in process, fake speech service
CLOSED = 9    # discard port: nothing listens there; the fake client below never connects anyway
os.environ.update({"WEB_SIMPLE_DATA_DIR": str(tmp / "data"), "WEB_SIMPLE_WORKDIR": str(tmp), "BRIDGE_DIR": str(tmp / "bridge"),
                   "CLAUDE_BRIDGE_TOKEN_FILE": str(tmp / "token.key"), "IFACE_META_FILE": str(tmp / "meta.json"),
                   "LITELLM_PROXY_URL": "http://127.0.0.1:%d/v1" % CLOSED, "TTS_URL": "http://127.0.0.1:%d/v1/audio/speech" % CLOSED,
                   "PUSH_VAPID_FILE": str(tmp / "vapid.json"), "PUSH_SUBS_FILE": str(tmp / "subs.json"), "WEB_SIMPLE_2FA_FILE": str(tmp / "2fa.json")})
os.chdir(HERE)
import httpx  # noqa: E402
import server  # noqa: E402

CALLS, MODE = [], {"err": None}
MP3 = b"ID3" + b"\x00" * 4000           # big enough to pass the server's cache size check


class FakeResp:
    def __init__(self, code=200):
        self.status_code, self.content = code, MP3

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError("HTTP %d" % self.status_code, request=httpx.Request("POST", "http://x/"), response=httpx.Response(self.status_code))


class FakeClient:
    def __init__(self, *a, **kw):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def post(self, url, **kw):
        CALLS.append((url, kw.get("json")))
        if MODE["err"]:
            raise MODE["err"]
        return FakeResp()


server.httpx = type("H", (), {"AsyncClient": FakeClient, "HTTPStatusError": httpx.HTTPStatusError, "Timeout": httpx.Timeout})


from types import SimpleNamespace  # noqa: E402


def fake_request(host="127.0.0.1"):
    return SimpleNamespace(client=SimpleNamespace(host=host), headers={})


def tts(host="127.0.0.1", **kw):
    r = asyncio.run(server.tts_speak(server.TTSRequest(**kw), fake_request(host)))
    if hasattr(r, "status_code"):
        return r.status_code, json.loads(r.body)
    return 200, r


CALLS.clear()
code, r = tts(text="Привет, мир.", voice="aidar", speed=1.3)
check(code == 200 and r.get("ok") and r["relative_path"].startswith("_tts/tts_"), "tts ok with an mp3 path", r)
check(len(CALLS) == 1 and CALLS[0][1]["voice"] == "aidar" and CALLS[0][1]["speed"] == 1.3, "the chosen voice and speed reach the service", CALLS)
CALLS.clear()
code, r2 = tts(text="Привет, мир.", voice="aidar", speed=1.3)
check(code == 200 and r2.get("ok") and r2["relative_path"] == r["relative_path"] and not CALLS, "second identical request served from the cache, no call")
CALLS.clear()
code, r3 = tts(text="Привет, мир.", voice="baya", speed=1.3)
check(r3.get("ok") and r3["relative_path"] != r["relative_path"] and len(CALLS) == 1, "another voice is another file (the cache never mixes voices)")
for kw, what in (({"voice": "nobody"}, "unknown voice"), ({"speed": 3}, "speed 3"), ({"speed": "fast"}, "speed text"), ({"voice": 5}, "voice of a wrong type")):
    CALLS.clear()
    code, rb = tts(text="Привет.", **kw)
    check(code == 400 and rb.get("ok") is False and rb.get("error") and not CALLS, "%s -> 400 with a clear error, the service is not called" % what, (code, rb))
CALLS.clear(); MODE["err"] = httpx.ConnectError("All connection attempts failed")
code, re_ = tts(text="Совсем другой текст.", voice="xenia", speed=1.0)
check(code == 200 and re_.get("ok") is False and "connection attempts failed" in re_.get("error", ""), "service down -> ok=false with its text", re_)
MODE["err"] = None
code, rn = tts(text="*** ---", voice="baya", speed=1.0)
check(rn.get("ok") is False and "nothing to speak" in rn.get("error", ""), "text with nothing speakable (only symbols) -> 'nothing to speak' (the page skips it silently)", rn)
old_url = server.SileroTTSTool.TTS_URL
server.SileroTTSTool.TTS_URL = ""
code, ro = tts(text="Новый текст без кэша.", voice="baya", speed=1.0)
check(ro.get("ok") is False and "not configured" in ro.get("error", ""), "TTS off -> one clear 'not configured' error", ro)

w = asyncio.run(server.tts_warm(server.TTSWarmRequest(voice="baya", speed=1.0)))
check(isinstance(w, dict) and w.get("ok") is False and "not configured" in w.get("error", ""), "warm with TTS off -> not configured", w)
server.SileroTTSTool.TTS_URL = old_url
CALLS.clear(); server._tts_warm_at = 0.0
w1 = asyncio.run(server.tts_warm(server.TTSWarmRequest(voice="eugene", speed=0.9)))
w2 = asyncio.run(server.tts_warm(server.TTSWarmRequest(voice="eugene", speed=0.9)))
check(w1.get("ok") and not w1.get("skipped") and w2.get("skipped") and len(CALLS) == 1, "warm: one call, a second one within 60 s is skipped", (w1, w2, CALLS))
check(CALLS and CALLS[0][1]["voice"] == "eugene" and CALLS[0][1]["speed"] == 0.9, "warm uses the chosen voice and speed")
wb = asyncio.run(server.tts_warm(server.TTSWarmRequest(voice="zzz")))
check(getattr(wb, "status_code", 0) == 400, "warm with a bad voice -> 400")

# limits: text length, pieces, rate
check(server.TTS_MAX_TEXT == server.TTS_MAX_CHUNKS * server.TTS_CHUNK_CHARS == 12000, "text cap = 20 pieces x 600 characters")
server._tts_hits.clear(); CALLS.clear()
code, rl = tts(host="198.51.100.1", text="а" * (server.TTS_MAX_TEXT + 1), voice="baya", speed=1.0)
check(code == 400 and "too long" in rl.get("error", "") and not CALLS, "text one character over the cap -> 400, no call", (code, rl))
code, rl = tts(host="198.51.100.1", text="а" * server.TTS_MAX_TEXT, voice="baya", speed=1.0)
check(code != 400 or "too long" not in rl.get("error", ""), "text exactly at the cap passes the length check", (code, rl))
CALLS.clear()
long_words = " ".join(["слово"] * 600)
saved_chunk = server.TTS_CHUNK_CHARS
server.TTS_CHUNK_CHARS = 100                     # 12000 characters in pieces of 100 = 120 pieces > TTS_MAX_CHUNKS
CALLS.clear()
code, rp = tts(host="198.51.100.2", text=long_words[:3000] + " конец.", voice="kseniya", speed=1.0)
check(rp.get("ok") is False and "too long" in rp.get("error", "") and not CALLS, "more pieces than the limit -> clear error, no call, nothing cut silently", rp)
server.TTS_CHUNK_CHARS = saved_chunk
server._tts_hits.clear()
t0 = 1000.0
oks = [server._tts_rate_ok("a", t0 + i * 0.1) for i in range(server.TTS_RATE_PER_MIN)]
check(all(oks), "rate: %d requests in a minute pass" % server.TTS_RATE_PER_MIN)
check(server._tts_rate_ok("a", t0 + 10) is False, "rate: the next one in the same minute is refused")
check(server._tts_rate_ok("b", t0 + 10) is True, "rate: another client is not affected")
check(server._tts_rate_ok("a", t0 + 61) is True, "rate: after 60 s it passes again")
server._tts_hits.clear()
for i in range(server.TTS_RATE_PER_MIN):
    server._tts_rate_ok("203.0.113.5")
code, rr = tts(host="203.0.113.5", text="Привет.", voice="baya", speed=1.0)
check(code == 429 and rr.get("ok") is False, "route: over the rate -> 429", (code, rr))

# ---------------------------------------------------------------- 4. live synthesis (only with the model already present)
model_dirs = [d for d in (os.environ.get("SILERO_MODEL_DIR"), str(ROOT / "tts" / "models"), str(ROOT / "data" / "tts" / "models")) if d]
model_dir = next((d for d in model_dirs if os.path.isfile(os.path.join(d, "v5_5_ru.pt"))), None)
# `import torch` can take minutes (or hang) on a loaded machine while Windows loads its DLLs; that is not a fault of the code under test and must not hang this test:
# probe the import in a child process with a time limit and skip the live part when it does not finish.
import subprocess
try:
    have_libs = subprocess.run([sys.executable, "-c", "import torch, lameenc"], timeout=60, capture_output=True).returncode == 0
except Exception:                                  # includes subprocess.TimeoutExpired
    have_libs = False
if not model_dir or not have_libs:
    skipped.append("live synthesis (%s)" % ("no v5_5_ru.pt in " + ", ".join(model_dirs) if not model_dir else "torch / lameenc not installed or not importable within 60 s"))
else:
    os.environ["SILERO_MODEL_DIR"] = model_dir
    os.environ.setdefault("SILERO_DEVICE", "cpu")
    sys.path.insert(0, str(ROOT / "tts"))
    import silero_server as ss
    eng = ss.Engine()
    text = "Это короткая проверка синтеза речи."
    slow, fast = eng.synthesize(text, "baya", 0.8), eng.synthesize(text, "baya", 1.5)
    check(len(slow) > 2600 and len(fast) > 2600, "live: mp3 above 2600 bytes at both speeds", (len(slow), len(fast)))
    check(len(slow) > len(fast), "live: the slow rate gives longer audio than the fast one", (len(slow), len(fast)))

for s in skipped:
    print("SKIP " + s)
print("\n%d passed, %d failed, %d skipped" % (passed, len(fails), len(skipped)))
sys.exit(1 if fails else 0)
