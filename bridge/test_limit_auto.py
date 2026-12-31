"""Checks for the AUTOMATIC continue of limit_retry.py (auto_tick, switch On/Off). Usage: python test_limit_auto.py [tempdir]   (tempdir, else env LR_TEST_TMP, else the system temp dir)
Fixture journals + an injected clock and send function: no real session, no bridge, no console. Record shapes as in test_limit_retry.py.

Test design (named methods):
  A  state-transition testing (Chow 1978; ISTQB) of one stop record with an injectable clock: before reset -> nothing; reset+margin -> exactly one send;
     later ticks -> no resend (once per stop record); a NEW stop record -> a new send.
  B  boundary value analysis (Myers; Jorgensen) on the three time constants, each at -1 / 0 / +1 s: AUTO_MARGIN_S (reset + margin), AUTO_MAX_LATE_S (too old),
     AUTO_RETRY_GAP_S (spacing of failed attempts).
  C  retry-limit test (retry rule: at most 3 failures, then stop): 3 failed sends -> given up, no 4th attempt; a memory refusal is a gate, not a failure;
     AUTO_MAX_SENDS per day stops a loop of "continued -> stopped again".
  D  negative / equivalence classes: switch Off; credits error; no reset time; session resumed by someone else; button batch running (409); bad switch input.
  F  default of the switch from env BRIDGE_LIMIT_AUTO_CONTINUE (equivalence classes of the value, positive/negative control; default On,
     0/false/no/off -> Off); a stored value wins.
  G  positive / negative controls of the paid-account rule: a session pinned to a paid API account is never continued automatically (the subscription
     session in the same tick is); the same session after it is no longer on a paid account is; a failing check fails closed (nothing sent).
  E  persistence round trip: the switch, the sent marks and the recent list survive a "restart" (configure again on the same file); corrupt file -> default On
     (env BRIDGE_LIMIT_AUTO_CONTINUE unset); negative control: the env var set to 0 -> default Off; the switch stored in the file wins over the env default.
"""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import limit_retry as lr  # noqa: E402

ENV = "BRIDGE_LIMIT_AUTO_CONTINUE"
os.environ.pop(ENV, None)           # the default is On (as the owner's setup); the tests below call auto_set(True/False) explicitly

fails = []


def check(name, cond, info=""):
    print(("ok   " if cond else "FAIL ") + name + ((" :: " + str(info)[:300]) if (info and not cond) else ""))
    if not cond:
        fails.append(name)


_BASE = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("LR_TEST_TMP")
if _BASE:
    os.makedirs(_BASE, exist_ok=True)
TMP = tempfile.mkdtemp(prefix="limit_auto_test_", dir=_BASE or None)
NOW = 1_794_300_000.0
CLOCK = [NOW]
N = [0]
sessions, paths, sent, pauses = {}, {}, [], []
AUTO = os.path.join(TMP, "auto.json")


