"""create_session approval is idempotent: two approvals of ONE request create ONE session.

Methods (named per check):
  * sequential double approve (a double click): the second approve returns the same session id and says already_approved;
  * concurrency test (two tabs / devices): three threads approve one slow request -> exactly one new_session call; the others get 200
    (done) or 409 (being created), never 404/500;
  * fault injection: a failed creation and an exception both put the request back to pending, so a retry works;
  * negative control: decline after create is answered "already approved" and declines nothing.
Nothing real is started: CONSOLE.new_session is a fake.
Run: python bridge/test_spawn_double.py <empty temp dir>
"""
import json
import os
import shutil
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
if len(sys.argv) < 2:
    sys.exit("usage: test_spawn_double.py <empty temp dir>")
SCRATCH = Path(sys.argv[1])
shutil.rmtree(SCRATCH, ignore_errors=True)
SCRATCH.mkdir(parents=True)
HOME, APP, BR = SCRATCH / "home", SCRATCH / "app", SCRATCH / "bridge"
for _d in (HOME / ".claude" / "projects", APP / "claude-code-sessions"):
    _d.mkdir(parents=True, exist_ok=True)
os.environ.update(TEMP=str(SCRATCH), TMP=str(SCRATCH), BRIDGE_DIR=str(BR), BRIDGE_USER_HOME=str(HOME), CLAUDE_APP_DATA=str(APP),
                  BRIDGE_CLAUDE_DIR=str(HOME / ".claude"), CLAUDE_ACC_ROOT=str(HOME / ".claude-acc"), BRIDGE_TRASH_DIR=str(SCRATCH / "trash"),
                  CLAUDE_EXE=str(HOME / "no-claude.exe"), IFACE_META_FILE=str(SCRATCH / "claude_meta.json"), BRIDGE_PORT="18898",
                  BRIDGE_HOST="127.0.0.1", IFACE_URL="http://127.0.0.1:9", CONSOLE_DIRECT="0")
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


W = SCRATCH / "work"
W.mkdir()
proj = HOME / ".claude" / "projects" / "slug"
proj.mkdir(parents=True)
P1 = "1b2c3d4e-0000-4000-8000-00000000abcd"
lines = [{"type": "user", "uuid": "aaaaaaaa-0000-4000-8000-000000000001", "cwd": str(W), "timestamp": "2026-01-01T10:00:01Z", "message": {"role": "user", "content": "hi"}}]
(proj / (P1 + ".jsonl")).write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
CALLER = "cli_" + P1
B._all_cache.update(t=0.0, value={})
B._notify_caller = lambda req, text: None
B._meta_apply = lambda *a, **k: None

CALLS, MODE = [], {"fail": False, "boom": False, "delay": 0.0}


def fake_new_session(cwd, text, model, effort, cli_id=None, **kw):
    CALLS.append(1)
    time.sleep(MODE["delay"])
    if MODE["boom"]:
        raise RuntimeError("boom")
    if MODE["fail"]:
        return 500, {"error": "spawn failed"}
    return 200, {"session_id": "cli_new%d" % len(CALLS)}


B.CONSOLE.new_session = fake_new_session
B.CONSOLE.adopt_registered = lambda cli_id, text: None


def req():
    code, obj = B.spawn_create({"caller": CALLER, "title": "child", "cwd": str(W), "prompt": "do it", "successor": False})
    assert code == 200, (code, obj)
    return obj["id"]


# sequential double approve
rid = req()
c1, o1 = B.spawn_decide(rid, "create")
c2, o2 = B.spawn_decide(rid, "create")
check(c1 == 200 and o1.get("session_id") == "cli_new1", "first approve creates the session (%s)" % (o1,))
check(c2 == 200 and o2.get("already_approved") is True and o2.get("session_id") == "cli_new1", "second approve returns the SAME session id, already_approved (%s)" % (o2,))
check(len(CALLS) == 1, "one new_session call for two sequential approvals (%d)" % len(CALLS))

# concurrent approve (a slow creation)
CALLS.clear()
MODE["delay"] = 0.6
rid = req()
res = []
ts = [threading.Thread(target=lambda: res.append(B.spawn_decide(rid, "create"))) for _ in range(3)]
for t in ts:
    t.start()
for t in ts:
    t.join()
check(len(CALLS) == 1, "three concurrent approvals -> exactly ONE new_session call (%d)" % len(CALLS))
ok = [r for r in res if r[0] == 200 and not r[1].get("already_approved")]
dup = [r for r in res if r[1].get("already_approved")]
check(len(ok) == 1 and len(dup) == 2, "one creator, two 'already approved' answers (%s)" % ([(c, o.get("status")) for c, o in res],))
check(all(c in (200, 409) for c, _ in res), "the duplicates are 200 (done) or 409 (being created), never an error 404/500")

# a failed creation releases the claim
MODE.update(delay=0.0, fail=True)
CALLS.clear()
rid = req()
c, o = B.spawn_decide(rid, "create")
check(c == 500, "a failed creation is reported (%s)" % (o,))
MODE["fail"] = False
c, o = B.spawn_decide(rid, "create")
check(c == 200 and o.get("session_id"), "after the failure the request is pending again: a retry creates the session (%s)" % (o,))

# an exception releases the claim too
MODE["boom"] = True
rid = req()
try:
    B.spawn_decide(rid, "create")
    check(False, "the exception propagates")
except RuntimeError:
    check(True, "the exception propagates")
MODE["boom"] = False
c, o = B.spawn_decide(rid, "create")
check(c == 200 and o.get("session_id"), "after an exception the request is pending again (%s)" % (o,))

# decline of an already created request is refused with the same answer
c, o = B.spawn_decide(rid, "decline")
check(c == 200 and o.get("already_approved") is True, "decline after create answers 'already approved', nothing is declined (%s)" % (o,))

print("\nPASSED: %d, FAILS: %d" % (PASSED[0], len(FAILS)))
sys.exit(1 if FAILS else 0)
