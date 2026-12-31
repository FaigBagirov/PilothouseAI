"""Claude sessions that run in a manual TERMINAL (an interactive `claude` started by the user in a console window) - detection and a safe stop.

Not ours and not the app's: the app starts claude with stream-json flags under Claude.exe; our console processes are children of the bridge
service (stream-json too); background-session daemons run `daemon` / `--bg-pty-host`. A terminal session is an interactive claude.exe
(no stream-json / -p / sub-command) whose parent is not claude / python / node / the app.

Mapping a process to a session:
  exact     `--resume <id|path.jsonl>` / `--session-id <id>` in the command line (with --fork-session the NEW --session-id wins);
  inferred  otherwise: the transcripts in ~/.claude/projects/<cwd-slug>/ (cwd read from the process PEB; all folders when unknown) that
            were modified after the process started; exactly one -> inferred, several -> ambiguous (candidates returned, the UI asks);
  confirmed the user said "this is that session" for ambiguous ones (assign()).
Stopping (stop()): verify pid + start time + command line, Ctrl+C key presses written into the target console's input buffer by a short-lived helper (claude's TUI reads Ctrl+C as a key, not a signal),
then `taskkill /PID` (no /F), then `taskkill /PID /T /F` - each step only after the same re-verification. Nothing else is ever touched.
"""
import base64
import ctypes
import json
import os
import re
import subprocess
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path

UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)
SUBCOMMANDS = {"daemon", "mcp", "auth", "plugin", "plugins", "doctor", "update", "upgrade", "install", "config", "agents", "setup-token",
               "migrate-installer", "ultrareview", "remote-control", "bridge", "attach", "logs", "ps", "stop", "kill", "respawn", "rm"}
NON_INTERACTIVE_FLAGS = {"-p", "--print", "--output-format", "--input-format", "--bg-pty-host", "--sdk-url", "--daemon", "--bg", "--background"}
NOT_A_TERMINAL_PARENTS = {"claude.exe", "python.exe", "pythonw.exe", "py.exe", "node.exe", "svchost.exe", "services.exe", "taskeng.exe"}
CREATE_NO_WINDOW = 0x08000000
PS_SCAN = r"""
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$names = @{}; $procs = @()
Get-CimInstance Win32_Process -Property ProcessId,ParentProcessId,Name,ExecutablePath,CommandLine,CreationDate | ForEach-Object {
  $names[[string]$_.ProcessId] = $_.Name
  if ($_.Name -ieq 'claude.exe') {
    $s = 0; try { $s = [int64]([DateTimeOffset]$_.CreationDate).ToUnixTimeSeconds() } catch {}
    $procs += [pscustomobject]@{pid=[int]$_.ProcessId; ppid=[int]$_.ParentProcessId; exe=$_.ExecutablePath; cmd=$_.CommandLine; start=$s}
  }
}
[pscustomobject]@{procs=$procs; names=$names} | ConvertTo-Json -Compress -Depth 4
"""
HELPER = r"""
import ctypes, sys
from ctypes import wintypes
k = ctypes.windll.kernel32
pid = int(sys.argv[1]); presses = int(sys.argv[2])
k.OpenProcess.restype = ctypes.c_void_p
k.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
h = k.OpenProcess(0x00100000, False, pid)            # SYNCHRONIZE
if not h:
    sys.exit(0)
k.FreeConsole()
if not k.AttachConsole(pid):
    sys.exit(3)
class KEY(ctypes.Structure):
    _fields_ = [("bKeyDown", wintypes.BOOL), ("wRepeatCount", wintypes.WORD), ("wVirtualKeyCode", wintypes.WORD),
                ("wVirtualScanCode", wintypes.WORD), ("uChar", wintypes.WCHAR), ("dwControlKeyState", wintypes.DWORD)]
class REC(ctypes.Structure):
    _fields_ = [("EventType", wintypes.WORD), ("pad", wintypes.WORD), ("Key", KEY)]
k.CreateFileW.restype = ctypes.c_void_p
cin = k.CreateFileW("CONIN$", 0xC0000000, 3, None, 3, 0, None)       # GENERIC_READ|WRITE, share R|W, OPEN_EXISTING
def key(down):
    r = REC(); r.EventType = 1
    r.Key.bKeyDown = down; r.Key.wRepeatCount = 1; r.Key.wVirtualKeyCode = 0x43; r.Key.wVirtualScanCode = 0x2E
    r.Key.uChar = chr(3); r.Key.dwControlKeyState = 0x0008          # LEFT_CTRL_PRESSED
    return r
for i in range(presses):
    recs = (REC * 2)(key(True), key(False))
    n = wintypes.DWORD(0)
    k.WriteConsoleInputW(ctypes.c_void_p(cin), recs, 2, ctypes.byref(n))   # a real Ctrl+C key press in the console input buffer
    if k.WaitForSingleObject(h, 700) == 0:
        break
k.FreeConsole()
"""


