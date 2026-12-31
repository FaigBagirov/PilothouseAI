""""Open in terminal" (bridge/accounts.py + bridge_service.terminal_plan / terminal_open): command text, validation of folder and uuid,
the argv of the window (a list, never a shell string), the rate limit, and the refusal while the session runs on the page's console.

Run: python bridge/test_terminal.py <empty temp dir>   (no window is opened: subprocess.Popen is replaced by a recorder; writes only into the temp dir)

Method:
 - equivalence classes of the uuid (valid / upper case / with "; calc" / path-like / empty / not a string) and of the folder (valid / relative /
   missing / with a quote / with a newline / not a string): each invalid class is a negative control and must be refused;
 - the argv classes: Windows Terminal found (wt, -d <folder>, claude, --resume, uuid) / not found (claude --resume uuid with the folder as cwd);
   every element is checked to be one argument, no shell, no command string;
 - boundary of the rate limit TERMINAL_GAP: a second request inside the gap is 429, after the gap it opens again;
 - state classes of the session in the bridge: no other process (can_run) / a live console of the page / an app or terminal process with
   --resume <uuid> / a terminal mapped to the session by the scan / a process of another session (not blocking) / no process listing
   (refused: fail closed). A second writer would fork the transcript.
No numeric pass/fail threshold other than the configured gap.
"""
import json
import os
import shutil
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
if len(sys.argv) < 2:
    sys.exit("usage: test_terminal.py <temp dir>")
SCRATCH = Path(sys.argv[1])
shutil.rmtree(SCRATCH, ignore_errors=True)
SCRATCH.mkdir(parents=True)
os.environ.update(TEMP=str(SCRATCH), TMP=str(SCRATCH), BRIDGE_DIR=str(SCRATCH / "bridge"), BRIDGE_USER_HOME=str(SCRATCH / "home"),
                  CLAUDE_APP_DATA=str(SCRATCH / "app"), IFACE_META_FILE=str(SCRATCH / "claude_meta.json"), BRIDGE_PORT="8899",
                  IFACE_URL="http://127.0.0.1:9")
os.environ.pop("BRIDGE_STUB_WINDOWS", None)
sys.path.insert(0, str(HERE))
import accounts  # noqa: E402

FAILS = []


def check(cond, what, extra=""):
    print(("ok:   " if cond else "FAIL: ") + what + (("  [%s]" % (extra,)) if extra != "" and not cond else ""))
    if not cond:
        FAILS.append(what)


tmp = str(SCRATCH / "acc")
os.makedirs(tmp)
exe = os.path.join(tmp, "claude.exe")
Path(exe).write_text("x")
acc = accounts.Accounts(tmp, tmp, exe)
logs = []
acc.log = lambda m, *a: logs.append(m % a if a else m)
U = "00000000-0000-4000-8000-0000000000a0"
d = os.path.join(tmp, "work dir")
os.makedirs(d)
q = os.path.join(tmp, "o'brien")
os.makedirs(q)

cmd = acc.terminal_command(d, U)
check(cmd == "Set-Location -LiteralPath '%s'; & '%s' --resume %s" % (d, exe, U), "command text (default profile: no CLAUDE_CONFIG_DIR)", cmd)
check(acc.terminal_command(d, U, os.path.join(tmp, "prof")).startswith("$env:CLAUDE_CONFIG_DIR='%s'; " % os.path.join(tmp, "prof")), "another profile: the command sets CLAUDE_CONFIG_DIR")
check("o''brien" in acc.terminal_command(q, U), "single quote doubled in the shown command")
os.environ["BRIDGE_STUB_WINDOWS"] = "1"                    # terminal_check: off Windows only the stub may pass
check(acc.terminal_check(d, U) is None, "valid pair accepted")
for bad in ("", "xyz", U.upper(), U + "; calc", "../" + U, None, 5):
    check(acc.terminal_check(d, bad) is not None, "NEGATIVE: uuid refused: %r" % (bad,))
for bad in ("", "relative/dir", os.path.join(tmp, "missing"), q, d + "\nx", None):
    check(acc.terminal_check(bad, U) is not None, "NEGATIVE: folder refused: %r" % (bad,))
del os.environ["BRIDGE_STUB_WINDOWS"]

# ---- argv classes (shutil.which replaced)
real_which = accounts.shutil.which
accounts.shutil.which = lambda name: r"C:\wt\wt.exe" if name == "wt" else None
argv = acc.terminal_argv(d, U)
check(argv == [r"C:\wt\wt.exe", "-d", d, "--title", "claude " + U[:8], exe, "--resume", U], "Windows Terminal found: wt -d <folder> claude --resume <uuid>", argv)
accounts.shutil.which = lambda name: None
argv = acc.terminal_argv(d, U)
check(argv == [exe, "--resume", U], "no Windows Terminal: claude --resume <uuid> in its own console", argv)

# ---- opening (Popen recorded)
calls = []


class FakePopen:
    def __init__(self, argv, **kw):
        calls.append((argv, kw))


real_popen = accounts.subprocess.Popen
accounts.subprocess.Popen = FakePopen
real_name = accounts.os.name
if os.name != "nt":
    accounts.os.name = "nt"                                  # the window path is Windows-only; the recorder never starts anything
