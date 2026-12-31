"""Traffic of an open Claude page: ETag / 304 of /sessions and /thread, the thread delta through the real server, gzip, and that no
validator or cached answer crosses sessions, logins or server processes.

Method: equivalence classes with positive and negative controls.
  1. In process (web/saver.py): what changes the validator (a new item, an item changed in place, a pending message, approval fields of
     the list, the history file passing 900 s of age) and what does not (the `now` clock, a younger file age); validator lists, weak
     validators, a wrong validator; the If-None-Match list is read up to saver._MAX_VALIDATORS entries (boundary value: the right
     validator at that position gives 304, one position later 200).
  2. The REAL server process (python server.py on a free loopback port, login ON) in front of a synthetic bridge (a small HTTP server in
     this test serving a fake session list and fake transcripts; no real profile is read):
     * headers: ETag, `Cache-Control: private, no-store`, `Vary: Authorization`; a repeated poll with the validator gets an empty 304;
     * negative controls: the validator of login A sent with login B -> 200; the validator of session A sent for session B with the same
       content -> 200 and no delta; no login -> 401;
     * thread delta: an append gives a delta whose rebuild equals a full fetch; a rewind (transcript cut) gives a full answer;
     * a second server process (restart) answers an old validator with a full 200; with [web] gzip = false and thread_delta = false it
       sends no Content-Encoding and no delta (positive control: the first process sends gzip for a big list);
     * the service worker (sw.js) caches nothing: no Cache Storage use and no respondWith (negative control for authenticated answers
       kept by a service worker);
     * gzip size threshold on the real stack: a tiny JSON and the login answer (holds the token) come back uncompressed, a big list
       compressed (the middleware must sit inside the auth middleware for this);
     * the event loop is not held by a 1000-item thread answer: small requests every 20 ms while it is built never wait as long as
       the CPU part of that answer (image scan + ETag/delta, measured in this process as the baseline; reported n/a when that part is
       under 3x a small request, as then the timing cannot show blocking).
  3. In process, Starlette's gzip exclusions with the settings server.py uses (read from its source): a big JSON is compressed and
     decodes to the same text; video, a 206 range answer and an event stream are passed through.
Basis: the contract in the web/saver.py docstring; the 900 s age boundary is the page's own "running" threshold (claude_live.html,
`file_age_s > 900`); the gzip minimum size is the value in server.py, not chosen here; RFC 9110 section 13.1.2 (If-None-Match, weak
comparison) and RFC 9111 section 5.2.2 (private, no-store).

Usage:  python web/test_traffic_etag.py <empty temp dir>        (needs requirements.txt: fastapi, uvicorn, authlib)
Every data path is in the temp dir; the bridge is the synthetic one on a free loopback port; both servers are stopped at the end.
"""
import copy, gzip, http.client, json, os, re, shutil, socket, subprocess, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
tmp = Path(sys.argv[1] if len(sys.argv) > 1 else HERE / "_tmp_traffic_etag").resolve()
shutil.rmtree(tmp, ignore_errors=True); tmp.mkdir(parents=True)
sys.path.insert(0, str(HERE))
try:
    import fastapi, uvicorn, authlib  # noqa: F401
except ImportError as e:
    print("SKIP  everything: missing dependency (%s); install requirements.txt" % e)
    sys.exit(0)
import saver as SV  # noqa: E402

fails, passed = [], 0
PASSWORD = "traffic-test-only-5d2a"


def check(cond, what, extra=""):
    global passed
    if cond:
        passed += 1; print("ok   ", what)
    else:
        fails.append(what); print("FAIL ", what, ("  " + str(extra)[:400]) if extra != "" else "")


def H(inm=None, auth="Bearer t1"):
    h = {"authorization": auth}
    if inm:
        h["if-none-match"] = inm
    return h


