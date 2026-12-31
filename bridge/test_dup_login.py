"""Two profiles signed in with ONE e-mail (profile B was signed in while the PC browser was logged in to profile A's claude.ai
account; sessions on B silently spent A's limits).  Method: equivalence classes (same e-mail / same e-mail in other letter case / different e-mails / api
profile / signed out) with positive and negative controls, boundary: the e-mail of the sign-in is compared with EVERY other profile.
 - Accounts.email_duplicates and the listing fields email / dup_of;
 - sign-in guard: a pending sign-in that lands on a used e-mail is undone with `claude auth logout` (once), status loggedIn False + rejected_dup;
   a new e-mail is accepted (no logout); an unchanged old login while the window is open is not judged;
 - switching guard in bridge_service: session_account and child_account refuse a duplicate target, a clean one passes.
The claude subprocess is replaced (Accounts._run_claude); no real claude, no real e-mail. Run: <python> bridge/test_dup_login.py [scratch dir]"""
import json
import os
import shutil
import sys
import time
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
SCRATCH = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__import__("tempfile").gettempdir()) / "duplogin_test"
shutil.rmtree(SCRATCH, ignore_errors=True)
SCRATCH.mkdir(parents=True)
HOME, APP, BR = SCRATCH / "home", SCRATCH / "app", SCRATCH / "bridge"
os.environ.update(TEMP=str(SCRATCH), TMP=str(SCRATCH), BRIDGE_DIR=str(BR), BRIDGE_USER_HOME=str(HOME), CLAUDE_APP_DATA=str(APP),
                  IFACE_META_FILE=str(SCRATCH / "claude_meta.json"), BRIDGE_PORT="8898", BRIDGE_STUB_WINDOWS="1", IFACE_URL="http://127.0.0.1:9", CONSOLE_DIRECT="0")
sys.path.insert(0, str(HERE))
import bridge_service as B  # noqa: E402

FAILS = []


def check(cond, what):
    print(("ok:   " if cond else "FAIL: ") + what)
    if not cond:
        FAILS.append(what)


(APP / "claude-code-sessions").mkdir(parents=True)
ACC = B.ACCOUNTS
NAMES = ("alpha", "beta", "gamma", "paid")
for n in NAMES:
    (HOME / ".claude-acc" / n).mkdir(parents=True)
ACC.file.write_text(json.dumps({"active": "default", "relay": False, "accounts": [
    {"name": n, "dir": str(HOME / ".claude-acc" / n), **({"kind": "api"} if n == "paid" else {})} for n in NAMES]}), encoding="utf-8")

# fake claude: one e-mail per profile, changed by the test; `auth logout` signs the profile out
STATE = {"default": "d@example.com", "alpha": "a@example.com", "beta": None, "gamma": "g@example.com", "paid": None}
CALLS = []


def fake_run(name, args, timeout=25):
    CALLS.append((name, tuple(args)))
    if args[:2] == ["auth", "logout"]:
        STATE[name] = None
        return SimpleNamespace(stdout="", returncode=0)
    mail = STATE[name]
    return SimpleNamespace(stdout=json.dumps({"loggedIn": bool(mail), **({"email": mail, "subscriptionType": "max"} if mail else {})}), returncode=0)


ACC._run_claude = fake_run
ACC.log = lambda msg, *a: CALLS.append(("log", msg % a if a else msg))


BASE = dict(STATE)


def reset(**kw):
    STATE.update(BASE)
    STATE.update(kw)
    ACC._status.clear()
    ACC._login_pending.clear()
    ACC._login_pre.clear()
    ACC._login_rejected.clear()
    del CALLS[:]


def logouts():
    return [c for c in CALLS if c[1:2] == (("auth", "logout"),)]


