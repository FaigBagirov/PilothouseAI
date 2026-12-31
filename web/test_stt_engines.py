"""Choice of the speech engine in /api/transcribe and the optional local TinyASR engine. Fakes only: no network, no real program.

Method: decision table testing (ISTQB Foundation syllabus, black-box technique) over engine x outcome x language, boundary and
negative cases (unknown engine, engine not set up, empty text), and a check that nothing private reaches the answer (an error text with a path).
Basis for the TinyASR language packs: the model list of the TinyASR project (en-ru-uk and tr-az); the timeouts are safety limits, not pass/fail criteria.

Usage:  python web/test_stt_engines.py <empty temp dir>     (needs requirements.txt)
"""
import asyncio, base64, json, os, shutil, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
tmp = Path(sys.argv[1] if len(sys.argv) > 1 else HERE / "_tmp_stt_engines").resolve()
shutil.rmtree(tmp, ignore_errors=True); tmp.mkdir(parents=True)
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
for k in ("TRANSCRIBE_MODEL", "TRANSCRIBE_FALLBACK_MODEL", "TRANSCRIBE_LANGUAGE", "TRANSCRIBE_PROMPT", "TRANSCRIBE_MAX_MB",
          "STT_TINYASR_EXE", "STT_TINYASR_MODELS", "STT_LOCAL_PYTHON", "STT_LOCAL_TMP"):
    os.environ.pop(k, None)
os.environ.update({"WEB_SIMPLE_DATA_DIR": str(tmp / "data"), "WEB_SIMPLE_WORKDIR": str(tmp), "BRIDGE_DIR": str(tmp / "bridge"),
                   "CLAUDE_BRIDGE_TOKEN_FILE": str(tmp / "token.key"), "IFACE_META_FILE": str(tmp / "meta.json"),
                   "LITELLM_PROXY_URL": "http://127.0.0.1:9/v1", "LITELLM_MASTER_KEY": "test-key",
                   "PUSH_VAPID_FILE": str(tmp / "vapid.json"), "PUSH_SUBS_FILE": str(tmp / "subs.json"), "WEB_SIMPLE_2FA_FILE": str(tmp / "2fa.json"),
                   "TRANSCRIBE_LANGUAGE": "en", "STT_LOCAL_TMP": str(tmp / "work")})
sys.path.insert(0, str(HERE))
os.chdir(HERE)
import httpx  # noqa: E402
import server as S  # noqa: E402
import stt_engines as E  # noqa: E402

fails, passed = [], 0


def check(cond, what, extra=""):
    global passed
    if cond:
        passed += 1
    else:
        fails.append(what); print("FAIL " + what + ("  " + str(extra)[:300] if extra != "" else ""))


MAIN, FALLBACK = S.TRANSCRIBE_MODEL, S.TRANSCRIBE_FALLBACK_MODEL
STATE, CALLS = {}, []


async def once(model, raw, fmt, req, headers):
    CALLS.append(model)
    r = STATE["cloud"].get(model, "ok")
    if r == "down":
        raise httpx.ConnectError("refused")
    if r == "timeout":
        raise httpx.ReadTimeout("slow")
    if r != "ok":
        raise RuntimeError("HTTP 429 secret /private/path")
    return "cloud text"


async def runner(argv, timeout):
    """Stands in for the converter and for the TinyASR program (argv[0])."""
    if E.STT_AUDIO in argv:
        return (1, "", "broken") if STATE["tiny"] == "broken-audio" else (0, "", "")
    CALLS.append(("tinyasr", Path(argv[1]).stem, argv[3], argv[5]))
    o = STATE["tiny"]
    if o == "timeout":
        raise asyncio.TimeoutError
    if o == "failure":
        return 101, "", "panic at /private/path"
    if o == "garbage":
        return 0, "not json", ""
    text = "" if o == "empty" else "tiny text"
    return 0, json.dumps({"text": text, "audio_seconds": 1.0, "run_seconds": 0.1}), ""


S._stt_once, E._run = once, runner