def rec(t, content, **kw):
    N[0] += 1
    base = {"type": t, "uuid": "u%05d" % N[0], "isSidechain": False, "timestamp": "2026-11-10T05:%02d:%02d.000Z" % ((N[0] // 60) % 60, N[0] % 60),
            "message": {"role": t, "content": content}}
    base.update(kw)
    return base


def limit_rec(resets_at, **kw):
    r = rec("assistant", [{"type": "text", "text": "You've hit your 5-hour limit \u00b7 resets 1pm (Europe/Berlin)"}], isApiErrorMessage=True, error="rate_limit", apiError="usage_limit_reached",
            apiErrorStatus=429, quotaLimits={"status": "rejected", "resetsAt": resets_at, "rateLimitType": "five_hour"}, **kw)
    r["message"]["model"] = "<synthetic>"
    return r


def credits_rec():
    return rec("assistant", [{"type": "text", "text": "You're out of usage credits."}], isApiErrorMessage=True, error="rate_limit", apiError="model_requires_usage_credits", apiErrorCode="credits_required")


def write(path, recs):
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("".join(json.dumps(r) + "\n" for r in recs))


base = [rec("user", "work"), rec("assistant", [{"type": "text", "text": "ok"}])]


def add_session(lid, resets_at=NOW + 3600, extra=None, title=None):
    cli = "%08d-0000-4000-8000-000000000000" % int(lid[1:])
    p = os.path.join(TMP, "j_%s.jsonl" % lid)
    write(p, base + (extra if extra is not None else [limit_rec(int(resets_at))]))
    sessions["local_" + cli] = {"local_id": "local_" + cli, "cli_id": cli, "title": title or ("title " + lid), "cwd": "/work/x", "archived": False}
    paths[cli] = p
    os.utime(p, (CLOCK[0] - 60, CLOCK[0] - 60))
    return "local_" + cli


def restop(lid, resets_at):
    """the session continued, got stopped again: a newer limit record at the end of the journal (a new stop record)"""
    p = paths[sessions[lid]["cli_id"]]
    with open(p, "a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(rec("user", "continue")) + "\n" + json.dumps(limit_rec(int(resets_at), timestamp="2026-11-11T%02d:00:00.000Z" % (N[0] % 24))) + "\n")


BUSY = []             # scripted answers of the injected "is a turn running"; empty -> idle
ANSWERS = []          # scripted (code, obj) answers; empty -> 200 sent


def send(lid, txt, cid):
    sent.append((lid, txt, cid))
    return ANSWERS.pop(0) if ANSWERS else (200, {"route": "console"})


def setup(file=AUTO, fresh_file=True, on=True):
    if fresh_file and file and os.path.exists(file):
        os.remove(file)
    sessions.clear()
    del sent[:], pauses[:], ANSWERS[:], BUSY[:]
    CLOCK[0] = NOW
    lr.configure(all_sessions=lambda: sessions, history_path=lambda cli: paths.get(cli), account_of=lambda s: "acc1", valid_id=lambda x: isinstance(x, str) and x.startswith("local_"),
                 now=lambda: CLOCK[0], sleep=lambda s: pauses.append(s), send=send, auto_file=file,
                 busy=lambda lid, s: BUSY.pop(0) if BUSY else False)


def tick(at):
    CLOCK[0] = at
    return lr.auto_tick()


R = NOW + 3600                     # a reset moment used by most cases
M, LATE, GAP = lr.AUTO_MARGIN_S, lr.AUTO_MAX_LATE_S, lr.AUTO_RETRY_GAP_S

# ---------------------------------------------------------------- A: one stop record
setup()
a = add_session("s1", R)
tick(NOW)
check("A1 before the reset: nothing is sent", sent == [])
tick(R - 1)
check("A2 one second before the reset: nothing", sent == [])
tick(R)
check("A3 at the reset moment (inside the margin): nothing", sent == [])
done = tick(R + M)
check("A4 reset + margin: exactly one send, the default text, to that session", len(sent) == 1 and sent[0][0] == a and sent[0][1] == lr.DEFAULT_TEXT and [d["local_id"] for d in done] == [a], (sent, done))
tick(R + M + 60)
tick(R + M + 120)
tick(R + 3600)
check("A5 later ticks (the session is still listed: the fake send wrote nothing): no resend for the same stop record", len(sent) == 1, sent)
st = lr.auto_get()
check("A6 the continue is recorded for the toast (id, title, ts)", len(st["recent"]) == 1 and st["recent"][0]["local_id"] == a and st["recent"][0]["title"] == "title s1" and st["recent"][0]["ts"] == int(R + M), st)
restop(a, R + 7200)
tick(R + 7200 + M)
check("A7 stopped AGAIN (a new stop record) and reset again: one more send", len(sent) == 2, sent)

# ---------------------------------------------------------------- B: boundaries
setup()
a = add_session("s2", R)
tick(R + M - 1)
check("B1 margin - 1 s: nothing", sent == [])
tick(R + M)
check("B2 margin + 0 s: sent", len(sent) == 1)
setup()
a = add_session("s3", R)
tick(R + LATE)
check("B3 reset passed exactly AUTO_MAX_LATE_S ago: still sent (limit is inclusive)", len(sent) == 1, sent)
setup()
a = add_session("s4", R)
tick(R + LATE + 1)
check("B4 reset passed AUTO_MAX_LATE_S + 1 s ago: not sent (a session the user left alone; the manual button still offers it)", sent == [] and len(lr.listing()["items"]) == 1, sent)
setup()
a = add_session("s5", R)
ANSWERS[:] = [(500, {"error": "boom"})]
tick(R + M)
tick(R + M + GAP - 1)
check("B5 a failed send is not repeated before AUTO_RETRY_GAP_S (gap - 1 s)", len(sent) == 1, sent)
tick(R + M + GAP)
check("B6 ... and is repeated at the gap (the second attempt)", len(sent) == 2, sent)

# ---------------------------------------------------------------- C: retry limits
setup()
a = add_session("s6", R)
ANSWERS[:] = [(500, {"error": "boom"})] * 5
t = R + M
for i in range(6):
    tick(t)
    t += GAP
check("C1 three failures in total: exactly 3 attempts, then given up (retry rule)", len(sent) == 3, len(sent))
tick(t + 3600)
check("C2 given up: no 4th attempt later for the same stop record", len(sent) == 3)
check("C3 state says gave_up with 3 fails", lr.auto_get() is not None and json.load(open(AUTO, encoding="utf-8"))["sessions"][a]["state"] == "gave_up" and json.load(open(AUTO, encoding="utf-8"))["sessions"][a]["fails"] == 3)
setup()
a = add_session("s7", R)
ANSWERS[:] = [(409, {"error": "session is archived"})] * 3
t = R + M
for i in range(4):
    tick(t)
    t += GAP
check("C4 a 4xx refusal counts like a failure: 3 attempts and stop", len(sent) == 3, len(sent))
setup()
a = add_session("s8", R)
ANSWERS[:] = [(503, {"error": "the computer is almost out of memory (free commit 900 MB, limit 2048 MB)"})] * 6
t = R + M
for i in range(6):
    tick(t)
    t += 60
check("C5 memory refusal is a gate, not a failure: tried at every tick, never given up", len(sent) == 6, len(sent))
ANSWERS[:] = []
tick(t)
check("C6 memory is free again: the next tick sends, state sent", len(sent) == 7 and json.load(open(AUTO, encoding="utf-8"))["sessions"][a]["state"] == "sent", len(sent))
setup()
a = add_session("s9", R)
t = R + M
for i in range(lr.AUTO_MAX_SENDS):
    tick(t)
    restop(a, t + 600)
    t += 600 + M
n_before = len(sent)
tick(t)
check("C7 a loop 'continued -> stopped again' is cut after AUTO_MAX_SENDS (%d) automatic continues within a day" % lr.AUTO_MAX_SENDS, n_before == lr.AUTO_MAX_SENDS and len(sent) == n_before, (n_before, len(sent)))
check("C8 ... and the session is marked gave_up", json.load(open(AUTO, encoding="utf-8"))["sessions"][a]["state"] == "gave_up")

# ---------------------------------------------------------------- D: negatives
setup()
a = add_session("s10", R)
code, out = lr.auto_set(False)
tick(R + M + 10)
check("D1 switch Off: nothing is sent, however late", code == 200 and out["enabled"] is False and sent == [], sent)
lr.auto_set(True)
tick(R + M + 20)
check("D2 switch On again: the waiting session is continued", len(sent) == 1, sent)
setup()
add_session("s11", extra=[credits_rec()])
tick(NOW + 99999)
check("D3 credits error (rate_limit but needs credits): not listed, nothing sent", sent == [])
setup()
add_session("s12", extra=[limit_rec(None)])
tick(NOW + 99999)
check("D4 no reset time in the record: nothing (the manual button covers it)", sent == [])
setup()
a = add_session("s13", R)
p = paths[sessions[a]["cli_id"]]
with open(p, "a", encoding="utf-8", newline="\n") as f:
    f.write(json.dumps(rec("assistant", [{"type": "text", "text": "back"}])) + "\n")
tick(R + M)
check("D5 someone already resumed the session (the model answered): nothing", sent == [])
setup()
a = add_session("s14", R)
import threading  # noqa: E402
gate, started = threading.Event(), threading.Event()


def slow(lid, txt, cid):
    started.set()
    gate.wait(5)
    return 200, {}


lr.configure(all_sessions=lambda: sessions, history_path=lambda cli: paths.get(cli), account_of=lambda s: "acc1", valid_id=lambda x: x.startswith("local_"), now=lambda: CLOCK[0],
             sleep=lambda s: None, send=slow, auto_file=AUTO)
th = threading.Thread(target=lambda: lr.send_batch([a], None))
th.start()
started.wait(5)
CLOCK[0] = R + M
out = lr.auto_tick()
gate.set()
th.join(10)
check("D6 the button's batch is running (409): the tick sends nothing and marks nothing", out == [] and "s14" not in json.dumps(json.load(open(AUTO, encoding="utf-8"))["sessions"]) if os.path.exists(AUTO) else out == [])
check("D7 bad switch input -> 400, state unchanged", lr.auto_set("yes")[0] == 400 and lr.auto_set(None)[0] == 400 and lr.auto_get()["enabled"] is True)
setup()
a1, a2 = add_session("s15", R), add_session("s16", R + 5)
tick(R + 5 + M)
check("D8 two due sessions in one tick: both sent (newest stop first, as the list is ordered), one pause between", sorted(s[0] for s in sent) == sorted([a1, a2]) and len(set(s[2] for s in sent)) == 2 and len(pauses) == 1 and pauses[0] == lr.PAUSE_S, (sent, pauses))
setup()
a = add_session("s17", R)


def crash(lid, txt, cid):
    raise RuntimeError("boom")


lr.configure(all_sessions=lambda: sessions, history_path=lambda cli: paths.get(cli), account_of=lambda s: "acc1", valid_id=lambda x: x.startswith("local_"), now=lambda: CLOCK[0],
             sleep=lambda s: None, send=crash, auto_file=None)
lr.auto_set(True)
CLOCK[0] = R + M
try:
    out = lr.auto_tick()
    ok = out == []
except Exception as e:
    ok = False
check("D10 send raises: auto_tick does not raise", ok)

# a tick that is busy sending must not block the page (switch / list use only short locks)
setup()
a = add_session("s20", R)
gate2, started2 = threading.Event(), threading.Event()


def slow2(lid, txt, cid):
    started2.set()
    gate2.wait(10)
    return 200, {}


lr.configure(all_sessions=lambda: sessions, history_path=lambda cli: paths.get(cli), account_of=lambda s: "acc1", valid_id=lambda x: x.startswith("local_"), now=lambda: CLOCK[0],
             sleep=lambda s: None, send=slow2, auto_file=AUTO)
CLOCK[0] = R + M
th2 = threading.Thread(target=lr.auto_tick)
th2.start()
started2.wait(5)
res2 = {}
th3 = threading.Thread(target=lambda: res2.update(g=lr.auto_get(), s=lr.auto_set(True)))
th3.start()
th3.join(3)
check("D11 the page's auto_get/auto_set are answered while a tick is busy sending (no long lock)", not th3.is_alive() and res2.get("s", (0,))[0] == 200, res2)
second = lr.auto_tick()
check("D12 a second tick while one runs returns at once and sends nothing", second == [])
gate2.set()
th2.join(10)
# the switch turned Off between two sends of one tick stops the rest
setup()
b1, b2 = add_session("s21", R), add_session("s22", R + 5)


def send_then_off(lid, txt, cid):
    sent.append((lid, txt, cid))
    lr.auto_set(False)
    return 200, {}


lr.configure(all_sessions=lambda: sessions, history_path=lambda cli: paths.get(cli), account_of=lambda s: "acc1", valid_id=lambda x: x.startswith("local_"), now=lambda: CLOCK[0],
             sleep=lambda s: None, send=send_then_off, auto_file=AUTO)
CLOCK[0] = R + 5 + M
lr.auto_tick()
check("D13 the switch turned Off during a tick: the remaining due session is not sent", len(sent) == 1, sent)

# ---------------------------------------------------------------- F: messages after the stop, running turns (decision table: unanswered message x turn running x already sent)
def say(lid, r):
    with open(paths[sessions[lid]["cli_id"]], "a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(r) + "\n")


setup()
a = add_session("s30", R)
say(a, rec("user", "a message from another session"))
tick(R + M)
check("F1 an unanswered message after the stop, nothing running: still continued", [x[0] for x in sent] == [a], sent)
say(a, rec("user", "one more message"))
tick(R + M + GAP)
check("F2 ... and a later message does not cause a second send for the same stop record", len(sent) == 1, sent)
setup()
a = add_session("s31", R)
BUSY[:] = [True]
tick(R + M)
check("F3 a turn is running: nothing is sent", sent == [])
tick(R + M + 60)
check("F4 ... and the turn ended without an answer: the next tick sends (the busy tick marked nothing)", len(sent) == 1, sent)
setup()
a = add_session("s32", R)
BUSY[:] = [False, True]              # idle at the tick's list, running at the re-check of the send
tick(R + M)
check("F5 a turn started between the list and the send: nothing is sent", sent == [])
tick(R + M + 60)
check("F6 ... and the stop record is not marked as done: sent at the next idle tick", len(sent) == 1, sent)

# ---------------------------------------------------------------- E: persistence
setup()
a = add_session("s18", R)
tick(R + M)
lr.auto_set(False)
sent_n = len(sent)
lr.configure(all_sessions=lambda: sessions, history_path=lambda cli: paths.get(cli), account_of=lambda s: "acc1", valid_id=lambda x: x.startswith("local_"), now=lambda: CLOCK[0],
             sleep=lambda s: None, send=send, auto_file=AUTO)                          # "restart" of the bridge
check("E1 the switch (Off) survives a restart", lr.auto_get()["enabled"] is False)
check("E2 the recent list survives a restart", [r["local_id"] for r in lr.auto_get()["recent"]] == [a])
lr.auto_set(True)
tick(R + 3 * M)
check("E3 after the restart the same stop record is NOT sent again", len(sent) == sent_n, (sent_n, len(sent)))
setup(fresh_file=True, on=False)
check("E4 no state file, env unset: default On", lr.auto_get()["enabled"] is True and lr.auto_get()["recent"] == [])
open(AUTO, "w", encoding="utf-8").write("{broken")
lr.configure(all_sessions=lambda: sessions, history_path=lambda cli: paths.get(cli), account_of=lambda s: "acc1", valid_id=lambda x: x.startswith("local_"), now=lambda: CLOCK[0],
             sleep=lambda s: None, send=send, auto_file=AUTO)
check("E5 corrupt state file, env unset: default On, no exception", lr.auto_get()["enabled"] is True)
open(AUTO, "w", encoding="utf-8").write(json.dumps({"enabled": "maybe", "sessions": {"x": 5, "local_y": {"key": "1:2", "state": "sent"}}, "recent": [1, {"local_id": "z"}, {"local_id": "z2", "title": "T", "ts": 5}]}))
lr.configure(all_sessions=lambda: sessions, history_path=lambda cli: paths.get(cli), account_of=lambda s: "acc1", valid_id=lambda x: x.startswith("local_"), now=lambda: CLOCK[0],
             sleep=lambda s: None, send=send, auto_file=AUTO)
check("E6 wrong shapes inside the file: bad entries dropped, default On kept", lr.auto_get()["enabled"] is True and lr.auto_get()["recent"] == [{"local_id": "z2", "title": "T", "ts": 5}], lr.auto_get())
open(AUTO, "w", encoding="utf-8").write(json.dumps({"enabled": True, "sessions": {"local_a": {"key": "1:2", "t": "oops"}, "local_b": {"key": "1:2", "t": 5, "sends": [1, "x"]}, "local_c": {"key": "1:2", "t": 5, "state": "sent"}}}))
lr.configure(all_sessions=lambda: sessions, history_path=lambda cli: paths.get(cli), account_of=lambda s: "acc1", valid_id=lambda x: x.startswith("local_"), now=lambda: CLOCK[0],
             sleep=lambda s: None, send=send, auto_file=AUTO)
lr.auto_set(False)
check("E6b sessions with a text time / bad sends list are dropped on load; saving (sort by time) does not crash", sorted(json.load(open(AUTO, encoding="utf-8"))["sessions"]) == ["local_c"])
setup()
add_session("s19", R)
pl = lr.page_listing()
check("E7 page_listing = the list + the auto block", len(pl["items"]) == 1 and pl["auto"]["enabled"] is True and "recent" in pl["auto"], pl)

# ---------------------------------------------------------------- F: default of the switch (env BRIDGE_LIMIT_AUTO_CONTINUE); basis: the documented contract (default On as
# in the owner's setup; env 0/false/no/off -> Off; any other value, empty included, keeps the default)
for val, want in (("1", True), ("true", True), ("YES", True), ("On", True), ("0", False), ("", True), ("no", False), ("maybe", True), ("OFF", False), (" False ", False)):
    os.environ[ENV] = val
    setup(fresh_file=True, on=False)
    check("F1 env %r, no state file -> default %s" % (val, "On" if want else "Off"), lr.auto_get()["enabled"] is want, lr.auto_get())
os.environ[ENV] = "1"
open(AUTO, "w", encoding="utf-8").write("{broken")
setup(fresh_file=False, on=False)
check("F2 positive control: env=1 and a corrupt file -> the switch defaults On", lr.auto_get()["enabled"] is True)
open(AUTO, "w", encoding="utf-8").write(json.dumps({"enabled": False, "sessions": {}, "recent": []}))
setup(fresh_file=False, on=False)
check("F3 env=1 but the file stores Off -> the stored value wins", lr.auto_get()["enabled"] is False)
os.environ.pop(ENV, None)
open(AUTO, "w", encoding="utf-8").write(json.dumps({"enabled": True, "sessions": {}, "recent": []}))
setup(fresh_file=False, on=False)
check("F4 env unset but the file stores On -> the stored value wins", lr.auto_get()["enabled"] is True)
open(AUTO, "w", encoding="utf-8").write(json.dumps({"enabled": False, "sessions": {}, "recent": []}))
setup(fresh_file=False, on=False)
check("F4b env unset (default On) but the file stores Off -> the stored value wins", lr.auto_get()["enabled"] is False)
os.environ[ENV] = "0"
open(AUTO, "w", encoding="utf-8").write("{broken")
setup(fresh_file=False, on=False)
check("F2b negative control: env=0 and a corrupt file -> the switch defaults Off", lr.auto_get()["enabled"] is False)
setup(fresh_file=True, on=False)
a = add_session("s30", R)
tick(R + M + 10)
check("F5 default Off (env=0): auto_tick sends nothing", sent == [], sent)
lr.auto_set(True)
tick(R + M + 20)
check("F6 ... until auto_set(True): then the stopped session is continued", len(sent) == 1, sent)
os.environ[ENV] = "1"
setup(fresh_file=True, on=False)
a = add_session("s31", R)
tick(R + M + 10)
check("F7 positive control: env=1 and a fresh file: auto_tick continues without auto_set", len(sent) == 1, sent)
os.environ.pop(ENV, None)
setup(fresh_file=True, on=False)
a = add_session("s32", R)
tick(R + M + 10)
check("F8 default (env unset) and a fresh file: auto_tick continues without auto_set", len(sent) == 1, sent)

# ---------------------------------------------------------------- G: paid API accounts are never continued automatically (positive / negative controls)
setup()
paid = add_session("s40", R)
free = add_session("s41", R)
sessions[paid]["_acct"] = "paid1"
PAID = {"paid1"}
lr.configure(account_of=lambda s: s.get("_acct", "acc1"), is_paid=lambda a: a in PAID)
done = tick(R + M)
check("G1 negative control: a session on a paid API account is NOT continued; positive control: the subscription one in the same tick is",
      [x[0] for x in sent] == [free] and [d["local_id"] for d in done] == [free], (sent, done))
tick(R + M + GAP + 1)
check("G2 later ticks do not continue the paid session either", [x[0] for x in sent] == [free], sent)
items = {r["local_id"]: r for r in lr.listing()["items"]}
check("G3 the paid session is still listed for the manual button (with its account)", items.get(paid, {}).get("account") == "paid1", items.get(paid))
PAID.clear()
restop(paid, R + 7200)
tick(R + 7200 + M)
check("G4 the same session after its account stopped being paid (moved to a subscription profile): continued", paid in [x[0] for x in sent], sent)
setup()
c = add_session("s42", R)


def broken(a):
    raise RuntimeError("check failed")


lr.configure(is_paid=broken)
tick(R + M)
check("G5 fail closed: when the paid-account check itself fails, nothing is continued", sent == [], sent)
lr.configure(is_paid=None, account_of=lambda s: "acc1")

print("\n%d failed" % len(fails) if fails else "\nOK")
sys.exit(1 if fails else 0)
