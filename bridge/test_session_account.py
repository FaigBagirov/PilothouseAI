"""interface MCP tool set_session_account: one session or every live member of a group moves to another account.
Method: equivalence classes (single / group / bad arguments) + negative controls (archived member, the caller, 409 without confirm, 3 failures in a row).
Basis of the 3-failure stop: the retry-limit rule (at most 3 failures, then stop and report). No network: bridge() is a fake, meta file is temp.
Run: PYTHONIOENCODING=utf-8 <python> bridge/test_session_account.py <scratch dir>   (without the argument: the system temp folder)"""
import json, os, sys, tempfile
from pathlib import Path
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import iface_mcp as M
import metafile

FAILS = []
def check(c, w):
    print(("ok:   " if c else "FAIL: ") + w)
    if not c: FAILS.append(w)

U = lambda n: "%08x-0000-4000-8000-000000000000" % n
SESS = [{"local_id": "local_" + U(i), "cli_id": U(i)} for i in range(1, 7)]   # 1,2,3 live, 4 archived, 5 caller, 6 other group
_base = sys.argv[1] if len(sys.argv) > 1 else None
if _base:
    os.makedirs(_base, exist_ok=True)
tmp = tempfile.mkdtemp(prefix="sacc_", dir=_base)
meta_path = os.path.join(tmp, "claude_meta.json")
meta = {"groups": [{"id": "g1", "name": "Team", "aliases": ["Old Team"]}, {"id": "g2", "name": "Other"}],
        "sessions": {U(1): {"group": "g1"}, U(2): {"group": "g1"}, U(3): {"group": "g1"}, U(4): {"group": "g1", "archived": True},
                     U(5): {"group": "g1"}, U(6): {"group": "g2"}}}
with open(meta_path, "w", encoding="utf-8") as f: json.dump(meta, f)
M.META = meta_path
M.CALLER = SESS[4]["local_id"]; M._caller_done = True

CALLS, ANSWERS = [], {}
def fake_bridge(method, path, body=None):
    if (method, path) == ("GET", "/sessions"):
        return 200, {"sessions": SESS, "groups": []}
    assert (method, path) == ("POST", "/session_account"), (method, path)
    CALLS.append(dict(body))
    r = ANSWERS.get(body["session_id"]) or ANSWERS.get("*")
    if r: return r(body) if callable(r) else r
    return 200, {"ok": True, "account": body["account"], "pinned": True, "paid": False, "closed": 1, "scheduled": 0}
M.bridge = fake_bridge
def reset(): CALLS.clear(); ANSWERS.clear()
H = M.HANDLERS["set_session_account"]
ids = lambda: [c["session_id"] for c in CALLS]

check("set_session_account" in [t["name"] for t in M.TOOLS], "tool is declared in TOOLS")
check(any(t["name"] == "set_session_account" and t["inputSchema"]["required"] == ["account"] for t in M.TOOLS), "only account is required in the schema")

# single session
reset(); txt, err = H({"session_id": SESS[0]["local_id"], "account": "sub2"})
check(not err and len(CALLS) == 1 and CALLS[0] == {"session_id": SESS[0]["local_id"], "account": "sub2", "confirm": False}, "single: one POST, confirm False by default")
check("sub2" in txt and "restarted now" in txt, "single: answer names account and 'restarted now': %r" % txt)
reset(); ANSWERS["*"] = (200, {"ok": True, "account": "sub2", "closed": 0, "scheduled": 1})
txt, err = H({"session_id": "cli_" + U(2), "account": "sub2"})
check(not err and "after its current work" in txt and CALLS[0]["session_id"] == "cli_" + U(2), "single: busy console -> 'after its current work'; cli_ id passed through")

# 409 without confirm / confirm passed through
reset(); ANSWERS["*"] = lambda b: (200, {"ok": True, "account": b["account"], "paid": True, "closed": 1}) if b["confirm"] else (409, {"needs_confirm": True, "account": b["account"], "message": "x"})
txt, err = H({"session_id": SESS[0]["local_id"], "account": "paid"})
check(err and "only the owner can move a session to a paid account" in txt, "409 without confirm -> clear error: %r" % txt)
txt, err = H({"session_id": SESS[0]["local_id"], "account": "paid", "confirm": True})
check(err and CALLS[-1]["confirm"] is False, "negative control: a session cannot pass confirm=true (paid accounts are the owner's decision)")
txt, err = H({"session_id": SESS[0]["local_id"], "account": "paid", "confirm": "yes"})
check(err and CALLS[-1]["confirm"] is False, "negative control: confirm as a string is not passed either")

