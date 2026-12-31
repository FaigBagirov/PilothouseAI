"""Tests of atomicio.py (atomic replace with a bounded retry on a Windows sharing violation).

Run: python bridge/test_atomicio.py <empty temp dir>   (everything is written inside that folder)

Methods:
  * fault injection with a fake os.replace and a fake clock: fails N times then succeeds (equivalence classes: 0, 1, many failures);
  * boundary-value analysis of the time bound: the last attempt that still fits in the budget succeeds, the attempt one past it is not made;
  * negative control: a non-transient error (FileNotFoundError) is NOT retried;
  * real Windows test: another handle opened with Python open() (no FILE_SHARE_DELETE on Windows) holds the destination, released inside the budget;
    plus a positive control that the same hold really breaks a plain os.replace (so the test is red without the retry);
  * concurrency: 8 threads write one file 40 times each, no error, file always whole JSON, no .tmp left.
Numeric limits: the budget under test is atomicio.RETRY_BUDGET (basis stated in atomicio.py); the hold time in the real test is 0.5 s,
chosen only to be shorter than that budget (a hold must end inside it to expect success); it is not a pass/fail threshold of the product.
"""
import json
import logging
import os
import sys
import shutil
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import atomicio  # noqa: E402

if len(sys.argv) < 2:
    sys.exit("usage: test_atomicio.py <temp dir>")
TMP = Path(sys.argv[1])
shutil.rmtree(TMP, ignore_errors=True)
TMP.mkdir(parents=True)
fails = []


def check(cond, what):
    print(("ok: " if cond else "FAIL: ") + what)
    if not cond:
        fails.append(what)


class Records(logging.Handler):
    def __init__(self):
        super().__init__(logging.WARNING)
        self.msgs = []

    def emit(self, r):
        self.msgs.append(r.getMessage())


rec = Records()
atomicio.log.addHandler(rec)
atomicio.log.propagate = False


class Clock:
    """Fake time: sleep() advances it, so the bound is tested without waiting."""
    def __init__(self):
        self.t = 0.0

    def now(self):
        return self.t

    def sleep(self, s):
        self.t += s


def flaky(n, exc=None):
    calls = []

    def rep(src, dst):
        calls.append(1)
        if len(calls) <= n:
            raise exc or PermissionError(13, "Access is denied")
        os.replace(src, dst)
    rep.calls = calls
    return rep


def mk(name, text="new"):
    d = TMP / name
    d.write_text("old", encoding="utf-8")
    t = TMP / (name + ".src")
    t.write_text(text, encoding="utf-8")
    return t, d


# --- fault injection
for n in (0, 1, 5):
    c = Clock()
    src, dst = mk("f%d" % n)
    rec.msgs.clear()
    used = atomicio.replace_file(src, dst, _replace=flaky(n), _sleep=c.sleep, _clock=c.now)
    check(used == n + 1 and dst.read_text() == "new", "fails %d times then succeeds: %d attempts, content replaced" % (n, used))
    check(len(rec.msgs) == (0 if n == 0 else n + 1), "WARNING log lines for %d failures: %d (each failure + the success)" % (n, len(rec.msgs)))
    check(n == 0 or all(str(dst) in m for m in rec.msgs), "every log line names the path")

# --- boundary of the time bound
c = Clock()
sched = []
d, t = atomicio.FIRST_DELAY, 0.0
while t + d <= atomicio.RETRY_BUDGET:      # the sleeps the function can still afford
    t += d
    sched.append(d)
    d = min(d * 2, atomicio.MAX_DELAY)
k = len(sched)                              # number of retries that fit => k+1 attempts allowed
src, dst = mk("b_ok")
used = atomicio.replace_file(src, dst, _replace=flaky(k), _sleep=c.sleep, _clock=c.now)
check(used == k + 1 and dst.read_text() == "new", "boundary: succeeds on the last allowed attempt (%d)" % used)
c = Clock()
rep = flaky(k + 1)
src, dst = mk("b_fail")
try:
    atomicio.replace_file(src, dst, _replace=rep, _sleep=c.sleep, _clock=c.now)
    check(False, "boundary: one failure more than allowed raises")
except atomicio.AtomicReplaceError as e:
    check(len(rep.calls) == k + 1, "boundary: exactly %d attempts, none past the bound" % (k + 1))
    check(c.t <= atomicio.RETRY_BUDGET + 1e-9, "total sleep %.3f s does not exceed the budget %.1f s" % (c.t, atomicio.RETRY_BUDGET))
    check(str(dst) in str(e) and "attempts" in str(e) and isinstance(e, PermissionError), "error is clear (path, attempts) and is a PermissionError")
    check(dst.read_text() == "old" and not src.exists(), "failed write leaves the old file whole and removes the temp file")
    check(any("could not replace" in m for m in rec.msgs), "final failure logged at WARNING")

