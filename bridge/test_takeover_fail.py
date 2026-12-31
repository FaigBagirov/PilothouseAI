"""Rollback with an edited message must never lose the text silently.

Run: python bridge/test_takeover_fail.py <empty temp dir>   (test doubles only; writes only into the temp dir)

Covered:
 - the console the bridge itself just stopped for the rollback does not block its own takeover (no app-process / idle check on that pid);
 - a foreign busy process: the takeover stops, logs the reason, the job state is 'error', the rollback callback gets ok=False;
 - the console start is tried at most 3 times (TAKEOVER_ATTEMPTS), every failure is logged; a success on a retry still sends the text;
 - the rollback marker is written 'pending', confirmed on success and removed on failure (service callback).
Method:
 - fault injection with test doubles (process list, _idle_now, kill_checked, _launch are replaced): groups 1 (own just-stopped pid),
   2 (foreign busy process), 3 (launch always fails);
 - boundary values of the retry limit 3 (the project rule "a retrying script stops after at most 3 failures"): group 3 = the 3rd attempt is
   the last and a 4th never happens, group 4 = success on the 2nd (inside the limit), group 5 = the no-retry class (memory guard);
 - state-transition testing of the restart job (pausing -> starting_console -> running / error) and of the rollback marker
   (pending -> confirmed / removed);
 - equivalence classes of the process list: empty / only the own pid / a foreign pid.
No numeric pass/fail threshold other than the retry limit 3; the fake waits use a stubbed clock.
"""
import json
import os
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if len(sys.argv) < 2:
    sys.exit("usage: test_takeover_fail.py <temp dir>")
SCRATCH = Path(sys.argv[1])
shutil.rmtree(SCRATCH, ignore_errors=True)
SCRATCH.mkdir(parents=True)
HOME, APP, BR = SCRATCH / "home", SCRATCH / "app", SCRATCH / "bridge"
os.environ.update(TEMP=str(SCRATCH), TMP=str(SCRATCH), BRIDGE_DIR=str(BR), BRIDGE_USER_HOME=str(HOME), CLAUDE_APP_DATA=str(APP),
                  IFACE_META_FILE=str(SCRATCH / "claude_meta.json"), BRIDGE_PORT="8899", BRIDGE_STUB_WINDOWS="1", IFACE_URL="http://127.0.0.1:9", CONSOLE_DIRECT="0")
sys.path.insert(0, str(HERE))
import bridge_service as B  # noqa: E402

C = sys.modules[type(B.CONSOLE).__module__]
FAILS = []


def check(cond, what):
    print(("ok:   " if cond else "FAIL: ") + what)
    if not cond:
        FAILS.append(what)


M = B.CONSOLE
LID, CLI = "local_tk", "1b2c3d4e-0000-4000-8000-00000000abcd"
SESS = {"cli_id": CLI}
OWN, FOREIGN = 111, 222
LOGS, LAUNCHES, RESULTS = [], [], []
C.time.sleep = lambda s: None                      # no real waiting in the retry / wait loops
C.blog.warn = lambda m, *a: LOGS.append(("warn", m % a if a else m))
C.blog.error = lambda m, *a: LOGS.append(("error", m % a if a else m))
M.on_rollback_result = lambda lid, ok, reason="": RESULTS.append((lid, ok, reason))


def reset(procs, idle=(True, ""), launch=None):
    LOGS.clear(), LAUNCHES.clear(), RESULTS.clear()
    M.jobs.pop(LID, None)
    M.resume_at[LID] = {"uuid": "u", "text": "EDITED", "own_pids": [OWN]}
    M.app_processes = lambda cli, exclude_pid=None, procs_=None, terminals=False: [dict(p) for p in procs]
    M._idle_now = lambda *a, **k: idle
    M.kill_checked = lambda pid, cli: True

    def fake_launch(lid, sess, new=False):
        LAUNCHES.append(len(LAUNCHES) + 1)
        M.resume_at.pop(lid, None)                 # the real _launch pops it
        if launch:
            launch(len(LAUNCHES))
    M._launch = fake_launch


def proc(pid):
    return {"ProcessId": pid, "CommandLine": "claude.exe --resume " + CLI, "ExecutablePath": "claude.exe"}


# 1. the process the bridge stopped itself is still listed (and 'not idle'): the takeover goes on and launches
reset([proc(OWN)], idle=(False, "turn in progress"))
M._wait_own_gone = lambda *a, **k: None
M._takeover(LID, SESS)
check(LAUNCHES == [1], "own just-stopped pid does not block: launched once, got %s" % LAUNCHES)
check(M.jobs.get(LID, {}).get("state") != "error", "state is not error (%s)" % M.jobs.get(LID))

