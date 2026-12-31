"""console_host.py - owns ONE console claude.exe so that the bridge service can be restarted (or die) without touching it.

  python console_host.py <spec.json>

Started by the bridge (host_client.launch_host) OUTSIDE the bridge's job object (CREATE_BREAKAWAY_FROM_JOB, with a WMI fallback), so
a bridge crash / restart / kill leaves the host, claude.exe and every command claude started (builds, background shells) alive.
The host puts claude.exe into ITS OWN job object (KILL_ON_JOB_CLOSE): claude and its children end only when the host itself ends
(on purpose: op "shutdown"/"kill", or the host being killed).

What it does
  * reads claude's stdout and stderr continuously (never blocks claude), every line gets a number n and is appended to
    <hosts_dir>\\<cli>.events.jsonl (rotated at log_max_mb, one old segment kept) and to a small in-memory ring;
    lines the bridge wrote to claude's stdin are logged as well (s="i"), so a bridge that attaches later can rebuild its state by replay;
  * serves 127.0.0.1:<port> (JSON lines, first line must be {"op":"attach","token":...,"from":n}); the token is random, per host,
    kept in <hosts_dir>\\<cli>.json (the registry) next to host_pid, claude_pid, port, started, account;
  * ops from the bridge: in {l}, close_stdin, kill, shutdown, status, ping.
Records: {"n","t","s":"o"|"e"|"i"|"x","l"}  (o = claude stdout, e = stderr, i = stdin line, x = claude exited, l = exit code).
Stdlib only. A failing log write (disk full) never stops the host: the ring keeps serving, status says log_ok=false.
"""
import ctypes
import hmac
import json
import os
import secrets
import socket
import subprocess
import sys
import threading
import time
import traceback
from collections import deque
from ctypes import wintypes

import atomicio

RING_BYTES = 8 * 1024 * 1024
LINGER_AFTER_EXIT = 6 * 3600       # claude ended: keep serving this long so a bridge that is down can still read the end (then exit)


def make_job():
    """Job object with KILL_ON_JOB_CLOSE: this host holds the only handle, so claude + its children end when the host ends."""
    try:
        k = ctypes.windll.kernel32
        k.CreateJobObjectW.restype = wintypes.HANDLE
        k.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        k.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        k.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        k.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]

        class Basic(ctypes.Structure):
            _fields_ = [("a", ctypes.c_int64), ("b", ctypes.c_int64), ("LimitFlags", wintypes.DWORD), ("c", ctypes.c_size_t),
                        ("d", ctypes.c_size_t), ("e", wintypes.DWORD), ("f", ctypes.c_size_t), ("g", wintypes.DWORD), ("h", wintypes.DWORD)]

        class Io(ctypes.Structure):
            _fields_ = [(n, ctypes.c_uint64) for n in "abcdef"]

        class Ext(ctypes.Structure):
            _fields_ = [("Basic", Basic), ("Io", Io), ("p", ctypes.c_size_t), ("j", ctypes.c_size_t), ("pp", ctypes.c_size_t), ("pj", ctypes.c_size_t)]

        job = k.CreateJobObjectW(None, None)
        info = Ext()
        info.Basic.LimitFlags = 0x2000
        if job and k.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
            return job
    except Exception:
        pass
    return None