# --- negative control: not transient
src, dst = mk("nf")
rep = flaky(1, FileNotFoundError(2, "gone"))
try:
    atomicio.replace_file(src, dst, _replace=rep, _sleep=Clock().sleep)
    check(False, "FileNotFoundError propagates")
except FileNotFoundError:
    check(len(rep.calls) == 1, "FileNotFoundError is raised at once, not retried")
src, dst = mk("w32")
e32 = OSError(32, "sharing violation")
e32.winerror = 32
used = atomicio.replace_file(src, dst, _replace=flaky(2, e32), _sleep=Clock().sleep)
check(used == 3, "plain OSError with winerror 32 is treated as transient")

# --- real Windows hold
if sys.platform == "win32":
    p = TMP / "real.json"
    p.write_text("{}", encoding="utf-8")
    holder = open(p, "rb")                          # Python open() on Windows: FILE_SHARE_READ|WRITE, not DELETE
    t0 = tmp0 = TMP / "ctl.tmp"
    tmp0.write_text("x", encoding="utf-8")
    try:
        os.replace(tmp0, p)
        check(False, "positive control: a plain os.replace over a held file fails")
    except PermissionError as e:
        check(True, "positive control: a plain os.replace over a held file fails (%s)" % e)
    tmp0.unlink()
    threading.Timer(0.5, holder.close).start()
    rec.msgs.clear()
    t0 = time.monotonic()
    atomicio.write_json(p, {"v": 1})
    el = time.monotonic() - t0
    check(json.loads(p.read_text()) == {"v": 1} and 0.4 <= el < atomicio.RETRY_BUDGET + 0.5,
          "real hold released after 0.5 s: write succeeded after %.2f s, %d log lines" % (el, len(rec.msgs)))
    holder = open(p, "rb")
    t0 = time.monotonic()
    try:
        atomicio.write_json(p, {"v": 2}, budget=0.3)
        check(False, "a hold that outlasts the budget raises")
    except atomicio.AtomicReplaceError:
        check(json.loads(p.read_text()) == {"v": 1}, "hold longer than the budget: clear error after %.2f s, old content intact" % (time.monotonic() - t0))
    holder.close()
    check(not list(TMP.glob("real.json.*.tmp")), "no temp file left after the failed write")
else:
    print("SKIPPED real Windows hold test - not Windows; to run it: run on Windows")

# --- concurrency
cj = TMP / "conc.json"
errs = []


def w(i):
    try:
        for j in range(40):
            atomicio.write_json(cj, {"w": i, "j": j, "pad": "x" * 500})
            json.loads(atomicio.read_text(cj))
    except Exception as e:      # noqa: BLE001  (collected and asserted below)
        errs.append(repr(e))


ths = [threading.Thread(target=w, args=(i,)) for i in range(8)]
[t.start() for t in ths]
[t.join() for t in ths]
check(not errs, "8 threads x 40 writes of one file: no error (%s)" % errs[:2])
check(not list(TMP.glob("conc.json.*.tmp")), "no temp file left")

# --- reader: retried while a writer holds the file exclusively (negative control: missing file is not retried)
try:
    atomicio.read_text(TMP / "nope.json")
    check(False, "read of a missing file raises")
except FileNotFoundError:
    check(True, "read of a missing file raises FileNotFoundError at once")
calls = []
real_open = open


def flaky_open(path, mode="r", *a, **k):
    calls.append(1)
    if len(calls) <= 2 and str(path).endswith("conc.json"):
        raise PermissionError(13, "Permission denied")
    return real_open(path, mode, *a, **k)


import builtins  # noqa: E402
builtins.open = flaky_open
try:
    txt = atomicio.read_text(cj)
finally:
    builtins.open = real_open
check(json.loads(txt)["pad"] == "x" * 500 and len(calls) == 3, "reader fails twice (PermissionError) then succeeds: whole content, 3 opens")

# --- the two copies are identical (the web server and the bridge each import their own)
web = HERE.parent / "web" / "atomicio.py"
check((HERE / "atomicio.py").read_bytes().replace(b"\r\n", b"\n") == web.read_bytes().replace(b"\r\n", b"\n"), "atomicio.py identical in bridge/ and web/")

print("OK" if not fails else "FAILED %d: %s" % (len(fails), fails))
sys.exit(1 if fails else 0)