# ---------------------------------------------------------------- 1. in process
thread = {"now": 1000.0, "session": {"title": "t"}, "turn": {"idle": True, "file_age_s": 5, "total": 1}, "items": [{"id": "a", "text": "hi"}], "pending": []}
st, body, tag = SV.answer(H(), "thread|x|100", thread)
check(st == 200 and tag.startswith('"') and body["now"] == 1000.0, "first answer: 200 with a quoted ETag, the body keeps `now`")
t2 = copy.deepcopy(thread); t2["now"] = 1003.2; t2["turn"]["file_age_s"] = 8
check(SV.answer(H(tag), "thread|x|100", t2)[0] == 304, "same content, later clock and older file: 304")
t3 = copy.deepcopy(thread); t3["items"].append({"id": "b", "text": "new"})
check(SV.answer(H(tag), "thread|x|100", t3)[0] == 200, "a new item: 200")
t4 = copy.deepcopy(thread); t4["items"][0]["text"] = "hi (tool result arrived)"
check(SV.answer(H(tag), "thread|x|100", t4)[0] == 200, "an item changed in place: 200")
t5 = copy.deepcopy(thread); t5["turn"]["file_age_s"] = 900
check(SV.answer(H(tag), "thread|x|100", t5)[0] == 304, "file age exactly 900 s (not over the page's threshold): 304")
t5["turn"]["file_age_s"] = 901
check(SV.answer(H(tag), "thread|x|100", t5)[0] == 200, "file age 901 s (one over the page's 'running' threshold): 200")
t6 = copy.deepcopy(thread); t6["pending"] = [{"id": "m1", "status": "waiting"}]
check(SV.answer(H(tag), "thread|x|100", t6)[0] == 200, "a pending message appears: 200")
check(SV.answer(H('"x", ' + tag), "thread|x|100", thread)[0] == 304, "a list of validators with the right one: 304")
check(SV.answer(H("W/" + tag), "thread|x|100", thread)[0] == 304, "a weak validator W/\"..\" still matches: 304")
check(SV.answer(H('"other"'), "thread|x|100", thread)[0] == 200, "a wrong validator: 200")
check(thread["turn"]["file_age_s"] == 5 and thread["now"] == 1000.0, "hashing does not change the object given in")
M = SV._MAX_VALIDATORS
at_cap = ", ".join(['"f%d"' % i for i in range(M - 1)] + [tag])
past_cap = ", ".join(['"f%d"' % i for i in range(M)] + [tag])
check(SV.answer(H(at_cap), "thread|x|100", thread)[0] == 304 and SV.answer(H(past_cap), "thread|x|100", thread)[0] == 200,
      "If-None-Match read up to %d entries: right validator at position %d -> 304, at %d -> 200" % (M, M, M + 1))
sess = {"sessions": [{"local_id": "local_x", "title": "t", "approval_ids": [], "approvals_pending": 0, "approval_info": {}}], "groups": []}
_, _, ts = SV.answer(H(), "sessions", sess)
s2 = copy.deepcopy(sess); s2["sessions"][0].update(approval_ids=["r1"], approvals_pending=1, approval_info={"r1": "Edit: a.py"})
check(SV.answer(H(ts), "sessions", s2)[0] == 200, "approval fields appear in /sessions: 200, not 304")
check(SV.answer(H(ts), "sessions", copy.deepcopy(sess))[0] == 304, "the same /sessions list: 304")
check(SV.answer(H(ts, auth="Bearer t2"), "sessions", copy.deepcopy(sess))[0] == 200, "the same list with another login token: 200")
check(SV.answer(H(ts, auth=""), "sessions", copy.deepcopy(sess))[0] == 200, "the same list without a token (other auth context): 200")


# ---------------------------------------------------------------- 2. real server + synthetic bridge
def free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p


WORDS = "alpha beta gamma delta epsilon zeta theta kappa lambda sigma omega tool result file line value check".split()
FAKE = {"threads": {}, "lock": threading.Lock()}


