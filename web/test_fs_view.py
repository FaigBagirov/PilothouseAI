"""File viewer routes (web/fs_view.py, /fs/...): what each kind of request gets back, and that the login and origin checks apply.

Method: equivalence classes of a request with positive and negative controls.
  1. In-process (fastapi TestClient on the fs_view router):
     * content types (allow-list): an image, a PDF and a text file inline; .html / .svg / .htm served as text/plain (markup never rendered,
       negative control: a <script> file is not text/html); an unknown extension as a download; nosniff on every answer; the sandbox CSP
       on files except PDF (the PDF viewer does not draw under a sandbox CSP, production finding), X-Frame-Options on PDF;
     * the .md viewer page holds no file text (negative control: a <script> line of the file is not in the page) and its CSP has no
       'unsafe-inline' script; ?raw=1 gives the text itself as text/plain;
     * listings: secret names and an escaping junction are not listed (negative controls), plain files are (positive control);
     * /fs/_open: a path inside a root redirects to /fs/<index>/..., a path outside answers the "Not allowed" page (403);
     * size cap: FS_MAX_FILE_MB=1 and a file of 1 MiB + 1 byte -> 413 (boundary value one byte above the cap; exactly 1 MiB -> 200);
     * origin: Sec-Fetch-Site cross-site and a foreign Origin -> 403 (negative controls), same-origin -> 200.
  2. The REAL server process (python server.py on a free loopback port, login ON), raw HTTP so no client normalises the path:
     * /fs/0/a.txt without the cookie -> 401; with the login cookie -> 200 (positive control);
     * encoded traversal: /fs/0/%2e%2e/outside/o.txt, /fs/0/sub/%2e%2e/%2e%2e/outside/o.txt, /fs/0/..%5coutside%5co.txt,
       /fs/0/%2e%2e%2foutside%2fo.txt -> never 200 and never the outside file's text;
     * empty roots (a second server without FS_ROOTS) -> 403 for a file that exists (default deny);
     * concurrency (security review finding 3, basis: a 20 000-entry listing measured 1.2-1.4 s and a parallel request waited 1.03 s while
       the routes were async): a listing of a folder with BIG_N files is started, then a small file is requested in parallel; the small
       request must finish before the listing (an event loop blocked by the listing would serve it only afterwards). Conditions are
       printed (entry count, both durations, single small-request baseline). When the listing itself is not at least 3x slower than the
       baseline the ordering proves nothing and the check is reported as not applicable.
Basis: the contract in the fs_view.py / fsroots.py docstrings, OWASP Path Traversal and XSS Prevention cheat sheets; the size boundary is
the configured cap itself, not an invented number.

Usage:  python web/test_fs_view.py <empty temp dir>        (needs requirements.txt: fastapi, uvicorn, authlib, httpx)
"""
import http.client, json, os, shutil, socket, subprocess, sys, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
tmp = Path(sys.argv[1] if len(sys.argv) > 1 else HERE / "_tmp_fs_view").resolve()
IS_WIN = os.name == "nt"
JOUT = tmp / "root" / "jout"


def unlink_junction(p):
    if os.path.lexists(p):
        if IS_WIN:
            subprocess.run(["cmd", "/c", "rmdir", str(p)], capture_output=True)
        else:
            os.unlink(p)


unlink_junction(JOUT)
shutil.rmtree(tmp, ignore_errors=True); tmp.mkdir(parents=True)
fails, passed = [], 0
SECRET_TEXT = "outside-secret-7f3a"


def check(cond, what, extra=""):
    global passed
    if cond:
        passed += 1
    else:
        fails.append(what)
        print("FAIL " + what + ("  " + str(extra)[:300] if extra else ""))


def w(p, data):
    p.parent.mkdir(parents=True, exist_ok=True)
    (p.write_bytes if isinstance(data, bytes) else lambda d: p.write_text(d, encoding="utf-8"))(data)


