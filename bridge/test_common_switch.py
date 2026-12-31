"""Per-session account choice, the common (active) account switch, restart of running consoles, and inheritance by child sessions.

Methods (named per section):
  * equivalence-class partitioning of the pin kind of a session {no pin, subscription pin, api pin, dangling pin (profile gone)} for
    account_for / session_account / pins_summary / child_account, with one representative of each class;
  * state-transition testing A -> B -> A of the common account (default -> sub2 -> default) and of one session pin ("" -> sub -> "" -> api -> ""):
    the second switch must not lose or resurrect anything;
  * boundary-value analysis: 0 pins and many pins in pins_summary, an api profile with a key file (signed in) versus without it (not signed in);
  * negative controls: every confirm gate is first called WITHOUT the confirmation and must change nothing (the file bytes of the stored
    choices are compared before and after), then called with it (positive control) so the refusal is not a broken route.
Expected results come from the documented design (README / docstrings): a subscription switch needs confirm=true; an api profile is never the
common account (409); an api pin needs confirm and a signed-in profile; a child inherits only an api pin; a PAID child is never approved
automatically. They do not come from observing the code.
Nothing real starts: CLAUDE_EXE points to a missing file in the scratch dir, auth_status / install_tools are fakes, CONSOLE.new_session is a fake.
Run:  python bridge/test_common_switch.py <empty scratch dir>
"""
import json
import os
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if len(sys.argv) < 2:
    sys.exit("usage: test_common_switch.py <empty scratch dir>")
SCRATCH = Path(sys.argv[1]).resolve()
shutil.rmtree(SCRATCH, ignore_errors=True)
SCRATCH.mkdir(parents=True)
HOME, APP, BR = SCRATCH / "home", SCRATCH / "app", SCRATCH / "bridge"
for _d in (HOME / ".claude" / "projects", APP / "claude-code-sessions"):
    _d.mkdir(parents=True, exist_ok=True)
for _k in ("BRIDGE_SPAWN_AUTO_ALLOWED", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "BRIDGE_PASS_ENV_API_KEY"):
    os.environ.pop(_k, None)
os.environ.update(TEMP=str(SCRATCH), TMP=str(SCRATCH), BRIDGE_DIR=str(BR), BRIDGE_USER_HOME=str(HOME), CLAUDE_APP_DATA=str(APP),
                  BRIDGE_CLAUDE_DIR=str(HOME / ".claude"), CLAUDE_ACC_ROOT=str(HOME / ".claude-acc"), BRIDGE_TRASH_DIR=str(SCRATCH / "trash"),
                  CLAUDE_EXE=str(SCRATCH / "no-claude.exe"), IFACE_META_FILE=str(SCRATCH / "claude_meta.json"), BRIDGE_PORT="18171",
                  BRIDGE_HOST="127.0.0.1", BRIDGE_STUB_WINDOWS="1", IFACE_URL="http://127.0.0.1:9", CONSOLE_DIRECT="0")
sys.path.insert(0, str(HERE))
import bridge_service as B  # noqa: E402

FAILS = []
TOTAL = [0]


def check(cond, what):
    TOTAL[0] += 1
    print(("ok:   " if cond else "FAIL: ") + what)
    if not cond:
        FAILS.append(what)


# ---------------------------------------------------------------- scratch world: sessions, accounts
W = SCRATCH / "work"
W.mkdir()
proj = HOME / ".claude" / "projects" / "slug"
proj.mkdir(parents=True)
NAMES = ("none", "sub", "sub2", "api", "dang", "parent", "p_api", "p_sub", "p_dang", "extra1", "extra2", "extra3")
U = {k: "%08x-0000-4000-8000-00000000abcd" % i for i, k in enumerate(NAMES, 1)}
for k, u in U.items():
    lines = [{"type": "user", "uuid": "aaaaaaaa-0000-4000-8000-000000000001", "cwd": str(W), "timestamp": "2026-01-01T10:00:01Z",
              "message": {"role": "user", "content": "hello " + k}}]
    (proj / (u + ".jsonl")).write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
L = {k: "cli_" + u for k, u in U.items()}