def item(k, role="assistant"):
    return {"id": "u%05d" % k, "role": role, "text": " ".join(WORDS[(k * 7 + j) % len(WORDS)] for j in range(40)), "ts": 1700000000 + k}


def set_thread(sid, items):
    with FAKE["lock"]:
        FAKE["threads"][sid] = items


def thread_obj(sid, limit):
    with FAKE["lock"]:
        items = list(FAKE["threads"].get(sid, []))
    return {"now": time.time(), "session": {"local_id": sid, "title": "Synthetic " + sid},
            "turn": {"idle": True, "file_age_s": 3, "total": len(items), "returned": min(limit, len(items)), "background": []},
            "items": items[-limit:], "pending": []}


def sessions_obj():
    return {"sessions": [{"local_id": "local_%08d-0000-4000-8000-%012d" % (i, i), "title": "Synthetic session %d with a longer title" % i,
                          "last_activity": 1700000000 + i, "cwd": "/work/project%d" % i, "has_process": False} for i in range(40)],
            "groups": []}


class FakeBridge(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def do_GET(self):
        path, _, q = self.path.partition("?")
        if path == "/sessions":
            obj = sessions_obj()
        elif path.startswith("/thread/"):
            m = re.search(r"limit=(\d+)", q)
            obj = thread_obj(path[len("/thread/"):], int(m.group(1)) if m else 100)
        else:
            obj = {}
        b = json.dumps(obj).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(b)))
        self.end_headers(); self.wfile.write(b)


BPORT = free_port()
bridge = ThreadingHTTPServer(("127.0.0.1", BPORT), FakeBridge)
bridge.handle_error = lambda request, addr: None      # the web server's keep-alive pool closes idle sockets: not an error here
threading.Thread(target=bridge.serve_forever, daemon=True).start()
PREFIXES = ("WEB_", "CLAUDE_", "BRIDGE_", "LITELLM_", "PUSH_", "FORWARDED_", "FS_")


class Server:
    def __init__(self, name, extra=None):
        self.port = free_port(); self.name = name
        d = tmp / name; d.mkdir()
        (d / "token.key").write_text("synthetic-bridge-token", encoding="utf-8")
        e = {k: v for k, v in os.environ.items() if not k.startswith(PREFIXES)}
        e.update({"WEB_SIMPLE_DATA_DIR": str(d), "WEB_SIMPLE_WORKDIR": str(d), "WEB_SIMPLE_2FA_FILE": str(d / "auth_2fa.json"),
                  "BRIDGE_DIR": str(d / "bridge"), "BRIDGE_USER_HOME": str(d / "home"), "CLAUDE_HOME": str(d / "home" / ".claude"),
                  "CLAUDE_BRIDGE_URL": "http://127.0.0.1:%d" % BPORT, "CLAUDE_BRIDGE_TOKEN_FILE": str(d / "token.key"),
                  "LITELLM_PROXY_URL": "http://127.0.0.1:%d/v1" % free_port(), "PUSH_VAPID_FILE": str(d / "push_vapid.json"),
                  "PUSH_SUBS_FILE": str(d / "push_subs.json"), "CLAUDE_BRIDGE_UPLOADS": str(d / "uploads"), "PYTHONIOENCODING": "utf-8",
                  "PYTHONUTF8": "1", "WEB_HOST": "127.0.0.1", "WEB_PORT": str(self.port), "WEB_SIMPLE_AUTH_ENABLED": "1",
                  "WEB_SIMPLE_PASSWORD": PASSWORD})
        e.update(extra or {})
        self.logf = open(d / "server.log", "wb")
        self.p = subprocess.Popen([sys.executable, "server.py"], cwd=str(HERE), env=e, stdout=self.logf, stderr=subprocess.STDOUT)
        for _ in range(120):
            if self.p.poll() is not None or self.get("/api/features")[0]:
                break
            time.sleep(0.5)

    def get(self, path, headers=None, method="GET", body=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=120)
        try:
            c.request(method, path, body=body, headers=dict(headers or {}))
            r = c.getresponse()
            return r.status, {k.lower(): v for k, v in r.getheaders()}, r.read()
        except Exception:
            return 0, {}, b""
        finally:
            c.close()

    def login(self):
        st, _, b = self.get("/api/auth/login", {"Content-Type": "application/json"}, "POST", json.dumps({"password": PASSWORD}))
        return "Bearer " + json.loads(b)["token"] if st == 200 else None

    def stop(self):
        self.p.terminate()
        try:
            self.p.wait(timeout=15)
        except subprocess.TimeoutExpired:
            self.p.kill()
        self.logf.close()


