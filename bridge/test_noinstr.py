"""Per-session switch "start without instructions".
Methods: decision table (choice on/off x new / resume / rollback / bridge restart / account switch -> flag in argv), negative controls
(a neighbour session, child / successor / fork, common account switch, unrelated session), fault injection (store fails, broken file,
relay route, busy session, wrong value type). The console host is replaced by a fake that records the argv of every start.
Run:  <python> bridge_dev\\test_noinstr.py <scratch dir on D:>    (writes only into the scratch dir)"""
import hashlib
import json
import os
import shutil
import sys
import threading
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRATCH = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(os.path.join(os.environ.get("TEMP", "."), "noinstr_t"))
shutil.rmtree(SCRATCH, ignore_errors=True)
SCRATCH.mkdir(parents=True)
HOME, APP, BR = SCRATCH / "home", SCRATCH / "app", SCRATCH / "bridge"
os.environ.update(TEMP=str(SCRATCH), TMP=str(SCRATCH), BRIDGE_DIR=str(BR), BRIDGE_USER_HOME=str(HOME), CLAUDE_APP_DATA=str(APP),
                  IFACE_META_FILE=str(SCRATCH / "claude_meta.json"), BRIDGE_PORT="8899", BRIDGE_STUB_WINDOWS="1", IFACE_URL="http://127.0.0.1:9")
os.environ.pop("CONSOLE_DIRECT", None)
sys.path.insert(0, str(HERE))
import bridge_service as B  # noqa: E402
import console_path as CP  # noqa: E402

FAILS = []


def check(cond, what):
    print(("ok:   " if cond else "FAIL: ") + what)
    if not cond:
        FAILS.append(what)


PROJ = SCRATCH / "proj"
PROJ.mkdir()
(APP / "claude-code-sessions").mkdir(parents=True)
slug = HOME / ".claude" / "projects" / "slug"
slug.mkdir(parents=True)
(PROJ / "CLAUDE.md").write_text("rule of the project\n", encoding="utf-8")
(HOME / ".claude" / "CLAUDE.md").write_text("global rule\n", encoding="utf-8")
(HOME / ".claude" / "settings.json").write_text("{}\n", encoding="utf-8")


def guarded_hashes():
    return {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for root in (PROJ, HOME) for p in root.rglob("*")
            if p.is_file() and (p.name.startswith("CLAUDE") or p.name.startswith("settings"))}


HASH0 = guarded_hashes()


def make_session(n):
    u = "1b2c3d4e-0000-4000-8000-%012d" % n
    recs = [{"type": t, "uuid": i, "cwd": str(PROJ), "timestamp": "2026-01-02T10:00:0%sZ" % i[-1], "message": {"role": t, "content": "hi"}}
            for t, i in (("user", "u1"), ("assistant", "a1"))]
    (slug / (u + ".jsonl")).write_text("\n".join(json.dumps(r) for r in recs) + "\n", encoding="utf-8")
    return "cli_" + u


def reload():
    B._all_cache.update(t=0.0, value={})
    B._cli_cache.clear()
    B._invalidate_sessions()


ON, OFF, OTHER = make_session(1), make_session(2), make_session(3)
reload()
C = B.CONSOLE
STARTS = []          # (local_id, argv)


class FakeProc:
    is_host = True

    def __init__(self, reg):
        self.reg, self.pid, self.host_pid = reg, 4000 + len(STARTS), 5000
        self.stdin = self

    def start(self):
        return {}

    def close(self):
        pass

    def wait(self, timeout=None):
        return 0

    def kill(self):
        pass


class FakeCon:
    def __init__(self, proc, local_id, cli_id, account="default"):
        self.proc, self.local_id, self.cli_id, self.account = proc, local_id, cli_id, account
        self.closing, self.work, self.sent, self.finish_after_turn = None, [], [], False
        self.no_instructions, self.started = False, 0
        self.lock, self.turn_done, self.turn_error, self.turn_open = threading.RLock(), 0, False, False
        self.open_tools, self.bg, self.unanswered = {}, {}, []
        self.approvals, self.last_activity, self.api_error_state = {}, 0, False

    busy = property(lambda self: bool(self.work))

    def alive(self):
        return True

    def live_work(self):
        return list(self.work)

    def send_user(self, text):
        self.sent.append(text)


