"""The "stopped" mark of the session list (limit_retry.last_stop + the row field limit_hit of bridge_service._sessions_list).
Usage: python test_stop_mark.py [work dir]      Synthetic journals on a throw-away BRIDGE_DIR; record shapes copied from real journals with the texts replaced.

Test design (named methods):
  A  decision table (ISTQB; Myers): stop kind {limit, weekly limit, credits, billing, login, payment} x what came after the stop
     {nothing, user message, placeholder "<synthetic>" record, other API error, side-chain answer, meta record} -> the mark stays;
     x {real text answer, real tool call, real thinking} -> the mark is gone (negative controls), plus a normal session that never gets it.
  B  boundary values (Myers; Jorgensen): stop record just inside / far outside one read chunk; records appended after a cached answer;
     a line longer than a chunk; half-written last line; journal age MAX_AGE_S -1 / +1 s; file replaced by a shorter one.
  C  decision table of the list row: stop kind x turn running or not -> limit_hit and working.
"""
import json
import os
import sys
import tempfile
import time
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = sys.argv[1] if len(sys.argv) > 1 else tempfile.gettempdir()
os.makedirs(ROOT, exist_ok=True)
os.environ["BRIDGE_DIR"] = tempfile.mkdtemp(prefix="bridge_sm_", dir=ROOT)
sys.path.insert(0, HERE)
import bridge_service as B  # noqa: E402
import limit_retry as lr    # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="sm_hist_", dir=ROOT))
fails = []
N = [0]


def check(name, cond, info=""):
    print(("ok   " if cond else "FAIL ") + name + ((" :: " + str(info)[:300]) if not cond else ""))
    if not cond:
        fails.append(name)


def rec(t, content, **kw):
    N[0] += 1
    base = {"type": t, "uuid": "u%05d" % N[0], "isSidechain": False, "timestamp": "2026-12-24T10:00:%02d.000Z" % (N[0] % 60),
            "message": {"role": t, "content": content}}
    base.update(kw)
    return base


def asst(text="done", model="claude-sonnet-5-5", stop="end_turn", block=None, **kw):
    r = rec("assistant", [block or {"type": "text", "text": text}], **kw)
    r["message"].update(model=model, stop_reason=stop)
    return r


def err(text, error, **kw):
    return asst(text, model="<synthetic>", stop="stop_sequence", isApiErrorMessage=True, error=error, **kw)


STOPS = {
    "limit": lambda: err("You've hit your 5-hour limit \u00b7 resets 6pm (Europe/Berlin) \u00b7 out of usage credits", "rate_limit", apiError="usage_limit_reached"),
    "weekly": lambda: err("You've hit your weekly limit \u00b7 resets Dec 26, 4am (Europe/Berlin)", "rate_limit", apiError="usage_limit_reached"),
    "credits": lambda: err("You're out of usage credits. Switch to another model", "rate_limit", apiError="model_requires_usage_credits", apiErrorCode="credits_required"),
    "billing": lambda: err("Credit balance is too low", "billing_error"),
    "login": lambda: err("Failed to authenticate: this login reached its time limit and cannot be renewed.", "authentication_failed"),
    "payment": lambda: err("Claude Code can't use your Claude subscription, usually because a payment is past due", "oauth_org_not_allowed"),
}
KIND = {"limit": "limit", "weekly": "limit", "credits": "credits", "billing": "credits", "login": "login", "payment": "payment"}
STAYS = {
    "nothing": lambda: [],
    "a user message": lambda: [rec("user", "From another session: hello")],
    "a placeholder record (<synthetic>)": lambda: [asst("No response requested.", model="<synthetic>", stop="stop_sequence")],
    "another API error (overloaded)": lambda: [rec("user", "go"), err("API Error: Overloaded", "server_error")],
    "a side-chain answer": lambda: [asst(isSidechain=True)],
    "a meta record": lambda: [rec("user", "caveat", isMeta=True)],
}
CLEARS = {
    "a real text answer": lambda: [rec("user", "go"), asst()],
    "a real tool call": lambda: [rec("user", "go"), asst(stop="tool_use", block={"type": "tool_use", "id": "t1", "name": "Bash", "input": {}})],
    "a real thinking record": lambda: [rec("user", "go"), asst(stop=None, block={"type": "thinking", "thinking": ""})],
}
BASE = [rec("user", "work"), asst()]


def write(recs, name=None, tail=""):
    N[0] += 1
    p = TMP / ((name or "j%05d" % N[0]) + ".jsonl")
    p.write_bytes(("".join(json.dumps(r) + "\n" for r in recs) + tail).encode("utf-8"))
    return p


def append(p, recs):
    with open(p, "ab") as f:
        f.write("".join(json.dumps(r) + "\n" for r in recs).encode("utf-8"))


def kind_of(p):
    v = lr.last_stop(p)
    return v and v["stop"]


