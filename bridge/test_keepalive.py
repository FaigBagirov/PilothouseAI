"""HTTP/1.1 keep-alive of the bridge and the web server's connection pool (web/bridge_pool.py).

Before: HTTP/1.0, one TCP connection per request (TIME_WAIT pile-up). Now: several requests over one socket; error answers, big bodies,
unread request bodies, client disconnects and idle connections are all handled; the pool reuses sockets and survives a socket that
died while idle.
Run: python bridge/test_keepalive.py <empty temp dir>   (the bridge runs in-process on 127.0.0.1:8897 with every folder inside the temp
dir: fake home, fake app data, fake Claude profile; no real profile is read)

Methods:
  * positive controls: N requests over one socket, counted at the server's accept() (exactly 1 connection);
  * negative controls / fault injection: bad token (403), unknown path (404), a POST body left unread, a body smuggled as a second
    request, an oversized body, half-sent requests and RST disconnects, a socket killed while idle in the pool, a refused port;
  * boundary: an idle kept connection is closed after BRIDGE_KEEPALIVE_IDLE_S (set to 2 s here); a pool connection idle past idle_s is
    not reused;
  * resend rule (positive / negative controls, with a scripted server that reads a request and then closes the socket without an
    answer): a POST on such a reused socket is NOT resent (the server counts it exactly once, MaybeDeliveredError is raised); a GET in
    the same situation IS resent once and answered; the pool's default idle limit (bridge limit minus 5 s, at least 1 s) discards an
    older socket instead of reusing it, and a younger one is reused (positive control);
  * concurrency: parallel calls through the pool; bursts of 16 parallel calls.
The basis of each numeric bound is written next to it.
"""
import http.client
import json
import os
import shutil
import socket
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
if len(sys.argv) < 2:
    sys.exit("usage: test_keepalive.py <temp dir>")
SCRATCH = Path(sys.argv[1])
shutil.rmtree(SCRATCH, ignore_errors=True)
SCRATCH.mkdir(parents=True)
HOME, APP, BR = SCRATCH / "home", SCRATCH / "app", SCRATCH / "bridge"
for _d in (HOME / ".claude" / "projects", APP / "claude-code-sessions"):
    _d.mkdir(parents=True, exist_ok=True)
PORT = 8897
os.environ.update(TEMP=str(SCRATCH), TMP=str(SCRATCH), BRIDGE_DIR=str(BR), BRIDGE_USER_HOME=str(HOME), CLAUDE_APP_DATA=str(APP),
                  BRIDGE_CLAUDE_DIR=str(HOME / ".claude"), CLAUDE_ACC_ROOT=str(HOME / ".claude-acc"), BRIDGE_TRASH_DIR=str(SCRATCH / "trash"),
                  CLAUDE_EXE=str(HOME / "no-claude.exe"), IFACE_META_FILE=str(SCRATCH / "claude_meta.json"), BRIDGE_PORT=str(PORT),
                  BRIDGE_HOST="127.0.0.1", IFACE_URL="http://127.0.0.1:9", BRIDGE_KEEPALIVE_IDLE_S="2")
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "web"))
import bridge_service as B  # noqa: E402
import bridge_pool  # noqa: E402

FAILS = []


def check(cond, what):
    print(("ok:   " if cond else "FAIL: ") + what)
    if not cond:
        FAILS.append(what)


class CountingServer(B.ExclusiveServer):
    accepted = 0

    def get_request(self):
        r = super().get_request()
        CountingServer.accepted += 1
        return r