ACC = B.ACCOUNTS
PROFILES = {"sub2": "sub", "sub3": "sub", "paid": "api", "paid2": "api"}
for n in PROFILES:
    (HOME / ".claude-acc" / n).mkdir(parents=True)


def write_accounts(active="default", only=None):
    accs = [{"name": n, "dir": str(HOME / ".claude-acc" / n), "kind": k} for n, k in PROFILES.items() if only is None or n in only]
    ACC.file.parent.mkdir(parents=True, exist_ok=True)
    ACC.file.write_text(json.dumps({"active": active, "relay": False, "accounts": accs}), encoding="utf-8")


write_accounts()
ACC.auth_status = lambda name, max_age=60: {"loggedIn": not ACC.is_api(name)}   # subscription profiles are signed in; an api profile is "signed in" only by its key file
ACC.install_tools = lambda name: (200, {"installed": True, "message": "stub"})


def set_key_file(name, present=True):
    f = ACC.key_file(name)
    if present:
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("sk-ant-test-0000-DUMMY-cs-key-0001\n", encoding="utf-8")
    elif f.exists():
        f.unlink()


B._all_cache.update(t=0.0, value={})
B._notify_caller = lambda req, text: None
B._meta_apply = lambda *a, **k: None
CALLS = []


def fake_new_session(cwd, text, model, effort, cli_id=None, **kw):
    CALLS.append({"cli_id": cli_id, "account": kw.get("account")})
    return 200, {"session_id": "cli_new%d" % len(CALLS)}


B.CONSOLE.new_session = fake_new_session
B.CONSOLE.adopt_registered = lambda cli_id, text: None


def reload():
    B._all_cache.update(t=0.0, value={})
    B._cli_cache.clear()


def raw_bytes():
    return B.OVERRIDES_FILE.read_bytes() if B.OVERRIDES_FILE.exists() else b""


def pin(k):
    return B.session_overrides(L[k]).get("account")


def setup():
    """Back to the known start: active = default, key file of 'paid' present, pins: sub->sub2, sub2->sub3, api->paid, dang->ghost."""
    write_accounts()
    set_key_file("paid", True)
    set_key_file("paid2", False)
    B.OVERRIDES_FILE.parent.mkdir(parents=True, exist_ok=True)
    B.OVERRIDES_FILE.write_text("{}", encoding="utf-8")
    reload()
    B._store_override(L["sub"], None, None, account="sub2")
    B._store_override(L["sub2"], None, None, account="sub3")
    B._store_override(L["api"], None, None, account="paid")
    B._store_override(L["dang"], None, None, account="ghost")
    reload()


# ---------------------------------------------------------------- 1. account_for (equivalence classes of the pin)
setup()
C = B.CONSOLE
check(C.account_for(L["none"]) == "default", "account_for: no pin -> the active account (default)")
check(C.account_for(L["sub"]) == "sub2", "account_for: a pin on an existing subscription profile -> that profile")
check(C.account_for(L["api"]) == "paid", "account_for: a pin on an existing api profile -> that profile")
check(C.account_for(L["dang"]) == "default", "account_for: a dangling pin (profile gone) -> ignored, the active account")
check(C.account_for(L["none"], ov={"account": "sub3"}) == "sub3", "account_for: an override passed in by the caller is used instead of the file")
check(C.account_for(L["sub"], names=["default"], active="default") == "default", "account_for: names passed in decide existence (pin not among them -> active)")
code, obj = B.set_active_http("sub3", True, "t")
reload()
check(code == 200 and ACC.active_name() == "sub3", "common switch default -> sub3 (confirmed): 200")
check(C.account_for(L["none"]) == "sub3" and C.account_for(L["sub"]) == "sub2" and C.account_for(L["api"]) == "paid" and C.account_for(L["dang"]) == "sub3",
      "after the switch: no pin and dangling follow sub3, real pins keep their own profile")
code, obj = B.set_active_http("default", True, "t")
reload()
check(code == 200 and C.account_for(L["none"]) == "default" and C.account_for(L["sub"]) == "sub2", "state transition A -> B -> A: back to default, pins intact")
write_accounts(active="paid")                                           # hand-edited file: an api profile as the common account
check(ACC.active_name() == "default" and C.account_for(L["none"]) == "default", "accounts.json with an api profile as active: it is never the common account")
write_accounts(active="ghost")
check(ACC.active_name() == "default", "accounts.json with an unknown active name: default")
write_accounts()

