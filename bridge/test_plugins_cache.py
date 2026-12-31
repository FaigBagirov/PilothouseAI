"""R3 (second security review): GET /plugins/available starts a `claude plugin list` process; repeated GETs (e.g. from a diagram that makes the browser request it
in a loop) must not start one process each.  Method: boundary values of the 60 s cache window (just inside / just outside), negative control (a failure is not
cached, a different profile does not share the answer, an install clears it).  Synthetic data; the claude run is replaced, no real claude.
Usage: python bridge/test_plugins_cache.py"""
import json
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import extras as X  # noqa: E402

FAILS, CALLS, RC = [], [], [0]


def check(cond, what):
    print(("ok:   " if cond else "FAIL: ") + what)
    if not cond:
        FAILS.append(what)


OUT = json.dumps({"installed": [{"id": "a@m"}], "available": [{"pluginId": "a@m", "name": "a"}, {"pluginId": "b@m", "name": "b", "installCount": 5}]})


def fake_run(exe, args, env, timeout=60):
    CALLS.append(list(args))
    return RC[0], OUT if RC[0] == 0 else "", "boom" if RC[0] else ""


X.run = fake_run
clock = [1000.0]
X.time = type("T", (), {"monotonic": staticmethod(lambda: clock[0])})
cfg = {"CLAUDE_CONFIG_DIR": "p1"}
E = X.Extras("claude", lambda: cfg)
code, obj = E.plugins_available("")
check(code == 200 and [r["id"] for r in obj["available"]] == ["b@m"] and len(CALLS) == 1, "first call runs one process and filters installed plugins")
for _ in range(20):
    E.plugins_available("b")
check(len(CALLS) == 1, "20 more calls inside the window start no process (%d total)" % len(CALLS))
code, obj = E.plugins_available("zzz")
check(code == 200 and obj["total"] == 0 and len(CALLS) == 1, "a different search text is answered from the same cached list")
clock[0] += 59.0
E.plugins_available("")
check(len(CALLS) == 1, "59 s later: still cached")
clock[0] += 2.0
E.plugins_available("")
check(len(CALLS) == 2, "61 s later: a new process")
cfg["CLAUDE_CONFIG_DIR"] = "p2"
E.plugins_available("")
check(len(CALLS) == 3, "another profile does not get the answer of the first one")
E._avail = None; RC[0] = 1; n = len(CALLS)
code, obj = E.plugins_available("")
code2, _ = E.plugins_available("")
check(code == 502 and code2 == 502 and len(CALLS) == n + 2, "negative control: a failed run is not cached")
RC[0] = 0
E.plugins_available(""); n = len(CALLS)
E.plugin_action("marketplace_update", {"name": "m"}); n += 1
E.plugins_available("")
check(len(CALLS) == n + 1, "an install / marketplace action clears the cache")
E._avail = None; n = len(CALLS)
ts = [threading.Thread(target=E.plugins_available, args=("",)) for _ in range(8)]
[t.start() for t in ts]; [t.join() for t in ts]
check(len(CALLS) == n + 1, "8 parallel first calls start one process, not 8 (%d)" % (len(CALLS) - n))
print("\n%d failure(s)" % len(FAILS))
sys.exit(1 if FAILS else 0)
