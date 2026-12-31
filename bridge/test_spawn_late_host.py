"""create_session after a failed console-host start: adopt a host that registered late, never start a duplicate.

Methods (named per check):
  * fault injection (no real Claude / host process): Manager._launch is replaced by a stub that raises like launch_host does; the registry
    is faked (late registration -> adopted; none -> 500 logged at WARNING; memory guard -> 503, no adoption attempt);
  * state-transition testing of a request: a failed start with the host confirmed dead -> pending again, a retry works, one session only;
    host NOT confirmed dead -> pending with a card note, Allow held (no second launch); after the hold the late host is adopted, else a
    normal start;
  * fault injection for a bridge restart mid-launch: a request left "creating" by another (dead) bridge process is finished by
    spawn_resume_orphans when its host registered, left alone when not; an expired claim is re-approved by adopting first;
  * auto mode: one automatic re-approve after the hold (retry limit 1), cap slots given back;
  * concurrency test: 4 parallel finishers do not lose a spawned.json record and do not deadlock (read slowed to widen the race window).
Run: python bridge/test_spawn_late_host.py <empty temp dir>
"""
import json
import os
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if len(sys.argv) < 2:
    sys.exit("usage: test_spawn_late_host.py <empty temp dir>")
SCRATCH = Path(sys.argv[1])
shutil.rmtree(SCRATCH, ignore_errors=True)
SCRATCH.mkdir(parents=True)
HOME, APP, BR = SCRATCH / "home", SCRATCH / "app", SCRATCH / "bridge"
for _d in (HOME / ".claude" / "projects", APP / "claude-code-sessions"):
    _d.mkdir(parents=True, exist_ok=True)
os.environ.update(TEMP=str(SCRATCH), TMP=str(SCRATCH), BRIDGE_DIR=str(BR), BRIDGE_USER_HOME=str(HOME), CLAUDE_APP_DATA=str(APP),
                  BRIDGE_CLAUDE_DIR=str(HOME / ".claude"), CLAUDE_ACC_ROOT=str(HOME / ".claude-acc"), BRIDGE_TRASH_DIR=str(SCRATCH / "trash"),
                  CLAUDE_EXE=str(HOME / "no-claude.exe"), IFACE_META_FILE=str(SCRATCH / "claude_meta.json"), BRIDGE_PORT="18897",
                  BRIDGE_HOST="127.0.0.1", IFACE_URL="http://127.0.0.1:9", CONSOLE_DIRECT="0", BRIDGE_SPAWN_AUTO_ALLOWED="1")
sys.path.insert(0, str(HERE))
import bridge_service as B  # noqa: E402
import console_path  # noqa: E402

FAILS = []
PASSED = [0]


def check(cond, what):
    print(("ok:   " if cond else "FAIL: ") + what)
    if cond:
        PASSED[0] += 1
    else:
        FAILS.append(what)


W = SCRATCH / "work"
W.mkdir()
proj = HOME / ".claude" / "projects" / "slug"
proj.mkdir(parents=True)
P1 = "1b2c3d4e-0000-4000-8000-00000000abcd"
lines = [{"type": "user", "uuid": "aaaaaaaa-0000-4000-8000-000000000001", "cwd": str(W), "timestamp": "2026-01-01T10:00:01Z", "message": {"role": "user", "content": "hi"}}]
(proj / (P1 + ".jsonl")).write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
CALLER = "cli_" + P1
B._all_cache.update(t=0.0, value={})
NOTES = []
B._notify_caller = lambda req, text: NOTES.append(text)
WARN = []
real_warn = console_path.blog.warn


def spy_warn(msg, *a):
    WARN.append(msg % a if a else msg)
    real_warn(msg, *a)


console_path.blog.warn = spy_warn          # the same module object as B.blog

# ---------------------------------------------------------------- 1. Manager.new_session: adopt a late host
M = B.CONSOLE
real_launch, real_attach, real_list = M._launch, M._attach_host, console_path.host_client.list_registry
SENT = []


class FakeCon:
    def __init__(self):
        self.last_send, self.user_inputs = 0.0, 0

    def send_user(self, text):
        SENT.append(text)
        self.last_send = 1.0

    def alive(self):
        return True

    def caught_up(self):
        return True


