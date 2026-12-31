"""Black-box test of scripts/ask_model.py against a local stub gateway (no network, no real key, no real .env).
Run: python scripts/test_ask_model.py [scratch folder]      (the folder is optional; a temporary one is used when it is not given)
Method: black-box testing with equivalence classes (ok answer, model list, non-ASCII text, each failure class: no key, 401, 500,
refused connection, timeout, over-long prompt, bad scheme, bad answer shapes, bad prompt encoding, bad config) and negative controls:
after every failure the key must be absent from stdout, stderr and the exit code must be the class's code; a redirect and a proxy
variable must not carry the request (or the key) anywhere else, which a second stub confirms. Boundary value: a prompt of exactly
--max-chars passes, one more fails.
The script under test is copied into a scratch "install folder" with its own config.toml and .env, so the real ones are never read."""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = HERE / "ask_model.py"
BASE = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else None
if BASE:
    os.makedirs(BASE, exist_ok=True)
SCRATCH = Path(tempfile.mkdtemp(dir=BASE))
TMP = SCRATCH / "tmp"
TMP.mkdir()
KEY = "sk-test-SECRET-0123456789"
BAD_PORTS = {8085, 8786, 8090, 8002, 4000, 18085, 18786}   # ports of real services; the stubs use ephemeral ports and must never hit these
SEEN, SEEN2, SEENP = [], [], []             # (path, Authorization header, body) of every request: gateway stub, redirect target, proxy stub


class Stub(BaseHTTPRequestHandler):
    log = SEEN
    redirect_to = ""

    def log_message(self, *a):
        pass

    def _send(self, code, obj, raw=None):
        b = raw if raw is not None else json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        self.log.append((self.path, self.headers.get("Authorization"), b""))
        if self.headers.get("Authorization") != "Bearer " + KEY:
            return self._send(401, {"error": {"message": "bad key"}})
        if self.path.startswith("/nulldata"):
            return self._send(200, {"data": None})
        self._send(200, {"data": [{"id": "prov/model-a"}, {"id": "prov/model-b"}]})

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.log.append((self.path, self.headers.get("Authorization"), body))
        if self.headers.get("Authorization") != "Bearer " + KEY:
            return self._send(401, {"error": {"message": "invalid key"}})
        req = json.loads(body.decode("utf-8"))
        m = req.get("model")
        if m == "err500":      # a hostile gateway that echoes the key and sends a long message: must be cut and the key hidden
            return self._send(500, {"error": {"message": "boom " + KEY + " " + "x" * 2000}})
        if m == "slow":
            threading.Event().wait(3)
            return self._send(200, {"choices": [{"message": {"content": "late"}}]})
        if m == "redir":
            self.send_response(307)
            self.send_header("Location", self.redirect_to)
            self.send_header("Content-Length", "0")
            return self.end_headers()
        if m == "nonjson":
            return self._send(200, None, raw=b"<html>not json</html>")
        if m == "weird":
            return self._send(200, {"x": 1})
        if m == "nullcontent":
            return self._send(200, {"choices": [{"message": {"content": None}}]})
        if m == "ctrl":
            return self._send(200, {"choices": [{"message": {"content": "a\x1b[31mb\r\nc\x9b"}}]})
        if m == "trunc":       # announces 1000 bytes, sends 1 and closes
            self.send_response(200)
            self.send_header("Content-Length", "1000")
            self.end_headers()
            self.wfile.write(b"{")
            return
        user = [x["content"] for x in req["messages"] if x["role"] == "user"][0]
        sysm = [x["content"] for x in req["messages"] if x["role"] == "system"]
        self._send(200, {"choices": [{"message": {"content": "echo:" + user + (("|sys:" + sysm[0]) if sysm else "")}}]})


class Stub2(Stub):
    log = SEEN2


class StubP(Stub):
    log = SEENP


class QuietServer(HTTPServer):
    def handle_error(self, request, client_address):      # a client that gave up (the timeout case) is expected
        pass


def start(handler):
    s = QuietServer(("127.0.0.1", 0), handler)
    assert s.server_address[1] not in BAD_PORTS
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s


srv, srv2, srvp = start(Stub), start(Stub2), start(StubP)
PORT, PORT2, PORTP = srv.server_address[1], srv2.server_address[1], srvp.server_address[1]
Stub.redirect_to = "http://127.0.0.1:%d/v1/chat/completions" % PORT2
sock = socket.socket()
sock.bind(("127.0.0.1", 0))
CLOSED = sock.getsockname()[1]              # kept bound (not listening) until the end: connection refused, and nobody else can take it

passed = failed = 0