# ---------------------------------------------------------------- 2. session_account
setup()
before = raw_bytes()
code, obj = B.session_account(L["none"], "sub2", False)
reload()
check(code == 200 and obj.get("pinned") is True and obj.get("paid") is False and obj.get("account") == "sub2" and pin("none") == "sub2",
      "session_account: a subscription profile is stored without confirm (paid false)")
code, obj = B.session_account(L["none"], "", False)
reload()
check(code == 200 and obj.get("pinned") is False and pin("none") is None, "session_account: '' clears the pin (follows the active account again)")
code, obj = B.session_account(L["none"], "sub3", False)
reload()
code, obj = B.session_account(L["none"], "active", False)
reload()
check(code == 200 and pin("none") is None, "session_account: 'active' clears the pin too")
code, obj = B.session_account(L["none"], "ghost", False)
check(code == 404 and obj.get("error") == "unknown account" and pin("none") is None, "session_account: an unknown profile -> 404, nothing stored")
code, obj = B.session_account("local_00000000-0000-4000-8000-000000000000", "sub2", False)
check(code == 404, "session_account: an unknown session -> 404")
code, obj = B.session_account("not-an-id", "sub2", False)
check(code == 400, "session_account: a malformed session id -> 400")
b0 = raw_bytes()
code, obj = B.session_account(L["none"], "paid", False)
reload()
check(code == 409 and obj.get("needs_confirm") is True and obj.get("account") == "paid" and "API credits" in obj.get("message", ""),
      "negative control: api pin WITHOUT confirm -> 409 needs_confirm with the cost message")
check(pin("none") is None and raw_bytes() == b0, "negative control: nothing was stored (overrides file byte-identical)")
set_key_file("paid2", False)
code, obj = B.session_account(L["none"], "paid2", True)
reload()
check(code == 409 and obj.get("not_signed_in") is True and not obj.get("needs_confirm") and pin("none") is None,
      "boundary: api profile NOT signed in (no key file, no login) -> 409 not_signed_in even with confirm, nothing stored")
code, obj = B.session_account(L["none"], "paid", True)
reload()
check(code == 200 and obj.get("paid") is True and obj.get("pinned") is True and obj.get("account") == "paid" and pin("none") == "paid",
      "positive control: api pin WITH confirm and a key file -> 200, paid true, stored")
check(C.account_for(L["none"]) == "paid", "the stored api pin is what account_for returns")
code, obj = B.session_account(L["none"], "", False)
reload()
check(code == 200 and pin("none") is None and obj.get("paid") is False, "state transition: api pin -> '' clears it, no confirm needed to leave the paid account")
set_key_file("paid", False)
code, obj = B.session_account(L["none"], "paid", True)
check(code == 409 and obj.get("not_signed_in") is True, "boundary: the key file of the api profile removed -> not signed in again (409)")
set_key_file("paid", True)
check(B.session_account(L["none"], "paid", True)[0] == 200, "boundary: key file back -> accepted again")
B.session_account(L["none"], "", False)
reload()

# ---------------------------------------------------------------- 3. pins_summary (0 pins, many pins)
setup()
check(B.pins_summary() == {"sub": 2, "api": 1, "dangling": 1}, "pins_summary: sub 2 / api 1 / dangling 1 (%s)" % B.pins_summary())
check(set(B.pins_summary()) == {"sub", "api", "dangling"}, "pins_summary has exactly the keys sub, api, dangling")
for k in ("extra1", "extra2", "extra3"):
    B._store_override(L[k], None, None, account="paid")
