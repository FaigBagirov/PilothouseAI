"""Voice input: /api/transcribe routing (Whisper vs chat model), the fallback model, the language and the Whisper hint, upload checks,
the silence / hallucination guard, and the free-model defaults. The gateway is mocked (httpx replaced): no network call is made.

Method:
  * Routing, equivalence classes of the model id: an id containing "whisper" -> one multipart POST to /audio/transcriptions with the
    decoded bytes; any other id -> one JSON POST to /chat/completions with input_audio. Basis: the OpenAI-compatible transcription API
    (multipart file + model + language + prompt + response_format) that LiteLLM forwards.
  * Fallback: the main model fails in three classes (HTTP 429, timeout, connection error) -> exactly one call to the fallback model, and
    the answer carries fallback=true, the fallback model and stt_error (visible, never silent); both fail -> ok=false; fallback "off" ->
    no second call (negative control); the fallback result is cleaned like any other.
  * Language, equivalence classes: none -> the configured default; explicit code; regional code ("en-US" -> "en"); "auto" -> no language
    field; junk -> the default (never passed on). Hint: sent only for the default language, never for another one (negative control).
  * Upload checks, boundary values and negative controls: a recording one byte over transcribe_max_mb -> 400 before any gateway call; at
    the cap -> accepted; invalid base64, empty data, an unknown format, bytes that do not match the declared format (a PNG sent as
    "webm") -> 400 and no gateway call. Basis: the 25 MB file limit of the Whisper APIs (OpenAI / Groq docs) and the container signatures
    (EBML 1A45DFA3, "OggS", RIFF/WAVE, ISO-BMFF "ftyp", "fLaC", ID3 / MPEG frame sync).
  * Silence guard: stock phrases Whisper produces on silence and punctuation-only output -> empty text with empty=true; real sentences
    that start with the same words are kept (negative controls). Non-speech labels of chat models (<noise>, [silence]) -> removed.
  * Defaults are free models: the main default is a Groq Whisper model and the fallback a direct Gemini model (free tiers); neither is an
    OpenRouter id without ":free", nor deepseek/*. Basis: the providers' free-tier lists named in README ([models]).
  * Only the configured main / fallback ids are accepted: a paid id, or another Whisper id -> 400 and no gateway call (negative controls).
  * Body cap before parsing (server._BodyCap), boundary values: Content-Length at the cap passes, one byte over -> 413 before the route
    runs; without Content-Length (chunked) the same boundary while reading; a malformed Content-Length -> 413. Basis: the formula
    4 * ceil(max bytes / 3) + 64 KB (base64 of the largest allowed recording plus its JSON).

Usage:  python web/test_transcribe.py <empty temp dir>     (needs requirements.txt)
"""
import asyncio, base64, json, os, shutil, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
tmp = Path(sys.argv[1] if len(sys.argv) > 1 else HERE / "_tmp_transcribe").resolve()
shutil.rmtree(tmp, ignore_errors=True); tmp.mkdir(parents=True)
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
for k in ("TRANSCRIBE_MODEL", "TRANSCRIBE_FALLBACK_MODEL", "TRANSCRIBE_LANGUAGE", "TRANSCRIBE_PROMPT", "TRANSCRIBE_MAX_MB"):
    os.environ.pop(k, None)
CLOSED = 9
os.environ.update({"WEB_SIMPLE_DATA_DIR": str(tmp / "data"), "WEB_SIMPLE_WORKDIR": str(tmp), "BRIDGE_DIR": str(tmp / "bridge"),
                   "CLAUDE_BRIDGE_TOKEN_FILE": str(tmp / "token.key"), "IFACE_META_FILE": str(tmp / "meta.json"),
                   "LITELLM_PROXY_URL": "http://127.0.0.1:%d/v1" % CLOSED, "LITELLM_MASTER_KEY": "test-key",
                   "PUSH_VAPID_FILE": str(tmp / "vapid.json"), "PUSH_SUBS_FILE": str(tmp / "subs.json"), "WEB_SIMPLE_2FA_FILE": str(tmp / "2fa.json"),
                   "TRANSCRIBE_LANGUAGE": "en", "TRANSCRIBE_PROMPT": "Hello. This is a test, with punctuation."})
