"""Race-safe access to small JSON side files that SEVERAL processes read-modify-write (claude_meta.json: the web page, the bridge
service and the `interface` MCP tools of every console session all change it; claude_live_prefs.json: every open page).

The same file lives in web/ and bridge/ (bridge/test_metafile.py checks that the two copies are identical).

  with metafile.locked(path):                 # one writer at a time: threads of this process + other processes (lock file path+".lock")
      d = metafile.load(path, strict=True)    # strict: a file that exists but cannot be read raises instead of looking empty
      ...change d...
      metafile.save(path, d)                  # atomic: unique temp file, os.replace (retried while a reader holds the file)

Why: without it a failed read looked like "no groups at all" and the next save wrote that emptiness over the owner's groups;
two processes saving at the same moment lost one of the changes; os.replace on Windows fails while another process has the file open.
"""
import atomicio
import json
import os
import re
import shutil
import sys
import threading
import time

_state_guard = threading.Lock()
_locks = {}          # path -> _Lock
_good = {}           # path -> last successfully parsed content (served when a later read fails)
_bak_t = {}          # path -> time of the last rolling backup


def _norm(path):
    return os.path.normcase(os.path.abspath(str(path)))


def _fd_lock(fh, timeout):
    """Exclusive lock of byte 0 of an open lock file. True when taken; False after the timeout (the caller then goes on without it)."""
    end = time.time() + timeout
    while True:
        try:
            fh.seek(0)
            if sys.platform == "win32":
                import msvcrt
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            if time.time() >= end:
                return False
            time.sleep(0.02)


def _fd_unlock(fh):
    try:
        fh.seek(0)
        if sys.platform == "win32":
            import msvcrt
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass


class _Lock:
    """Re-entrant (per thread) lock that also excludes other processes. Usable as `with metafile.locked(path):`."""

    def __init__(self, path, timeout=15.0):
        self.path, self.timeout = path, timeout
        self._t = threading.RLock()
        self._depth = 0
        self._fh = None

    def __enter__(self):
        self._t.acquire()
        if self._depth == 0:
            try:
                self._fh = open(self.path + ".lock", "a+b")
                if not _fd_lock(self._fh, self.timeout):
                    sys.stderr.write("metafile: lock timeout on %s, going on without the cross-process lock\n" % self.path)
                    self._fh.close()
                    self._fh = None
            except OSError:
                self._fh = None
        self._depth += 1
        return self

    def __exit__(self, *exc):
        self._depth -= 1
        if self._depth == 0 and self._fh is not None:
            _fd_unlock(self._fh)
            try:
                self._fh.close()
            except OSError:
                pass
            self._fh = None
        self._t.release()
        return False


def locked(path):
    k = _norm(path)
    with _state_guard:
        if k not in _locks:
            _locks[k] = _Lock(str(path))
        return _locks[k]


def load(path, strict=False, default=None):
    """The JSON object in `path` with "groups" ([]) and "sessions" ({}) present.
    A missing file is a valid empty state. A file that exists but cannot be read or parsed is retried; if it still fails,
    strict=True raises (a writer must never build on a failed read), strict=False serves the last good copy (or an empty state)."""
    k = _norm(path)
    last = None
    for attempt in range(8):
        try:
            with open(path, "r", encoding="utf-8-sig") as f:
                d = json.load(f)
            if not isinstance(d, dict):
                raise ValueError("not a JSON object")
            if default is None:                     # claude_meta.json shape
                d.setdefault("groups", [])
                d.setdefault("sessions", {})
            _good[k] = json.dumps(d)
            return d
        except FileNotFoundError:
            return dict(default) if default is not None else {"groups": [], "sessions": {}}
        except (OSError, ValueError) as e:       # PermissionError while a writer replaces the file, or a half-written file of an old writer
            last = e
            time.sleep(0.03 * (attempt + 1))
    if strict:
        raise OSError("cannot read %s: %s" % (path, last))
    if k in _good:
        return json.loads(_good[k])
    return dict(default) if default is not None else {"groups": [], "sessions": {}}


