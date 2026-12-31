"""Console.lock is re-entrant: a caller that holds it may ask for live_work(), which takes the same lock again.
Regression test (ISTQB Foundation 2.2.3, confirmation and regression testing) with the REAL Console and the REAL Manager.live_work; only the process
is a fake (empty pipes, never ends). With a plain Lock the thread waits for itself and every request that needs the console hangs.
The 10 s limit only separates "done" (a few ms) from "never".
Run: python bridge/test_console_lock.py"""
import io
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))
import console_path as CP  # noqa: E402

FAILS = []


def check(cond, what):
    print(("ok:   " if cond else "FAIL: ") + what)
    if not cond:
        FAILS.append(what)


class FakeProc:
    pid, returncode = 0, None

    def __init__(self):
        self.stdout, self.stderr, self.stdin = io.StringIO(), io.StringIO(), io.StringIO()

    def poll(self):
        return None

    def wait(self, timeout=None):
        threading.Event().wait()


def holder_asks_live_work(con):
    """True = the pass finished; None = it hung. The caller holds con.lock and asks live_work through the Manager method."""
    mgr = SimpleNamespace(consoles={"real": con}, history_state=lambda cli, x: {})
    done = []

    def run():
        with con.lock:
            done.append(CP.Manager.live_work(mgr, "real", con))
    th = threading.Thread(target=run, daemon=True)
    th.start()
    th.join(10)
    return done[0] if done else None


c = CP.Console(FakeProc(), "real", "c")
r = holder_asks_live_work(c)
check(r is not None and isinstance(r, list), "a caller holding Console.lock gets the live_work answer (no self-deadlock)")
c = CP.Console(FakeProc(), "real", "c")
c.approvals["r1"] = {"status": "pending"}
r = holder_asks_live_work(c)
check(r is not None and any("permission" in x for x in r), "same, with a pending permission request: it is reported")
c = CP.Console(FakeProc(), "real", "c")
c.lock = threading.Lock()                         # negative control: the old lock type must hang, otherwise this test proves nothing
check(holder_asks_live_work(c) is None, "negative control: with a plain Lock the same call hangs")
print("FAILS: %d" % len(FAILS))
sys.exit(1 if FAILS else 0)
