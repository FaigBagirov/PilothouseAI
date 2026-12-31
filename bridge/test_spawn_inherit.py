"""create_session inherits the caller's account (always) and effort (only with successor=true). No real claude.exe, no network, only the scratch dir.
Method (named basis): equivalence-class partitioning of the parent's state {effort: set / unknown} x {account: none / subscription pin / paid api pin} x
{explicit parameter: none / given}; positive control (the inherited values reach CONSOLE.new_session and the stored request); negative controls (an explicit
parameter wins over inheritance; a parent without a paid account never gets a paid child; unknown parent values keep the default: no effort, no pin).
Expected results come from the documented rule (account inherited, effort only for a successor, successor=true|false mandatory; an api pin is inherited
because the parent's confirmation covers the child), not from the code. The MCP tool text must say that the values are inherited.
Run:  <python> bridge/test_spawn_inherit.py <scratch dir>"""
import json
import os
import re
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRATCH = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__import__("tempfile").gettempdir()) / "spawn_inherit_test"
shutil.rmtree(SCRATCH, ignore_errors=True)
SCRATCH.mkdir(parents=True)
HOME, APP, BR = SCRATCH / "home", SCRATCH / "app", SCRATCH / "bridge"
FILE_KEY = "sk-ant-DUMMYKEY-spawninherit-0001"
os.environ.update(TEMP=str(SCRATCH), TMP=str(SCRATCH), BRIDGE_DIR=str(BR), BRIDGE_USER_HOME=str(HOME), CLAUDE_APP_DATA=str(APP),
                  IFACE_META_FILE=str(SCRATCH / "claude_meta.json"), BRIDGE_PORT="8899", BRIDGE_STUB_WINDOWS="1", IFACE_URL="http://127.0.0.1:9", CONSOLE_DIRECT="0")
sys.path.insert(0, str(HERE))
import bridge_service as B  # noqa: E402
import blog  # noqa: E402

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
P1, P2 = "1b2c3d4e-0000-4000-8000-00000000abcd", "2b2c3d4e-0000-4000-8000-00000000abcd"
for u in (P1, P2):
    lines = [{"type": "user", "uuid": "aaaaaaaa-0000-4000-8000-000000000001", "cwd": str(W), "timestamp": "2026-12-07T10:00:01Z", "message": {"role": "user", "content": "hi"}}]
    (proj / (u + ".jsonl")).write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
L1, L2 = "cli_" + P1, "cli_" + P2

ACC = B.ACCOUNTS
for n in ("sub2", "paid"):
    (HOME / ".claude-acc" / n).mkdir(parents=True)
ACC.file.write_text(json.dumps({"active": "default", "relay": False, "accounts": [
    {"name": "sub2", "dir": str(HOME / ".claude-acc" / "sub2")},
    {"name": "paid", "dir": str(HOME / ".claude-acc" / "paid"), "kind": "api"}]}), encoding="utf-8")
ACC.auth_status = lambda name, max_age=60: {"loggedIn": name in ("default", "sub2")}
keydir = ACC.file.parent / "state" / "api_keys"
keydir.mkdir(parents=True, exist_ok=True)
(keydir / "paid.key").write_text(FILE_KEY + "\n", encoding="utf-8")

CALLS, NOTES, INFO = [], [], []
B._notify_caller = lambda req, text: NOTES.append(text)
B._meta_apply = lambda *a, **k: None
_info0 = blog.info
blog.info = lambda msg, *a: INFO.append(msg % a if a else msg)


def fake_new_session(cwd, text, model=None, effort=None, account=None, **kw):
    CALLS.append({"model": model, "effort": effort, "account": account, "kw": dict(kw)})
    return 200, {"session_id": "cli_new%d" % len(CALLS)}


B.CONSOLE.new_session = fake_new_session


def reload():
    B._all_cache.update(t=0.0, value={})
    B._cli_cache.clear()


def make(caller, **kw):
    reload()
    data = {"caller": caller, "title": "child", "cwd": str(W), "prompt": "do the thing", "successor": False, **kw}
    return B.spawn_create(data)


def approve(rid):
    CALLS.clear()
    NOTES.clear()
    code, obj = B.spawn_decide(rid, "create")
    return code, obj, (CALLS[-1] if CALLS else {})