def split_cmdline(cmd):
    fn = ctypes.windll.shell32.CommandLineToArgvW
    fn.restype = ctypes.POINTER(wintypes.LPWSTR)
    n = ctypes.c_int(0)
    argv = fn(cmd, ctypes.byref(n))
    try:
        return [argv[i] for i in range(n.value)]
    finally:
        ctypes.windll.kernel32.LocalFree(argv)


PS_TIMEOUT_S = 25          # one process listing (PowerShell + WMI) may take this long; normally 1-3 s, under heavy CPU load much more


def _ps_json(script):
    enc = base64.b64encode(script.encode("utf-16-le")).decode()
    res = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", enc], capture_output=True, timeout=PS_TIMEOUT_S,
                         creationflags=CREATE_NO_WINDOW)
    out = res.stdout.decode("utf-8", errors="replace").strip().lstrip("﻿")
    return json.loads(out) if out else {}


def proc_cwd(pid):
    """Current directory of a process of the same user (read from its PEB), or None."""
    try:
        k, nt = ctypes.windll.kernel32, ctypes.windll.ntdll
        k.OpenProcess.restype = ctypes.c_void_p
        k.ReadProcessMemory.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
        k.CloseHandle.argtypes = [ctypes.c_void_p]
        nt.NtQueryInformationProcess.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong)]
        h = k.OpenProcess(0x0410, False, int(pid))            # QUERY_INFORMATION | VM_READ
        if not h:
            return None
        try:
            pbi = (ctypes.c_void_p * 6)()
            ret = ctypes.c_ulong(0)
            if nt.NtQueryInformationProcess(h, 0, pbi, ctypes.sizeof(pbi), ctypes.byref(ret)) != 0:
                return None
            peb = pbi[1]
            got = ctypes.c_size_t(0)
            ptr = ctypes.c_void_p(0)
            if not k.ReadProcessMemory(h, ctypes.c_void_p(peb + 0x20), ctypes.byref(ptr), 8, ctypes.byref(got)):   # PEB.ProcessParameters (x64)
                return None
            us = (ctypes.c_ubyte * 16)()                                                       # CurrentDirectory.DosPath: UNICODE_STRING at +0x38
            if not k.ReadProcessMemory(h, ctypes.c_void_p(ptr.value + 0x38), us, 16, ctypes.byref(got)):
                return None
            length = int.from_bytes(bytes(us[0:2]), "little")
            buf_addr = int.from_bytes(bytes(us[8:16]), "little")
            if not length or length > 4096 or not buf_addr:
                return None
            data = (ctypes.c_ubyte * length)()
            if not k.ReadProcessMemory(h, ctypes.c_void_p(buf_addr), data, length, ctypes.byref(got)):
                return None
            path = bytes(data).decode("utf-16-le", errors="replace")
            return path.rstrip("\\") if len(path) > 3 else path
        finally:
            k.CloseHandle(h)
    except Exception:
        return None


def _flag_value(argv, names):
    for i, a in enumerate(argv):
        for n in names:
            if a == n and i + 1 < len(argv) and not argv[i + 1].startswith("-"):
                return argv[i + 1]
            if a.startswith(n + "="):
                return a[len(n) + 1:]
    return None


def explicit_session(argv):
    """The session id a command line names exactly (or None)."""
    resume = _flag_value(argv, ("--resume", "-r"))
    sid = _flag_value(argv, ("--session-id",))
    fork = "--fork-session" in argv
    pick = sid if (fork or not resume) else resume
    if pick:
        m = UUID_RE.search(pick)
        if m:
            return m.group(0).lower()
    return None