B._store_override(L["p_sub"], None, None, account="sub3")
reload()
check(B.pins_summary() == {"sub": 3, "api": 4, "dangling": 1}, "boundary (many pins): 4 api, 3 sub, 1 dangling (%s)" % B.pins_summary())
B._store_override(L["extra1"], "claude-test-model", None)               # another override on a pinned session does not change the counts
reload()
check(B.pins_summary()["api"] == 4, "an override without an account choice (model) is not a pin and does not change counts")
B.OVERRIDES_FILE.write_text("{}", encoding="utf-8")
reload()
check(B.pins_summary() == {"sub": 0, "api": 0, "dangling": 0}, "boundary: 0 pins -> all zeros")
check(B.api_pinned_sessions() == [], "api_pinned_sessions: empty when there are no pins")
setup()
aps = B.api_pinned_sessions()
check(len(aps) == 1 and aps[0]["local_id"] == L["api"] and aps[0]["account"] == "paid", "api_pinned_sessions: only the api-pinned session (not sub, not dangling)")

# ---------------------------------------------------------------- 4. set_active_http: the confirm gate
setup()
b0 = raw_bytes()
a0 = ACC.file.read_bytes()
code, obj = B.set_active_http("sub2", False, "t")
check(code == 409 and obj.get("needs_confirm") is True and obj.get("account") == "sub2", "negative control: switch WITHOUT confirm -> 409 needs_confirm")
check(obj.get("pins") == {"sub": 2, "api": 1, "dangling": 1}, "the 409 carries the pin counts (%s)" % obj.get("pins"))
check("3 session(s) keep their own choice" in obj.get("message", ""), "the message names how many sessions keep their own choice (sub + api = 3)")
check(ACC.active_name() == "default" and ACC.file.read_bytes() == a0 and raw_bytes() == b0, "negative control: nothing changed (accounts.json and the pins byte-identical)")
code, obj = B.set_active_http("default", False, "t")
check(code == 409 and obj.get("needs_confirm") is True and ACC.file.read_bytes() == a0, "the gate also covers the switch to default without confirm")
code, obj = B.set_active_http("paid", False, "t")
check(code == 409 and obj.get("api") is True and ACC.active_name() == "default", "api profile without confirm: 409 (refused as common account)")
code, obj = B.set_active_http("paid", True, "t")
reload()
check(code == 409 and obj.get("api") is True and "needs_confirm" not in obj and ACC.active_name() == "default" and raw_bytes() == b0,
      "api profile WITH confirm: still 409, nothing changed (confirm cannot make a paid profile the common account)")
code, obj = B.set_active_http("ghost", True, "t")
check(code == 404 and ACC.active_name() == "default", "unknown profile -> 404, nothing changed")
code, obj = B.set_active_http("", True, "t")
check(code == 404, "empty profile name -> 404")
code, obj = B.set_active_http("sub2", True, "t")
reload()
check(code == 200 and obj.get("ok") is True and obj.get("active") == "sub2" and isinstance(obj.get("stale"), list) and ACC.active_name() == "sub2",
      "positive control: confirm -> 200 {ok, active, stale}, common account is sub2")
check(pin("sub") == "sub2" and pin("sub2") == "sub3" and pin("api") == "paid" and pin("dang") == "ghost" and pin("none") is None,
      "the switch does not touch any session's own choice")
code, obj = B.set_active_http("default", True, "t")
reload()
check(code == 200 and obj.get("active") == "default" and ACC.active_name() == "default" and raw_bytes() == b0, "state transition A -> B -> A: back to default, pins unchanged")
code, obj = B.set_active_http("default", True, "t")
check(code == 200 and obj.get("active") == "default", "switching to the account that is already active is accepted (idempotent)")

# ---------------------------------------------------------------- 5. restart_running_http
setup()
check(B.restart_running_http("sometimes", None)[0] == 400, "restart_running: bad mode -> 400")
check(B.restart_running_http("now", "not-a-list")[0] == 400, "restart_running: ids that is not a list -> 400")
check(B.restart_running_http("now", ["bad id"])[0] == 400, "restart_running: a malformed id in ids -> 400")
code, obj = B.restart_running_http("now", None)
check(code == 200 and obj.get("closed") == 0 and obj.get("scheduled") == 0, "boundary: no console running -> 200, closed 0, scheduled 0")
b0 = raw_bytes()
code, obj = B.restart_running_http("now", None, return_api=True, confirm=False)
reload()
check(code == 409 and obj.get("needs_confirm") is True and [x["local_id"] for x in obj.get("api_sessions", [])] == [L["api"]],
      "negative control: return_api WITHOUT confirm, with 1 api session -> 409 needs_confirm listing it")
