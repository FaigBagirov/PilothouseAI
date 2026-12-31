"""bridge_watchdog.py - tiny independent checker of the PilothouseAI bridge service. Restarts ONLY the bridge, never the console hosts.

  pythonw.exe bridge_watchdog.py [--port 8786] [--bridge-dir <home>/.pilothouseai/bridge] [--fails 3] [--timeout 5]
                                 [--task "PilothouseAI Bridge"] [--start-cmd "<command>"] [--loop [--every 60]] [--dry-run]

Two ways to run it (same code):
  * scheduled every minute (task action: pythonw.exe bridge_watchdog.py): each run does ONE check, the number of consecutive failures is kept in
    <bridge-dir>\\state\\watchdog.json; after --fails (default 3) failed checks in a row the bridge is restarted;
  * --loop: a resident checker that checks every --every seconds (use it as a child of the stack runner instead of a scheduled task).

A check = GET http://127.0.0.1:<port>/health?brief=1 with a timeout; ok when HTTP 200 and {"ok": true}.
Busy or hung: a bridge that does not answer but whose process used CPU time since the last check is BUSY; a restart would only add
work, so it gets --busy-fails checks (default 10) instead of --fails. A bridge that used no CPU time, or whose process is gone, is restarted after --fails.
The process facts come from Windows calls (ctypes), not from PowerShell: at 100 % CPU PowerShell did not start within 30 s, the exception ended the
watchdog before the restart, and it reported "3 of 3" for two hours without doing anything.
Restart = (1) take the pid from <bridge-dir>\\state\\bridge.pid (written by the bridge at start) and stop it with `taskkill /PID <pid> /F` ONLY after its
command line has been read and contains bridge_service.py; (2) wait up to 20 s for /health; (3) if the bridge is not back: end and run the scheduled task
(--task) or run --start-cmd. Console hosts (console_host.py) and their claude.exe are NOT children of the bridge and are never touched: the pid is
also refused when it is the pid of a host or a claude.exe listed in <bridge-dir>\\state\\hosts\\*.json. The bridge re-attaches to the hosts on start.
Every decision, with the reason (the health error, whether the port listens, the bridge's CPU / memory), goes to <bridge-dir>\\logs\\watchdog.log.
"""
import argparse
import ctypes
import json
import os
import subprocess
import sys
import time
import urllib.request
from ctypes import wintypes
from pathlib import Path

CREATE_NO_WINDOW = 0x08000000
BUSY_CPU_S = 1.0          # CPU seconds between two checks (about 60 s apart) from which a silent bridge counts as working; an idle hung process uses ~0

def _default_bridge_dir():
    return Path.home() / ".pilothouseai" / "bridge"


_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_k32.OpenProcess.restype = wintypes.HANDLE
_k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_k32.CloseHandle.argtypes = [wintypes.HANDLE]
_k32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
_k32.GetCurrentProcess.restype = wintypes.HANDLE
_k32.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
_nt = ctypes.WinDLL("ntdll")
_nt.NtQueryInformationProcess.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.ULONG, ctypes.POINTER(wintypes.ULONG)]


class _UStr(ctypes.Structure):
    _fields_ = [("Length", wintypes.USHORT), ("MaximumLength", wintypes.USHORT), ("Buffer", ctypes.c_void_p)]


def _open(pid):
    return _k32.OpenProcess(0x1000, False, int(pid))              # PROCESS_QUERY_LIMITED_INFORMATION


