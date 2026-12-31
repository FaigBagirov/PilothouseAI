"""Checks for limit_retry.py (sessions stopped by the usage limit + one-click retry). Usage: python test_limit_retry.py [tempdir]   (tempdir, else env LR_TEST_TMP, else the system temp dir)
Fixture journals only: no real session, no bridge, no console. Record shapes copied from real journals.

Test design (named methods):
  A  equivalence partitioning of journal tails (ISTQB / Myers): limit-error last | limit-error followed by a newer user record | by a newer assistant record |
     normal end_turn | API error of another kind (overloaded) | credits error | side-chain / meta records after the error | half-written last line | variants of the text.
  B  boundary value analysis (Myers; Jorgensen) on three numeric limits: reset moment vs now (-1, 0, +1 s), journal age vs MAX_AGE_S (-1, +1 s), tail window
     (error record is the last line of a file larger than TAIL_BYTES, so the first line read is cut).
  C  state-transition testing (Chow 1978; ISTQB) of the batch: sent -> next; refusal in the middle -> next goes on; memory refusal -> rest not_sent; 3 failures -> stop;
     a session that resumed meanwhile -> skipped; second batch while one runs -> 409; bad input -> 400.
  D  cache invalidation by (size, mtime): an appended record changes the answer.
"""
import json
import os
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import limit_retry as lr  # noqa: E402

fails = []


def check(name, cond, info=""):
    print(("ok   " if cond else "FAIL ") + name + ((" :: " + str(info)[:300]) if (info and not cond) else ""))
    if not cond:
        fails.append(name)


_BASE = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("LR_TEST_TMP")
if _BASE:
    os.makedirs(_BASE, exist_ok=True)
TMP = tempfile.mkdtemp(prefix="limit_retry_test_", dir=_BASE or None)
NOW = 1_794_300_000.0                        # a fixed "now" (a realistic resetsAt value)
N = [0]


def rec(t, content, **kw):
    N[0] += 1
    base = {"type": t, "uuid": "u%05d" % N[0], "isSidechain": False, "timestamp": "2026-11-10T05:27:%02d.000Z" % (N[0] % 60),
            "message": {"role": t, "content": content}}
    base.update(kw)
    return base


def limit_rec(text="You've hit your 5-hour limit \u00b7 resets 1pm (Europe/Berlin)", resets_at=int(NOW) + 3600, **kw):
    r = rec("assistant", [{"type": "text", "text": text}], isApiErrorMessage=True, error="rate_limit", apiError="usage_limit_reached", apiErrorStatus=429,
            quotaLimits={"status": "rejected", "resetsAt": resets_at, "rateLimitType": "five_hour"}, **kw)
    r["message"]["model"] = "<synthetic>"
    return r


def normal_end():
    r = rec("assistant", [{"type": "text", "text": "done"}])
    r["message"]["stop_reason"] = "end_turn"
    return r


def placeholder():
    r = rec("assistant", [{"type": "text", "text": "No response requested."}])
    r["message"]["model"] = "<synthetic>"
    return r


def write(name, recs, raw_tail=""):
    p = os.path.join(TMP, name + ".jsonl")
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        f.write("".join(json.dumps(r) + "\n" for r in recs) + raw_tail)
    return p