def looks_interactive(row, parent_name):
    """True when this claude.exe row is an interactive terminal session (not the app's, not ours, not a daemon / sub-command)."""
    cmd = row.get("cmd") or ""
    exe = (row.get("exe") or "")
    if not cmd or "\\windowsapps\\" in exe.lower() or "\\roaming\\claude\\" in exe.lower() or "--type=" in cmd:
        return False
    try:
        argv = split_cmdline(cmd)
    except Exception:
        return False
    if not argv or Path(argv[0]).name.lower() != "claude.exe":
        return False
    rest = argv[1:]
    if any(a in NON_INTERACTIVE_FLAGS or a.startswith("--output-format=") or a.startswith("--input-format=") for a in rest):
        return False
    if rest and rest[0] in SUBCOMMANDS:
        return False
    if (parent_name or "").lower() in NOT_A_TERMINAL_PARENTS:
        return False
    return True


def slug_candidates(cwd):
    return {re.sub(r"[^A-Za-z0-9]", "-", cwd), re.sub(r"[^\w]", "-", cwd)}


def turn_state(path, tail_bytes=262144):
    """'idle' (last record is a finished assistant turn or an interrupt marker), 'working', or None (no records)."""
    try:
        size = Path(path).stat().st_size
        with open(path, "rb") as f:
            f.seek(max(0, size - tail_bytes))
            raw = f.read()
    except OSError:
        return None
    for line in reversed(raw.decode("utf-8", errors="replace").splitlines()):
        try:
            o = json.loads(line)
        except Exception:
            continue
        t = o.get("type")
        if t not in ("user", "assistant") or o.get("isSidechain"):
            continue
        msg = o.get("message") or {}
        content = msg.get("content")
        if t == "assistant":
            has_tool = isinstance(content, list) and any(isinstance(b, dict) and b.get("type") == "tool_use" for b in content)
            if o.get("isApiErrorMessage"):
                return "idle"
            return "idle" if (msg.get("stop_reason") == "end_turn" and not has_tool) else "working"
        text = content if isinstance(content, str) else " ".join(b.get("text", "") for b in (content or []) if isinstance(b, dict))
        return "idle" if text.strip().startswith("[Request interrupted") else "working"
    return None


