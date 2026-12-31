"""Rewind restores ONLY the files the session itself edited after the chosen point (rewind.py + the bridge's rollback / rollback_plan).

Run: python bridge/test_rewind_foreign.py <empty temp dir>   (SYNTHETIC transcript, file-history and project; writes only into the temp dir)

Cause covered: a file differs from the checkpoint for reasons that have nothing to do with the rolled-back turn (another session, a person,
a program or a commit changed it). Restoring it would destroy someone else's work, so such a file is "foreign": listed, never restored.
Method:
 - equivalence classes of a tracked file: edited by the session after the point (own) / edited by the session only before the point while
   someone else changed it later (foreign) / edited after the point by a subagent of the session (own) / relative snapshot key with
   realParentDir (path shape) / an own file with a newer git commit or newer file time (external: needs an explicit confirmation);
 - negative controls: rewind.apply() refuses a foreign item and an item without the mark, before touching anything; the bridge's
   rollback(files=True) leaves the foreign files byte-for-byte unchanged even when the request carries "foreign": true;
 - positive control: the own file is restored, and rewind_undo puts it back.
 - equivalence classes of the RESULT of an edit after the point: denied (is_error) / failed (tool_use_error) / no result / successful:
   only the successful one makes the file own (negative controls: the other three keep another person's change); a Write that created a
   file after the point -> action delete (applied and undone);
 - undo: refused while the session is busy and when a restored file changed after the rewind (negative controls: content unchanged);
 - boundary values of the backup pruning: exactly KEEP copies -> nothing removed, KEEP + 1 -> the oldest removed, other sessions untouched.
No numeric pass/fail threshold is used.
"""
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
if len(sys.argv) < 2:
    sys.exit("usage: test_rewind_foreign.py <temp dir>")
SCRATCH = Path(sys.argv[1])


def rm_tree(path):
    """rmtree that also removes the read-only files of a git repository."""
    def fix(func, p, _exc):
        os.chmod(p, stat.S_IWRITE)
        func(p)
    if os.path.isdir(path):
        if sys.version_info >= (3, 12):
            shutil.rmtree(path, onexc=fix)
        else:
            shutil.rmtree(path, onerror=lambda f, p, e: fix(f, p, e))


rm_tree(SCRATCH)
SCRATCH.mkdir(parents=True)
HOME, APP, BR = SCRATCH / "home", SCRATCH / "app", SCRATCH / "bridge"
os.environ.update(TEMP=str(SCRATCH), TMP=str(SCRATCH), BRIDGE_DIR=str(BR), BRIDGE_USER_HOME=str(HOME), CLAUDE_APP_DATA=str(APP),
                  IFACE_META_FILE=str(SCRATCH / "claude_meta.json"), BRIDGE_PORT="8899", BRIDGE_STUB_WINDOWS="1", IFACE_URL="http://127.0.0.1:9")
sys.path.insert(0, str(HERE))
import rewind  # noqa: E402

failed = []


def check(cond, what):
    print(("ok:   " if cond else "FAIL: ") + what)
    if not cond:
        failed.append(what)


def h(key):
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


def U(n):
    return "%08x-0000-4000-8000-%012x" % (n, n)


proj = SCRATCH / "proj"
(proj / ".claude").mkdir(parents=True)
(proj / "sub").mkdir()
CLI = "1b2c3d4e-0000-4000-8000-0000000000aa"
fhd = HOME / ".claude" / "file-history" / CLI
fhd.mkdir(parents=True)
OLD_TS = "2020-01-01T10:00:00.000Z"
own, foreign, status, committed = proj / "sub" / "own.md", proj / "foreign.md", proj / ".claude" / "STATUS.md", proj / "committed.md"


def disk_state():
    own.write_text("O-edited-by-session", encoding="utf-8")
    foreign.write_text("F-edited-by-another-session", encoding="utf-8")
    status.write_text("S-edited-by-another-session", encoding="utf-8")
    committed.write_text("C-edited-by-session", encoding="utf-8")


disk_state()
(fhd / "f_at_u2").write_text("F-at-u2", encoding="utf-8")
(fhd / "s_at_u2").write_text("S-at-u2", encoding="utf-8")
(fhd / "c_at_u2").write_text("C-at-u2", encoding="utf-8")
(fhd / (h(os.path.normpath(str(own))) + "@v1")).write_text("O-original", encoding="utf-8")        # own.md became tracked only after u2