# ---------------------------------------------------------------- A: equivalence classes of journal tails
base = [rec("user", "work"), normal_end()]
cls = {
    "A1 limit error is the last record -> listed": (base + [limit_rec()], True),
    "A2 limit error, then a newer user message -> still listed (the model has not answered)": (base + [limit_rec(), rec("user", "continue")], True),
    "A3 limit error, then a newer assistant answer -> not listed": (base + [limit_rec(), normal_end()], False),
    "A3b limit error, then a placeholder <synthetic> record -> still listed": (base + [limit_rec(), placeholder()], True),
    "A4 normal end_turn last -> not listed": (base, False),
    "A5 other API error (overloaded) last -> not listed": (base + [rec("assistant", [{"type": "text", "text": "API Error: Overloaded"}], isApiErrorMessage=True, error="unknown", apiErrorStatus=529)], False),
    "A6 credits error (rate_limit but needs credits) -> not listed": (base + [rec("assistant", [{"type": "text", "text": "You're out of usage credits."}], isApiErrorMessage=True,
                                                                              error="rate_limit", apiError="model_requires_usage_credits", apiErrorCode="credits_required")], False),
    "A7 limit error, then a side-chain record -> still listed (side chain is not the main thread)": (base + [limit_rec(), rec("assistant", [{"type": "text", "text": "sub"}], isSidechain=True)], True),
    "A8 limit error, then an isMeta record -> still listed": (base + [limit_rec(), rec("user", "meta", isMeta=True)], True),
    "A9 side-chain limit error as the last record, main thread ended normally -> not listed": (base + [limit_rec(isSidechain=True)], False),
    "A10 weekly variant with date in the reset text -> listed": (base + [limit_rec("You've hit your weekly limit \u00b7 resets Nov 10, 12pm (Europe/Berlin)")], True),
    "A11 'session limit' variant -> listed": (base + [limit_rec("You've hit your session limit \u00b7 resets 7:30pm (Europe/Berlin)")], True),
}
for name, (recs, want) in cls.items():
    p = write("a", recs)
    got = lr.parse_tail(p)
    check(name, bool(got) == want, got)
p = write("a_half", base + [limit_rec()], raw_tail='{"type": "assistant", "message": {"role": "assis')       # half-written last line (the writer is mid-record)
check("A12 half-written last line is skipped, the limit record before it decides", bool(lr.parse_tail(p)))
p = write("a_fields", base + [limit_rec("You've hit your weekly limit \u00b7 resets Nov 10, 12pm (Europe/Berlin)")])
v = lr.parse_tail(p)
check("A13 fields: resets text, epoch, kind", v and v["resets"] == "Nov 10, 12pm (Europe/Berlin)" and v["resets_at"] == int(NOW) + 3600 and v["kind"] == "weekly", v)
p = write("a_nores", base + [limit_rec("You've hit your 5-hour limit", resets_at=None)])
v = lr.parse_tail(p)
check("A14 no 'resets' text and no epoch -> listed with empty fields", v and v["resets"] == "" and v["resets_at"] is None and v["kind"] == "session", v)
check("A15 missing file -> None, no exception", lr.parse_tail(os.path.join(TMP, "nope.jsonl")) is None)

# ---------------------------------------------------------------- B: boundaries
sessions, paths, sent = {}, {}, []
CLOCK = [NOW]


def add_session(lid, recs, age_s=60, account="acc1", title=None, archived=False):
    N[0] += 1
    p = write("s_%s_%d" % (lid, N[0]), recs)          # a new file per call: the cache key is the path + (size, mtime)
    t = NOW - age_s
    os.utime(p, (t, t))
    cli = "%08d-0000-4000-8000-000000000000" % int(lid[1:])
    sessions["local_" + cli] = {"local_id": "local_" + cli, "cli_id": cli, "title": title or ("title " + lid), "cwd": "/work/x", "archived": archived, "_acct": account}
    paths[cli] = p
    return "local_" + cli


BUSY = set()


def configure(send_fn):
    lr.configure(all_sessions=lambda: sessions, history_path=lambda cli: paths.get(cli), account_of=lambda s: s["_acct"], valid_id=lambda x: isinstance(x, str) and x.startswith("local_"),
                 now=lambda: CLOCK[0], sleep=lambda s: pauses.append(s), send=send_fn,
                 busy=lambda lid, s: lid in BUSY)


pauses = []
configure(lambda lid, text, cid: (200, {}))
for dt, want in ((-1, False), (0, False), (1, True)):
    sessions.clear()
    sid = add_session("s1", base + [limit_rec(resets_at=int(NOW) + dt)])
    row = lr.listing()["items"][0]
    check("B1 resets_at = now%+d s -> reset_pending=%s (strictly in the future)" % (dt, want), row["reset_pending"] is want, row)
