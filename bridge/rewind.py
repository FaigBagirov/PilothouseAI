"""Rewind of files, like Claude Code's checkpoints (Esc Esc / /rewind -> "restore code and conversation").

Claude Code keeps, for every real user prompt, a `file-history-snapshot` record in the session's history file (.jsonl):
    {"type": "file-history-snapshot", "messageId": <uuid of the user message>, "isSnapshotUpdate": false,
     "snapshot": {"trackedFileBackups": {<path>: {"backupFileName": "<sha256(path)[:16]>@v<N>" | null, "version": N, "realParentDir": ...}}}}
and the copies themselves in <config dir>/file-history/<session id>/<backupFileName>. The snapshot of a message = the state of every file that was
tracked up to then (a tracked file is one that the Edit / Write / NotebookEdit tools changed) at the moment the message arrived;
backupFileName null = the file did not exist then. A file that became tracked LATER is not in that snapshot: its state is the first version
`<hash>@v1` (the copy made just before its first edit; there is none when the file did not exist -> the file is deleted).
Checkpoints exist only for processes started with CLAUDE_CODE_ENABLE_SDK_FILE_CHECKPOINTING=1 (the console processes of this bridge are; the
desktop app and the terminal CLI do it themselves). The file layout matches what the CLI's own `rewind_files` control request restores.

Not tracked (said to the user): files changed by Bash commands, by other programs, and files edited before checkpointing started.
A restore first copies every file it is about to change into <state>/rewind_backups/<session>-<stamp>/ (with a manifest), so it can be undone.
Only the session's OWN files are ever restored: a file this session's tools did not change after the chosen point ("foreign": edited by another
session, a person, a program or a commit) is listed for information and refused by apply().
Pure functions, standard library only.
"""
import atomicio
import hashlib
import json
import os
import re
import shutil
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

EDIT_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")
FORBIDDEN_DIRS = {".git", ".ssh", ".aws", ".gnupg"}
_DENIED = re.compile(r"doesn't want to proceed|permission (?:was |has been )?denied|was rejected|<tool_use_error>", re.I)
EXTERNAL_MARGIN = 3.0       # seconds: a file whose mtime is later than Claude's last edit by more than this was changed by someone else


def _ts(s):
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp()
    except (ValueError, TypeError):
        return None


def full_path(key, entry):
    """Absolute path of a tracked file. An absolute key is the path. A relative key is relative to the session's working folder (".claude/STATUS.md"), while
    realParentDir is the folder that already CONTAINS the file (.../website-nep/.claude): the file is realParentDir + the last part of the key
    (joining the whole key to realParentDir gave .../.claude/.claude/STATUS.md, a file that never existed). No realParentDir -> None."""
    if os.path.isabs(key):
        return os.path.normpath(key)
    d = (entry or {}).get("realParentDir")
    name = re.split(r"[\\/]", key.rstrip("\\/"))[-1] if key else ""
    return os.path.normpath(os.path.join(d, name)) if d and name else None


def history_dirs(cli_id, user_home, acc_root=None, default_dir=None):
    """Folders <config dir>/file-history/<session> that exist: the default profile and the extra account profiles."""
    out = []
    base = [Path(default_dir) if default_dir else Path(user_home) / ".claude"]
    root = Path(acc_root) if acc_root else Path(user_home) / ".claude-acc"
    try:
        base += [p for p in root.iterdir() if p.is_dir()]
    except OSError:
        pass
    for b in base:
        d = b / "file-history" / cli_id
        if d.is_dir():
            out.append(d)
    return out