STATE = {"cli": None, "reg": False, "exc": RuntimeError("console host did not register within 25 s (breakaway pid 4242)")}


def fake_launch(local_id, sess, new=False):
    STATE["cli"] = sess["cli_id"]
    raise STATE["exc"]


def fake_attach(reg, why="start"):
    lid = "cli_" + reg["cli_id"]
    M.consoles[lid] = FakeCon()
    return M.consoles[lid]


M._launch, M._attach_host = fake_launch, fake_attach
console_path.host_client.list_registry = lambda d: ([{"cli_id": STATE["cli"], "port": 1, "host_pid": 4242}] if STATE["reg"] else [])
try:
    STATE["reg"] = True
    code, obj = M.new_session(str(W), "hello")
    check(code == 200 and obj.get("adopted") and SENT == ["hello"], "launch raised but the host registered: adopted, first message sent (%s %s)" % (code, obj))
    check(any("adopted" in w for w in WARN), "adoption is logged at WARNING")
    STATE["reg"] = False
    WARN.clear()
    code, obj = M.new_session(str(W), "hello")
    check(code == 500 and "could not start the session" in obj.get("error", ""), "no registry: 500 as before (%s)" % code)
    check(any("could not start" in w for w in WARN), "new_session failure is logged at WARNING (%s)" % WARN[-1:])
    STATE["reg"], STATE["exc"] = True, console_path.MemoryGuardError("out of memory")
    n = len(SENT)
    code, obj = M.new_session(str(W), "hello")
    check(code == 503 and len(SENT) == n, "memory guard: 503, nothing adopted (no host was started)")
    STATE["reg"] = False
    STATE["exc"] = console_path.host_client.HostStartError("cap hit; could NOT be confirmed dead", 4242, False)
    code, obj = M.new_session(str(W), "hello")
    check(code == 500 and obj.get("host_unconfirmed") and obj.get("cli_id") == STATE["cli"], "host not confirmed dead: new_session flags it with the cli id")
    STATE["exc"] = console_path.host_client.HostStartError("process gone", 4242, True)
    code, obj = M.new_session(str(W), "hello")
    check(code == 500 and not obj.get("host_unconfirmed"), "host confirmed dead: no flag (retry is safe)")
    STATE["reg"], STATE["cli"] = True, "abcd"
    n = len(SENT)
    res = M.adopt_registered("abcd", "first")
    check(res and res[0] == 200 and res[1]["session_id"] == "cli_abcd" and SENT[n:] == ["first"], "adopt_registered: a registered host is attached and gets the first message")
    STATE["reg"] = False
    check(M.adopt_registered("abce", "first") is None, "adopt_registered: no registry -> None")
    # the 20-s host scan attached the stray BEFORE the re-approve -> it must still be adopted (never fall through to a new start)
    M.consoles["cli_scan1"] = FakeCon()
    n = len(SENT)
    res = M.adopt_registered("scan1", "first")
    check(res and res[1]["session_id"] == "cli_scan1" and SENT[n:] == ["first"], "already attached console without a message: adopted, first message sent")
    con = FakeCon()
    con.user_inputs = 1                       # e.g. replayed: the previous bridge had written the first message before it restarted
    M.consoles["cli_scan2"] = con
    n = len(SENT)
    res = M.adopt_registered("scan2", "first")
    check(res and res[1].get("already_had_message") and SENT[n:] == [], "already attached console that has its message: adopted, nothing sent twice")
finally:
    M._launch, M._attach_host, console_path.host_client.list_registry = real_launch, real_attach, real_list

# ---------------------------------------------------------------- 2. spawn_decide after a failed start
# host confirmed dead -> pending again (old behaviour), a retry works, one session only; host NOT confirmed dead -> pending with a note,
# Allow held SPAWN_STRAY_HOLD_S (no second launch), after the hold the host of the earlier start is adopted if it runs, else a normal start.
# the cli id is stored on the request BEFORE the launch; a bridge restart mid-launch is finished by spawn_resume_orphans.
B._meta_apply = lambda *a, **k: None
CALLS, MODE = [], {"code": 500, "unconfirmed": False}
ADOPT = {"ok": set(), "calls": []}
LAUNCHED = []