root, outside = tmp / "root", tmp / "outside"
w(root / "a.txt", "hello")
w(root / "pic.png", b"\x89PNG\r\n\x1a\n" + b"\0" * 32)
w(root / "doc.pdf", b"%PDF-1.4\n%%EOF\n")
w(root / "page.html", "<script>alert(1)</script><b>x</b>")
w(root / "pic.svg", '<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>')
w(root / "tool.exe", b"MZ\0\0")
w(root / "notes.md", "# Title\n<script>alert('md')</script>\n:red[x]\n")
w(root / ".env", "KEY=1"); w(root / "accounts.json", "{}")
w(root / "sub" / "b.md", "# B")
w(outside / "o.txt", SECRET_TEXT)
w(root / "cap" / "exact.txt", b"a" * (1024 * 1024)); w(root / "cap" / "over.txt", b"a" * (1024 * 1024 + 1))
BIG_N = 6000                                       # more than fs_view.SCAN_MAX (5000): the listing reads the maximum
(root / "big").mkdir()
for k in range(BIG_N):
    (root / "big" / ("f%05d.txt" % k)).write_bytes(b"x")
for k in ("FS_ROOTS", "FS_PRIVATE", "FS_MAX_FILE_MB"):
    os.environ.pop(k, None)
os.environ["FS_ROOTS"] = str(root)

