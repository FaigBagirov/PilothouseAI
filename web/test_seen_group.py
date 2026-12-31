"""Mark all read of a session group: POST /api/claude/bridge/seen_group and what /sessions says afterwards.

Method: decision table (kind of mark x request item), state transitions (stop -> cleared -> a new stop), negative controls (a session that is not
in the request; only claude_meta.json is written, so the retry list of the bridge cannot change), equivalence classes of a bad request.
The bridge is a stand-in (a dict).
Run: python web/test_seen_group.py [scratch dir]   (or pytest; needs fastapi and httpx)
"""
import copy
import json
import os
import sys
import time
from pathlib import Path

TESTDIR = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.join(__import__("tempfile").gettempdir(), "seengroup_test")
os.makedirs(TESTDIR, exist_ok=True)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from fastapi import FastAPI
from fastapi.testclient import TestClient

import claude_bridge as cb
import metafile

cb.META_FILE = Path(TESTDIR) / "claude_meta.json"
cb._meta_lock = metafile.locked(cb.META_FILE)
ROWS = []
CALLS = []


async def fake_forward(method, path, body=None):
    CALLS.append((method, path))
    return {"sessions": copy.deepcopy(ROWS), "groups": []}


cb._bridge_forward = fake_forward
cb._current_account_groups = lambda: None
app = FastAPI()
app.include_router(cb.router)
C = TestClient(app)


def sid(n):
    return "cli_%08d-0000-0000-0000-000000000000" % n


UNREAD, STOP, BOTH, APPROVAL, WORKING, WORKQ, OTHER = [sid(i) for i in range(1, 8)]


def setup():
    """Baseline in the past, so every turn_done below is newer than "seen"."""
    now = time.time()
    CALLS.clear()
    cb.META_FILE.write_text(json.dumps({"groups": [], "sessions": {}, "seen_baseline": now - 1000}), encoding="utf-8")

    def row(i, **kw):
        r = {"local_id": i, "cli_id": i[4:], "title": i[:12], "turn_aware": True, "turn_done": 0, "last_activity": now - 5, "limit_hit": None,
             "working": False, "work_since": None, "approvals_pending": 0}
        r.update(kw)
        return r
    stop = {"stop": "limit", "ts": now - 50, "text": "x", "resets": ""}
    ROWS[:] = [row(UNREAD, turn_done=now - 100), row(STOP, limit_hit=dict(stop)), row(BOTH, turn_done=now - 60, limit_hit=dict(stop)),
               row(APPROVAL, turn_done=now - 60, limit_hit=dict(stop), approvals_pending=1),
               row(WORKING, turn_done=now - 100, working=True, work_since=now - 30), row(WORKQ, working=True, work_since=now - 30),
               row(OTHER, turn_done=now - 100, limit_hit=dict(stop))]
    return now


def rows():
    return {s["local_id"]: s for s in C.get("/api/claude/bridge/sessions").json()["sessions"]}


def item(r):
    """What the page sends for one row (the same rule as groupReadItems() in claude_live.html)."""
    it = {"id": r["local_id"]}
    if r.get("unread"):
        it["seen"] = True
        if r.get("working") and not r.get("work_quiet") and r.get("work_since"):
            it["upto"] = min(r["turn_done"], r["work_since"] - 0.001)
    if r.get("limit_hit") and not r.get("limit_seen"):
        it["stop_ts"] = r["limit_hit"]["ts"]
    return it


def post(items):
    return C.post("/api/claude/bridge/seen_group", json={"items": items})


def test_marks_of_the_requested_sessions_are_cleared_in_one_write():
    setup()
    before = rows()
    assert before[UNREAD]["unread"] and before[BOTH]["unread"] and before[WORKING]["unread"]
    assert not before[STOP].get("limit_seen") and not before[BOTH].get("limit_seen")
    saves = []
    real = cb._meta_save
    cb._meta_save = lambda d: (saves.append(1), real(d))[1]
    try:
        r = post([item(before[i]) for i in (UNREAD, STOP, BOTH, APPROVAL, WORKING)])
    finally:
        cb._meta_save = real
    assert r.status_code == 200 and r.json()["ok"] is True, r.text
    assert len(saves) == 1, "one atomic write for the whole group, got %d" % len(saves)
    after = rows()
    for i in (UNREAD, BOTH, APPROVAL):
        assert after[i]["unread"] is False, i
    assert after[WORKING]["unread"] is True        # seen only up to the start of the running turn: its new output is still unseen
    for i in (STOP, BOTH, APPROVAL):
        assert after[i]["limit_seen"] is True, i
    assert after[STOP]["limit_hit"]["ts"] == before[STOP]["limit_hit"]["ts"]      # only the look: the stop itself stays for the retry list
    assert after[APPROVAL]["approvals_pending"] == 1                               # the permission request is not touched
    assert after[OTHER]["unread"] is True and not after[OTHER].get("limit_seen")   # negative control