# 1b. _wait_own_gone really waits until the own pid disappears (and gives up with a log line)
del M._wait_own_gone
n = {"i": 0}


def listing(cli, exclude_pid=None, procs_=None, terminals=False):
    n["i"] += 1
    return [proc(OWN)] if n["i"] < 4 else []


reset([])
M.app_processes = listing
M._wait_own_gone(LID, CLI, {OWN}, secs=15)
check(n["i"] == 4, "waits until the own process is gone (%d polls)" % n["i"])
reset([proc(OWN)])
t = {"now": 0.0}
real_time = C.time.time
C.time.time = lambda: t.__setitem__("now", t["now"] + 5) or t["now"]
M._wait_own_gone(LID, CLI, {OWN}, secs=15)
C.time.time = real_time
check(any("still listed" in m for _l, m in LOGS), "a never-vanishing own pid is logged and does not hang")

# 2. a FOREIGN busy process: no launch, error state with the reason, logged, callback ok=False, pending text dropped
reset([proc(FOREIGN)], idle=(False, "turn in progress"))
M._takeover(LID, SESS)
job = M.jobs.get(LID, {})
check(LAUNCHES == [], "foreign busy process: no launch")
check(job.get("state") == "error" and "turn in progress" in job.get("detail", "") and "222" in job.get("detail", ""), "job state error with reason: %s" % job)
check(any(l == "warn" and "takeover of local_tk failed" in m and "turn in progress" in m and "NOT sent" in m for l, m in LOGS), "reason logged: %s" % LOGS)
check(RESULTS == [(LID, False, job.get("detail"))] and LID not in M.resume_at, "rollback callback got ok=False, resume_at cleared: %s" % RESULTS)

# 3. _launch fails every time: exactly 3 attempts, each logged, then error
def boom(k):
    raise RuntimeError("spawn failed #%d" % k)


reset([], launch=boom)
M._takeover(LID, SESS)
check(LAUNCHES == [1, 2, 3], "retry limit: 3 attempts, got %s" % LAUNCHES)
check(sum(1 for l, m in LOGS if "console start attempt" in m) == 3, "each attempt logged")
check(M.jobs[LID]["state"] == "error" and "spawn failed #3" in M.jobs[LID]["detail"] and "3 attempt" in M.jobs[LID]["detail"], "final error says why: %s" % M.jobs[LID])
check(len(RESULTS) == 1 and RESULTS[0][1] is False, "callback once, ok=False")

# 4. fails once, then works: the text is still pending for the 2nd attempt
seen = []


def flaky(k):
    seen.append(M.resume_at.get(LID) is None)
    if k == 1:
        raise OSError("temporary")


reset([], launch=flaky)
M._takeover(LID, SESS)
check(LAUNCHES == [1, 2] and M.jobs[LID]["state"] != "error", "succeeds on the 2nd attempt: %s %s" % (LAUNCHES, M.jobs.get(LID)))
check(M.resume_at.get(LID) is None, "resume_at consumed by the successful launch")

# 5. memory guard refusal: no retries, error
reset([], launch=lambda k: (_ for _ in ()).throw(C.MemoryGuardError("low memory")))
M._takeover(LID, SESS)
check(LAUNCHES == [1] and M.jobs[LID]["state"] == "error" and "low memory" in M.jobs[LID]["detail"], "memory guard: one attempt, error")

# 6. service marker: pending -> removed on failure / confirmed on success
LID2 = "local_marker"
B.write_json(B.ROLLBACKS_FILE, {LID2: [{"uuid": "x", "ts": 5, "backup": None, "pending": True}]})
B._on_rollback_result(LID2, False, "boom")
check(B.read_json(B.ROLLBACKS_FILE, {}).get(LID2) is None, "failed rollback: marker removed")
B.write_json(B.ROLLBACKS_FILE, {LID2: [{"uuid": "x", "ts": 5, "backup": None, "pending": True}]})
B._on_rollback_result(LID2, True)
d = B.read_json(B.ROLLBACKS_FILE, {})
check(d.get(LID2) and "pending" not in d[LID2][0], "successful rollback: marker confirmed")
B.write_json(B.ROLLBACKS_FILE, {LID2: [{"uuid": "x", "ts": 5, "backup": None, "pending": True}]})
its = B.rollback_markers(LID2, [{"id": "x", "role": "owner", "text": "m"}])
check(any(i.get("role") == "marker" and "pending" in i["text"].lower() for i in its), "pending marker shows 'Rollback pending'")

print("\nFAILED: %s" % FAILS if FAILS else "\nALL PASSED")
sys.exit(1 if FAILS else 0)
