"""Checks of finding H4 (loopback trust behind a reverse proxy): X-Forwarded-For, the login rate limit and the X-Local-Key bypass.

Method: equivalence classes of the caller, each with positive and negative controls, run against the REAL server process
(web/server.py started as `python server.py`, the supported way, on a free loopback port), because the X-Forwarded-For handling
lives in uvicorn's start options and is invisible to an in-process call.
  Login rate limit (basis: auth2fa.FAIL_LIMIT = 5 wrong passwords per 600 s per client key, read from the module):
    * trusted_proxy off, wrong passwords from 127.0.0.1 with a different X-Forwarded-For each time -> 429 after FAIL_LIMIT
      (negative control for the H4 bug: before the fix every attempt got a fresh key and 429 never came)
    * trusted_proxy on, X-Forwarded-For "attacker-N, 198.51.100.20" with a rotating left part -> 429 after FAIL_LIMIT
      (the key is the right-most hop, the address the proxy saw, not the client-chosen first hop)
    * trusted_proxy on, a different right-most hop 198.51.100.21 right after that -> 401, not 429 (positive control: another client)
  Global login-failure ceiling (basis: auth2fa.GLOBAL_FAIL_LIMIT per FAIL_WINDOW, read from the module):
    * trusted_proxy on, a local process connecting directly from 127.0.0.1 with a new X-Forwarded-For on every attempt (each key
      stays below FAIL_LIMIT) -> GLOBAL_FAIL_LIMIT x 401, then 429 (negative control: without the ceiling every attempt gets 401)
    * then one more client key never seen before -> 429 (the ceiling is shared by all keys)
  The two layers of the trusted_proxy-off defence, each checked on its own so that reverting either one fails a check:
    * layer A, uvicorn proxy_headers follows trusted_proxy (off by default): the real server's access log must show the peer
      127.0.0.1 and none of the X-Forwarded-For values (negative control); with trusted_proxy on it shows the right-most hop
      (positive control that the log observation can see a rewrite at all)
    * layer B, the shared bucket in auth2fa.client_key: with a fake request whose peer is 127.0.0.1 (what uvicorn delivers with
      layer A intact) two different X-Forwarded-For values give the same key; without a proxy header the key is the peer
  Trusted proxy peers (equivalence classes of the connecting address, uvicorn's ProxyHeadersMiddleware with
  auth2fa.FORWARDED_ALLOW_IPS, in process): 127.0.0.1, ::1, ::ffff:127.0.0.1 (dual-stack bind) -> header applied (positive);
  198.51.100.9 and 127.0.0.2 -> header ignored (negative).
  Failure-dict bound (auth2fa.FAIL_KEYS_MAX): more distinct keys than the cap -> the dict stays at the cap (global key included),
  the newest key is kept and the oldest is evicted (boundary value: cap + 10).
  Login off (auth_enabled = false):
    * direct request from 127.0.0.1 without proxy headers -> 200 (positive control)
    * request with X-Forwarded-For / Forwarded (as a local reverse proxy sends it), trusted_proxy off and on -> 403 (negative controls)
  In-process unit checks (fake requests): client_key equivalence classes and the X-Local-Key bypass
    (flag off -> refused; flag on + loopback + key -> accepted; remote / wrong key / other route / proxy header -> refused).

Usage:  python web/test_proxy_trust.py <empty temp dir>     (needs requirements.txt: fastapi, uvicorn, authlib)
Every data path is in the temp dir; the bridge and gateway URLs point at a closed port; nothing outside the temp dir is touched.
"""
import json, os, shutil, socket, subprocess, sys, time, urllib.request
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
tmp = Path(sys.argv[1]).resolve()
shutil.rmtree(tmp, ignore_errors=True); tmp.mkdir(parents=True)
fails, passed = [], 0
PASSWORD = "correct-horse-test-only-7c1e"