# ---- 1. detection: negative control (all e-mails differ), positive (same, other letter case), api and signed-out profiles ignored
reset(beta="b@example.com")
check(ACC.email_duplicates() == {}, "different e-mails: no duplicates")
reset(beta="A@Example.COM")
check(ACC.email_duplicates() == {"alpha": ["beta"], "beta": ["alpha"]}, "same e-mail in another letter case: both profiles flagged")
reset(beta="A@Example.COM", gamma="a@example.com")
check(ACC.email_duplicates()["alpha"] == ["beta", "gamma"] and ACC.email_duplicates()["gamma"] == ["alpha", "beta"], "three on one e-mail: each lists the other two")
reset(beta="b@example.com", default="a@example.com")
check(ACC.email_duplicates() == {}, "the default profile sharing a named profile's e-mail is NOT a duplicate (the desktop app's own login)")
reset(beta="a@example.com", default="a@example.com")
check(ACC.email_duplicates() == {"alpha": ["beta"], "beta": ["alpha"]}, "two named profiles on one e-mail are flagged, default never listed")
reset(beta=None)
check(ACC.email_duplicates() == {}, "a signed-out profile is never a duplicate")
reset(beta="a@example.com", paid="a@example.com")
check("paid" not in ACC.email_duplicates() and "paid" not in ACC.email_duplicates().get("alpha", []) and not any(c[0] == "paid" for c in CALLS), "api profile ignored (and claude is not run for it)")
reset(beta="a@example.com")
ACC.email_duplicates()
n0 = len(CALLS)
ACC.email_duplicates()
check(len(CALLS) == n0, "cached statuses are reused (no second claude run)")
reset()
check(ACC.email_duplicates(fetch=False) == {} and not CALLS, "fetch=False never runs claude")

# ---- 2. listing rows
reset(beta="a@example.com")
rows = {r["name"]: r for r in ACC.listing()["accounts"]}
check(rows["alpha"]["email"] == "a@example.com" and rows["alpha"]["dup_of"] == ["beta"] and rows["beta"]["dup_of"] == ["alpha"] and rows["gamma"]["dup_of"] == [],
      "listing rows carry email and dup_of")
check(rows["paid"]["email"] is None and rows["paid"]["dup_of"] == [], "api row: no e-mail, no dup_of")
rows = {r["name"]: r for r in ACC.listing(with_status=False)["accounts"]}
check(rows["beta"]["dup_of"] == ["alpha"], "listing without status still reports dup_of from the cache")

# ---- 3. sign-in guard
reset(beta=None)                                         # beta signs in; the browser belongs to alpha's account -> same e-mail
ACC.auth_status("alpha", max_age=0)
ACC._login_pending["beta"] = time.time()
ACC._login_pre["beta"] = ""                              # what open_login_window records for a profile known to be signed out
STATE["beta"] = "A@example.com"
st = ACC.auth_status("beta", max_age=0)
check(st.get("loggedIn") is False and st.get("rejected_dup") == {"other": "alpha", "email": "A@example.com"}, "duplicate sign-in: loggedIn False + rejected_dup")
check(logouts() == [("beta", ("auth", "logout"))], "claude auth logout run exactly once, for the new profile only")
check(STATE["beta"] is None and STATE["alpha"] == "a@example.com", "beta is signed out, alpha untouched")
check(any(c[0] == "log" and "sign-in of beta went to the e-mail of alpha: login undone" in c[1] for c in CALLS), "logged loudly")
check("beta" in ACC._login_rejected and "beta" not in ACC._login_pending, "rejection remembered, pending cleared")
check(ACC.auth_status("beta", max_age=0).get("rejected_dup", {}).get("other") == "alpha", "a later status still says why beta is signed out")
rows = {r["name"]: r for r in ACC.listing()["accounts"]}
check(rows["beta"]["status"]["loggedIn"] is False and rows["beta"]["dup_of"] == [], "after the undo there is no duplicate in the listing")
# a new, free e-mail afterwards is accepted and clears the rejection
del CALLS[:]
ACC._login_pending["beta"] = time.time()
STATE["beta"] = "b@example.com"
st = ACC.auth_status("beta", max_age=0)
check(st.get("loggedIn") is True and st.get("email") == "b@example.com" and "rejected_dup" not in st, "sign-in with a new e-mail is accepted")
check(not logouts() and "beta" not in ACC._login_rejected and "beta" not in ACC._login_pending, "no logout, rejection cleared, pending cleared")
# "Sign in again" while the old duplicate login is still in place: not judged until the e-mail changes
reset(beta="a@example.com")
ACC.auth_status("beta", max_age=0)
ACC._login_pending["beta"] = time.time()
ACC._login_pre["beta"] = "a@example.com"                 # what open_login_window records
st = ACC.auth_status("beta", max_age=0)
check(st.get("loggedIn") is True and not logouts() and "beta" in ACC._login_pending, "unchanged old login while the window is open: not undone, still waiting")
STATE["beta"] = "a@example.com"
STATE["alpha"] = "x@example.com"                          # the new login is on a free e-mail
st = ACC.auth_status("beta", max_age=0)
check(st.get("loggedIn") is True and not logouts(), "old login equal to nobody else's: accepted")
# the window opened for alpha-duplicate, the user logs in with a different but used e-mail (gamma's)
reset(beta="b@example.com")
ACC.auth_status("beta", max_age=0)
ACC._login_pending["beta"] = time.time()
ACC._login_pre["beta"] = "b@example.com"
STATE["beta"] = "g@example.com"
st = ACC.auth_status("beta", max_age=0)
check(st.get("rejected_dup", {}).get("other") == "gamma" and len(logouts()) == 1, "changed e-mail that gamma uses: undone (compared with every other profile)")
# no pending sign-in: a plain status read never logs anybody out
reset(beta="a@example.com")
ACC.auth_status("beta", max_age=0)
check(not logouts(), "no sign-in pending: nothing undone (existing duplicates are only reported)")
# API profiles are never guarded
reset(paid="a@example.com")
ACC._login_pending["paid"] = time.time()
st = ACC.auth_status("paid", max_age=0)
check(not logouts() and "rejected_dup" not in st, "api profile: no guard")

