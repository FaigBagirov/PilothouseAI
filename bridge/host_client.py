"""host_client.py - the bridge's side of the console hosts (see console_host.py).

  launch_host(...)   start a host DETACHED from the bridge's job object and return its registry entry
  list_registry(dir) registry entries (state\\hosts\\<cli>.json) of hosts that are still alive
  HostProc           Popen-like facade (pid, poll, wait, stdin.write/close, kill) over one host connection; the stream of records
                     (n, t, s, line) is read with items(); a dropped connection is re-established from the next record number
  mem_status() / disk_free()   low-memory and disk-full guards (GlobalMemoryStatusEx / shutil.disk_usage)
Stdlib only.
"""
import ctypes
import json
import os
import queue
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path

import blog
import privfile

CREATE_NO_WINDOW = 0x08000000
DETACHED_PROCESS = 0x00000008
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_BREAKAWAY_FROM_JOB = 0x01000000
BELOW_NORMAL_PRIORITY_CLASS = 0x00004000


def _child_priority():
    """Only when the bridge runs above normal priority ([bridge] raise_priority = true) the consoles it starts run below normal; otherwise 0 = unchanged."""
    return BELOW_NORMAL_PRIORITY_CLASS if os.environ.get("BRIDGE_RAISE_PRIORITY", "").strip().lower() in ("1", "true", "yes", "on") else 0


# ---------------------------------------------------------------- guards
class _MemStatus(ctypes.Structure):
    _fields_ = [("dwLength", wintypes.DWORD), ("dwMemoryLoad", wintypes.DWORD), ("ullTotalPhys", ctypes.c_uint64),
                ("ullAvailPhys", ctypes.c_uint64), ("ullTotalPageFile", ctypes.c_uint64), ("ullAvailPageFile", ctypes.c_uint64),
                ("ullTotalVirtual", ctypes.c_uint64), ("ullAvailVirtual", ctypes.c_uint64), ("ullAvailExtendedVirtual", ctypes.c_uint64)]


def mem_status():
    """{"free_commit_mb", "total_commit_mb", "free_phys_mb"} from GlobalMemoryStatusEx (ullAvailPageFile = free COMMIT, the number that
    runs out first when many consoles are open). Env BRIDGE_FAKE_FREE_COMMIT_MB overrides the free commit (tests)."""
    out = {"free_commit_mb": None, "total_commit_mb": None, "free_phys_mb": None}
    try:
        m = _MemStatus()
        m.dwLength = ctypes.sizeof(m)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
            out = {"free_commit_mb": int(m.ullAvailPageFile // 1048576), "total_commit_mb": int(m.ullTotalPageFile // 1048576),
                   "free_phys_mb": int(m.ullAvailPhys // 1048576)}
    except Exception:
        pass
    fake = os.environ.get("BRIDGE_FAKE_FREE_COMMIT_MB")
    if fake:
        try:
            out["free_commit_mb"] = int(fake)
        except ValueError:
            pass
    return out


def min_free_commit_mb():
    try:
        return int(os.environ.get("BRIDGE_MIN_FREE_COMMIT_MB", "2048"))
    except ValueError:
        return 2048


def memory_guard():
    """(ok, message): False when the free commit charge is under the limit (default 2048 MB). Only new consoles are refused."""
    ms = mem_status()
    free = ms["free_commit_mb"]
    if free is not None and free < min_free_commit_mb():
        return False, ("the computer is almost out of memory (free commit %d MB, limit %d MB): a new console is not started, running ones are untouched. "
                       "Free memory (close programs, restart a leaking service) and try again." % (free, min_free_commit_mb()))
    return True, ""


def disk_free_mb(path):
    try:
        return int(shutil.disk_usage(str(path)).free // 1048576)
    except OSError:
        return None


def pid_alive(pid):
    try:
        h = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))
        if not h:
            return False
        code = wintypes.DWORD()
        ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
        ctypes.windll.kernel32.CloseHandle(h)
        return code.value == 259
    except Exception:
        return False


# ---------------------------------------------------------------- launching
def _pythonw():
    exe = sys.executable
    if Path(exe).name.lower() == "python.exe":
        w = Path(exe).with_name("pythonw.exe")
        if w.exists():
            return str(w)
    return exe


def _wmi_create(cmdline, cwd):
    """Win32_Process.Create: the new process is a child of the WMI service, so it belongs to no job of the caller."""
    ps = ("$r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{CommandLine=%s; CurrentDirectory=%s}; "
          "if ($r.ReturnValue -ne 0) { exit 1 }; $r.ProcessId" % ("'" + cmdline.replace("'", "''") + "'", "'" + cwd.replace("'", "''") + "'"))
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], capture_output=True, text=True, timeout=30, creationflags=CREATE_NO_WINDOW)
    if r.returncode != 0:
        raise OSError("WMI create failed: %s" % (r.stderr or r.stdout)[:200])
    return int(r.stdout.strip().splitlines()[-1])


