"""send_message wake=auto: deliver to a running console, mailbox for a session open in the desktop app, otherwise start the console.

Methods (named per check): equivalence classes of the target's state x the wake value - running console / open in the desktop app (card
focused 2 min ago; basis of "open": BRIDGE_APP_LIVE_S, default 900 s) / cold local_ session / cold cli_ session / archived; wake = auto /
now / later / an invalid value (negative control: 400, nothing started); error paths (busy app process 409, full mailbox 429). The answer
carries `branch` and `why`; the MCP tool text prints them. Nothing real is started: the console calls are fakes.
Run: python bridge/test_wake_auto.py <empty temp dir>
"""
import json
import os
import shutil
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
if len(sys.argv) < 2:
    sys.exit("usage: test_wake_auto.py <empty temp dir>")
SCRATCH = Path(sys.argv[1])
shutil.rmtree(SCRATCH, ignore_errors=True)
SCRATCH.mkdir(parents=True)
HOME, APP, BR = SCRATCH / "home", SCRATCH / "app", SCRATCH / "bridge"
PORT = 18895
for _d in (HOME / ".claude" / "projects", APP / "claude-code-sessions"):
    _d.mkdir(parents=True, exist_ok=True)
os.environ.update(TEMP=str(SCRATCH), TMP=str(SCRATCH), BRIDGE_DIR=str(BR), BRIDGE_USER_HOME=str(HOME), CLAUDE_APP_DATA=str(APP),
                  BRIDGE_CLAUDE_DIR=str(HOME / ".claude"), CLAUDE_ACC_ROOT=str(HOME / ".claude-acc"), BRIDGE_TRASH_DIR=str(SCRATCH / "trash"),
                  CLAUDE_EXE=str(HOME / "no-claude.exe"), IFACE_META_FILE=str(SCRATCH / "claude_meta.json"), BRIDGE_PORT=str(PORT),
                  BRIDGE_HOST="127.0.0.1", IFACE_URL="http://127.0.0.1:9", CONSOLE_DIRECT="0", IFACE_CALLER="cli_aaaaaaaa-0000-4000-8000-00000000abcd")
sys.path.insert(0, str(HERE))
import bridge_service as B  # noqa: E402

FAILS = []
PASSED = [0]


def check(cond, what):
    print(("ok:   " if cond else "FAIL: ") + what)
    if cond:
        PASSED[0] += 1
    else:
        FAILS.append(what)


def guard(what, fn):
    try:
        check(bool(fn()), what)
    except Exception as e:
        check(False, "%s (%s: %s)" % (what, type(e).__name__, e))


NOW = time.time()
cards = APP / "claude-code-sessions" / "acc" / "org"
cards.mkdir(parents=True)
proj = HOME / ".claude" / "projects" / "slug"
proj.mkdir(parents=True)
FROM = "cli_aaaaaaaa-0000-4000-8000-00000000abcd"


def uid(n):
    return "%08x-0000-4000-8000-00000000abcd" % (0x2b2c0000 + n)


def card(n, focused_ago=None, active_ago=None):
    u = uid(n)
    o = {"sessionId": "local_" + u, "cliSessionId": u, "title": "S%d" % n, "cwd": str(SCRATCH), "model": "claude-sonnet-5-5"}
    if focused_ago is not None:
        o["lastFocusedAt"] = int((NOW - focused_ago) * 1000)
    if active_ago is not None:
        o["lastActivityAt"] = int((NOW - active_ago) * 1000)
    (cards / ("local_" + u + ".json")).write_text(json.dumps(o), encoding="utf-8")
    (proj / (u + ".jsonl")).write_text(json.dumps({"type": "user", "uuid": "u%d" % n, "timestamp": "2026-01-01T10:00:01Z", "cwd": str(SCRATCH),
                                                   "message": {"role": "user", "content": "hi"}}) + "\n", encoding="utf-8")
    return "local_" + u



APPLIVE = card(1, focused_ago=120, active_ago=7200)
COLD_LOCAL = card(2, focused_ago=7200, active_ago=7200)
COLD_CLI = "cli_" + uid(3)
RUNNING = card(4, focused_ago=7200, active_ago=7200)
for n in (2, 3, 4):
    os.utime(proj / (uid(n) + ".jsonl"), (NOW - 3 * 86400, NOW - 3 * 86400)) if (proj / (uid(n) + ".jsonl")).exists() else None
(proj / (uid(3) + ".jsonl")).write_text(json.dumps({"type": "user", "uuid": "u3", "timestamp": "2026-01-01T10:00:01Z", "cwd": str(SCRATCH),
                                                    "message": {"role": "user", "content": "hi"}}) + "\n", encoding="utf-8")
os.utime(proj / (uid(3) + ".jsonl"), (NOW - 3 * 86400, NOW - 3 * 86400))