def save(path, d, indent=1, backup_every=600):
    """Atomic write. Keeps `path`.bak (a copy of the previous good content, refreshed at most every `backup_every` seconds)."""
    k = _norm(path)
    tmp = "%s.%d.%d.tmp" % (path, os.getpid(), threading.get_ident())
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=indent)
        f.flush()                                  # (no fsync: it can take ~0.2 s on a busy disk, and os.replace is atomic for every process that reads)
    now = time.time()
    if backup_every and os.path.exists(path) and now - _bak_t.get(k, 0) > backup_every:
        try:
            shutil.copyfile(path, str(path) + ".bak")
            _bak_t[k] = now
        except OSError:
            pass
    atomicio.replace_file(tmp, path)               # a reader (another process) may hold the file open for a moment: Windows refuses the replace; retried, logged
    _good[k] = json.dumps(d)


# ---- per-session records kept under any id of a session (transcript uuid, local_<uuid>, cli_<uuid>) ----
_UUID_RE = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


def _is_uuid(v):
    return isinstance(v, str) and bool(_UUID_RE.fullmatch(v))


def meta_key(sid, cli_id=None):
    """Canonical key: the transcript uuid when known (cli_id, or the uuid of a cli_<uuid> id); else the id itself (an app card whose
    transcript is not known yet; the start-up migration moves it once the mapping is known)."""
    sid = str(sid or "")
    if _is_uuid(cli_id):
        return cli_id
    if sid.startswith("cli_") and _is_uuid(sid[4:]):
        return sid[4:]
    return sid


def meta_aliases(sid, cli_id=None):
    """Keys to look up, in priority order: the uuid, local_<uuid>, the id itself, cli_<uuid>."""
    sid = str(sid or "")
    u = meta_key(sid, cli_id)
    keys = [u, "local_" + u, sid, "cli_" + u] if _is_uuid(u) else [sid]
    out = []
    for k in keys:
        if k and k not in out:
            out.append(k)
    return out


def meta_get(table, sid, cli_id=None):
    """A new dict: the records of all aliases merged field-wise, the earlier alias wins."""
    out = {}
    for k in reversed(meta_aliases(sid, cli_id)):
        rec = table.get(k) if isinstance(table, dict) else None
        if isinstance(rec, dict):
            out.update(rec)
    return out


def meta_put(table, sid, m, cli_id=None):
    """Writes m under the canonical key and drops the other aliases (an empty m drops them all)."""
    canon = meta_key(sid, cli_id)
    for k in meta_aliases(sid, cli_id):
        if k != canon:
            table.pop(k, None)
    if m:
        table[canon] = m
    else:
        table.pop(canon, None)


# ---- Group names. A group that is renamed keeps its old names as aliases, so a tool or a session that still uses the old name finds the
# renamed group instead of making a second group with the old name. ----
def _fold(name):
    return " ".join(str(name or "").split()).lower()


MAX_GROUP_ALIASES = 20     # old names kept per group (newest last): enough to find a group by a recent former name; bounds the file


def add_group_alias(aliases, old, new=None):
    """A new alias list with `old` added, no duplicates (case-insensitive), never the new name itself; at most MAX_GROUP_ALIASES (the oldest go)."""
    out = [a for a in (aliases or []) if isinstance(a, str) and a.strip() and _fold(a) != _fold(new)]
    if old and _fold(old) and _fold(old) != _fold(new) and _fold(old) not in {_fold(a) for a in out}:
        out.append(" ".join(str(old).split()))
    return out[-MAX_GROUP_ALIASES:]