sys.path.insert(0, str(HERE))
os.chdir(HERE)
import httpx  # noqa: E402
import server  # noqa: E402

fails, passed = [], 0


def check(cond, what, extra=""):
    global passed
    if cond:
        passed += 1
    else:
        fails.append(what); print("FAIL " + what + ("  " + str(extra)[:300] if extra != "" else ""))


class Resp:
    def __init__(self, code=200, js=None):
        self.status_code, self._js = code, js or {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError("HTTP %d" % self.status_code, request=httpx.Request("POST", "http://gw/"), response=httpx.Response(self.status_code))

    def json(self):
        return self._js


CALLS = []
PLAN = {}


def plan_ok():
    PLAN["stt"] = Resp(200, {"text": " Hello world "})
    PLAN["chat"] = Resp(200, {"choices": [{"message": {"content": "chat text"}}]})


class FakeClient:
    def __init__(self, timeout=None, **kw):
        self.timeout = timeout

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def post(self, url, **kw):
        kind = "stt" if url.endswith("/audio/transcriptions") else "chat"
        model = (kw.get("data") or kw.get("json") or {}).get("model")
        CALLS.append((kind, url, kw, model))
        r = PLAN[kind]
        if isinstance(r, Exception):
            raise r
        return r


server.httpx = type("H", (), {"AsyncClient": FakeClient, "HTTPStatusError": httpx.HTTPStatusError, "Timeout": httpx.Timeout})
server.LITELLM_PROXY = "http://gw/v1"
WEBM = b"\x1a\x45\xdf\xa3" + b"\x00" * 60          # EBML signature + filler
B64 = base64.b64encode(WEBM).decode()
WHISPER = "groq/whisper-large-v3-turbo"


def run(**kw):
    kw.setdefault("audio_base64", B64)
    kw.setdefault("format", "webm")
    r = asyncio.run(server.transcribe_audio(server.TranscribeRequest(**kw)))
    if hasattr(r, "status_code"):
        return r.status_code, json.loads(r.body)
    return 200, r


# ---------------------------------------------------------------- defaults are free models
check(server.TRANSCRIBE_MODEL == WHISPER, "default main model is Groq Whisper (free tier)", server.TRANSCRIBE_MODEL)
check(server.TRANSCRIBE_FALLBACK_MODEL == "gemini/gemini-2.5-flash-lite", "default fallback is direct Gemini Flash-Lite (free tier)", server.TRANSCRIBE_FALLBACK_MODEL)
for m in (server.TRANSCRIBE_MODEL, server.TRANSCRIBE_FALLBACK_MODEL):
    check(not m.startswith("deepseek/") and not (m.startswith("openrouter/") and not m.endswith(":free")), "default %s is not a paid id" % m)
check(server.TRANSCRIBE_MAX_BYTES == 25 * 1024 * 1024, "default size cap 25 MB")

# ---------------------------------------------------------------- routing
plan_ok(); CALLS.clear()
code, r = run(model=WHISPER, language="de")
check(code == 200 and r.get("ok") and r["text"] == "Hello world" and not r.get("fallback"), "whisper: ok, text trimmed, no fallback", r)
check([c[0] for c in CALLS] == ["stt"] and CALLS[0][1] == "http://gw/v1/audio/transcriptions", "whisper: one call to /audio/transcriptions")
kw = CALLS[0][2]
check(kw["files"]["file"] == ("audio.webm", WEBM), "whisper: multipart file audio.webm with the decoded bytes")
check(kw["data"] == {"model": WHISPER, "temperature": "0", "response_format": "json", "language": "de"}, "whisper: form fields (no hint for a non-default language)", kw["data"])
check(kw["headers"].get("Authorization") == "Bearer test-key" and "content-type" not in {k.lower() for k in kw["headers"]}, "whisper: bearer key, no JSON content type")
CALLS.clear()
code, r = run(model="gemini/gemini-2.5-flash-lite")
check([c[0] for c in CALLS] == ["chat"] and r["text"] == "chat text" and "fallback" not in r, "chat model: chat/completions only")
check(CALLS[0][2]["json"]["messages"][0]["content"][1] == {"type": "input_audio", "input_audio": {"data": B64, "format": "webm"}}, "chat model: input_audio with the recording")
CALLS.clear()
run()
check([c[0] for c in CALLS] == ["stt"] and CALLS[0][3] == WHISPER, "no model in the request -> the configured main model")

# ---------------------------------------------------------------- language and hint
def sent(**kw2):
    CALLS.clear(); run(model=WHISPER, **kw2); return CALLS[0][2]["data"]


d = sent()
check(d.get("language") == "en" and d.get("prompt") == server.STT_PROMPT, "no language -> the default (en) + the hint", d)
d = sent(language="en-US")
check(d.get("language") == "en" and d.get("prompt") == server.STT_PROMPT, "regional en-US -> en + the hint", d)
d = sent(language="ru")
check(d.get("language") == "ru" and "prompt" not in d, "another language -> no hint (negative control)", d)
d = sent(language="auto")
check("language" not in d and "prompt" not in d, "auto -> no language field, no hint", d)
d = sent(language="en; DROP")
check(d.get("language") == "en", "junk language -> the default, never passed on", d)

# ---------------------------------------------------------------- fallback
for label, err in (("HTTP 429", Resp(429)), ("timeout", httpx.ReadTimeout("slow")), ("connection error", httpx.ConnectError("refused"))):
    plan_ok(); PLAN["stt"] = err; CALLS.clear()
    code, r = run(model=WHISPER)
    check(r.get("ok") and r.get("fallback") is True and r.get("fallback_model") == server.TRANSCRIBE_FALLBACK_MODEL and r.get("stt_error") and r["text"] == "chat text",
          "fallback on %s: ok, visible fallback flag, model and error" % label, r)
    check([c[0] for c in CALLS] == ["stt", "chat"] and CALLS[1][3] == server.TRANSCRIBE_FALLBACK_MODEL, "fallback on %s: exactly one call to the fallback model" % label)
plan_ok(); PLAN["stt"] = Resp(500); PLAN["chat"] = Resp(500); CALLS.clear()
code, r = run(model=WHISPER)
check(r.get("ok") is False and r.get("error") and r.get("stt_error") and len(CALLS) == 2, "both fail -> ok=false with both errors, two calls only", r)
plan_ok(); PLAN["stt"] = Resp(500); PLAN["chat"] = Resp(200, {"choices": [{"message": {"content": "<noise>"}}]})
code, r = run(model=WHISPER)
check(r.get("ok") and r["text"] == "" and r.get("empty") and r.get("fallback"), "the fallback result is cleaned too (<noise> -> empty)", r)
saved = server.TRANSCRIBE_FALLBACK_MODEL
server.TRANSCRIBE_FALLBACK_MODEL = ""
plan_ok(); PLAN["stt"] = Resp(503); CALLS.clear()
code, r = run(model=WHISPER)
check(r.get("ok") is False and len(CALLS) == 1 and "fallback" not in r, "fallback off -> no second call (negative control)", r)
server.TRANSCRIBE_FALLBACK_MODEL = saved

# ---------------------------------------------------------------- upload checks (no gateway call on any refusal)
def refused(what, **kw):
    plan_ok(); CALLS.clear()
    code, r = run(**kw)
    check(code == 400 and r.get("ok") is False and r.get("error") and not CALLS, what + " -> 400, no gateway call", (code, r))


cap = server.TRANSCRIBE_MAX_BYTES
server.TRANSCRIBE_MAX_BYTES = 3000
refused("one byte over the cap", audio_base64=base64.b64encode(b"\x1a\x45\xdf\xa3" + b"\x00" * 2997).decode())
plan_ok(); CALLS.clear()
code, r = run(audio_base64=base64.b64encode(b"\x1a\x45\xdf\xa3" + b"\x00" * 2996).decode())
check(code == 200 and r.get("ok") and len(CALLS) == 1, "exactly at the cap -> accepted", (code, r))
server.TRANSCRIBE_MAX_BYTES = cap
refused("invalid base64", audio_base64="not*base64!")
refused("empty recording", audio_base64="")
refused("unknown format", format="exe")
refused("PNG bytes declared as webm", audio_base64=base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\x00" * 40).decode())
refused("ogg bytes declared as webm", audio_base64=base64.b64encode(b"OggS" + b"\x00" * 40).decode())
for fmt, head in (("ogg", b"OggS"), ("mp4", b"\x00\x00\x00\x18ftypmp42"), ("wav", b"RIFF\x00\x00\x00\x00WAVE"), ("flac", b"fLaC"), ("mp3", b"ID3\x04")):
    plan_ok(); CALLS.clear()
    code, r = run(format=fmt, audio_base64=base64.b64encode(head + b"\x00" * 40).decode())
    check(code == 200 and r.get("ok") and CALLS and CALLS[0][2]["files"]["file"][0] == "audio." + fmt, "format %s with its signature accepted" % fmt, (code, r))

# ---------------------------------------------------------------- silence / hallucination guard
for h in ("Thank you.", "Thanks for watching!", ".", "you", "  ", "Subtitles by the community"):
    plan_ok(); PLAN["stt"] = Resp(200, {"text": h})
    code, r = run(model=WHISPER)
    check(r.get("ok") and r["text"] == "" and r.get("empty") is True, "silence phrase %r -> empty" % h, r)
for good in ("Thank you for the file, please open it", "You can start now.", "Hello world"):
    plan_ok(); PLAN["stt"] = Resp(200, {"text": good})
    code, r = run(model=WHISPER)
    check(r["text"] == good, "real speech %r kept (negative control)" % good, r)
check(server.clean_transcript("<noise>") == "", "chat label <noise> -> empty")
check(server.clean_transcript("hello [silence] world") == "hello world", "label inside the text removed")
check(server.clean_transcript("Thank you.") == "Thank you.", "the chat path keeps 'Thank you.' (only Whisper invents it)")

# ---------------------------------------------------------------- only the configured models
for m in ("deepseek/deepseek-chat", "openrouter/google/gemini-2.5-flash-lite", "groq/whisper-large-v3"):
    plan_ok(); CALLS.clear()
    code, r = run(model=m)
    check(code == 400 and r.get("ok") is False and "not allowed" in r.get("error", "") and not CALLS, "model %s not configured -> 400, no gateway call" % m, (code, r))

# ---------------------------------------------------------------- body cap before parsing (_BodyCap)
CAP = server.TRANSCRIBE_MAX_BODY
check(CAP == 4 * ((25 * 1024 * 1024 + 2) // 3) + 65536, "body cap = 4 * ceil(max bytes / 3) + 64 KB", CAP)
check(any(m.cls is server._BodyCap and m.kwargs.get("caps") == {"/api/transcribe": CAP} for m in server.app.user_middleware), "the cap middleware is installed on the app for /api/transcribe")


def through_cap(cap, headers, parts):
    """Runs _BodyCap with a fake inner app; -> (status, body the app received or None)."""
    seen = {}

    async def app(scope, receive, send):
        msg = await receive()
        seen["body"] = msg.get("body")
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})
    sent, q = [], list(parts)

    async def receive():
        if q:
            body = q.pop(0)
            return {"type": "http.request", "body": body, "more_body": bool(q)}
        return {"type": "http.disconnect"}

    async def send(m):
        sent.append(m)
    scope = {"type": "http", "method": "POST", "path": "/api/transcribe", "headers": headers}
    asyncio.run(server._BodyCap(app, {"/api/transcribe": cap})(scope, receive, send))
    return sent[0]["status"], seen.get("body")


st, got = through_cap(100, [(b"content-length", b"101")], [b"x" * 101])
check(st == 413 and got is None, "Content-Length one over the cap -> 413, the route never runs", (st, got))
st, got = through_cap(100, [(b"content-length", b"100")], [b"x" * 100])
check(st == 200 and got == b"x" * 100, "Content-Length at the cap -> passed on unchanged", (st, got))
st, got = through_cap(100, [], [b"x" * 60, b"x" * 41])
check(st == 413 and got is None, "chunked body (no Content-Length) one over the cap -> 413 while reading", (st, got))
st, got = through_cap(100, [], [b"x" * 60, b"y" * 40])
check(st == 200 and got == b"x" * 60 + b"y" * 40, "chunked body at the cap -> joined and passed on", (st, got))
st, got = through_cap(100, [(b"content-length", b"abc")], [b"x"])
check(st == 413, "malformed Content-Length -> 413", st)

print("\n%d passed, %d failed" % (passed, len(fails)))
sys.exit(1 if fails else 0)