calls = []
B.CONSOLE.send_direct = lambda lid, text: (calls.append(("direct", lid)) or (200, {"ok": True, "started": True}))
B.CONSOLE.send = lambda lid, text: (calls.append(("send", lid)) or (200, {"ok": True}))
B.CONSOLE.app_process = lambda cli_id, exclude_pid=None: None
locked = {RUNNING}
B.CONSOLE.is_locked = lambda lid: lid in locked
B._console_call = lambda fn, to, header, text, flag: fn(to, header + "\n" + text)
B.ACCOUNTS.relay_enabled = lambda: False


def send(to, wake="auto", urgent=False):
    del calls[:]
    B._all_cache.update(t=0.0)
    return B.iface_send({"from": FROM, "to": to, "text": "hello " + to[-6:], "wake": wake, "urgent": urgent})


code, obj = send(COLD_CLI)
check(code == 200 and calls == [("direct", COLD_CLI)] and obj.get("route") == "console" and obj.get("branch") == "console_start", "auto + cold cli_ (3 days old) -> console start (%s %s %s)" % (code, calls, obj.get("branch")))
check("console started" in (obj.get("why") or ""), "cold cli_: the answer says why")
code, obj = send(COLD_LOCAL)
check(code == 200 and calls == [("direct", COLD_LOCAL)] and obj.get("route") == "console" and obj.get("branch") == "console_start", "auto + cold local_ not in the app -> console start (%s %s)" % (code, calls))
code, obj = send(APPLIVE)
check(code == 200 and not calls and obj.get("route") == "mailbox" and obj.get("branch") == "mailbox_app_live" and obj.get("app_open"), "auto + app-live -> mailbox, no console (%s %s)" % (code, obj.get("branch")))
check("open in the desktop app" in (obj.get("why") or ""), "app-live: the answer says why")
code, obj = send(RUNNING)
check(code == 200 and calls == [("send", RUNNING)] and obj.get("route") == "console" and obj.get("branch") == "console_running" and obj.get("wake") == "running", "auto + running console -> deliver (%s %s)" % (code, calls))
for to, nm in ((COLD_CLI, "cold cli_"), (COLD_LOCAL, "cold local_")):
    code, obj = send(to, "later")
    check(code == 200 and not calls and obj.get("route") == "mailbox" and obj.get("branch") == "mailbox_later" and len(B.mailbox_items(to)) >= 1, "later + %s -> mailbox only (%s %s)" % (nm, code, calls))
code, obj = send(COLD_LOCAL, "now")
check(code == 200 and calls == [("direct", COLD_LOCAL)], "now + cold local_ -> console (as before)")
code, obj = send(APPLIVE, "now")
check(code == 200 and not calls and obj.get("branch") == "mailbox_app_live", "now + app-live -> mailbox (as before)")
code, obj = send(RUNNING, "later")
check(code == 200 and calls == [("send", RUNNING)], "later + running console: delivered to the console (as before: the locked case ignores wake)")
B.CONSOLE.send_direct = lambda lid, text: (calls.append(("direct", lid)) or (409, {"error": "busy: an app process holds it"}))
code, obj = send(COLD_LOCAL)
check(code == 409, "busy app process on a cold session: 409 passes through (%s)" % code)
code, obj = send(COLD_LOCAL, "fast")
check(code == 400 and not calls, "unknown wake value: 400, nothing started (%s)" % code)
ARCH = card(7, focused_ago=60, active_ago=60)
cp = cards / (ARCH + ".json")
o = json.loads(cp.read_text(encoding="utf-8"))
o["isArchived"] = True
cp.write_text(json.dumps(o), encoding="utf-8")
code, obj = send(ARCH)
check(code == 409 and not calls and not B.mailbox_items(ARCH), "archived + app-live: 409, no mailbox, no console (%s)" % code)
B.MAILBOX_MAX = 1
code, obj = send(APPLIVE)
check(code == 429 and not calls, "full mailbox: 429, no console")
B.MAILBOX_MAX = 50

import iface_mcp  # noqa: E402
iface_mcp.CALLER = FROM
iface_mcp.bridge = lambda method, path, body=None: B.iface_send(body)
B.CONSOLE.send_direct = lambda lid, text: (calls.append(("direct", lid)) or (200, {"ok": True, "started": True}))
txt, err = iface_mcp.t_send({"session_id": COLD_CLI, "message": "via mcp"})
check(not err and "branch=console_start" in txt and "started" in txt, "MCP text names the branch: %r" % txt[:200])
txt, err = iface_mcp.t_send({"session_id": APPLIVE, "message": "via mcp"})
check(not err and "branch=mailbox_app_live" in txt and "NOT injected" in txt, "MCP text for app-live: %r" % txt[:200])
txt, err = iface_mcp.t_send({"session_id": COLD_LOCAL, "message": "via mcp", "wake": "later"})
check(not err and "branch=mailbox_later" in txt, "MCP text for later: %r" % txt[:200])
desc = [t for t in iface_mcp.TOOLS if t["name"] == "send_message"][0]["description"]
check("wake=auto" in desc and "mailbox" in desc and "sleeping" in desc, "MCP send_message description explains auto")

print("\nPASSED: %d, FAILS: %d" % (PASSED[0], len(FAILS)))
sys.exit(1 if FAILS else 0)