try:
    code, body = acc.open_terminal_window(d, U, env={"X": "1"})
    check(code == 200 and body.get("opened"), "window opened", (code, body))
    check(len(calls) == 1 and isinstance(calls[0][0], list) and calls[0][0][-2:] == ["--resume", U], "Popen got an argv LIST ending with --resume <uuid>", calls)
    kw = calls[0][1] if calls else {}
    check(not kw.get("shell") and kw.get("cwd") == d and kw.get("env") == {"X": "1"}, "no shell, cwd = the session folder, the profile's env", kw)
    check(any("terminal window for session" in m and "opened" in m for m in logs), "log line written")
    code, body = acc.open_terminal_window(d, U)
    check(code == 429 and body.get("retry_after"), "second request inside the gap: 429", (code, body))
    acc._term_last = time.monotonic() - accounts.TERMINAL_GAP - 1
    code, body = acc.open_terminal_window(d, U)
    check(code == 200 and len(calls) == 2, "after the gap it opens again", (code, len(calls)))
    acc._term_last = -1e9
    code, body = acc.open_terminal_window(q, U)
    check(code == 409 and "o''brien" in body.get("command", "") and len(calls) == 2, "NEGATIVE: unsafe folder refused with the command to copy, nothing started", (code, body))
    code, body = acc.open_terminal_window(d, "not-a-uuid")
    check(code == 409 and len(calls) == 2, "NEGATIVE: bad uuid refused, nothing started", (code, body))
    accounts.TERMINAL_MODE = "off"
    code, body = acc.open_terminal_window(d, U)
    check(code == 409 and "off" in body.get("error", "") and len(calls) == 2, "terminal = off: refused, the command is still given", (code, body))
    accounts.TERMINAL_MODE = "auto"
finally:
    accounts.subprocess.Popen = real_popen
    accounts.os.name = real_name
    accounts.shutil.which = real_which

# ---- the bridge: plan from its own record, refusal while the page's console runs the session
os.environ["BRIDGE_STUB_WINDOWS"] = "1"
import bridge_service as B  # noqa: E402

proj = SCRATCH / "home" / ".claude" / "projects" / "slug"
proj.mkdir(parents=True)
(proj / (U + ".jsonl")).write_text(json.dumps({"type": "user", "uuid": "u1", "cwd": d, "timestamp": "2026-01-01T10:00:00Z",
                                               "message": {"role": "user", "content": "hi"}}) + "\n", encoding="utf-8")
LID = "cli_" + U
B._all_cache.update(t=0.0, value={})
B._cli_cache.clear()
PROCS, TERMS = [], {}
B.CONSOLE.app_processes = lambda cli, exclude_pid=None, procs=None, terminals=False: [p for p in PROCS if U in p["CommandLine"]] if terminals else []
B.CONSOLE.terms.by_cli_soft = lambda: dict(TERMS)
code, plan = B.terminal_plan(LID)
check(code == 200 and plan["cwd"] == d and plan["cli_id"] == U and plan["can_run"], "plan: folder and uuid from the bridge's record, can run", (code, plan))
code, res = B.terminal_open(LID)
check(code == 200 and res.get("stub") and res["argv"][-2:] == ["--resume", U], "open (stub): the argv that would run", (code, res))


class LiveCon:
    def alive(self):
        return True


B.CONSOLE.consoles[LID] = LiveCon()
code, plan = B.terminal_plan(LID)
check(code == 200 and not plan["can_run"] and "console" in (plan["run_block"] or ""), "NEGATIVE: a live console on the page blocks the terminal (no second writer)", plan)
B.ACCOUNTS._term_last = -1e9
check(B.terminal_open(LID)[0] == 409, "NEGATIVE: open refused while the console runs")
B.CONSOLE.consoles.pop(LID, None)
PROCS.append({"ProcessId": 777, "CommandLine": "claude.exe --resume " + U})
code, plan = B.terminal_plan(LID)
check(not plan["can_run"] and "777" in (plan["run_block"] or ""), "NEGATIVE: the desktop app / a terminal with --resume <uuid> blocks it", plan.get("run_block"))
PROCS.clear()
PROCS.append({"ProcessId": 778, "CommandLine": "claude.exe --resume 11111111-0000-4000-8000-000000000000"})
check(B.terminal_plan(LID)[1]["can_run"], "a process of ANOTHER session does not block it (equivalence class)")
PROCS.clear()
TERMS[U] = {"pid": 779, "cli_id": U}
code, plan = B.terminal_plan(LID)
check(not plan["can_run"] and "779" in (plan["run_block"] or ""), "NEGATIVE: a terminal the scan mapped to this session blocks it", plan.get("run_block"))
TERMS.clear()


def boom(*a, **k):
    raise OSError("no listing")


B.CONSOLE.app_processes = boom
check(not B.terminal_plan(LID)[1]["can_run"], "NEGATIVE: no process listing -> refused (fail closed)")
check(B.terminal_plan("cli_" + "f" * 8 + U[8:])[0] == 404, "unknown session -> 404")

print("\nFAILED: %s" % FAILS if FAILS else "\nALL PASSED")
sys.exit(1 if FAILS else 0)