def setup(configured=True, files=True, python=True):
    """Point the module at fake files in the temp dir (or at nothing)."""
    exe, models, py = tmp / "tinyasr-cli", tmp / "models", tmp / "python"
    models.mkdir(exist_ok=True)
    for f, on in [(exe, files), (py, python)] + [(models / n, files) for n in ("en-ru-uk.tzf", "tr-az.tzf", "silero_vad.onnx")]:
        if on:
            f.write_bytes(b"x")
        elif f.exists():
            f.unlink()
    E.STT_TINYASR_EXE = str(exe) if configured else ""
    E.STT_TINYASR_MODELS = str(models) if configured else ""
    E.STT_LOCAL_PYTHON = str(py) if configured else ""


def call(engine=None, lang="ru", cloud=None, tiny="ok"):
    STATE.update(cloud=cloud or {}, tiny=tiny)
    CALLS.clear()
    req = S.TranscribeRequest(audio_base64=base64.b64encode(b"\x1a\x45\xdf\xa3" + b"\x00" * 40).decode(), format="webm", engine=engine, language=lang)
    r = asyncio.run(S.transcribe_audio(req))
    if hasattr(r, "status_code"):
        return r.status_code, json.loads(r.body)
    return 200, r


# --- the list of engines: only what this server really has
setup(configured=False)
check([x["id"] for x in E.engines_info(MAIN)] == ["cloud"], "not configured: only the cloud engine is listed")
check(E.engines_info(MAIN)[0]["available"] and MAIN in E.engines_info(MAIN)[0]["name"], "the cloud engine carries the configured model name")
setup(configured=True, files=False)
info = E.engines_info(MAIN)
check([x["id"] for x in info] == ["cloud", "tinyasr"] and info[1]["available"] is False and info[1]["why"], "configured but files missing: listed as not available, with a reason", info)
setup(configured=True, files=True, python=False)
check(E.engines_info(MAIN)[1]["available"] is False and "STT_LOCAL_PYTHON" in E.engines_info(MAIN)[1]["why"], "no converter python: not available")
setup()
info = E.engines_info(MAIN)
check(info[1]["available"] is True and info[1]["languages"] == ["ru", "en", "az"], "all in place: TinyASR available with its languages", info)
import importlib, tempfile  # noqa: E402
_keep = os.environ.pop("STT_LOCAL_TMP")
_fresh = importlib.reload(E)
check(_fresh.STT_TMP == os.path.join(tempfile.gettempdir(), "stt_local") and _fresh.STT_TINYASR_EXE == "" and _fresh.STT_LOCAL_PYTHON == "",
      "no environment: temp folder in the system temp directory, no built-in program or python path", (_fresh.STT_TMP, _fresh.STT_TINYASR_EXE))
os.environ["STT_LOCAL_TMP"] = _keep
S.stt_engines = E = importlib.reload(E)
E._run = runner
setup()

# --- request checks
st, r = call("nonsense")
check(st == 400 and r["error"] == "unknown engine" and not CALLS, "unknown engine -> 400, nothing called", (st, r))
st, r = call("whisper-large")
check(st == 400 and not CALLS, "an engine id that this server does not list -> 400", (st, r))

# --- default chain (decision table: engine x outcome)
_, r = call(None)
check(r["ok"] and r["engine_used"] == MAIN and "fallback" not in r and CALLS == [MAIN], "default, cloud ok", (r, CALLS))
_, r = call("cloud")
check(r["ok"] and r["engine_used"] == MAIN and CALLS == [MAIN], "engine=cloud same as default", (r, CALLS))
for kind in ("fail", "timeout"):
    _, r = call(None, cloud={MAIN: kind})
    check(r["ok"] and r["engine_used"] == FALLBACK and r["fallback"] and r["fallback_model"] == FALLBACK and r["engine_error"] in ("HTTP 429", "timeout")
          and CALLS == [MAIN, FALLBACK], "main model %s -> fallback model answers, reason shown" % kind, (r, CALLS))
    check("/private" not in r["engine_error"], "the reason shown for the engine carries no path (%s)" % kind, r)