def _spawn_elevated(py, script, spec_path, hosts_dir):
    """Start the host: breakaway Popen, WMI fallback, plain Popen. Returns the `how` text."""
    try:
        p = subprocess.Popen([py, script, str(spec_path)], cwd=str(hosts_dir), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             creationflags=DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_BREAKAWAY_FROM_JOB | _child_priority(), close_fds=True)
        return "breakaway pid %d" % p.pid
    except OSError as e:                                   # the bridge's own job does not allow breakaway
        blog.warn("host launch: breakaway refused (%s); using WMI Win32_Process.Create", e)
        try:
            return "WMI pid %d" % _wmi_create('"%s" "%s" "%s"' % (py, script, spec_path), str(hosts_dir))
        except Exception as e2:
            blog.warn("host launch: WMI failed (%s); starting without breakaway (the host then shares the bridge's outer job)", e2)
            p = subprocess.Popen([py, script, str(spec_path)], cwd=str(hosts_dir), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, creationflags=DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | _child_priority(), close_fds=True)
            return "plain pid %d" % p.pid


# Hard cap for a console host that is still alive but has not registered yet. Basis: a measured worst case of 26 s on a loaded machine
# (normal 0-4 s; pythonw cold start under load); 90 s = about 3.5x that margin. Inside the cap a live host is waited for.
HOST_REGISTER_CAP_S = 90.0


def _pid_of(how):
    """Host pid from the `how` text of _spawn_elevated ("breakaway pid 123", "WMI pid 5", "plain pid 7"), or None."""
    m = re.search(r"\bpid (\d+)", str(how or ""))
    return int(m.group(1)) if m else None


def _kill_tree(pid):
    """Terminate a host and its children (claude.exe) so that a host that failed to register in time can never register later (orphan session)."""
    try:
        subprocess.run(["taskkill", "/PID", str(int(pid)), "/T", "/F"], capture_output=True, timeout=30, creationflags=CREATE_NO_WINDOW)
    except Exception as e:
        blog.warn("host launch: could not terminate host pid %s: %s: %s", pid, type(e).__name__, e)


def launch_host(hosts_dir, spec, wait=25.0, cap=None):
    """Start console_host.py for one console and return its registry dict (with the token). Raises OSError / RuntimeError on failure.
    spec: cli_id, local_id, argv, cwd, env (full environment dict), account. The spec file carries the environment and is deleted by the host.
    `wait`: normal registration time. After it a host whose pid is alive (and no .hosterr.txt) is still waited for, up to `cap` seconds
    (default HOST_REGISTER_CAP_S). On failure the host process tree is terminated BEFORE the spec is removed, so it cannot register later."""
    hosts_dir = Path(hosts_dir)
    hosts_dir.mkdir(parents=True, exist_ok=True)
    cli = spec["cli_id"]
    reg_path = hosts_dir / (cli + ".json")
    err = hosts_dir / (cli + ".hosterr.txt")
    for stale in (reg_path, err):
        try:
            stale.unlink()
        except OSError:
            pass
    spec = dict(spec, hosts_dir=str(hosts_dir), log_max_mb=float(os.environ.get("BRIDGE_HOST_LOG_MB", "48")))
    spec_path = hosts_dir / (cli + ".spec.json")
    acl_ok, acl_why = privfile.write_private(spec_path, json.dumps(spec, ensure_ascii=False))   # owner-only: it carries the full environment
    if not acl_ok:
        blog.warn("host launch %s: owner-only ACL of the spec file NOT applied (%s)", cli, acl_why)
    script = str(Path(__file__).with_name("console_host.py"))
    py = _pythonw()
    t_spawn = time.time()
    try:                                                   # any failure here: the spec (it carries the full environment) must not stay on disk
        how = _spawn_elevated(py, script, spec_path, hosts_dir)
    except BaseException:
        try:
            spec_path.unlink()
        except OSError:
            pass
        raise
    pid = _pid_of(how)
    ref = ProcRef(pid, t_spawn) if pid is not None else None   # a HANDLE, taken right after the spawn: the pid cannot be reused while it is open
    try:
        return _await_registration(hosts_dir, cli, reg_path, err, spec_path, how, pid, ref, wait, cap)
    finally:
        if ref is not None:
            ref.close()


