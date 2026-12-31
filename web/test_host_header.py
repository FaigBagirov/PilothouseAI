"""Host header check against DNS rebinding while the login is off (web/server.py auth middleware + bindguard.host_header_is_local).

Threat: a page on a foreign name re-points that name to 127.0.0.1; the browser then sends Origin AND Host with the foreign name, so an
Origin == Host comparison alone lets it through. With login off the server must accept only Host values that name this computer literally.

Method: equivalence classes of the Host value with positive and negative controls.
  1. Unit (bindguard.host_header_is_local): loopback literals with and without a port (127.0.0.1, 127.8.9.10, [::1], localhost,
     upper case) -> True; foreign names, names that merely start with a loopback address, 0.0.0.0, a LAN address, an unbracketed v6
     address, a non-numeric port, an empty value -> False.
  2. REAL server process (web/server.py started as `python server.py`, the supported way, on a free loopback port), login OFF:
     * positive controls: Host 127.0.0.1:<port>, localhost:<port>, [::1]:<port> -> 200 on GET /api/features
     * negative controls: Host evil.example:<port> -> 403 on GET /api/features, GET / (a page) and POST /api/claude/bridge/send
       (state-changing route; also refused before it reaches the bridge)
  3. REAL server process, login ON: Host evil.example:<port> -> GET /api/status 200 (a reverse proxy may forward any public name; the
     Host check is deliberately off then; positive control that the login-on mode is not broken by the check).
Basis: the expected codes are the contract written in web/server.py (auth_middleware) and README (Security notes, DNS rebinding).

Usage:  python web/test_host_header.py <empty temp dir>     (needs requirements.txt: fastapi, uvicorn, authlib)
Every data path is in the temp dir; the bridge and gateway URLs point at a closed port; nothing outside the temp dir is touched.
"""
import http.client, json, os, shutil, socket, subprocess, sys, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import bindguard  # noqa: E402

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


# ---------------------------------------------------------------- 1. unit: equivalence classes of the Host value
for v in ("127.0.0.1", "127.0.0.1:8080", "127.8.9.10:1", "[::1]", "[::1]:65535", "localhost", "localhost:3000", "LOCALHOST:3000"):
    check(bindguard.host_header_is_local(v) is True, "unit: %r is a local Host (positive)" % v)
for v in ("evil.example", "evil.example:8080", "127.0.0.1.nip.io:80", "localhost.evil.example", "localhost.:80", "0.0.0.0:80",
          "192.168.1.20:80", "::1", "[::1]x", "[::1]:abc", "127.0.0.1:", "127.0.0.1:80x", "", None, "a" * 400):
    check(bindguard.host_header_is_local(v) is False, "unit: %r is NOT a local Host (negative)" % (v if v is None or len(str(v)) < 40 else str(v)[:10] + "..."))

# ---------------------------------------------------------------- 2./3. the real server
CLOSED = free_port()
PREFIXES = ("WEB_", "CLAUDE_", "BRIDGE_", "LITELLM_", "PUSH_", "FORWARDED_")


def call(port, path, host, body=None):
    """-> status code (0 when the connection failed). Connects to 127.0.0.1 and sends the given Host header."""
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        data = json.dumps(body).encode() if body is not None else None
        c.putrequest("POST" if data is not None else "GET", path, skip_host=True)
        c.putheader("Host", host)
        if data is not None:
            c.putheader("Content-Type", "application/json")
            c.putheader("Content-Length", str(len(data)))
        c.endheaders(data)
        r = c.getresponse()
        r.read()
        return r.status
    except Exception:
        return 0
    finally:
        c.close()


class Server:
    def __init__(self, name, auth):
        self.port = free_port()
        d = tmp / name; d.mkdir()
        e = {k: v for k, v in os.environ.items() if not k.startswith(PREFIXES)}
        e.update({"WEB_SIMPLE_DATA_DIR": str(d), "WEB_SIMPLE_WORKDIR": str(d), "WEB_SIMPLE_2FA_FILE": str(d / "auth_2fa.json"),
                  "BRIDGE_DIR": str(d / "bridge"), "BRIDGE_USER_HOME": str(d / "home"), "CLAUDE_HOME": str(d / "home" / ".claude"),
                  "CLAUDE_BRIDGE_URL": "http://127.0.0.1:%d" % CLOSED, "LITELLM_PROXY_URL": "http://127.0.0.1:%d/v1" % CLOSED,
                  "PUSH_VAPID_FILE": str(d / "push_vapid.json"), "PUSH_SUBS_FILE": str(d / "push_subs.json"),
                  "CLAUDE_BRIDGE_UPLOADS": str(d / "uploads"), "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1",
                  "WEB_HOST": "127.0.0.1", "WEB_PORT": str(self.port), "WEB_SIMPLE_AUTH_ENABLED": "1" if auth else "0",
                  "WEB_SIMPLE_PASSWORD": PASSWORD})
        self.logf = open(d / "server.log", "wb")
        self.p = subprocess.Popen([sys.executable, "server.py"], cwd=str(HERE), env=e, stdout=self.logf, stderr=subprocess.STDOUT)

    def __enter__(self):
        for _ in range(120):                       # up to 60 s for a cold start
            if self.p.poll() is not None or call(self.port, "/api/features", "127.0.0.1:%d" % self.port):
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


try:
    import fastapi, uvicorn, authlib  # noqa: F401
except ImportError as e:
    print("SKIP  server part: missing dependency (%s); install requirements.txt" % e)
    fastapi = None

if fastapi is not None:
    with Server("auth_off", auth=False) as s:
        p = s.port
        for host in ("127.0.0.1:%d" % p, "localhost:%d" % p, "[::1]:%d" % p):
            code = call(p, "/api/features", host)
            check(code == 200, "login off, Host %s -> 200 (positive control; got %s)" % (host.split(":")[0] if "[" not in host else "[::1]", code))
        evil = "evil.example:%d" % p
        code = call(p, "/api/features", evil)
        check(code == 403, "login off, Host evil.example:<port>, GET /api/features -> 403 (negative control; got %s)" % code)
        code = call(p, "/", evil)
        check(code == 403, "login off, Host evil.example:<port>, GET / (page) -> 403 (got %s)" % code)
        code = call(p, "/api/claude/bridge/send", evil, {"session_id": "local_00000000-0000-4000-8000-000000000000", "text": "x"})
        check(code == 403, "login off, Host evil.example:<port>, POST /api/claude/bridge/send -> 403 (got %s)" % code)
        code = call(p, "/api/features", "127.0.0.1.nip.io:%d" % p)
        check(code == 403, "login off, a name that only starts with 127.0.0.1 -> 403 (got %s)" % code)
    with Server("auth_on", auth=True) as s:
        code = call(s.port, "/api/status", "evil.example:%d" % s.port)
        check(code == 200, "login on, Host evil.example:<port>, GET /api/status -> 200 (no Host check with login on; got %s)" % code)
        code = call(s.port, "/api/features", "127.0.0.1:%d" % s.port)
        check(code == 200, "login on, Host 127.0.0.1:<port> -> 200 (got %s)" % code)

print("\n%d passed, %d failed" % (passed, len(fails)))
sys.exit(1 if fails else 0)