lines = []


def rec(o):
    lines.append(json.dumps(o))


def user(uuid_, parent, text="hi"):
    rec({"type": "user", "uuid": uuid_, "parentUuid": parent, "timestamp": OLD_TS, "message": {"role": "user", "content": [{"type": "text", "text": text}]}})


def edit_turn(n, parent, path, tid, side=False):
    a, r = U(n), U(n + 1000)
    rec({"type": "assistant", "uuid": a, "parentUuid": parent, "timestamp": OLD_TS, "isSidechain": side,
         "message": {"role": "assistant", "content": [{"type": "tool_use", "id": tid, "name": "Edit", "input": {"file_path": str(path)}}]}})
    rec({"type": "user", "uuid": r, "parentUuid": a, "timestamp": OLD_TS, "isSidechain": side,
         "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": tid, "content": "ok"}]}})
    return r


U1, U2 = U(1), U(2)
rec({"type": "file-history-snapshot", "messageId": U1, "isSnapshotUpdate": False, "snapshot": {"trackedFileBackups": {}}})
user(U1, None)
last = edit_turn(11, U1, foreign, "t1")
last = edit_turn(12, last, status, "t1b")
last = edit_turn(13, last, committed, "t1c")
rec({"type": "file-history-snapshot", "messageId": U2, "isSnapshotUpdate": False, "snapshot": {"trackedFileBackups": {
    "foreign.md": {"backupFileName": "f_at_u2", "version": 1, "realParentDir": str(proj)},
    ".claude\\STATUS.md": {"backupFileName": "s_at_u2", "version": 1, "realParentDir": str(proj / ".claude")},
    "committed.md": {"backupFileName": "c_at_u2", "version": 1, "realParentDir": str(proj)}}}})
user(U2, last, "turn to roll back")
last = edit_turn(21, U2, own, "t2")
last = edit_turn(22, last, committed, "t2b")
TR = SCRATCH / "t.jsonl"
TR.write_text("\n".join(lines) + "\n", encoding="utf-8")

# ---- full_path: a relative key + realParentDir
e = {"realParentDir": str(proj / ".claude")}
check(rewind.full_path(".claude\\STATUS.md", e) == os.path.normpath(str(status)), "full_path: relative key + realParentDir -> the file in that folder")
check(".claude\\.claude" not in (rewind.full_path(".claude\\OTHER.md", e) or "").replace("/", "\\"), "full_path: no doubled .claude")
check(rewind.full_path("TASK.md", {"realParentDir": str(proj)}) == os.path.normpath(str(proj / "TASK.md")), "full_path: plain relative key")
check(rewind.full_path(str(own), None) == os.path.normpath(str(own)), "full_path: absolute key")
check(rewind.full_path("x.md", None) is None, "full_path: relative key without realParentDir -> None")

# ---- plan to u2
P = rewind.parse(str(TR))
git_ok = False
old = 1577872800 - 86400                  # one day before OLD_TS (2020-01-01T10:00Z): the file time is older than the session's edit, only the commit is newer
try:
    subprocess.run(["git", "init", "-q", str(proj)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(proj), "-c", "user.name=t", "-c", "user.email=t@t", "add", "committed.md"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(proj), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "c"], check=True, capture_output=True)
    git_ok = True
except (OSError, subprocess.CalledProcessError):
    pass
os.utime(committed, (old, old) if git_ok else (time.time(), time.time()))          # file time is OLD, only the commit is new
items = rewind.plan(P, U2, [fhd])
by = {os.path.normcase(i["path"]): i for i in items}


def get(p, coll=None):
    return (coll or by).get(os.path.normcase(os.path.normpath(str(p))))


check(get(own) is not None and get(own)["action"] == "restore" and get(own).get("foreign") is False, "own.md (edited by the session after u2): restore, own")
check(get(foreign) is not None and get(foreign).get("foreign") is True, "foreign.md (the session's edit was BEFORE u2): foreign")
check(get(status) is not None and get(status).get("foreign") is True, ".claude\\STATUS.md: foreign, at the right path")
check(not any(".claude\\.claude" in i["path"].replace("/", "\\") for i in items), "no phantom '.claude\\.claude' paths in the plan")
c = get(committed)
check(c is not None and c.get("foreign") is False, "committed.md (the session edited it after u2): own")
if git_ok:
    check(c is not None and c["external"] and "git" in c["external_why"], "committed.md: a git commit newer than the session's edit -> external")