# ---- 4. switching guard (bridge_service)
reset(beta="a@example.com")
ACC.email_duplicates()
why = B._dup_refusal("beta")
check(why and "Account «beta» is signed in with the same e-mail as «alpha»" in why and "Sign beta in again with its own e-mail first." in why, "refusal text for a duplicate target")
check(B._dup_refusal("gamma") is None and B._dup_refusal("") is None and B._dup_refusal("paid") is None, "clean / empty / api target: no refusal")
B.all_sessions = lambda: {"cli_x1": {"local_id": "cli_x1"}}
B.valid_local_id = lambda s: True
STORED = []
B._store_override = lambda *a, **k: STORED.append((a, k))
B.CONSOLE.restart_running = lambda *a, **k: (200, {"closed": 0, "scheduled": 0})
code, obj = B.session_account("cli_x1", "beta")
check(code == 409 and obj.get("duplicate_login") and "same e-mail as «alpha»" in obj["error"] and not STORED, "session_account refuses a duplicate target (409), nothing stored")
code, obj = B.session_account("cli_x1", "gamma")
check(code == 200 and STORED, "session_account allows a clean target")
acc, inh, err = B.child_account("cli_x1", "beta")
check(acc is None and err and "same e-mail" in err, "create_session / fork with an explicit duplicate account is refused")
acc, inh, err = B.child_account("cli_x1", "gamma")
check(acc == "gamma" and err is None, "explicit clean account passes")
# limits snapshot carries email and dup_of (cached only)
code, snap = B.limits_snapshot()
rows = {r["account"]: r for r in snap["accounts"]}
check(rows["beta"]["dup_of"] == ["alpha"] and rows["gamma"]["dup_of"] == [] and "email" in rows["beta"], "limits snapshot rows carry email and dup_of")

