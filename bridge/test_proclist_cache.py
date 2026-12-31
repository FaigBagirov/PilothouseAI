"""Process listing off the request path: under heavy CPU load the PowerShell `Get-CimInstance Win32_Process`
listing took minutes; requests that waited for it hung, /send and /health stopped answering and the web server's connection pool ran dry.
Contract under test: every reader of a process listing gets the CACHED answer at once; a stale one is refreshed in a background thread; a slow
or failing listing never delays a caller (only the very first listing after the start and fresh=True "verify before kill" callers wait).

Methods (named per check): stale-while-revalidate contract checks with a stubbed listing (slow stub / failing stub); positive control (the data of a
finished listing is visible afterwards); negative control (a failing listing keeps the previous answer, a WARNING is logged once per failure streak and
an INFO line when it ends); boundary-value: the FIRST listing is waited for, the second is not; a `fresh=True` call that gets nothing in time answers [].
Timing criterion: a call must return in < 0.5 s while the stubbed listing takes 1.5 s. Basis: the incident (a request that waited for the listing hung);
0.5 s is one third of the stub's duration, so any wait on the listing is detected, and far above thread start-up jitter (measured < 20 ms).
Run:  <python> bridge/test_proclist_cache.py <scratch dir on D:>"""
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRATCH = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__import__("tempfile").gettempdir()) / "proclist_test"
shutil.rmtree(SCRATCH, ignore_errors=True)
SCRATCH.mkdir(parents=True)
HOME, APP, BR = SCRATCH / "home", SCRATCH / "app", SCRATCH / "bridge"
os.environ.update(TEMP=str(SCRATCH), TMP=str(SCRATCH), BRIDGE_DIR=str(BR), BRIDGE_USER_HOME=str(HOME), CLAUDE_APP_DATA=str(APP),
                  IFACE_META_FILE=str(SCRATCH / "claude_meta.json"), BRIDGE_PORT="8899", BRIDGE_STUB_WINDOWS="1", IFACE_URL="http://127.0.0.1:9", CONSOLE_DIRECT="0")
sys.path.insert(0, str(HERE))
(APP / "claude-code-sessions").mkdir(parents=True)
import bridge_service as B  # noqa: E402
import console_path as CP  # noqa: E402
import appdata  # noqa: E402
import blog  # noqa: E402
import terminals  # noqa: E402

FAILS = []
FAST = 0.5          # "returns at once": upper bound for a call that must not wait for the listing (see the module docstring)
SLOW = 1.5          # duration of the stubbed listing


def check(cond, what):
    print(("ok:   " if cond else "FAIL: ") + what)
    if not cond:
        FAILS.append(what)


LOG = {"warn": [], "info": []}
_warn0, _info0 = blog.warn, blog.info
blog.warn = lambda msg, *a: LOG["warn"].append(msg % a if a else msg)
blog.info = lambda msg, *a: LOG["info"].append(msg % a if a else msg)


def timed(fn):
    t0 = time.monotonic()
    v = fn()
    return v, time.monotonic() - t0


def settle(pred, limit=SLOW + 2.0):
    t0 = time.monotonic()
    while time.monotonic() - t0 < limit and not pred():
        time.sleep(0.05)
    return pred()


# ---------------------------------------------------------------- console_path.cim_json
Q = "-Filter \"Name='claude.exe'\""
ROWS1 = [{"ProcessId": 11, "ParentProcessId": 1, "Name": "claude.exe", "CommandLine": "claude.exe --resume=a"}]
ROWS2 = [{"ProcessId": 22, "ParentProcessId": 1, "Name": "claude.exe", "CommandLine": "claude.exe --resume=b"}]
STUB = {"rows": ROWS1, "sleep": SLOW, "fail": False}


def fake_cim_run(query):
    time.sleep(STUB["sleep"])
    if STUB["fail"]:
        raise subprocess.TimeoutExpired("powershell", 25)
    return list(STUB["rows"])