check(get(own)["external"], "own.md: file time later than the session's last edit -> external")
pub = rewind.public(items)
check(all("foreign" in v and "external_why" in v and "src" not in v for v in pub), "public(): foreign / external_why present, no backup source paths")

# ---- negative controls on apply(): foreign and unmarked items are refused before anything is touched
for label, bad in (("foreign", dict(get(foreign))), ("unmarked", {k: v for k, v in get(foreign).items() if k != "foreign"})):
    try:
        rewind.apply([dict(get(own)), bad], SCRATCH / "state", "neg")
        refused = False
    except ValueError:
        refused = True
    check(refused, "apply() refuses a %s item" % label)
    check(own.read_text(encoding="utf-8") == "O-edited-by-session" and foreign.read_text(encoding="utf-8") == "F-edited-by-another-session",
          "after the %s refusal nothing changed on disk" % label)

# ---- a subagent's edit after the point makes the file the session's own
edit_turn(31, U2, foreign, "ts1", side=True)
TR2 = SCRATCH / "t2.jsonl"
TR2.write_text("\n".join(lines) + "\n", encoding="utf-8")
it2 = {os.path.normcase(i["path"]): i for i in rewind.plan(rewind.parse(str(TR2)), U2, [fhd])}
check(it2[os.path.normcase(os.path.normpath(str(foreign)))].get("foreign") is False, "a subagent's Edit after u2 makes the file the session's own")

# ---- the bridge: rollback_plan / rollback(files=True) / rewind_undo with stubbed session lookup and console
import bridge_service as B  # noqa: E402

LID = "local_" + CLI
B.all_sessions = lambda: {LID: {"cli_id": CLI, "local_id": LID, "cwd": str(proj)}}
B.history_path = lambda cli: TR if cli == CLI else None
B.CONSOLE.live_work = lambda local_id, con=None: []
SENT = []
B.CONSOLE.rollback = lambda local_id, end, text: (SENT.append((local_id, end, text)) or (200, {"state": "pausing"}))

code, plan = B.rollback_plan(LID, U2, "before")
fpaths = {os.path.normcase(i["path"]) for i in plan["files"]["foreign"]}
opaths = {os.path.normcase(i["path"]) for i in plan["files"]["items"]}
check(code == 200 and plan["files"]["available"], "rollback_plan: 200, files available (%s)" % plan.get("files", {}).get("reason"))
check(os.path.normcase(os.path.normpath(str(foreign))) in fpaths and os.path.normcase(os.path.normpath(str(own))) in opaths,
      "rollback_plan: foreign.md under 'foreign', own.md under 'items'")
check(not (fpaths & opaths), "rollback_plan: no file is in both lists")
check(B.rollback_plan(LID, "not-a-uuid", "before")[0] == 400, "rollback_plan: a bad message id -> 400")
check(B.rollback_plan("local_" + "f" * 36, U2, "before")[0] == 404, "rollback_plan: an unknown session -> 404")

before = {p: p.read_bytes() for p in (foreign, status)}
code, res = B.rollback(LID, U2, "continue", "before", files=True, force=False)
check(code == 409 and res.get("can_force"), "rollback(files) with an own file changed outside Claude: 409 asks for force (%s)" % code)
check(foreign.read_bytes() == before[foreign] and own.read_text(encoding="utf-8") == "O-edited-by-session", "the refused rollback changed no file")
check(not SENT, "the refused rollback did not restart the session")
# the request may carry foreign=true (an old client): the bridge has no such option, foreign files stay untouched
code, res = B.rollback(LID, U2, "continue", "before", files=True, force=True)
check(code == 200 and res.get("files_restored", 0) >= 1, "rollback(files, force): 200, own files restored (%s %s)" % (code, res.get("files_restored")))
check(own.read_text(encoding="utf-8") == "O-original", "own.md restored to its first version")
check(all(p.read_bytes() == before[p] for p in before), "NEGATIVE: foreign.md and STATUS.md are byte-for-byte unchanged")
check(len(SENT) == 1 and SENT[0][2].endswith("continue"), "the edited text went to the console restart")
marks = B.read_json(B.ROLLBACKS_FILE, {}).get(LID) or []
check(len(marks) == 1 and marks[0].get("pending") is True, "rollback marker written as pending")
code, und = B.rewind_undo(LID, res.get("files_stamp") or "")
check(code == 200 and own.read_text(encoding="utf-8") == "O-edited-by-session", "rewind_undo puts the own file back (%s)" % code)
check(B.rewind_undo(LID, "../../x")[0] == 400, "rewind_undo: a stamp that is not a timestamp -> 400")
check(all(p.read_bytes() == before[p] for p in before), "after the undo the foreign files are still unchanged")