def parse(path):
    """-> {"snaps": {messageId: {key: entry}}, "order": [messageId in file order], "recs": {uuid: (parent, type, side, index)}, "touch": {path: ts of the last result of an edit}}.
    An Edit / Write / NotebookEdit call counts as the session's edit only when its tool_result exists, is not an error and is not a permission
    denial: a denied, failed or unanswered call did not change the file, so it must not make someone else's change look like the session's own."""
    snaps, order, recs, touch, pending, edits, created, side_edits = {}, [], {}, {}, {}, [], set(), []
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for i, line in enumerate(f):
            if not line.startswith("{"):
                continue
            try:
                o = json.loads(line)
            except ValueError:
                continue
            t = o.get("type")
            if t == "file-history-snapshot":
                mid = o.get("messageId")
                if mid:
                    if mid not in snaps:
                        order.append(mid)
                    snaps[mid] = dict((o.get("snapshot") or {}).get("trackedFileBackups") or {})
                continue
            u = o.get("uuid")
            if u:
                recs[u] = (o.get("parentUuid") or o.get("logicalParentUuid"), t, bool(o.get("isSidechain")), i)
            c = (o.get("message") or {}).get("content")
            if not isinstance(c, list):
                continue
            side = bool(o.get("isSidechain"))            # a sub-agent's edits: not restored from the main flow, but they ARE this session's work
            for b in c:
                if not isinstance(b, dict):
                    continue
                if t == "assistant" and b.get("type") == "tool_use" and b.get("name") in EDIT_TOOLS:
                    p = (b.get("input") or {}).get("file_path") or (b.get("input") or {}).get("notebook_path")
                    if p and b.get("id"):                    # counted only when its result says it was done (below)
                        pending[b.get("id")] = (i, os.path.normpath(p), b.get("name"), side)
                elif t == "user" and b.get("type") == "tool_result" and b.get("tool_use_id") in pending:
                    tid = b.get("tool_use_id")
                    idx, p, name, was_side = pending.pop(tid)
                    rc = b.get("content")
                    rc = rc if isinstance(rc, str) else " ".join(x.get("text", "") for x in rc if isinstance(x, dict)) if isinstance(rc, list) else ""
                    if b.get("is_error") or _DENIED.search(rc[:400]):
                        continue                             # denied / failed: the session did NOT change the file, it is not "own"
                    if was_side:
                        side_edits.append((idx, p))
                        continue
                    edits.append((idx, p, name, tid))
                    if "created successfully" in rc[:120]:
                        created.add(tid)
                    ts = _ts(o.get("timestamp"))
                    if ts:
                        ncp = os.path.normcase(p)
                        touch[ncp] = max(ts, touch.get(ncp, 0))
    return {"snaps": snaps, "order": order, "recs": recs, "touch": touch, "edits": edits, "created": created, "side_edits": side_edits}


def _ancestors(recs, uuid_):
    seen, cur = [], uuid_
    while cur and cur in recs and cur not in seen:
        seen.append(cur)
        cur = recs[cur][0]
    return seen


def checkpoint_for(P, uuid_, mode):
    """The user message whose snapshot describes the wanted state: mode "before" = the message itself (state when it arrived); mode "after" = the
    first real prompt that follows the message on the same branch (state when it arrived), None when nothing follows."""
    if mode == "before":
        return uuid_ if uuid_ in P["snaps"] else None
    recs = P["recs"]
    if uuid_ not in recs:
        return None
    best = None
    for mid in P["order"]:
        if mid in recs and recs[mid][3] > recs[uuid_][3] and uuid_ in _ancestors(recs, mid):
            if best is None or recs[mid][3] < recs[best][3]:
                best = mid
    return best


def _hash(key):
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


def _backup_file(fh_dirs, name):
    for d in fh_dirs:
        p = d / name
        if p.is_file():
            return p
    return None


def _git_commit_time(path):
    """-> (unix time of the last git commit that touched the file | None, problem | None). Not a repository / untracked / no git -> (None, None)."""
    d = os.path.dirname(path)
    if not os.path.isdir(d):
        return None, None
    try:
        r = subprocess.run(["git", "-C", d, "log", "-1", "--format=%ct", "--", os.path.basename(path)], capture_output=True, text=True, timeout=5,
                           creationflags=0x08000000 if os.name == "nt" else 0)
    except FileNotFoundError:
        return None, None
    except subprocess.TimeoutExpired:
        return None, "git did not answer in 5 s"
    out = r.stdout.strip()
    return (int(out), None) if r.returncode == 0 and out.isdigit() else (None, None)


