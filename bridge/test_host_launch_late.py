"""host_client.launch_host: a console host that registers late, dies, or never registers.

Method: fault injection with a fake host - _spawn_elevated is replaced by a stub that starts a plain Python sleeper (NOT console_host.py,
no Claude process) and returns its pid in the usual `how` text; the registry file is written by a test thread at a chosen moment.
Cases (equivalence classes of the host's state after the normal wait): registered in time (positive control) / alive and registers late
(inside the cap) / process gone / alive but never registers (hard cap hit, kill confirmed) / kill not confirmed (no-op kill) / pid reused by
an older process (never killed) / spawn itself fails (spec removed) / .hosterr.txt written (control: immediate error) / `how` without a pid.
Boundary values of the wait: the production cap HOST_REGISTER_CAP_S = 90 s (basis: a measured worst case of 26 s on a loaded machine,
x ~3.5); the test uses short wait/cap values (0.3 s / 1-6 s) because only the ordering of events is checked, not the production timing.
Run: python bridge/test_host_launch_late.py <empty temp dir>
"""
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
if len(sys.argv) < 2:
    sys.exit("usage: test_host_launch_late.py <empty temp dir>")
SCRATCH = Path(sys.argv[1])
shutil.rmtree(SCRATCH, ignore_errors=True)
SCRATCH.mkdir(parents=True)
os.environ.update(TEMP=str(SCRATCH), TMP=str(SCRATCH))
sys.path.insert(0, str(HERE))
import host_client  # noqa: E402

FAILS = []
PASSED = [0]


def check(cond, what):
    print(("ok:   " if cond else "FAIL: ") + what)
    if cond:
        PASSED[0] += 1
    else:
        FAILS.append(what)


HOSTS = SCRATCH / "state" / "hosts"
CLI = "11111111-2222-4333-8444-555555555555"
SPEC = {"cli_id": CLI, "local_id": "cli_" + CLI, "argv": ["x"], "cwd": None, "env": {}, "account": None}
PROCS = []


def sleeper(seconds):
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(%s)" % seconds], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, creationflags=host_client.CREATE_NO_WINDOW)
    PROCS.append(p)
    return p


def fake_spawn(seconds, how_fmt="breakaway pid %d"):
    def _spawn(py, script, spec_path, hosts_dir):
        p = sleeper(seconds)
        FAKE["pid"] = p.pid
        FAKE["n"] = FAKE.get("n", 0) + 1
        return how_fmt % p.pid if "%d" in how_fmt else how_fmt
    return _spawn


def write_reg_after(delay):
    """The delay counts from the spawn of the next launch (writing the owner-only spec file before it takes a moment), not from now."""
    n0 = FAKE.get("n", 0)

    def run():
        t_end = time.time() + 30
        while FAKE.get("n", 0) == n0 and time.time() < t_end:
            time.sleep(0.01)
        time.sleep(delay)
        (HOSTS / (CLI + ".json")).write_text(json.dumps({"cli_id": CLI, "port": 1, "host_pid": FAKE["pid"]}), encoding="utf-8")
    t = threading.Thread(target=run, daemon=True)
    t.start()
    return t


FAKE = {}
real_spawn, real_kill = host_client._spawn_elevated, host_client._kill_tree
KILLS = []


def spy_kill(pid):
    KILLS.append({"pid": pid, "spec_present": (HOSTS / (CLI + ".spec.json")).exists()})
    real_kill(pid)


