"""Keep-alive connection pool for the web server -> PilothouseAI bridge calls.

Why: every bridge call used to be a new TCP connection (urllib closes it, the bridge spoke HTTP/1.0); at ~1.7 calls/s the loopback
TIME_WAIT sockets piled up (Windows ephemeral ports can run out). The bridge now speaks HTTP/1.1 keep-alive; this pool reuses sockets.

Design: a small stack of idle http.client connections (thread-safe, the web server calls from worker threads).
Stale sockets are avoided at the source: an idle connection older than idle_s (default: the bridge's BRIDGE_KEEPALIVE_IDLE_S minus a
5 s safety margin, at least 1 s, so the pool drops it before the bridge would close it) or one the bridge has closed (the socket is
readable = EOF) is discarded before reuse.
Resend rule: a request that met a dead REUSED socket is repeated ONCE on a fresh connection only when it is idempotent (GET / HEAD).
A non-idempotent request (POST, PUT, PATCH, DELETE) is never resent once the pool started writing it: the bridge may have read it
(e.g. a message for a Claude session) and a resend could deliver it twice. MaybeDeliveredError is raised instead and logged.
A fresh connection never retries here: _bridge_call (claude_bridge.py) owns the retry policy. Nothing is swallowed: a failure is raised.
"""
import http.client
import logging
import logging.handlers
import os
import select
import threading
import time
import urllib.parse
from pathlib import Path

# One stats line every STATS_EVERY_S seconds (counts only) to STATS_LOG; BRIDGE_POOL_STATS_S=0 turns the line off.
STATS_LOG = os.environ.get("BRIDGE_POOL_LOG") or str(Path(os.environ.get("WEB_SIMPLE_DATA_DIR") or Path(__file__).resolve().parent) / "logs" / "bridge_pool.log")
STATS_EVERY_S = float(os.environ.get("BRIDGE_POOL_STATS_S") or "600")
_STALE_ERRORS = (http.client.RemoteDisconnected, ConnectionResetError, ConnectionAbortedError, BrokenPipeError)
IDEMPOTENT = ("GET", "HEAD")
SAFETY_MARGIN_S = 5.0          # a pooled socket is dropped this long before the bridge's own idle limit would close it
log = logging.getLogger("uvicorn.error")


def default_idle_s():
    """Pool idle limit: BRIDGE_KEEPALIVE_IDLE_S (the bridge's, default 30) minus SAFETY_MARGIN_S, at least 1 s."""
    try:
        bridge_idle = float(os.environ.get("BRIDGE_KEEPALIVE_IDLE_S") or "30")
    except ValueError:
        bridge_idle = 30.0
    return max(1.0, bridge_idle - SAFETY_MARGIN_S)


class MaybeDeliveredError(ConnectionError):
    """A non-idempotent request failed on a reused socket after it was (partly) written: the bridge may have received it. Not resent."""