check(raw_bytes() == b0 and pin("api") == "paid", "negative control: the api pin is still there (file byte-identical)")
code, obj = B.restart_running_http("now", None, return_api=True, confirm=True)
reload()
check(code == 200 and [x["local_id"] for x in obj.get("api_returned", [])] == [L["api"]], "positive control: return_api WITH confirm -> 200, api_returned lists the session")
check(pin("api") is None and pin("sub") == "sub2" and pin("sub2") == "sub3" and pin("dang") == "ghost", "the api pin is cleared; subscription and dangling pins are left alone")
code, obj = B.restart_running_http("now", None, return_api=True, confirm=False)
check(code == 200 and obj.get("api_returned") == [], "boundary: return_api without confirm but 0 api sessions -> 200 (nothing to confirm)")
# a fake console that runs under the OLD account: stale until restarted
setup()


class FakeCon:
    def __init__(self, account):
        self.account = account
        self.last_activity = 0.0

    def alive(self):
        return True


CLOSED = []
C.live_work = lambda lid, con: []
C._close = lambda lid, con, why, who="?": (CLOSED.append(lid), C.consoles.pop(lid, None))
C.consoles[L["none"]] = FakeCon("default")
C.consoles[L["sub"]] = FakeCon("sub2")
check(C.stale_sessions() == [], "stale_sessions: consoles that run under their target account are not stale")
code, obj = B.set_active_http("sub3", True, "t")
reload()
st = obj.get("stale") or []
check(code == 200 and [s["local_id"] for s in st] == [L["none"]] and st[0]["account"] == "default" and st[0]["target"] == "sub3" and st[0]["state"] == "idle",
      "after the switch only the session without its own choice is stale (it runs under default, target sub3); the pinned one is not")
code, obj = B.restart_running_http("now", [L["sub"]])
check(code == 200 and obj.get("closed") == 0 and CLOSED == [], "restart_running with ids of a non-stale session: nothing closed")
code, obj = B.restart_running_http("now", None)
check(code == 200 and obj.get("closed") == 1 and CLOSED == [L["none"]] and obj.get("active") == "sub3", "restart_running now: the idle stale console is closed, the pinned one stays")
C.consoles.clear()

# ---------------------------------------------------------------- 6. child_account
setup()
check(B.child_account(L["none"]) == ("", False, None), "child_account: parent without a pin -> '' (follows the common account)")
check(B.child_account(L["sub"])[0] and B.child_account(L["sub"])[1:] == (True, None), "child_account: parent with a subscription pin -> the same profile, inherited")
check(B.child_account(L["api"]) == ("paid", True, None), "child_account: parent with an api pin -> (api profile, inherited True)")
check(B.child_account(L["dang"]) == ("", False, None), "child_account: parent with a dangling pin -> ''")
check(B.child_account(L["none"], "active") == ("", False, None), "child_account: want 'active' -> ''")
check(B.child_account(L["api"], "active") == ("", False, None), "child_account: want 'active' beats an api parent")
check(B.child_account(L["none"], "sub3") == ("sub3", False, None), "child_account: want an existing subscription profile -> it")
check(B.child_account(L["api"], "sub3") == ("sub3", False, None), "child_account: an explicit want beats the parent's api pin")
check(B.child_account(L["none"], "paid") == ("paid", False, None), "child_account: want an api profile with a key file -> it (not inherited)")
acc_, _f, why = B.child_account(L["none"], "ghost")
check(acc_ is None and bool(why) and "does not exist" in why, "child_account: want an unknown profile -> error text")
acc_, _f, why = B.child_account(L["none"], "paid2")
check(acc_ is None and bool(why) and "not signed in" in why, "boundary: want an api profile that is not signed in -> error text")
check(B.child_account("local_00000000-0000-4000-8000-0000000000ff") == ("", False, None), "child_account: a parent that has no record at all -> ''")
set_key_file("paid", False)
acc_, _f, why = B.child_account(L["api"])
check(acc_ is None and bool(why) and "parent" in why, "api parent whose key file is gone -> refused loudly, not silently demoted")
set_key_file("paid", True)

