"""Change the working folder of a session (bridge_service.check_new_cwd / change_session_cwd, console_path.change_cwd).

Run: python bridge/test_chdir.py <empty temp dir>   (SYNTHETIC profile and transcripts; writes only into the temp dir)

Covered: validation of the new folder, the stored override (survives a "restart": caches dropped, files re-read), busy refusal / when-idle
scheduling of the console close, and the cwd a transcript reports after the session was continued in another folder (the NEWEST cwd wins).
Method:
 - equivalence classes of the folder: empty / relative / network (UNC) / with .. / a path of the other OS / a bare drive / missing (404, the
   page offers to create it) / a file (400) / created with mkdir (200); each refused class is a negative control (nothing stored);
 - state-transition testing of the console: busy -> 409 (nothing stored, not closed); busy + when_idle -> scheduled; tick while busy -> waits;
   tick when idle -> closed; idle -> closed at once; same folder again -> unchanged;
 - persistence: every cache dropped, the override is read back from disk; an app card's own cwd is overridden;
 - boundary of the head+tail reading of big transcripts (a file larger than HEAD_BYTES + TAIL_BYTES): the newest cwd still wins.
No numeric pass/fail threshold.
"""
import json
import os
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if len(sys.argv) < 2:
    sys.exit("usage: test_chdir.py <temp dir>")
SCRATCH = Path(sys.argv[1])
shutil.rmtree(SCRATCH, ignore_errors=True)
SCRATCH.mkdir(parents=True)
HOME, APP, BR = SCRATCH / "home", SCRATCH / "app", SCRATCH / "bridge"
os.environ.update(TEMP=str(SCRATCH), TMP=str(SCRATCH), BRIDGE_DIR=str(BR), BRIDGE_USER_HOME=str(HOME), CLAUDE_APP_DATA=str(APP),
                  IFACE_META_FILE=str(SCRATCH / "claude_meta.json"), BRIDGE_PORT="8899", BRIDGE_STUB_WINDOWS="1", IFACE_URL="http://127.0.0.1:9")
sys.path.insert(0, str(HERE))
import bridge_service as B  # noqa: E402

FAILS = []


def check(cond, what):
    print(("ok:   " if cond else "FAIL: ") + what)
    if not cond:
        FAILS.append(what)


A, N = SCRATCH / "proj_a", SCRATCH / "proj_new"
A.mkdir()
(APP / "claude-code-sessions").mkdir(parents=True)          # created first: appdata caches a missing folder for a few seconds
N.mkdir()
U = "1b2c3d4e-0000-4000-8000-00000000abcd"
proj = HOME / ".claude" / "projects" / "slug"
proj.mkdir(parents=True)


def rec(t, cwd, uid):
    return json.dumps({"type": t, "uuid": uid, "cwd": str(cwd), "timestamp": "2026-10-22T10:00:0%sZ" % uid[-1], "message": {"role": t, "content": "hi " + uid}})


(proj / (U + ".jsonl")).write_text("\n".join([rec("user", A, "u1"), rec("assistant", A, "a1")]) + "\n", encoding="utf-8")
LID = "cli_" + U


def reload():
    B._all_cache.update(t=0.0, value={})
    B._cli_cache.clear()


reload()
check(B.all_sessions()[LID]["cwd"] == str(A), "transcript in A reports A")

# --- validation
OTHER_OS = "/usr/bin" if os.name == "nt" else "D:\\x"
for bad in ("", "relative\\dir", "\\\\server\\share\\x", os.path.join(str(SCRATCH), "a", "..", "b"), OTHER_OS, "C:", str(SCRATCH / "no_such" / "x")):
    f, err, code = B.check_new_cwd(bad)
    check(f is None and err and code in (400, 404), "refused %r: %s" % (bad, err))
f, err, code = B.check_new_cwd(str(SCRATCH / "no_such" / "x"))
check(code == 404, "a missing folder is 404 (page offers to create it)")
(SCRATCH / "afile.txt").write_text("x")
check(B.check_new_cwd(str(SCRATCH / "afile.txt"))[2] == 400, "a file is refused")
f, err, code = B.check_new_cwd(str(SCRATCH / "made" / "deep"), mkdir=True)
check(code == 200 and (SCRATCH / "made" / "deep").is_dir(), "mkdir creates the folder")
code, obj = B.change_session_cwd(LID, str(SCRATCH / "nope"))
check(code == 404 and obj.get("missing") and "cwd" not in B.session_overrides(LID), "unknown folder: nothing stored")
check(B.change_session_cwd("bad", str(N))[0] == 400, "bad session id")


# --- fake console
class FakeProc:
    def __init__(self):
        self.stdin = self
        self.closed = False

    def close(self):
        self.closed = True

    def wait(self, timeout=None):
        return 0

    def kill(self):
        pass

    pid = 4242