# --- last step: TinyASR
_, r = call(None, cloud={MAIN: "fail", FALLBACK: "fail"})
check(r["ok"] and r["engine_used"] == "tinyasr" and r["text"] == "tiny text" and r["fallback"] and r.get("cloud_error") and r["engine_error"] == "HTTP 429",
      "cloud chain failed -> TinyASR answers last", (r, CALLS))
check("/private" not in r["engine_error"], "the engine reason carries no path (last step)", r)
_, r = call(None, cloud={MAIN: "down"})
check(r["ok"] and r["engine_used"] == "tinyasr" and CALLS[0] == MAIN and CALLS[1][0] == "tinyasr" and FALLBACK not in CALLS
      and r["engine_error"] == "the speech gateway is not reachable", "gateway refuses connections -> no second gateway call, TinyASR at once", (r, CALLS))
setup(configured=False)
_, r = call(None, cloud={MAIN: "down"})
check(r["ok"] and r["engine_used"] == FALLBACK and CALLS == [MAIN, FALLBACK], "gateway down, TinyASR not set up -> fallback model as before", (r, CALLS))
_, r = call(None, cloud={MAIN: "fail", FALLBACK: "fail"})
check(r["ok"] is False and r["engine_used"] is None and "tinyasr" not in json.dumps(r), "all cloud failed, TinyASR not set up -> error", r)
setup(configured=True, files=False)
_, r = call(None, cloud={MAIN: "fail", FALLBACK: "fail"})
check(r["ok"] is False and r["engine_used"] is None, "TinyASR configured but files missing -> error, not a crash", r)
setup()
_, r = call(None, cloud={MAIN: "fail", FALLBACK: "fail"}, tiny="failure")
check(r["ok"] is False and r["engine_used"] is None, "cloud and TinyASR both fail -> error", r)

# --- TinyASR chosen on the page
for lang, pack, code in (("ru", "en-ru-uk", "ru"), ("en", "en-ru-uk", "en"), ("az", "tr-az", "az"), ("auto", "en-ru-uk", "ru")):
    _, r = call("tinyasr", lang)
    check(r["ok"] and r["engine_used"] == "tinyasr" and CALLS == [("tinyasr", pack, code, "2")] and "fallback" not in r, "TinyASR chosen, language %s -> pack %s" % (lang, pack), (r, CALLS))
_, r = call("tinyasr", "de")
check(r["ok"] and r["engine_used"] == MAIN and r["fallback"] and r["engine_error"] == "TinyASR does not support this language" and CALLS == [MAIN],
      "TinyASR chosen, language it does not have -> cloud answers and says why", (r, CALLS))
for kind, why in (("timeout", "TinyASR took too long"), ("failure", "the TinyASR program failed"), ("garbage", "bad answer from the TinyASR program"),
                  ("broken-audio", "the recording could not be read")):
    _, r = call("tinyasr", tiny=kind)
    check(r["ok"] and r["engine_used"] == MAIN and r["fallback"] and r["engine_error"] == why and "/private" not in r["engine_error"], "TinyASR %s -> cloud answers, reason shown" % kind, (r, CALLS))
_, r = call("tinyasr", tiny="empty")
check(r["ok"] and r["empty"] is True and r["engine_used"] == "tinyasr", "TinyASR hears nothing -> empty answer, not an error", r)
_, r = call("tinyasr", cloud={MAIN: "fail", FALLBACK: "fail"}, tiny="failure")
check(r["ok"] is False and sum(1 for c in CALLS if isinstance(c, tuple)) == 1, "chosen TinyASR failed and the cloud failed: TinyASR is not tried twice", CALLS)
setup(configured=False)
_, r = call("tinyasr")
check(r["ok"] and r["engine_used"] == MAIN and r["fallback"] and "not available" in r["engine_error"], "TinyASR chosen but not set up -> cloud answers", r)

# --- the list route
setup()
lst = asyncio.run(S.stt_engine_list())
check(lst["ok"] and lst["default"] == "cloud" and [x["id"] for x in lst["engines"]] == ["cloud", "tinyasr"], "GET /api/stt/engines", lst)

