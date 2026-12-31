r"""The account the page names is the account that is used, and a login that ends is announced. Case covered: ~/.claude held the login of account B
while .claude.json (= `claude auth status`) named account A; the login of the active account ended on 19.12 and the page said nothing for 5 days.
Methods: decision table (owner same / other / unknown x login valid / ended by date / emptied / file missing / file broken), boundary values around the end
date and the 3-day warning, negative controls, secret check (no token in any answer). `claude` is replaced by a fake; synthetic e-mails and tokens only.
Run:  <python> bridge/test_login_state.py [scratch dir]"""
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRATCH = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__import__("tempfile").gettempdir()) / "loginstate_test"
shutil.rmtree(SCRATCH, ignore_errors=True)
SCRATCH.mkdir(parents=True)
HOME, BR = SCRATCH / "home", SCRATCH / "bridge"
os.environ.update(TEMP=str(SCRATCH), TMP=str(SCRATCH), BRIDGE_DIR=str(BR), BRIDGE_USER_HOME=str(HOME), CLAUDE_APP_DATA=str(SCRATCH / "app"),
                  IFACE_META_FILE=str(SCRATCH / "claude_meta.json"), BRIDGE_PORT="8899", BRIDGE_STUB_WINDOWS="1", IFACE_URL="http://127.0.0.1:9", CONSOLE_DIRECT="0")
sys.path.insert(0, str(HERE))
import bridge_service as B  # noqa: E402

FAILS = []


def check(cond, what):
    print(("ok:   " if cond else "FAIL: ") + what)
    if not cond:
        FAILS.append(what)


A = B.ACCOUNTS
NOW = time.time()
SECRET = "TESTSECRET-not-a-key"
dirs = {"default": HOME / ".claude", "one": HOME / ".claude-acc" / "one", "two": HOME / ".claude-acc" / "two", "paid": HOME / ".claude-acc" / "paid"}
for d in dirs.values():
    d.mkdir(parents=True, exist_ok=True)
A.file.write_text(json.dumps({"active": "one", "relay": False, "accounts": [{"name": n, "dir": str(dirs[n]), **({"kind": "api"} if n == "paid" else {})} for n in ("one", "two", "paid")]}), encoding="utf-8")
seq = [0]


def write(p, obj):
    p.write_text(obj if isinstance(obj, str) else json.dumps(obj), encoding="utf-8")
    seq[0] += 1
    os.utime(p, ns=(int(NOW * 1e9) + seq[0] * 10 ** 9,) * 2)


def ident(n, uid, mail):
    write(dirs[n] / ".claude.json", {"oauthAccount": {"accountUuid": uid, "emailAddress": mail}})


def cred(n, uid, until, tokens=True, **kw):
    write(dirs[n] / ".credentials.json", {"claudeAiOauth": {"accessToken": SECRET if tokens else "", "refreshToken": SECRET if tokens else "", "accountUuid": uid, "refreshTokenExpiresAt": int(until * 1000), **kw}})


class R:
    def __init__(self, out):
        self.stdout = out


STATUS = {"default": "a@example.com", "one": "b@example.com", "two": "a@example.com"}
A._run_claude = lambda name, args, timeout=25: R(json.dumps({"loggedIn": True, "email": STATUS.get(name), "authMethod": "claude.ai"}))
ident("default", "AAA", "a@example.com"), ident("one", "BBB", "b@example.com"), ident("two", "AAA", "a@example.com")
cred("default", "BBB", NOW + 20 * 86400), cred("one", "BBB", NOW + 20 * 86400), cred("two", "AAA", NOW + 20 * 86400)

s = A.auth_status("default", 0)
check(s["email"] == "b@example.com" and s["shown_email"] == "a@example.com", "the login belongs to another account than Claude names: the real owner is shown")
s = A.auth_status("one", 0)
check(s["email"] == "b@example.com" and "shown_email" not in s and s["login_until"] == int(NOW + 20 * 86400), "negative control: owner matches, no remark; the end date is given")
cred("default", "CCC", NOW + 20 * 86400)
check(A.auth_status("default", 0)["email"] is None and A.login_state("default")["mismatch"], "an owner nobody knows: no name rather than a wrong one")
cred("default", None, NOW + 20 * 86400)
check(A.auth_status("default", 0)["email"] == "a@example.com" and not A.login_state("default")["mismatch"], "a login file without an owner: as before")
check(A.login_state("paid") is None and "paid" not in A.login_states(), "api profiles have no subscription login")

for off, want in ((-1, True), (60, False)):
    cred("one", "BBB", NOW + off)
    check(A.login_state("one")["out"] is want, "end date %+d s from now: out = %s" % (off, want))
cred("one", "BBB", NOW + 86400, tokens=False, loginEnded="time_limit")
check(A.login_state("one")["out"], "emptied login file (what Claude leaves behind): out")
last = A.login_state("one")
write(dirs["one"] / ".credentials.json", "{ half")
check(A.login_state("one") == last, "file being rewritten: the last known state is kept")
(dirs["one"] / ".credentials.json").unlink()
A._status["one"] = (time.time(), {"loggedIn": None})
check(A.login_state("one") is None, "no file and nothing known: no statement")
A._status["one"] = (time.time(), {"loggedIn": False})
check(A.login_state("one")["out"], "no file and `auth status` says signed out: out")
check(SECRET not in json.dumps([A.login_states(), A.auth_status("two", 0), A.listing()]), "no token in any answer")
os.environ["CLAUDE_CODE_OAUTH_TOKEN"] = SECRET
check("CLAUDE_CODE_OAUTH_TOKEN" not in A.env("two") and A.env("two")["CLAUDE_CONFIG_DIR"] == str(dirs["two"]), "a token in the bridge's own environment cannot replace the login of the profile")
del os.environ["CLAUDE_CODE_OAUTH_TOKEN"]

cred("one", "BBB", NOW - 10)
A.set_active("two")
code, obj = B.set_active_http("one", True)
check(code == 409 and A.active_name() == "two", "an account whose login has ended cannot become the common one")
cred("one", "BBB", NOW + 86400)
code, obj = B.set_active_http("one", True)
check(code == 200 and A.active_name() == "one", "negative control: after a new login it can")
check(B._sessions_list()[1]["logins"]["one"]["until"] == int(NOW + 86400), "the session list carries the logins")

src = (HERE.parent / "web" / "server.py").read_text(encoding="utf-8")
ns = {"time": time}
exec(re.search(r"def _login_events\(.*?\n    return out\n", src, re.S).group(0), ns)        # the function alone: importing server.py would start the web app
ev = ns["_login_events"]
L = lambda **k: {"account": "one", "logins": {n: {"out": o, "until": u} for n, (o, u) in k.items()}}
m = {}
check([e[0].split(":")[0] for e in ev(L(one=(True, 5)), m, NOW)] == ["login-out"] and ev(L(one=(True, 5)), m, NOW) == [], "active login ended: one notification, not repeated")
check(ev(L(two=(True, 5)), {}, NOW) == [], "negative control: an account that is not active and has ended: no notification")
check(len(ev(L(two=(False, NOW + 3 * 86400 - 5)), {}, NOW)) == 1 and ev(L(two=(False, NOW + 3 * 86400 + 5)), {}, NOW) == [], "boundary: warned from 3 days before the end")
check(len(ev(L(one=(True, 9)), m, NOW)) == 1, "the next login that ends is announced again")
check(ev({"account": "one"}, {}, NOW) == [], "an older bridge without `logins`: nothing")
print("ALL OK" if not FAILS else "%d FAILED" % len(FAILS))
sys.exit(1 if FAILS else 0)