def fake_new_session(cwd, text, model, effort, cli_id=None, **kw):
    CALLS.append(1)
    LAUNCHED.append(cli_id)
    if MODE["code"] != 200:
        obj = {"error": "could not start the session: x", "cli_id": cli_id}
        if MODE["unconfirmed"]:
            obj["host_unconfirmed"] = True
        return MODE["code"], obj
    return 200, {"session_id": "cli_" + cli_id}


def fake_adopt(cli_id, text):
    ADOPT["calls"].append(cli_id)
    return (200, {"ok": True, "session_id": "cli_" + cli_id, "adopted": True}) if cli_id in ADOPT["ok"] else None


M.new_session, M.adopt_registered = fake_new_session, fake_adopt
LATER = []
B._spawn_later = lambda delay, fn, *a: LATER.append((delay, fn, a))


def req():
    code, obj = B.spawn_create({"caller": CALLER, "title": "child", "cwd": str(W), "prompt": "do it", "successor": False})
    assert code == 200, (code, obj)
    return obj


def rec(rid):
    return B._spawn_load()[rid]


def edit(rid, **kw):
    with B._lock:
        d = B._spawn_load()
        d[rid].update(kw)
        B.write_json(B.SPAWN_FILE, d)


WARN.clear()
o = req()
code, obj = B.spawn_decide(o["id"], "create")
r = rec(o["id"])
check(code == 500 and r["status"] == "pending" and "hold_until" not in r and "claim_pid" not in r, "manual, host confirmed dead: request pending again, no hold")
check(r.get("cli_ids") == [LAUNCHED[-1]] and LAUNCHED[-1], "the cli id was stored on the request and passed to new_session")
check(any("pending again" in w for w in WARN), "manual failure logged at WARNING")
MODE["code"] = 200
code, obj = B.spawn_decide(o["id"], "create")
check(code == 200 and rec(o["id"])["status"] == "created" and len(CALLS) == 2, "retry after a confirmed-dead failure creates the session (one new start)")
check(ADOPT["calls"] == r["cli_ids"], "the retry first looked for the earlier start's host (%s)" % ADOPT["calls"])
check(B.spawn_decide(o["id"], "create")[1].get("already_approved") and len(CALLS) == 2, "a further approve: no duplicate")

MODE.update(code=500, unconfirmed=True)
CALLS.clear()
ADOPT["calls"].clear()
o = req()
code, obj = B.spawn_decide(o["id"], "create")
r = rec(o["id"])
stray = r["cli_ids"][-1]
check(code == 500 and r["status"] == "pending" and "wait 1 min" in (r.get("auto_note") or ""), "host NOT confirmed dead: pending, card note says wait 1 min (%s)" % r.get("auto_note"))
check(any(x["id"] == o["id"] for x in B.spawn_list()[1]["requests"]), "the card stays visible")
check(not LATER, "manual mode: no automatic re-approve")
MODE.update(code=200, unconfirmed=False)
code, obj = B.spawn_decide(o["id"], "create")
check(code == 409 and obj.get("hold") and len(CALLS) == 1 and not ADOPT["calls"], "Allow during the hold: refused, no second launch")
edit(o["id"], hold_until=0)
ADOPT["ok"].add(stray)
code, obj = B.spawn_decide(o["id"], "create")
check(code == 200 and obj.get("session_id") == "cli_" + stray and len(CALLS) == 1, "Allow after the hold, the earlier host runs: adopted, no new start")

MODE.update(code=500, unconfirmed=True)
CALLS.clear()
o = req()
B.spawn_decide(o["id"], "create")
edit(o["id"], hold_until=0)
MODE.update(code=200, unconfirmed=False)
code, obj = B.spawn_decide(o["id"], "create")
check(code == 200 and len(CALLS) == 2, "Allow after the hold, no host of the earlier start: a normal start")

# bridge restart mid-launch: the request is "creating", claimed by another (dead) bridge process, cli id stored
o = req()
cli_r = "restart-cli-1"
edit(o["id"], status="creating", claim_ts=B.time.time(), claim_pid=-7, cli_ids=[cli_r])
check(B.spawn_resume_orphans() == 0 and rec(o["id"])["status"] == "creating", "resume: host not registered yet -> request left as it is")
ADOPT["ok"].add(cli_r)
NOTES.clear()
n = len(CALLS)
check(B.spawn_resume_orphans() == 1 and rec(o["id"])["status"] == "created" and rec(o["id"])["session_id"] == "cli_" + cli_r and len(CALLS) == n,
      "resume: the host registered -> request finished with that session, nothing started")