def plan(P, mid, fh_dirs):
    """Changes needed to bring the tracked files back to the state at message `mid`:
    [{"path", "action": "restore"|"delete"|"create"|"unavailable", "src": Path|None, "foreign": bool, "external": bool, "external_why", "reason"}]; files that already match are left out.
    "foreign" = this session's tools did NOT change the file after `mid`: it differs from the checkpoint because of other sessions, programs or commits
    (without this rule a rewind would offer to overwrite files that other sessions had edited since). Foreign files are listed but never restored. "external" (only for the session's own files) = the file changed after the session's last edit of it
    (file time newer, or a git commit newer): restoring it needs an explicit confirmation too."""
    snap = P["snaps"].get(mid)
    if snap is None:
        return None
    keys = {}
    for s in P["snaps"].values():
        for k, e in s.items():
            keys.setdefault(k, e)
    # files this session's own Edit / Write / NotebookEdit calls (also a sub-agent's) changed after the message; None = the message is not in the record list: nothing is known
    sess_after = None
    if mid in P["recs"]:
        at = P["recs"][mid][3]
        sess_after = {os.path.normcase(os.path.normpath(pth)) for (idx, pth, _n, _t) in P["edits"] if idx > at}
        sess_after |= {os.path.normcase(os.path.normpath(pth)) for (idx, pth) in P.get("side_edits", []) if idx > at}
    # files that the tools changed AFTER this message but that no later snapshot lists yet (the last turn): known from the Edit / Write calls themselves
    later = {}
    if mid in P["recs"]:
        for (idx, pth, name, tid) in P["edits"]:
            if idx > P["recs"][mid][3] and os.path.normcase(pth) not in {os.path.normcase(full_path(k, e) or "") for k, e in keys.items()}:
                later.setdefault(os.path.normcase(pth), (pth, name == "Write" and tid in P["created"]))
    items = []
    for ncp, (pth, was_created) in later.items():
        parts = {x.lower() for x in Path(pth).parts}
        if parts & FORBIDDEN_DIRS or Path(pth).name.lower().startswith(".env") or not os.path.isabs(pth):
            continue
        src = _backup_file(fh_dirs, _hash(pth) + "@v1")
        if src is None and not was_created:
            items.append({"path": pth, "action": "unavailable", "src": None, "external": False, "reason": "no backup copy of its first version"})
            continue
        exists = os.path.isfile(pth)
        if src is None:
            if exists:
                items.append({"path": pth, "action": "delete", "src": None})
            continue
        try:
            same = exists and Path(pth).read_bytes() == src.read_bytes()
        except OSError:
            same = False
        if not same:
            items.append({"path": pth, "action": "restore" if exists else "create", "src": src})
    for key, e0 in keys.items():
        e = snap.get(key)
        p = full_path(key, e or e0)
        if not p:
            continue
        parts = {x.lower() for x in Path(p).parts}
        if parts & FORBIDDEN_DIRS or Path(p).name.lower().startswith(".env"):
            items.append({"path": p, "action": "unavailable", "src": None, "external": False, "reason": "protected path"})
            continue
        if e is not None:
            bf = e.get("backupFileName")
            src = _backup_file(fh_dirs, bf) if bf else None
            want_absent = not bf
            if bf and src is None:
                items.append({"path": p, "action": "unavailable", "src": None, "external": False, "reason": "backup copy %s is missing" % bf})
                continue
        else:                                   # tracked only later: the copy made before its first edit, or it did not exist
            src = _backup_file(fh_dirs, _hash(key) + "@v1") or (_backup_file(fh_dirs, _hash(p) + "@v1") if p != key else None)
            want_absent = src is None
        exists = os.path.isfile(p)
        if want_absent:
            if exists:
                items.append({"path": p, "action": "delete", "src": None})
            continue
        try:
            same = exists and os.path.getsize(p) == src.stat().st_size and Path(p).read_bytes() == src.read_bytes()
        except OSError:
            same = False
        if not same:
            items.append({"path": p, "action": "restore" if exists else "create", "src": src})
    for it in items:
        ncp = os.path.normcase(os.path.normpath(it["path"]))
        it["foreign"] = sess_after is None or ncp not in sess_after
        it.setdefault("external", False)
        it["external_why"] = ""
        it.setdefault("reason", "")
        if it["foreign"] or it["action"] == "unavailable":
            continue
        t = P["touch"].get(ncp)                 # changed by someone else after Claude's last edit of it?
        try:
            if t and os.path.isfile(it["path"]) and os.path.getmtime(it["path"]) > t + EXTERNAL_MARGIN:
                it["external"], it["external_why"] = True, "file time is later than the session's last edit"
        except OSError:
            pass
        if t and not it["external"]:
            ct, problem = _git_commit_time(it["path"])
            if ct and ct > t + EXTERNAL_MARGIN:
                it["external"], it["external_why"] = True, "committed to git after the session's last edit"
            elif problem:
                it["external"], it["external_why"] = True, problem
    items.sort(key=lambda x: x["path"].lower())
    return items


def public(items):
    return [{"path": i["path"], "action": i["action"], "foreign": bool(i.get("foreign")), "external": bool(i["external"]),
             "external_why": i.get("external_why", ""), "reason": i.get("reason", "")} for i in items]