CP._cim_run = fake_cim_run
CP._cim_cache.clear()
v, dt = timed(lambda: CP.cim_json(Q))
check(v == ROWS1 and dt >= SLOW - 0.1, "cim_json: the FIRST listing after the start is waited for (boundary: no decision on an empty list) (%.2f s)" % dt)
CP._cim_cache[Q]["t"] = 0.0                       # stale now
STUB["rows"] = ROWS2
v, dt = timed(lambda: CP.cim_json(Q))
check(v == ROWS1 and dt < FAST, "cim_json: a stale cache answers AT ONCE with the previous rows while the slow listing runs (%.2f s)" % dt)
check(settle(lambda: CP.cim_json(Q) == ROWS2), "cim_json: positive control - the new rows are visible once the background listing finished")
CP._cim_cache[Q]["t"] = 0.0
STUB["fail"] = True
LOG["warn"].clear()
v, dt = timed(lambda: CP.cim_json(Q))
check(v == ROWS2 and dt < FAST, "cim_json: a FAILING listing - the caller still gets the last good rows at once (%.2f s)" % dt)
check(settle(lambda: len(LOG["warn"]) >= 1) and len(LOG["warn"]) == 1 and "process listing failed" in LOG["warn"][0], "cim_json: one WARNING for the first failure (%s)" % LOG["warn"][:1])
CP._cim_cache[Q]["t"] = 0.0
CP.cim_json(Q)
settle(lambda: not CP._cim_cache[Q]["busy"])
check(len(LOG["warn"]) == 1, "cim_json: the second failure in the streak is NOT logged again (once per streak)")
STUB["sleep"] = 0.2
v, dt = timed(lambda: CP.cim_json(Q, fresh=True, wait=0.6))
check(v == [] and dt < 1.0, "cim_json: fresh=True with a failing listing answers [] (never stale rows before a kill) (%.2f s)" % dt)
STUB["fail"] = False
LOG["info"].clear()
CP._cim_cache[Q]["t"] = 0.0
check(settle(lambda: CP.cim_json(Q) == ROWS2) and settle(lambda: any("works again" in m for m in LOG["info"])), "cim_json: recovery logs one INFO line and the rows are back (%s)" % LOG["info"][-1:])
STUB["sleep"] = SLOW
v, dt = timed(lambda: CP.cim_json(Q, fresh=True, wait=0.3))
check(v == [] and 0.25 <= dt < 1.0, "cim_json: fresh=True waits only `wait` s, then answers [] (%.2f s)" % dt)
settle(lambda: not CP._cim_cache[Q]["busy"])

# ---------------------------------------------------------------- bridge_service.session_processes
CLI = "1b2c3d4e-0000-4000-8000-00000000abcd"
PSTUB = {"sleep": SLOW, "fail": False, "out": "4242|2026-12-07T10:00:00Z|claude.exe --resume=%s\n" % CLI}


class _Res:
    def __init__(self, out):
        self.stdout = out


def fake_run(cmd, *a, **k):
    time.sleep(PSTUB["sleep"])
    if PSTUB["fail"]:
        raise subprocess.TimeoutExpired(cmd, 25)
    return _Res(PSTUB["out"])


_run0 = subprocess.run
subprocess.run = fake_run                      # bridge_service, appdata and console_path share this module object
try:
    B._proc_cache.update(t=0.0, pids={}, starts={})
    v, dt = timed(B.session_processes)
    check(v == {} and dt < FAST, "session_processes: answers at once ({} before the first listing is done) (%.2f s)" % dt)
    check(settle(lambda: B.session_processes().get(CLI) == 4242), "session_processes: positive control - the pid is there after the listing finished")
    PSTUB["fail"] = True
    LOG["warn"].clear()
    B._proc_cache["t"] = 0.0
    v, dt = timed(B.session_processes)
    check(v.get(CLI) == 4242 and dt < FAST, "session_processes: a failing listing keeps the last answer, at once (%.2f s)" % dt)
    check(settle(lambda: len(LOG["warn"]) >= 1) and len(LOG["warn"]) == 1 and "session process listing failed" in LOG["warn"][0], "session_processes: one WARNING per failure streak (%s)" % LOG["warn"][:1])
    settle(lambda: not B._proc_busy[0])
    B._proc_cache["t"] = 0.0
    B.session_processes()
    settle(lambda: not B._proc_busy[0])
    check(len(LOG["warn"]) == 1, "session_processes: the second failure is not logged again")
    PSTUB["fail"] = False
    PSTUB["sleep"] = 0.1
    LOG["info"].clear()
    B._proc_cache["t"] = 0.0
    B.session_processes()
    check(settle(lambda: any("works again" in m for m in LOG["info"])), "session_processes: recovery logs one INFO line")

    # ------------------------------------------------------------ appdata._app_running
    PSTUB["sleep"], PSTUB["out"] = SLOW, "1\n"
    appdata._proc_cache.update(t=0.0, v=None, busy=False)
    v, dt = timed(appdata._app_running)
    check(v is None and dt < FAST, "appdata._app_running: answers at once (None = unknown) while the listing runs (%.2f s)" % dt)
    check(settle(lambda: appdata._app_running() is True), "appdata._app_running: positive control - True once the listing finished")
    PSTUB["fail"] = True
    appdata._proc_cache["t"] = 0.0
    v, dt = timed(appdata._app_running)
    check(v is True and dt < FAST, "appdata._app_running: a stale cache still answers at once with the last value (%.2f s)" % dt)
    settle(lambda: not appdata._proc_cache["busy"])
    check(appdata._app_running() is None, "appdata._app_running: negative control - a failed listing gives None (no 'stale data' warning on a guess)")
