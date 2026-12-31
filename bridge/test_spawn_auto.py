"""create_session requests: switch Auto-approve / Manual, server-side cap of 5 automatic approvals per rolling hour.

Methods (named per check):
  * default check: with no config the switch is offered (as in the owner's setup) but the mode starts as manual;
    negative control: with the config switch off ([bridge] spawn_auto_allowed = false) switching to auto is refused (403), and a stale
    "auto" left in the state file does not count;
  * state-transition testing (manual -> auto -> manual), with the config switch allowed;
  * boundary-value analysis of the cap: requests 1..5 are created at once, the 6th stays pending; at window - 1 s still blocked, at exactly
    the window free again. Basis of 5 per 3600 s: the documented constants SPAWN_AUTO_MAX_PER_HOUR / SPAWN_AUTO_WINDOW_S (README, config);
  * negative testing: a failed creation (error / exception) stays pending and gives its cap slot back; a missing folder is never created
    automatically (the card makes it only on an explicit click), while a manual Allow with mkdir still works;
  * persistence: the mode and the approval times live in a state file and survive a "reload" (fresh read).
Nothing real is started: CONSOLE.new_session is a fake.
Run: python bridge/test_spawn_auto.py <empty temp dir>
"""
import json
import os
import shutil
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
if len(sys.argv) < 2:
    sys.exit("usage: test_spawn_auto.py <empty temp dir>")
SCRATCH = Path(sys.argv[1])
shutil.rmtree(SCRATCH, ignore_errors=True)
SCRATCH.mkdir(parents=True)
HOME, APP, BR = SCRATCH / "home", SCRATCH / "app", SCRATCH / "bridge"
for _d in (HOME / ".claude" / "projects", APP / "claude-code-sessions"):
    _d.mkdir(parents=True, exist_ok=True)