def test_time_values_are_validated():
    """Review L5: NaN / infinite / negative upto or stop_ts -> 400 and nothing written; a far-future stop_ts is clamped to now (the stopped mark is never hidden for ever)."""
    setup()
    before = cb.META_FILE.read_text(encoding="utf-8")
    for bad in ('NaN', 'Infinity', '-Infinity', '-5'):
        for field in ("upto", "stop_ts"):
            r = C.post("/api/claude/bridge/seen_group", content='{"items": [{"id": "%s", "seen": true, "%s": %s}]}' % (UNREAD, field, bad), headers={"Content-Type": "application/json"})
            assert r.status_code in (400, 422), (field, bad, r.status_code, r.text)
    assert cb.META_FILE.read_text(encoding="utf-8") == before, "a refused request must not write"
    now = time.time()
    assert post([{"id": STOP, "stop_ts": 9.9e12}]).status_code == 200            # far future: accepted but clamped
    stored = json.loads(cb.META_FILE.read_text(encoding="utf-8"))["stop_seen"][STOP]
    assert now - 5 <= stored <= time.time() + 1, stored
    assert post([{"id": UNREAD, "seen": True, "upto": None, "stop_ts": None}]).status_code == 200      # null = not given (positive control)


def test_the_blue_working_mark_stays():
    setup()
    before = rows()
    post([item(before[WORKING]), {"id": WORKQ, "stop_ts": 1.0}])
    after = rows()
    assert after[WORKING]["work_quiet"] is False, "clearing the grey mark under the blue one must not quiet the blue one"
    assert after[WORKQ]["work_quiet"] is False, "an item without seen must not mark the session seen"


def test_nothing_but_seen_and_stop_seen_is_written():
    setup()
    d0 = json.loads(cb.META_FILE.read_text(encoding="utf-8"))
    post([item(r) for r in rows().values()])
    d1 = json.loads(cb.META_FILE.read_text(encoding="utf-8"))
    assert {k for k in set(d0) | set(d1) if d0.get(k) != d1.get(k)} <= {"seen", "stop_seen"}, d1
    assert [c for c in CALLS if c[0] != "GET"] == [], "the bridge must not be told anything"


def test_a_new_stop_brings_the_ring_back_and_a_new_answer_the_grey_mark():
    now = setup()
    post([item(r) for r in rows().values()])
    ROWS[1]["limit_hit"]["ts"] = now - 1
    ROWS[0]["last_activity"] = time.time() + 1
    after = rows()
    assert not after[STOP].get("limit_seen")
    assert after[UNREAD]["unread"] is True
    assert after[BOTH]["limit_seen"] is True


def test_an_older_stop_time_does_not_take_back_a_clearing():
    now = setup()
    post([{"id": STOP, "stop_ts": now - 50}])
    post([{"id": STOP, "stop_ts": now - 500}])
    assert rows()[STOP]["limit_seen"] is True


def test_bad_requests_write_nothing():
    setup()
    raw = cb.META_FILE.read_text(encoding="utf-8")
    assert post([{"id": "x/../y", "seen": True}]).status_code == 400
    assert post([{"id": UNREAD, "seen": True}, {"id": "bad", "seen": True}]).status_code == 400
    assert post([{"id": UNREAD, "seen": True}] * 2001).status_code == 400
    assert C.post("/api/claude/bridge/seen_group", json={}).status_code == 422
    assert C.post("/api/claude/bridge/seen_group", json={"items": []}, headers={"origin": "http://evil.example"}).status_code == 403
    assert cb.META_FILE.read_text(encoding="utf-8") == raw


if __name__ == "__main__":
    bad = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print("PASS", name)
            except Exception as e:  # noqa: BLE001
                bad += 1
                print("FAIL", name, type(e).__name__, str(e)[:300])
    print("failed:", bad)
    sys.exit(1 if bad else 0)