def check(cond, what):
    global passed
    if cond:
        passed += 1; print("ok   ", what)
    else:
        fails.append(what); print("FAIL ", what)


def free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p


CLOSED = free_port()
PREFIXES = ("WEB_", "CLAUDE_", "BRIDGE_", "LITELLM_", "PUSH_", "FORWARDED_")


def base_env(d):
    e = {k: v for k, v in os.environ.items() if not k.startswith(PREFIXES)}
    e.update({"WEB_SIMPLE_DATA_DIR": str(d), "WEB_SIMPLE_WORKDIR": str(d), "WEB_SIMPLE_2FA_FILE": str(d / "auth_2fa.json"),
              "BRIDGE_DIR": str(d / "bridge"), "BRIDGE_USER_HOME": str(d / "home"), "CLAUDE_HOME": str(d / "home" / ".claude"),
              "CLAUDE_BRIDGE_URL": "http://127.0.0.1:%d" % CLOSED, "LITELLM_PROXY_URL": "http://127.0.0.1:%d/v1" % CLOSED,
              "PUSH_VAPID_FILE": str(d / "push_vapid.json"), "PUSH_SUBS_FILE": str(d / "push_subs.json"),
              "CLAUDE_BRIDGE_UPLOADS": str(d / "uploads"), "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"})
    return e