def apply(items, state_dir, label):
    """Backs up the current files, then restores / deletes / recreates. -> {"stamp", "dir", "done": n}. Raises OSError after undoing what was done.
    Items marked foreign (or without the mark: unknown origin) are refused with ValueError before anything is touched."""
    bad = [it["path"] for it in items if it.get("foreign") is not False and it["action"] != "unavailable"]
    if bad:
        raise ValueError("refused: %d file(s) were not changed by this session: %s" % (len(bad), "; ".join(bad[:5])))
    stamp = time.strftime("%Y%m%d-%H%M%S") + ("-%03d" % int(time.time() * 1000 % 1000))
    bdir = Path(state_dir) / "rewind_backups" / ("%s-%s" % (label, stamp))
    bdir.mkdir(parents=True, exist_ok=True)
    manifest = []
    for n, it in enumerate(items):
        if it["action"] == "unavailable":
            continue
        rec = {"path": it["path"], "backup": None, "after": None if it["action"] == "delete" else _sha(it["src"])}     # what the rewind leaves there
        if os.path.isfile(it["path"]):
            b = bdir / ("%03d_%s" % (n, Path(it["path"]).name))
            shutil.copy2(it["path"], b)
            rec["backup"] = b.name
        manifest.append(rec)
    (bdir / "manifest.json").write_text(json.dumps({"label": label, "stamp": stamp, "files": manifest}, ensure_ascii=False, indent=1), encoding="utf-8")
    done = []
    try:
        for it in items:
            if it["action"] == "unavailable":
                continue
            p = Path(it["path"])
            if it["action"] == "delete":
                p.unlink()
            else:
                p.parent.mkdir(parents=True, exist_ok=True)
                tmp = p.with_name(p.name + ".rewind-tmp")
                shutil.copyfile(it["src"], tmp)
                atomicio.replace_file(tmp, p)
            done.append(it)
    except OSError:
        undo_dir(bdir)
        raise
    return {"stamp": stamp, "dir": str(bdir), "done": len(done)}


def _sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def undo_conflicts(bdir):
    """Files of a backup folder that changed AFTER the rewind wrote them (the restarted session or someone else edited them since):
    putting the old copies back would destroy that newer work, so an undo must refuse. A manifest without the "after" record -> every file."""
    m = json.loads((Path(bdir) / "manifest.json").read_text(encoding="utf-8"))
    out = []
    for rec in m["files"]:
        p = Path(rec["path"])
        if "after" not in rec:
            out.append(rec["path"])
            continue
        try:
            now = _sha(p) if p.is_file() else None
        except OSError:
            now = "unreadable"
        if now != rec["after"]:
            out.append(rec["path"])
    return out


# Backups kept per session: the page offers "undo" only for the newest rewind; a few older ones stay for recovery by hand. A choice to bound the
# disk use (a transcript copy can be 100+ MB), not a measured value.
KEEP_TRANSCRIPT_COPIES = 5
KEEP_FILE_BACKUPS = 10


def _is_junction(p):
    f = getattr(os.path, "isjunction", None)
    return bool(f and f(p))


def prune(folder, prefix, keep, dirs):
    """Removes all but the `keep` newest entries named <prefix>... in `folder` (names carry a sortable timestamp after the prefix). -> number removed."""
    folder = Path(folder)
    try:
        found = sorted(p for p in folder.iterdir() if p.name.startswith(prefix) and not p.is_symlink() and not _is_junction(p)
                       and (p.is_dir() if dirs else p.is_file()))          # a link or junction is never followed or removed
    except OSError:
        return 0
    n = 0
    for p in found[:-keep] if keep > 0 else found:
        try:
            shutil.rmtree(p) if dirs else p.unlink()
            n += 1
        except OSError:
            pass
    return n


def undo_dir(bdir):
    """Puts every file of a backup folder back (a file the restore had created is removed again)."""
    bdir = Path(bdir)
    m = json.loads((bdir / "manifest.json").read_text(encoding="utf-8"))
    n = 0
    for rec in m["files"]:
        p = Path(rec["path"])
        if rec["backup"]:
            p.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(bdir / rec["backup"], p)
        elif p.is_file():
            p.unlink()
        n += 1
    return n


def find_backup(state_dir, label, stamp):
    d = Path(state_dir) / "rewind_backups" / ("%s-%s" % (label, stamp))
    return d if (d / "manifest.json").is_file() else None
