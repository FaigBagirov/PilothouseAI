"""Cross-site state-changing requests to the page server (web/server.py), login OFF (the shipped default).

Threat: a foreign web page sends a "simple" cross-site POST to http://127.0.0.1:<port> (no preflight: no Content-Type, or text/plain).
The page cannot read the answer, but the action would happen. The routes of web/claude_bridge.py already refuse a foreign Origin;
this test covers the older routes of web/server.py (here /api/project, which parses the body with req.json() whatever the Content-Type, so a typeless cross-site body is read).

Method: equivalence classes of the request origin with positive and negative controls (OWASP CSRF Prevention Cheat Sheet, "Verifying
origin with standard headers"):
  negative: POST with a foreign Origin + Sec-Fetch-Site: cross-site, body without Content-Type / with text/plain -> 403;
            same for PUT and DELETE; Origin whose host differs only by the port -> 403
  positive: POST with no Origin (non-browser client) -> 200; POST with Origin equal to the Host -> 200; GET with a foreign Origin -> 200
            (reads are not state changes; the same-origin policy hides the answer).
Also (security review H1): the two chat pages (/ and /claude/live) carry a Content-Security-Policy that closes img / connect / object / base / framing
(basis: the CSP Level 3 directives; OWASP Content Security Policy Cheat Sheet) while keeping inline script / style, which the pages use.
Usage:  python web/test_cross_site.py <empty temp dir>     (needs requirements.txt: fastapi, uvicorn, authlib)
A REAL server process on a free loopback port; every data path is in the temp dir; nothing outside it is touched.
"""
import http.client, os, shutil, socket, subprocess, sys, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
tmp = Path(sys.argv[1]).resolve()
shutil.rmtree(tmp, ignore_errors=True); tmp.mkdir(parents=True)
fails, passed = [], 0
PREFIXES = ("WEB_", "CLAUDE_", "BRIDGE_", "LITELLM_", "PUSH_", "FORWARDED_")


def check(cond, what):
    global passed
    if cond:
        passed += 1; print("ok   ", what)
    else:
        fails.append(what); print("FAIL ", what)


def free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p