# other errors
reset(); ANSWERS["*"] = (404, {"error": "unknown account"})
txt, err = H({"session_id": SESS[0]["local_id"], "account": "nope"})
check(err and "unknown account" in txt, "404 -> returned as an error")
reset(); ANSWERS["*"] = (0, {"error": "bridge unreachable: x"})
txt, err = H({"session_id": SESS[0]["local_id"], "account": "a"})
check(err and "unreachable" in txt, "bridge down -> error")

# group
reset(); txt, err = H({"group": "Team", "account": "sub2"})
check(not err and ids() == [SESS[i]["local_id"] for i in range(3)], "group: only the 3 live members are called (archived, caller, other group left out): %s" % ids())
check("total: 3 ok, 0 failed" in txt and "skipped" in txt and SESS[4]["local_id"] in txt, "group: per-session lines, total, caller skip is said: %r" % txt)
reset(); txt, err = H({"group": "old team", "account": "sub2"})
check(not err and len(CALLS) == 3, "group: an old name (alias), any case, works")
reset(); txt, err = H({"group": "Other", "account": "sub2"})
check(not err and ids() == [SESS[5]["local_id"]], "group Other: its single member")
reset(); meta["sessions"][U(1)]["archived"] = meta["sessions"][U(2)]["archived"] = meta["sessions"][U(3)]["archived"] = True
json.dump(meta, open(meta_path, "w", encoding="utf-8"))
txt, err = H({"group": "Team", "account": "sub2"})
check(not err and ids() == [SESS[4]["local_id"]], "caller is the only live target -> it is called")
for i in (1, 2, 3): meta["sessions"][U(i)].pop("archived")
json.dump(meta, open(meta_path, "w", encoding="utf-8"))

reset(); txt, err = H({"group": "No such group", "account": "sub2"})
check(err and "unknown group" in txt and not CALLS, "unknown group -> error, no POST")
reset(); ANSWERS[SESS[1]["local_id"]] = (404, {"error": "unknown session"})
txt, err = H({"group": "Team", "account": "sub2"})
check(err and len(CALLS) == 3 and "total: 2 ok, 1 failed" in txt, "one failure does not stop the others; error flag set")

# stop after 3 failures in a row: 4 targets (add a 4th live member)
more = {"local_id": "local_" + U(7), "cli_id": U(7)}; SESS.append(more); meta["sessions"][U(7)] = {"group": "g1"}
more2 = {"local_id": "local_" + U(8), "cli_id": U(8)}; SESS.append(more2); meta["sessions"][U(8)] = {"group": "g1"}
json.dump(meta, open(meta_path, "w", encoding="utf-8"))
reset(); ANSWERS["*"] = (500, {"error": "boom"})
txt, err = H({"group": "Team", "account": "sub2"})
check(err and len(CALLS) == 3 and "stopped after 3 failures" in txt and "total: 0 ok, 3 failed" in txt, "3 failures in a row: stop, 2 of 5 targets not tried: %d calls" % len(CALLS))
reset(); n = [0]
def alt(b):
    n[0] += 1
    return (500, {"error": "boom"}) if n[0] % 3 else (200, {"ok": True, "account": "a"})
ANSWERS["*"] = alt
txt, err = H({"group": "Team", "account": "sub2"})
check(len(CALLS) == 5 and "stopped" not in txt, "negative control: failures that are not in a row do not stop the run")

# bad arguments
reset()
for a, w in (({"account": "x"}, "neither"), ({"session_id": "s", "group": "Team", "account": "x"}, "both"), ({"session_id": "s"}, "no account"), ({"session_id": "s", "account": "  "}, "blank account")):
    txt, err = H(a)
    check(err and not CALLS, "bad arguments (%s) -> error, no POST: %r" % (w, txt))

print("FAILED: %d" % len(FAILS) if FAILS else "OK"); sys.exit(1 if FAILS else 0)
