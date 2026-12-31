"""Console path of the PilothouseAI bridge (paths B/D of the spec): take ONE session over from the desktop app onto a console `claude.exe`
process driven by the bridge service, talk to it directly, answer its permission prompts from the web page, give it back.

Rules enforced here:
  * one process per session history: the app process of THAT session is stopped (taskkill /T /F on its pid only) before the console
    process starts, and a lock (state/console_lock.json) is held while the console process lives;
  * the app itself and every other session are never touched;
  * a permission request ("control_request / can_use_tool") waits for the user's button without a time limit (denied on Stop / Return);
  * every decision is logged to logs/approvals.log.
Verified protocol (stage-0 checks). Input line: {"type":"user","message":{"role":"user","content":"..."}}.
Permission answer: {"type":"control_response","response":{"subtype":"success","request_id":ID,"response":{"behavior":"allow","updatedInput":{...}}}}
(or "behavior":"deny" with "message").
"""
import ctypes
import json
import os
import subprocess
import sys
import threading
import time
import uuid
from collections import deque
from ctypes import wintypes
from pathlib import Path

import blog
import host_client
from terminals import Terminals, turn_state

PAUSE_TEXT = ("The user is switching to their web interface. Finish the current step, write down in your chat where you stopped, "
              "and stop. You will then be moved to the console and can continue there.")
IDLE_WAIT_SECONDS = 15 * 60
APPROVAL_TIMEOUT = None   # a permission request waits for the user without a time limit
AUTO_IDLE_SECONDS = int(os.environ.get("CONSOLE_AUTO_IDLE", "60"))   # a session must be quiet this long before auto-takeover
MONITOR_SECONDS = 5
TAKEOVER_ATTEMPTS = 3                              # a console start is tried at most 3 times, then the failure is reported (no endless retries)
BG_MAX_AGE = 12 * 3600
# Permission mode of a console session that has no stored choice (single place; env CONSOLE_PERMISSION_DEFAULT = auto | manual).
# What happens when the desktop app starts its own process for a session that runs on the console (it does so whenever the app shows
# the session, e.g. Remote Control): "console" (default) = the console keeps the session, an idle app process is stopped; "app" = the console is
# handed over to the app after its live work finishes. Either way a console with live work is never closed.
RIVAL_POLICY = "app" if os.environ.get("CONSOLE_RIVAL_POLICY", "console").strip().lower() == "app" else "console"
# Default "auto" (the CLI's automatic mode: most tool calls run without asking; the page lists it in "Automatic behaviours").
# "manual" (exactly that word, any case) = every tool call waits for a button.
PERMISSION_DEFAULT = "manual" if os.environ.get("CONSOLE_PERMISSION_DEFAULT", "auto").strip().lower() == "manual" else "auto"
LAST_INIT = {}            # cli id -> {"slash_commands": [...], "ts"} from the latest system/init line of a console process (memory only)
BUSY_STATES = ("pausing", "waiting_idle", "stopping_app", "starting_console", "returning", "waiting_terminal", "stopping_terminal")
SHELL_NAMES = {"bash.exe", "powershell.exe", "pwsh.exe", "cmd.exe", "sh.exe"}
MCP_HINTS = ("_mcp.py", "npx", "server-", "mcp", "node.exe")


def split_cmdline(cmd):
    """Windows command line -> argv list (same rules as the OS)."""
    fn = ctypes.windll.shell32.CommandLineToArgvW
    fn.restype = ctypes.POINTER(wintypes.LPWSTR)
    n = ctypes.c_int(0)
    argv = fn(cmd, ctypes.byref(n))
    try:
        return [argv[i] for i in range(n.value)]
    finally:
        ctypes.windll.kernel32.LocalFree(argv)


# Flags that a saved (replayed) command line of the desktop app may carry. Anything else (--settings, --mcp-config, --plugin-dir,
# --dangerously-skip-permissions, -p ...) makes the saved line be ignored and the default command is used (security fix M2).
_REPLAY_FLAGS_VALUE = {"--output-format", "--input-format", "--permission-prompt-tool", "--session-id", "--resume", "--model", "--effort",
                       "--permission-mode", "--resume-session-at", "--setting-sources", "--max-thinking-tokens", "--betas"}
_REPLAY_FLAGS_BARE = {"--verbose", "--include-partial-messages", "--strict-mcp-config", "--replay-user-messages", "--await-initialize"}
_REPLAY_PERM_OK = {"default", "acceptEdits", "plan", "manual", "auto"}


def _drop_value_flags(argv, flags):
    """argv without the given '--flag value' pairs (the saved command line of the desktop app carries ITS model; the chosen model is
    appended afterwards, and must be the only --model, not a second one whose precedence we would have to guess)."""
    out, i = [], 0
    while i < len(argv):
        if argv[i] in flags and i + 1 < len(argv):
            i += 2
            continue
        if any(argv[i].startswith(f + "=") for f in flags):      # the "--model=value" form (refused by replay_argv_ok today; dropped here anyway)
            i += 1
            continue
        out.append(argv[i])
        i += 1
    return out


def replay_argv_ok(argv):
    """True when every flag of the saved argv (after the executable) is on the allow-list and no value looks like a shell escape."""
    i = 1
    while i < len(argv):
        a = argv[i]
        if a in _REPLAY_FLAGS_BARE:
            i += 1
        elif a in _REPLAY_FLAGS_VALUE:
            if i + 1 >= len(argv) or argv[i + 1].startswith("--"):
                return False
            if a == "--permission-mode" and argv[i + 1] not in _REPLAY_PERM_OK:
                return False
            i += 2
        else:
            return False
    return True


_JOB = None


def _job_handle():
    """One Windows job object for the whole service with KILL_ON_JOB_CLOSE: if the service dies, its console processes die with it."""
    global _JOB
    if _JOB is not None:
        return _JOB or None
    try:
        k = ctypes.windll.kernel32
        k.CreateJobObjectW.restype = wintypes.HANDLE
        k.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        k.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        k.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]

        class Basic(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64), ("LimitFlags", wintypes.DWORD),
                        ("MinimumWorkingSetSize", ctypes.c_size_t), ("MaximumWorkingSetSize", ctypes.c_size_t),
                        ("ActiveProcessLimit", wintypes.DWORD), ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                        ("SchedulingClass", wintypes.DWORD)]

        class IoCounters(ctypes.Structure):
            _fields_ = [(n, ctypes.c_uint64) for n in ("r", "w", "o", "rb", "wb", "ob")]

        class Extended(ctypes.Structure):
            _fields_ = [("Basic", Basic), ("Io", IoCounters), ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                        ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

        job = k.CreateJobObjectW(None, None)
        info = Extended()
        info.Basic.LimitFlags = 0x2000 | 0x800  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | JOB_OBJECT_LIMIT_BREAKAWAY_OK (children may leave the job)
        if not job or not k.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
            _JOB = 0
            return None
        _JOB = job
        return job
    except Exception:
        _JOB = 0
        return None


def attach_to_job(popen):
    job = _job_handle()
    if job:
        try:
            ctypes.windll.kernel32.AssignProcessToJobObject(job, wintypes.HANDLE(int(popen._handle)))
        except Exception:
            pass


def clip(obj, limit=4000):
    """Copy of a JSON-like value with long strings shortened (the event ring must not hold megabytes of file content)."""
    if isinstance(obj, str):
        return obj if len(obj) <= limit else obj[:limit] + "…[+%d chars]" % (len(obj) - limit)
    if isinstance(obj, dict):
        return {k: clip(v, limit) for k, v in obj.items()}
    if isinstance(obj, list):
        return [clip(v, limit) for v in obj[:50]]
    return obj


_cim_cache = {}          # query -> {"t": time of last good answer, "rows": [...], "busy": bool, "done": at least one attempt finished}
_cim_lock = threading.Lock()
_cim_fails = [0]         # failed listings in a row (all queries): a WARNING once per failure streak, an INFO line when it ends
CIM_MAX_AGE_S = 3        # a cached listing older than this is refreshed (in the background); callers still get the old one at once
CIM_TIMEOUT_S = 25       # one PowerShell + WMI listing may take this long (normally 1-3 s; much more under heavy CPU load)
CIM_FRESH_WAIT_S = 10    # how long fresh=True callers (verify before a kill) and the very first listing after the start are waited for


def _cim_run(query):
    ps = "Get-CimInstance Win32_Process %s | Select-Object ProcessId,ParentProcessId,Name,ExecutablePath,CommandLine | ConvertTo-Json -Compress" % query
    res = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, encoding="utf-8",
                         errors="replace", timeout=CIM_TIMEOUT_S)
    out = res.stdout.strip()
    if not out:
        return []
    data = json.loads(out)
    return data if isinstance(data, list) else [data]


def _cim_refresh(query):
    ent = _cim_cache.setdefault(query, {"t": 0.0, "rows": [], "busy": False, "done": False})
    try:
        ent["rows"], ent["t"] = _cim_run(query), time.time()
        if _cim_fails[0]:
            blog.info("process listing works again after %d failure(s)", _cim_fails[0])
            _cim_fails[0] = 0
    except Exception as e:
        _cim_fails[0] += 1
        if _cim_fails[0] == 1:                      # once per failure streak, not on every tick (WMI is slow right after boot and under heavy CPU load)
            blog.warn("process listing failed (%s: %s); the last answer is used until it works again", type(e).__name__, str(e)[:200])
    finally:
        ent["done"] = True
        ent["busy"] = False


def cim_json(query, fresh=False, wait=None):
    """Process listing through WMI (PowerShell), cached. The last good answer is returned AT ONCE; one older than CIM_MAX_AGE_S is refreshed in a
    background thread - request handlers never wait for PowerShell (under heavy CPU load one listing took minutes, every
    request that waited for it hung, and /send and /health stopped answering). Max age of an answer: CIM_MAX_AGE_S + the duration of one
    listing (at most CIM_TIMEOUT_S); while listings fail the last good answer is kept (a WARNING once per failure streak).
    Waits (up to `wait` s, default CIM_FRESH_WAIT_S) only: fresh=True (verify a process before killing it: a NEW listing, or [] when none came in
    time) and the very first listing of a query after the start (so that no decision is taken on an empty list); later ones never wait."""
    with _cim_lock:
        ent = _cim_cache.setdefault(query, {"t": 0.0, "rows": [], "busy": False, "done": False})
        if not fresh and time.time() - ent["t"] < CIM_MAX_AGE_S:
            return ent["rows"]
        if not ent["busy"]:
            ent["busy"] = True
            threading.Thread(target=_cim_refresh, args=(query,), daemon=True).start()
    if wait is None:
        wait = CIM_FRESH_WAIT_S if (fresh or not ent["done"]) else 0.0
    t0, before = time.time(), ent["t"]
    while time.time() - t0 < wait and ent["busy"] and ent["t"] == before:
        time.sleep(0.05)
    return ent["rows"] if not (fresh and ent["t"] == before) else []


# "Start without instructions": the settings a session gets on its command line when this was chosen for it, and only for it. Built from constants and
# the optional config lists [console] no_instructions_excludes / no_instructions_deny_read (env CONSOLE_NO_INSTR_EXCLUDES / CONSOLE_NO_INSTR_DENY_READ,
# JSON lists); nothing is ever written to a settings.json, CLAUDE.md, profile or project folder. --settings acts on that one process only.
def _env_list(name):
    try:
        v = json.loads(os.environ.get(name) or "[]")
        return [str(x) for x in v if isinstance(x, str) and x.strip()] if isinstance(v, list) else []
    except ValueError:
        return []


def no_instructions_arg():
    """The JSON given to `claude --settings` for a session without instructions: CLAUDE.md files and rules are excluded and may not be read."""
    excludes = ["**/CLAUDE.md", "**/CLAUDE.local.md", "**/.claude/rules/**"] + _env_list("CONSOLE_NO_INSTR_EXCLUDES")
    deny = ["Read(**/CLAUDE.md)", "Read(**/CLAUDE*.md)"] + _env_list("CONSOLE_NO_INSTR_DENY_READ")
    return json.dumps({"claudeMdExcludes": excludes, "permissions": {"deny": deny}}, separators=(",", ":"))


class InstructionsUnknown(RuntimeError):
    """The stored choice of a session cannot be read: it is not started (it might have to start without instructions)."""


class MemoryGuardError(RuntimeError):
    """A new console was refused because the computer is almost out of memory (running consoles are never touched)."""