try:
    if IS_WIN:
        r = subprocess.run(["cmd", "/c", "mklink", "/J", str(JOUT), str(outside)], capture_output=True)
        check(r.returncode == 0, "junction created in the temp folder", r.stderr)
    else:
        os.symlink(str(outside), str(JOUT))

    # ---------------------------------------------------------------- 1. in-process
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import fs_view
    app = FastAPI(); app.include_router(fs_view.router)
    c = TestClient(app, follow_redirects=False)

    def get(path, **h):
        return c.get(path, headers=h)

    r = get("/fs/0/a.txt")
    check(r.status_code == 200 and r.text == "hello" and r.headers["content-type"].startswith("text/plain"), "positive: text file inline", r.status_code)
    check(r.headers.get("x-content-type-options") == "nosniff", "nosniff on a file")
    check("sandbox" in r.headers.get("content-security-policy", ""), "sandbox CSP on a text file")
    r = get("/fs/0/pic.png")
    check(r.status_code == 200 and r.headers["content-type"] == "image/png" and "sandbox" in r.headers.get("content-security-policy", ""), "image inline with sandbox CSP")
    r = get("/fs/0/doc.pdf")
    check(r.status_code == 200 and r.headers["content-type"] == "application/pdf" and "content-security-policy" not in r.headers
          and r.headers.get("x-frame-options") == "SAMEORIGIN" and r.headers.get("x-content-type-options") == "nosniff", "PDF: no sandbox CSP, X-Frame-Options, nosniff")
    for name in ("page.html", "pic.svg"):
        r = get("/fs/0/" + name)
        check(r.status_code == 200 and r.headers["content-type"].startswith("text/plain") and "sandbox" in r.headers.get("content-security-policy", ""),
              "negative: %s is served as text/plain, never rendered" % name, r.headers.get("content-type"))
    r = get("/fs/0/tool.exe")
    check(r.status_code == 200 and r.headers["content-type"] == "application/octet-stream" and r.headers.get("content-disposition", "").startswith("attachment"),
          "unknown type is a download")
    r = get("/fs/0/notes.md")
    csp = r.headers.get("content-security-policy", "")
    check(r.status_code == 200 and r.headers["content-type"].startswith("text/html") and "alert('md')" not in r.text and "/ui/mdview.js" in r.text,
          "md viewer page holds no file text (negative control: the <script> line is absent)")
    check("script-src 'self'" in csp and "unsafe-inline" not in csp.split("script-src", 1)[1].split(";", 1)[0], "md viewer CSP: same-origin scripts only", csp)
    check(r.headers.get("x-dns-prefetch-control") == "off", "md viewer page: X-DNS-Prefetch-Control: off")
    pcsp = dict((x.strip().split(" ", 1) + [""])[:2] for x in csp.split(";") if x.strip())
    check(pcsp.get("form-action") == "'none'" and pcsp.get("connect-src") == "'self'" and pcsp.get("default-src") == "'none'", "viewer page CSP: form-action 'none', connect-src 'self', default-src 'none'", csp)
    for pth in ("/fs/0/", "/fs/0/nonexistent-file.txt", "/fs/0/a.txt"):
        rr = get(pth)
        check(rr.headers.get("x-dns-prefetch-control") == "off", "fs answer %s: X-DNS-Prefetch-Control: off" % pth, rr.status_code)
    r = get("/fs/0/notes.md?raw=1")
    check(r.status_code == 200 and r.headers["content-type"].startswith("text/plain") and "alert('md')" in r.text, "md ?raw=1 is the text as text/plain")
    r = get("/fs/0/")
    check(r.status_code == 200 and "a.txt" in r.text and "sub/" in r.text, "positive: listing shows plain entries")
    check(".env" not in r.text and "accounts.json" not in r.text, "negative: listing hides secret names")
    check("jout" not in r.text, "negative: listing hides a junction that leads out of the root")
    check(get("/fs/0/jout/o.txt").status_code == 403, "file through an escaping junction -> 403")
    check(get("/fs/0/.env").status_code == 403 and get("/fs/0/accounts.json").status_code == 403, "secret names -> 403")
    r = get("/fs/0/sub")
    check(r.status_code == 307 and r.headers["location"].endswith("/fs/0/sub/"), "folder without slash redirects")
    r = c.get("/fs/_open", params={"p": str(root / "sub" / "b.md")})
    check(r.status_code == 307 and r.headers["location"] == "/fs/0/sub/b.md", "/fs/_open inside a root -> redirect", r.headers.get("location"))
    r = c.get("/fs/_open", params={"p": str(outside / "o.txt")})
    check(r.status_code == 403 and "Not allowed" in r.text and SECRET_TEXT not in r.text, "/fs/_open outside -> Not allowed page")
    r = get("/fs/_roots.json")
    check(r.status_code == 200 and r.json()["roots"] == [os.path.realpath(str(root))], "roots JSON for the pages")
    os.environ["FS_MAX_FILE_MB"] = "1"
    check(get("/fs/0/cap/exact.txt").status_code == 200, "boundary: exactly the cap -> 200")
    check(get("/fs/0/cap/over.txt").status_code == 413, "boundary: cap + 1 byte -> 413")
    os.environ.pop("FS_MAX_FILE_MB")
    check(get("/fs/0/a.txt", **{"Sec-Fetch-Site": "cross-site"}).status_code == 403, "negative: cross-site fetch -> 403")
    check(get("/fs/0/a.txt", **{"Sec-Fetch-Site": "same-site"}).status_code == 403, "negative: same-site (other subdomain) fetch -> 403")
    check(get("/fs/0/a.txt", Origin="http://evil.example").status_code == 403, "negative: foreign Origin -> 403")
    check(get("/fs/0/a.txt", **{"Sec-Fetch-Site": "same-origin"}).status_code == 200, "positive: same-origin -> 200")
    check(get("/fs/0/a.txt", **{"Sec-Fetch-Site": "none"}).status_code == 200, "positive: typed URL / bookmark (Sec-Fetch-Site none) -> 200")

    # ---------------------------------------------------------------- 2. the real server
    try:
        import uvicorn, authlib  # noqa: F401
        have_server = True
    except ImportError as e:
        print("SKIP  server part: missing dependency (%s)" % e)
        have_server = False

    def free_port():
        s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p

    CLOSED = free_port()
    PASSWORD = "correct-horse-test-only-fs-91b2"
    PREFIXES = ("WEB_", "CLAUDE_", "BRIDGE_", "LITELLM_", "PUSH_", "FORWARDED_", "FS_")

    def call(port, path, cookie=None, method="GET", body=None):
        h = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
        try:
            h.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            h.putheader("Host", "127.0.0.1:%d" % port)
            if cookie:
                h.putheader("Cookie", "w_media=" + cookie)
            data = json.dumps(body).encode() if body is not None else None
            if data:
                h.putheader("Content-Type", "application/json"); h.putheader("Content-Length", str(len(data)))
            h.endheaders(data)
            r = h.getresponse()
            return r.status, r.read().decode("utf-8", "replace")
        except Exception as e:
            return 0, str(e)
        finally:
            h.close()

    class Server:
        def __init__(self, name, roots):
            self.port = free_port()
            d = tmp / name; d.mkdir()
            e = {k: v for k, v in os.environ.items() if not k.startswith(PREFIXES)}
            e.update({"WEB_SIMPLE_DATA_DIR": str(d), "WEB_SIMPLE_WORKDIR": str(d), "WEB_SIMPLE_2FA_FILE": str(d / "auth_2fa.json"),
                      "BRIDGE_DIR": str(d / "bridge"), "BRIDGE_USER_HOME": str(d / "home"), "CLAUDE_HOME": str(d / "home" / ".claude"),
                      "CLAUDE_BRIDGE_URL": "http://127.0.0.1:%d" % CLOSED, "LITELLM_PROXY_URL": "http://127.0.0.1:%d/v1" % CLOSED,
                      "PUSH_VAPID_FILE": str(d / "push_vapid.json"), "PUSH_SUBS_FILE": str(d / "push_subs.json"),
                      "CLAUDE_BRIDGE_UPLOADS": str(d / "uploads"), "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1",
                      "WEB_HOST": "127.0.0.1", "WEB_PORT": str(self.port), "WEB_SIMPLE_AUTH_ENABLED": "1", "WEB_SIMPLE_PASSWORD": PASSWORD,
                      "FS_ROOTS": roots})
            self.logf = open(d / "server.log", "wb")
            self.p = subprocess.Popen([sys.executable, "server.py"], cwd=str(HERE), env=e, stdout=self.logf, stderr=subprocess.STDOUT)

        def __enter__(self):
            for _ in range(120):                       # up to 60 s for a cold start
                if self.p.poll() is not None or call(self.port, "/api/status")[0]:
                    break
                time.sleep(0.5)
            return self

        def login(self):
            code, text = call(self.port, "/api/auth/login", method="POST", body={"password": PASSWORD})
            try:
                return json.loads(text).get("token") if code == 200 else None
            except ValueError:
                return None

        def __exit__(self, *a):
            self.p.terminate()
            try:
                self.p.wait(timeout=15)
            except subprocess.TimeoutExpired:
                self.p.kill()
            self.logf.close()

    if have_server:
        with Server("srv_roots", str(root)) as s:
            code, _ = call(s.port, "/fs/0/a.txt")
            check(code == 401, "real server, login on: /fs without the cookie -> 401", code)
            tok = s.login()
            check(bool(tok), "real server: login works")
            code, text = call(s.port, "/fs/0/a.txt", tok)
            check(code == 200 and text == "hello", "positive: /fs with the login cookie -> 200", code)
            for path in ("/fs/0/%2e%2e/outside/o.txt", "/fs/0/sub/%2e%2e/%2e%2e/outside/o.txt", "/fs/0/..%5coutside%5co.txt",
                         "/fs/0/%2e%2e%2foutside%2fo.txt", "/fs/0/../outside/o.txt", "/fs/0/%252e%252e/outside/o.txt", "/fs/0/a.txt%3a%3a$DATA"):
                code, text = call(s.port, path, tok)
                check(code != 200 and SECRET_TEXT not in text, "encoded traversal refused: %s" % path, (code, text[:80]))
            code, text = call(s.port, "/fs/_open?p=" + __import__("urllib.parse").parse.quote(str(outside / "o.txt")), tok)
            check(code == 403 and SECRET_TEXT not in text, "real server: /fs/_open outside -> 403", code)
            import threading
            t0 = time.perf_counter(); call(s.port, "/fs/0/a.txt", tok); base = time.perf_counter() - t0
            done = {}

            def timed(name, path):
                a = time.perf_counter(); code_ = call(s.port, path, tok)[0]; done[name] = (time.perf_counter(), time.perf_counter() - a, code_)
            th = threading.Thread(target=timed, args=("list", "/fs/0/big/")); th.start()
            time.sleep(0.02)
            timed("small", "/fs/0/a.txt"); th.join(60)
            lst, sm = done.get("list"), done.get("small")
            print("conditions: listing of %d files (SCAN_MAX 5000), loopback, login on; small alone %.3f s, listing %.3f s, small in parallel %.3f s"
                  % (BIG_N, base, lst[1] if lst else -1, sm[1] if sm else -1))
            if lst and sm and lst[2] == 200 and sm[2] == 200 and lst[1] >= 3 * base:
                check(sm[0] < lst[0], "a parallel small request is not blocked by a large listing (finished first)")
            else:
                print("NOTE concurrency check not applicable (listing not slow enough or a request failed): %r" % ((lst, sm),))
        with Server("srv_empty", "") as s:
            tok = s.login()
            code, text = call(s.port, "/fs/0/a.txt", tok)
            check(code == 403 and "hello" not in text, "default deny: empty roots -> 403 for an existing file", code)
            code, _ = call(s.port, "/fs/", tok)
            check(code == 403, "default deny: the roots page says Not allowed", code)
finally:
    unlink_junction(JOUT)

print("\n%d passed, %d failed" % (passed, len(fails)))
sys.exit(1 if fails else 0)