def check(ok, name, extra=""):
    global passed, failed
    if ok:
        passed += 1
    else:
        failed += 1
        print("FAIL:", name, ascii(extra))


def make_install(name, url, key=KEY, with_url=True, config=None, env_bytes=None):
    d = SCRATCH / name
    (d / "scripts").mkdir(parents=True)
    shutil.copy(SRC, d / "scripts" / "ask_model.py")
    (d / "config.toml").write_text(config if config is not None else "[litellm]\n" + ('url = "%s"\n' % url if with_url else ""), encoding="utf-8")
    if env_bytes is None:
        env_bytes = (("LITELLM_MASTER_KEY=%s\n" % key) if key else "# no key\n").encode("utf-8")
    (d / ".env").write_bytes(env_bytes)
    return d


PROXY_VARS = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY")


def run(inst, args, stdin="", env_extra=None, timeout=60):
    env = {k: v for k, v in os.environ.items()
           if not k.startswith("LITELLM") and k not in ("PILOTHOUSE_CONFIG", "CLAUDE_WEB_CONFIG") and k.upper() not in PROXY_VARS}
    env.update({"TEMP": str(TMP), "TMP": str(TMP), "TMPDIR": str(TMP), "PYTHONIOENCODING": "utf-8"})
    env.update(env_extra or {})
    data = stdin if isinstance(stdin, bytes) else stdin.encode("utf-8")
    p = subprocess.run([sys.executable, str(inst / "scripts" / "ask_model.py")] + args, input=data,
                       capture_output=True, timeout=timeout, env=env, cwd=str(SCRATCH))
    return p.returncode, p.stdout.decode("utf-8", "replace"), p.stderr.decode("utf-8", "replace")


