"""/api/status is a public route (no login needed): an unauthenticated caller must learn nothing but "the server is up".

Method: equivalence classes of the caller, each with a positive or negative control, run against the REAL server process
(web/server.py started as `python server.py`, the supported way, on a free loopback port):
  Login on (auth_enabled = true):
    * no Authorization header                       -> exactly {"ok": true}   (negative control: no URL, model or port leaks)
    * a forged / invalid Bearer token               -> exactly {"ok": true}   (negative control: a token must be valid, not present)
    * a valid token from /api/auth/login            -> full answer with gateway, gateway_up, default_model (positive control:
      the route still serves the full information to a logged-in page, so the check above is not passing because the route broke)
  Login off (auth_enabled = false; only direct loopback requests reach the server):
    * direct request from 127.0.0.1                 -> full answer (positive control)
Basis of the expected bodies: the route's contract in web/server.py (api_status) and the publication requirement that public
routes reveal no URLs, ports, versions or paths.

Usage:  python web/test_status_public.py <empty temp dir>     (needs requirements.txt: fastapi, uvicorn, authlib)
Every data path is in the temp dir; the bridge and gateway URLs point at a closed port; nothing outside the temp dir is touched.
"""
import json, os, shutil, socket, subprocess, sys, time, urllib.request, urllib.error
from pathlib import Path

HERE = Path(__file__).resolve().parent
tmp = Path(sys.argv[1]).resolve()
shutil.rmtree(tmp, ignore_errors=True); tmp.mkdir(parents=True)
fails, passed = [], 0
PASSWORD = "correct-horse-test-only-7c1e"
FULL_KEYS = {"ok", "gateway", "gateway_up", "default_model"}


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


def call(port, path, body=None, headers=None):
    """(status, parsed JSON body or None)."""
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request("http://127.0.0.1:%d%s" % (port, path), data=data, method="POST" if data else "GET",
                               headers=dict({"Content-Type": "application/json"}, **(headers or {})))
    try:
        with urllib.request.urlopen(r, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8") or "null")
    except urllib.error.HTTPError as e:
        return e.code, None
    except Exception:
        return 0, None


class Server:
    def __init__(self, name, auth):
        self.port = free_port()
        self.name = name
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
            if self.p.poll() is not None or call(self.port, "/api/features")[0]:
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
    print("SKIP  everything: missing dependency (%s); install requirements.txt" % e)
    sys.exit(0)

with Server("auth_on", auth=True) as s:
    code, body = call(s.port, "/api/status")
    check(code == 200 and body == {"ok": True}, "login on, no token -> exactly {ok: true} (got %s %s)" % (code, body))
    code, body = call(s.port, "/api/status", headers={"Authorization": "Bearer not-a-valid-token"})
    check(code == 200 and body == {"ok": True}, "login on, invalid token -> exactly {ok: true} (got %s %s)" % (code, body))
    code, login = call(s.port, "/api/auth/login", {"password": PASSWORD})
    tok = (login or {}).get("token", "")
    check(code == 200 and bool(tok), "login with the right password gives a token (got %s)" % code)
    code, body = call(s.port, "/api/status", headers={"Authorization": "Bearer " + tok})
    check(code == 200 and isinstance(body, dict) and FULL_KEYS <= set(body),
          "login on, valid token -> full answer with %s (got %s %s)" % (sorted(FULL_KEYS), code, body))

with Server("auth_off", auth=False) as s:
    code, body = call(s.port, "/api/status")
    check(code == 200 and isinstance(body, dict) and FULL_KEYS <= set(body),
          "login off, direct loopback request -> full answer (got %s %s)" % (code, body))

print("\n%d passed, %d failed" % (passed, len(fails)))
sys.exit(1 if fails else 0)