check(any("was created" in t for t in NOTES), "resume: the caller is told")
o = req()
edit(o["id"], status="creating", claim_ts=B.time.time(), claim_pid=B.os.getpid(), cli_ids=["mine-1"])
ADOPT["ok"].add("mine-1")
check(B.spawn_resume_orphans() == 0 and rec(o["id"])["status"] == "creating", "resume: a launch of THIS bridge process is not touched")
# the claim of the dead bridge expired: a re-approve adopts first
o = req()
edit(o["id"], status="creating", claim_ts=B.time.time() - B.SPAWN_CLAIM_S - 1, claim_pid=-7, cli_ids=["late-2"])
ADOPT["ok"].add("late-2")
n = len(CALLS)
code, obj = B.spawn_decide(o["id"], "create")
check(code == 200 and obj["session_id"] == "cli_late-2" and len(CALLS) == n, "re-approve after an expired claim: the earlier host is adopted, no duplicate")

# auto mode
B.spawn_mode_set("auto")
used = B.spawn_mode_get()[1]["auto_used"]
MODE.update(code=500, unconfirmed=False)
o = req()
r = rec(o["id"])
check(o["state"] == "pending" and r["status"] == "pending" and (r.get("auto_note") or "").startswith("auto-approve failed"), "auto, host dead: pending with the auto-approve note")
MODE.update(unconfirmed=True)
NOTES.clear()
o = req()
r = rec(o["id"])
check(o["state"] == "pending" and "wait 1 min" in (r.get("auto_note") or "") and r.get("hold_until"), "auto, host not confirmed dead: pending, hold, note")
check(B.spawn_mode_get()[1]["auto_used"] == used, "auto: cap slots given back")
check(len(LATER) == 1 and LATER[0][0] > B.SPAWN_STRAY_HOLD_S and any("tried once more" in t for t in NOTES),
      "auto, host not confirmed dead: one re-approve scheduled after the hold, caller told")
delay, fn, a = LATER.pop()
fn(*a)
check(rec(o["id"])["status"] == "pending", "the re-approve does nothing while the hold is still running")
edit(o["id"], hold_until=0)
MODE.update(code=200, unconfirmed=False)
fn(*a)
check(rec(o["id"])["status"] == "created", "after the hold the scheduled re-approve creates the session")
MODE.update(code=500, unconfirmed=True)
o = req()
LATER.clear()
edit(o["id"], hold_until=0)
B._spawn_auto_approve(o["id"])
check(not LATER, "only one automatic re-approve per request (retry limit)")
MODE.update(code=200, unconfirmed=False)
B.spawn_mode_set("manual")

# spawned.json read-modify-write under _lock: two finishers in parallel threads (spawn_decide +
# spawn_resume_orphans) must not lose a record. Method: fault injection - the read of spawned.json is slowed to widen the race window;
# a join timeout catches a deadlock (no caller of _spawn_finish holds _lock).
import threading  # noqa: E402
real_read = B.read_json


def slow_read(path, default=None):
    v = real_read(path, default)
    if path == B.SPAWNED_FILE:
        B.time.sleep(0.2)
    return v


B.read_json = slow_read
base = {"caller": CALLER, "caller_title": "c", "title": "t", "cwd": str(W)}
ts = [threading.Thread(target=B._spawn_finish, args=("sp-race-%d" % k, base, "cli_race%d" % k, False)) for k in range(4)]
[t.start() for t in ts]
[t.join(20) for t in ts]
B.read_json = real_read
check(not any(t.is_alive() for t in ts), "parallel finishers end (no deadlock on _lock)")
sp = real_read(B.SPAWNED_FILE, {})
check(all("cli_race%d" % k in sp for k in range(4)), "spawned.json keeps all 4 parallel records (none lost)")

console_path.blog.warn = real_warn
print("\nPASSED: %d, FAILS: %d" % (PASSED[0], len(FAILS)))
sys.exit(1 if FAILS else 0)