# ---------------------------------------------------------------- 7. create_session of a child: stored account, never auto-approved when paid
setup()
B.SPAWN_AUTO_ALLOWED = True
check(B.spawn_mode_set("auto")[1]["mode"] == "auto", "spawn auto mode switched on (allowed by the config flag set in this test)")
# make parents out of dedicated sessions
B._store_override(L["p_api"], None, None, account="paid")
B._store_override(L["p_sub"], None, None, account="sub2")
B._store_override(L["p_dang"], None, None, account="ghost")
reload()


def child(parent, **extra):
    code, obj = B.spawn_create(dict({"caller": L[parent], "title": "child", "cwd": str(W), "prompt": "do it", "successor": False}, **extra))
    return code, obj


def record(obj):
    return B.read_json(B.SPAWN_FILE, {}).get(obj["id"], {})


n0 = len(CALLS)
code, obj = child("parent")
check(code == 200 and obj.get("state") == "created" and obj.get("auto") is True and len(CALLS) == n0 + 1 and obj.get("paid") is False,
      "positive control: auto mode ON, parent without a pin -> the child is auto-approved (free child)")
check(record(obj).get("account") == "" and record(obj).get("account_inherited") is False, "that request records account '' and account_inherited false")
n0 = len(CALLS)
code, obj = child("p_sub")
check(code == 200 and obj.get("state") == "created" and len(CALLS) == n0 + 1 and record(obj).get("account") and record(obj).get("account_inherited") is True, "subscription-pinned parent: child auto-approved, the pin is inherited")
code, obj = child("p_dang")
check(code == 200 and obj.get("state") == "created" and record(obj).get("account") == "", "dangling-pinned parent: child auto-approved on the common account")
n0 = len(CALLS)
code, obj = child("p_api")
rec = record(obj)
check(code == 200 and rec.get("account") == "paid" and rec.get("account_inherited") is True and rec.get("status") == "pending",
      "api-pinned parent: the request stores account 'paid' and account_inherited true, status pending")
check(obj.get("state") == "pending" and obj.get("paid") is True and obj.get("inherited") is True and obj.get("pinned") is True and not obj.get("auto"),
      "api-pinned parent with auto mode ON: the answer says pending, paid, inherited - NOT auto")
check(len(CALLS) == n0, "no console session was started for the paid child (new_session not called)")
check(any(r["id"] == obj["id"] and r.get("account_paid") is True for r in B.spawn_list()[1]["requests"]), "spawn_list marks the waiting request as account_paid")
code2, obj2 = child("none", account="paid")
check(code2 == 200 and obj2.get("state") == "pending" and obj2.get("paid") is True and obj2.get("inherited") is False and record(obj2).get("account") == "paid" and len(CALLS) == n0,
      "explicit account=paid from an unpinned parent: also waits for the owner (paid), inherited false")
code3, obj3 = child("p_api", account="active")
check(code3 == 200 and obj3.get("state") == "created" and record(obj3).get("account") == "" and obj3.get("paid") is False,
      "api parent but the child asked for 'active': an unpaid child, auto-approved (the explicit choice beats inheritance)")
code4, obj4 = child("none", account="paid2")
check(code4 == 409 and "not signed in" in obj4.get("error", ""), "child asked for an api profile that is not signed in -> 409, no request stored")
code5, obj5 = child("none", account="ghost")
check(code5 == 409 and "does not exist" in obj5.get("error", ""), "child asked for an unknown profile -> 409")
# the owner's manual Allow of the paid request starts it under that account
code6, obj6 = B.spawn_decide(obj["id"], "create", False)
check(code6 == 200 and obj6.get("status") == "created" and CALLS[-1]["account"] == "paid", "manual Allow of the paid request starts the session with account 'paid'")
# auto mode OFF: the same paid request still waits (control that the previous result was not a side effect of the mode)
B.spawn_mode_set("manual")
n0 = len(CALLS)
code7, obj7 = child("p_api")
check(code7 == 200 and obj7.get("state") == "pending" and len(CALLS) == n0, "auto mode OFF (manual): the paid child waits as well")
B.SPAWN_AUTO_ALLOWED = False

print("\n%d checks, %d failed" % (TOTAL[0], len(FAILS)))
sys.exit(1 if FAILS else 0)