def proc_cmdline(pid):
    """Command line of a process ("" = gone or not readable). NtQueryInformationProcess, class 60 = ProcessCommandLineInformation (Windows 8.1+)."""
    h = _open(pid)
    if not h:
        return ""
    try:
        buf = ctypes.create_string_buffer(70000)                   # a command line is at most 32767 UTF-16 units
        if _nt.NtQueryInformationProcess(h, 60, buf, len(buf), None) != 0:
            return ""
        u = _UStr.from_buffer(buf)
        return ctypes.wstring_at(u.Buffer, u.Length // 2) if u.Buffer else ""
    finally:
        _k32.CloseHandle(h)


def proc_cpu(pid):
    """CPU seconds (user + kernel) of a process, None = gone or not readable."""
    h = _open(pid)
    if not h:
        return None
    try:
        t = [wintypes.FILETIME() for _ in range(4)]
        if not _k32.GetProcessTimes(h, *[ctypes.byref(x) for x in t]) or t[1].dwLowDateTime or t[1].dwHighDateTime:       # an exit time = ended
            return None
        return sum((x.dwHighDateTime << 32) + x.dwLowDateTime for x in t[2:]) / 1e7
    finally:
        _k32.CloseHandle(h)


def port_owner(port):
    """pid that listens on 127.0.0.1:port or 0.0.0.0:port (GetExtendedTcpTable, listeners only), None = nobody."""
    f = ctypes.WinDLL("iphlpapi").GetExtendedTcpTable
    size = wintypes.DWORD(0)
    f(None, ctypes.byref(size), False, 2, 3, 0)                    # AF_INET, TCP_TABLE_OWNER_PID_LISTENER
    for _ in range(5):                                             # the table may grow between the two calls
        buf = (wintypes.DWORD * (size.value // 4 + 64))()
        size = wintypes.DWORD(ctypes.sizeof(buf))
        if f(buf, ctypes.byref(size), False, 2, 3, 0) == 0:
            for i in range(buf[0]):
                row = buf[1 + i * 6:7 + i * 6]                     # state, local addr, local port (network order), remote addr, remote port, pid
                if (((row[2] & 0xFF) << 8) | ((row[2] >> 8) & 0xFF)) == port:
                    return int(row[5])
            return None
    return None


def run_cmd(argv, timeout=60):
    """-> text of a small Windows command; a slow or failed start is text too, never an exception."""
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, creationflags=CREATE_NO_WINDOW)
        return (r.stdout or r.stderr or "").strip()
    except (OSError, subprocess.SubprocessError) as e:
        return "%s: %s" % (type(e).__name__, str(e)[:100])


def now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


class Dog:
    def __init__(self, a):
        self.a = a
        self.base = Path(a.bridge_dir)
        self.state_file = self.base / "state" / "watchdog.json"
        self.log_file = self.base / "logs" / "watchdog.log"

    def log(self, msg):
        try:
            self.log_file.parent.mkdir(parents=True, exist_ok=True)
            if self.log_file.exists() and self.log_file.stat().st_size > 1024 * 1024:
                self.log_file.replace(self.log_file.with_suffix(".old"))
            with open(self.log_file, "a", encoding="utf-8") as f:
                f.write("%s %s\n" % (now(), msg))
        except OSError:
            pass                                                 # disk full: the watchdog must still do its job

    def health(self):
        try:
            with urllib.request.urlopen("http://127.0.0.1:%d/health?brief=1" % self.a.port, timeout=self.a.timeout) as r:
                body = json.loads(r.read() or b"{}")
                if r.status == 200 and body.get("ok"):
                    return True, ""
                return False, "HTTP %s, body %r" % (r.status, str(body)[:100])
        except Exception as e:
            return False, "%s: %s" % (type(e).__name__, str(e)[:120])

    def load(self):
        try:
            return json.loads(self.state_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"fails": 0}

    def save(self, st):
        try:
            self.state_file.parent.mkdir(parents=True, exist_ok=True)
            self.state_file.write_text(json.dumps(st), encoding="utf-8")
        except OSError:
            pass

    # ---- facts about the process ----
    def cmdline(self, pid):
        return proc_cmdline(pid)

    def listener_pid(self):
        return port_owner(self.a.port)

    def process_facts(self, pid):
        cpu = proc_cpu(pid)
        return "process not found" if cpu is None else "cpu_s=%d" % cpu

    def host_pids(self):
        pids = set()
        for f in (self.base / "state" / "hosts").glob("*.json"):
            try:
                d = json.loads(f.read_text(encoding="utf-8"))
                pids |= {int(d.get("host_pid") or 0), int(d.get("claude_pid") or 0)}
            except (OSError, ValueError):
                continue
        pids.discard(0)
        return pids

    def bridge_pid(self):
        try:
            pid = int((self.base / "state" / "bridge.pid").read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            pid = None
        lp = self.listener_pid()
        return pid, lp

    # ---- restart ----
    def restart(self, reason):
        pid, lp = self.bridge_pid()
        facts = self.process_facts(pid) if pid else "no pid file"
        self.log("RESTART of the bridge only (hosts are not touched): %s; pid file %s, listener on %d: %s; %s" % (reason, pid, self.a.port, lp, facts))
        if self.a.dry_run:
            self.log("dry run: nothing done")
            return
        hosts = self.host_pids()
        killed = False
        for cand in dict.fromkeys(p for p in (pid, lp) if p):
            if cand in hosts:
                self.log("refused to stop pid %d: it is a console host or a console claude.exe" % cand)
                continue
            cl = self.cmdline(cand)
            if "bridge_service.py" in cl:
                r = run_cmd(["taskkill", "/PID", str(cand), "/F"])
                self.log("taskkill /PID %d /F (command line has bridge_service.py): %s" % (cand, r[:120]))
                killed = True
            else:
                self.log("pid %d not stopped: its command line %s" % (cand, "has no bridge_service.py" if cl else "cannot be read"))
        if killed and self.wait_health(self.a.wait_after_kill):
            self.log("the bridge came back by itself after the kill (a task / runner restarted it)")
            return
        if self.a.start_cmd:
            self.log("running --start-cmd")
            subprocess.Popen(self.a.start_cmd, shell=True, creationflags=CREATE_NO_WINDOW)
        elif self.a.task:
            e = run_cmd(["schtasks", "/End", "/TN", self.a.task])
            time.sleep(2)
            r = run_cmd(["schtasks", "/Run", "/TN", self.a.task])
            self.log("schtasks End -> %s | Run -> %s" % (e[:80], r[:80]))
        ok = self.wait_health(60)
        self.log("after the restart: /health %s" % ("OK" if ok else "STILL NOT ANSWERING"))

    def wait_health(self, secs):
        t0 = time.time()
        while time.time() - t0 < secs:
            if self.health()[0]:
                return True
            time.sleep(2)
        return False

    # ---- one check ----
    def check_once(self):
        st = self.load()
        ok, why = self.health()
        if ok:
            if st.get("fails"):
                self.log("bridge answers again after %d failed check(s)" % st["fails"])
            self.save({"fails": 0, "last_ok": int(time.time())})
            return True
        st["fails"] = int(st.get("fails") or 0) + 1
        st["last_error"] = why
        pid = self.bridge_pid()[0]
        cpu = proc_cpu(pid) if pid else None
        used = cpu - st["cpu"] if cpu is not None and st.get("cpu") is not None and st.get("pid") == pid else None
        first = cpu is not None and used is None                  # nothing to compare with yet
        st["busy"] = bool(used is not None and used >= BUSY_CPU_S)
        st.update(pid=pid, cpu=cpu)
        limit = self.a.busy_fails if st["busy"] else self.a.fails
        self.log("health check failed (%d of %d): %s; %s" % (st["fails"], limit, why, "process gone" if cpu is None else "first check of this process" if first else
                                                             "%s, %.1f CPU s since the last check" % ("busy" if st["busy"] else "hung", used)))
        self.save(st)                                             # before the restart: the count survives whatever happens in it
        if st["fails"] >= limit and not first:
            self.restart("/health unanswered for %d checks in a row; last: %s" % (st["fails"], why))
            self.save({"fails": 0, "last_restart": int(time.time())})
        return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8786)
    ap.add_argument("--bridge-dir", default=os.environ.get("BRIDGE_DIR") or str(_default_bridge_dir()))
    ap.add_argument("--fails", type=int, default=3)
    ap.add_argument("--busy-fails", type=int, default=10)
    ap.add_argument("--timeout", type=float, default=5.0)
    ap.add_argument("--task", default="PilothouseAI Bridge")
    ap.add_argument("--start-cmd", default="")
    ap.add_argument("--wait-after-kill", type=int, default=20)
    ap.add_argument("--loop", action="store_true")
    ap.add_argument("--every", type=int, default=60)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    if os.environ.get("BRIDGE_RAISE_PRIORITY", "").strip().lower() in ("1", "true", "yes", "on"):      # opt-in, with the bridge's own priority
        _k32.SetPriorityClass(_k32.GetCurrentProcess(), 0x8000)   # above normal: the checker itself must run at 100 % CPU
    d = Dog(a)
    if not a.loop:
        try:
            return 0 if d.check_once() else 1
        except Exception as e:                                   # a scheduled run has no console: without this line the failure is invisible
            d.log("watchdog error: %s: %s" % (type(e).__name__, e))
            return 2
    d.log("watchdog loop started (pid %d), every %d s, restart after %d failed checks" % (os.getpid(), a.every, a.fails))
    while True:
        try:
            d.check_once()
        except Exception as e:                                   # the watchdog itself must never die
            d.log("watchdog error: %s: %s" % (type(e).__name__, e))
        time.sleep(a.every)


if __name__ == "__main__":
    sys.exit(main())