# ---- 1. unknown parent values -> today's default (no effort, follows the common account)
code, obj = make(L2)
check(code == 200 and obj.get("effort") is None and obj.get("effort_inherited") is False and obj.get("pinned") is False and obj.get("inherited") is False,
      "parent without effort and without pin: request has no effort, no pin (today's default) (%s)" % {k: obj.get(k) for k in ("effort", "effort_inherited", "pinned", "inherited")})
code, obj, call = approve(obj["id"])
check(code == 200 and call.get("effort") is None and not call.get("account"), "...and new_session gets effort None, no account (%s)" % call)

# ---- 2. effort is inherited from the parent (the page's effort select stores a per-session override)
B._store_override(L2, None, "high")
code, obj = make(L2)
check(code == 200 and obj.get("effort") is None and obj.get("effort_inherited") is False and obj.get("successor") is False,
      "successor=false (make default): the parent's effort 'high' is NOT inherited (%s)" % obj.get("effort"))
code, obj = make(L2, successor=False)
check(code == 200 and obj.get("effort") is None and obj.get("effort_inherited") is False, "successor=false: effort not inherited")
code, obj = make(L2, successor=True)
check(code == 200 and obj.get("effort") == "high" and obj.get("effort_inherited") is True and obj.get("successor") is True and obj.get("effort_inherited") is True, "parent effort 'high' -> the request carries effort high, inherited (%s)" % obj.get("effort"))
req = [r for r in B.spawn_list()[1]["requests"] if r["id"] == obj["id"]][0]
check(req.get("effort") == "high" and req.get("effort_inherited") is True, "the stored request (read by the approval card and by the resume after a restart) carries effort + effort_inherited")
code, obj2, call = approve(obj["id"])
check(code == 200 and call.get("effort") == "high", "positive control: new_session is started with effort high (%s)" % call)
check(any("effort high (inherited from" in n for n in NOTES), "the creator is told 'effort high (inherited from ...)' (%s)" % NOTES[-1:])
check(any("as your successor" in n for n in NOTES), "the creator's message mentions the successor (%s)" % NOTES[-1:])

# ---- 3. an explicit effort wins over inheritance
code, obj = make(L2, effort="low", successor=True)
check(code == 200 and obj.get("effort") == "low" and obj.get("effort_inherited") is False, "explicit effort=low wins over the parent's high, even with successor=true")
code, obj2, call = approve(obj["id"])
check(call.get("effort") == "low", "...and reaches new_session")
code, obj = make(L2, effort="silly")
check(code == 400 and "effort" in obj.get("error", ""), "a bad explicit effort is still refused (400)")

# ---- 4. the parent's SUBSCRIPTION pin is inherited (the new rule); explicit account wins; no manual marker on the child
B._store_override(L2, None, None, account="sub2")          # the owner chose sub2 for the parent in the session menu
code, obj = make(L2)
check(code == 200 and obj.get("account") == "sub2" and obj.get("pinned") is True and obj.get("inherited") is True and obj.get("paid") is False,
      "parent pinned to subscription profile sub2 -> child request on sub2, inherited, not paid (%s)" % {k: obj.get(k) for k in ("account", "pinned", "inherited", "paid")})
code, obj2, call = approve(obj["id"])
check(code == 200 and call.get("account") == "sub2", "positive control: new_session gets account sub2 (%s)" % call)
check(any("on account \u00absub2\u00bb (inherited from" in n for n in NOTES), "the creator is told 'on account sub2 (inherited from ...)' (%s)" % NOTES[-1:])
code, obj = make(L2, account="active")
check(code == 200 and obj.get("pinned") is False and obj.get("inherited") is False, "explicit account=active wins over the inherited pin")
code, obj2, call = approve(obj["id"])
check(not call.get("account"), "...and new_session gets no account")

# ---- 5. paid (api) account: inherited (the parent's confirmation covers the child) and logged; never assigned to a child by itself
B._store_override(L2, None, None, account="")
B.session_account(L1, "paid", True)                       # the owner confirmed the paid account for the parent L1 (the page's confirm)
INFO.clear()
code, obj = make(L1)
check(code == 200 and obj.get("account") == "paid" and obj.get("paid") is True and obj.get("inherited") is True,
      "parent on the paid api account -> child on the same paid account, marked paid + inherited (%s)" % {k: obj.get(k) for k in ("account", "paid", "inherited")})
