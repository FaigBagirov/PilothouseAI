"""Checks for limits.py (usage limit per account from rate_limit_event lines). Usage: python test_limits.py [tempdir]   (tempdir, else env LR_TEST_TMP, else the system temp dir)
Fixtures only: no bridge, no console. The event shape is copied from a real line (values changed).

Test design (named methods):
  A  equivalence partitioning of input lines (ISTQB / Myers): a good event | only one window | no unifiedWindows | other line types | a window with a bad field
     (negative / text / bool / NaN utilization) | broken JSON | non-string input   -> negative cases never raise and never store.
  B  boundary value analysis (Myers; Jorgensen) on the reset moment: resetsAt = now-1 / now / now+1 s (a window is "expired" only when resetsAt <= now);
     utilization 0 and 1 (the ends of the documented 0..1 range) are accepted.
  C  state-transition testing (ISTQB): per-account aggregation (two accounts do not mix; a later event replaces an earlier one; an event with one window keeps the
     other; an OLDER record (replay) never replaces a newer one).
  D  persistence round trip (write -> new Store(file) -> same snapshot) incl. a corrupt file (starts empty, no exception) and the write throttle (WRITE_EVERY_S).
"""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import limits as L  # noqa: E402

fails = []


def check(name, cond, info=""):
    print(("ok   " if cond else "FAIL ") + name + ((" :: " + str(info)[:300]) if (info and not cond) else ""))
    if not cond:
        fails.append(name)


_BASE = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("LR_TEST_TMP")
if _BASE:
    os.makedirs(_BASE, exist_ok=True)
TMP = tempfile.mkdtemp(prefix="limits_test_", dir=_BASE or None)
NOW = 1_794_480_000.0


def event(five=(0.41, None, "allowed"), week=(0.46, None, "allowed"), top=None):
    uw = {}
    if five is not None:
        uw["five_hour"] = {"utilization": five[0], "resetsAt": five[1] if five[1] is not None else int(NOW) + 7800, "status": five[2]}
    if week is not None:
        uw["seven_day"] = {"utilization": week[0], "resetsAt": week[1] if week[1] is not None else int(NOW) + 465600, "status": week[2]}
    o = {"type": "rate_limit_event", "rate_limit_info": {"status": "allowed", "resetsAt": int(NOW) + 7800, "rateLimitType": "five_hour", "overageStatus": "rejected",
                                                      "unifiedWindows": uw}, "session_id": "s1"}
    if top:
        o.update(top)
    return o


ACC = [{"name": "default", "api": False, "active": True}, {"name": "work", "api": False, "active": False}, {"name": "paid", "api": True, "active": False}]


def snap(st, acct, now=NOW):
    return [r for r in st.snapshot(ACC, now)["accounts"] if r["account"] == acct][0]


# ---------------------------------------------------------------- A: input classes
p = L.parse_event(event())
check("A1 good event: two windows", p and set(p["windows"]) == {"five_hour", "seven_day"} and p["windows"]["five_hour"]["utilization"] == 0.41 and p["status"] == "allowed", p)
check("A2 only one window present -> that one", set(L.parse_event(event(week=None))["windows"]) == {"five_hour"})
check("A3 no unifiedWindows -> None", L.parse_event({"type": "rate_limit_event", "rate_limit_info": {"status": "allowed"}}) is None)
check("A4 other line type -> None", L.parse_event({"type": "assistant", "rate_limit_info": event()["rate_limit_info"]}) is None)
check("A5 rate_limit_info not a dict -> None", L.parse_event({"type": "rate_limit_event", "rate_limit_info": "x"}) is None)
for label, bad in (("negative", -0.1), ("text", "0.4"), ("bool", True), ("NaN", float("nan")), ("None", None)):
    check("A6 utilization %s -> that window skipped, the other kept" % label, set(L.parse_event(event(five=(bad, None, "allowed")))["windows"]) == {"seven_day"})
check("A6b both windows bad -> None", L.parse_event(event(five=(-1, None, "allowed"), week=(-1, None, "allowed"))) is None)
check("A7 broken JSON line -> None, no exception", L.parse_line('{"type":"rate_limit_event","rate_limit_info":{') is None)
check("A8 non-string input -> None", L.parse_line(None) is None and L.parse_line(5) is None and L.parse_event(None) is None and L.parse_event([1]) is None)
check("A9 a line that merely mentions the word in text of another type -> None",
      L.parse_line(json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "rate_limit_event"}]}})) is None)
check("A10 raw line round trip", L.parse_line(json.dumps(event()))["windows"]["seven_day"]["utilization"] == 0.46)
w = L.parse_event(event(five=(0.2, "x", "allowed")))["windows"]["five_hour"]
check("A11 resetsAt of the wrong type -> resets_at None (window kept)", w["resets_at"] is None, w)
w = L.parse_event(event(five=(0.2, None, 7)))["windows"]["five_hour"]
check("A12 status of the wrong type -> empty status", w["status"] == "", w)

# ---------------------------------------------------------------- B: boundaries
for dt, want in ((-1, True), (0, True), (1, False)):
    st = L.Store(os.path.join(TMP, "b%d.json" % dt))
    st.record_event("default", event(five=(0.9, int(NOW) + dt, "allowed")), NOW - 5)
    r = snap(st, "default")["windows"]["five_hour"]
    check("B1 resetsAt = now%+d s -> expired=%s (expired when resetsAt <= now)" % (dt, want), r["expired"] is want, r)
    if want:
        check("B1b expired window shows 0%% and no status (rolled over)", r["utilization"] == 0.0 and r["status"] == "", r)