def jbody(h, b):
    return json.loads(gzip.decompress(b) if h.get("content-encoding") == "gzip" else b)


SA, SB = "local_00000001-0000-4000-8000-000000000001", "local_00000002-0000-4000-8000-000000000002"
set_thread(SA, [item(k) for k in range(30)])
set_thread(SB, [item(k) for k in range(30)])
s1 = Server("one")
try:
    A, B = s1.login(), s1.login()
    check(bool(A) and bool(B) and A != B, "two logins on the real server give two tokens")
    st, h, b = s1.get("/api/claude/bridge/sessions", {"Authorization": A, "Accept-Encoding": "gzip"})
    tag = h.get("etag", "")
    check(st == 200 and tag and h.get("cache-control") == "private, no-store" and "authorization" in h.get("vary", "").lower(),
          "sessions: 200 with ETag, Cache-Control private, no-store, Vary Authorization", h)
    check(h.get("content-encoding") == "gzip" and len(jbody(h, b)["sessions"]) == 40, "sessions (over 1 KB): gzip on the wire, decodes to 40 rows")
    st, h, b = s1.get("/api/claude/bridge/sessions", {"Authorization": A, "If-None-Match": tag})
    check(st == 304 and b == b"", "sessions polled again with the validator: empty 304")
    st, h, b = s1.get("/api/claude/bridge/sessions", {"Authorization": B, "If-None-Match": tag})
    check(st == 200 and len(jbody(h, b)["sessions"]) == 40, "login B with login A's validator: full 200 (no cross-login 304)")
    st, _, _ = s1.get("/api/claude/bridge/sessions", {"If-None-Match": tag})
    check(st == 401, "no login with a valid validator: 401 (the login check still comes first)")
    # thread A, then append -> delta
    st, h, b = s1.get("/api/claude/bridge/thread/%s?limit=100&delta=1" % SA, {"Authorization": A})
    full0 = jbody(h, b); ta = h.get("etag", "")
    check(st == 200 and "delta" not in full0 and len(full0["items"]) == 30 and full0.get("etag") == ta, "thread: first answer is full with its etag")
    st, h, b = s1.get("/api/claude/bridge/thread/%s?limit=100&delta=1" % SB, {"Authorization": A, "If-None-Match": ta})
    ob = jbody(h, b) if st == 200 else {}
    check(st == 200 and "delta" not in ob and len(ob.get("items", [])) == 30, "session A's validator sent for session B (same items): full 200, no delta")
    set_thread(SA, [item(k) for k in range(32)])
    st, h, b = s1.get("/api/claude/bridge/thread/%s?limit=100&delta=1" % SA, {"Authorization": A, "If-None-Match": ta})
    d1 = jbody(h, b)
    check(st == 200 and d1.get("delta", {}).get("keep") == 30 and len(d1["items"]) == 2, "append of 2 through the real server: delta with a tail of 2", d1.get("delta"))
    rebuilt = full0["items"][d1["delta"]["drop"]:d1["delta"]["drop"] + d1["delta"]["keep"]] + d1["items"] if "delta" in d1 else []
    st, h, b = s1.get("/api/claude/bridge/thread/%s?limit=100" % SA, {"Authorization": A})
    fresh = jbody(h, b)
    check(rebuilt == fresh["items"], "rebuilt thread equals a full fetch item for item (oracle)")
    t1 = d1.get("etag", "")
    set_thread(SA, [item(k) for k in range(20)])
    st, h, b = s1.get("/api/claude/bridge/thread/%s?limit=100&delta=1" % SA, {"Authorization": A, "If-None-Match": t1})
    d2 = jbody(h, b)
    check(st == 200 and "delta" not in d2 and len(d2["items"]) == 20, "rewind (transcript cut to 20) through the real server: full answer")
    old_tag = d2.get("etag", "")
    st, h, b = s1.get("/api/claude/bridge/thread/%s?limit=100&delta=1" % SA, {"Authorization": A, "If-None-Match": old_tag})
    check(st == 304, "unchanged thread with its validator: 304")
    # gzip on the real server: the middleware is innermost, so its minimum size applies (a review found tiny answers compressed when it
    # sat outside the auth middleware, which streams every body)
    st, h, b = s1.get("/api/features", {"Accept-Encoding": "gzip"})
    check(st == 200 and h.get("content-encoding") is None and len(b) < 1024, "real server: a tiny JSON (%d bytes) is not gzipped" % len(b))
    st, h, b = s1.get("/api/auth/login", {"Content-Type": "application/json", "Accept-Encoding": "gzip"}, "POST", json.dumps({"password": PASSWORD}))
    check(st == 200 and h.get("content-encoding") is None and b"token" in b,
          "real server: the login answer (%d bytes, holds the token, no request text) is not gzipped (under the minimum size)" % len(b))
    # a big thread does not hold up the event loop: small requests sent every 20 ms while it is built must not wait for its CPU part
    SBIG = "local_00000003-0000-4000-8000-000000000003"
    big_items = [dict(item(k), text=(" ".join(WORDS[(k * 5 + j) % len(WORDS)] for j in range(400)) + " see shots/pic%d.png" % k)) for k in range(1000)]
    set_thread(SBIG, big_items)
    import claude_images  # noqa: E402
    big_obj = thread_obj(SBIG, 1000)
    t0 = time.perf_counter()
    for it in big_obj["items"]:
        claude_images.extract_paths(it["text"])
    SV.answer({"authorization": A}, "probe", big_obj, True, SV.Versions())
    cpu_s = time.perf_counter() - t0
    small_base = min((lambda t: (s1.get("/api/features"), time.perf_counter() - t)[1])(time.perf_counter()) for _ in range(5))
    res, lat = {}, []

    def big_req():
        t = time.perf_counter()
        st_, _, b_ = s1.get("/api/claude/bridge/thread/%s?limit=1000&delta=1" % SBIG, {"Authorization": A})
        res["st"], res["dur"], res["n"] = st_, time.perf_counter() - t, len(b_)

    th = threading.Thread(target=big_req); th.start()
    while th.is_alive():
        t = time.perf_counter(); s1.get("/api/features"); lat.append(time.perf_counter() - t); time.sleep(0.02)
    th.join()
    worst = max(lat) if lat else 0.0
    print("      conditions: 1000 items x ~3 KB; CPU part measured in process %.0f ms; small request alone %.1f ms; big request %.0f ms;"
          " %d small requests during it, worst %.0f ms" % (cpu_s * 1000, small_base * 1000, res.get("dur", 0) * 1000, len(lat), worst * 1000))
    if cpu_s < 3 * small_base or len(lat) < 3:
        print("      n/a  the CPU part is too short against a small request on this machine to show blocking")
    else:
        check(res.get("st") == 200 and worst < cpu_s,
              "small requests during a 1000-item thread answer never wait the whole CPU part (worst %.0f ms < %.0f ms; basis: the CPU time"
              " of the image scan + ETag/delta for this thread, measured above)" % (worst * 1000, cpu_s * 1000))