srv = CountingServer(("127.0.0.1", PORT), B.Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
TOK = {"X-Bridge-Token": B.BRIDGE_TOKEN}
JSON_TOK = dict(TOK, **{"Content-Type": "application/json"})


def conn():
    return http.client.HTTPConnection("127.0.0.1", PORT, timeout=10)


def get(c, path, headers=TOK):
    c.request("GET", path, headers=headers)
    r = c.getresponse()
    return r.status, r.read(), r


def post(c, path, body, headers=JSON_TOK):
    c.request("POST", path, body=body, headers=headers)
    r = c.getresponse()
    return r.status, r.read(), r


# 1. several requests over ONE socket
base = CountingServer.accepted
c = conn()
codes = []
for _ in range(6):
    st, body, r = get(c, "/health", {})
    codes.append(st)
check(codes == [200] * 6, "6 x GET /health over one connection -> all 200")
check(CountingServer.accepted - base == 1, "...and the server accepted exactly 1 TCP connection (was 6 with HTTP/1.0)")
check(r.version == 11 and not r.will_close, "answers are HTTP/1.1 without Connection: close")
sock0 = c.sock

# 2. error answers keep the connection (403 bad token, 404 unknown path)
st, body, r = get(c, "/sessions", {"X-Bridge-Token": "wrong"})
check(st == 403 and not r.will_close and c.sock is sock0, "403 (bad token) on a GET keeps the connection")
st, body, r = get(c, "/no/such/path")
check(st == 404 and not r.will_close and c.sock is sock0, "404 unknown GET path keeps the connection")
st, body, r = post(c, "/no/such/path", b'{"a": 1}')
check(st == 404 and r.will_close, "404 on a POST that left its body unread closes the connection (else the body would be parsed as the next request)")
c.close()

# 3. unread body must not poison the next request on the same socket (raw pipelining)
s = socket.create_connection(("127.0.0.1", PORT), timeout=3)
payload = b"GET /health HTTP/1.1\r\nHost: 127.0.0.1:%d\r\n\r\n" % PORT
req = (b"POST /no/such/path HTTP/1.1\r\nHost: 127.0.0.1:%d\r\nX-Bridge-Token: %s\r\nContent-Length: %d\r\n\r\n"
       % (PORT, B.BRIDGE_TOKEN.encode(), len(payload))) + payload
s.sendall(req)
data = b""
try:
    while True:
        chunk = s.recv(65536)
        if not chunk:
            break
        data += chunk
except socket.timeout:
    pass
s.close()
check(data.count(b"HTTP/1.1 ") == 1 and b"Connection: close" in data, "body smuggled as a second request is NOT answered: 1 response + Connection: close")

# 4. a POST whose body is read (within the limit) keeps the connection; an oversize body closes it
c = conn()
st, body, r = post(c, "/accounts/active", json.dumps({"name": "nonexistent-acct"}).encode())
check(not r.will_close, "small JSON POST (body read) keeps the connection (status %d)" % st)
sock1 = c.sock
st, body, r = get(c, "/health", {})
check(st == 200 and c.sock is sock1, "...and the next GET reuses the same socket")
big = json.dumps({"name": "x" * 100000}).encode()
st, body, r = post(c, "/accounts/active", big)
check(r.will_close, "100 KB body (over the 10 KB limit) -> answered, then Connection: close (status %d)" % st)   # basis: _read_body(10000) for /accounts/* in bridge_service.py
c.close()

# 5. a big RESPONSE (2 MB) is delivered whole with a correct Content-Length, the connection stays usable
orig = B.sessions_list
B.sessions_list = lambda: (200, {"x": "a" * 2_000_000})
try:
    c = conn()
    st, body, r = get(c, "/sessions")
    check(st == 200 and len(json.loads(body)["x"]) == 2_000_000 and not r.will_close, "2 MB answer over keep-alive is complete")
    st, body, r = get(c, "/health", {})
    check(st == 200, "...and the connection serves the next request")
    c.close()
finally:
    B.sessions_list = orig

# 6. client disconnects: half a request, then a reset; the server stays healthy
for mode in ("half-body", "half-headers", "after-request"):
    s = socket.create_connection(("127.0.0.1", PORT), timeout=3)
    if mode == "half-body":
        s.sendall(b'POST /accounts/active HTTP/1.1\r\nHost: 127.0.0.1:%d\r\nX-Bridge-Token: %s\r\nContent-Length: 500\r\n\r\n{"na'
                  % (PORT, B.BRIDGE_TOKEN.encode()))
    elif mode == "half-headers":
        s.sendall(b"GET /health HTTP/1.1\r\nHost: 127.0.0.1")
    else:
        s.sendall(b"GET /health HTTP/1.1\r\nHost: 127.0.0.1:%d\r\n\r\n" % PORT)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, b"\x01\x00\x00\x00\x00\x00\x00\x00")     # RST on close
    s.close()