def find_group(cands, name, titles=None, group_aliases=None, warn=None):
    """The group a name given by a tool means, or None. Case-insensitive, in this order: the current shown name (title override, else the
    group's name); then the group's own name under a title override; then an old name (the group's `aliases`, or `group_aliases[id]` for
    app groups whose title we override). An old name never wins over a group that is called that now."""
    key = _fold(name)
    if not key:
        return None
    titles = titles or {}
    group_aliases = group_aliases or {}
    cands = [g for g in (cands or []) if isinstance(g, dict) and g.get("id")]
    for g in cands:
        if _fold(titles.get(g["id"]) or g.get("name")) == key:
            return g
    hits = []
    for g in cands:
        olds = [g.get("name")] + list(g.get("aliases") or []) + list(group_aliases.get(g["id"]) or [])
        if any(_fold(a) == key for a in olds if isinstance(a, str)) and g["id"] not in [h["id"] for h in hits]:
            hits.append(g)
    if len(hits) > 1:
        (warn or _log_warn)("group name %r is an old name of %d groups (%s): the first one is used", name, len(hits), ", ".join(h["id"] for h in hits))
    return hits[0] if hits else None


def group_members(d, gid):
    """Number of not-archived sessions that claude_meta.json places in group `gid`."""
    return sum(1 for m in (d.get("sessions") or {}).values() if isinstance(m, dict) and m.get("group") == gid and not m.get("archived"))


def pick_group(d, cands, name, caller_group=None, warn=None, honour_empty=False):
    """Group for a session that ANOTHER session creates or moves by name (the one rule of create_session and set_group).
    -> (group dict or None, how). `caller_group` = id of the asking session's group (None = it has none). In this order:
      no name                                     -> the caller's group ("caller"), else (None, "none")
      the name is a name / old name of the caller's group -> the caller's group ("caller-alias"): it beats a stray group called that now
      the name is an existing group               -> that group ("name"), EXCEPT an own group with no live session while the caller has a group
                                                     -> the caller's group ("caller-stray"): an empty auto-made duplicate never wins,
                                                        unless honour_empty=True (set_group create=true): then that existing group ("name")
      unknown name, the caller has a group        -> the caller's group ("caller-unknown"): no group is made
      unknown name, the caller has no group       -> (None, "new"): the caller may make a new group of this name.
    Case this rule covers: group "Alpha" renamed to "Alpha Team" without an alias, then an empty stray "Alpha" was made by a tool; a
    create_session of a lead in "Alpha Team" with group "Alpha" must not put the new sessions into the stray."""
    titles, ga = d.get("group_titles") or {}, d.get("group_aliases") or {}
    cands = [g for g in (cands or []) if isinstance(g, dict) and g.get("id")]
    cg = None
    if caller_group:
        cg = next((g for g in cands if g["id"] == caller_group), None) or {"id": caller_group, "name": titles.get(caller_group) or caller_group}
    if not _fold(name):
        return (cg, "caller") if cg else (None, "none")
    if cg and find_group([cg], name, titles, ga):
        return cg, "caller-alias"
    g = find_group(cands, name, titles, ga, warn)
    if g:
        own = any(isinstance(x, dict) and x.get("id") == g["id"] for x in d.get("groups") or [])
        if cg and own and not honour_empty and g["id"] != cg["id"] and not group_members(d, g["id"]):
            return cg, "caller-stray"
        return g, "name"
    return (cg, "caller-unknown") if cg else (None, "new")


def _log_warn(msg, *a):
    import logging
    logging.getLogger("metafile").warning(msg, *a)


def claim_group_names(d, gid, names):
    """After a rename of group `gid`: `names` (its new and old name) belong to it alone - they are removed from the aliases of every OTHER group
    (own groups' `aliases` and app groups' `group_aliases`), so an old name cannot point at two groups."""
    keys = {_fold(n) for n in names if n and _fold(n)}
    for g in d.get("groups") or []:
        if isinstance(g, dict) and g.get("id") != gid and g.get("aliases"):
            g["aliases"] = [a for a in g["aliases"] if _fold(a) not in keys]
    ga = d.get("group_aliases") or {}
    for k in list(ga):
        if k != gid:
            ga[k] = [a for a in (ga[k] or []) if _fold(a) not in keys]
            if not ga[k]:
                ga.pop(k)