os.environ.pop("BRIDGE_SPAWN_AUTO_ALLOWED", None)          # the default is what is tested first
os.environ.update(TEMP=str(SCRATCH), TMP=str(SCRATCH), BRIDGE_DIR=str(BR), BRIDGE_USER_HOME=str(HOME), CLAUDE_APP_DATA=str(APP),
                  BRIDGE_CLAUDE_DIR=str(HOME / ".claude"), CLAUDE_ACC_ROOT=str(HOME / ".claude-acc"), BRIDGE_TRASH_DIR=str(SCRATCH / "trash"),
                  CLAUDE_EXE=str(HOME / "no-claude.exe"), IFACE_META_FILE=str(SCRATCH / "claude_meta.json"), BRIDGE_PORT="18899",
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

CALLS, MODE = [], {"fail": False, "boom": False}


def fake_new_session(cwd, text, model, effort, cli_id=None, **kw):
    CALLS.append(cli_id)
    if MODE["boom"]:
        raise RuntimeError("boom")
    if MODE["fail"]:
        return 500, {"error": "spawn failed"}
    return 200, {"session_id": "cli_new%d" % len(CALLS)}


B.CONSOLE.new_session = fake_new_session
B.CONSOLE.adopt_registered = lambda cli_id, text: None


def req(cwd=None):
    code, obj = B.spawn_create({"caller": CALLER, "title": "child", "cwd": cwd or str(W), "prompt": "do it", "successor": False})
    assert code == 200, (code, obj)
    return obj


def pending(rid):
    return [r for r in B.spawn_list()[1]["requests"] if r["id"] == rid][0]


CLOCK = [1000000.0]
B._spawn_clock = lambda: CLOCK[0]
CAP, WIN = B.SPAWN_AUTO_MAX_PER_HOUR, B.SPAWN_AUTO_WINDOW_S
check(CAP == 5 and WIN == 3600, "constants: 5 per 3600 s")

# default: the switch is offered, the mode starts as manual
check(B.SPAWN_AUTO_ALLOWED is True, "default (no config): the auto-approve switch is offered")
check(B.spawn_mode_get()[1]["mode"] == "manual" and B.spawn_mode_get()[1]["auto_allowed"] is True, "default mode is manual, auto_allowed true")
for _v, _want in (("0", False), ("false", False), ("off", False), ("1", True), ("", True)):
    os.environ["PH_TEST_SPAWN_ENV"] = _v
    check(B._env_on("PH_TEST_SPAWN_ENV", True) is _want, "spawn_auto_allowed env %r -> %s" % (_v, _want))
os.environ.pop("PH_TEST_SPAWN_ENV", None)
# negative control: the config forbids the switch ([bridge] spawn_auto_allowed = false -> BRIDGE_SPAWN_AUTO_ALLOWED=0)
B.SPAWN_AUTO_ALLOWED = False
code, obj = B.spawn_mode_set("auto")
check(code == 403 and "spawn_auto_allowed" in obj.get("error", ""), "switching to auto is refused while the config does not allow it (%s)" % code)
B.write_json(B.SPAWN_MODE_FILE, {"mode": "auto", "auto_ts": []})
o = req()
check(o["state"] == "pending" and not CALLS, "a stale 'auto' in the state file is ignored: the request waits, nothing created")
check(B.spawn_mode_get()[1]["mode"] == "manual", "a stale 'auto' in the state file reads as manual")
B.write_json(B.SPAWN_MODE_FILE, {})

# the owner allows the switch in the config
B.SPAWN_AUTO_ALLOWED = True
check(B.spawn_mode_get()[1]["mode"] == "manual", "allowed but not switched: still manual (the switch starts as Manual)")
o = req()
check(o["state"] == "pending" and not CALLS, "manual: request stays pending, nothing created")
check(B.spawn_mode_set("bogus")[0] == 400, "bad mode refused")
check(B.spawn_mode_set("auto")[1]["mode"] == "auto", "manual -> auto")
check(B.spawn_list()[1]["mode"] == "auto", "spawn_list reports the mode")
check(len(B.spawn_list()[1]["requests"]) == 2, "switching is not retroactive: the old requests still wait")
check(B.read_json(B.SPAWN_MODE_FILE, {}).get("mode") == "auto", "mode is persisted in the state file")
check(B._spawn_mode_read()["mode"] == "auto", "fresh read after a 'reload' gives auto")

# cap: boundary values
ids = []
for n in range(CAP):
    o = req()
    check(o["state"] == "created" and o.get("auto") and o.get("session_id"), "auto request #%d created at once" % (n + 1))
    ids.append(o["id"])
check(len(CALLS) == CAP, "exactly %d sessions were created" % CAP)
o = req()
check(o["state"] == "pending", "6th request stays pending (cap)")
check("limit" in (pending(o["id"]).get("auto_note") or ""), "the card gets a reason: " + str(pending(o["id"]).get("auto_note")))
lst = B.spawn_list()[1]
check(lst["auto_used"] == CAP and lst["auto_left"] == 0, "auto_used/auto_left reported")
check({a["id"] for a in lst["auto_created"]} == set(ids), "auto_created lists the 5 automatic sessions (for the page toast)")
CLOCK[0] += WIN - 1
check(req()["state"] == "pending", "window - 1 s: still blocked")
CLOCK[0] += 1
check(req()["state"] == "created", "exactly the window later: the first slots are free again")
check(len(B._spawn_mode_read()["auto_ts"]) >= 1, "approval times persisted")

# manual again
B.spawn_mode_set("manual")
n0 = len(CALLS)
check(req()["state"] == "pending" and len(CALLS) == n0, "auto -> manual: pending again")

# negative: a failed creation stays pending and returns its slot
B.spawn_mode_set("auto")
CLOCK[0] += WIN
before = B.spawn_mode_get()[1]["auto_used"]
MODE["fail"] = True
o = req()
MODE["fail"] = False
check(o["state"] == "pending", "creation failure: request stays pending")
check(B.spawn_mode_get()[1]["auto_used"] == before, "failed auto-approve gives the cap slot back")
check("failed" in (pending(o["id"]).get("auto_note") or ""), "error shown on the card: " + str(pending(o["id"]).get("auto_note")))
MODE["boom"] = True
o = req()
MODE["boom"] = False
check(o["state"] == "pending" and B.spawn_mode_get()[1]["auto_used"] == before, "exception in creation: stays pending, slot given back")

# no mkdir in auto mode
missing = SCRATCH / "nope" / "dir"
n0 = len(CALLS)
o = req(cwd=str(missing))
check(o["state"] == "pending" and not missing.exists() and len(CALLS) == n0, "missing folder: pending, NOT created automatically")
check("folder does not exist" in (pending(o["id"]).get("auto_note") or ""), "reason on the card: " + str(pending(o["id"]).get("auto_note")))
code, obj = B.spawn_decide(o["id"], "create", True)
check(code == 200 and missing.exists(), "manual Allow (make the folder) still works")

# the config switch taken away again: a stored 'auto' stops counting at once
B.SPAWN_AUTO_ALLOWED = False
n0 = len(CALLS)
check(req()["state"] == "pending" and len(CALLS) == n0 and B.spawn_mode_get()[1]["mode"] == "manual", "config switch off again: back to manual at once")

# negative control through the real chain: BRIDGE_SPAWN_AUTO_ALLOWED=0 in the environment -> import -> the switch is refused (fresh process)
_child = r'''
import json, os, sys
sys.path.insert(0, sys.argv[1])
import bridge_service as B
c, o = B.spawn_mode_set("auto")
sys.stdout.write("R=" + json.dumps([B.SPAWN_AUTO_ALLOWED, c, B.spawn_mode_get()[1]["mode"]]) + "\n"); sys.stdout.flush()
os._exit(0)
'''
import subprocess  # noqa: E402
_env = dict(os.environ, BRIDGE_SPAWN_AUTO_ALLOWED="0", BRIDGE_DIR=str(SCRATCH / "bridge_env0"), BRIDGE_PORT="18897")
_p = subprocess.run([sys.executable, "-c", _child, str(HERE)], cwd=str(SCRATCH), env=_env, capture_output=True, text=True, timeout=180)
_r = next((json.loads(x[2:]) for x in _p.stdout.splitlines() if x.startswith("R=")), None)
check(_r == [False, 403, "manual"], "env BRIDGE_SPAWN_AUTO_ALLOWED=0 at import: switch not offered, auto refused 403, mode manual (%s %s)" % (_r, _p.stderr[-200:] if _r is None else ""))

print("\nPASSED: %d, FAILS: %d" % (PASSED[0], len(FAILS)))
sys.exit(1 if FAILS else 0)