def _await_registration(hosts_dir, cli, reg_path, err, spec_path, how, pid, ref, wait, cap):
    cap = max(float(wait), HOST_REGISTER_CAP_S if cap is None else float(cap))
    t0 = time.time()
    slow_logged = False
    while True:
        el = time.time() - t0
        if reg_path.exists():
            try:
                reg = json.loads(reg_path.read_text(encoding="utf-8"))
                reg["launch"] = how
                if el >= wait:
                    blog.warn("host launch: console host %s (pid %s) registered late, after %.1f s (normal wait %g s)", cli, pid, el, wait)
                return reg
            except (OSError, ValueError):
                pass
        if err.exists():
            raise RuntimeError("console host could not start claude: %s" % err.read_text(encoding="utf-8", errors="replace")[:300])
        if el >= wait:
            if pid is None:
                why = "console host did not register within %g s (host pid unknown: %s)" % (wait, how)
                break
            if not ref.alive():
                why = "console host did not register within %g s and its process is gone (pid %s%s, %s)" % (
                    wait, pid, ", that pid now belongs to another process" if ref.reused else "", how)
                break
            if el >= cap:
                why = "console host did not register within %g s (hard cap; pid %s still alive, killed; %s)" % (cap, pid, how)
                break
            if not slow_logged:
                slow_logged = True
                blog.warn("host launch: console host %s (pid %s) has not registered within %g s but is alive: waiting up to %g s", cli, pid, wait, cap)
        time.sleep(0.1)
    if ref is not None and ref.alive():                    # alive() is False for a reused pid: another process is never killed
        _kill_tree(pid)                                    # BEFORE the spec goes: a late host must not register and become an orphan session
    dead = ref is not None and ref.wait_gone(HOST_KILL_CONFIRM_S)
    if not dead:
        why += "; the host process could NOT be confirmed dead (pid %s): it may still register" % pid
    # a registry written in the last instant belongs to the host just terminated; when the host may still be alive its registry is kept,
    # so the bridge can adopt that host later instead of starting a second session (list_registry skips entries of dead hosts)
    for f in ((reg_path, spec_path) if dead else (spec_path,)):
        try:
            f.unlink()
        except OSError:
            pass
    blog.warn("host launch: %s", why)
    raise HostStartError(why, pid, dead)


# How long to wait for a killed host to disappear before calling it "not confirmed dead". Basis: none measured; taskkill /F returns after
# the kill, 5 s only covers a loaded machine (a longer wait only delays the error message, it changes no decision).
HOST_KILL_CONFIRM_S = 5.0


class HostStartError(RuntimeError):
    """launch_host failed. dead_confirmed: the host process is known to be gone (it can never register later), so a retry is safe."""
    def __init__(self, msg, pid=None, dead_confirmed=False):
        super().__init__(msg)
        self.pid, self.dead_confirmed = pid, dead_confirmed


class _FILETIME(ctypes.Structure):
    _fields_ = [("lo", wintypes.DWORD), ("hi", wintypes.DWORD)]