class BridgePool:
    def __init__(self, base_url, max_idle=16, idle_s=None, stats_log=None, stats_every_s=None):
        u = urllib.parse.urlparse(base_url)
        self.host, self.port = u.hostname, u.port or 80
        self.max_idle = max_idle
        self.idle_s = default_idle_s() if idle_s is None else idle_s
        self._idle = []                                  # [(conn, last_used)], most recently used last
        self._lock = threading.Lock()
        self.stats = {"new": 0, "reused": 0, "stale_retries": 0, "not_resent": 0}
        self._in_use = 0
        self._peak = 0                                   # most simultaneous calls since the last stats line
        self._errors = 0
        self._stats_every_s = STATS_EVERY_S if stats_every_s is None else stats_every_s
        self._stats_log = stats_log if self._stats_every_s > 0 else None     # file path, or None = no stats line (tests, or stats_every_s=0)
        self._stats_logger = None
        self._log_lock = threading.Lock()
        self._last_stats = (time.monotonic(), dict(self.stats), 0)

    def _log_stats(self, force=False):
        """One line every STATS_EVERY_S (counts only, no paths / headers / bodies), rotating file (256 KB x 2). Called from request()."""
        now = time.monotonic()
        t0, s0, e0 = self._last_stats
        if not self._stats_log or (not force and now - t0 < self._stats_every_s):
            return
        with self._lock:
            if not force and now - self._last_stats[0] < self._stats_every_s:      # another thread logged meanwhile
                return
            cur = dict(self.stats)
            line = "pool %.0fs: new=%d reused=%d stale_retries=%d errors=%d peak_in_use=%d idle=%d" % (
                now - t0, cur["new"] - s0["new"], cur["reused"] - s0["reused"], cur["stale_retries"] - s0["stale_retries"],
                self._errors - e0, self._peak, len(self._idle))
            self._last_stats, self._peak = (now, cur, self._errors), self._in_use
        try:
            with self._log_lock:                         # one logger / handler per pool, created once
                if self._stats_logger is None:
                    os.makedirs(os.path.dirname(self._stats_log), exist_ok=True)
                    lg = logging.getLogger("bridge_pool.%d" % id(self))
                    lg.propagate = False
                    lg.setLevel(logging.INFO)
                    h = logging.handlers.RotatingFileHandler(self._stats_log, maxBytes=256 * 1024, backupCount=2, encoding="utf-8")
                    h.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
                    lg.addHandler(h)
                    self._stats_logger = lg
            self._stats_logger.info(line)
        except Exception as e:                           # best-effort: a stats failure must never fail a request; loud once per interval on the web server's own log
            logging.getLogger("uvicorn.error").warning("bridge pool stats log %s unusable: %s: %s", self._stats_log, type(e).__name__, e)

    @staticmethod
    def _alive(conn):
        """False when the peer has closed the idle socket (it is readable: EOF or stray data) or the socket is gone."""
        s = conn.sock
        if s is None:
            return False
        try:
            readable, _, _ = select.select([s], [], [], 0)
        except (OSError, ValueError):
            return False
        return not readable

    def _take(self):
        now = time.monotonic()
        while True:
            with self._lock:
                if not self._idle:
                    break
                conn, last = self._idle.pop()
            if now - last <= self.idle_s and self._alive(conn):
                self._count("reused")
                return conn, True
            conn.close()
        self._count("new")
        return http.client.HTTPConnection(self.host, self.port), False

    def _count(self, key):
        with self._lock:                                 # request threads run in parallel (asyncio.to_thread)
            self.stats[key] += 1

    def _give(self, conn):
        with self._lock:
            self._idle.append((conn, time.monotonic()))
            extra = self._idle[:-self.max_idle] if len(self._idle) > self.max_idle else []
            del self._idle[:len(extra)]
        for c, _ in extra:
            c.close()

    def close_all(self):
        with self._lock:
            idle, self._idle = self._idle, []
        for c, _ in idle:
            c.close()

    def request(self, method, path, body=None, headers=None, timeout=30):
        """-> (status, body bytes). Raises OSError / http.client.HTTPException on failure (the connection is closed then)."""
        with self._lock:
            self._in_use += 1
            self._peak = max(self._peak, self._in_use)
        try:
            return self._request(method, path, body, headers, timeout)
        except BaseException:
            with self._lock:
                self._errors += 1
            raise
        finally:
            with self._lock:
                self._in_use -= 1
            self._log_stats()

    def _request(self, method, path, body, headers, timeout):
        for attempt in (0, 1):
            conn, reused = self._take()
            try:
                conn.timeout = timeout
                if conn.sock is not None:
                    conn.sock.settimeout(timeout)
                conn.request(method, path, body=body, headers=headers or {})
                resp = conn.getresponse()
                data = resp.read()
            except _STALE_ERRORS as e:
                conn.close()
                if reused and method.upper() not in IDEMPOTENT:
                    self._count("not_resent")
                    self.close_all()                    # the others are probably dead too (bridge restart)
                    log.warning("bridge pool: %s %s failed on a reused connection after it was sent (%s: %s); NOT resent, it may have been delivered",
                                method, path.split("?")[0], type(e).__name__, e)
                    raise MaybeDeliveredError("%s %s may have been delivered to the bridge; not resent (%s: %s)"
                                              % (method, path.split("?")[0], type(e).__name__, e)) from e
                if reused and attempt == 0:
                    self._count("stale_retries")
                    self.close_all()                    # the others are probably dead too (bridge restart)
                    continue
                raise
            except BaseException:
                conn.close()
                raise
            if resp.will_close:
                conn.close()
            else:
                self._give(conn)
            return resp.status, data
        raise AssertionError("unreachable")
