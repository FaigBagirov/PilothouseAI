"""POST /accounts/restart_running {move_all} and POST /accounts/active {move_all}: "Move ALL sessions to the active account".
Problem: sessions that chose another subscription account of their own stayed there when the common account was switched or the restart button was
pressed, and the page still reported success.
Methods: equivalence classes of a session (no choice / subscription choice / api choice / choice for the active account) x (no process / idle / working);
state transitions of a working console (listed -> bridge restart -> work ends -> moved); fault injection (backup fails); negative control (without the flag);
signed-out account refused (boundary: loggedIn False / None).
No real claude. Run:  <python> bridge/test_move_all.py [scratch dir]"""
import json
import os
import shutil
import sys
import threading
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRATCH = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__import__("tempfile").gettempdir()) / "moveall_test"
shutil.rmtree(SCRATCH, ignore_errors=True)
SCRATCH.mkdir(parents=True)
HOME, APP, BR = SCRATCH / "home", SCRATCH / "app", SCRATCH / "bridge"
os.environ.update(TEMP=str(SCRATCH), TMP=str(SCRATCH), BRIDGE_DIR=str(BR), BRIDGE_USER_HOME=str(HOME), CLAUDE_APP_DATA=str(APP),
                  IFACE_META_FILE=str(SCRATCH / "claude_meta.json"), BRIDGE_PORT="8899", BRIDGE_STUB_WINDOWS="1", IFACE_URL="http://127.0.0.1:9", CONSOLE_DIRECT="0")
sys.path.insert(0, str(HERE))
import bridge_service as B  # noqa: E402

FAILS = []


def check(cond, what):
    print(("ok:   " if cond else "FAIL: ") + what)
    if not cond:
        FAILS.append(what)


(APP / "claude-code-sessions").mkdir(parents=True)
W = SCRATCH / "work"
W.mkdir()
proj = HOME / ".claude" / "projects" / "slug"
proj.mkdir(parents=True)
KEYS = ("idle", "live", "none", "sub", "plain", "active")
U = {k: "%d1b2c3d4-0000-4000-8000-00000000abcd" % i for i, k in enumerate(KEYS, 1)}
TITLE = {"idle": "Idle API session", "live": "Live sub2 session", "none": "Closed sub2 session", "sub": "Pinned to sub2", "plain": "Follows active", "active": "Pinned to the active account"}
for k, u in U.items():
    lines = [{"type": "user", "uuid": "u1", "cwd": str(W), "timestamp": "2026-01-01T10:00:01Z", "message": {"role": "user", "content": TITLE[k]}},
             {"type": "assistant", "uuid": "a1", "cwd": str(W), "timestamp": "2026-01-01T10:00:02Z", "message": {"role": "assistant", "content": [{"type": "text", "text": "hello"}]}}]
    (proj / (u + ".jsonl")).write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
L = {k: "cli_" + u for k, u in U.items()}

ACC = B.ACCOUNTS
for n in ("sub2", "paid"):
    (HOME / ".claude-acc" / n).mkdir(parents=True)
ACC.file.write_text(json.dumps({"active": "default", "relay": False, "accounts": [
    {"name": "sub2", "dir": str(HOME / ".claude-acc" / "sub2")},
    {"name": "paid", "dir": str(HOME / ".claude-acc" / "paid"), "kind": "api"}]}), encoding="utf-8")


class FakeConsole:
    def __init__(self, local_id, cli_id, account):
        self.local_id, self.cli_id, self.account = local_id, cli_id, account
        self.last_activity = 0
        self.api_error_state = False
        self.lock = threading.Lock()
        self.approvals = {}

    def alive(self):
        return True


C = B.CONSOLE
closed, LIVE, LOGS = [], set(), []
C._close = lambda lid, con, note, who="bridge": (closed.append(lid), C.consoles.pop(lid, None))
C.live_work = lambda lid, c=None: ["a turn is in progress"] if lid in LIVE else []
C.api_error_tail = lambda cli_id: False
B.blog.info = lambda msg, *a, **k: LOGS.append(msg % a if a else msg)


def reload():
    B._all_cache.update(t=0.0, value={})
    B._cli_cache.clear()


def pins():
    return {k: B.session_overrides(L[k]).get("account") for k in L}


def setup():
    closed.clear(), LIVE.clear(), C.restart_pending.clear(), C.account_move.clear(), LOGS.clear(), C.consoles.clear()
    for k, acc in (("sub", "sub2"), ("plain", "default"), ("live", "sub2"), ("idle", "paid")):
        C.consoles[L[k]] = FakeConsole(L[k], U[k], acc)
    for k, acc in (("idle", "paid"), ("sub", "sub2"), ("none", "sub2"), ("live", "sub2"), ("active", "default")):
        B._store_override(L[k], None, None, account=acc)
    B._store_override(L["none"], "claude-sonnet-5-6", "high")
    LIVE.add(L["live"])
    reload()


