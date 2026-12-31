"""loadguard.py - keeps the bridge answering when the PC is at 100 % CPU.

The problem: the web server gives up on an answer after 30 s and asks again, but the bridge went on computing the answer nobody waited for. The same
question was computed many times in parallel, all handler slots filled up and even /health was refused.

  SingleFlight.run()  identical GETs that overlap share ONE computation and one serialised body. A GET that arrives after a finished POST never joins a
                      computation started before that POST (bump()), so a page always sees its own change. At most `gate` computations per kind run at
                      once; a request whose client has gone is dropped while it waits, unless somebody else waits for the same answer.
  client_gone()       True when the peer has closed the socket.
  raise_priority()    OPT-IN ([bridge] raise_priority = true -> BRIDGE_RAISE_PRIORITY=1, default off): the bridge process runs above normal priority, so at
                      100 % CPU it is served first; the console processes it starts then run below normal (child_priority_flag()).
Python standard library only.
"""
import os
import re
import select
import socket
import threading

ABOVE_NORMAL_PRIORITY_CLASS = 0x8000
BELOW_NORMAL_PRIORITY_CLASS = 0x4000
POLL_S = 0.5                                             # how often a waiting request looks whether its client is still there
GATE = max(2, os.cpu_count() or 2)                       # computations of one kind at once: more than the CPU cores cannot help

_ID = r"[^/]+"
_SHARED = [("sessions", "/sessions"), ("limit_retry", "/limit_retry"), ("limits", "/limits"), ("spawn", "/spawn"), ("search", "/search"),
           ("page", "/thread/%s/page" % _ID), ("thread", "/thread/%s" % _ID), ("bgtasks", "/bgtasks/%s" % _ID), ("subagents", "/subagents/%s" % _ID),
           ("subagent", "/subagent/%s/%s" % (_ID, _ID)), ("checklist", "/checklist/%s" % _ID), ("assets", "/assets/%s" % _ID),
           ("image_hints", "/image_hints/%s" % _ID)]
_SHARED = [(k, re.compile(p)) for k, p in _SHARED]


def priority_enabled():
    return os.environ.get("BRIDGE_RAISE_PRIORITY", "").strip().lower() in ("1", "true", "yes", "on")


def child_priority_flag():
    """creationflags bit for the processes the bridge starts: BELOW_NORMAL only while the bridge itself runs above normal (otherwise 0 = unchanged)."""
    return BELOW_NORMAL_PRIORITY_CLASS if priority_enabled() else 0


def shared_kind(path):
    """The kind of a read-only route whose overlapping identical requests may share one answer; None = always run on its own."""
    for kind, rx in _SHARED:
        if rx.fullmatch(path):
            return kind
    return None


def client_gone(sock):
    try:
        readable, _, _ = select.select([sock], [], [], 0)
        return bool(readable) and sock.recv(1, socket.MSG_PEEK) == b""
    except (BlockingIOError, TimeoutError):
        return False
    except (OSError, ValueError):
        return True


class _Flight:
    __slots__ = ("done", "result", "error", "waiters")

    def __init__(self):
        self.done, self.result, self.error, self.waiters = threading.Event(), None, None, 0


class SingleFlight:
    def __init__(self, gate=GATE):
        self._lock = threading.Lock()
        self._flights = {}
        self._gates = {}
        self._gate_n = gate
        self._gen = 0
        self.stats = {"computed": 0, "joined": 0, "dropped": 0}

    def generation(self):
        return self._gen

    def bump(self):
        """A write has finished: later requests must not join a computation that started before it."""
        with self._lock:
            self._gen += 1

    def _abandon(self, key, f):
        """The leader's client has gone: give up only when nobody else waits for this answer (decided under the lock, so nobody can join meanwhile)."""
        with self._lock:
            if f.waiters:
                return False
            self._flights.pop(key, None)
            self.stats["dropped"] += 1
            return True

    def run(self, kind, ident, compute, gone):
        """-> compute()'s result, own or shared; None when the client has gone and nothing has to be sent. compute()'s exception reaches every waiter."""
        with self._lock:
            key = (self._gen, ident)
            f = self._flights.get(key)
            leader = f is None
            if leader:
                f = self._flights[key] = _Flight()
                gate = self._gates.setdefault(kind, threading.BoundedSemaphore(self._gate_n))
            else:
                f.waiters += 1
                self.stats["joined"] += 1
        if not leader:
            while not f.done.wait(POLL_S):
                if gone():
                    with self._lock:
                        f.waiters -= 1
                        self.stats["dropped"] += 1
                    return None
            if f.error is not None:
                raise RuntimeError("shared request failed: %s: %s" % (type(f.error).__name__, f.error))
            return f.result
        held = False
        try:
            while not held:
                held = gate.acquire(timeout=POLL_S)
                if gone() and self._abandon(key, f):
                    return None
            with self._lock:
                self.stats["computed"] += 1
            f.result = compute()
            return f.result
        except BaseException as e:
            f.error = e
            raise
        finally:
            if held:
                gate.release()
            with self._lock:
                if self._flights.get(key) is f:
                    del self._flights[key]
            f.done.set()


def raise_priority(log=None):
    """Own process -> ABOVE_NORMAL. Never raises. Children started without a priority flag become NORMAL (Windows inherits only idle / below normal)."""
    if os.name != "nt":
        return False
    try:
        import ctypes
        from ctypes import wintypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.GetCurrentProcess.restype = wintypes.HANDLE
        k.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        ok = bool(k.SetPriorityClass(k.GetCurrentProcess(), ABOVE_NORMAL_PRIORITY_CLASS))
        err = "" if ok else " (error %d)" % ctypes.get_last_error()
    except Exception as e:
        ok, err = False, " (%s: %s)" % (type(e).__name__, e)
    if log:
        log("process priority: %s%s" % ("above normal" if ok else "NOT raised", err))
    return ok
