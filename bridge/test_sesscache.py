"""/sessions is built once per SESSIONS_TTL for ALL pollers (bridge_service.sessions_list), and a write drops the shared answer at once.

Why: every open page, the web server and each session's MCP tool poll /sessions; without sharing, each call rebuilt every row.
Methods (named per check):
  * load test with a fake builder (0.15 s, counts calls): 30 threads x 6 polls inside one TTL window; equivalence classes of the TTL:
    inside the window (shared), after the window (new build), TTL 0 (no sharing);
  * negative control: a failing build raises to its caller and is not cached;
  * deterministic interleaving (fault injection by a hook): a write (_invalidate_sessions) happens WHILE a build runs: that build's answer
    goes to its caller but is not cached, the next call rebuilds; positive control: a write between two calls makes the second call
    rebuild; negative control: no write -> the second call inside the TTL is served from the cache;
  * the same contract for all_sessions() (3-second cache): a write during its build is not stored.
Thresholds: builds <= 2 in one TTL window (basis: TTL = 1.0 s set below, the whole burst takes about one build time 0.15 s, so one build;
2 tolerates the burst crossing one TTL boundary; without the cache it would be 180). Everything else is exact.
Run: python bridge/test_sesscache.py <empty temp dir>   (fake home / app data / profile inside the temp dir; nothing real is read)
"""
import os
import shutil
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
if len(sys.argv) < 2:
    sys.exit("usage: test_sesscache.py <empty temp dir>")
SCRATCH = Path(sys.argv[1])
shutil.rmtree(SCRATCH, ignore_errors=True)
SCRATCH.mkdir(parents=True)
HOME, APP, BR = SCRATCH / "home", SCRATCH / "app", SCRATCH / "bridge"
for _d in (HOME / ".claude" / "projects", APP / "claude-code-sessions"):
    _d.mkdir(parents=True, exist_ok=True)
os.environ.update(TEMP=str(SCRATCH), TMP=str(SCRATCH), BRIDGE_DIR=str(BR), BRIDGE_USER_HOME=str(HOME), CLAUDE_APP_DATA=str(APP),
                  BRIDGE_CLAUDE_DIR=str(HOME / ".claude"), CLAUDE_ACC_ROOT=str(HOME / ".claude-acc"), BRIDGE_TRASH_DIR=str(SCRATCH / "trash"),
                  CLAUDE_EXE=str(HOME / "no-claude.exe"), IFACE_META_FILE=str(SCRATCH / "claude_meta.json"), BRIDGE_PORT="8896",
                  BRIDGE_HOST="127.0.0.1", IFACE_URL="http://127.0.0.1:9", CONSOLE_DIRECT="0")
sys.path.insert(0, str(HERE))
import bridge_service as B  # noqa: E402

FAILS = []
PASSED = [0]


def check(cond, what):
    print(("ok:   " if cond else "FAIL: ") + what)
    if cond:
        PASSED[0] += 1
    else:
        FAILS.append(what)


CALLS = [0]


def fake():
    CALLS[0] += 1
    time.sleep(0.15)
    return 200, {"sessions": [], "n": CALLS[0]}


def reset():
    B._sess_cache.update(t=-1e9, val=None)


B._sessions_list = fake
B.SESSIONS_TTL = 1.0
reset()
res, errs = [], []


def poller():
    try:
        for _ in range(6):
            res.append(B.sessions_list())
    except Exception as e:  # noqa: BLE001
        errs.append(e)


t0 = time.time()
ths = [threading.Thread(target=poller) for _ in range(30)]
[t.start() for t in ths]
[t.join() for t in ths]
dt = time.time() - t0
check(not errs and len(res) == 180, "180 polls answered (%d, errors %s)" % (len(res), errs[:1]))
check(CALLS[0] <= 2, "builds in one TTL window: %d (without the cache 180), took %.2f s" % (CALLS[0], dt))
check(len({r[1]["n"] for r in res}) <= 2, "pollers share the same build")
time.sleep(1.1)
n = CALLS[0]
B.sessions_list()
check(CALLS[0] == n + 1, "after the TTL a new build happens")
B.SESSIONS_TTL = 0
n = CALLS[0]
B.sessions_list()
B.sessions_list()
check(CALLS[0] == n + 2, "TTL 0 = no sharing")
B.SESSIONS_TTL = 1.0
reset()


def boom():
    raise RuntimeError("x")


B._sessions_list = boom
try:
    B.sessions_list()
    check(False, "a failing build raises")
except RuntimeError:
    check(True, "a failing build raises")
B._sessions_list = fake
n = CALLS[0]
B.sessions_list()
check(CALLS[0] == n + 1, "a failed build is not cached")

# ---- invalidation
B.SESSIONS_TTL = 30.0                                  # long TTL: only an invalidation can cause a rebuild below
reset()
B.sessions_list()
n = CALLS[0]
B.sessions_list()
check(CALLS[0] == n, "negative control: no write -> second call inside the TTL is served from the cache")
B._invalidate_sessions()
B.sessions_list()
check(CALLS[0] == n + 1, "positive control: a write between two calls -> the next call rebuilds")


def build_with_write():
    r = fake()
    B._invalidate_sessions()                           # a write lands after this build read its files
    return r


B._sessions_list = build_with_write
n = CALLS[0]
B._invalidate_sessions()
r1 = B.sessions_list()
check(r1[1]["n"] == n + 1, "race: the build that overlapped a write still answers its own caller")
B._sessions_list = fake
r2 = B.sessions_list()
check(CALLS[0] == n + 2 and r2[1]["n"] == n + 2, "race: its answer was not cached, the next call rebuilt (builds %d)" % (CALLS[0] - n))
r3 = B.sessions_list()
check(CALLS[0] == n + 2 and r3 is r2, "race: after a clean build the answer is shared again")

# ---- all_sessions(): the same rule for its 3-second cache
orig_app = B.app_sessions
hits = [0]


def app_with_write():
    hits[0] += 1
    out = orig_app()
    B._invalidate_sessions()
    return out


B._all_cache["t"] = 0.0
B.app_sessions = app_with_write
B.all_sessions()
B.app_sessions = orig_app
check(B._all_cache["t"] == 0.0, "all_sessions: a build that overlapped a write is not stored")
B.all_sessions()
t1 = B._all_cache["t"]
B.all_sessions()
check(t1 > 0 and B._all_cache["t"] == t1, "all_sessions: a clean build is stored and reused (negative control)")

print("\npassed %d, failed %d" % (PASSED[0], len(FAILS)))
print("FAILED: %d" % len(FAILS) if FAILS else "ALL OK")
sys.exit(1 if FAILS else 0)