finally:
    subprocess.run = _run0

# ---------------------------------------------------------------- terminals.Terminals.scan
TLOG = []
T = terminals.Terminals(HOME / ".claude" / "projects", log=lambda *a: TLOG.append(a))
TSTUB = {"sleep": SLOW, "fail": False}


def fake_rows():
    time.sleep(TSTUB["sleep"])
    if TSTUB["fail"]:
        raise subprocess.TimeoutExpired("powershell", 25)
    return [], {}


T._rows = fake_rows
v, dt = timed(lambda: T.scan(5.0))
check(v == [] and dt >= SLOW - 0.1 and T._done, "terminals.scan: the FIRST scan after the start is waited for (%.2f s)" % dt)
T._cache = (time.time() - 10, [])                 # stale
v, dt = timed(lambda: T.scan(5.0))
check(dt < FAST, "terminals.scan(max_age>0): a stale cache answers at once, the refresh runs in the background (%.2f s)" % dt)
check(settle(lambda: time.time() - T._cache[0] < 5), "terminals.scan: positive control - the cache time moved after the background scan")
TSTUB["fail"] = True
T._cache = (time.time() - 10, [])
TLOG.clear()
v, dt = timed(lambda: T.scan(5.0))
check(dt < FAST, "terminals.scan: a failing scan does not delay the caller (%.2f s)" % dt)
settle(lambda: len(TLOG) >= 1)
settle(lambda: not getattr(T, "_soft_busy", False))
T._cache = (time.time() - 10, [])
T.scan(5.0)
settle(lambda: not getattr(T, "_soft_busy", False))
errs = [x for x in TLOG if x[3] == "error"]
check(len(errs) == 1 and "process listing failed" in str(errs[0][2]), "terminals.scan: one error log line per failure streak (%d)" % len(errs))
TSTUB["fail"], TSTUB["sleep"] = False, 0.2
v, dt = timed(lambda: T.scan(0.0))
check(dt >= 0.15 and any(x[3] == "info" and "works again" in str(x[2]) for x in TLOG), "terminals.scan(0): waits for a fresh scan; recovery logged once as info (%.2f s)" % dt)

# ---------------------------------------------------------------- Handler._safe: slow request WARNING
h = B.Handler.__new__(B.Handler)
h.command, h.path = "POST", "/send?x=1"
LOG["warn"].clear()
_slow0 = B.SLOW_REQUEST_S
B.SLOW_REQUEST_S = 0.05
try:
    h._safe(lambda: time.sleep(0.12))
    check(len(LOG["warn"]) == 1 and LOG["warn"][0].startswith("slow request: POST /send took ") and " ms" in LOG["warn"][0], "slow request (> SLOW_REQUEST_S) is logged at WARNING with route and ms (%s)" % LOG["warn"][:1])
    h._safe(lambda: None)
    check(len(LOG["warn"]) == 1, "a fast request is not logged")
finally:
    B.SLOW_REQUEST_S = _slow0

blog.warn, blog.info = _warn0, _info0
print("\nALL OK" if not FAILS else "\n%d FAILED:\n- %s" % (len(FAILS), "\n- ".join(FAILS)))
sys.exit(1 if FAILS else 0)