time.sleep(0.5)
c = conn()
st, body, r = get(c, "/health", {})
c.close()
check(st == 200, "server still answers after 3 abrupt client disconnects")

# 7. an idle kept connection is closed by the server after BRIDGE_KEEPALIVE_IDLE_S (2 s in this test)
c = conn()
get(c, "/health", {})
c.sock.settimeout(8)
t0 = time.time()
try:
    gone = c.sock.recv(1) == b""
except OSError:
    gone = True
dt = time.time() - t0
check(gone and 1.0 < dt < 6.0, "idle kept connection closed by the server after ~2 s (%.1f s)" % dt)   # basis: BRIDGE_KEEPALIVE_IDLE_S=2 (set above); 1..6 s = 0.5x..3x of it (the server's timeout fires once, within one poll)
c.close()

# 8. held connections do not block others (threaded)
held = [conn() for _ in range(5)]
for h in held:
    get(h, "/health", {})
t0 = time.time()
c = conn()
st, body, r = get(c, "/health", {})
c.close()
check(st == 200 and time.time() - t0 < 1.0, "5 idle held connections do not block a new request")   # basis: a blocked server would hold the new request for the 2 s idle timeout (BRIDGE_KEEPALIVE_IDLE_S=2); measured << 1 s
for h in held:
    h.close()

# 9. the web server's pool
base = CountingServer.accepted
pool = bridge_pool.BridgePool("http://127.0.0.1:%d" % PORT, max_idle=2, idle_s=10.0)
res = [pool.request("GET", "/health", None, {}, 5)[0] for _ in range(20)]
check(res == [200] * 20 and pool.stats["new"] == 1 and pool.stats["reused"] == 19 and CountingServer.accepted - base == 1,
      "pool: 20 sequential calls -> 1 TCP connection (%s)" % pool.stats)
st, body = pool.request("GET", "/sessions", None, {"X-Bridge-Token": "wrong"}, 5)
check(st == 403 and json.loads(body)["error"].startswith("forbidden"), "pool: a 403 is returned as a status, not raised")
st, body = pool.request("POST", "/accounts/active", json.dumps({"name": "nope"}).encode(), JSON_TOK, 5)
check(st in (200, 400, 404), "pool: POST with body works (%d)" % st)
out = []
ts = [threading.Thread(target=lambda: out.append(pool.request("GET", "/health", None, {}, 5)[0])) for _ in range(8)]
[t.start() for t in ts]
[t.join() for t in ts]
check(out == [200] * 8 and len(pool._idle) <= 2, "pool: 8 parallel calls ok, idle list bounded by max_idle (%d)" % len(pool._idle))

# 10. a socket that died while idle (bridge restart), forced past the staleness check: a GET is retried once on a fresh connection,
#     a POST is NOT (negative control: it raises MaybeDeliveredError instead of a possible double delivery)
pool.close_all()
pool.request("GET", "/health", None, {}, 5)
pool._idle[0][0].sock.shutdown(socket.SHUT_RDWR)          # the pool still thinks it is fine
real_alive = pool._alive
pool._alive = lambda conn_: True                          # force the race: the staleness check does not notice it
retries0 = pool.stats["stale_retries"]
st, body = pool.request("GET", "/health", None, {}, 5)
check(st == 200 and pool.stats["stale_retries"] == retries0 + 1, "pool: dead idle socket -> GET retried once on a fresh connection")
pool.request("GET", "/health", None, {}, 5)
pool._idle[-1][0].sock.shutdown(socket.SHUT_RDWR)
try:
    pool.request("POST", "/accounts/active", b'{"name": "nope"}', JSON_TOK, 5)
    check(False, "pool: POST on a dead reused socket is not resent")
