r"""The bridge keeps answering at full load.
Methods: load test with concurrent identical requests; positive / negative controls (what must be shared, what must not); fault injection (client leaves,
handler raises, all slots taken); differential test of the faster superseded_map against the previous implementation on random data; state-transition test
of the watchdog (answers / busy / hung / gone); the process priority is opt-in (default: nothing changes). The handlers behind the routes are stubs with a
known duration: this checks the HTTP layer, not the real list.
Run:  <python> bridge/test_loadguard.py <scratch dir>"""
import http.client
import json
import os
import random
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRATCH = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__import__("tempfile").gettempdir()) / "loadguard_test"
shutil.rmtree(SCRATCH, ignore_errors=True)
SCRATCH.mkdir(parents=True)
PORT = 8897
os.environ.update(TEMP=str(SCRATCH), TMP=str(SCRATCH), BRIDGE_DIR=str(SCRATCH / "bridge"), BRIDGE_USER_HOME=str(SCRATCH / "home"), CLAUDE_APP_DATA=str(SCRATCH / "app"),
                  IFACE_META_FILE=str(SCRATCH / "claude_meta.json"), BRIDGE_PORT=str(PORT), BRIDGE_STUB_WINDOWS="1", IFACE_URL="http://127.0.0.1:9",
                  BRIDGE_MAX_THREADS="40", BRIDGE_READ_CACHE="0")
sys.path.insert(0, str(HERE))
import bridge_service as B  # noqa: E402
import bridge_watchdog as W  # noqa: E402
import host_client  # noqa: E402
import loadguard as L  # noqa: E402

FAILS = []


def check(cond, what):
    print(("ok:   " if cond else "FAIL: ") + what, flush=True)
    if not cond:
        FAILS.append(what)


def req(method, path, timeout=30, body=None):
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=timeout)
    try:
        c.request(method, path, body=body, headers={"X-Bridge-Token": B.BRIDGE_TOKEN})
        r = c.getresponse()
        raw = r.read()
        return r.status, (json.loads(raw) if raw else {})
    finally:
        c.close()


def many(paths, timeout=30):
    out = [None] * len(paths)

    def one(i):
        try:
            out[i] = req("GET", paths[i], timeout)
        except Exception as e:
            out[i] = (0, type(e).__name__)
    ts = [threading.Thread(target=one, args=(i,)) for i in range(len(paths))]
    [t.start() for t in ts]
    return ts, out


calls, lock, state = [], threading.Lock(), {"v": 1, "sleep": 1.0, "err": False}


def stub(name):
    def f(*a, **k):
        v = state["v"]
        with lock:
            calls.append((name,) + a[:1])
        time.sleep(state["sleep"])
        if state["err"]:
            raise ValueError("stub failure")
        return 200, {"name": name, "arg": a[0] if a else None, "v": v}
    return f