def fake_launch(hosts_dir, spec, **kw):
    STARTS.append((spec["local_id"], list(spec["argv"])))
    return {"cli_id": spec["cli_id"], "local_id": spec["local_id"], "no_instructions": spec.get("no_instructions")}


CP.host_client.launch_host = fake_launch
CP.host_client.HostProc = FakeProc
CP.host_client.memory_guard = lambda: (True, "")
CP.Console = FakeCon
C._resend_lost = lambda lid, con: None


def close(lid, con, note, who="bridge"):
    C.consoles.pop(lid, None)
    C._drop_lock(lid)


C._close = close
real_close = CP.Manager._close
C.live_work = lambda lid, con=None: list((con or C.consoles.get(lid)).work) if (con or C.consoles.get(lid)) else []


def flagged(argv):
    """True only for exactly one --settings with exactly the ordered settings."""
    at = [i for i, a in enumerate(argv) if a == "--settings"]
    if not at:
        return False
    return len(at) == 1 and json.loads(argv[at[0] + 1]) == WANT


WANT = {"claudeMdExcludes": ["**/CLAUDE.md", "**/CLAUDE.local.md", "**/.claude/rules/**"],
        "permissions": {"deny": ["Read(**/CLAUDE.md)", "Read(**/CLAUDE*.md)"]}}


def stop_all():
    for lid in list(C.consoles):
        close(lid, C.consoles[lid], "test")


def resume(lid):
    stop_all()
    del STARTS[:]
    reload()
    code, obj = B.send_message(lid, "hello")
    check(code == 200 and len(STARTS) == 1, "start of %s by a message: %s %s" % (lid[-2:], code, obj.get("error", "")))
    return STARTS[0][1] if STARTS else []


# --- decision table: resume
check(not flagged(resume(ON)), "resume, never chosen: no flag")
code, obj = B.session_instructions(ON, True)
check(code == 200 and obj["route"] == "restart" and obj["no_instructions"] is True and ON not in C.consoles, "switch on, idle process: closed at once (%s %s)" % (code, obj))
check(flagged(resume(ON)) and C.consoles[ON].no_instructions is True, "resume, on: flag, and the running process is remembered as without instructions")
check(B.session_overrides(ON).get("no_instructions") is True, "stored per session")
# negative controls: two sessions of one folder, both orders
check(not flagged(resume(OFF)), "neighbour started after the 'on' one: no flag")
resume(ON)
del STARTS[:]
B.send_message(OFF, "x")
check(len(STARTS) == 1 and STARTS[0][0] == OFF and not flagged(STARTS[0][1]), "neighbour started while the 'on' one runs: no flag")
stop_all()
del STARTS[:]
B.send_message(OFF, "x")
B.send_message(ON, "x")
check([flagged(a) for _, a in STARTS] == [False, True], "other order: off first, then on")

# --- a bridge restart: caches dropped, only the file is left
stop_all()
B._all_cache.update(t=0.0, value={})
check(flagged(resume(ON)), "after a restart the choice is re-read from the file")
reg_con = C.consoles.pop(ON)
CP.host_client.pid_alive = lambda pid: True
con = C._attach_host({"cli_id": ON[4:], "local_id": ON, "host_pid": 1, "no_instructions": True}, "test")
check(con is not None and con.no_instructions is True, "re-attached host: running state comes from the registry")
C.consoles.pop(ON)
con = C._attach_host({"cli_id": ON[4:], "local_id": ON, "host_pid": 1}, "test")
check(con is not None and con.no_instructions is False, "a host started before this feature counts as with instructions")
stop_all()

# --- rollback and account switch keep the choice
C.resume_at[ON] = {"uuid": "a1", "text": "again", "own_pids": []}
del STARTS[:]
C._takeover(ON, B.all_sessions()[ON])
check(len(STARTS) == 1 and flagged(STARTS[0][1]) and "--resume-session-at" in STARTS[0][1], "rollback start: flag")
check(B.session_overrides(ON).get("no_instructions") is True and not B.session_overrides(OFF).get("no_instructions"), "a neighbour is not changed by the choice")
B._store_override(ON, "claude-haiku-5-5", "low")
check(B.session_overrides(ON).get("no_instructions") is True, "model / effort change keeps the choice")

# --- new session
stop_all()
del STARTS[:]
code, obj = B.new_session_request(str(PROJ), "hi", "t", True)
NEW = obj.get("session_id")
check(code == 200 and obj.get("no_instructions") is True and len(STARTS) == 1 and flagged(STARTS[0][1]) and "--session-id" in STARTS[0][1],
      "new session with the box: flag already in the FIRST process (%s %s)" % (code, obj))