_k32 = ctypes.WinDLL("kernel32", use_last_error=True)          # own instance: argtypes/restype here do not change ctypes.windll for others
_k32.OpenProcess.restype = wintypes.HANDLE
_k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_k32.WaitForSingleObject.restype = wintypes.DWORD
_k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
_k32.GetProcessTimes.restype = wintypes.BOOL
_k32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(_FILETIME)] * 4
_k32.CloseHandle.argtypes = [wintypes.HANDLE]
_SYNCHRONIZE, _QUERY_LIMITED = 0x00100000, 0x1000
# A process created this long BEFORE our spawn call cannot be the host we started. Basis: none measured; the clocks compared are the same
# system clock, 2 s only absorbs FILETIME/time.time() rounding and a slow CreateProcess.
PID_REUSE_SLACK_S = 2.0


def process_created(h):
    """Creation time of the process behind handle h as a Unix time, or None."""
    c, e, k, u = _FILETIME(), _FILETIME(), _FILETIME(), _FILETIME()
    if not _k32.GetProcessTimes(h, ctypes.byref(c), ctypes.byref(e), ctypes.byref(k), ctypes.byref(u)):
        return None
    return ((c.hi << 32) | c.lo) / 1e7 - 11644473600.0


class ProcRef:
    """A host process we started, held by a HANDLE (pid reuse fix): while the handle is open Windows does not give the pid to another
    process, and the creation time is checked once against the spawn time, so a pid that was already reused before we opened it is never
    taken for our host (reused=True: treated as dead, never killed). If the handle cannot be opened the old pid check is used."""

    def __init__(self, pid, not_before):
        self.pid, self.h, self.reused = int(pid), None, False
        h = _k32.OpenProcess(_SYNCHRONIZE | _QUERY_LIMITED, False, self.pid)
        if not h:
            return
        ct = process_created(h)
        if ct is not None and ct < not_before - PID_REUSE_SLACK_S:
            self.reused = True
            _k32.CloseHandle(h)
            blog.warn("host launch: pid %d belongs to a process created %.1f s before the spawn: not our host (pid reused)", self.pid, not_before - ct)
            return
        self.h = h

    def alive(self):
        if self.reused:
            return False
        if self.h is None:
            return pid_alive(self.pid)
        return _k32.WaitForSingleObject(self.h, 0) == 0x102            # WAIT_TIMEOUT: still running

    def wait_gone(self, seconds):
        if self.reused:
            return True
        if self.h is None:
            t0 = time.time()
            while pid_alive(self.pid):
                if time.time() - t0 >= seconds:
                    return False
                time.sleep(0.1)
            return True
        return _k32.WaitForSingleObject(self.h, int(seconds * 1000)) == 0   # WAIT_OBJECT_0: ended

    def close(self):
        if self.h:
            _k32.CloseHandle(self.h)
            self.h = None


def list_registry(hosts_dir):
    out = []
    for f in sorted(Path(hosts_dir).glob("*.json")):
        if f.name.endswith(".spec.json"):
            continue
        try:
            reg = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(reg, dict) and reg.get("cli_id") and reg.get("port"):
            out.append(reg)
    return out


def drop_registry(hosts_dir, cli_id):
    try:
        (Path(hosts_dir) / (cli_id + ".json")).unlink()
    except OSError:
        pass


# ---------------------------------------------------------------- client
class _Stdin:
    def __init__(self, proc):
        self.proc = proc

    def write(self, text):
        self.proc.send({"op": "in", "l": text.rstrip("\n")})

    def flush(self):
        pass

    def close(self):
        try:
            self.proc.send({"op": "close_stdin"})
        except OSError:
            pass