except bridge_pool.MaybeDeliveredError as e:
    check(pool.stats["stale_retries"] == retries0 + 1 and pool.stats["not_resent"] == 1 and "not resent" in str(e),
          "pool: POST on a dead reused socket -> MaybeDeliveredError, not resent (%s)" % pool.stats)
pool._alive = real_alive
pool.close_all()
pool.request("GET", "/health", None, {}, 5)
pool._idle[0][0].sock.shutdown(socket.SHUT_RDWR)
st, _ = pool.request("GET", "/health", None, {}, 5)
check(st == 200, "pool: a socket that is visibly dead is dropped before use")
pool2 = bridge_pool.BridgePool("http://127.0.0.1:9", max_idle=2)
try:
    pool2.request("GET", "/health", None, {}, 2)
    check(False, "pool: refused connection raises")
except OSError as e:
    check(True, "pool: unreachable bridge raises %s (no silent fallback)" % type(e).__name__)
pool3 = bridge_pool.BridgePool("http://127.0.0.1:%d" % PORT, idle_s=0.2)
pool3.request("GET", "/health", None, {}, 5)
time.sleep(0.4)
pool3.request("GET", "/health", None, {}, 5)
check(pool3.stats == {"new": 2, "reused": 0, "stale_retries": 0, "not_resent": 0}, "pool: a connection idle longer than idle_s is not reused (%s)" % pool3.stats)
# default idle limit = BRIDGE_KEEPALIVE_IDLE_S (2 s here) - 5 s margin, at least 1 s -> 1 s
pool6 = bridge_pool.BridgePool("http://127.0.0.1:%d" % PORT)
check(pool6.idle_s == 1.0, "pool: default idle_s = max(1, bridge idle 2 s - 5 s) = 1 s (%.1f)" % pool6.idle_s)
pool6.request("GET", "/health", None, {}, 5)
pool6.request("GET", "/health", None, {}, 5)
check(pool6.stats["reused"] == 1, "pool: positive control - a socket younger than the limit is reused (%s)" % pool6.stats)
time.sleep(1.3)                                           # basis: 1.3 s > the 1 s default limit, < the bridge's own 2 s close
pool6.request("GET", "/health", None, {}, 5)
check(pool6.stats["new"] == 2 and pool6.stats["reused"] == 1 and pool6.stats["stale_retries"] == 0,
      "pool: a socket idle past the default limit is discarded before reuse, no stale retry needed (%s)" % pool6.stats)
pool6.close_all()

# 10b. scripted server: answers the FIRST request of a connection, then reads the second one and closes without answering
#      (the bridge died or closed the socket after reading the request). Counts every request it read, per method.
class ReadThenClose:
    def __init__(self):
        self.ls = socket.socket()
        self.ls.bind(("127.0.0.1", 0))
        self.ls.listen(8)
        self.port = self.ls.getsockname()[1]
        self.reads = {"GET": 0, "POST": 0}
        self.lock = threading.Lock()
        threading.Thread(target=self.loop, daemon=True).start()

    def loop(self):
        while True:
            try:
                c, _ = self.ls.accept()
            except OSError:
                return
            threading.Thread(target=self.conn, args=(c,), daemon=True).start()

    def read_request(self, f):
        line = f.readline()
        if not line:
            return None
        n = 0
        while True:
            h = f.readline()
            if h in (b"\r\n", b"\n", b""):
                break
            if h.lower().startswith(b"content-length:"):
                n = int(h.split(b":", 1)[1])
        if n:
            f.read(n)
        m = line.split(b" ", 1)[0].decode()
        with self.lock:
            self.reads[m] = self.reads.get(m, 0) + 1
        return m

    def conn(self, c):
        f = c.makefile("rb")
        try:
            if self.read_request(f) is None:
                return
            c.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nContent-Type: application/json\r\n\r\n{}")
            self.read_request(f)                          # read the second request, then close without an answer
        finally:
            f.close()
            c.close()