finally:
    s1.stop()

s2 = Server("two", {"WEB_GZIP": "0", "WEB_THREAD_DELTA": "0"})
try:
    A2 = s2.login()
    st, h, b = s2.get("/api/claude/bridge/thread/%s?limit=100&delta=1" % SA, {"Authorization": A2, "If-None-Match": old_tag, "Accept-Encoding": "gzip"})
    check(st == 200 and len(jbody(h, b)["items"]) == 20, "restarted server: the old process' validator gets a full 200")
    check(h.get("content-encoding") is None, "[web] gzip = false: no Content-Encoding although the client accepts gzip")
    tg = h.get("etag", "")
    set_thread(SA, [item(k) for k in range(22)])
    st, h, b = s2.get("/api/claude/bridge/thread/%s?limit=100&delta=1" % SA, {"Authorization": A2, "If-None-Match": tg})
    check(st == 200 and "delta" not in jbody(h, b), "[web] thread_delta = false: an append gives a full answer")
finally:
    s2.stop()
    bridge.shutdown()

sw = (HERE / "sw.js").read_text(encoding="utf-8")
check("caches." not in sw and "respondWith" not in sw, "the service worker uses no Cache Storage and answers no fetch (authenticated answers are never kept by it)")

# ---------------------------------------------------------------- 3. Starlette's gzip exclusions with the settings of server.py, in process
# (the size threshold is checked on the real server above; these are content types the real server has no synthetic route for)
from starlette.applications import Starlette  # noqa: E402
from starlette.middleware.gzip import GZipMiddleware  # noqa: E402
from starlette.responses import Response, StreamingResponse  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402
src = (HERE / "server.py").read_text(encoding="utf-8")
m = re.search(r"app\.add_middleware\(GZipMiddleware, minimum_size=(\d+), compresslevel=(\d+)\)", src)
check(bool(m), "server.py adds GZipMiddleware")
ms, cl = (int(m.group(1)), int(m.group(2))) if m else (1024, 6)
big = json.dumps({"items": [{"text": "word " * 30}] * 400})
app = Starlette()
app.add_route("/j", lambda r: Response(big, media_type="application/json"))
app.add_route("/small", lambda r: Response('{"ok":1}', media_type="application/json"))
app.add_route("/video", lambda r: Response(b"\0" * 50000, media_type="video/mp4"))
app.add_route("/part", lambda r: Response(big, status_code=206, media_type="application/json", headers={"Content-Range": "bytes 0-9/100"}))