# ---------------------------------------------------------------- A
for sn, stop in STOPS.items():
    for an, after in STAYS.items():
        got = kind_of(write(BASE + [stop()] + after()))
        check("A %s stop, then %s -> mark %s" % (sn, an, KIND[sn]), got == KIND[sn], got)
    for an, after in CLEARS.items():
        got = kind_of(write(BASE + [stop()] + after()))
        check("A %s stop, then %s -> no mark" % (sn, an), got is None, got)
check("A negative control: a normal session", kind_of(write(BASE)) is None)
check("A negative control: an API error that is not a stop (overloaded) after a normal answer", kind_of(write(BASE + [err("API Error: Overloaded", "server_error")])) is None)
check("A negative control: a new session with only a user message", kind_of(write([rec("user", "hi")])) is None)
check("A newest stop wins: limit, then login ended", kind_of(write(BASE + [STOPS["limit"](), rec("user", "go"), STOPS["login"]()])) == "login")

# ---------------------------------------------------------------- B
pad = lambda n: [rec("user", "x" * 4000) for _ in range(n // 4000 + 1)]
check("B1 stop record far behind one read chunk (messages after it), no cache", kind_of(write(BASE + [STOPS["limit"]()] + pad(3 * lr.TAIL_BYTES))) == "limit")
check("B2 one line longer than a chunk after the stop", kind_of(write(BASE + [STOPS["limit"](), rec("user", "y" * (2 * lr.TAIL_BYTES))])) == "limit")
check("B3 the stop record itself is longer than a chunk", kind_of(write(BASE + [err("You've hit your session limit " + "z" * (2 * lr.TAIL_BYTES), "rate_limit")])) == "limit")
p = write(BASE + [STOPS["limit"]()])
first = kind_of(p)
append(p, pad(lr.STOP_MAX_BYTES + lr.TAIL_BYTES))
check("B4 cached stop survives more than STOP_MAX_BYTES of appended messages", first == "limit" and kind_of(p) == "limit", (first, kind_of(p)))
append(p, [asst()])
check("B5 ... and a real answer appended later removes it", kind_of(p) is None, kind_of(p))
p = write(BASE, tail='{"type": "assistant", "message": {"role": "assis')
kind_of(p)
whole = json.dumps(STOPS["limit"]())
p.write_bytes(("".join(json.dumps(r) + "\n" for r in BASE) + whole[:60]).encode("utf-8"))
half = kind_of(p)
with open(p, "ab") as f:
    f.write((whole[60:] + "\n").encode("utf-8"))
check("B6 a half-written stop record is read once it is complete", half is None and kind_of(p) == "limit", (half, kind_of(p)))
p = write(BASE + [STOPS["limit"](), rec("user", "q" * 500)])
kind_of(p)
write(BASE, name=p.stem)
check("B7 the file replaced by a shorter one: read again from the end", kind_of(p) is None, kind_of(p))
for dt, want in ((-1, "limit"), (1, None)):
    p = write(BASE + [STOPS["limit"]()])
    t = time.time() - lr.MAX_AGE_S - dt
    os.utime(p, (t, t))
    v = lr.stop_mark(p)
    check("B8 journal age MAX_AGE_S%+d s -> mark %s" % (dt, want), (v and v["stop"]) == want, v)
check("B9 missing file -> None", lr.last_stop(TMP / "nope.jsonl") is None)

# ---------------------------------------------------------------- C: the row of the session list
sessions, paths = {}, {}


def add(n, recs):
    cli = "%08d-0000-4000-8000-000000000000" % n
    sid = "local_" + cli
    paths[cli] = write(recs, name="row%d" % n)
    sessions[sid] = {"local_id": sid, "cli_id": cli, "title": "t%d" % n, "cwd": str(TMP), "last_activity": 1000 - n, "archived": False, "model": "claude-sonnet-5-5"}
    return sid


B.all_sessions = lambda *a, **k: sessions
B.history_path = lambda cli, *a, **k: paths.get(cli)
rows_in = {}
for i, sn in enumerate(STOPS):
    rows_in[add(10 + i, BASE + [STOPS[sn]()])] = (sn + " stop, idle", KIND[sn], False)
    rows_in[add(30 + i, BASE + [STOPS[sn](), rec("user", "new message")])] = (sn + " stop, a new message, turn running", KIND[sn], True)
    rows_in[add(50 + i, BASE + [STOPS[sn](), rec("user", "go"), asst(stop="tool_use")])] = (sn + " stop, the model answers, turn running", None, True)
rows_in[add(70, BASE)] = ("normal session", None, False)
for cache in (B._open_cache, B._aerr_cache, B._marks_cache):
    cache.clear()
res = B._sessions_list()
res = res[1] if isinstance(res, tuple) else res
rows = {r["local_id"]: r for r in res["sessions"]}
for sid, (name, want, work) in rows_in.items():
    r = rows[sid]
    got = r["limit_hit"] and r["limit_hit"].get("stop")
    check("C %s -> limit_hit %s, working %s" % (name, want, work), got == want and r["working"] is work, (got, r["working"]))

print("\n%d failed" % len(fails) if fails else "\nOK")
sys.exit(1 if fails else 0)