# ---- 3b. the undo itself fails: the profile is really still signed in -> report the real state, never "signed out" (positive and negative control)
for mode in ("raises", "exit1"):
    reset(beta=None)
    ACC.auth_status("alpha", max_age=0)
    ACC._login_pending["beta"] = time.time()
    ACC._login_pre["beta"] = ""                              # what open_login_window records for a profile known to be signed out
    STATE["beta"] = "a@example.com"
    real_run = ACC._run_claude

    def failing(name, args, timeout=25, _mode=mode):
        if args[:2] == ["auth", "logout"]:
            CALLS.append((name, tuple(args)))
            if _mode == "raises":
                raise OSError("no claude")
            return SimpleNamespace(stdout="", returncode=1)
        return real_run(name, args, timeout)
    ACC._run_claude = failing
    st = ACC.auth_status("beta", max_age=0)
    ACC._run_claude = real_run
    check(st.get("loggedIn") is True and st.get("logout_failed") is True and "rejected_dup" not in st and st.get("dup_of_login", {}).get("other") == "alpha",
          "logout failed (%s): still reported as signed in, with logout_failed and the other profile" % mode)
    check("beta" not in ACC._login_rejected and "beta" not in ACC._login_pending, "logout failed (%s): no false rejection stored, pending cleared" % mode)
    check(any(c[0] == "log" and "logout FAILED" in c[1] for c in CALLS), "logout failed (%s): logged loudly" % mode)

# ---- 4. review M1: the guard never signs out the default profile, and never signs out when the earlier state is unknown
reset(beta=None, default="d@example.com")
ACC.auth_status("alpha", max_age=0)
ACC._login_pending["default"] = time.time()
STATE["default"] = "a@example.com"                       # default now shows the e-mail of a named profile (they share it on purpose)
st = ACC.auth_status("default", max_age=0)
check(not logouts() and st.get("loggedIn") is True and "rejected_dup" not in st, "default profile: never logged out by the duplicate guard")
reset(beta=None)
ACC.auth_status("alpha", max_age=0)
ACC._login_pending["beta"] = time.time()                  # no _login_pre: the earlier e-mail is unknown
STATE["beta"] = "a@example.com"
st = ACC.auth_status("beta", max_age=0)
check(not logouts() and st.get("loggedIn") is True and st.get("dup_of_login", {}).get("other") == "alpha", "earlier e-mail unknown: only a warning (dup_of_login), no logout")
check(any(c[0] == "log" and "unknown" in c[1] and "no logout" in c[1] for c in CALLS), "the warning is logged")
reset(beta=None)
ACC.auth_status("alpha", max_age=0)
ACC._login_pending["beta"] = time.time(); ACC._login_pre["beta"] = "?"
STATE["beta"] = "a@example.com"
st = ACC.auth_status("beta", max_age=0)
check(not logouts() and st.get("dup_of_login", {}).get("other") == "alpha", "earlier state '?' (no cached status when the window opened): warning only")
code, obj = ACC.open_login_window("default")
check(code == 400 and "opened" not in obj, "the login window route refuses the default profile")
reset(beta=None)
code, obj = ACC.open_login_window("beta")
check(code == 200 and ACC._login_pre.get("beta") == "?", "open_login_window without a cached status records '?' (unknown)")
ACC._status["beta"] = (time.time(), {"loggedIn": False}); ACC._login_last = -1e9
code, obj = ACC.open_login_window("beta")
check(ACC._login_pre.get("beta") == "", "open_login_window with a cached signed-out status records '' (known signed out)")

# ---- R6 (second review): "" only for a FRESH signed-out status; an old status or "signed in without e-mail" is "?" (warning only)
for label, cached, want in (("old signed-out status (3 min)", (time.time() - 180, {"loggedIn": False}), "?"),
                            ("old signed-in status with e-mail (3 min)", (time.time() - 180, {"loggedIn": True, "email": "old@example.com"}), "?"),
                            ("fresh signed-in status without e-mail", (time.time() - 5, {"loggedIn": True}), "?"),
                            ("fresh signed-in status with e-mail", (time.time() - 5, {"loggedIn": True, "email": "Own@Example.com"}), "own@example.com"),
                            ("fresh signed-out status", (time.time() - 5, {"loggedIn": False}), "")):
    reset(beta=None)
    ACC._status["beta"] = cached; ACC._login_last = -1e9
    code, obj = ACC.open_login_window("beta")
    check(code == 200 and ACC._login_pre.get("beta") == want, "R6: %s -> recorded %r (got %r)" % (label, want, ACC._login_pre.get("beta")))

print("\n%d failure(s)" % len(FAILS))
sys.exit(1 if FAILS else 0)
