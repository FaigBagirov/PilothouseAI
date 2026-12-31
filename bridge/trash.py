"""Safe deletion of sessions for the bridge service: nothing is ever deleted here, only MOVED into a recoverable trash folder.

Layout:  <trash root>/<YYYY-MM-DD>/<project slug>/<cli id>[-HHMMSS]/
             manifest.json      original paths, title, time, own meta / overrides to put back, tombstone info
             <cli id>.jsonl     the transcript
             <cli id>/          the sibling folder (subagents, tool results), when it existed
             project/           the project folder, when the user chose to remove it too
Entry id (used by the page) = "<date>~<slug>~<dir name>". Permanent deletion needs confirm=True and exists only for trash entries.
Python standard library only.
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

MAX_MOVE_BYTES = 2 * 1024 ** 3          # a folder that has to be copied across drives (no cheap rename) must not be bigger than this
ENTRY_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}~[A-Za-z0-9._-]+~[A-Za-z0-9._-]+")


def _norm(p):
    try:
        return os.path.normcase(os.path.realpath(str(p))).rstrip("\\/")
    except OSError:
        return os.path.normcase(os.path.abspath(str(p))).rstrip("\\/")


def _inside(child, parent):
    c, p = _norm(child), _norm(parent)
    return c == p or c.startswith(p + os.sep)


def _git(cwd, *args, timeout=20):
    env = dict(os.environ, GIT_OPTIONAL_LOCKS="0")
    r = subprocess.run(["git", "-C", str(cwd)] + list(args), capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=timeout, env=env, stdin=subprocess.DEVNULL, creationflags=0x08000000)
    return r.returncode, (r.stdout or "").strip(), (r.stderr or "").strip()


def _size(path, cap):
    total = 0
    for root, _dirs, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
            if total > cap:
                return total
    return total


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def tree_digest(path):
    """{relative path: (size, sha256)} of a file (key '') or of every file under a folder; used to verify a copy before the original is removed."""
    path = str(path)
    if os.path.isfile(path):
        return {"": (os.path.getsize(path), _sha256(path))}
    out = {}
    for root, dirs, files in os.walk(path):
        for d in dirs:
            out[os.path.relpath(os.path.join(root, d), path) + os.sep] = (0, "")
        for f in files:
            fp = os.path.join(root, f)
            if os.path.islink(fp):
                out[os.path.relpath(fp, path)] = (-1, os.readlink(fp))
            else:
                out[os.path.relpath(fp, path)] = (os.path.getsize(fp), _sha256(fp))
    return out


def _move(src, dst):
    """Move a file or folder; a rename when possible (same volume), else copy + VERIFY (size + sha256 of every file) + remove the original
    (only after the copy was verified). A failed copy leaves the original untouched and removes the partial copy."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.rename(src, dst)
        return
    except OSError:
        pass
    try:
        if os.path.isdir(src):
            shutil.copytree(src, dst, symlinks=True)
        else:
            shutil.copy2(src, dst)
        if tree_digest(src) != tree_digest(dst):
            raise OSError("verification failed (size / sha256 differ)")
    except Exception as e:
        try:
            if os.path.isdir(dst) and not os.path.islink(dst):
                shutil.rmtree(dst)
            elif os.path.exists(dst):
                os.remove(dst)
        except OSError:
            pass
        raise OSError("copy across volumes failed, the original is untouched (%s)" % e)
    if os.path.isdir(src):
        try:
            shutil.rmtree(src)
        except OSError as e:
            raise OSError("copied and verified, but the original could not be removed (%s); the copy is kept" % e)
    else:
        os.remove(src)