class Console:
    """One console process for one session."""

    def __init__(self, proc, local_id, cli_id, account="default"):
        self.proc, self.local_id, self.cli_id = proc, local_id, cli_id
        self.account = account                # name of the account profile (CLAUDE_CONFIG_DIR) this process was started under
        self.last_activity = time.time()      # last line in or out: an idle process is closed after CONSOLE_IDLE_CLOSE_MIN minutes
        self.events = deque(maxlen=3000)   # {"seq", "t", "kind", ...}: what the process printed, for the page (GET /console/events)
        self.seq = 0
        self.approvals = {}           # request_id -> {tool, input, ts, status}
        self.turn_open = False        # a model turn is running: set by the first stream event of a turn, cleared by "result" (covers turns that start by themselves,
                                      # e.g. when a background task finishes, and long tool calls inside a turn)
        self.last_send = 0.0
        self.turn_done = 0.0          # time of the last "result" event and whether it was an error (for the web page's notifications)
        self.turn_error = False
        self.finish_after_turn = False  # set by the race monitor: close this process when its live work has ended
        self.open_tools = {}          # tool_use id -> name of the tool calls of the main thread that have no result yet (long tool calls)
        self.bg = {}                  # task id -> {"kind","text","ts"}: background shells and subagents started by this process and not finished
        self.closing = None           # reason text when the bridge itself asked this process to end (None = it ended by itself)
        self.no_instructions = False  # this process was started with no_instructions_arg() (set by _launch / _attach_host; an older host: False)
        self.stderr_tail = deque(maxlen=20)
        self.unanswered = []          # texts written to stdin whose turn has not produced a "result" yet (kept on a crash, see Manager._tick)
        self.started = time.time()
        self.initialized = threading.Event()
        self.responses = {}           # request_id -> response dict of a control_response (waited for by set_permission_mode)
        self.attached_at = time.time()
        self.processed_n = 0          # number of the last host record handled (caught_up() compares it with the replay end)
        self.user_inputs = 0          # user messages seen on stdin (live or replayed): 0 = a host nobody has written to yet (adopt_registered)
        self.replay = False           # True while records from before this bridge attached to the host are processed (no side effects)
        self.cur_t = None             # time of the record being processed (replay) instead of 'now'
        self._thinktext = {}
        self._think = {}              # content block index -> start time of a thinking block that is streaming
        self.lock = threading.RLock()  # re-entrant: a caller that holds it may call live_work(), which takes it again
        self.wlock = threading.Lock()   # stdin: one line at a time (user text, permission answers and interrupts come from different threads)
        if getattr(proc, "is_host", False):
            threading.Thread(target=self._pump, daemon=True).start()
        else:
            threading.Thread(target=self._read, args=(proc.stdout, "out"), daemon=True).start()
            threading.Thread(target=self._read, args=(proc.stderr, "err"), daemon=True).start()
        threading.Thread(target=self._approval_watchdog, daemon=True).start()
        threading.Thread(target=self._wait_exit, daemon=True).start()

    def _wait_exit(self):
        """Logs the end of the process: exit code, who asked (self.closing) and the last stderr lines."""
        code = self.proc.wait()
        time.sleep(0.3)                          # let the stderr reader drain the pipe
        tail = " | ".join(self.stderr_tail)[-600:]
        if self.closing:
            blog.info("console exit: session %s pid %d code %s, asked by the bridge: %s", self.local_id, self.proc.pid, code, self.closing)
        else:
            blog.error("console exit UNEXPECTED: session %s pid %d code %s after %d s; open tools %s; background tasks %d; last stderr: %s",
                       self.local_id, self.proc.pid, code, time.time() - self.started, list(self.open_tools.values()), len(self.bg), tail or "(none)")

    def caught_up(self):
        """False while the records from before this bridge attached are still being replayed (at most 2 minutes)."""
        return self.processed_n >= getattr(self.proc, "replay_end", 0) or time.time() - self.attached_at > 120

    def live_work(self):
        """Reasons why this process must not be closed right now (empty list = nothing is lost by closing it)."""
        r = []
        if not self.caught_up():
            r.append("restoring state from the console host's log")
        if self.busy:
            r.append("a turn is in progress")
        with self.lock:
            if any(a["status"] == "pending" for a in self.approvals.values()):
                r.append("a permission request is waiting")
        if self.open_tools:
            r.append("tool call running: %s" % ", ".join(sorted(set(self.open_tools.values()))))
        now = time.time()
        for k, v in list(self.bg.items()):
            if now - v["ts"] > BG_MAX_AGE:      # a missed completion notice must not pin the process forever
                self.bg.pop(k, None)
                blog.warn("console %s: background task %s (%s) dropped from the live list after %d h without a finish notice", self.local_id, k, v["text"], BG_MAX_AGE // 3600)
        if self.bg:
            r.append("%d background task(s): %s" % (len(self.bg), "; ".join(v["text"] for v in list(self.bg.values())[:3])))
        return r

    def _now(self):
        return self.cur_t or time.time()

    def push(self, kind, **fields):
        self.last_activity = self._now()
        with self.lock:
            self.seq += 1
            self.events.append({"seq": self.seq, "t": self._now(), "kind": kind, **fields})

    def events_since(self, since):
        with self.lock:
            return [e for e in self.events if e["seq"] > since], self.seq

    def _read(self, stream, tag):
        while True:
            try:
                line = stream.readline()
            except Exception as e:              # a decoding or pipe problem must not stop the draining (a full pipe would freeze the process)
                if self.proc.poll() is not None:
                    return
                self.push("stderr", text="reader error: %s" % e)
                time.sleep(0.2)
                continue
            if not line:
                return                          # EOF: the process closed this stream
            line = line.rstrip("\n")
            if not line:
                continue
            self._line(line, tag)

    def _pump(self):
        """Console host: ONE ordered stream of records (stdout, stderr and the lines the bridge wrote to stdin). The first records are the
        replay of what happened while the bridge was not attached (replay=True: no side effects such as approval log lines)."""
        for rec in self.proc.items():
            try:
                self.cur_t = rec.get("t")
                self.replay = rec.get("n", 0) <= self.proc.replay_end
                s = rec.get("s")
                if s == "o":
                    self._line(rec.get("l") or "", "out")
                elif s == "e":
                    self._line(rec.get("l") or "", "err")
                elif s == "i":
                    self._on_input(rec.get("l") or "")
            except Exception as e:                      # one bad record must not stop the stream
                blog.warn("console %s: record %s not handled: %s: %s", self.local_id, rec.get("n"), type(e).__name__, e)
            self.processed_n = rec.get("n", 0)
        self.cur_t = None
        self.replay = False

    def _on_input(self, line):
        """A line the bridge wrote to claude's stdin (seen again when records are replayed after a bridge restart)."""
        try:
            o = json.loads(line)
        except ValueError:
            return
        kind = o.get("type")
        if kind == "user":
            self.user_inputs += 1
            c = (o.get("message") or {}).get("content")
            if self.replay:
                self.last_send = self._now()
                self.unanswered.append(c if isinstance(c, str) else "")
        elif kind == "control_response":
            r = o.get("response") or {}
            a = self.approvals.get(r.get("request_id"))
            if a and a["status"] == "pending":
                a["status"] = "allowed" if (r.get("response") or {}).get("behavior") == "allow" else "denied"
        elif kind == "control_request":
            sub = (o.get("request") or {}).get("subtype")
            if self.replay and sub == "interrupt":
                self.push("interrupt")
            elif self.replay and sub == "apply_flag_settings":
                self.push("settings", settings=(o.get("request") or {}).get("settings"))

    def _line(self, line, tag):
        if tag == "err":
            self.stderr_tail.append(line[:300])
            self.push("stderr", text=line[:300])
            return
        try:
            o = json.loads(line)
        except Exception:
            return
        self.last_activity = self._now()
        kind = o.get("type")
        top = not o.get("parent_tool_use_id")          # events of a subagent carry the id of the Agent call that runs it
        if top and ((kind == "stream_event" and (o.get("event") or {}).get("type") == "message_start")
                    or (kind == "system" and o.get("subtype") == "status" and o.get("status") == "requesting")):
            self.turn_open = True
        if kind == "system" and o.get("subtype") == "background_tasks_changed":
            self._bg_changed(o.get("tasks"))
        elif kind == "system" and o.get("subtype") == "init":
            self.initialized.set()
            if isinstance(o.get("slash_commands"), list):          # names the page offers after "/" (slashcmds.py); the init line comes with every user message
                LAST_INIT[self.cli_id] = {"slash_commands": [x for x in o["slash_commands"] if isinstance(x, str)][:400], "ts": time.time()}
            self.push("init", model=o.get("model"), session_id=o.get("session_id"),
                      mcp_tools=[t for t in (o.get("tools") or []) if isinstance(t, str) and t.startswith("mcp__interface__")],
                      mcp_servers=[{"name": x.get("name"), "status": x.get("status")} for x in (o.get("mcp_servers") or []) if isinstance(x, dict)])
        elif kind == "control_request" and (o.get("request") or {}).get("subtype") == "can_use_tool":
            r = o["request"]
            with self.lock:
                self.approvals[o["request_id"]] = {"tool": r.get("tool_name"), "input": r.get("input"), "ts": time.time(), "status": "pending",
                                                   "tool_use_id": r.get("tool_use_id"), "description": r.get("description")}
            self.push("approval", request_id=o["request_id"], tool=r.get("tool_name"))
        elif kind == "stream_event":
            ev = o.get("event") or {}
            d = ev.get("delta") or {}
            if ev.get("type") == "content_block_delta" and d.get("type") == "text_delta" and d.get("text"):
                self.push("delta", text=d["text"])
            elif ev.get("type") == "content_block_start" and (ev.get("content_block") or {}).get("type") in ("thinking", "redacted_thinking"):
                self._think[ev.get("index")] = self._now()
                self.push("think", state="start")
            elif ev.get("type") == "content_block_delta" and d.get("type") == "thinking_delta" and d.get("thinking"):
                self._thinktext[ev.get("index")] = (self._thinktext.get(ev.get("index"), "") + d["thinking"])[-20000:]
            elif ev.get("type") == "content_block_stop" and ev.get("index") in self._think:
                self.push("think", state="end", dur=round(self._now() - self._think.pop(ev.get("index")), 1), text=self._thinktext.pop(ev.get("index"), ""))
        elif kind == "assistant":
            for b in (o.get("message") or {}).get("content") or []:
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "text" and b.get("text"):
                    self.push("text", text=b["text"])
                elif b.get("type") == "tool_use":
                    if top and b.get("id"):
                        self.open_tools[b["id"]] = b.get("name") or "tool"
                    self.push("tool", name=b.get("name"), input=clip(b.get("input")), id=b.get("id"))
                elif b.get("type") == "thinking" and b.get("thinking") and top:
                    if not self.replay or o.get("uuid") not in self.think_known(self.cli_id):     # replayed thinking is stored once
                        self.think_store(self.cli_id, o.get("uuid"), b.get("signature"), b["thinking"], o.get("thinking_duration_ms"))
        elif kind == "result":
            self.turn_open = False
            self.turn_done, self.turn_error = self._now(), bool(o.get("is_error"))
            self.open_tools.clear()
            if self.unanswered:
                self.unanswered.pop(0)
            u = o.get("usage") or {}
            self.push("result", is_error=bool(o.get("is_error")), stop_reason=o.get("stop_reason"), cost=o.get("total_cost_usd"),
                      usage={k: u.get(k) for k in ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")},
                      text=(o.get("result") or "")[:2000] if o.get("is_error") else "")
        elif kind == "user" and isinstance((o.get("message") or {}).get("content"), list):
            for b in o["message"]["content"]:
                if isinstance(b, dict) and b.get("type") == "tool_result":
                    self.open_tools.pop(b.get("tool_use_id"), None)
                    c = b.get("content")
                    if isinstance(c, list):
                        c = "\n".join(x.get("text", "") for x in c if isinstance(x, dict) and x.get("type") == "text")
                    self.push("toolres", id=b.get("tool_use_id"), text=clip(str(c or ""), 6000), error=bool(b.get("is_error")))
        elif kind == "control_response":
            rsp = o.get("response") or {}
            if rsp.get("request_id"):
                self.responses[rsp["request_id"]] = rsp
            self.push("control_response", response=clip(rsp))
        elif kind == "rate_limit_event":                  # usage windows of the account this process runs under (limits.py keeps the latest per account)
            try:
                self.rate_limit_hook(self.account, o, self._now())
            except Exception as e:                      # a statistic must never break the stream
                blog.warn("console %s: rate_limit_event not handled: %s: %s", self.local_id, type(e).__name__, e)

    @property
    def busy(self):
        """A turn is running: the stream says so, or a user line was written less than 60 s ago and nothing answered yet."""
        return self.turn_open or (bool(self.unanswered) and time.time() - self.last_send < 60)

    def alive(self):
        return self.proc.poll() is None

    def _bg_changed(self, tasks):
        """system/background_tasks_changed lists ALL running background shells and subagents of the process (an empty list = none)."""
        new = {}
        for t in tasks if isinstance(tasks, list) else []:
            if isinstance(t, dict) and t.get("task_id"):
                old = self.bg.get(t["task_id"])
                new[t["task_id"]] = old or {"ts": time.time(), "kind": t.get("task_type"),
                                            "text": "%s: %s" % ("subagent" if t.get("task_type") == "local_agent" else "shell", str(t.get("description") or "")[:80])}
        if set(new) != set(self.bg):
            blog.info("console %s pid %d: background tasks now %d (%s)", self.local_id, self.proc.pid, len(new), "; ".join(v["text"] for v in new.values()) or "none")
        self.bg = new

    def _write(self, obj):
        line = json.dumps(obj, ensure_ascii=False) + "\n"
        with self.wlock:
            self.proc.stdin.write(line)
            self.proc.stdin.flush()

    def set_permission_mode(self, mode, wait=5.0):
        """Ask the running process to change its permission mode. True = accepted, False = refused or no answer in time."""
        rid = "pm-%d" % int(time.time() * 1000)
        self._write({"type": "control_request", "request_id": rid, "request": {"subtype": "set_permission_mode", "mode": mode}})
        end = time.time() + wait
        while time.time() < end:
            r = self.responses.pop(rid, None)
            if r is not None:
                return r.get("subtype") == "success"
            if not self.alive():
                return False
            time.sleep(0.1)
        return False

    def send_user(self, text):
        self.last_activity = self.last_send = time.time()
        self.unanswered.append(text)
        self._write({"type": "user", "message": {"role": "user", "content": text}})

    def decide(self, request_id, allow, log):
        with self.lock:
            a = self.approvals.get(request_id)
            if not a or a["status"] != "pending":
                return False
            a["status"] = "allowed" if allow else "denied"
        body = {"behavior": "allow", "updatedInput": a["input"]} if allow else {"behavior": "deny", "message": "Denied by the user in the bridge page"}
        msg = {"type": "control_response", "response": {"subtype": "success", "request_id": request_id, "response": body}}
        try:
            self._write(msg)
        except (OSError, ValueError):                 # the process is gone: nothing to answer, the decision is still logged
            a["status"] = "denied"
        log(self.local_id, a["tool"], a["input"], a["status"])
        return True

    def interrupt(self):
        """The "Stop" button: pending permission requests are denied first, then the SDK interrupt request is sent."""
        self.deny_all_pending(self.log_hook)
        msg = {"type": "control_request", "request_id": "int-%d" % int(time.time() * 1000), "request": {"subtype": "interrupt"}}
        self._write(msg)
        self.push("interrupt")

    def deny_all_pending(self, log):
        for rid, a in list(self.approvals.items()):
            if a["status"] == "pending":
                self.decide(rid, False, log)

    def _approval_watchdog(self):
        while self.alive() and APPROVAL_TIMEOUT:
            time.sleep(5)
            now = time.time()
            for rid, a in list(self.approvals.items()):
                if a["status"] == "pending" and now - a["ts"] > APPROVAL_TIMEOUT:
                    self.decide(rid, False, self.log_hook)

    log_hook = staticmethod(lambda *a: None)
    rate_limit_hook = staticmethod(lambda *a: None)  # (account, line object, time): a rate_limit_event line of the process (limits.py); set by the service
    think_known = staticmethod(lambda cli_id: {})   # (cli_id) -> {uuid or signature: text} already stored: set by the Manager
    think_store = staticmethod(lambda *a: None)     # (cli_id, uuid, signature, text, duration_ms): set by the Manager


class Manager:
    def __init__(self, base, claude_exe, app_sessions, history_state, send_via_relay):
        self.base = Path(base)
        self.state_dir = self.base / "state"
        self.log_dir = self.base / "logs"
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.claude_exe = claude_exe
        self.app_sessions = app_sessions          # () -> {local_id: record}
        self.history_state = history_state        # (cli_id) -> {"idle": bool, ...}
        self.send_via_relay = send_via_relay      # (local_id, text) -> (code, obj)
        self.consoles = {}                        # local_id -> Console
        self.jobs = {}                            # local_id -> {"state", "detail", "since"}
        self.mlock = threading.Lock()             # makes "check that nothing runs for this session, then claim it" one step
        self.resume_at = {}                       # local_id -> {"uuid", "text", "own_pids"}: rollback in progress (process starts at that message)
        self.on_rollback_result = None            # set by the service: callback(local_id, ok, reason) when a rollback's restart has delivered the text or failed
        self.pending_move = {}                    # local_id -> time asked: "move to the console as soon as the session is idle"
        # Policy (see _policy): allow = sessions that may be put on the console by the button ("*" = any, default "*");
        # auto_allow = sessions taken over by themselves when idle ("*" = every allowed session, default none); auto = master switch.
        # RULE: sessions are written to through the relay; the console is ONLY for a session he moved by hand
        # ("Move to console"). So the master switch "auto" is OFF by default and nothing takes a session over by itself; it is read
        # only for an explicit "auto": true in console_policy.json (or CONSOLE_AUTO=1), which is kept for experiments, not for daily use.
        # Source: <BASE>/console_policy.json (re-read every 5 s, no restart needed), falling back to env CONSOLE_ALLOW / CONSOLE_AUTO_ALLOW / CONSOLE_AUTO.
        self._pol, self._pol_t = {}, 0.0
        self.auto_on = set(self._read_state("console_auto_on.json", []))
        self.history_age = lambda cli_id: None    # (cli_id) -> seconds since the history file changed; set by the service (cheap pre-filter)
        self.history_size = lambda cli_id: 0      # (cli_id) -> history file size in bytes; set by the service
        self.auto_off = set(self._read_state("console_auto_off.json", []))   # sessions the user gave back by hand: no auto-takeover until he asks again
        self.handover = {}                        # local_id -> {"ts", "text"}: notices for the page ("the app took the session")
        self.auto_since = {}                      # local_id -> time when it was first seen idle with an app process
        self.iface = None                         # {"url", "token_file", "meta_file"}: settings of the `interface` MCP server given to every console process
        self.accounts = None                      # accounts.Accounts, set by the service: CLAUDE_CONFIG_DIR of the active profile for new processes
        self.overrides = lambda local_id: {}      # (local_id) -> {"model", "effort", "account"} chosen on the page for a session that is not live
        # (local_id, cli_id) -> True when the session is to run without instructions. The service sets a strict reader that raises InstructionsUnknown.
        self.no_instructions_of = lambda local_id, cli_id=None: bool((self.overrides(local_id) or {}).get("no_instructions"))
        # () -> f(local_id, cli_id): the stored choices read ONCE for a whole monitor pass (the service sets a reader that raises InstructionsUnknown)
        self.instructions_snapshot = lambda: self.no_instructions_of
        self._exited = {}                         # pid -> time: claude processes this service ended and saw exit (the cached process list still shows them)
        self.restart_pending = {}                 # local_id -> {"t", "quiet"}: processes on another account than their target, closed when they have no live work
        self.cwd_pending = {}                     # local_id -> {"t", "cwd"}: "change working folder when idle": the process is closed once it has no live work
        self.account_move = {k: v for k, v in (self._read_state("account_move.json", {}) or {}).items() if isinstance(v, (int, float))}      # remember_move()
        self.relay_on = lambda: False             # () -> bool: the relay session is a spare (a Settings switch, OFF by default)
        # Sessions that run in a manual terminal (interactive `claude` in a console window): detected, never killed by the app-takeover code,
        # taken over only by terminal_takeover().
        self.terms = Terminals(Path(os.environ.get("BRIDGE_CLAUDE_DIR") or (Path(os.environ.get("BRIDGE_USER_HOME") or Path.home()) / ".claude")) / "projects", self._own_pids, self._own_cli, self.log_approval)
        self.history_path = lambda cli_id: None   # (cli_id) -> Path of the transcript or None; set by the service
        self.tjobs = {}                           # local_id -> terminal takeover job {"mode","pid","queue","cancel","flushed",...}
        Console.log_hook = staticmethod(self.log_approval)
        Console.think_store = staticmethod(self._think_store)
        Console.think_known = staticmethod(self.thinking_for)
        self.crashed = {}                         # local_id -> {"ts","code","text","lost"}: a console process that ended by itself
        self._rival_seen = {}                     # (local_id, rival pid) -> first time the monitor saw it
        self._rival_stopped = {}                  # local_id -> time the last idle rival app process was stopped
        self._think_cache = {}                    # cli_id -> ((mtime_ns, size), {key: text})
        self.hosts_dir = self.state_dir / "hosts"   # registry + event logs of the console hosts (console_host.py): they outlive this service
        self._launching = set()                   # cli ids whose host is being started right now (the host scan must not attach them first)
        self._host_scan_t = 0.0
        self.guard = {"blocked": 0, "last": "", "last_t": 0}   # new consoles refused by the memory guard
        self._forget_stale_locks()
        self._cleanup_host_files()
        self._attach_hosts()
        threading.Thread(target=self._monitor, daemon=True).start()

    @staticmethod
    def _env_set(name, default):
        return {x.strip() for x in os.environ.get(name, default).split(",") if x.strip()}

    def _policy(self):
        now = time.time()
        if now - self._pol_t > 5:
            try:
                pol = json.loads((self.base / "console_policy.json").read_text(encoding="utf-8-sig"))
                if not isinstance(pol, dict):
                    pol = {}
            except Exception:
                pol = {}

            def as_set(key, env, default):
                v = pol.get(key)
                if isinstance(v, str):
                    v = [v]
                if isinstance(v, list):
                    return {str(x).strip() for x in v if str(x).strip()}
                return self._env_set(env, default)

            auto = pol.get("auto")
            self._pol = {"allow": as_set("allow", "CONSOLE_ALLOW", "*"), "auto_allow": as_set("auto_allow", "CONSOLE_AUTO_ALLOW", ""),
                         "auto": bool(auto) if auto is not None else os.environ.get("CONSOLE_AUTO", "0") == "1"}
            self._pol_t = now
        return self._pol

    @property
    def allow(self):
        return self._policy()["allow"]

    @property
    def auto_allow(self):
        return self._policy()["auto_allow"]

    @property
    def auto(self):
        return self._policy()["auto"]

    def _read_state(self, name, default):
        try:
            return json.loads((self.state_dir / name).read_text(encoding="utf-8"))
        except Exception:
            return default

    def _write_state(self, name, obj):
        try:
            tmp = self.state_dir / (name + ".tmp")
            tmp.write_text(json.dumps(obj), encoding="utf-8")
            os.replace(tmp, self.state_dir / name)
        except OSError as e:                              # the list still works in memory; only a bridge restart would forget it
            blog.warn("%s could not be written: %s", name, e)

    def _save_auto_off(self):
        (self.state_dir / "console_auto_off.json").write_text(json.dumps(sorted(self.auto_off)), encoding="utf-8")
        (self.state_dir / "console_auto_on.json").write_text(json.dumps(sorted(self.auto_on)), encoding="utf-8")

    # ---- locks ----
    def _lock_file(self):
        return self.state_dir / "console_lock.json"

    _locks_cache = (None, {})

    def locks(self):
        """Lock table; the file is re-read only when its mtime/size change (the session list asks once per session)."""
        f = self._lock_file()
        try:
            st = f.stat()
            sig = (st.st_mtime_ns, st.st_size)
        except OSError:
            return {}
        if self._locks_cache[0] == sig:
            return dict(self._locks_cache[1])
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            return {}
        self._locks_cache = (sig, d)
        return dict(d)

    def _save_locks(self, d):
        self._lock_file().write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")

    def _forget_stale_locks(self):
        d = self.locks()
        keep = {k: v for k, v in d.items() if self._pid_alive(v.get("pid"))}
        for k, v in d.items():
            if k not in keep:
                blog.warn("stale console lock dropped at start: session %s pid %s since %s (the process is gone)", k, v.get("pid"), v.get("since"))
        if keep != d:
            self._save_locks(keep)

    @staticmethod
    def _pid_alive(pid):
        try:
            h = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))
            if not h:
                return False
            ctypes.windll.kernel32.CloseHandle(h)
            return True
        except Exception:
            return False

    def is_locked(self, local_id):
        return local_id in self.locks()

    def log_approval(self, local_id, tool, tool_input, decision):
        try:
            with open(self.log_dir / "approvals.log", "a", encoding="utf-8") as f:
                f.write("%s | %s | %s | %s | %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), local_id, tool,
                                                     json.dumps(tool_input, ensure_ascii=False)[:600], decision))
        except Exception:
            pass

    # ---- thinking text captured from the live stream (the transcript may keep only a signature) ----
    def _think_file(self, cli_id):
        return self.state_dir / "thinking" / (cli_id + ".jsonl")

    def _think_store(self, cli_id, uuid_, sig, text, dur_ms):
        try:
            f = self._think_file(cli_id)
            f.parent.mkdir(parents=True, exist_ok=True)
            with open(f, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"uuid": uuid_, "sig": (sig or "")[:64], "dur_ms": dur_ms, "text": text[:20000], "ts": int(time.time())}, ensure_ascii=False) + "\n")
        except Exception as e:
            blog.warn("thinking store failed for %s: %s", cli_id, e)

    def thinking_for(self, cli_id):
        """{record uuid or signature prefix: thinking text} of the session, cached by the file's mtime/size."""
        f = self._think_file(cli_id)
        try:
            st = f.stat()
        except OSError:
            return {}
        sig = (st.st_mtime_ns, st.st_size)
        ent = self._think_cache.get(cli_id)
        if ent and ent[0] == sig:
            return ent[1]
        out = {}
        try:
            for line in f.read_text(encoding="utf-8").splitlines():
                try:
                    o = json.loads(line)
                except Exception:
                    continue
                if o.get("text"):
                    if o.get("uuid"):
                        out[o["uuid"]] = o["text"]
                    if o.get("sig"):
                        out[o["sig"]] = o["text"]
        except OSError:
            return {}
        if len(self._think_cache) >= 8:                       # bounded: texts can be large
            self._think_cache.pop(next(iter(self._think_cache)), None)
        self._think_cache[cli_id] = (sig, out)
        return out

    # ---- live work: what must not be lost when a console process is closed ----
    def live_work(self, local_id, con=None):
        """Reasons why the console process of this session must not be closed now (empty = free to close). A turn, a pending permission request,
        a long tool call, a background shell or a subagent (from the process's own stream) and, as a second source, the transcript."""
        con = con or self.consoles.get(local_id)
        if not con or not con.alive():
            return []
        r = con.live_work()
        if not r:
            try:
                n = (self.history_state(con.cli_id, None) or {}).get("background_live")
            except Exception:
                n = 0
            if n:
                r.append("%d background task(s) in the transcript" % n)
        return r

    # ---- helpers ----
    def _own_pids(self):
        pids = {c.proc.pid for c in list(self.consoles.values())}
        pids |= {v.get("pid") for v in self.locks().values() if v.get("pid")}
        return pids

    def _own_cli(self):
        return {c.cli_id for c in list(self.consoles.values())}

    def app_processes(self, cli_id, exclude_pid=None, procs=None, terminals=False):
        """Processes of the app (or anything else) that run this session. Interactive TERMINAL processes are left out unless terminals=True:
        they are never taken over by the app-takeover code (see terminal_takeover)."""
        tpids = set() if terminals else {t["pid"] for t in self.terms.scan()}
        # a listing is cached (age up to CIM_MAX_AGE_S + one listing, CIM_TIMEOUT_S): a console this service has just ended must not look like an app process
        tpids |= {pid for pid, t in list(self._exited.items()) if time.time() - t < CIM_MAX_AGE_S + CIM_TIMEOUT_S}
        found = []
        for p in (procs if procs is not None else cim_json("-Filter \"Name='claude.exe'\"")):
            cmd = p.get("CommandLine") or ""
            if (("--resume=" + cli_id) in cmd or ("--resume " + cli_id) in cmd) and p.get("ProcessId") != exclude_pid and p.get("ProcessId") not in tpids:
                found.append(p)
        return found

    def app_process(self, cli_id, exclude_pid=None):
        found = self.app_processes(cli_id, exclude_pid)
        return found[0] if found else None

    def busy_children(self, pid):
        for c in cim_json("-Filter \"ParentProcessId=%d\"" % int(pid)):
            name = (c.get("Name") or "").lower()
            cmd = (c.get("CommandLine") or "").lower()
            if name in SHELL_NAMES and not any(h in cmd for h in MCP_HINTS):
                return c.get("Name")
        return None

    def _set(self, local_id, state, detail=""):
        self.jobs[local_id] = {"state": state, "detail": detail, "since": int(time.time())}

    # ---- takeover (path B) ----
    def allowed(self, local_id):
        return "*" in self.allow or local_id in self.allow

    def auto_eligible(self, local_id):
        return self.allowed(local_id) and ("*" in self.auto_allow or local_id in self.auto_allow or local_id in self.auto_on)

    def auto_enabled(self, local_id):
        return self.auto and self.auto_eligible(local_id) and local_id not in self.auto_off

    def kill_checked(self, pid, cli_id):
        """taskkill /T /F of ONE pid, only after re-reading its command line and finding --resume=<this session's uuid> in it."""
        rows = cim_json("-Filter \"ProcessId=%d\"" % int(pid), fresh=True)
        cmd = (rows[0].get("CommandLine") if rows else "") or ""
        if not (("--resume=" + cli_id) in cmd or ("--resume " + cli_id) in cmd):
            return False
        if self.terms.is_terminal_pid(pid):               # a manual terminal session is never killed here (only by terminal_takeover)
            return False
        blog.info("stopping process pid %s of session %s (taskkill /T /F, command line has --resume %s)", pid, cli_id, cli_id)
        subprocess.run(["taskkill", "/PID", str(int(pid)), "/T", "/F"], capture_output=True)
        return True

    def _claim(self, local_id, detail=""):
        """Atomically: nothing is running or changing for this session -> mark it 'pausing' and return True."""
        with self.mlock:
            con = self.consoles.get(local_id)
            if self.is_locked(local_id) or (con and con.alive()):
                return False
            job = self.jobs.get(local_id)
            if job and job["state"] in BUSY_STATES:
                return False
            self._set(local_id, "pausing", detail)
            return True

    # price estimate: price of one million written tokens by model family (rough; Haiku 5.5 measured at about $4 per million)
    PRICE_PER_M = {"haiku": 4.0, "sonnet": 12.0, "opus": 20.0, "fable": 30.0}

    def precheck(self, local_id):
        """What moving this session to the console means right now: is it busy (and why) and what a cold start costs."""
        if not self.allowed(local_id):
            return 403, {"error": "console mode is not allowed for this session (CONSOLE_ALLOW)"}
        sess = self.app_sessions().get(local_id)
        if not sess or not sess.get("cli_id"):
            return 404, {"error": "unknown session"}
        cli_id = sess["cli_id"]
        proc = self.app_process(cli_id)
        reasons, idle = [], True
        if proc:
            idle_now, why = self._idle_now(local_id, cli_id, proc)
            idle = idle_now
            if not idle_now:
                reasons.append(why)
        size = self.history_size(cli_id) or 0
        low, high = 50000 + size // 25, 50000 + size // 8
        model = (sess.get("model") or "").lower()
        fam = next((k for k in self.PRICE_PER_M if k in model), "opus")
        price = self.PRICE_PER_M[fam]
        return 200, {"local_id": local_id, "has_process": bool(proc), "idle": idle, "reasons": reasons, "model": sess.get("model"),
                     "family": fam, "history_bytes": size, "est_tokens": [low, high],
                     "est_cost_usd": [round(low * price / 1e6, 2), round(high * price / 1e6, 2)],
                     "locked": self.is_locked(local_id), "pending_move": local_id in self.pending_move}

    def cancel_pending(self, local_id):
        self.pending_move.pop(local_id, None)
        job = self.tjobs.get(local_id)
        if job and self.jobs.get(local_id, {}).get("state") == "waiting_terminal":
            job["cancel"] = True                      # the waiting thread notices within 2 s
        return 200, {"ok": True}

    # ---- sessions that run in a manual terminal: detection, "take over when idle" / "take over now" ----
    def terminal_of(self, local_id, fresh=False):
        """The terminal process (dict) that runs this session (exact / inferred / confirmed), or None."""
        sess = self.app_sessions().get(local_id)
        if not sess or not sess.get("cli_id"):
            return None
        return self.terms.for_session(sess["cli_id"], 0.0 if fresh else 5.0)[0]

    def daemon_of(self, local_id, fresh=False):
        """The daemon-hosted background session process (dict) that runs this session, or None. Its attach clients are not writers."""
        sess = self.app_sessions().get(local_id)
        if not sess or not sess.get("cli_id"):
            return None
        return self.terms.daemon_for(sess["cli_id"], 0.0 if fresh else 5.0)

    def terminal_candidates(self, local_id):
        sess = self.app_sessions().get(local_id)
        return self.terms.candidates_for(sess["cli_id"]) if sess and sess.get("cli_id") else []

    def terminals_listing(self):
        titles = self.app_sessions()
        by_cli = {v.get("cli_id"): (k, v.get("title")) for k, v in titles.items()}
        out = []
        for t in self.terms.scan():
            b = self.terms.brief(t)
            b["local_id"], b["title"] = by_cli.get(t["cli_id"], (None, None))
            for c in b["candidates"]:
                c["local_id"], c["title"] = by_cli.get(c["cli_id"], (None, None))
            out.append(b)
        return 200, {"terminals": out}

    def _terminal_idle(self, local_id, cli_id, term, quiet=10):
        """(idle?, why-not): the last transcript record is a finished assistant turn (no tool call pending), the file is quiet for `quiet`
        seconds, no shell child, no live background task started after the terminal process."""
        path = self.history_path(cli_id)
        if not path:
            return True, ""                                   # no transcript yet: nothing is running that we could cut
        try:
            age = time.time() - Path(path).stat().st_mtime
        except OSError:
            return True, ""
        if age < quiet:
            return False, "the transcript changed %d s ago" % age
        if turn_state(path) == "working":
            return False, "a turn or a tool call is in progress (or a permission prompt is open)"
        busy = self.busy_children(term["pid"])
        if busy:
            return False, "shell child: %s" % busy
        hs = self.history_state(cli_id, None) or {}
        born = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(term["start"]))
        live = [b for b in hs.get("background", []) if str(b.get("ts") or "") >= born]
        if live:
            return False, "%d background task(s)" % len(live)
        return True, ""

    def terminal_takeover(self, local_id, mode="idle", pid=None, confirm=False):
        if not self.allowed(local_id):
            return 403, {"error": "console mode is not allowed for this session (CONSOLE_ALLOW)"}
        if mode not in ("idle", "now"):
            return 400, {"error": "mode must be idle or now"}
        sess = self.app_sessions().get(local_id)
        if not sess or not sess.get("cli_id"):
            return 404, {"error": "unknown session"}
        if sess.get("archived"):
            return 409, {"error": "session is archived"}
        cli_id = sess["cli_id"]
        term = self.terms.daemon_for(cli_id, 0.0)              # a daemon-hosted background session is the real writer: it wins over any attach client
        if term:
            term = {**term, "daemon": True}
        else:
            term = self.terms.for_session(cli_id, 0.0)[0]
        if not term and pid:                                   # an ambiguous process that the user confirmed to be this session
            cand = [t for t in self.terms.candidates_for(cli_id, 0.0) if t["pid"] == int(pid)]
            if cand and confirm:
                self.terms.assign(cand[0]["pid"], cand[0]["start"], cli_id)
                term = self.terms.for_session(cli_id, 0.0)[0]
            elif cand:
                return 409, {"error": "this terminal is only a guess for the session; confirm that it is the one", "need_confirm": True}
        if not term:
            return 404, {"error": "no terminal process found for this session"}
        if pid and int(pid) != term["pid"] and not term.get("daemon"):
            return 409, {"error": "the terminal process changed (pid %d, not %s); reload the page" % (term["pid"], pid)}
        if not self._claim(local_id, "taking over from a terminal"):
            return 409, {"error": "takeover already in progress", **self.jobs.get(local_id, {})}
        job = {"mode": mode, "pid": term["pid"], "start": term["start"], "daemon": bool(term.get("daemon")), "since": int(time.time()), "queue": [], "cancel": False,
               "flushed": False, "why": "", "qlock": threading.Lock()}
        self.tjobs[local_id] = job
        self.auto_off.discard(local_id)
        self.handover.pop(local_id, None)
        self._set(local_id, "waiting_terminal" if mode == "idle" else "stopping_terminal",
                  "waiting for the end of the %s's turn" % ("background session" if term.get("daemon") else "terminal") if mode == "idle" else "stopping the %s process" % ("background session" if term.get("daemon") else "terminal"))
        threading.Thread(target=self._tk_run, args=(local_id, sess, term, job), daemon=True).start()
        return 200, {"state": self.jobs[local_id]["state"], "pid": term["pid"], "mode": mode}

    def _tk_drop(self, local_id, job, why):
        """The takeover ended without a console: messages typed meanwhile were NOT delivered anywhere - tell the page (handover notice)."""
        with job["qlock"]:
            lost, job["queue"] = job["queue"], []
            job["flushed"] = True
        self.tjobs.pop(local_id, None)
        if lost:
            self.handover[local_id] = {"ts": int(time.time()), "text": "%d message(s) typed while waiting for the terminal were not sent (%s): %s" % (
                len(lost), why, " | ".join(t.split(chr(10))[-1][:80] for t in lost))}

    def _tk_run(self, local_id, sess, term, job):
        cli_id = sess["cli_id"]
        try:
            if job["mode"] == "idle":
                deadline = time.time() + 6 * 3600
                while True:
                    if job["cancel"]:
                        self._tk_drop(local_id, job, "takeover cancelled")
                        return self._set(local_id, "app", "takeover from the terminal cancelled")
                    if time.time() > deadline:
                        self._tk_drop(local_id, job, "gave up after 6 hours")
                        return self._set(local_id, "app", "takeover from the terminal gave up after 6 hours")
                    if not (self.terms.verify_daemon(term) if term.get("daemon") else self.terms.verify(term)):
                        break                                   # the terminal was closed (or replaced) by the user meanwhile: just start our process
                    ok, why = self._terminal_idle(local_id, cli_id, term)
                    job["why"] = why
                    self._set(local_id, "waiting_terminal", ("waiting: " + why) if why else "the terminal is idle")
                    if ok:
                        break
                    time.sleep(2)
            self._set(local_id, "stopping_terminal", "stopping the %s process (pid %d)" % ("background session" if term.get("daemon") else "terminal", term["pid"]))
            if self.terms._alive(term["pid"]):
                ok, how = self.terms.stop_daemon(term) if term.get("daemon") else self.terms.stop(term)
                self.log_approval(local_id, "terminal-takeover", {"pid": term["pid"], "how": how}, "ok" if ok else "failed")
                if not ok:
                    self._tk_drop(local_id, job, "the terminal could not be stopped")
                    return self._set(local_id, "error", "could not stop the terminal process: " + how)
            time.sleep(1)
            self._set(local_id, "starting_console", "starting the console process")
            self._launch(local_id, sess)
            con = self.consoles.get(local_id)
            if con is not None:                                  # the console must stay up; if it dies at once (session still held by someone) say why
                end = time.time() + 4
                while time.time() < end and con.alive():
                    time.sleep(0.5)
                if not con.alive():
                    err = " | ".join(str(e.get("text", ""))[:160] for e in con.events_since(0)[0] if e.get("kind") == "stderr")[-400:]
                    self.consoles.pop(local_id, None)
                    self._drop_lock(local_id)
                    self._tk_drop(local_id, job, "the console process ended at once")
                    return self._set(local_id, "error", "the console process of this session ended right after the takeover" + (": " + err if err else ""))
            while True:                                          # messages typed while we waited go in first, in order
                with job["qlock"]:
                    if not job["queue"]:
                        job["flushed"] = True
                        break
                    text = job["queue"].pop(0)
                self.send(local_id, text)
            self.tjobs.pop(local_id, None)
        except Exception as e:
            self._tk_drop(local_id, job, "error")
            self._set(local_id, "error", "%s: %s" % (type(e).__name__, e))

    def start(self, local_id, when_idle=False):
        if not self.allowed(local_id):
            return 403, {"error": "console mode is not allowed for this session (CONSOLE_ALLOW)"}
        sess = self.app_sessions().get(local_id)
        if not sess:
            return 404, {"error": "unknown session"}
        if self.is_locked(local_id):
            return 409, {"error": "session is already on the console"}
        dm = self.daemon_of(local_id) if sess.get("cli_id") else None
        if dm:
            return 409, {"error": "the session runs as a background session (claude daemon, pid %d): use \"Take over\"" % dm["pid"], "daemon": self.terms.brief_daemon(dm)}
        term = self.terminal_of(local_id) if sess.get("cli_id") else None
        if term:
            return 409, {"error": "the session is open in a terminal (pid %d): use \"Take over\"" % term["pid"], "terminal": self.terms.brief(term)}
        proc = self.app_process(sess["cli_id"]) if sess.get("cli_id") else None
        if proc:                                         # a live app process: never move a busy session
            idle, why = self._idle_now(local_id, sess["cli_id"], proc)
            if not idle:
                if when_idle:
                    self.pending_move[local_id] = time.time()
                    return 200, {"state": "pending", "reasons": [why]}
                return 409, {"error": "the session is busy: %s" % why, "busy": True, "reasons": [why]}
        self.pending_move.pop(local_id, None)
        if not self._claim(local_id):
            return 409, {"error": "takeover already in progress", **self.jobs.get(local_id, {})}
        self.auto_off.discard(local_id)
        self._save_auto_off()
        self.handover.pop(local_id, None)
        threading.Thread(target=self._takeover, args=(local_id, sess), daemon=True).start()
        return 200, {"state": "pausing"}

    def _idle_now(self, local_id, cli_id, proc, quiet=0):
        """(idle?, why-not): the turn ended, the file is quiet, no shell child, no live background task."""
        busy = self.busy_children(proc["ProcessId"]) if proc else None
        hs = self.history_state(cli_id, None)
        if busy:
            return False, "shell child: %s" % busy
        if hs.get("background_live"):
            return False, "%d background task(s)" % hs["background_live"]
        if not hs.get("idle"):
            return False, "turn in progress"
        if (hs.get("file_age_s") or 0) < quiet:
            return False, "quiet for %ss only" % hs.get("file_age_s")
        return True, ""

    def _rollback_result(self, local_id, ok, reason=""):
        """Tells the service whether a rollback's restart really delivered the edited text (the service keeps a 'pending' marker until then)."""
        cb = self.on_rollback_result
        if cb:
            try:
                cb(local_id, ok, reason)
            except Exception as e:
                blog.error("rollback result callback failed for %s: %s: %s", local_id, type(e).__name__, e)

    def _takeover_fail(self, local_id, reason, rb=None):
        blog.warn("takeover of %s failed: %s%s", local_id, reason, " (the edited rollback message was NOT sent)" if rb else "")
        self._set(local_id, "error", reason)
        if rb:
            self.resume_at.pop(local_id, None)
            self._rollback_result(local_id, False, reason)

    def _foreign_app_proc(self, cli_id, own_pids):
        """The first process of this session that is NOT one the bridge itself stopped a moment ago (own_pids)."""
        for p in self.app_processes(cli_id):
            if p.get("ProcessId") not in own_pids:
                return p
        return None

    def _wait_own_gone(self, local_id, cli_id, own_pids, secs=15):      # 15 s = the same wait _close() gives a process to exit
        """The console the bridge just stopped for a rollback may still be listed for a moment: wait (up to secs) until it is gone."""
        end = time.time() + secs
        while True:
            left = [p.get("ProcessId") for p in self.app_processes(cli_id) if p.get("ProcessId") in own_pids]
            if not left:
                return
            if time.time() >= end:
                blog.warn("takeover of %s: the console process(es) %s stopped for the rollback are still listed after %ds; going on without them", local_id, left, secs)
                return
            time.sleep(0.5)

    def _takeover(self, local_id, sess):
        cli_id = sess["cli_id"]
        rb = self.resume_at.get(local_id)                 # rollback in progress: {"uuid", "text", "own_pids"}
        own = set((rb or {}).get("own_pids") or ())
        try:
            if own:
                self._wait_own_gone(local_id, cli_id, own)
            proc = self._foreign_app_proc(cli_id, own)
            if proc:
                idle, why = self._idle_now(local_id, cli_id, proc)
                if not idle:                              # it became busy after the check: do not touch it
                    return self._takeover_fail(local_id, "the session is busy: %s (pid %s)" % (why, proc.get("ProcessId")), rb)
                self._set(local_id, "stopping_app", "stopping only this session's process")
                (self.state_dir / (cli_id + ".cmdline.json")).write_text(
                    json.dumps({"exe": proc.get("ExecutablePath"), "cmdline": proc.get("CommandLine"), "saved": int(time.time())}, ensure_ascii=False),
                    encoding="utf-8")
                if not self.kill_checked(proc["ProcessId"], cli_id):
                    return self._takeover_fail(local_id, "refused to stop pid %s: its command line has no --resume=%s" % (proc["ProcessId"], cli_id), rb)
                time.sleep(2)
                if self._foreign_app_proc(cli_id, own):
                    return self._takeover_fail(local_id, "the app process of the session did not stop", rb)
            last, attempt = None, 0
            for attempt in range(1, TAKEOVER_ATTEMPTS + 1):       # at most TAKEOVER_ATTEMPTS starts, then stop and report
                if rb:
                    self.resume_at[local_id] = rb                  # _launch pops it
                self._set(local_id, "starting_console", "attempt %d/%d" % (attempt, TAKEOVER_ATTEMPTS) if attempt > 1 else "")
                try:
                    self._launch(local_id, sess)
                    return
                except (MemoryGuardError, InstructionsUnknown) as e:
                    return self._takeover_fail(local_id, "%s: %s" % (type(e).__name__, e), rb)
                except Exception as e:
                    last = e
                    blog.warn("console start attempt %d/%d failed for %s: %s: %s", attempt, TAKEOVER_ATTEMPTS, local_id, type(e).__name__, e)
                    con = self.consoles.get(local_id)
                    if con and con.alive():                        # it did start: a second launch would make two writers
                        break
                    time.sleep(2)                                  # pause between attempts: the same 2 s the takeover waits after stopping a process
            return self._takeover_fail(local_id, "%s: %s (after %d attempt(s))" % (type(last).__name__, last, attempt), rb)
        except Exception as e:
            blog.error("console start failed for %s: %s: %s", local_id, type(e).__name__, e)
            self._takeover_fail(local_id, "%s: %s" % (type(e).__name__, e), rb)

    @staticmethod
    def _with_perm(argv, perm):
        """Permission mode of a console process: manual (every tool asks through the approval cards) or auto (Claude Code auto mode); no stored choice = PERMISSION_DEFAULT."""
        perm = perm or PERMISSION_DEFAULT
        out, skip = [], False
        for a in argv:
            if skip:
                skip = False
            elif a == "--permission-mode":
                skip = True
            elif not a.startswith("--permission-mode="):
                out.append(a)
        return out + ["--permission-mode", "auto" if perm == "auto" else "manual"]

    def _argv(self, cli_id, model=None, resume_at=None, effort=None, new=False, perm=None):
        argv = self._with_perm(self._argv_base(cli_id, model, effort, new), perm)
        td = os.environ.get("CONSOLE_THINKING_DISPLAY", "summarized").strip()      # without it the stream carries an empty thinking text (signature only)
        if td and "--thinking-display" not in argv:
            argv += ["--thinking-display", td]
        if resume_at:
            argv += ["--resume-session-at", resume_at]
        return argv

    def _argv_base(self, cli_id, model=None, effort=None, new=False):
        f = self.state_dir / (cli_id + ".cmdline.json")
        saved = json.loads(f.read_text(encoding="utf-8")) if (f.exists() and not new) else None
        cmdline = (saved or {}).get("cmdline") or ""
        # only a real long-lived app process (a test dummy such as a renamed cmd.exe running `ping` has none of these flags)
        if saved and "--input-format" in cmdline and "stream-json" in cmdline and "--output-format" in cmdline:
            argv = split_cmdline(saved["cmdline"])
            if not replay_argv_ok(argv):
                sys.stderr.write("saved command line of %s has flags outside the allow-list: ignored, default command used" % cli_id + chr(10))
                argv = None
        else:
            argv = None
        if argv:
            argv[0] = self._best_exe()          # the standalone claude.exe (CLAUDE_EXE), not the app's bundled copy; the app's flags are kept
            # the app starts its process with --await-initialize: it would wait for an initialize request nobody sends here
            argv = [a for a in argv if a != "--await-initialize"]
            argv = _drop_value_flags(argv, tuple(f for f, v in (("--model", model), ("--effort", effort)) if v))
            if model:
                argv += ["--model", model]
            if effort:
                argv += ["--effort", effort]
            return argv
        # No context-trimming flags by default: a resumed session keeps its own prompt, and trimming would make it lose CLAUDE.md / MCP / skills.
        argv = [self._best_exe(), "--output-format", "stream-json", "--verbose", "--input-format", "stream-json", "--include-partial-messages",
                "--permission-prompt-tool", "stdio", "--session-id" if new else "--resume", cli_id]
        if os.environ.get("CONSOLE_STRICT_MCP") == "1":
            argv.append("--strict-mcp-config")
        if model:
            argv += ["--model", model]
        if effort:
            argv += ["--effort", effort]
        return argv

    def _best_exe(self):
        """The claude.exe every console process runs: the standalone one (CLAUDE_EXE / ~/.local/bin/claude.exe). CONSOLE_USE_APP_EXE=1 brings
        back the old behaviour (the newest copy bundled with the desktop app)."""
        if os.environ.get("CLAUDE_EXE"):
            return os.environ["CLAUDE_EXE"]
        if os.environ.get("CONSOLE_USE_APP_EXE") == "1":
            import appdata
            home = Path(os.environ.get("BRIDGE_USER_HOME") or str(Path.home()))
            found = []
            app_dir = appdata.find_app_dir(home)
            for f in ((app_dir / "claude-code").glob("*/*/claude.exe") if app_dir else []):
                try:
                    found.append((tuple(int(x) for x in f.parent.parent.name.split(".")), f.stat().st_mtime, str(f)))
                except ValueError:
                    continue
            if found:
                return sorted(found)[-1][2]
        return self.claude_exe

    def _iface_args(self, local_id):
        """--mcp-config for the tiny `interface` MCP server (iface_mcp.py): list/send/read sessions, interface groups and titles. It is ADDED to the
        user's own MCP config (no --strict-mcp-config). self.iface = {"url", "token_file", "meta_file"} is set by the service; empty = off."""
        cfg = self.iface
        script = Path(__file__).with_name("iface_mcp.py")
        if not cfg or not script.exists() or os.environ.get("IFACE_MCP") == "0":
            return []
        py = sys.executable
        if Path(py).name.lower() == "pythonw.exe":
            py = str(Path(py).with_name("python.exe"))
        env = {"IFACE_CALLER": local_id, "IFACE_URL": cfg["url"], "IFACE_TOKEN_FILE": str(cfg["token_file"]), "IFACE_META_FILE": str(cfg.get("meta_file") or "")}
        if os.environ.get("IFACE_DEBUG_FILE"):
            env["IFACE_DEBUG_FILE"] = os.environ["IFACE_DEBUG_FILE"]
        return ["--mcp-config", json.dumps({"mcpServers": {"interface": {"command": py, "args": [str(script)], "env": env}}})]

    def _launch(self, local_id, sess, new=False):
        cli_id = sess["cli_id"]
        direct = os.environ.get("CONSOLE_DIRECT") == "1"        # old behaviour: claude.exe is a child of this service (dies with it)
        if not direct:
            ok, msg = host_client.memory_guard()                # never START a console when the computer is out of memory (running ones are untouched)
            if not ok:
                self.guard.update(last=msg, last_t=int(time.time()))
                self.guard["blocked"] += 1
                blog.warn("console start refused for %s: %s", local_id, msg)
                raise MemoryGuardError(msg)
        bare = self.no_instructions_of(local_id, cli_id)       # before anything else is consumed: it raises when the choice cannot be read
        pending = self.resume_at.pop(local_id, None)
        ov = self.overrides(local_id) or {}
        model = ov.get("model") or (None if (self.state_dir / (cli_id + ".cmdline.json")).exists() and not new else sess.get("model"))
        effort = ov.get("effort")
        account = self.account_for(local_id, ov)                # the session's own choice (an existing profile) or the active account
        env = self.accounts.env(account) if self.accounts else None
        try:                                                    # never block a running pin, but say loudly that it spends another profile's limits
            dup = self.accounts.email_duplicates(fetch=False).get(account) if self.accounts else None
            if dup:
                blog.warn("session %s starts on account \u00ab%s\u00bb which shares its e-mail with \u00ab%s\u00bb: it spends the limits of \u00ab%s\u00bb", local_id, account, dup[0], dup[0])
        except Exception as e:                                  # never block a start; but say the check failed
            blog.warn("session %s: duplicate-login check failed: %s: %s", local_id, type(e).__name__, e)
        env = dict(env or os.environ)                           # file checkpoints (as the desktop app records them): a rewind can restore the session's own edits
        env["CLAUDE_CODE_ENABLE_SDK_FILE_CHECKPOINTING"] = "1"
        cwd = sess.get("cwd")
        if cwd and not os.path.isdir(cwd):
            cwd = None
        argv = self._argv(cli_id, model, (pending or {}).get("uuid"), effort, new, ov.get("perm")) + self._iface_args(local_id)
        if bare:
            argv += ["--settings", no_instructions_arg()]
        self._launching.add(cli_id)
        proc = None
        try:
            if direct:
                proc = subprocess.Popen(argv, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", bufsize=1, env=env,
                                        creationflags=0x08000000 | 0x00000200 | host_client._child_priority())  # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP | (BELOW_NORMAL when the bridge runs above normal)
                attach_to_job(proc)             # dies with the service (no orphan processes)
            else:
                reg = host_client.launch_host(self.hosts_dir, {"cli_id": cli_id, "local_id": local_id, "argv": argv, "cwd": cwd,
                                                              "env": env or dict(os.environ), "account": account, "no_instructions": bare})
                proc = host_client.HostProc(reg)
                try:
                    proc.start()
                except Exception:
                    proc.kill()
                    raise
            try:
                con = Console(proc, local_id, cli_id, account)
                con.no_instructions = bare
                self.consoles[local_id] = con
                d = self.locks()
                d[local_id] = {"cli_id": cli_id, "pid": proc.pid, "since": int(time.time()), "account": account}
                if getattr(proc, "is_host", False):
                    d[local_id]["host_pid"] = proc.host_pid
                self._save_locks(d)
            except Exception:                       # never leave a console process that is not registered with a lock
                self.consoles.pop(local_id, None)
                try:
                    proc.kill()
                except Exception:
                    pass
                raise
        finally:
            self._launching.discard(cli_id)
        blog.info("console start: session %s cli %s pid %d%s account %s model %s cwd %s%s", local_id, cli_id, proc.pid,
                  " (host pid %d, %s)" % (proc.host_pid, proc.reg.get("launch")) if getattr(proc, "is_host", False) else "",
                  account, model or "(saved)", cwd or "(default)", " rollback to " + pending["uuid"] if pending else "")
        self._resend_lost(local_id, con)
        # the process prints its init line only after the first user line in stream-json mode, so "running" is set right away
        self._set(local_id, "running", ("rolled back to %s: " % pending["uuid"][:8] if pending else "") + "console pid %d (account %s)" % (proc.pid, account))
        if pending and pending.get("text"):
            con.send_user(pending["text"])         # the first message writes the new branch into the history at once
            self._rollback_result(local_id, True)

    # ---- console hosts: re-attach after a bridge restart ----
    def _attach_host(self, reg, why="start"):
        """Attach to a live console host and rebuild the Console from its event log (replay). Returns the Console or None."""
        lid, cli = reg.get("local_id") or ("cli_" + reg["cli_id"]), reg["cli_id"]
        if lid in self.consoles:
            return self.consoles[lid]
        if cli in self._launching:
            return None
        if not host_client.pid_alive(reg.get("host_pid")):
            blog.warn("console host of session %s (pid %s) is gone: registry entry dropped", lid, reg.get("host_pid"))
            host_client.drop_registry(self.hosts_dir, cli)
            return None
        proc = host_client.HostProc(reg)
        try:
            hello = proc.start()
        except (OSError, ValueError, KeyError) as e:
            blog.warn("could not attach to the console host of %s (pid %s, port %s): %s: %s", lid, reg.get("host_pid"), reg.get("port"), type(e).__name__, e)
            return None
        con = Console(proc, lid, cli, reg.get("account") or "default")
        con.started = reg.get("started") or con.started
        con.no_instructions = bool(reg.get("no_instructions"))
        self.consoles[lid] = con
        d = self.locks()
        if lid not in d or d[lid].get("pid") != proc.pid:
            d[lid] = {"cli_id": cli, "pid": proc.pid, "since": int(reg.get("started") or time.time()), "account": con.account, "host_pid": proc.host_pid}
            self._save_locks(d)
        self.handover.pop(lid, None)
        self._set(lid, "running", "console pid %d re-attached (%s)" % (proc.pid, why))
        blog.info("console host re-attached: session %s claude pid %d host pid %d, %d record(s) to replay (%s)", lid, proc.pid, proc.host_pid, hello.get("n", 0), why)
        return con

    def _cleanup_host_files(self, days=3):
        """Called at service start. Spec files (and their temp files) are deleted at once, whatever their age: they carry the full environment
        (an API key too) and a host reads and deletes its spec within moments of its launch, so any spec found here is a leftover.
        Event logs / diagnostics of hosts that are gone (no registry entry) are deleted after a few days."""
        try:
            files = list(self.hosts_dir.glob("*"))
        except OSError:
            return
        for f in files:
            if ".spec.json" in f.name:
                try:
                    f.unlink()
                    blog.warn("console host spec file left over from an earlier run deleted: %s", f.name)
                except OSError as e:
                    blog.error("console host spec file %s could NOT be deleted: %s", f.name, type(e).__name__)
        try:
            live = {r["cli_id"] for r in host_client.list_registry(self.hosts_dir)}
            for f in self.hosts_dir.glob("*"):
                cli = f.name.split(".")[0]
                if cli in live or f.suffix == ".json":
                    continue
                if time.time() - f.stat().st_mtime > days * 86400:
                    f.unlink()
        except OSError:
            pass

    def _attach_hosts(self):
        n = 0
        for reg in host_client.list_registry(self.hosts_dir):
            try:
                if self._attach_host(reg, "service start"):
                    n += 1
            except Exception as e:
                blog.error("host attach failed: %s: %s", type(e).__name__, e)
        return n

    def hosts_health(self):
        """For /health: registry entries, attached ones, the memory / start guard."""
        reg = host_client.list_registry(self.hosts_dir)
        att = [(lid, c.proc.brief()) for lid, c in list(self.consoles.items()) if getattr(c.proc, "is_host", False)]
        ms = host_client.mem_status()
        return {"registered": len(reg), "attached": sum(1 for _, b in att if b["attached"]), "alive": sum(1 for _, b in att if b["alive"]),
                "consoles": [{"session": lid, **b} for lid, b in att], "memory": {**ms, "min_free_commit_mb": host_client.min_free_commit_mb(),
                "start_blocked": ms["free_commit_mb"] is not None and ms["free_commit_mb"] < host_client.min_free_commit_mb()},
                "starts_refused": self.guard["blocked"], "last_refusal": self.guard["last"]}

    def _unsent_file(self, local_id):
        return self.state_dir / "unsent" / (local_id + ".json")

    def _save_unsent(self, local_id, texts):
        try:
            f = self._unsent_file(local_id)
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(json.dumps(texts, ensure_ascii=False), encoding="utf-8")
        except OSError as e:
            blog.warn("could not keep unsent messages of %s: %s", local_id, e)

    def _resend_lost(self, local_id, con):
        """Messages that were written to a console process that then crashed, and that never reached the transcript, go to the new process first."""
        f = self._unsent_file(local_id)
        try:
            texts = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            return
        try:
            f.unlink()
        except OSError:
            pass
        path = self.history_path(con.cli_id)
        try:
            body = Path(path).read_text(encoding="utf-8", errors="replace") if path else ""
        except OSError:
            body = ""
        for t in texts:
            if json.dumps(t, ensure_ascii=False)[1:-1][:200] in body:
                continue                                     # the process had already recorded it
            try:
                con.send_user(t)
                blog.info("console %s: re-sent a message lost in the crash of the previous process: %r", local_id, t[:80])
            except (OSError, ValueError) as e:
                blog.warn("console %s: could not re-send a lost message: %s", local_id, e)

    # ---- talking ----
    def send(self, local_id, text):
        con = self.consoles.get(local_id)
        if not con or not con.alive():
            return 409, {"error": "session is not on the console"}
        # the instructions choice was switched and the turn has ended, but the monitor has not closed the process yet: never write to the old one
        if not con.closing and self._instructions_stale(local_id, con) and not self.live_work(local_id, con):
            self._close_for_instructions(local_id, con)
            return self.send_direct(local_id, text)
        if con.finish_after_turn:
            return 409, {"error": "the app took this session over; the console is closing"}
        try:
            con.send_user(text)
        except (OSError, ValueError) as e:
            return 409, {"error": "console process is not accepting input: %s" % e}
        return 200, {"ok": True}

    def send_direct(self, local_id, text):
        """The daily way of sending (relay is a spare): write to the session's console process, starting it first when the session is not
        on the console yet. An app process of the same session is taken over only when it is idle; a busy one is never touched."""
        t0 = time.time()
        job = self.tjobs.get(local_id)
        if job:                                                   # a takeover from a terminal is under way: the message waits for it
            with job["qlock"]:
                if not job["flushed"]:
                    if len(job["queue"]) >= 20:
                        return 409, {"error": "too many messages are waiting for the terminal takeover"}
                    job["queue"].append(text)
                    return 200, {"ok": True, "queued": True, "queued_for": "terminal takeover"}
        while True:
            con = self.consoles.get(local_id)
            if con and con.alive():
                return self.send(local_id, text)
            job = self.jobs.get(local_id)
            if job and job["state"] in BUSY_STATES and time.time() - t0 < 40:
                time.sleep(1)                       # a start / hand-over of this session is running: wait for it, then send
                continue
            break
        if not self.allowed(local_id):
            return 403, {"error": "console mode is not allowed for this session (CONSOLE_ALLOW)"}
        sess = self.app_sessions().get(local_id)
        if not sess or not sess.get("cli_id"):
            return 404, {"error": "unknown session"}
        if self.is_locked(local_id):
            return 409, {"error": "the console of this session is being restored; try again in a few seconds"}
        dm = self.daemon_of(local_id)
        if dm:
            return 409, {"error": "the session runs as a background session (claude daemon, pid %d): take it over first (\"Take over when idle\")" % dm["pid"],
                         "daemon": self.terms.brief_daemon(dm)}
        term = self.terminal_of(local_id)
        if term:
            return 409, {"error": "the session is open in a terminal (pid %d): take it over first (\"Take over when idle\"), or close the terminal" % term["pid"],
                         "terminal": self.terms.brief(term)}
        proc = self.app_process(sess["cli_id"])
        if proc:
            idle, why = self._idle_now(local_id, sess["cli_id"], proc)
            if not idle:
                return 409, {"error": "the session is busy in the app (%s); wait until it is idle" % why, "busy": True}
        self.pending_move.pop(local_id, None)
        if not self._claim(local_id, "starting the console for a message"):
            return 409, {"error": "the session is changing mode; try again in a few seconds", **self.jobs.get(local_id, {})}
        self.handover.pop(local_id, None)
        self._takeover(local_id, sess)
        con = self.consoles.get(local_id)
        if not con or not con.alive():
            return 409, {"error": "could not start the console: %s" % self.jobs.get(local_id, {}).get("detail", "unknown error")}
        code, obj = self.send(local_id, text)
        if code == 200:
            obj["started"] = True
        return code, obj

    def _instructions_stale(self, local_id, con, read=None):
        """True when the running process does not match the choice of its session. An unreadable choice never counts: a running process is left alone."""
        try:
            return (read or self.no_instructions_of)(local_id, getattr(con, "cli_id", None)) != getattr(con, "no_instructions", False)
        except InstructionsUnknown:
            return False

    def _close_for_instructions(self, local_id, con):
        self._close(local_id, con, "closed to switch the instructions (starts again with the next message)", who="instructions switch")

    def _instructions_scan(self):
        """A switch made while the session was working: the process is closed once it has no live work. Compares the running process with the stored
        choice, so it needs no list in memory and survives a bridge restart."""
        live = [(lid, con) for lid, con in list(self.consoles.items()) if con.alive() and not con.closing]
        if not live:
            return
        try:
            read = self.instructions_snapshot()          # one read of the file for all consoles
        except InstructionsUnknown:
            return
        for lid, con in live:
            if self._instructions_stale(lid, con, read) and not self.live_work(lid, con):
                self._close_for_instructions(lid, con)

    def change_instructions(self, local_id, want, when_idle=False):
        """The choice of this session was (or, for the 409, is about to be) changed; the same rules as change_cwd: an idle process is closed at once,
        a working one is never cut."""
        con = self.consoles.get(local_id)
        if not con or not con.alive():
            return 200, {"ok": True, "route": "stored", "closed": False}
        if con.no_instructions == want:
            return 200, {"ok": True, "route": "unchanged", "closed": False}
        why = self.live_work(local_id, con)
        if why:
            if not when_idle:
                return 409, {"error": "the session is working (%s); wait for the end of the turn or choose \"when idle\"" % "; ".join(why), "busy": why, "can_when_idle": True}
            return 200, {"ok": True, "route": "when_idle", "scheduled": True, "busy": why}
        self._close_for_instructions(local_id, con)
        return 200, {"ok": True, "route": "restart", "closed": True}

    def new_session(self, cwd, text, model=None, effort=None, cli_id=None, account=None, no_instructions=False):
        """A brand-new session started here (no relay, no chip in the app): console process with --session-id, first message sent at once.
        Returns the id the page can open: cli_<uuid> (the session appears in the list when its history file exists).
        cli_id: the caller may fix it in advance (create_session stores it on the request before the launch, so a late host can be found)."""
        cli_id = cli_id or str(uuid.uuid4())
        local_id = "cli_" + cli_id
        sess = {"local_id": local_id, "cli_id": cli_id, "cwd": cwd, "model": None, "archived": False}
        if not self._claim(local_id, "new session"):
            return 409, {"error": "busy"}
        try:
            if (model or effort or account or no_instructions) and getattr(self, "store_override", None):
                self.store_override(local_id, model, effort, account=account or None,       # read by _launch (account: inherited or chosen pin)
                                    **({"no_instructions": True} if no_instructions else {}))
            if no_instructions and not self.no_instructions_of(local_id, cli_id):           # ordered without: never start with them silently
                raise RuntimeError("the choice \"without instructions\" could not be stored")
            self._set(local_id, "starting_console", "new session")
            self._launch(local_id, sess, new=True)
            self.consoles[local_id].send_user(text)
        except Exception as e:
            con = self._adopt_late_host(local_id, cli_id, e)
            if con is not None:
                try:
                    con.send_user(text)
                    return 200, {"ok": True, "session_id": local_id, "state": "started", "adopted": True}
                except Exception as e2:
                    e = e2
            self._set(local_id, "error", "%s: %s" % (type(e).__name__, e))
            blog.warn("new session %s could not start (cwd %s): %s: %s", local_id, cwd, type(e).__name__, e)
            out = {"error": "could not start the session: %s" % e, "cli_id": cli_id}
            if isinstance(e, host_client.HostStartError) and not e.dead_confirmed:
                out["host_unconfirmed"] = True             # the host may still register later under cli_id (see adopt_registered)
            return (503 if isinstance(e, MemoryGuardError) else 500), out
        return 200, {"ok": True, "session_id": local_id, "state": "started"}

    ADOPT_CATCHUP_S = 10          # wait for the replay of an attached host before judging "nobody wrote to it yet" (replay is local, normally < 1 s)

    def adopt_registered(self, cli_id, text):
        """A console host of an earlier start (cli_id) is running: attach to it if needed and send the first message unless it already got one.
        A console that is ALREADY attached (the 20-s host scan or the start-up attach found it) counts too - the caller must never start a second
        session next to it. -> (200, {...}) like new_session, or None when no live console / registry entry exists for cli_id."""
        lid = "cli_" + cli_id
        con = self.consoles.get(lid)
        if con is None:
            con = self._adopt_late_host(lid, cli_id, RuntimeError("earlier start failed"))
        if con is None or not con.alive():
            return None
        t0 = time.time()
        while not con.caught_up() and time.time() - t0 < self.ADOPT_CATCHUP_S:
            time.sleep(0.1)
        if con.last_send or getattr(con, "user_inputs", 0):
            blog.warn("session %s: the console host of an earlier start already has its first message: adopted as it is", lid)
            return 200, {"ok": True, "session_id": lid, "state": "started", "adopted": True, "already_had_message": True}
        con.send_user(text)
        return 200, {"ok": True, "session_id": lid, "state": "started", "adopted": True}

    def _adopt_late_host(self, local_id, cli_id, exc):
        """A new session's launch raised, but its console host may have registered after all (late registration): adopt that host instead of
        failing, so the session is not left as an orphan and a retry does not start a duplicate. -> the Console, or None."""
        if isinstance(exc, MemoryGuardError) or local_id in self.consoles:
            return None
        try:
            reg = next((r for r in host_client.list_registry(self.hosts_dir) if r.get("cli_id") == cli_id), None)
            if not reg:
                return None
            con = self._attach_host(reg, "late registration after: %s" % exc)
        except Exception as e:
            blog.warn("new session %s: a registry entry appeared after the failed start but could not be adopted: %s: %s", local_id, type(e).__name__, e)
            return None
        if con is not None:
            blog.warn("new session %s: start reported %s: %s, but its console host registered: adopted (host pid %s)", local_id, type(exc).__name__, exc,
                      reg.get("host_pid"))
        return con

    def account_for(self, local_id, ov=None, names=None, active=None):
        """The account a session's process must run under: its own choice (override "account", an existing profile) else the active account.
        A choice that points at a profile that no longer exists is ignored loudly (in the log).
        ov / names / active: values the caller already read (the session list does this for many sessions; each default re-reads files)."""
        if not self.accounts:
            return "default"
        want = ((ov if ov is not None else self.overrides(local_id)) or {}).get("account")
        if want:
            if want in (names if names is not None else self.accounts.names()):
                return want
            blog.warn("session %s is switched to account %s, which no longer exists: using the active account", local_id, want)
        return active if active is not None else self.accounts.active_name()

    def stale_sessions(self):
        """Console processes that run under another account than their target (account_for): [{local_id, account, target, state, reasons, scheduled}].
        state: "idle" (nothing running) or "live" (a turn, tool call, background task or permission request)."""
        out = []
        for lid, con in list(self.consoles.items()):
            target = self.account_for(lid)
            if not con.alive() or con.account == target:
                continue
            why = self.live_work(lid, con)
            out.append({"local_id": lid, "account": con.account, "target": target, "state": "live" if why else "idle", "reasons": why,
                        "scheduled": lid in self.restart_pending})
        return out

    def restart_running(self, mode="now", ids=None):
        """After an account switch: close the console processes that run under another account than their target; a closed session starts again,
        under the new account, with its next message. mode "now": idle ones are closed at once; mode "when_idle": each is closed when it has been
        quiet for a minute. A process with live work is NEVER cut: it is put on the restart list and closed when its work has ended (counted in
        `scheduled`; `busy` = the same number). ids: only these sessions (None = all)."""
        active = self.accounts.active_name() if self.accounts else "default"
        closed, scheduled = [], []
        quiet = 0 if mode == "now" else 60
        for st in self.stale_sessions():
            lid = st["local_id"]
            con = self.consoles.get(lid)
            if con is None or (ids is not None and lid not in ids):
                continue
            if st["state"] == "live" or quiet:
                self.restart_pending[lid] = {"t": time.time(), "quiet": quiet}
                scheduled.append(lid)
                blog.info("account switch: console %s will be closed when %s (%s)", lid, "its live work has ended" if st["state"] == "live"
                          else "it has been quiet for a minute", "; ".join(st["reasons"]) or "idle")
                continue
            self._close(lid, con, "closed after an account switch (starts again with the next message)", who="account switch")
            closed.append(lid)
        return 200, {"closed": len(closed), "busy": len(scheduled), "scheduled": len(scheduled), "active": active, "mode": mode}

    def remember_move(self):
        """"Move ALL sessions": every console that runs under another account than its target now is remembered on disk until it has moved. restart_pending
        alone forgets it after 6 hours and at a bridge restart, and a session that works all day then stayed on the old account."""
        now = time.time()
        for st in self.stale_sessions():
            self.account_move[st["local_id"]] = now
        self._write_state("account_move.json", self.account_move)

    def _account_move_scan(self):
        """Keeps the remembered consoles on the restart list. Dropped: one that runs under its target account, and one without a process for a day (its next
        start takes the right account anyway; right after a bridge restart the consoles are not attached yet, so a missing one is not dropped at once)."""
        gone = []
        for lid, t in list(self.account_move.items()):
            con = self.consoles.get(lid)
            if con and con.alive():
                if con.account == self.account_for(lid):
                    gone.append(lid)
                elif lid not in self.restart_pending:
                    self.restart_pending[lid] = {"t": time.time(), "quiet": 0}
                    blog.info("account move: console %s still runs under %s: it will be closed when its work has ended", lid, con.account)
            elif time.time() - t > 86400:
                gone.append(lid)
        if gone:
            for lid in gone:
                self.account_move.pop(lid, None)
            self._write_state("account_move.json", self.account_move)

    def _pin_mismatch_scan(self):
        """A session the user PINNED to an account (override "account", an existing profile) whose process runs under another one is put on the
        restart list: the choice is explicit, so it takes effect when the work ends. Never cuts live work (the tick below waits). Sessions that
        merely follow a switched ACTIVE account are not touched (the user decides with the restart button)."""
        names = self.accounts.names() if self.accounts else []
        for lid, con in list(self.consoles.items()):
            if lid in self.restart_pending or not con.alive():
                continue
            pin = (self.overrides(lid) or {}).get("account")
            if pin and pin in names and con.account != pin:
                self.restart_pending[lid] = {"t": time.time(), "quiet": 0}
                blog.info("account pin: console %s runs under %s but the session is pinned to %s: it will be closed when its work has ended", lid, con.account, pin)

    def change_cwd(self, local_id, new_cwd, when_idle=False):
        """The working folder of the session was changed (the override is stored by the caller): close an idle process so that the next message starts
        it in the new folder with --resume <same uuid> (Claude Code finds the transcript by the uuid whatever the folder). A process with live work is
        never cut: 409 with `can_when_idle`, or (when_idle) it is closed as soon as its work has ended."""
        con = self.consoles.get(local_id)
        if not con or not con.alive():
            return 200, {"ok": True, "route": "stored", "closed": False}
        why = self.live_work(local_id, con)
        if why:
            if not when_idle:
                return 409, {"error": "the session is working (%s); wait for the end of the turn or choose \"when idle\"" % "; ".join(why), "busy": why, "can_when_idle": True}
            self.cwd_pending[local_id] = {"t": time.time(), "cwd": new_cwd}
            blog.info("working folder change: console %s will be closed when its live work has ended (%s); new folder %s", local_id, "; ".join(why), new_cwd)
            return 200, {"ok": True, "route": "when_idle", "scheduled": True, "busy": why}
        self.cwd_pending.pop(local_id, None)
        self._close(local_id, con, "closed to change the working folder to %s (starts again there with the next message)" % new_cwd, who="folder change")
        return 200, {"ok": True, "route": "restart", "closed": True}

    def _cwd_pending_tick(self):
        for lid, rec in list(self.cwd_pending.items()):
            con = self.consoles.get(lid)
            if not con or not con.alive() or time.time() - rec["t"] > 6 * 3600:     # 6 h: the same lifetime as an account-restart entry
                self.cwd_pending.pop(lid, None)
                continue
            if self.live_work(lid, con):
                continue
            self.cwd_pending.pop(lid, None)
            self._close(lid, con, "closed to change the working folder to %s (its work has ended; starts again there with the next message)" % rec["cwd"], who="folder change")

    def _restart_pending_tick(self):
        for lid, rec in list(self.restart_pending.items()):
            con = self.consoles.get(lid)
            if not con or not con.alive() or con.account == self.account_for(lid) or time.time() - rec["t"] > 6 * 3600:
                self.restart_pending.pop(lid, None)
                continue
            if self.live_work(lid, con) or time.time() - con.last_activity < rec.get("quiet", 0):
                continue
            self.restart_pending.pop(lid, None)
            self._close(lid, con, "closed after an account switch (its work has ended; starts again with the next message)", who="account switch")

    def status(self, local_id):
        con = self.consoles.get(local_id)
        sess = self.app_sessions().get(local_id) or {}
        competing = self.jobs.get(local_id, {}).get("state") == "handing_over"   # set by the monitor thread; no process scan per request
        job = self.jobs.get(local_id, {"state": "app" if not self.is_locked(local_id) else "running", "detail": ""})
        term = None if self.is_locked(local_id) else self.terminal_of(local_id)
        dm = None if self.is_locked(local_id) else self.daemon_of(local_id)
        cands = [] if (term or dm or self.is_locked(local_id)) else [self.terms.brief(t) for t in self.terminal_candidates(local_id)]
        tj = self.tjobs.get(local_id)
        return 200, {
            **job, "locked": self.is_locked(local_id),
            "terminal": self.terms.brief(term) if term else None, "daemon": self.terms.brief_daemon(dm) if dm else None, "terminal_candidates": cands,
            "terminal_takeover": ({"mode": tj["mode"], "pid": tj["pid"], "since": tj["since"], "queued": len(tj["queue"]), "why": tj["why"]} if tj else None), "alive": bool(con and con.alive()), "busy": bool(con and con.busy),
            "competing_app_process": competing, "allowed": self.allowed(local_id),
            "relay": bool(self.relay_on()), "account": con.account if con else None,
            "stale_account": bool(con and self.accounts and con.account != self.account_for(local_id)),
            "paid": bool(con and self.accounts and self.accounts.is_api(con.account)), "scheduled_restart": local_id in self.restart_pending,
            "auto": self.auto_enabled(local_id), "pending_move": local_id in self.pending_move, "handover": (self.handover.get(local_id) if time.time() - (self.handover.get(local_id) or {}).get("ts", 0) < 900 else None),
            "notice": "The app screen will show console messages only after the whole app is restarted.",
            "approvals": [{"request_id": k, **v} for k, v in (con.approvals.items() if con else []) if v["status"] == "pending"],
        }

    def events(self, local_id, since):
        con = self.consoles.get(local_id)
        if not con:
            return 200, {"events": [], "seq": 0, "alive": False, "busy": False}
        try:
            since = max(0, int(since or 0))
        except (TypeError, ValueError):
            since = 0
        ev, seq = con.events_since(since)
        return 200, {"events": ev, "seq": seq, "alive": con.alive(), "busy": con.busy}

    def rollback(self, local_id, uuid_, text):
        """Roll the conversation back to a message: the console process is (re)started with --resume-session-at <uuid> and the first
        message goes in at once, so the history continues from that message (the later messages stay in the file as an abandoned branch)."""
        if not self.allowed(local_id):
            return 403, {"error": "console mode is not allowed for this session (CONSOLE_ALLOW)"}
        sess = self.app_sessions().get(local_id)
        if not sess or not sess.get("cli_id"):
            return 404, {"error": "unknown session"}
        con = self.consoles.get(local_id)
        own_pids = []                                      # the console the bridge stops here must not block its own takeover
        if con and con.alive():
            why = self.live_work(local_id, con)
            if why:
                return 409, {"error": "the session has live work (%s): stop it first" % "; ".join(why)}
            self.auto_off.add(local_id)
            self._save_auto_off()
            own_pids.append(con.proc.pid)
            self._close(local_id, con, "restarting for a rollback", who="rollback request")
        self.resume_at[local_id] = {"uuid": uuid_, "text": text, "own_pids": own_pids}
        if not self._claim(local_id, "rollback to %s" % uuid_[:8]):
            self.resume_at.pop(local_id, None)
            return 409, {"error": "takeover already in progress", **self.jobs.get(local_id, {})}
        self.auto_off.discard(local_id)
        self._save_auto_off()
        threading.Thread(target=self._takeover, args=(local_id, sess), daemon=True).start()
        return 200, {"state": "pausing"}

    def set_auto(self, local_id, on):
        if not self.auto:
            return 409, {"error": "automatic takeover is turned off (sessions go through the relay; use Move to console by hand)"}
        if not self.allowed(local_id):
            return 403, {"error": "console mode is not allowed for this session (CONSOLE_ALLOW)"}
        if on:
            self.auto_on.add(local_id)
            self.auto_off.discard(local_id)
        else:
            self.auto_on.discard(local_id)
            self.auto_off.add(local_id)
        self._save_auto_off()
        return 200, {"auto": bool(on)}

    def apply_settings(self, local_id, model, effort):
        """Model / effort of a session that is on the console: applied to the live process (flag settings, this run only)."""
        con = self.consoles.get(local_id)
        if not con or not con.alive():
            return 409, {"error": "session is not on the console"}
        settings = {}
        if model:
            settings["model"] = model
        if effort:
            settings["effortLevel"] = effort
        try:
            con._write({"type": "control_request", "request_id": "set-%d" % int(time.time() * 1000),
                        "request": {"subtype": "apply_flag_settings", "settings": settings}})
        except (OSError, ValueError) as e:
            return 409, {"error": "console process is not accepting input: %s" % e}
        con.push("settings", settings=settings)
        return 200, {"ok": True, "route": "console", "applied": settings}

    def apply_perm(self, local_id, mode):
        """Session permission mode changed on the page. A running process is switched live; if it refuses and is idle it is closed (it starts
        again with the next message in the new mode); a busy one keeps its mode until it is restarted."""
        con = self.consoles.get(local_id)
        if not con or not con.alive():
            return 200, {"ok": True, "route": "stored"}
        try:
            if con.set_permission_mode("auto" if mode == "auto" else "default"):
                con.push("settings", settings={"permissionMode": mode})
                return 200, {"ok": True, "route": "console", "live": True}
        except (OSError, ValueError):
            pass
        if self.live_work(local_id, con):
            return 200, {"ok": True, "route": "stored", "note": "the running process has live work and keeps its mode until it is restarted"}
        self._close(local_id, con, "closed to change the permission mode (starts again with the next message)", who="permission mode change")
        return 200, {"ok": True, "route": "restart"}

    def interrupt(self, local_id):
        con = self.consoles.get(local_id)
        if not con or not con.alive():
            return 409, {"error": "session is not on the console"}
        try:
            con.interrupt()
        except (OSError, ValueError) as e:
            return 500, {"error": "interrupt failed: %s" % e}
        return 200, {"ok": True}

    def approve(self, local_id, request_id, allow):
        con = self.consoles.get(local_id)
        if not con:
            return 409, {"error": "session is not on the console"}
        return (200, {"ok": True}) if con.decide(request_id, bool(allow), self.log_approval) else (404, {"error": "no such pending request"})

    # ---- giving it back (path D) ----
    def stop(self, local_id):
        """the user pressed "Return to the app": pending requests are denied, the running turn may end, then the process is closed."""
        con = self.consoles.get(local_id)
        self.auto_off.add(local_id)          # he gave it back by hand: do not take it over again by itself
        self._save_auto_off()
        if not con:
            self._drop_lock(local_id)
            self._set(local_id, "app", "returned to the app")
            return 200, {"state": "app"}
        con.deny_all_pending(self.log_approval)
        threading.Thread(target=self._giveback, args=(local_id, con, "returned to the app"), daemon=True).start()
        self._set(local_id, "returning", "waiting for the end of the console turn")
        return 200, {"state": "returning"}

    def _giveback(self, local_id, con, note):
        t0 = time.time()
        while con.alive() and self.live_work(local_id, con):
            if time.time() - t0 > IDLE_WAIT_SECONDS:
                blog.warn("return to the app: console %s still has live work after %d min (%s); NOT stopped", local_id, IDLE_WAIT_SECONDS // 60, "; ".join(self.live_work(local_id, con)))
                return self._set(local_id, "running", "the console still has live work (%s); not stopped" % "; ".join(self.live_work(local_id, con)))
            con.deny_all_pending(self.log_approval)
            time.sleep(2)
        self._close(local_id, con, note, who="Return to the app (user)")

    def _close(self, local_id, con, note, who="bridge"):
        con.closing = "%s: %s" % (who, note)
        left = con.live_work()
        blog.info("console stop requested: session %s pid %d by %s: %s%s", local_id, con.proc.pid, who, note,
                  " (WARNING: live work is lost: %s)" % "; ".join(left) if left else "")
        try:
            con.proc.stdin.close()
        except Exception:
            pass
        try:
            con.proc.wait(timeout=15)
            self._exited[con.proc.pid] = time.time()
        except Exception:
            con.proc.kill()                                                   # host: its job object ends claude and its children; direct: Popen.kill
            try:
                con.proc.wait(timeout=5)
                self._exited[con.proc.pid] = time.time()
            except Exception:
                subprocess.run(["taskkill", "/PID", str(con.proc.pid), "/T", "/F"], capture_output=True)
        self._release(con)
        self.consoles.pop(local_id, None)
        self._drop_lock(local_id)
        self._set(local_id, "app", note)

    # ---- monitor: dead consoles, the race with the app, orphans after a service restart, auto-takeover ----
    def _monitor(self):
        while True:
            time.sleep(MONITOR_SECONDS)
            try:
                self._tick()
            except Exception as e:
                self.log_approval("-", "monitor", {"error": "%s: %s" % (type(e).__name__, e)}, "error")

    def _auto_candidates(self, sessions):
        if not self.auto:
            return []
        if "*" in self.auto_allow:
            return [l for l in sessions if self.allowed(l)]
        return [l for l in (self.auto_allow | self.auto_on) if self.allowed(l)]

    def _rival_writing(self, con):
        """True when the transcript changed after the console's last activity: someone else (the app process) wrote to the session."""
        try:
            path = self.history_path(con.cli_id)
            return bool(path) and Path(path).stat().st_mtime > con.last_activity + 3
        except OSError:
            return False

    def _handle_rivals(self, lid, con, rivals):
        """Another claude.exe runs the same session (the desktop app starts one whenever it shows the session, Remote Control included).
        Policy "console" (default): an IDLE app process is stopped, the console keeps the session. An app process that writes to the transcript
        (the user typed in the app), a terminal process, or policy "app": the session is handed over, but only after the console's live work ended."""
        tpids = {t["pid"] for t in self.terms.scan()}
        now = time.time()
        for r in rivals:
            if (lid, r["ProcessId"]) not in self._rival_seen:
                self._rival_seen[(lid, r["ProcessId"])] = now
                blog.warn("rival process detected for session %s: pid %s%s, command line: %s; console pid %d, live work: %s; policy %s",
                          lid, r["ProcessId"], " (terminal)" if r["ProcessId"] in tpids else "", (r.get("CommandLine") or "")[:240], con.proc.pid,
                          "; ".join(con.live_work()) or "none", RIVAL_POLICY)
        writing = self._rival_writing(con)
        terminal = any(r["ProcessId"] in tpids for r in rivals)
        if not con.finish_after_turn and RIVAL_POLICY == "console" and not writing and not terminal:
            for r in rivals:
                age = now - self._rival_seen.get((lid, r["ProcessId"]), now)
                if age < 10:                                  # seen at least twice, still quiet: only then is it stopped
                    continue
                ok = self.kill_checked(r["ProcessId"], con.cli_id)
                blog.warn("idle app process pid %s of session %s %s (policy console: the console keeps the session)",
                          r["ProcessId"], lid, "stopped" if ok else "could NOT be stopped (command line check failed)")
                self._rival_seen.pop((lid, r["ProcessId"]), None)
                self._rival_stopped[lid] = now
            return
        if not con.finish_after_turn:
            con.finish_after_turn = True
            self.auto_off.add(lid)
            self._save_auto_off()
            why = "terminal process" if terminal else ("it writes to the session" if writing else "policy app")
            blog.warn("hand-over decided for session %s (%s); console pid %d, live work: %s", lid, why, con.proc.pid, "; ".join(con.live_work()) or "none")
            self.handover[lid] = {"ts": int(now), "text": "The app started its own process of this session (%s). The console will be closed when its running work has ended." % why}
        left = con.live_work()
        if not left:
            self._close(lid, con, "handed over: the app runs this session now", who="rival process hand-over")
        else:
            self._set(lid, "handing_over", "the app started its own process; the console is finishing: " + "; ".join(left))

    @staticmethod
    def _release(con):
        """The console process is over: tell its host to end (a host without a reader would linger for hours)."""
        fn = getattr(con.proc, "release", None)
        if fn:
            try:
                fn()
            except Exception:
                pass

    def _console_died(self, lid, con):
        code = con.proc.returncode
        self._release(con)
        self.consoles.pop(lid, None)
        self._drop_lock(lid)
        if con.closing:
            self._set(lid, "app", "console process ended")
            return
        tail = " | ".join(con.stderr_tail)[-400:]
        lost = list(con.unanswered)
        text = "The console process ended unexpectedly (code %s)%s." % (code, ": " + tail if tail else "")
        if lost:
            self._save_unsent(lid, lost)
            text += " %d message(s) may not have been processed; they are sent again with the next start if they are not in the history." % len(lost)
        blog.error("console %s pid %d ended unexpectedly: code %s; unanswered messages %d; last stderr: %s", lid, con.proc.pid, code, len(lost), tail or "(none)")
        self.crashed[lid] = {"ts": int(time.time()), "code": code, "text": text}
        self.handover[lid] = {"ts": int(time.time()), "text": text}
        self._set(lid, "error", "console process ended unexpectedly (code %s)" % code)

    def _tick(self):
        sessions = self.app_sessions() if (self.auto or self.pending_move) else {}
        cands = self._auto_candidates(sessions)
        for lid, t0 in list(self.pending_move.items()):   # "move when idle" requests: executed here, dropped after 6 hours
            if time.time() - t0 > 6 * 3600 or self.is_locked(lid) or lid in self.consoles:
                self.pending_move.pop(lid, None)
            elif lid not in cands:
                cands.append(lid)
        if time.time() - self._host_scan_t > 20:               # hosts that run but are not attached (bridge thread restarted, attach failed earlier)
            self._host_scan_t = time.time()
            self._attach_hosts()
        if not self.consoles and not self.locks() and not cands:
            return                                         # nothing to watch: no process listing at all
        self._close_idle()
        if self.cwd_pending:
            self._cwd_pending_tick()
        self._instructions_scan()
        if self.accounts:
            self._pin_mismatch_scan()
            if self.account_move:
                self._account_move_scan()
            self._restart_pending_tick()
        procs = cim_json("-Filter \"Name='claude.exe'\"")
        for lid, con in list(self.consoles.items()):
            if not con.alive():
                self._console_died(lid, con)
                continue
            if not con.caught_up():                       # state is still being rebuilt from the host's log: decide nothing yet
                continue
            rivals = self.app_processes(con.cli_id, con.proc.pid, procs, terminals=True)
            if rivals:                                     # the app started its own process on the same history
                self._handle_rivals(lid, con, rivals)
            else:
                for k in [k for k in self._rival_seen if k[0] == lid]:
                    self._rival_seen.pop(k, None)
                if con.finish_after_turn and not con.closing:        # the rival went away before the console was closed: keep the session
                    con.finish_after_turn = False
                    self.handover.pop(lid, None)
                    self._set(lid, "running", "the app process is gone; the console keeps the session")
                    blog.info("hand-over of session %s cancelled: the rival process is gone", lid)
        for lid, v in list(self.locks().items()):         # a lock without a Console object = the service was restarted while the process lived
            if lid not in self.consoles:
                pid, cli = v.get("pid"), v.get("cli_id")
                reg = next((r for r in host_client.list_registry(self.hosts_dir) if r.get("cli_id") == cli), None)
                if reg and host_client.pid_alive(reg.get("host_pid")):     # a live host: re-attach, NEVER kill (its claude and their work keep running)
                    if self._attach_host(reg, "lock without a console") or cli in self._launching:
                        continue
                    blog.warn("console host of %s is alive but did not accept the attach; lock kept, will retry", lid)
                    continue
                alive = bool(pid and self._pid_alive(pid))
                killed = self.kill_checked(pid, cli) if alive else False     # its stdin pipe is gone, nobody can talk to it any more
                blog.warn("stale console lock of session %s: pid %s %s", lid, pid, ("alive, stopped" if killed else "alive, NOT stopped") if alive else "already gone")
                self._drop_lock(lid)
                self._set(lid, "app", "stale console lock removed")
        for lid in cands:
            self._auto_takeover(lid, sessions.get(lid), procs)

    def _close_idle(self):
        """A console process that has been quiet for CONSOLE_IDLE_CLOSE_MIN minutes (default 120; 0 = never) is closed to free memory: the next
        message starts it again with --resume. Never closed while it has live work (turn, permission request, tool call, background shell, subagent)."""
        try:
            limit = float(os.environ.get("CONSOLE_IDLE_CLOSE_MIN", "120")) * 60
        except ValueError:
            limit = 7200
        if limit <= 0:
            return
        now = time.time()
        for lid, con in list(self.consoles.items()):
            if not con.alive() or now - con.last_activity < limit or not con.caught_up():
                continue
            job = self.jobs.get(lid)
            if job and job["state"] in BUSY_STATES:
                continue
            left = self.live_work(lid, con)
            if left:
                con.last_activity = now - limit + min(600, max(5, limit / 2))      # check again later
                blog.info("idle close of %s postponed: live work: %s", lid, "; ".join(left))
                continue
            self._close(lid, con, "closed after %s idle minutes (starts again with the next message)" % round(limit / 60, 1), who="idle timer")

    def _auto_takeover(self, lid, sess, procs):
        wanted = lid in self.pending_move                  # asked for by hand: not blocked by "given back" / quiet-time rules
        if lid in self.consoles or self.is_locked(lid) or (lid in self.auto_off and not wanted):
            return
        job = self.jobs.get(lid)
        if job and job["state"] in BUSY_STATES:
            return
        if job and job["state"] == "error" and time.time() - job["since"] < 600:
            return
        if not sess or sess.get("archived") or not sess.get("cli_id"):
            return
        found = self.app_processes(sess["cli_id"], None, procs)
        if not found:                                      # asleep: never woken from the console by itself
            if wanted:                                     # it went to sleep while we waited: forget the request, say so
                self.pending_move.pop(lid, None)
                self._set(lid, "app", "the session went to sleep before it could be moved")
            return
        proc = found[0]
        quiet = 10 if wanted else AUTO_IDLE_SECONDS
        age = self.history_age(sess["cli_id"])             # cheap file-time check first; parsing the history is expensive
        if age is not None and age < quiet:
            return
        idle, why = self._idle_now(lid, sess["cli_id"], proc, quiet=quiet)
        if not idle:
            return
        if not self._claim(lid, "moving to the console: the session is idle" if wanted else "automatic takeover: the session is idle"):
            return
        self.pending_move.pop(lid, None)
        if wanted:
            self.auto_off.discard(lid)
            self._save_auto_off()
        threading.Thread(target=self._takeover, args=(lid, sess), daemon=True).start()

    def _drop_lock(self, local_id):
        d = self.locks()
        if d.pop(local_id, None) is not None:
            self._save_locks(d)