# --- review L4: bounded wait queue and owner-only temp folder (basis: the contract in stt_engines._slot / _private_dir)
async def _queue_test():
    gate = asyncio.Event()
    started = []

    async def slow(argv, timeout):
        started.append(argv[0]); await gate.wait()
        return (0, "", "") if E.STT_AUDIO in argv else (0, json.dumps({"text": "t", "audio_seconds": 1.0, "run_seconds": 0.1}), "")
    old = E.TINYASR_MAX_WAIT
    E.TINYASR_MAX_WAIT = 2
    try:
        tasks = [asyncio.ensure_future(E.tinyasr_transcribe(b"x", "webm", "en", runner=slow)) for _ in range(E.TINYASR_PARALLEL + 2)]
        await asyncio.sleep(0.2)
        extra = None
        try:
            await E.tinyasr_transcribe(b"x", "webm", "en", runner=slow)
        except E.EngineError as e:
            extra = str(e)
        gate.set()
        res = await asyncio.gather(*tasks, return_exceptions=True)
        return extra, res, E._waiting
    finally:
        E.TINYASR_MAX_WAIT = old
setup()
_extra, _res, _wait = asyncio.run(_queue_test())
check(_extra is not None and "busy" in _extra, "wait queue bounded: with all slots busy and %d waiting, the next request is refused at once" % 2, _extra)
check(all(isinstance(r, dict) and r["text"] == "t" for r in _res) and _wait == 0, "negative control: the requests inside the bound all finish and the waiting counter returns to 0", (_res, _wait))
class _Shim:
    name = "posix"
    def __init__(self, uid): self.uid, self.modes = uid, []
    def getuid(self): return self.uid
    def chmod(self, p, m): self.modes.append(m)
    link = False
    mkdirs = []
    def mkdir(self, p, mode=0o777): self.mkdirs.append(mode); return os.mkdir(p)
    def lstat(self, p):                                   # review R7: lstat is used, and a link is reported by its own mode bits
        st = os.lstat(p)
        if not self.link: return st
        import types, stat as _st
        return types.SimpleNamespace(st_mode=_st.S_IFLNK | 0o777, st_uid=st.st_uid)
    def __getattr__(self, k): return getattr(os, k)
_real_os = E.os
try:
    E.os = sh = _Shim(0)                      # the folder belongs to this user (st_uid is 0 on Windows)
    E._private_dir(tmp / "priv" / "req")
    check(sh.modes and all(m == 0o700 for m in sh.modes), "POSIX: the speech temp folder is made owner-only (0700)", sh.modes)
    E.os = _Shim(12345)
    try:
        E._private_dir(tmp / "priv" / "req"); _foreign = None
    except E.EngineError as e:
        _foreign = str(e)
    check(_foreign is not None and "another user" in _foreign, "POSIX: a folder owned by another user is refused")
    E.os = sh = _Shim(0); sh.link = True              # review R7: a symbolic link (even one owned by this user) is refused, nothing is chmod-ed through it
    try:
        E._private_dir(tmp / "priv" / "req2"); _link = None
    except E.EngineError as e:
        _link = str(e)
    check(_link is not None and "link" in _link and not sh.modes, "R7 POSIX: a symbolic link as the speech temp folder is refused (no chmod through it)", (_link, sh.modes))
    check(_Shim.mkdirs and all(m == 0o700 for m in _Shim.mkdirs), "R7 POSIX: the folder is created with os.mkdir(mode=0o700)", _Shim.mkdirs)
finally:
    E.os = _real_os

# --- automatic-behaviour notice
import autobehav  # noqa: E402
check(not any(x["id"] == "stt_local_fallback" for x in autobehav.items({}, "off")), "notice: nothing when TinyASR is not set up")
check(any(x["id"] == "stt_local_fallback" for x in autobehav.items({}, "off", True)), "notice: the local fallback is listed when it is set up")

print("\n%d passed, %d failed" % (passed, len(fails)))
sys.exit(1 if fails else 0)