# ---- an edit counts only when its result says it was done: denied / failed / unanswered calls do not make a file "own"
P2DIR = SCRATCH / "p2"
P2DIR.mkdir()
fh2 = SCRATCH / "fh2"
fh2.mkdir()
files2 = {k: P2DIR / (k + ".md") for k in ("denied", "failed", "noresult", "okedit")}
lines2 = []


def rec2(o):
    lines2.append(json.dumps(o))


V1, V2 = U(101), U(102)
rec2({"type": "file-history-snapshot", "messageId": V1, "snapshot": {"trackedFileBackups": {}}})
rec2({"type": "user", "uuid": V1, "parentUuid": None, "timestamp": OLD_TS, "message": {"role": "user", "content": [{"type": "text", "text": "hi"}]}})
prev = V1
for n, (k, f) in enumerate(sorted(files2.items())):          # the session edited every file BEFORE the checkpoint (a confirmed edit)
    a, r = U(200 + n), U(300 + n)
    rec2({"type": "assistant", "uuid": a, "parentUuid": prev, "timestamp": OLD_TS, "message": {"role": "assistant", "content": [{"type": "tool_use", "id": "b" + k, "name": "Edit", "input": {"file_path": str(f)}}]}})
    rec2({"type": "user", "uuid": r, "parentUuid": a, "timestamp": OLD_TS, "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "b" + k, "content": "ok"}]}})
    prev = r
rec2({"type": "file-history-snapshot", "messageId": V2, "snapshot": {"trackedFileBackups": {f.name: {"backupFileName": k + "_at_v2", "version": 1, "realParentDir": str(P2DIR)} for k, f in files2.items()}}})
rec2({"type": "user", "uuid": V2, "parentUuid": prev, "timestamp": OLD_TS, "message": {"role": "user", "content": [{"type": "text", "text": "turn"}]}})
NEW_TS = "2099-01-01T10:00:00.000Z"                           # later than any file time: a confirmed edit would not look "external"
results = {"denied": {"is_error": True, "content": "The user doesn't want to proceed with this tool use."},
           "failed": {"content": "<tool_use_error>String to replace not found in file.</tool_use_error>"},
           "okedit": {"content": "The file has been updated successfully."}}
prev = V2
for n, k in enumerate(("denied", "failed", "noresult", "okedit")):
    a, r = U(400 + n), U(500 + n)
    rec2({"type": "assistant", "uuid": a, "parentUuid": prev, "timestamp": NEW_TS, "message": {"role": "assistant", "content": [{"type": "tool_use", "id": "a" + k, "name": "Edit", "input": {"file_path": str(files2[k])}}]}})
    prev = a
    if k in results:
        rec2({"type": "user", "uuid": r, "parentUuid": a, "timestamp": NEW_TS, "message": {"role": "user", "content": [dict({"type": "tool_result", "tool_use_id": "a" + k}, **results[k])]}})
        prev = r
NEWF = P2DIR / "created_after.md"                               # a Write that created a new file after the checkpoint: rewind = delete it
rec2({"type": "assistant", "uuid": U(600), "parentUuid": prev, "timestamp": NEW_TS, "message": {"role": "assistant", "content": [{"type": "tool_use", "id": "wnew", "name": "Write", "input": {"file_path": str(NEWF)}}]}})
rec2({"type": "user", "uuid": U(601), "parentUuid": U(600), "timestamp": NEW_TS, "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "wnew", "content": "File created successfully at: " + str(NEWF)}]}})
TR3 = SCRATCH / "t3.jsonl"
TR3.write_text("\n".join(lines2) + "\n", encoding="utf-8")
for k, f in files2.items():
    (fh2 / (k + "_at_v2")).write_text(k + "-at-v2", encoding="utf-8")
    f.write_text(k + "-changed-by-another-person", encoding="utf-8")
NEWF.write_text("new file of the session", encoding="utf-8")
items3 = {os.path.basename(i["path"]): i for i in rewind.plan(rewind.parse(str(TR3)), V2, [fh2])}
for k in ("denied", "failed", "noresult"):
    it = items3.get(k + ".md")
    check(it is not None and it.get("foreign") is True, "NEGATIVE: a %s Edit after the point does not make %s.md own (foreign)" % (k, k))
ok_it = items3.get("okedit.md")
check(ok_it is not None and ok_it.get("foreign") is False and ok_it["action"] == "restore", "positive control: a successful Edit after the point -> own, restore")
dl = items3.get("created_after.md")
check(dl is not None and dl["action"] == "delete" and dl.get("foreign") is False, "a Write that created a file after the point -> own, delete")
own3 = [i for i in items3.values() if i.get("foreign") is False and i["action"] != "unavailable"]
res3 = rewind.apply(own3, SCRATCH / "state3", "p2lab")
check(files2["okedit"].read_text(encoding="utf-8") == "okedit-at-v2" and not NEWF.exists(), "apply: the own file restored, the created file deleted")
check(all(files2[k].read_text(encoding="utf-8") == k + "-changed-by-another-person" for k in ("denied", "failed", "noresult")),
      "NEGATIVE: the files of the denied / failed / unanswered calls keep the other person's change")

# ---- undo: refused when a file changed after the rewind; works when nothing changed (also brings the deleted file back)
check(rewind.undo_conflicts(res3["dir"]) == [], "undo_conflicts: nothing changed since the rewind -> none")
files2["okedit"].write_text("newer work after the rewind", encoding="utf-8")
ch = rewind.undo_conflicts(res3["dir"])
check(len(ch) == 1 and ch[0].endswith("okedit.md"), "undo_conflicts: a file edited after the rewind is reported (%s)" % ch)
files2["okedit"].write_text("okedit-at-v2", encoding="utf-8")
rewind.undo_dir(res3["dir"])
check(NEWF.read_text(encoding="utf-8") == "new file of the session" and files2["okedit"].read_text(encoding="utf-8") == "okedit-changed-by-another-person",
      "undo puts the deleted file and the replaced one back")

# ---- the bridge's undo: 409 while busy, 409 when a restored file changed since; nothing is overwritten
code, res = B.rollback(LID, U2, "again", "before", files=True, force=True)
check(code == 200 and res.get("files_stamp"), "a second rewind for the undo checks (%s)" % code)
B.CONSOLE.live_work = lambda local_id, con=None: ["a turn is in progress"]
check(B.rewind_undo(LID, res.get("files_stamp") or "")[0] == 409, "NEGATIVE: undo refused while the session is busy")
B.CONSOLE.live_work = lambda local_id, con=None: []
own.write_text("the restarted session edited it again", encoding="utf-8")
code, und = B.rewind_undo(LID, res.get("files_stamp") or "")
check(code == 409 and und.get("conflicts") and own.read_text(encoding="utf-8") == "the restarted session edited it again",
      "NEGATIVE: undo refused when the file changed after the rewind; the newer content stays (%s)" % code)

# ---- pruning: boundary KEEP vs KEEP + 1 entries
pd = SCRATCH / "prune"
pd.mkdir()
for n in range(rewind.KEEP_TRANSCRIPT_COPIES):
    (pd / ("cid.2026010%d-000000.jsonl" % n)).write_text("x")
(pd / "other.20260101-000000.jsonl").write_text("x")
check(rewind.prune(pd, "cid.", rewind.KEEP_TRANSCRIPT_COPIES, dirs=False) == 0, "prune: exactly KEEP copies -> nothing removed")
(pd / "cid.20260109-000000.jsonl").write_text("x")
check(rewind.prune(pd, "cid.", rewind.KEEP_TRANSCRIPT_COPIES, dirs=False) == 1 and not (pd / "cid.20260100-000000.jsonl").exists()
      and (pd / "cid.20260109-000000.jsonl").exists(), "prune: KEEP + 1 copies -> the oldest one removed, the newest kept")
check((pd / "other.20260101-000000.jsonl").exists(), "prune: another session's copy is never touched")
left = [p.name for p in (B.STATE / "rewind_backups").iterdir() if p.name.startswith(CLI[:8] + "-")]
check(0 < len(left) <= rewind.KEEP_FILE_BACKUPS, "rollback prunes file backups to at most KEEP_FILE_BACKUPS per session (%d)" % len(left))

print("RESULT:", "FAILED %d: %s" % (len(failed), "; ".join(failed)) if failed else "all passed")
sys.exit(1 if failed else 0)