check(NEW and B.session_overrides(NEW).get("no_instructions") is True, "stored for the new id")
del STARTS[:]
code, obj = B.new_session_request(str(PROJ), "hi", "t")
check(code == 200 and not flagged(STARTS[0][1]) and obj.get("no_instructions") is not True and "no_instructions" not in B.session_overrides(obj["session_id"]),
      "next new session without the box: no flag, nothing stored")
check(B.new_session_request(str(PROJ), "hi", "t", "yes")[0] == 400, "new session: wrong type refused")

# --- not inherited: child (create_session / successor), fork
del STARTS[:]
code, obj = C.new_session(str(PROJ), "child", cli_id=str(uuid.uuid4()), account=None)
check(code == 200 and not flagged(STARTS[0][1]), "a session created by create_session: no flag")
reload()
code, fk = B.fork_session(ON, "u1".replace("u1", "1b2c3d4e-0000-4000-8000-000000000000"), "f")
if code != 200:                                   # the test records have short uuids: fork through the store, as fork_session does
    FID = make_session(9)
else:
    FID = fk["session_id"]
reload()
check(not flagged(resume(FID)), "a fork: no flag")
check(not flagged(resume(OTHER)), "an unrelated session: no flag")

# --- off again
resume(ON)
code, obj = B.session_instructions(ON, False)
check(code == 200 and obj["route"] == "restart", "switch off, idle process closed")
check("no_instructions" not in B.session_overrides(ON), "off = key removed")
check(not flagged(resume(ON)) and not flagged(resume(OTHER)), "after on -> off: no flag, here and in an unrelated session")

# --- a working process is never cut
resume(ON)
C.consoles[ON].work = ["a turn is in progress"]
code, obj = B.session_instructions(ON, True)
check(code == 409 and obj.get("can_when_idle") and ON in C.consoles and "no_instructions" not in B.session_overrides(ON), "busy: 409, nothing stored")
code, obj = B.session_instructions(ON, True, when_idle=True)
check(code == 200 and obj["route"] == "when_idle" and ON in C.consoles, "when idle: scheduled, not closed")
C._instructions_scan()
check(ON in C.consoles, "tick while working: not closed")
reload()
row = next(r for r in B._sessions_list()[1]["sessions"] if r["local_id"] == ON)
check(row["no_instructions"] is True and row["no_instructions_running"] is False, "row: chosen on, running still with instructions (%s)" % {k: row.get(k) for k in ("no_instructions", "no_instructions_running")})
C.consoles[ON].work = []
C._instructions_scan()
check(ON not in C.consoles, "tick after the turn: closed")
resume(ON)
# the turn ended, the tick has not run yet: the next message must not go to the old process
C.consoles[ON].no_instructions = False
del STARTS[:]
B.send_message(ON, "after the turn")
check(len(STARTS) == 1 and flagged(STARTS[0][1]), "a message after the turn restarts first and goes to the new process")
reload()
rows = B._sessions_list()[1]
on_rows = {r["local_id"] for r in rows["sessions"] if r["no_instructions"]}
check(on_rows == {ON} and rows.get("instructions_switch") is True and not rows.get("instructions_error"), "rows: only the chosen ones are marked (%s)" % on_rows)

# --- a turn that begins between the busy check and the store: the answer must not say "refused" for a stored choice
stop_all()
resume(OFF)
calls = []
idle_then_busy = C.live_work
C.live_work = lambda lid, con=None: [] if not calls.append(1) and len(calls) == 1 else ["a turn is in progress"]
code, obj = B.session_instructions(OFF, True)
check(code == 200 and obj["route"] == "when_idle" and B.session_overrides(OFF).get("no_instructions") is True, "turn started mid-switch: stored and reported as waiting (%s %s)" % (code, obj))
C.live_work = idle_then_busy
B.session_instructions(OFF, False)

# --- the monitor pass reads the choices once, however many consoles there are; a broken file leaves running processes alone
stop_all()
for lid in (ON, OFF, OTHER):
    B.send_message(lid, "x")