sessions.clear()
add_session("s2", base + [limit_rec()], age_s=lr.MAX_AGE_S - 1)
add_session("s3", base + [limit_rec()], age_s=lr.MAX_AGE_S + 1)
ids = [r["local_id"] for r in lr.listing()["items"]]
check("B2 journal age MAX_AGE_S-1 listed, MAX_AGE_S+1 not", len(ids) == 1 and "00000002" in ids[0], ids)
# tail window: a huge journal whose last record is the limit error; the first line read is cut in the middle
big = [rec("user", "x" * 2000) for _ in range(120)] + [limit_rec()]            # ~240 KB > TAIL_BYTES (128 KB)
p = write("big", big)
check("B3 file larger than the tail window: size > TAIL_BYTES", os.path.getsize(p) > lr.TAIL_BYTES, os.path.getsize(p))
check("B4 limit error found in the tail of a big file (cut first line ignored)", bool(lr.parse_tail(p)))
sessions.clear()
add_session("s4", base + [limit_rec()], archived=True)
check("B5 archived session is not listed", lr.listing()["items"] == [])

# ---------------------------------------------------------------- D: cache by (size, mtime)
sessions.clear()
sid = add_session("s5", base + [limit_rec()])
check("D1 listed before the retry", len(lr.listing()["items"]) == 1)
p = paths[sessions[sid]["cli_id"]]
with open(p, "a", encoding="utf-8") as f:
    f.write(json.dumps(normal_end()) + "\n")
check("D2 a newer answer appended -> leaves the list (cache invalidated by size/mtime)", lr.listing()["items"] == [])

# ---------------------------------------------------------------- C: batch state transitions
def fresh(n=5, **kw):
    sessions.clear()
    return [add_session("s%d" % (10 + i), base + [limit_rec()], title="T%d" % i, **kw) for i in range(n)]


def run(ids_, script, text=None):
    """script: list of (code, obj) answers for successive sends"""
    sent.clear()
    pauses.clear()
    it = iter(script)

    def send(lid, txt, cid):
        sent.append((lid, txt, cid))
        return next(it)
    configure(send)
    return lr.send_batch(ids_, text)


ids5 = fresh()
code, out = run(ids5, [(200, {"route": "console"})] * 5)
st = [r["status"] for r in out["results"]]
check("C1 all five sent in order, default text, pauses = n-1", code == 200 and st == ["sent"] * 5 and [s[0] for s in sent] == ids5 and sent[0][1] == lr.DEFAULT_TEXT and len(pauses) == 4 and out["ok"], (st, pauses))
check("C2 every send has its own cid", len({s[2] for s in sent}) == 5, sent)
code, out = run(ids5, [(200, {}), (409, {"error": "session is archived"}), (200, {}), (200, {}), (200, {})], text="  go on  ")
st = [r["status"] for r in out["results"]]
check("C3 a refusal (409) in the middle: the others are still sent, text trimmed", st == ["sent", "refused", "sent", "sent", "sent"] and sent[0][1] == "go on" and not out["ok"], st)
check("C3b refusal reason is reported", out["results"][1]["reason"] == "session is archived", out["results"][1])
code, out = run(ids5, [(200, {}), (200, {}), (503, {"error": "the computer is almost out of memory (free commit 900 MB, limit 2048 MB)"})] + [(200, {})] * 2)
st = [r["status"] for r in out["results"]]
check("C4 memory refusal at the 3rd: batch stops, rest are not_sent, no more sends", st == ["sent", "sent", "refused", "not_sent", "not_sent"] and len(sent) == 3 and "memory" in out["stopped"], (st, len(sent)))
code, out = run(ids5, [(500, {"error": "boom"})] * 5)
st = [r["status"] for r in out["results"]]
check("C5 three failures in total: stop after the 3rd (project retry rule), no retry of the same session", st == ["failed"] * 3 + ["not_sent"] * 2 and len(sent) == 3 and len({s[0] for s in sent}) == 3, (st, len(sent)))
code, out = run(ids5, [(500, {"error": "x"}), (200, {}), (500, {"error": "x"}), (200, {}), (500, {"error": "x"})])
check("C5b failures separated by successes still count to 3 in total", [r["status"] for r in out["results"]].count("failed") == 3 and out["stopped"], out)
# a session that resumes DURING the batch (after the first send, in the pause) is skipped
ids5 = fresh()
cli3 = sessions[ids5[2]]["cli_id"]


def resume_during(lid, txt, cid):
    sent.append((lid, txt, cid))
    if len(sent) == 1:
        with open(paths[cli3], "a", encoding="utf-8") as f:
            f.write(json.dumps(normal_end()) + "\n")
    return 200, {}