class HostProc:
    """Looks like the Popen of the console claude.exe, but lives in a console host; survives bridge restarts."""
    is_host = True

    def __init__(self, reg):
        self.reg = reg
        self.cli_id = reg["cli_id"]
        self.pid = int(reg["claude_pid"])
        self.host_pid = int(reg["host_pid"])
        self.port = int(reg["port"])
        self.returncode = None
        self.q = queue.Queue(maxsize=20000)
        self.next_n = 0
        self.replay_end = 0
        self.connected = False
        self.sock = None
        self.slock = threading.Lock()
        self.done = threading.Event()
        self.stdin = _Stdin(self)
        self.last_status = None
        self.reconnects = 0

    # ---- connection ----
    def _connect(self, frm):
        s = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        try:
            s.sendall((json.dumps({"op": "attach", "token": self.reg["token"], "from": frm}) + "\n").encode("utf-8"))
            f = s.makefile("rb")
            hello = json.loads(f.readline(65536) or b"{}")
            if hello.get("m") != "hello" or hello.get("cli_id") != self.cli_id:
                raise OSError("not the expected host (%r)" % (hello.get("cli_id"),))
            s.settimeout(45)                               # the host sends a heartbeat every 5 s when idle
            return s, f, hello
        except Exception:
            s.close()
            raise

    def start(self):
        """First attach (raises OSError when the host does not answer) and the pump thread."""
        s, f, hello = self._connect(0)
        self.replay_end = int(hello.get("n") or 0)
        self.sock, self._f = s, f
        self.connected = True
        threading.Thread(target=self._pump, daemon=True, name="host-pump-" + self.cli_id[:8]).start()
        return hello

    def _pump(self):
        while not self.done.is_set():
            try:
                raw = self._f.readline(64 * 1024 * 1024)
                if not raw:
                    raise OSError("connection closed")
                o = json.loads(raw)
            except (OSError, ValueError) as e:
                if isinstance(e, ValueError):
                    continue
                if not self._reconnect(e):
                    return
                continue
            t = o.get("m")
            if t:
                if t == "status":
                    self.last_status = o
                elif t == "gap":
                    self.next_n = max(self.next_n, int(o.get("to") or 0))
                    self.q.put({"n": self.next_n, "t": time.time(), "s": "e", "l": "bridge: console host log gap (%s..%s): some output was lost" % (o.get("from"), o.get("to"))})
                elif t == "error":
                    blog.warn("host %s reported an error for op %s: %s", self.cli_id, o.get("op"), o.get("msg"))
                continue
            n = o.get("n")
            if not isinstance(n, int) or n < self.next_n:
                continue
            self.next_n = n + 1
            if o.get("s") == "x":
                try:
                    self.returncode = int(o.get("l"))
                except (TypeError, ValueError):
                    self.returncode = -1
            self.q.put(o)
            if self.returncode is not None:
                self.done.set()
                self.q.put(None)
                return

    def _reconnect(self, why):
        self.connected = False
        try:
            self.sock.close()
        except Exception:
            pass
        t0 = time.time()
        while not self.done.is_set():
            if not pid_alive(self.host_pid):
                blog.error("host %s (pid %d) is gone (%s): console %s counted as lost", self.cli_id, self.host_pid, why, self.pid)
                self.returncode = -1 if self.returncode is None else self.returncode
                self.q.put({"n": self.next_n, "t": time.time(), "s": "e", "l": "bridge: the console host process is gone"})
                self.done.set()
                self.q.put(None)
                return False
            try:
                s, f, _ = self._connect(self.next_n)
                self.sock, self._f, self.connected = s, f, True
                self.reconnects += 1
                blog.info("host %s: connection restored after %.1f s (%s)", self.cli_id, time.time() - t0, why)
                return True
            except (OSError, ValueError):
                time.sleep(1)
        return False

    # ---- Popen-like ----
    def items(self):
        while True:
            rec = self.q.get()
            if rec is None:
                return
            yield rec

    def send(self, obj):
        data = (json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8")
        with self.slock:
            if not self.connected or self.sock is None:
                raise OSError("the console host is not connected")
            try:
                self.sock.sendall(data)
            except OSError:
                self.connected = False
                raise

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        if not self.done.wait(timeout):
            raise subprocess.TimeoutExpired("console host %s" % self.cli_id, timeout)
        return self.returncode

    def kill(self):
        try:
            self.send({"op": "kill"})
        except OSError:
            subprocess.run(["taskkill", "/PID", str(self.pid), "/T", "/F"], capture_output=True, creationflags=CREATE_NO_WINDOW)

    def release(self):
        """Ask the host to end (claude is already gone or being stopped on purpose)."""
        try:
            self.send({"op": "shutdown"})
        except OSError:
            pass
        if self.returncode is None:
            self.returncode = -1
        self.done.set()
        try:
            self.q.put_nowait(None)
        except queue.Full:
            pass

    def brief(self):
        return {"host_pid": self.host_pid, "claude_pid": self.pid, "port": self.port, "attached": bool(self.connected), "reconnects": self.reconnects,
                "next_n": self.next_n, "alive": self.returncode is None}