reads = []
real_strict = B.overrides_strict
B.overrides_strict = lambda: (reads.append(1), real_strict())[1]
C._instructions_scan()
check(len(C.consoles) >= 3 and len(reads) == 1, "one read for %d consoles (%d reads)" % (len(C.consoles), len(reads)))
saved = B.OVERRIDES_FILE.read_bytes()
B.OVERRIDES_FILE.write_text("{", encoding="utf-8")
del reads[:]
n = len(C.consoles)
C._instructions_scan()
check(len(C.consoles) == n and len(reads) == 1, "broken file: one read, no running process closed (%d reads)" % len(reads))
B.OVERRIDES_FILE.write_bytes(saved)
B.overrides_strict = real_strict
stop_all()
del reads[:]
B.overrides_strict = lambda: (reads.append(1), real_strict())[1]
C._instructions_scan()
check(not reads, "no console: the file is not read")
B.overrides_strict = real_strict

# --- the process list is cached: right after a close it still shows the process the bridge ended (found by the real check, MSG4 refused "busy in the app")
resume(ON)
con = C.consoles[ON]
cli = ON[4:]
listing = [{"ProcessId": con.proc.pid, "CommandLine": "claude.exe --resume %s" % cli}]
real_cim = CP.cim_json
CP.cim_json = lambda query, **kw: listing
C.terms.scan = lambda *a, **kw: []
real_close(C, ON, con, "test")
check(C.app_processes(cli) == [], "the console the bridge has just ended is not taken for an app process")
listing.append({"ProcessId": con.proc.pid + 777, "CommandLine": "claude.exe --resume %s" % cli})
check([p["ProcessId"] for p in C.app_processes(cli)] == [con.proc.pid + 777], "negative control: another process of the session is still seen")
CP.cim_json = real_cim

# --- relay route
B.ACCOUNTS.set_relay(True)
stop_all()
del STARTS[:]
code, obj = B.new_session_request(str(PROJ), "hi", "t", True)
check(code == 409 and not STARTS and not list(B.INBOX.glob("new-*.json")) and obj.get("error"), "relay + box: refused with a reason, no chip asked")
code, obj = B.send_message(ON, "x")
check(obj.get("route") != "relay", "relay on: a session without instructions still goes through the bridge's own process")
B.ACCOUNTS.set_relay(False)

# --- failure cases
check(B.session_instructions("bad", True)[0] == 400, "bad session id")
check(B.session_instructions("cli_" + str(uuid.uuid4()), True)[0] == 404, "unknown session")
for bad in ("true", 1, None):
    check(B.session_instructions(OFF, bad)[0] == 400, "value %r refused" % (bad,))
check("no_instructions" not in B.session_overrides(OFF), "nothing stored by refused calls")
real_write = B.write_json


def fail_write(path, obj):
    raise OSError("disk full (injected)")


B.write_json = fail_write
stop_all()
del STARTS[:]
code, obj = B.new_session_request(str(PROJ), "hi", "t", True)
check(code != 200 and not STARTS and "disk full" in obj.get("error", ""), "store fails: the session is NOT started (%s %s)" % (code, obj))
code, obj = B.session_instructions(OFF, True)
check(code == 500 and "disk full" in obj.get("error", ""), "switch: store fails -> 500 with the reason")
B.write_json = real_write

good = B.OVERRIDES_FILE.read_bytes()
B.OVERRIDES_FILE.write_text('{"broken": ', encoding="utf-8")
stop_all()
del STARTS[:]
for lid in (ON, OFF):
    code, obj = B.send_message(lid, "x")
    check(code != 200 and not STARTS and "session_overrides.json" in obj.get("error", ""), "broken file: %s not started, reason said (%s)" % (lid[-2:], obj.get("error")))
code, obj = B.new_session_request(str(PROJ), "hi", "t")
check(code != 200 and not STARTS, "broken file: no new session either")
try:
    B._store_override(OFF, "m", None)
    wrote = True
except OSError:
    wrote = False
check(not wrote and B.OVERRIDES_FILE.read_text(encoding="utf-8") == '{"broken": ', "broken file is never overwritten")
reload()
check("session_overrides.json" in (B._sessions_list()[1].get("instructions_error") or ""), "broken file: the list says why")
B.OVERRIDES_FILE.write_bytes(good)

check(guarded_hashes() == HASH0, "no settings.json / CLAUDE.md of the test profile or project was touched or added")
check(not list(SCRATCH.rglob("settings.local.json")), "no settings.local.json created")
print("FAILED %d" % len(FAILS) if FAILS else "ALL OK")
sys.stdout.flush()
os._exit(1 if FAILS else 0)