class Host:
    def __init__(self, spec):
        self.spec = spec
        self.cli = spec["cli_id"]
        self.dir = spec["hosts_dir"]
        os.makedirs(self.dir, exist_ok=True)
        self.log_path = os.path.join(self.dir, self.cli + ".events.jsonl")
        self.reg_path = os.path.join(self.dir, self.cli + ".json")
        self.max_log = int(float(spec.get("log_max_mb", 48)) * 1024 * 1024)
        self.token = secrets.token_hex(24)
        self.cond = threading.Condition()
        self.n = 0
        self.ring = deque()            # (n, size, text)
        self.ring_bytes = 0
        self.log_ok = True
        self.log_err = ""
        self.log_f = None
        self.log_size = 0
        self.exit_code = None
        self.exited_at = None
        self.stop = False
        self.wlock = threading.Lock()
        self.slock = threading.Lock()
        self.started = int(time.time())
        self.last_event = 0.0
        self.job = None
        self.proc = None
        self.clients = 0
        self._open_log(fresh=True)

    def hlog(self, msg):
        """Host's own diagnostics file <cli>.host.log (best effort, never raises, capped)."""
        try:
            p = os.path.join(self.dir, self.cli + ".host.log")
            if os.path.exists(p) and os.path.getsize(p) > 256 * 1024:
                return
            with open(p, "a", encoding="utf-8") as f:
                f.write("%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg))
        except Exception:
            pass

    # ---------------- log ----------------
    def _open_log(self, fresh=False):
        try:
            if fresh:                                      # a new claude process = a new numbering: never mix with an older host's records
                for old in (self.log_path + ".1",):
                    try:
                        os.remove(old)
                    except OSError:
                        pass
            self.log_f = open(self.log_path, "wb" if fresh else "ab")
            self.log_size = self.log_f.tell()
            self.log_ok = True
        except OSError as e:
            self.log_f, self.log_ok, self.log_err = None, False, str(e)[:200]

    def _rotate(self):
        try:
            self.log_f.close()
            old = self.log_path + ".1"
            if os.path.exists(old):
                os.remove(old)
            os.replace(self.log_path, old)
        except OSError:
            pass
        self._open_log()

    def append(self, s, line):
        """Add one record (never raises)."""
        try:
            with self.cond:
                self.n += 1
                self.last_event = time.time()
                text = json.dumps({"n": self.n, "t": round(self.last_event, 3), "s": s, "l": line}, ensure_ascii=False)
                size = len(text) + 1
                self.ring.append((self.n, size, text))
                self.ring_bytes += size
                while self.ring_bytes > RING_BYTES and len(self.ring) > 1:
                    _, sz, _ = self.ring.popleft()
                    self.ring_bytes -= sz
                if self.log_f is None and time.time() - getattr(self, "_log_retry", 0) > 30:
                    self._log_retry = time.time()
                    self._open_log()                       # disk may have room again
                if self.log_f is not None:
                    try:
                        self.log_f.write(text.encode("utf-8", "replace") + b"\n")
                        self.log_f.flush()
                        self.log_size += size
                        self.log_ok = True
                        if self.log_size > self.max_log:
                            self._rotate()
                    except (OSError, ValueError) as e:
                        self.log_ok, self.log_err = False, str(e)[:200]
                        try:
                            self.log_f.close()
                        except Exception:
                            pass
                        self.log_f = None
                self.cond.notify_all()
        except MemoryError:
            with self.cond:                                # drop the oldest ring entries and go on
                for _ in range(len(self.ring) // 2):
                    self.ring.popleft()
                self.ring_bytes = sum(x[1] for x in self.ring)
        except Exception:
            pass

    def ring_from(self, pos, limit=500):
        """([(n, text)] with n >= pos from the ring, first n still in the ring)."""
        with self.cond:
            first = self.ring[0][0] if self.ring else self.n + 1
            if pos < first:
                return [], first
            return [(n, t) for n, _, t in self.ring if n >= pos][:limit], first

    def iter_log(self, pos, below):
        """(n, text) from the log files with pos <= n < below, in order, read sequentially."""
        for path in (self.log_path + ".1", self.log_path):
            try:
                with open(path, "rb") as f:
                    for raw in f:
                        try:
                            n = json.loads(raw).get("n", 0)
                        except ValueError:
                            continue
                        if n >= below:
                            return
                        if n >= pos:
                            yield n, raw.decode("utf-8", "replace").strip()
            except OSError:
                continue

    # ---------------- claude ----------------
    def start_claude(self):
        sp = self.spec
        env = sp.get("env") or None
        self.proc = subprocess.Popen(sp["argv"], cwd=sp.get("cwd") or None, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     env=env, creationflags=0x08000000 | 0x00000200)
        self.job = make_job()
        if self.job:
            try:
                ctypes.windll.kernel32.AssignProcessToJobObject(self.job, wintypes.HANDLE(int(self.proc._handle)))
            except Exception:
                pass
        for stream, tag in ((self.proc.stdout, "o"), (self.proc.stderr, "e")):
            threading.Thread(target=self._read, args=(stream, tag), daemon=True).start()
        threading.Thread(target=self._wait, daemon=True).start()

    def _read(self, stream, tag):
        buf = b""
        while True:
            try:
                chunk = stream.read1(65536)
            except (OSError, ValueError):
                break
            if not chunk:
                break
            buf += chunk
            while b"\n" in buf:
                raw, buf = buf.split(b"\n", 1)
                line = raw.decode("utf-8", "replace").rstrip("\r")
                if line:
                    self.append(tag, line)
        if buf.strip():
            self.append(tag, buf.decode("utf-8", "replace").rstrip("\r"))

    def _wait(self):
        code = self.proc.wait()
        time.sleep(0.5)                                     # let the readers drain the pipes
        self.exit_code, self.exited_at = code, time.time()
        self.append("x", str(code))

    def write_stdin(self, line):
        with self.wlock:
            self.proc.stdin.write(line.encode("utf-8") + b"\n")
            self.proc.stdin.flush()
        self.append("i", line)

    def kill_claude(self):
        killed = False
        if self.job:
            try:
                ctypes.windll.kernel32.TerminateJobObject(self.job, 1)
                killed = True
            except Exception:
                pass
        if not killed and self.proc and self.proc.poll() is None:
            subprocess.run(["taskkill", "/PID", str(self.proc.pid), "/T", "/F"], capture_output=True, creationflags=0x08000000)

    # ---------------- registry ----------------
    def write_registry(self, port):
        reg = {"cli_id": self.cli, "local_id": self.spec.get("local_id"), "host_pid": os.getpid(), "claude_pid": self.proc.pid, "port": port,
               "token": self.token, "started": self.started, "account": self.spec.get("account"), "exe": self.spec["argv"][0],
               "no_instructions": bool(self.spec.get("no_instructions"))}
        atomicio.write_json(self.reg_path, reg, indent=None, ensure_ascii=True)   # unique temp file, replace retried on a sharing violation

    def drop_registry(self):
        for p in (self.reg_path, self.reg_path + ".tmp"):
            try:
                os.remove(p)
            except OSError:
                pass

    def status(self):
        alive = self.proc is not None and self.proc.poll() is None
        return {"m": "status", "cli_id": self.cli, "host_pid": os.getpid(), "claude_pid": self.proc.pid if self.proc else None, "alive": alive,
                "exit_code": self.exit_code, "n": self.n, "last_event": self.last_event, "started": self.started, "clients": self.clients,
                "log_ok": self.log_ok, "log_err": self.log_err, "log_bytes": self.log_size, "ring_bytes": self.ring_bytes}

    # ---------------- IPC ----------------
    def serve(self):
        srv = socket.socket()
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1) if hasattr(socket, "SO_EXCLUSIVEADDRUSE") else None
        srv.bind(("127.0.0.1", 0))
        srv.listen(8)
        self.port = srv.getsockname()[1]
        self.write_registry(self.port)
        while not self.stop:
            try:
                c, _ = srv.accept()
            except OSError:
                time.sleep(0.2)
                continue
            threading.Thread(target=self._client, args=(c,), daemon=True).start()

    def _send(self, c, obj):
        self._lines(c, [json.dumps(obj, ensure_ascii=False)])

    def _client(self, c):
        try:
            c.settimeout(10)
            f = c.makefile("rb")
            first = json.loads(f.readline(65536) or b"{}")
            if not hmac.compare_digest(str(first.get("token", "")).encode(), self.token.encode()):
                c.close()
                return
            c.settimeout(None)
            if first.get("op") == "status":
                self._send(c, self.status())
                c.close()
                return
            if first.get("op") != "attach":
                c.close()
                return
            pos = max(1, int(first.get("from") or 1))
            self._send(c, {"m": "hello", "cli_id": self.cli, "local_id": self.spec.get("local_id"), "host_pid": os.getpid(), "claude_pid": self.proc.pid,
                           "n": self.n, "exit_code": self.exit_code, "started": self.started})
        except Exception:
            self.hlog('attach: ' + traceback.format_exc())
            try:
                c.close()
            except OSError:
                pass
            return
        self.clients += 1
        dead = threading.Event()
        threading.Thread(target=self._sender, args=(c, pos, dead), daemon=True).start()
        try:
            while not dead.is_set():
                raw = f.readline(8 * 1024 * 1024)
                if not raw:
                    break
                try:
                    o = json.loads(raw)
                except ValueError:
                    continue
                self._command(c, o)
        except Exception:
            if not isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):      # a bridge going away is normal
                self.hlog('client loop: ' + traceback.format_exc())
        finally:
            dead.set()
            self.clients -= 1
            with self.cond:
                self.cond.notify_all()
            try:
                c.close()
            except OSError:
                pass

    def _command(self, c, o):
        op = o.get("op")
        try:
            if op == "in":
                self.write_stdin(str(o.get("l") or ""))
            elif op == "close_stdin":
                with self.wlock:
                    self.proc.stdin.close()
            elif op == "kill":
                self.kill_claude()
            elif op == "status":
                self._send(c, self.status())
            elif op == "ping":
                self._send(c, {"m": "pong"})
            elif op == "shutdown":
                self.kill_claude()
                self.stop = True
                self.drop_registry()
                os._exit(0)
        except (OSError, ValueError) as e:
            try:
                self._send(c, {"m": "error", "op": op, "msg": str(e)[:200]})
            except OSError:
                pass

    def _lines(self, c, texts):
        data = ("\n".join(texts) + "\n").encode("utf-8")
        with self.slock:                                   # the sender thread and the command thread share one socket
            c.sendall(data)

    def _sender(self, c, pos, dead):
        try:
            while not dead.is_set():
                recs, first = self.ring_from(pos)
                if pos < first:                              # behind the ring: read the log files, then continue from the ring
                    batch, size = [], 0
                    for n, t in self.iter_log(pos, first):
                        batch.append(t)
                        size += len(t)
                        pos = n + 1
                        if len(batch) >= 500 or size > 4 * 1024 * 1024:
                            self._lines(c, batch)
                            batch, size = [], 0
                        if dead.is_set():
                            return
                    if batch:
                        self._lines(c, batch)
                    if pos < first:                          # the log does not reach back (disk problem or rotated away)
                        self._send(c, {"m": "gap", "from": pos, "to": first})
                        pos = first
                    continue
                if not recs:
                    with self.cond:
                        self.cond.wait(timeout=5)
                        idle = self.n + 1 <= pos
                    if idle:
                        self._send(c, {"m": "hb", "n": self.n})   # heartbeat: also detects a vanished client
                    continue
                self._lines(c, [t for _, t in recs])
                pos = recs[-1][0] + 1
        except (OSError, ValueError):
            pass
        except BaseException:
            self.hlog("sender crashed: " + traceback.format_exc())
        finally:
            dead.set()
            try:
                c.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


def main():
    spec_path = sys.argv[1]
    with open(spec_path, "r", encoding="utf-8") as f:
        spec = json.load(f)
    try:
        os.remove(spec_path)                              # the spec carries the environment: do not leave it behind
    except OSError:
        pass
    h = Host(spec)
    try:
        h.start_claude()
    except Exception as e:
        try:
            with open(os.path.join(h.dir, h.cli + ".hosterr.txt"), "w", encoding="utf-8") as f:
                f.write("%s: %s" % (type(e).__name__, e))
        except OSError:
            pass
        h.append("e", "host could not start claude: %s: %s" % (type(e).__name__, e))
        h.append("x", "-1")
        h.exit_code = -1
        h.proc = None
        return 1
    threading.Thread(target=h.serve, daemon=True).start()
    while True:
        time.sleep(2)
        if h.exited_at and time.time() - h.exited_at > LINGER_AFTER_EXIT:
            break
    h.drop_registry()
    return 0


if __name__ == "__main__":
    sys.exit(main())