class Terminals:
    def __init__(self, projects_dir, own_pids=lambda: set(), own_cli=lambda: set(), log=lambda *a: None):
        self.projects = Path(projects_dir)
        self.own_pids = own_pids              # () -> pids of our console processes
        self.own_cli = own_cli                # () -> session ids that our console processes run (their files are not a terminal's)
        self.log = log
        self._lock = threading.Lock()
        self._cache = (0.0, [])
        self._done = False                    # at least one listing attempt has finished (success or failure): from then on nobody waits for a scan
        self._fails = 0                       # failed listings in a row (a WARNING is logged once per streak, and once when it ends)
        self._daemons = []                    # background (daemon-hosted) sessions seen by the last scan
        self._agent_names = (0.0, {})
        self._assigned = {}                   # (pid, start) -> cli_id confirmed by the user

    # ---------------- detection ----------------
    def _rows(self):
        d = _ps_json(PS_SCAN)
        procs = d.get("procs") or []
        procs = procs if isinstance(procs, list) else [procs]
        return procs, d.get("names") or {}

    def scan(self, max_age=5.0):
        """The terminal processes. max_age > 0 (request handlers, the session list): the cached answer AT ONCE, a stale one (older than max_age)
        is refreshed in a background thread - never waits for PowerShell (under heavy CPU load one listing took minutes and
        every request waiting for it hung). Max age of the answer: max_age + the duration of one listing (at most PS_TIMEOUT_S); while listings
        fail the last good answer is kept. Only the very first listing after the start is waited for (no decision on an empty list).
        max_age <= 0 (verify / stop / takeover, before touching a process): waits for a fresh listing."""
        if max_age > 0 and self._done:
            return self.scan_soft(max_age)        # stale-while-revalidate: only max_age=0 callers (verify before touching a process) wait for a fresh scan
        return self._scan_now(max_age)

    def _scan_now(self, max_age):
        with self._lock:
            now = time.time()
            if now - self._cache[0] < max_age:
                return self._cache[1]
            try:
                procs, names = self._rows()
            except Exception as e:
                self._done = True
                self._fails += 1
                if self._fails == 1:                  # once per failure streak, not on every tick (WMI is slow right after boot and under heavy CPU load)
                    self.log("-", "terminals", {"error": "%s: %s" % (type(e).__name__, e), "note": "process listing failed; the last answer is used until it works again"}, "error")
                return self._cache[1]
            self._done = True
            if self._fails:
                self.log("-", "terminals", {"note": "process listing works again after %d failure(s)" % self._fails}, "info")
                self._fails = 0
            own = set(self.own_pids())
            daemons, wrappers = self._find_daemons(procs)
            found = []
            for r in procs:
                if r["pid"] in own or r["pid"] == os.getpid() or r["pid"] in wrappers:
                    continue
                if not looks_interactive(r, names.get(str(r["ppid"]))):
                    continue
                argv = split_cmdline(r["cmd"])
                found.append({"pid": r["pid"], "ppid": r["ppid"], "start": r["start"], "cmd": r["cmd"], "cwd": proc_cwd(r["pid"]),
                              "explicit": explicit_session(argv), "kind": "none", "cli_id": None, "candidates": []})
            self._daemons = daemons
            claimed = {t["explicit"] for t in found if t["explicit"]} | set(self.own_cli()) | {d["cli_id"] for d in daemons if d["cli_id"]}
            for t in found:
                self._map(t, claimed)
            self._cache = (now, found)
            return found

    # ---------------- background sessions hosted by the claude daemon ----------------
    # `claude --bg` / newer Claude Code: claude.exe daemon run ... -> claude.exe --bg-pty-host <pipe>-pty-<sid8> W H -- claude.exe --session-id <uuid> ...
    # The LAST process is the real session (the only writer). A terminal `claude --resume` that the user opens on it is only a client: it runs
    # `claude attach <sid8>` as its child. Clients are never the writer and are never counted as a terminal session.
    def _agent_name_map(self, exe):
        """{lower-case session name: sid8} from `claude agents --json` (read only; cached 30 s). Used only for `attach <name>`."""
        if time.time() - self._agent_names[0] < 30:
            return self._agent_names[1]
        out = {}
        try:
            res = subprocess.run([exe, "agents", "--json"], capture_output=True, timeout=15, creationflags=CREATE_NO_WINDOW)
            for a in json.loads(res.stdout.decode("utf-8", errors="replace") or "[]"):
                if a.get("id") and a.get("name"):
                    out[str(a["name"]).lower()] = str(a["id"])
        except Exception:
            pass
        self._agent_names = (time.time(), out)
        return out

    def _find_daemons(self, procs):
        """(list of daemon-hosted session dicts, set of pids of the terminal wrappers of attach clients). `procs` holds claude.exe rows only."""
        by_pid = {r["pid"]: r for r in procs}
        daemons = {}
        for r in procs:
            parent = by_pid.get(r["ppid"])
            pc = (parent or {}).get("cmd") or ""
            cmd = r.get("cmd") or ""
            if not parent or "--bg-pty-host" not in pc or "--bg-pty-host" in cmd or "--type=" in cmd:
                continue
            m = re.search(r"-pty-([0-9a-f]{8})", pc)
            try:
                argv = split_cmdline(cmd)
            except Exception:
                continue
            if not m or "daemon" in argv[1:2]:
                continue
            daemons[m.group(1)] = {"pid": r["pid"], "start": r["start"], "cmd": cmd, "exe": r.get("exe"), "sid8": m.group(1), "host_pid": parent["pid"],
                                   "cli_id": explicit_session(argv), "attach": []}
        wrappers = set()
        for r in procs:
            try:
                argv = split_cmdline(r.get("cmd") or "")
            except Exception:
                continue
            if len(argv) < 3 or Path(argv[0]).name.lower() != "claude.exe" or argv[1] != "attach":
                continue
            ref = argv[2].lower()
            sid8 = next((k for k in daemons if k.startswith(ref) or ref.startswith(k)), None)
            if not sid8 and daemons:
                names = self._agent_name_map(argv[0])
                full = " ".join(argv[2:]).lower()
                sid8 = names.get(full) or next((v for k, v in names.items() if full in k), None)
            parent = by_pid.get(r["ppid"])
            if parent and "--bg-pty-host" not in (parent.get("cmd") or "") and parent["cmd"] != (r.get("cmd") or ""):
                wrappers.add(parent["pid"])
            if sid8 in daemons:
                daemons[sid8]["attach"].append({"pid": r["pid"], "start": r["start"], "wrapper_pid": parent["pid"] if parent else None})
        return list(daemons.values()), wrappers

    def daemon_scan(self, max_age=5.0):
        self.scan(max_age)
        return self._daemons

    def daemon_for(self, cli_id, max_age=5.0):
        for d in self.daemon_scan(max_age):
            if d["cli_id"] and d["cli_id"] == cli_id:
                return d
        return None

    @staticmethod
    def brief_daemon(d):
        return {"pid": d["pid"], "start": d["start"], "sid8": d["sid8"], "cli_id": d["cli_id"], "attach": [a["wrapper_pid"] or a["pid"] for a in d["attach"]]}

    def verify_daemon(self, d):
        """Fresh check: same pid, start time and command line, and its parent is still a --bg-pty-host."""
        try:
            procs, _ = self._rows()
        except Exception:
            return False
        by_pid = {r["pid"]: r for r in procs}
        r = by_pid.get(d["pid"])
        parent = by_pid.get((r or {}).get("ppid"))
        return bool(r and r["start"] == d["start"] and r["cmd"] == d["cmd"] and parent and "--bg-pty-host" in (parent.get("cmd") or "")
                    and r["pid"] not in set(self.own_pids()))

    def stop_daemon(self, d, wait_s=20.0):
        """Stop ONE verified daemon-hosted session process. Official way first: `claude stop <sid8>` (the conversation is kept); only if the process
        is still there, taskkill of that verified pid (no /T, the pty host ends by itself), then /F. Attach clients are not touched."""
        pid = int(d["pid"])
        if not self.verify_daemon(d):
            return False, "refused: pid %d no longer matches the recorded start time / command line" % pid
        exe = d.get("exe") or "claude"
        try:
            res = subprocess.run([exe, "stop", d["sid8"]], capture_output=True, timeout=40, creationflags=CREATE_NO_WINDOW)
            self.log("-", "daemon-stop", {"sid8": d["sid8"], "rc": res.returncode, "out": res.stdout.decode("utf-8", "replace")[:200]}, "ok")
        except Exception as e:
            self.log("-", "daemon-stop", {"error": "%s: %s" % (type(e).__name__, e)}, "error")
        if self._wait_gone(pid, wait_s):
            return True, "claude stop"
        if not self.verify_daemon(d):
            return (not self._alive(pid)), "gone while waiting"
        subprocess.run(["taskkill", "/PID", str(pid)], capture_output=True, creationflags=CREATE_NO_WINDOW)
        if self._wait_gone(pid, 4):
            return True, "taskkill"
        if not self.verify_daemon(d):
            return (not self._alive(pid)), "gone while waiting"
        subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, creationflags=CREATE_NO_WINDOW)
        ok = self._wait_gone(pid, 5)
        return ok, "taskkill /F" if ok else "the process did not stop"

    def _map(self, t, claimed):
        if (t["pid"], t["start"]) in self._assigned:
            t["kind"], t["cli_id"] = "confirmed", self._assigned[(t["pid"], t["start"])]
            return
        if t["explicit"]:
            t["kind"], t["cli_id"] = "exact", t["explicit"]
            return
        dirs = []
        if t["cwd"]:
            dirs = [self.projects / s for s in slug_candidates(t["cwd"]) if (self.projects / s).is_dir()]
        elif self.projects.is_dir():
            dirs = [d for d in self.projects.iterdir() if d.is_dir()]
        cands = []
        for d in dirs:
            for p in d.glob("*.jsonl"):
                if not UUID_RE.fullmatch(p.stem) or p.stem.lower() in claimed:
                    continue
                try:
                    m = p.stat().st_mtime
                except OSError:
                    continue
                if m >= t["start"] - 2:
                    cands.append({"cli_id": p.stem.lower(), "mtime": int(m)})
        cands.sort(key=lambda c: -c["mtime"])
        t["candidates"] = cands[:8]
        if len(cands) == 1:
            t["kind"], t["cli_id"] = "inferred", cands[0]["cli_id"]
        elif cands:
            t["kind"] = "ambiguous"

    def for_session(self, cli_id, max_age=5.0):
        """(terminal, via) where the terminal runs this session (exact / inferred / confirmed), else (None, None)."""
        for t in self.scan(max_age):
            if t["cli_id"] == cli_id and t["kind"] != "ambiguous":
                return t, t["kind"]
        return None, None

    def candidates_for(self, cli_id, max_age=5.0):
        return [t for t in self.scan(max_age) if t["kind"] == "ambiguous" and any(c["cli_id"] == cli_id for c in t["candidates"])]

    def scan_soft(self, max_age=5.0):
        """The last scan at once; a stale one is refreshed in a background thread (the session list must never wait for PowerShell)."""
        if time.time() - self._cache[0] >= max_age and not getattr(self, "_soft_busy", False):
            self._soft_busy = True

            def run():
                try:
                    self._scan_now(max_age)
                finally:
                    self._soft_busy = False
            threading.Thread(target=run, daemon=True).start()
        return self._cache[1]

    def by_cli_soft(self):
        return {t["cli_id"]: t for t in self.scan_soft() if t["cli_id"] and t["kind"] != "ambiguous"}

    def daemon_scan_soft(self):
        self.scan_soft()
        return self._daemons

    def by_cli(self, max_age=5.0):
        return {t["cli_id"]: t for t in self.scan(max_age) if t["cli_id"] and t["kind"] != "ambiguous"}

    def find_pid(self, pid, max_age=5.0):
        return next((t for t in self.scan(max_age) if t["pid"] == pid), None)

    def assign(self, pid, start, cli_id):
        self._assigned[(int(pid), int(start))] = cli_id
        self._cache = (0.0, [])

    def brief(self, t):
        return {"pid": t["pid"], "start": t["start"], "cwd": t["cwd"], "kind": t["kind"], "cli_id": t["cli_id"], "candidates": t["candidates"]}

    # ---------------- verification and stop ----------------
    def verify(self, t):
        """Fresh check right before touching the process: same pid, same start time, same command line, still an interactive terminal."""
        try:
            procs, names = self._rows()
        except Exception:
            return False
        r = next((x for x in procs if x["pid"] == t["pid"]), None)
        return bool(r and r["start"] == t["start"] and r["cmd"] == t["cmd"] and looks_interactive(r, names.get(str(r["ppid"])))
                    and r["pid"] not in set(self.own_pids()))

    def is_terminal_pid(self, pid):
        """True when this pid (read fresh) is an interactive terminal claude - used as a safety net before any other kill."""
        try:
            procs, names = self._rows()
        except Exception:
            return False
        r = next((x for x in procs if x["pid"] == int(pid)), None)
        return bool(r and looks_interactive(r, names.get(str(r["ppid"]))))

    @staticmethod
    def _alive(pid):
        k = ctypes.windll.kernel32
        k.OpenProcess.restype = ctypes.c_void_p
        k.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        h = k.OpenProcess(0x00100000, False, int(pid))
        if not h:
            return False
        try:
            return k.WaitForSingleObject(h, 0) != 0
        finally:
            ctypes.windll.kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
            ctypes.windll.kernel32.CloseHandle(h)

    def _wait_gone(self, pid, seconds):
        end = time.time() + seconds
        while time.time() < end:
            if not self._alive(pid):
                return True
            time.sleep(0.25)
        return not self._alive(pid)

    def stop(self, t, graceful_s=8.0, term_s=4.0):
        """Stop ONE verified terminal process. Returns (ok, how)."""
        pid = int(t["pid"])
        if not self.verify(t):
            return False, "refused: pid %d no longer matches the recorded start time / command line" % pid
        try:
            subprocess.run([sys.executable, "-I", "-c", HELPER, str(pid), "4"], capture_output=True, timeout=15, creationflags=CREATE_NO_WINDOW)
        except Exception:
            pass
        if self._wait_gone(pid, graceful_s):
            return True, "ctrl-c"
        if not self.verify(t):
            return (not self._alive(pid)), "gone while waiting"
        subprocess.run(["taskkill", "/PID", str(pid)], capture_output=True, creationflags=CREATE_NO_WINDOW)
        if self._wait_gone(pid, term_s):
            return True, "taskkill"
        if not self.verify(t):
            return (not self._alive(pid)), "gone while waiting"
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, creationflags=CREATE_NO_WINDOW)
        ok = self._wait_gone(pid, 5)
        return ok, "taskkill /F" if ok else "the process did not stop"