class Trash:
    def __init__(self, root, projects, protected, own_paths, legacy_roots=()):
        self.root = Path(root)
        self.legacy = [Path(r) for r in legacy_roots if r and _norm(r) != _norm(root)]    # older trash folders (e.g. on C:): listed, restorable, purgeable
        self.projects = Path(projects)
        self.protected = [Path(p) for p in protected]
        self.own = [Path(p) for p in own_paths]          # folders that hold the running service / web server: never removed

    # ------------------------------------------------------------ folder safety
    def folder_option(self, cwd, own_cli_id, other_cwds, slug_dir):
        """(allowed, reason, kind) for the 'also delete the project folder' checkbox."""
        if not cwd:
            return False, "the session has no project folder", None
        p = Path(cwd)
        if not p.is_dir():
            return False, "the folder does not exist any more", None
        n = _norm(p)
        if os.path.dirname(n) == n or re.fullmatch(r"[a-z]:", n):
            return False, "this is a drive root", None
        for pr in self.protected:
            if _inside(pr, p):
                return False, "this is, or contains, the protected folder " + str(pr), None
        for o in self.own:
            if _inside(o, p):
                return False, "the running bridge / web interface lives inside this folder", None
        for oc in other_cwds:
            if oc and _inside(oc, p):
                return False, "another session uses this folder (or one inside it): " + str(oc), None
        if slug_dir and slug_dir.is_dir():
            others = [f.name for f in slug_dir.glob("*.jsonl") if f.stem != own_cli_id]
            if others:
                return False, "%d other transcript(s) of this folder exist in the CLI history" % len(others), None
        gitfile = p / ".git"
        try:
            if gitfile.is_file():                                   # a linked git worktree
                rc, out, err = _git(p, "status", "--porcelain")
                if rc != 0:
                    return False, "git status failed: " + err[:160], None
                if out:
                    return False, "the git worktree has uncommitted or untracked changes (%d entries); commit or remove them first" % len(out.splitlines()), None
                return True, "", "worktree"
            if gitfile.is_dir():                                    # a main checkout: only when clean and without linked worktrees
                rc, out, err = _git(p, "status", "--porcelain")
                if rc != 0 or out:
                    return False, "this is a git repository with changes or an unreadable state", None
                rc, out, err = _git(p, "worktree", "list", "--porcelain")
                if rc != 0 or out.count("worktree ") > 1:
                    return False, "this git repository has linked worktrees", None
                return True, "", "repo"
            rc, top, err = _git(p, "rev-parse", "--show-toplevel")
            if rc == 0 and top and _norm(top) != n:
                return False, "this folder is a part of the git repository " + top, None
        except Exception as e:
            return False, "git check failed: %s" % type(e).__name__, None
        try:
            if _size(p, MAX_MOVE_BYTES) > MAX_MOVE_BYTES:
                return False, "the folder is bigger than 2 GB: move it by hand", None
        except Exception:
            pass
        return True, "", "folder"

    # ------------------------------------------------------------ delete
    def delete(self, session, transcript, with_folder, extra):
        """Move the session's files. `session` = record, `transcript` = Path of <cli_id>.jsonl, `extra` = dict stored in the manifest
        (own meta, overrides, ...). Returns the manifest. The caller has already checked that nothing runs and that with_folder is allowed."""
        cli_id = session["cli_id"]
        now = time.localtime()
        day, hms = time.strftime("%Y-%m-%d", now), time.strftime("%H%M%S", now)
        slug = transcript.parent.name
        name = cli_id
        d = self.root / day / slug / name
        if d.exists():
            name = cli_id + "-" + hms
            d = self.root / day / slug / name
        d.mkdir(parents=True, exist_ok=False)
        items = []
        try:
            plan = [(transcript, d / transcript.name)]
            side = transcript.parent / cli_id
            if side.is_dir():
                plan.append((side, d / cli_id))
            if with_folder:
                plan.append((Path(session["cwd"]), d / "project"))
            for src, dst in plan:
                _move(src, dst)
                items.append({"orig": str(src), "trashed": str(dst)})
        except Exception:
            for it in reversed(items):                             # undo what was moved so far
                try:
                    _move(Path(it["trashed"]), Path(it["orig"]))
                except Exception:
                    pass
            raise
        manifest = {"id": "%s~%s~%s" % (day, slug, name), "deleted_at": time.time(), "local_id": session["local_id"], "cli_id": cli_id,
                    "title": session.get("title"), "cwd": session.get("cwd"), "last_activity": session.get("last_activity"),
                    "source": session.get("source"), "folder_removed": bool(with_folder), "items": items, "extra": extra or {}}
        if with_folder and extra and extra.get("folder_kind") == "worktree":
            rc, common, _e = _git(d / "project", "rev-parse", "--git-common-dir")
            if rc == 0 and common:
                main = os.path.dirname(os.path.normpath(common if os.path.isabs(common) else os.path.join(d / "project", common)))
                manifest["worktree_main"] = main
                _git(main, "worktree", "prune")                    # the moved folder is no longer a registered worktree
        (d / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
        return manifest

    # ------------------------------------------------------------ trash view
    def _dir(self, entry_id):
        if not ENTRY_RE.fullmatch(entry_id or ""):
            return None
        day, slug, name = entry_id.split("~")
        for root in [self.root] + self.legacy:
            d = root / day / slug / name
            if (d / "manifest.json").is_file():
                return d
        return None

    def listing(self):
        out = []
        for root in [self.root] + self.legacy:
            if not root.is_dir():
                continue
            for m in root.glob("*/*/*/manifest.json"):
                try:
                    o = json.loads(m.read_text(encoding="utf-8"))
                except Exception:
                    continue
                d = m.parent
                out.append({"id": "%s~%s~%s" % (d.parent.parent.name, d.parent.name, d.name), "title": o.get("title"), "cwd": o.get("cwd"),
                            "deleted_at": o.get("deleted_at"), "last_activity": o.get("last_activity"), "local_id": o.get("local_id"),
                            "folder_removed": bool(o.get("folder_removed")), "path": str(d), "legacy": root != self.root})
        out.sort(key=lambda r: r.get("deleted_at") or 0, reverse=True)
        return out

    def restore(self, entry_id):
        """Move everything back. Refuses (nothing changes) when an original path is occupied. Returns the manifest."""
        d = self._dir(entry_id)
        if not d:
            return 404, {"error": "unknown trash entry"}
        o = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
        busy = [it["orig"] for it in o["items"] if os.path.exists(it["orig"])]
        if busy:
            return 409, {"error": "cannot restore, the original place is occupied: " + "; ".join(busy)}
        moved = []
        try:
            for it in o["items"]:
                _move(d / Path(it["trashed"]).name, Path(it["orig"]))      # the entry may have been moved to another root / volume: use its own folder
                moved.append(it)
        except Exception as e:
            for it in reversed(moved):
                try:
                    _move(Path(it["orig"]), d / Path(it["trashed"]).name)
                except Exception:
                    pass
            return 500, {"error": "restore failed: %s" % e}
        if o.get("worktree_main") and o.get("cwd"):
            _git(o["worktree_main"], "worktree", "repair", o["cwd"])
        try:
            shutil.rmtree(d)
        except OSError:
            pass
        self._tidy(d)
        return 200, {"ok": True, "manifest": o}

    def purge(self, entry_id, confirm):
        d = self._dir(entry_id)
        if not d:
            return 404, {"error": "unknown trash entry"}
        if confirm is not True:
            return 400, {"error": "permanent deletion needs an explicit confirmation"}
        if not any(_inside(d, r) for r in [self.root] + self.legacy):
            return 400, {"error": "refused"}
        shutil.rmtree(d)
        self._tidy(d)
        return 200, {"ok": True}

    def _tidy(self, d):
        for parent in (d.parent, d.parent.parent):               # empty slug / day folders
            try:
                parent.rmdir()
            except OSError:
                break