check(any("paid api account" in m and "inherits" in m for m in INFO), "...and it is logged (%s)" % [m for m in INFO if "paid" in m][:1])
B.spawn_decide(obj["id"], "decline")
code, obj = make(L2)
check(code == 200 and obj.get("paid") is False and obj.get("pinned") is False, "negative control: a parent that is not on a paid account never gets a paid child")
code, obj = make(L2, account="paid")
check(code == 200 and obj.get("paid") is True and obj.get("inherited") is False, "an explicit, signed-in paid account is still a deliberate choice of the caller (as before)")
B.spawn_decide(obj["id"], "decline")

# ---- 6. the MCP tool text tells the sessions about the inheritance
src = (HERE / "iface_mcp.py").read_text(encoding="utf-8")
m = re.search(r'\{"name": "create_session", "description": "([^"]*)"', src)
desc = m.group(1) if m else ""
check("INHERITS your account profile" in desc, "create_session tool description mentions the inheritance of account and effort")
check("ONLY with successor=true" in desc and '"successor": {"type": "boolean"' in src, "tool text: effort inherited only with successor=true; parameter declared")
check("inherited from your session" in src and "effort_inherited" in src, "the tool answer names the inherited effort")

# ---- 7. successor is MANDATORY. Method: equivalence classes of the value {missing, invalid, true, false, string forms}.
base = {"caller": L2, "title": "child", "cwd": str(W), "prompt": "do the thing"}
reload()
code, obj = B.spawn_create(dict(base))
check(code == 400 and "successor" in str(obj.get("error")), "bridge: successor missing -> 400 (%s)" % obj.get("error"))
for bad in (None, "maybe", 2, "", [True]):
    reload()
    code, obj = B.spawn_create({**base, "successor": bad})
    check(code == 400 and "successor" in str(obj.get("error")), "bridge: invalid successor %r -> 400" % (bad,))
for good, want in ((True, True), (False, False), ("true", True), ("false", False), ("1", True), ("0", False), ("yes", True), ("no", False)):
    reload()
    code, obj = B.spawn_create({**base, "successor": good})
    check(code == 200 and obj.get("successor") is want, "bridge: successor %r accepted -> %s" % (good, want))
    if code == 200:
        B.spawn_decide(obj["id"], "decline")
import iface_mcp  # noqa: E402
calls = []
iface_mcp.caller_id = lambda: L2
iface_mcp.CALLER = L2
iface_mcp.bridge = lambda method, path, body=None: (calls.append(body), (200, {"ok": True, "state": "pending", "id": "x"}))[1]
txt, err = iface_mcp.t_create({"title": "t", "cwd": str(W), "prompt": "p"})
check(err is True and "REQUIRED" in txt and not calls, "tool: successor missing -> error, the bridge is not called")
txt, err = iface_mcp.t_create({"title": "t", "cwd": str(W), "prompt": "p", "successor": "maybe"})
check(err is True and not calls, "tool: non-boolean successor -> error, the bridge is not called")
txt, err = iface_mcp.t_create({"title": "t", "cwd": str(W), "prompt": "p", "successor": "true"})
check(err is False and calls and calls[-1].get("successor") is True, "tool: string 'true' (client sent a JSON boolean as a string) -> True passed to the bridge")
calls.clear()
for v in (True, False):
    txt, err = iface_mcp.t_create({"title": "t", "cwd": str(W), "prompt": "p", "successor": v})
    check(err is False and calls and calls[-1].get("successor") is v, "tool: successor=%s passed to the bridge" % v)
check('"required": ["title", "cwd", "prompt", "successor"]' in src and "REQUIRED: true = this new session is YOUR successor" in src, "tool schema: successor is in required, description as ordered")

blog.info = _info0
print("\nALL OK" if not FAILS else "\n%d FAILED:\n- %s" % (len(FAILS), "\n- ".join(FAILS)))
sys.exit(1 if FAILS else 0)