host_client._kill_tree = spy_kill
try:
    # _pid_of: every `how` text the launchers produce
    check(host_client._pid_of("breakaway pid 123") == 123 and host_client._pid_of("WMI pid 7") == 7 and host_client._pid_of("plain pid 9") == 9
          and host_client._pid_of("x") is None,
          "_pid_of parses all launcher texts")

    # control: registers in time
    host_client._spawn_elevated = fake_spawn(20)
    t = write_reg_after(0.1)
    reg = host_client.launch_host(HOSTS, SPEC, wait=2, cap=5)
    t.join()
    check(reg.get("cli_id") == CLI and reg.get("launch", "").startswith("breakaway pid"), "control: in-time registration returns the registry")
    check(not KILLS, "control: nothing terminated")
    (HOSTS / (CLI + ".json")).unlink()

    # late: alive after the normal wait, registers inside the cap -> success (was: failure + orphan)
    t = write_reg_after(1.2)
    t0 = time.time()
    try:
        reg = host_client.launch_host(HOSTS, SPEC, wait=0.3, cap=6)
        ok = reg.get("cli_id") == CLI
    except Exception as e:
        ok = False
        print("   raised:", e)
    t.join()
    check(ok and 1.0 < time.time() - t0 < 6, "late registration (1.2 s > wait 0.3 s, host alive) is accepted (%.1f s)" % (time.time() - t0))
    check(not KILLS and host_client.pid_alive(FAKE["pid"]), "late registration: the host is not terminated")
    (HOSTS / (CLI + ".json")).unlink()

    # dead host: the process is gone after the wait -> fail soon after the wait, not at the cap
    host_client._spawn_elevated = fake_spawn(0)
    t0 = time.time()
    try:
        host_client.launch_host(HOSTS, SPEC, wait=0.8, cap=6)
        check(False, "dead host: must raise")
    except RuntimeError as e:
        el = time.time() - t0
        check("gone" in str(e) and "pid %d" % FAKE["pid"] in str(e), "dead host: error says the process is gone and names the pid (%s)" % e)
        check(el < 3, "dead host: fails right after the normal wait, does not sit until the cap (%.1f s)" % el)
        check(isinstance(e, host_client.HostStartError) and e.dead_confirmed, "dead host: dead_confirmed True")
    check(not (HOSTS / (CLI + ".spec.json")).exists(), "dead host: spec file (carries the environment) removed")

    # alive but never registers: hard cap -> host tree terminated BEFORE the spec is removed; a registry written later is not used
    host_client._spawn_elevated = fake_spawn(60)
    KILLS.clear()
    t0 = time.time()
    try:
        host_client.launch_host(HOSTS, SPEC, wait=0.3, cap=2)
        check(False, "cap: must raise")
    except RuntimeError as e:
        el = time.time() - t0
        check("hard cap" in str(e) and "pid %d" % FAKE["pid"] in str(e), "cap: error names the hard cap and the pid (%s)" % e)
        check(1.9 < el < 5, "cap: waited about the cap, not the normal wait (%.1f s)" % el)
        check(isinstance(e, host_client.HostStartError) and e.dead_confirmed, "cap: the kill is confirmed (dead_confirmed True: a retry is safe)")
    check(len(KILLS) == 1 and KILLS[0]["pid"] == FAKE["pid"] and KILLS[0]["spec_present"], "cap: host terminated while the spec still existed (kill before unlink)")
    time.sleep(0.5)
    check(not host_client.pid_alive(FAKE["pid"]), "cap: the host process is really gone (cannot register later -> no orphan session)")
    check(not (HOSTS / (CLI + ".spec.json")).exists() and not (HOSTS / (CLI + ".json")).exists(), "cap: spec and registry files removed")

    # kill could not be confirmed (fault injection: the kill does nothing) -> HostStartError with dead_confirmed False, so the bridge holds a retry
    host_client._kill_tree = lambda pid: KILLS.append({"pid": pid, "noop": True})
    real_confirm, host_client.HOST_KILL_CONFIRM_S = host_client.HOST_KILL_CONFIRM_S, 0.5
    try:
        host_client.launch_host(HOSTS, SPEC, wait=0.3, cap=1)
        check(False, "unconfirmed kill: must raise")
    except host_client.HostStartError as e:
        check(not e.dead_confirmed and "NOT be confirmed dead" in str(e) and e.pid == FAKE["pid"], "unconfirmed kill: dead_confirmed False, said in the error (%s)" % e)
    finally:
        host_client._kill_tree, host_client.HOST_KILL_CONFIRM_S = spy_kill, real_confirm

    # pid reuse: the pid in `how` belongs to a process created BEFORE the spawn -> not our host: treated as dead, never killed.
    # Method: fault injection - the stub returns the pid of an older, unrelated sleeper (started 3 s earlier; slack PID_REUSE_SLACK_S = 2 s).
    old = sleeper(60)
    time.sleep(3.0)
    ref = host_client.ProcRef(old.pid, time.time())
    check(ref.reused and not ref.alive() and ref.wait_gone(0.1), "ProcRef: a process older than the spawn is recognised as a reused pid")
    ref.close()
    fresh = sleeper(60)
    ref = host_client.ProcRef(fresh.pid, time.time() - 1)
    check(not ref.reused and ref.h and ref.alive() and not ref.wait_gone(0.2), "ProcRef: our own fresh process is alive, held by a handle")
    fresh.kill()
    check(ref.wait_gone(5), "ProcRef: wait_gone sees the end through the handle")
    ref.close()

    def spawn_old(py, script, spec_path, hosts_dir):
        FAKE["pid"] = old.pid
        return "breakaway pid %d" % old.pid
    host_client._spawn_elevated = spawn_old
    KILLS.clear()
    try:
        host_client.launch_host(HOSTS, SPEC, wait=0.3, cap=2)
        check(False, "reused pid: must raise")
    except host_client.HostStartError as e:
        check("another process" in str(e) and e.dead_confirmed and time.time() > 0, "reused pid: reported as gone (dead_confirmed) (%s)" % e)
    check(not KILLS and host_client.pid_alive(old.pid), "reused pid: the unrelated process is NOT killed")

    # spawn itself fails: the spec file carries the full environment and must not stay on disk.
    # Method: fault injection - every launcher fallback failed (OSError).
    def spawn_fails(py, script, spec_path, hosts_dir):
        raise OSError("all launchers failed")
    host_client._spawn_elevated = spawn_fails
    try:
        host_client.launch_host(HOSTS, SPEC, wait=0.3, cap=1)
        check(False, "spawn failure: must raise")
    except OSError:
        pass
    check(not (HOSTS / (CLI + ".spec.json")).exists(), "spawn failure: spec file removed before the error is raised")
    # control: .hosterr.txt -> immediate error, no waiting for the cap
    host_client._spawn_elevated = fake_spawn(20)
    KILLS.clear()

    def write_err():
        time.sleep(0.1)
        (HOSTS / (CLI + ".hosterr.txt")).write_text("claude.exe not found", encoding="utf-8")
    threading.Thread(target=write_err, daemon=True).start()
    t0 = time.time()
    try:
        host_client.launch_host(HOSTS, SPEC, wait=3, cap=6)
        check(False, "hosterr: must raise")
    except RuntimeError as e:
        check("could not start claude" in str(e) and time.time() - t0 < 2, "hosterr: immediate error with the host's text (%s)" % e)

    # `how` without a pid (unknown launcher text): old behaviour, fail at the normal wait
    host_client._spawn_elevated = fake_spawn(20, how_fmt="mystery launcher")
    t0 = time.time()
    try:
        host_client.launch_host(HOSTS, SPEC, wait=0.5, cap=6)
        check(False, "no pid: must raise")
    except RuntimeError as e:
        check(time.time() - t0 < 3, "no pid known: fails at the normal wait (%.1f s)" % (time.time() - t0))
    check(host_client.HOST_REGISTER_CAP_S == 90.0, "production cap is 90 s (basis: a measured worst case of 26 s, x ~3.5)")
finally:
    host_client._spawn_elevated, host_client._kill_tree = real_spawn, real_kill
    for p in PROCS:
        try:
            p.kill()
        except OSError:
            pass
        p.wait(10)

print("\nPASSED: %d, FAILS: %d" % (PASSED[0], len(FAILS)))
sys.exit(1 if FAILS else 0)