rc = ReadThenClose()
poolp = bridge_pool.BridgePool("http://127.0.0.1:%d" % rc.port, idle_s=10.0)
poolp.request("GET", "/first", None, {}, 5)              # opens the socket, answered, kept in the pool
before = dict(rc.reads)
try:
    poolp.request("POST", "/send", b'{"text": "hello"}', {"Content-Type": "application/json"}, 5)
    check(False, "resend rule: POST read by the server, socket closed -> not resent")
except bridge_pool.MaybeDeliveredError:
    time.sleep(0.2)
    check(rc.reads["POST"] - before.get("POST", 0) == 1 and poolp.stats["stale_retries"] == 0,
          "resend rule (negative control): POST read then socket closed -> server read it exactly once, NOT resent (%s, %s)" % (rc.reads, poolp.stats))
poolp.close_all()
poolg = bridge_pool.BridgePool("http://127.0.0.1:%d" % rc.port, idle_s=10.0)
poolg.request("GET", "/first", None, {}, 5)
g0 = rc.reads["GET"]
st, _ = poolg.request("GET", "/second", None, {}, 5)
check(st == 200 and rc.reads["GET"] - g0 == 2 and poolg.stats["stale_retries"] == 1,
      "resend rule (positive control): GET in the same situation is resent once on a fresh connection and answered (%s, %s)" % (rc.reads, poolg.stats))
poolg.close_all()
rc.ls.close()
pool.close_all()
pool3.close_all()

# 11. burst: the default pool keeps enough idle sockets for a page opening (16 parallel calls), 5 rounds -> far fewer than 80 connections
base = CountingServer.accepted
pool4 = bridge_pool.BridgePool("http://127.0.0.1:%d" % PORT)
check(pool4.max_idle >= 16, "pool: default max_idle >= 16")   # basis: web/bridge_pool.py default max_idle=16 = the parallel calls of one page opening; with 4, most burst calls opened a new socket
for _ in range(5):
    ts = [threading.Thread(target=lambda: pool4.request("GET", "/health", None, {}, 5)) for _ in range(16)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    time.sleep(0.1)
check(CountingServer.accepted - base <= 24, "pool: 5 bursts x 16 parallel calls -> %d new TCP connections (<= 24)" % (CountingServer.accepted - base))   # basis: with max_idle=16 one burst needs <= 16 sockets and later bursts reuse them; 24 leaves room for a few stale-socket replacements, far below 80 (no reuse)
pool4.close_all()

# 12. stats line: counts only, rotating file, deltas since the last line
LOGF = SCRATCH / "logs" / "bridge_pool.log"
pool5 = bridge_pool.BridgePool("http://127.0.0.1:%d" % PORT, stats_log=str(LOGF), stats_every_s=0.3)
for _ in range(4):
    pool5.request("GET", "/health", None, {"X-Bridge-Token": "secret-token-xyz"}, 5)
time.sleep(0.4)
pool5.request("GET", "/health", None, {}, 5)
pool5.close_all()
txt = LOGF.read_text(encoding="utf-8") if LOGF.exists() else ""
check("new=1 reused=4" in txt and "peak_in_use=1" in txt, "pool stats: a line with new/reused/stale_retries/errors/peak/idle was written (%r)" % txt.strip()[:160])
check("secret-token-xyz" not in txt and "/health" not in txt, "pool stats: no tokens or paths in the log")
lg = pool5._stats_logger.handlers[0]
check(lg.maxBytes == 256 * 1024 and lg.backupCount == 2, "pool stats: rotating handler 256 KB x 2")   # basis: mirrors RotatingFileHandler(maxBytes=256 KB, backupCount=2) in web/bridge_pool.py
lg.close()
pool5._stats_logger.removeHandler(lg)

srv.shutdown()
srv.server_close()
print(("FAILED: %d" % len(FAILS)) if FAILS else "OK")
sys.exit(1 if FAILS else 0)