def call(port, method, path, headers=None, body=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        c.putrequest(method, path, skip_host=True)
        c.putheader("Host", "127.0.0.1:%d" % port)
        for k, v in (headers or {}).items():
            c.putheader(k, v)
        if body is not None:
            c.putheader("Content-Length", str(len(body)))
        c.endheaders(body)
        r = c.getresponse(); r.read()
        return r.status
    except Exception:
        return 0
    finally:
        c.close()


def headers_of(port, path):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        c.request("GET", path); r = c.getresponse(); r.read()
        return r.status, {k.lower(): v for k, v in r.getheaders()}
    except Exception:
        return 0, {}
    finally:
        c.close()


try:
    import fastapi, uvicorn, authlib  # noqa: F401
except ImportError as e:
    print("SKIP  missing dependency (%s)" % e); sys.exit(0)

CLOSED = free_port(); port = free_port(); d = tmp / "d"; d.mkdir()
e = {k: v for k, v in os.environ.items() if not k.startswith(PREFIXES)}
e.update({"WEB_SIMPLE_DATA_DIR": str(d), "WEB_SIMPLE_WORKDIR": str(d), "WEB_SIMPLE_2FA_FILE": str(d / "auth_2fa.json"),
          "BRIDGE_DIR": str(d / "bridge"), "BRIDGE_USER_HOME": str(d / "home"), "CLAUDE_HOME": str(d / "home" / ".claude"),
          "CLAUDE_BRIDGE_URL": "http://127.0.0.1:%d" % CLOSED, "LITELLM_PROXY_URL": "http://127.0.0.1:%d/v1" % CLOSED,
          "PUSH_VAPID_FILE": str(d / "push_vapid.json"), "PUSH_SUBS_FILE": str(d / "push_subs.json"),
          "CLAUDE_BRIDGE_UPLOADS": str(d / "uploads"), "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1",
          "WEB_HOST": "127.0.0.1", "WEB_PORT": str(port), "WEB_SIMPLE_AUTH_ENABLED": "0"})
logf = open(d / "server.log", "wb")
p = subprocess.Popen([sys.executable, "server.py"], cwd=str(HERE), env=e, stdout=logf, stderr=subprocess.STDOUT)
try:
    for _ in range(120):
        if p.poll() is not None or call(port, "GET", "/api/features"):
            break
        time.sleep(0.5)
    BODY = b'{"project":"x"}'
    own = "http://127.0.0.1:%d" % port
    foreign = {"Origin": "http://evil.example", "Sec-Fetch-Site": "cross-site"}
    check(call(port, "POST", "/api/project", {"Content-Type": "application/json"}, BODY) == 200, "no Origin, JSON body -> 200 (positive control)")
    check(call(port, "POST", "/api/project", {}, BODY) == 200, "no Origin, no Content-Type -> 200 (non-browser client)")
    check(call(port, "POST", "/api/project", {"Origin": own, "Sec-Fetch-Site": "same-origin", "Content-Type": "application/json"}, BODY) == 200, "own Origin -> 200 (positive control)")
    check(call(port, "GET", "/api/features", {"Origin": "http://evil.example"}) == 200, "GET with a foreign Origin -> 200 (reads are not blocked)")
    code = call(port, "POST", "/api/project", dict(foreign), BODY)
    check(code == 403, "foreign Origin + cross-site, no Content-Type -> 403 (got %s)" % code)
    code = call(port, "POST", "/api/project", dict(foreign, **{"Content-Type": "text/plain"}), BODY)
    check(code == 403, "foreign Origin + cross-site, text/plain -> 403 (got %s)" % code)
    code = call(port, "POST", "/api/project", {"Origin": "http://127.0.0.1:%d" % (port + 1)}, BODY)
    check(code == 403, "Origin with another port -> 403 (got %s)" % code)
    code = call(port, "POST", "/api/project", {"Origin": "null"}, BODY)
    check(code == 403, "Origin null -> 403 (got %s)" % code)
    code = call(port, "PUT", "/api/project", dict(foreign), BODY)
    check(code == 403, "foreign Origin PUT -> 403 (got %s)" % code)
    code = call(port, "DELETE", "/api/project", dict(foreign))
    check(code == 403, "foreign Origin DELETE -> 403 (got %s)" % code)
    for page in ("/", "/claude/live"):
        st, h = headers_of(port, page)
        csp = {x.strip().split(" ", 1)[0]: (x.strip().split(" ", 1) + [""])[1] for x in h.get("content-security-policy", "").split(";") if x.strip()}
        check(st == 200 and csp != {}, "page %s answers 200 with a Content-Security-Policy (got %s)" % (page, st))
        check(csp.get("img-src") == "'self' data: blob:", "page %s: img-src 'self' data: blob: (got %r)" % (page, csp.get("img-src")))
        check(csp.get("connect-src") == "'self'", "page %s: connect-src 'self'" % page)
        check(csp.get("object-src") == "'none'" and csp.get("base-uri") == "'none'" and csp.get("frame-ancestors") == "'self'", "page %s: object-src / base-uri none, frame-ancestors self" % page)
        check(not any("http:" in v or "https:" in v or "*" in v for v in csp.values()), "page %s: no outside host or wildcard in any directive" % page)
        check("'unsafe-inline'" in csp.get("script-src", "") and "'unsafe-eval'" not in csp.get("script-src", ""), "page %s: script-src keeps inline (the page uses it), no eval" % page)
        # second security review R1 / R4: no DNS prefetch of link host names (data channel), no form posting to another host
        check(h.get("x-dns-prefetch-control") == "off", "page %s: X-DNS-Prefetch-Control: off (got %r)" % (page, h.get("x-dns-prefetch-control")))
        check(csp.get("form-action") == "'self'", "page %s: form-action 'self' (got %r)" % (page, csp.get("form-action")))
    for name in ("index.html", "claude_live.html"):
        check('<meta http-equiv="x-dns-prefetch-control" content="off">' in (HERE / name).read_text(encoding="utf-8"), "%s carries the x-dns-prefetch-control meta tag" % name)
    cjs = (HERE / "ui" / "common.js").read_text(encoding="utf-8")
    check('if (el.tagName === "A") { el.target = "_blank"; el.rel = "noopener noreferrer"; }' in cjs, "links made from model answers carry rel=noopener noreferrer (common.js)")
finally:
    p.terminate()
    try:
        p.wait(timeout=15)
    except subprocess.TimeoutExpired:
        p.kill()
    logf.close()
print("\n%d passed, %d failed" % (passed, len(fails)))
sys.exit(1 if fails else 0)