sent.clear()
configure(resume_during)
code, out = lr.send_batch(ids5, None)
st = [r["status"] for r in out["results"]]
check("C6b a session that resumes during the batch is skipped at its turn (re-check before every send)", st == ["sent", "sent", "skipped", "sent", "sent"] and len(sent) == 4, st)
ids5 = fresh()
# a session that resumed between the list and the click is skipped, not sent
p = paths[sessions[ids5[1]]["cli_id"]]
with open(p, "a", encoding="utf-8") as f:
    f.write(json.dumps(normal_end()) + "\n")
code, out = run(ids5, [(200, {})] * 5)
st = [r["status"] for r in out["results"]]
check("C6 a session with a newer record is skipped, not sent", st == ["sent", "skipped", "sent", "sent", "sent"] and len(sent) == 4, st)
ids5 = fresh()
code, out = run(["local_00000099-0000-4000-8000-000000000000"], [(200, {})])
check("C7 an id that is not in the list is skipped (nothing sent)", out["results"][0]["status"] == "skipped" and not sent, out)
code, out = run(ids5[:1] * 3, [(200, {})] * 3)
check("C8 duplicate ids are sent once", len(sent) == 1 and len(out["results"]) == 1, sent)
for name, args in (("C9 empty list", ([], None)), ("C9 not a list", ("x", None)), ("C9 bad id", (["../x"], None)), ("C9 text too long", (ids5[:1], "x" * 8001)), ("C9 empty text after trim", (ids5[:1], "   "))):
    code, out = run(args[0], [(200, {})], args[1])
    check(name + " -> 400, nothing sent", code == 400 and not sent, (code, out))
many = [("local_%08d-0000-4000-8000-000000000000" % i) for i in range(lr.MAX_BATCH + 1)]
code, out = run(many, [])
check("C10 more than MAX_BATCH ids -> 400", code == 400, out)
# a second batch while one runs
fresh(2)
gate, started = threading.Event(), threading.Event()


def slow(lid, txt, cid):
    started.set()
    gate.wait(5)
    return 200, {}


configure(slow)
res = {}
th = threading.Thread(target=lambda: res.update(r=lr.send_batch(list(sessions), None)))
th.start()
started.wait(5)
code2, out2 = lr.send_batch(list(sessions)[:1], None)
gate.set()
th.join(10)
check("C11 second batch while one runs -> 409; the first one finishes", code2 == 409 and res["r"][0] == 200, (code2, res))
code3, out3 = lr.send_batch(list(sessions)[:1], None)
check("C12 the lock is released after a batch", code3 == 200, (code3, out3))
# a crash inside send counts as a failure and does not kill the batch
ids3 = fresh(3)


def crash(lid, txt, cid):
    raise RuntimeError("boom")


configure(crash)
code, out = lr.send_batch(ids3, None)
check("C13 an exception in send = failed (3 failures stop the batch), returns 200 with results", code == 200 and [r["status"] for r in out["results"]] == ["failed"] * 3, out)
# listing order: newest stop first
sessions.clear()
a = add_session("s20", base + [limit_rec()])
b = add_session("s21", base + [dict(limit_rec(), timestamp="2026-11-10T09:00:00.000Z")])
check("D3 list is sorted newest stop first", [r["local_id"] for r in lr.listing()["items"]] == [b, a])

# E: decision table stop kind x turn running (only an idle "limit" stop is listed and sent to)
ids3 = fresh(3)
BUSY.add(ids3[1])
code, out = run(ids3, [(200, {})] * 3)
check("E1 a running turn is not listed", [r["local_id"] for r in lr.listing()["items"]].count(ids3[1]) == 0)
check("E2 a running turn is never sent to, marked busy", [r["status"] for r in out["results"]] == ["sent", "skipped", "sent"] and out["results"][1].get("busy") is True and len(sent) == 2, out)
BUSY.clear()
for n_, (nm, er, kw) in enumerate((("billing", "billing_error", {}), ("login", "authentication_failed", {}), ("payment", "oauth_org_not_allowed", {}))):
    sessions.clear()
    add_session("s%d" % (40 + n_), base + [rec("assistant", [{"type": "text", "text": nm}], isApiErrorMessage=True, error=er, **kw)])
    check("E3 %s stop is not in the retry list" % nm, lr.listing()["items"] == [])

print("\n%d failed" % len(fails) if fails else "\nOK")
sys.exit(1 if fails else 0)