AUTH = {"loggedIn": None}
ACC.auth_status = lambda name, max_age=60: dict(AUTH)
setup()
START = pins()
AUTH["loggedIn"] = False
code, obj = B.restart_running_http("now", None, move_all=True)
check(code == 409 and "not signed in" in obj["error"] and pins() == START and not closed and not C.account_move, "the active account is signed out: refused, nothing moved")
ACC.set_active = lambda name: (200, {"ok": True, "active": name})
B._dup_refusal = lambda name: None
code, obj = B.set_active_http("sub2", True, move_all=True)
check(code == 409 and pins() == START, "switch to a signed-out account with all sessions: refused, nothing changed")
check(B.restart_running_http("now", None)[0] == 200, "negative control: the plain restart does not ask for the login")
AUTH["loggedIn"] = None                                            # unknown (the check timed out) does not block
code, obj = B.restart_running_http("now", None)
check(code == 200 and pins() == START and not closed and "moved" not in obj, "negative control: without move_all nothing changes")

code, obj = B.restart_running_http("now", None, True, False, "x", move_all=True)
check(code == 409 and pins() == START and not closed, "api sessions asked for but not confirmed: nothing is moved yet")

code, obj = B.restart_running_http("now", None, move_all=True)
p = pins()
check(code == 200 and all(p[k] is None for k in p if k != "idle"), "all subscription choices are gone (%s)" % p)
check(p["idle"] == "paid" and L["idle"] in C.consoles, "negative control: the api session stays as it is")
check(obj["moved"] == 3, "the page is told how many had another account (3, got %s); a choice for the active account is not counted" % obj.get("moved"))
check(B.session_overrides(L["none"]).get("model") == "claude-sonnet-5-6", "the model of a moved session is kept")
check(closed == [L["sub"]], "the idle process is closed at once, the working one is not cut")
check(L["live"] in C.restart_pending and set(C.account_move) == {L["sub"], L["live"]}, "the working one waits on the list")
check(Path(obj["backup"]).is_file(), "a backup of the choices was written")
check(all(C.account_for(L[k]) == "default" for k in L if k != "idle"), "every session starts under the active account from now on")

saved = C._read_state("account_move.json", {})
C.restart_pending.clear()
C.account_move = dict(saved)                                       # a new bridge process: only the file is left
held = dict(C.consoles)
C.consoles.clear()
C._account_move_scan()
check(set(C.account_move) == set(saved), "right after a bridge restart (no console attached yet) nothing is forgotten")
C.consoles.update(held)
C._account_move_scan()
C._restart_pending_tick()
check(L["live"] in C.restart_pending and closed == [L["sub"]], "after the restart the working one is on the list again and still not cut")
C.restart_pending[L["live"]]["t"] -= 7 * 3600
C._restart_pending_tick()
C._account_move_scan()
check(L["live"] in C.restart_pending, "working longer than 6 hours: put back on the list")
LIVE.clear()
C._restart_pending_tick()
check(set(closed) == {L["sub"], L["live"]}, "its work has ended: closed, the next message starts it under the active account")
C.consoles[L["live"]] = FakeConsole(L["live"], U["live"], "default")
for k in C.account_move:
    C.account_move[k] -= 2 * 86400
C._account_move_scan()
check(not C.account_move and C._read_state("account_move.json", None) == {}, "moved and long closed sessions leave the list")

setup()
real_backup = B._backup_overrides
B._backup_overrides = lambda tag: (_ for _ in ()).throw(OSError("disk full"))
code, obj = B.restart_running_http("now", None, move_all=True)
check(code == 500 and "Nothing was moved" in obj["error"] and pins() == START and not closed and not C.account_move, "the backup fails: an error, nothing changed")
B._backup_overrides = real_backup

setup()
code, obj = B.set_active_http("default", False, move_all=True)
check(code == 409 and obj["needs_confirm"] and "also the 4 session(s) that chose another subscription account" in obj["message"] and "1 session(s) on API credits keep theirs" in obj["message"] and pins() == START,
      "switch dialog text names the sessions that move and the api ones that stay; nothing changed before the answer")
code, obj = B.set_active_http("default", True, move_all=True)
check(code == 200 and pins()["sub"] is None and pins()["live"] is None and pins()["idle"] == "paid" and obj["moved"] == 3, "switch with move_all: subscription choices go, api stays")
setup()
B.set_active_http("default", True)
check(pins()["sub"] == "sub2", "negative control: the old request (no move_all) keeps the choices")

print("ALL OK" if not FAILS else "%d FAILED" % len(FAILS))
sys.exit(1 if FAILS else 0)