def _sse(request):
    async def gen():
        for i in range(3):
            yield "data: %s\n\n" % ("x" * 1500)
    return StreamingResponse(gen(), media_type="text/event-stream")


app.add_route("/sse", _sse)
app.add_middleware(GZipMiddleware, minimum_size=ms, compresslevel=cl)
c = TestClient(app)
g = c.get("/j", headers={"Accept-Encoding": "gzip"})
check(g.headers.get("content-encoding") == "gzip" and g.text == big, "a big JSON is gzipped and decodes to the same text")
check(c.get("/j", headers={"Accept-Encoding": "identity"}).headers.get("content-encoding") is None, "no gzip when the client does not accept it")
check(c.get("/small", headers={"Accept-Encoding": "gzip"}).headers.get("content-encoding") is None, "a JSON under %d bytes is not gzipped" % ms)
check(c.get("/video", headers={"Accept-Encoding": "gzip"}).headers.get("content-encoding") is None, "video is not gzipped")
check(c.get("/part", headers={"Accept-Encoding": "gzip"}).headers.get("content-encoding") is None, "a 206 range answer is not gzipped")
s = c.get("/sse", headers={"Accept-Encoding": "gzip"})
check(s.headers.get("content-encoding") is None and s.text.count("data:") == 3, "an event stream is passed through untouched")

print("\n%d passed, %d failed" % (passed, len(fails)))
sys.exit(1 if fails else 0)