st = L.Store(os.path.join(TMP, "b_ends.json"))
st.record_event("default", event(five=(0.0, None, "allowed"), week=(1.0, None, "rejected")), NOW)
r = snap(st, "default")["windows"]
check("B2 utilization 0 and 1 accepted as given", r["five_hour"]["utilization"] == 0.0 and r["seven_day"]["utilization"] == 1.0 and r["seven_day"]["status"] == "rejected", r)

# ---------------------------------------------------------------- C: aggregation
st = L.Store(os.path.join(TMP, "c.json"))
check("C0 an account with no event: has_data false, no windows", snap(st, "work")["has_data"] is False and snap(st, "work")["windows"] == {})
st.record_event("default", event(five=(0.10, None, "allowed")), NOW - 100)
st.record_event("work", event(five=(0.80, None, "allowed")), NOW - 90)
check("C1 two accounts do not mix", snap(st, "default")["windows"]["five_hour"]["utilization"] == 0.10 and snap(st, "work")["windows"]["five_hour"]["utilization"] == 0.80)
check("C1b api account without data stays 'no data'", snap(st, "paid")["has_data"] is False and snap(st, "paid")["api"] is True)
st.record_event("default", event(five=(0.30, None, "allowed")), NOW - 50)
check("C2 a later event replaces the earlier one", snap(st, "default")["windows"]["five_hour"]["utilization"] == 0.30)
st.record_event("default", event(five=(0.05, None, "allowed")), NOW - 500)
check("C3 an OLDER record (replay) does not replace a newer one", snap(st, "default")["windows"]["five_hour"]["utilization"] == 0.30)
st.record_event("default", event(five=None, week=(0.60, None, "allowed")), NOW - 10)
s = snap(st, "default")
check("C4 an event with one window keeps the other (merge per window)", s["windows"]["five_hour"]["utilization"] == 0.30 and s["windows"]["seven_day"]["utilization"] == 0.60, s)
check("C5 as_of = the newest window time", s["as_of"] == int(NOW - 10), s["as_of"])
check("C6 bad event stores nothing, returns False", st.record_event("default", {"type": "rate_limit_event"}, NOW) is False and st.record_event("", event(), NOW) is False)
check("C7 unknown account name is kept but not listed in the snapshot", st.record_event("ghost", event(), NOW) and all(r["account"] != "ghost" for r in st.snapshot(ACC, NOW)["accounts"]))
check("C8 active flag comes from the caller", snap(st, "default")["active"] is True and snap(st, "work")["active"] is False)

# ---------------------------------------------------------------- D: persistence
path = os.path.join(TMP, "d.json")
st = L.Store(path)
st.record_event("default", event(five=(0.41, int(NOW) + 7800, "allowed"), week=(0.46, int(NOW) + 465600, "allowed")), NOW - 20)
st2 = L.Store(path)
check("D1 survives a restart: same snapshot", snap(st2, "default") == snap(st, "default") and snap(st2, "default")["windows"]["seven_day"]["utilization"] == 0.46)
check("D2 file is plain JSON with the account", "default" in json.load(open(path, encoding="utf-8"))["accounts"])
st.record_event("default", event(five=(0.41, int(NOW) + 7800, "allowed"), week=(0.46, int(NOW) + 465600, "allowed")), NOW - 10)
t_file = json.load(open(path, encoding="utf-8"))["accounts"]["default"]["five_hour"]["t"]
check("D3 throttle: unchanged values 10 s later are not written (< WRITE_EVERY_S)", t_file == NOW - 20, t_file)
st.record_event("default", event(five=(0.41, int(NOW) + 7800, "allowed"), week=(0.46, int(NOW) + 465600, "allowed")), NOW - 20 + L.WRITE_EVERY_S)
t_file = json.load(open(path, encoding="utf-8"))["accounts"]["default"]["five_hour"]["t"]
check("D4 unchanged values after WRITE_EVERY_S are written (as-of refreshed)", t_file == NOW - 20 + L.WRITE_EVERY_S, t_file)
st.record_event("default", event(five=(0.42, int(NOW) + 7800, "allowed")), NOW + 50)
check("D5 a changed value is written at once", json.load(open(path, encoding="utf-8"))["accounts"]["default"]["five_hour"]["u"] == 0.42)
bad = os.path.join(TMP, "d_bad.json")
open(bad, "w", encoding="utf-8").write("{not json")
st3 = L.Store(bad)
check("D6 corrupt state file: starts empty, no exception", snap(st3, "default")["has_data"] is False)
st3.record_event("default", event(), NOW)
check("D7 ... and the next event rewrites it", json.load(open(bad, encoding="utf-8"))["accounts"]["default"]["five_hour"]["u"] == 0.41)
wrong = os.path.join(TMP, "d_wrong.json")
open(wrong, "w", encoding="utf-8").write(json.dumps({"accounts": {"default": {"five_hour": {"u": "x", "t": 1}, "junk": {}}, "bad": 5}}))
check("D8 file of the wrong shape: bad entries dropped, no exception", L.Store(wrong).snapshot(ACC, NOW)["accounts"][0]["has_data"] is False)
open(wrong, "w", encoding="utf-8").write(json.dumps({"accounts": {"default": {"five_hour": {"u": 0.5, "t": 1, "r": "soon", "s": "allowed"}}}}))
check("D8b a stored window with a text reset time is dropped on load (snapshot cannot crash on it)", L.Store(wrong).snapshot(ACC, NOW)["accounts"][0]["has_data"] is False)
check("D9 missing file: empty", L.Store(os.path.join(TMP, "nope.json")).snapshot(ACC, NOW)["accounts"][0]["has_data"] is False)

print("RESULT: GREEN" if not fails else "RESULT: RED (%d failed): %s" % (len(fails), fails))
sys.exit(1 if fails else 0)