def checks():
    URL = "http://127.0.0.1:%d/v1" % PORT
    good = make_install("good", URL)
    ask = ["--model", "prov/model-a"]
    TRACE = "Traceback"

    # 1 ok answer; the key goes only in the Authorization header, the path is /chat/completions
    SEEN.clear()
    rc, out, err = run(good, ask, "hello")
    check(rc == 0 and out.strip() == "echo:hello", "1 ok answer", (rc, out, err))
    check(bool(SEEN) and SEEN[-1][0] == "/v1/chat/completions" and SEEN[-1][1] == "Bearer " + KEY, "1b path and Authorization header", SEEN)
    check(bool(SEEN) and KEY.encode() not in SEEN[-1][2] and KEY not in out + err, "1c the key is not in the body or in the output")

    # 2 --system, --list
    rc, out, err = run(good, ask + ["--system", "be brief"], "q")
    check(rc == 0 and out.strip() == "echo:q|sys:be brief", "2 system text sent", (rc, out, err))
    rc, out, err = run(good, ["--list"])
    check(rc == 0 and out.split() == ["prov/model-a", "prov/model-b"], "3 --list prints ids one per line", (rc, out, err))
    rc, out, err = run(make_install("nulldata", "http://127.0.0.1:%d/nulldata" % PORT), ["--list"])
    check(rc == 4 and "no models" in err and TRACE not in err, "3b --list with data: null -> 4 'no models'", (rc, out, err))

    # 4 non-ASCII round trip (Cyrillic, an emoji-range character, a newline), from stdin and from --file; a BOM is dropped
    txt = "Привет, мир! Проверь этот текст.\nВторая строка: ёжик \U0001F600"
    rc, out, err = run(good, ask, txt)
    check(rc == 0 and out.replace("\r\n", "\n").strip() == "echo:" + txt, "4 Cyrillic prompt round trip (stdin)", (rc, out, err))
    f = SCRATCH / "prompt.txt"
    f.write_bytes(txt.encode("utf-8"))
    rc, out, err = run(good, ask + ["--file", str(f)], "")
    check(rc == 0 and out.replace("\r\n", "\n").strip() == "echo:" + txt, "4b Cyrillic prompt round trip (--file)", (rc, out, err))
    rc, out, err = run(good, ask + ["--file", str(SCRATCH / "no-such.txt")], "")
    check(rc == 2 and TRACE not in err, "4c --file missing -> 2", (rc, out, err))
    rc, out, err = run(good, ask, b"\xef\xbb\xbf" + "hi".encode())
    check(rc == 0 and out.strip() == "echo:hi", "4d a UTF-8 BOM is not part of the prompt", (rc, out, err))
    SEEN.clear()
    rc, out, err = run(good, ask, "Привет".encode("cp1251"))
    check(rc == 2 and "not UTF-8" in err and not SEEN, "4e not UTF-8 -> 2, nothing sent", (rc, out, err, SEEN))
    rc, out, err = run(good, ask, "Привет".encode("utf-16"))
    check(rc == 2 and "not UTF-8" in err, "4f UTF-16 prompt -> 2", (rc, out, err))

    # 5 key: environment wins over .env; a BOM in .env does not hide the key; no key anywhere -> 2
    rc, out, err = run(make_install("envkey", URL, key="wrong-from-file"), ask, "e", {"LITELLM_MASTER_KEY": KEY})
    check(rc == 0 and out.strip() == "echo:e", "5 environment key wins over .env", (rc, out, err))
    rc, out, err = run(make_install("bomenv", URL, env_bytes=b"\xef\xbb\xbfLITELLM_MASTER_KEY=" + KEY.encode() + b"\r\n"), ask, "b")
    check(rc == 0 and out.strip() == "echo:b", "5a .env with a BOM", (rc, out, err))
    rc, out, err = run(make_install("nokey", URL, key=""), ask, "x")
    check(rc == 2 and out == "" and "key" in err, "5b missing key -> 2", (rc, out, err))
    rc, out, err = run(make_install("nokey2", URL, key=""), ["--list"])
    check(rc == 2, "5c missing key with --list -> 2", (rc, out, err))
    rc, out, err = run(make_install("envurl", "http://127.0.0.1:%d/v1" % CLOSED), ask, "u", {"LITELLM_PROXY_URL": URL})
    check(rc == 0, "5d LITELLM_PROXY_URL wins over config.toml", (rc, out, err))
    rc, out, err = run(make_install("envonly", URL, config="this is [not toml"), ask, "z", {"LITELLM_PROXY_URL": URL, "LITELLM_MASTER_KEY": KEY})
    check(rc == 0 and out.strip() == "echo:z", "5e address and key in the environment: config.toml is not read", (rc, out, err))

    # 6 gateway errors: 401 (wrong key) and 500 (hostile body) -> 4, key absent everywhere, message cut to 500
    rc, out, err = run(make_install("wrong", URL, key="sk-not-the-right-one-999"), ask, "x")
    check(rc == 4 and "401" in err and "sk-not-the-right-one-999" not in out + err, "6 401 -> exit 4, key hidden", (rc, out, err))
    rc, out, err = run(good, ["--model", "err500"], "x")
    check(rc == 4 and "500" in err and KEY not in out + err and len(err) < 700, "6b 500 -> exit 4, key hidden, message cut", (rc, len(err), err[:200]))
    rc, out, err = run(make_install("wrong2", URL, key="sk-not-the-right-one-999"), ["--list"])
    check(rc == 4 and "sk-not-the-right-one-999" not in out + err, "6c --list with a wrong key -> 4", (rc, out, err))

    # 7 not reachable (closed port) and timeout -> 3
    rc, out, err = run(make_install("closed", "http://127.0.0.1:%d/v1" % CLOSED), ask, "x")
    check(rc == 3 and KEY not in out + err, "7 closed port -> exit 3", (rc, out, err))
    rc, out, err = run(good, ["--model", "slow", "--timeout", "1"], "x")
    check(rc == 3 and KEY not in out + err, "7b timeout -> exit 3", (rc, out, err))

    # 8 over-long prompt -> 2, boundary: exactly --max-chars passes; the gateway is not called for the refused one
    SEEN.clear()
    rc, out, err = run(good, ask + ["--max-chars", "10"], "a" * 11)
    check(rc == 2 and "max-chars" in err and not SEEN, "8 prompt longer than --max-chars -> 2, nothing sent", (rc, err, SEEN))
    rc, out, err = run(good, ask + ["--max-chars", "10"], "a" * 10)
    check(rc == 0, "8b prompt of exactly --max-chars passes", (rc, out, err))
    rc, out, err = run(good, ask + ["--max-chars", "10"], "я" * 11)
    check(rc == 2 and "max-chars" in err, "8c multi-byte prompt over the limit -> 2", (rc, out, err))

    # 9 bad address -> 2 (and no request made): scheme, no scheme, bad port, bad config values
    SEEN.clear()
    for i, bad in enumerate(["ftp://127.0.0.1:%d/v1" % PORT, "file:///x", "127.0.0.1:%d/v1" % PORT, "http://127.0.0.1:abc/v1"]):
        rc, out, err = run(make_install("scheme%d" % i, bad), ask, "x")
        check(rc == 2 and KEY not in out + err and TRACE not in err and not SEEN, "9 bad address %r -> 2" % bad[:12], (rc, out, err))
    for i, cfg in enumerate(['[litellm]\nport = "abc"\n', "litellm = 5\n", "[litellm]\nhost = 7\n"]):
        rc, out, err = run(make_install("badcfg%d" % i, "", config=cfg), ask, "x")
        check(rc == 2 and TRACE not in err, "9b bad config value %d -> 2" % i, (rc, out, err))
    rc, out, err = run(good, ask, "x", {"PILOTHOUSE_CONFIG": str(SCRATCH / "missing.toml")})
    check(rc == 2 and "not found" in err, "9c a named config file that does not exist -> 2", (rc, out, err))

    # 10 usage errors -> 2
    check(run(good, [], "x")[0] == 2, "10 no --model -> 2")
    check(run(good, ask, "  \n")[0] == 2, "10b empty prompt -> 2")
    check(run(good, ask + ["--timeout", "0"], "x")[0] == 2, "10c timeout 0 -> 2")
    check(run(good, ["--bogus"], "x")[0] == 2, "10d unknown option -> 2")

    # 11 odd gateway answers -> 4, no traceback
    for name, m in [("non-JSON 200", "nonjson"), ("unexpected JSON", "weird"), ("content null", "nullcontent"), ("truncated body", "trunc")]:
        rc, out, err = run(good, ["--model", m], "x")
        check(rc == 4 and out == "" and TRACE not in err and KEY not in err, "11 %s -> 4" % name, (rc, out, err))
    rc, out, err = run(good, ["--model", "ctrl"], "x")
    check(rc == 0 and "\x1b" not in out and "\x9b" not in out and out.replace("\r\n", "\n") == "a?[31mb\nc?\n", "11b control characters are replaced, CRLF line ends are kept", (rc, out, err))

    # 11c more bad input: NUL (UTF-16 without BOM), option ranges, odd addresses, key characters, the plain-http warning
    SEEN.clear()
    rc, out, err = run(good, ask, "h\0e\0l\0l\0o\0")
    check(rc == 2 and "not UTF-8" in err and not SEEN, "11c NUL characters in the prompt -> 2", (rc, out, err))
    for opt in (["--timeout", "inf"], ["--timeout", "nan"], ["--timeout", "1e10"], ["--max-chars", "10000000000000000000"]):
        rc, out, err = run(good, ask + opt, "x")
        check(rc == 2 and TRACE not in err and "unexpected" not in err, "11d %s out of range -> 2" % " ".join(opt), (rc, out, err))
    for i, bad in enumerate(["http://user:PWSECRET@127.0.0.1:%d/v1" % PORT, "http://:%d/v1" % PORT, URL + "?x=y"]):
        rc, out, err = run(make_install("odd%d" % i, bad), ask, "x")
        check(rc == 2 and "PWSECRET" not in out + err and not SEEN, "11e odd address %d -> 2" % i, (rc, out, err))
    rc, out, err = run(good, ask, "x", {"LITELLM_MASTER_KEY": "k\u00e9y"})
    check(rc == 2 and "address" not in err and "k\u00e9y" not in err, "11f key with non-ASCII characters -> 2, right reason", (rc, out, err))
    rc, out, err = run(good, ask + ["--file", ""], "stdin text")
    check(rc == 2, "11g --file with an empty name -> 2 (does not fall back to stdin)", (rc, out, err))
    rc, out, err = run(make_install("otherhost", "http://127.0.0.2:%d/v1" % CLOSED), ask, "x")
    check(rc == 3 and "warning" in err and "127.0.0.2" not in err and KEY not in err, "11h plain http to another host: warning without host and key", (rc, out, err))

    # 12 negative controls for the key: a redirect and a proxy variable must not carry the request elsewhere
    SEEN2.clear()
    rc, out, err = run(good, ["--model", "redir"], "x")
    check(rc == 4 and not SEEN2 and KEY not in out + err, "12 redirect (307) is not followed: exit 4, second stub saw nothing", (rc, out, err, SEEN2))
    SEEN.clear()
    SEENP.clear()
    rc, out, err = run(good, ask, "p", {"HTTP_PROXY": "http://127.0.0.1:%d" % PORTP, "http_proxy": "http://127.0.0.1:%d" % PORTP})
    check(rc == 0 and out.strip() == "echo:p" and bool(SEEN) and not SEENP, "12b HTTP_PROXY set: the request still reaches the gateway, the proxy stub sees nothing", (rc, out, SEEN, SEENP))


try:
    checks()
finally:
    for s in (srv, srv2, srvp):
        s.shutdown()
        s.server_close()
    sock.close()
    shutil.rmtree(SCRATCH, ignore_errors=True)
print("%d passed, %d failed" % (passed, failed))
sys.exit(0 if failed == 0 else 1)