class FakeCon:
    def __init__(self):
        self.proc = FakeProc()
        self.closing = None
        self.work = ["a turn is in progress"]

    def alive(self):
        return True

    def live_work(self):
        return list(self.work)


con = FakeCon()
C = B.CONSOLE
C.consoles[LID] = con
C.live_work = lambda lid, c=None: list(con.work)
closed = []
C._close = lambda lid, c, note, who="bridge": (closed.append((lid, note)), C.consoles.pop(lid, None))
code, obj = B.change_session_cwd(LID, str(N))
check(code == 409 and obj.get("can_when_idle") and not closed and "cwd" not in B.session_overrides(LID), "busy: refused, nothing stored, not closed")
code, obj = B.change_session_cwd(LID, str(N), when_idle=True)
check(code == 200 and obj["route"] == "when_idle" and LID in C.cwd_pending and not closed, "when idle: scheduled, not closed")
C._cwd_pending_tick()
check(not closed and LID in C.cwd_pending, "tick while busy keeps waiting")
con.work = []
C._cwd_pending_tick()
check(len(closed) == 1 and LID not in C.cwd_pending, "tick when idle closes the console")

# --- idle console closes at once
C.consoles[LID] = con
d = B.session_overrides()
for k in (LID, U):                                   # modelsticky: records are written under the bare transcript uuid (read under any alias)
    (d.get(k) or {}).pop("cwd", None)
B.write_json(B.OVERRIDES_FILE, d)
reload()
closed.clear()
code, obj = B.change_session_cwd(LID, str(N))
check(code == 200 and obj["route"] == "restart" and len(closed) == 1, "idle: console closed right away")

# --- persistence: new "process" = drop every cache, files are re-read
reload()
check(B.all_sessions()[LID]["cwd"] == str(os.path.normpath(N)), "listing shows the new folder (override) after cache drop")
check(json.loads(B.OVERRIDES_FILE.read_text(encoding="utf-8"))[U]["cwd"] == str(os.path.normpath(N)), "override is on disk")
check(B.change_session_cwd(LID, str(N))[1].get("route") == "unchanged", "same folder again: unchanged")

# --- the console start takes the folder from the listing
check(C.app_sessions()[LID]["cwd"] == str(os.path.normpath(N)), "console reads cwd for the next start from the same listing")

# --- an app card keeps its old cwd in the app record: the override wins
sess_dir = APP / "claude-code-sessions" / "acc" / "org"
sess_dir.mkdir(parents=True, exist_ok=True)
L2 = "local_bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
U2 = "3b2c3d4e-0000-4000-8000-00000000abcd"
(sess_dir / (L2 + ".json")).write_text(json.dumps({"sessionId": L2, "cliSessionId": U2, "title": "app one", "cwd": str(A)}), encoding="utf-8")
(proj / (U2 + ".jsonl")).write_text(rec("user", A, "u1") + "\n", encoding="utf-8")
reload()
check(B.all_sessions()[L2]["cwd"] == str(A), "app card reports its record cwd")
check(B.change_session_cwd(L2, str(N))[0] == 200, "change for an app card")
reload()
check(B.all_sessions()[L2]["cwd"] == str(os.path.normpath(N)), "app card: override wins after a restart")

# --- transcript continued in another folder (what Claude Code writes after --resume from the new cwd): newest cwd wins, small and big files
U3 = "4b2c3d4e-0000-4000-8000-00000000abcd"
lines = [rec("user", A, "u1"), rec("assistant", A, "a1"), rec("user", N, "u2"), rec("assistant", N, "a2")]
(proj / (U3 + ".jsonl")).write_text("\n".join(lines) + "\n", encoding="utf-8")
U4 = "5b2c3d4e-0000-4000-8000-00000000abcd"
pad = [json.dumps({"type": "progress", "uuid": "p%d" % i, "cwd": str(A), "data": "x" * 900}) for i in range(1500)]       # > 1.3 MB: head + tail path   # basis: 1500 x ~930 B = ~1.4 MB > HEAD_BYTES + TAIL_BYTES of bridge_service.py, the size where head+tail reading starts
(proj / (U4 + ".jsonl")).write_text("\n".join([rec("user", A, "u1")] + pad + [rec("assistant", N, "a2")]) + "\n", encoding="utf-8")
reload()
al = B.all_sessions()
check(al["cli_" + U3]["cwd"] == str(N), "small transcript continued in N reports N")
check(al["cli_" + U4]["cwd"] == str(N), "big transcript continued in N reports N")

check('"/session_cwd", "/iface/send"' in (HERE / "bridge_service.py").read_text(encoding="utf-8"), "POST /session_cwd is in the route whitelist")
print("FAILED: %d" % len(FAILS) if FAILS else "OK: all checks passed")
sys.exit(1 if FAILS else 0)