B.sessions_list, B.thread, B.bgtasks = stub("sessions"), stub("thread"), stub("bg")
srv = B.ExclusiveServer(("127.0.0.1", PORT), B.Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
S1, S2 = "local_11111111-0000-4000-8000-000000000001", "local_11111111-0000-4000-8000-000000000002"

# 1. shared / not shared
ts, out = many(["/sessions"] * 30)
[t.join() for t in ts]
check(all(o[0] == 200 and o[1]["name"] == "sessions" for o in out), "30 identical requests: all answered 200")
check(len(calls) == 1, "30 overlapping identical requests = 1 computation (got %d)" % len(calls))
calls.clear()
ts, out = many(["/thread/%s?limit=100" % S1, "/thread/%s?limit=100" % S2, "/thread/%s?limit=50" % S1, "/bgtasks/" + S1])
[t.join() for t in ts]
check(len(calls) == 4, "negative control: other session / other limit / other route are not shared (4 computations, got %d)" % len(calls))
check([o[1]["arg"] for o in out] == [S1, S2, S1, S1], "each request got the answer of its own session")
calls.clear()
req("GET", "/sessions"), req("GET", "/sessions")
check(len(calls) == 2, "requests one after another are computed each time (no stale answer is kept)")
check(L.shared_kind("/accounts") is None and L.shared_kind("/console/events/" + S1) is None and L.shared_kind("/health") is None, "negative control: other GET routes are never shared")

# 2. a write between two reads
calls.clear()
ts, out = many(["/sessions"])
time.sleep(0.3)
state["v"] = 2
req("POST", "/no-such-route", body="{}")
late = req("GET", "/sessions")
[t.join() for t in ts]
check(out[0][1]["v"] == 1 and late[1]["v"] == 2, "a read after a finished POST does not join the computation started before it")

# 3. the client has gone
calls.clear()
state["sleep"] = 2.0
n = L.GATE
ids = ["local_22222222-0000-4000-8000-%012d" % i for i in range(n + 6)]
ts, out = many(["/thread/" + i for i in ids[:n]])          # the gate is full
time.sleep(0.5)
ts2, out2 = many(["/thread/" + i for i in ids[n:]], timeout=0.4)      # these give up while they wait
[t.join() for t in ts2 + ts]
time.sleep(1.5)
check(all(o[0] == 200 for o in out) and len(calls) == n, "%d requests whose client left while waiting were not computed (%d computed)" % (6, len(calls)))
calls.clear()
ts, out = many(["/sessions"], timeout=0.4)                 # the first asker leaves, a second one waits for the same answer
time.sleep(0.2)
r = req("GET", "/sessions")
check(r[0] == 200 and len(calls) == 1, "the first asker leaves: the one who still waits gets the answer")

# 4. an exception reaches everybody and leaves nothing behind
state.update(sleep=0.5, err=True)
ts, out = many(["/sessions"] * 5)
[t.join() for t in ts]
check(all(o[0] == 500 for o in out), "a failing computation answers 500 to every waiter")
state.update(sleep=0.0, err=False)
check(req("GET", "/sessions")[0] == 200 and not B.FLIGHTS._flights, "the next request works, no computation is left registered")

# 5. all slots taken
state["sleep"] = 4.0
ts, out = many(["/sessions"] * B.MAX_HANDLER_THREADS)
time.sleep(1.5)
t0 = time.monotonic()
h = req("GET", "/health")
took = time.monotonic() - t0
o = req("GET", "/sessions")
p = req("POST", "/no-such-route", body="{}")
check(h[0] == 200 and h[1]["ok"] is True, "all %d slots taken: /health answers 200 (%.2f s)" % (B.MAX_HANDLER_THREADS, took))
check(o[0] == 503 and o[1].get("busy") and p[0] == 503, "all slots taken: other requests get 503 busy")
[t.join() for t in ts]
check(all(x[0] == 200 for x in out) and req("GET", "/sessions")[0] == 200, "the waiting requests are answered and the slots are free again")
check(req("GET", "/health?brief=1")[1].get("hosts") is None and "hosts" in req("GET", "/health")[1], "brief health is short, the normal one is complete")

# 6. superseded_map: same result as before
OLD = r'''
def old(sessions):
    groups = {}
    for s in sessions.values():
        groups.setdefault(((s.get("title") or "").strip(), (s.get("cwd") or "").strip().lower()), []).append(s)
    direct = {}
    for g in groups.values():
        if len(g) < 2: continue
        recs = {s["local_id"]: dict(DATA[s["cli_id"]]) for s in g}
        for a in g:
            ra = recs[a["local_id"]]
            if not ra: continue
            last_a = max(ra.values()); best = None
            for b in g:
                if b is a: continue
                rb = recs[b["local_id"]]
                if not rb or ra.keys().isdisjoint(rb.keys()): continue
                new = [t for u, t in rb.items() if u not in ra]
                if not new: continue
                fork = min(new)
                if last_a <= fork and (best is None or fork < best[0]): best = (fork, b["local_id"])
            if best: direct[a["local_id"]] = best[1]
    out = {}
    for a in direct:
        cur, seen = direct[a], {a}
        while cur in direct and cur not in seen:
            seen.add(cur); cur = direct[cur]
        if cur != a: out[a] = cur
    return out
'''                                                        # copy of the previous implementation
DATA = {}
exec(OLD)
rnd = random.Random(5)
files = SCRATCH / "ua"
files.mkdir()
sess = {}
for i in range(14):
    cid = "%08x-0000-4000-8000-0000000000aa" % i
    lid = "local_" + cid
    sess[lid] = {"local_id": lid, "cli_id": cid, "title": "T%d" % (i % 3), "cwd": "x"}
    base = {"u%d" % k: "2026-01-01T00:%02d" % k for k in range(rnd.randint(0, 6))}
    DATA[cid] = base if i % 4 else {"z%d" % i: "2026-01-01T00:00"}
    (files / cid).write_text("x")
HISTORY_PATH = B.history_path
B.history_path = lambda cid: files / cid
cmp_n = [0]
real_fm = B._fork_moment


def counting(ra, rb):
    cmp_n[0] += 1
    return real_fm(ra, rb)


B._fork_moment = counting
B._ua_records = lambda p: DATA[p.name]
same, hits = True, 0
for step in range(150):
    cid = rnd.choice(list(DATA))
    DATA[cid] = dict(DATA[cid], **{rnd.choice(["u%d" % rnd.randint(0, 12), "n%d" % step]): "2026-01-01T%02d:%02d" % (rnd.randint(0, 2), rnd.randint(0, 59))})
    with open(files / cid, "a") as f:
        f.write("x")
    cmp_n[0] = 0
    got, want = B.superseded_map(sess), old(sess)  # noqa: F821
    same, hits = same and got == want, hits + bool(want)
    if step == 100:
        one = cmp_n[0]
check(same and hits > 20, "superseded_map equals the previous implementation on 150 random changes (%d with a non-empty result)" % hits)
check(0 < one <= 2 * 5, "one changed file: only its own pairs are compared again (%d instead of up to %d)" % (one, 5 * 4 + 5 * 4 + 4 * 3))

# 7. path memo (the real history_path, its search replaced by a counter)
n_find = []
B._history_path_find = lambda c: n_find.append(c) or ("p%d" % len(n_find) if c != "none" else None)
with B.hist_path_scope():
    got = [HISTORY_PATH(x) for x in ("a", "a", "none", "none", "b", "a")]
check(got == ["p1", "p1", None, None, "p3", "p1"] and n_find == ["a", "none", "b"], "inside one list each path is looked up once (also a missing one)")
HISTORY_PATH("a"), HISTORY_PATH("a")
check(len(n_find) == 5, "outside a list build every call looks at the disk again")

# 8. list age under slow builds
c = B._sess_cache
g = B.FLIGHTS.generation()
c.update(val=(200, {}), t=100.0, took=0.3, gen=g)
check(B._sess_fresh(101.9) and not B._sess_fresh(102.1), "quick build: the list is served for the normal 2 s")
c.update(took=4.0)
check(B._sess_fresh(107.9) and not B._sess_fresh(108.1), "slow build (4 s): served for 8 s")
c.update(took=60.0)
check(B._sess_fresh(114.9) and not B._sess_fresh(115.1), "very slow build: never older than 15 s")
c.update(took=4.0, gen=g - 1)
check(B._sess_fresh(103.9) and not B._sess_fresh(104.1), "after a write: only one build time")

# 9. priorities
k = W._k32
k.GetPriorityClass.argtypes = [W.wintypes.HANDLE]
check(L.raise_priority() and k.GetPriorityClass(k.GetCurrentProcess()) == 0x8000, "raise_priority: this process is above normal")
probe = [sys.executable, "-c", "import ctypes;k=ctypes.WinDLL('kernel32');k.GetCurrentProcess.restype=ctypes.c_void_p;k.GetPriorityClass.argtypes=[ctypes.c_void_p];print(k.GetPriorityClass(k.GetCurrentProcess()))"]
r = subprocess.run(probe, capture_output=True, text=True, creationflags=host_client.BELOW_NORMAL_PRIORITY_CLASS)
check(int(r.stdout) == 0x4000, "a child started with the console-host flag stays below normal")

# 10. the watchdog
base = SCRATCH / "wd"
(base / "state").mkdir(parents=True)
sleeper = subprocess.Popen([sys.executable, "-c", "import time;time.sleep(600)"])
burner = subprocess.Popen([sys.executable, "-c", "while True: pass"])


class A:
    port, bridge_dir, fails, busy_fails, timeout, task, start_cmd, wait_after_kill, dry_run = 8896, str(base), 3, 10, 0.5, "", "", 0, False


def run_dog(pid, checks, cpu_step):
    (base / "state" / "bridge.pid").write_text(str(pid))
    (base / "state" / "watchdog.json").unlink(missing_ok=True)
    d = W.Dog(A)
    hits = []
    d.restart = lambda reason: hits.append(i)
    real, fake = W.proc_cpu, {"v": 0.0}

    def cpu(p):
        v = real(p)
        if v is None:
            return None
        fake["v"] += cpu_step
        return fake["v"]
    W.proc_cpu = cpu
    try:
        for i in range(1, checks + 1):
            d.check_once()
    finally:
        W.proc_cpu = real
    return hits


check(run_dog(sleeper.pid, 4, 0.0) == [3], "silent and no CPU used = hung: restarted at check 3")
check(run_dog(sleeper.pid, 11, 20.0) == [10], "silent but working = busy: restarted only at check 10")
check(run_dog(999996, 3, 0.0) == [3], "the process is gone: restarted at check 3")
A.port = PORT
state["sleep"] = 0.0
check(run_dog(sleeper.pid, 5, 0.0) == [], "negative control: the bridge answers, never restarted")
A.port = 8896
a1 = W.proc_cpu(burner.pid)
time.sleep(2)
check(W.proc_cpu(burner.pid) - a1 > 0.3 and W.proc_cpu(sleeper.pid) < 1, "real CPU counters: a working process grows, a sleeping one does not")
check("time.sleep(600)" in W.proc_cmdline(sleeper.pid) and W.port_owner(PORT) == os.getpid() and W.port_owner(8895) is None, "command line and port owner are read without PowerShell")
d = W.Dog(A)
(base / "state" / "bridge.pid").write_text(str(sleeper.pid))
d.restart("test")
check(sleeper.poll() is None, "a process that is not bridge_service.py is never stopped")
fake = SCRATCH / "bridge_service.py"
fake.write_text("import time;time.sleep(600)")
victim = subprocess.Popen([sys.executable, str(fake)])
(base / "state" / "bridge.pid").write_text(str(victim.pid))
A.wait_after_kill = 1
W.Dog.wait_health = lambda self, s: True
W.Dog(A).restart("test")
try:
    victim.wait(10)
except subprocess.TimeoutExpired:
    pass
check(victim.poll() is not None, "the bridge process is stopped by the restart")
W.run_cmd = lambda *a, **k: "TimeoutExpired: x"
for q in (sleeper, burner):
    q.kill()
log = (base / "logs" / "watchdog.log").read_text(encoding="utf-8")
check("RESTART of the bridge only" in log and "taskkill" in log, "the restart is written to the log")

print("\n%s" % ("ALL PASSED" if not FAILS else "%d FAILED: %s" % (len(FAILS), FAILS)), flush=True)
os._exit(1 if FAILS else 0)