def call(port, path, body=None, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request("http://127.0.0.1:%d%s" % (port, path), data=data, method="POST" if data else "GET",
                               headers=dict({"Content-Type": "application/json"}, **(headers or {})))
    try:
        with urllib.request.urlopen(r, timeout=10) as resp:
            return resp.status
    except urllib.error.HTTPError as e:
        return e.code
    except Exception:
        return 0


class Server:
    def __init__(self, name, auth, trusted):
        self.port = free_port()
        self.name = name
        d = tmp / name; d.mkdir()
        env = base_env(d)
        env.update({"WEB_HOST": "127.0.0.1", "WEB_PORT": str(self.port), "WEB_SIMPLE_AUTH_ENABLED": "1" if auth else "0",
                    "WEB_SIMPLE_PASSWORD": PASSWORD, "WEB_TRUSTED_PROXY": "1" if trusted else "0"})
        self.logf = open(d / "server.log", "wb")
        self.p = subprocess.Popen([sys.executable, "server.py"], cwd=str(HERE), env=env, stdout=self.logf, stderr=subprocess.STDOUT)

    def __enter__(self):
        for _ in range(120):                       # up to 60 s for a cold start
            if self.p.poll() is not None or call(self.port, "/api/features"):
                break
            time.sleep(0.5)
        return self

    def __exit__(self, *a):
        self.p.terminate()
        try:
            self.p.wait(timeout=15)
        except subprocess.TimeoutExpired:
            self.p.kill()
        self.logf.close()
        self.log = (tmp / self.name / "server.log").read_text(encoding="utf-8", errors="replace")


sys.path.insert(0, str(HERE))
try:
    import fastapi, uvicorn, authlib  # noqa: F401
except ImportError as e:
    print("SKIP  everything: missing dependency (%s); install requirements.txt" % e)
    sys.exit(0)
import auth2fa
LIMIT = auth2fa.FAIL_LIMIT


def wrong_logins(srv, xffs):
    return [call(srv.port, "/api/auth/login", {"password": "wrong"}, {"X-Forwarded-For": x}) for x in xffs]


# ---------------------------------------------------------------- 1. trusted_proxy off: rotating XFF must not dodge the limit
with Server("off", auth=True, trusted=False) as s:
    codes = wrong_logins(s, ["203.0.113.%d" % i for i in range(LIMIT + 2)])
    check(codes[:LIMIT] == [401] * LIMIT and codes[LIMIT:] == [429, 429],
          "trusted_proxy off: %d wrong passwords with rotating XFF -> %d x 401 then 429 (got %s)" % (LIMIT + 2, LIMIT, codes))
login_lines = [l for l in s.log.splitlines() if "/api/auth/login" in l]
check(len(login_lines) == LIMIT + 2 and all("127.0.0.1:" in l for l in login_lines) and "203.0.113." not in s.log,
      "layer A, trusted_proxy off: access log shows peer 127.0.0.1 and no X-Forwarded-For value (%d login lines)" % len(login_lines))

# ---------------------------------------------------------------- 2. trusted_proxy on: key = right-most hop
with Server("on", auth=True, trusted=True) as s:
    codes = wrong_logins(s, ["attacker-%d, 198.51.100.20" % i for i in range(LIMIT + 1)])
    check(codes[:LIMIT] == [401] * LIMIT and codes[LIMIT] == 429,
          "trusted_proxy on: 'attacker-N, 198.51.100.20' -> limited per right-most hop (got %s)" % codes)
    code = wrong_logins(s, ["attacker-0, 198.51.100.21"])[0]
    check(code == 401, "trusted_proxy on: another right-most hop is a different client -> 401, not 429 (got %s)" % code)
check("198.51.100.20:" in s.log and "attacker-" not in s.log,
      "layer A positive control, trusted_proxy on: access log shows the right-most hop, never the client-chosen first hop")

# ---------------------------------------------------------------- 2b. trusted_proxy on: rotating keys end at the global ceiling
GLOBAL = auth2fa.GLOBAL_FAIL_LIMIT
with Server("global", auth=True, trusted=True) as s:
    codes = wrong_logins(s, ["198.51.%d.%d" % (100 + i // 250, 1 + i % 250) for i in range(GLOBAL + 1)])
    check(codes[:GLOBAL] == [401] * GLOBAL and codes[GLOBAL] == 429,
          "trusted_proxy on: %d keys rotated from loopback -> %d x 401 then 429 (got %d x 401, last %s)"
          % (GLOBAL + 1, GLOBAL, codes.count(401), codes[-1]))
    code = wrong_logins(s, ["192.0.2.77"])[0]
    check(code == 429, "global ceiling reached: a client key never seen before also gets 429 (got %s)" % code)

# ---------------------------------------------------------------- 3. login off: only direct local connections
for trusted in (False, True):
    with Server("noauth_%d" % trusted, auth=False, trusted=trusted) as s:
        check(call(s.port, "/api/features") == 200, "login off, trusted_proxy=%s: direct local request -> 200" % trusted)
        for h in ({"X-Forwarded-For": "198.51.100.30"}, {"X-Forwarded-For": "127.0.0.1"}, {"Forwarded": "for=198.51.100.30"}):
            code = call(s.port, "/api/features", headers=h)
            check(code == 403, "login off, trusted_proxy=%s: request with %s -> 403 (got %s)" % (trusted, h, code))

# ---------------------------------------------------------------- 4. in-process: client_key and the X-Local-Key bypass
d = tmp / "inproc"; d.mkdir()
for k in [k for k in os.environ if k.startswith(PREFIXES)]:
    del os.environ[k]
os.environ.update({k: v for k, v in base_env(d).items() if k.startswith(PREFIXES)})
os.environ.update({"WEB_SIMPLE_AUTH_ENABLED": "1", "LITELLM_MASTER_KEY": "sk-test-local-key-0123456789"})
os.chdir(HERE)
import server


def req(peer, headers=None, path="/api/auth/login"):
    h = {k.lower(): v for k, v in (headers or {}).items()}
    return SimpleNamespace(client=SimpleNamespace(host=peer), headers=SimpleNamespace(get=lambda k, d=None: h.get(k.lower(), d)),
                           url=SimpleNamespace(path=path))


def flag(name, on):
    os.environ[name] = "1" if on else "0"


flag("WEB_TRUSTED_PROXY", False)
check(auth2fa.client_key(req("198.51.100.9")) == "198.51.100.9", "client_key: no proxy header -> peer address")
check(auth2fa.client_key(req("127.0.0.1", {"X-Forwarded-For": "1.2.3.4"})) == "forwarded-untrusted",
      "client_key, trusted_proxy off: any proxy header -> one shared bucket")
check(auth2fa.client_key(req("127.0.0.1", {"X-Forwarded-For": "203.0.113.1"}))
      == auth2fa.client_key(req("127.0.0.1", {"Forwarded": "for=203.0.113.2"})) != auth2fa.client_key(req("127.0.0.1")),
      "layer B, trusted_proxy off: peer 127.0.0.1 with two different proxy headers -> same key, distinct from a direct request")
flag("WEB_TRUSTED_PROXY", True)
check(auth2fa.client_key(req("198.51.100.20", {"X-Forwarded-For": "attacker, 198.51.100.20"})) == "198.51.100.20",
      "client_key, trusted_proxy on: uses request.client (set by uvicorn), never parses the header")

# Trusted proxy peers: uvicorn's own middleware with the list server.py passes to uvicorn.run
import asyncio
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware


def peer_seen(peer):
    seen = {}

    async def inner(scope, receive, send):
        seen["client"] = scope["client"]
    mw = ProxyHeadersMiddleware(inner, trusted_hosts=auth2fa.FORWARDED_ALLOW_IPS)
    scope = {"type": "http", "scheme": "http", "client": (peer, 5000), "headers": [(b"x-forwarded-for", b"198.51.100.40")]}
    asyncio.run(mw(scope, None, None))
    return seen["client"][0]


for peer in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):
    check(peer_seen(peer) == "198.51.100.40", "trusted proxy peer %s: X-Forwarded-For applied" % peer)
for peer in ("198.51.100.9", "127.0.0.2"):
    check(peer_seen(peer) == peer, "untrusted peer %s: X-Forwarded-For ignored" % peer)

# Failure-dict bound
f = {}
for i in range(auth2fa.FAIL_KEYS_MAX + 10):
    auth2fa._fail("k%d" % i, f)
check(len(f) == auth2fa.FAIL_KEYS_MAX and auth2fa.GLOBAL_KEY in f and "k%d" % (auth2fa.FAIL_KEYS_MAX + 9) in f and "k0" not in f,
      "fails dict with cap + 10 keys stays at the cap (global key kept, newest kept, oldest evicted; len %d)" % len(f))
check(auth2fa._limited("fresh-key", f), "fails dict: after cap + 10 failures from distinct keys a fresh key is limited by the ceiling")

KEY = {"X-Local-Key": os.environ["LITELLM_MASTER_KEY"]}
os.environ.pop("WEB_LOCAL_KEY_ROUTES", None)
check(not server._local_key_ok(req("127.0.0.1", KEY, "/api/subagents/run")), "local_key_routes unset (default): loopback + key refused")
flag("WEB_LOCAL_KEY_ROUTES", True)
check(server._local_key_ok(req("127.0.0.1", KEY, "/api/subagents/run")), "local_key_routes on: loopback + key accepted (positive control)")
check(server._local_key_ok(req("::ffff:127.0.0.1", KEY, "/api/jobs/abc")), "local_key_routes on: IPv4-mapped loopback + key on /api/jobs/ accepted")
check(not server._local_key_ok(req("198.51.100.9", KEY, "/api/subagents/run")), "local_key_routes on: remote peer refused")
check(not server._local_key_ok(req("127.0.0.1", {"X-Local-Key": "wrong"}, "/api/subagents/run")), "local_key_routes on: wrong key refused")
check(not server._local_key_ok(req("127.0.0.1", KEY, "/api/chat")), "local_key_routes on: other route refused")
check(not server._local_key_ok(req("127.0.0.1", dict(KEY, **{"X-Forwarded-For": "198.51.100.9"}), "/api/subagents/run")),
      "local_key_routes on: request through a proxy (X-Forwarded-For) refused")

print("\n%d passed, %d failed" % (passed, len(fails)))
sys.exit(1 if fails else 0)
