"""Terminal-fork / copy detection for Claude Code history files (python standard library only).

When a session is resumed in a terminal (`claude --resume <id>`, `claude -c`) or continued after a compaction, Claude Code writes a NEW
history file whose first records are copies (same message uuids) of the old one. This module finds such pairs cheaply:

  1. candidates = sessions of the same project folder whose time ranges can overlap (no file is read for the others);
  2. head test = the first HEAD_N user/assistant uuids of B are searched as raw bytes in A (mmap, no JSON parsing);
  3. only for confirmed pairs both files are parsed (incrementally: appended bytes only) and classified:

     tail = records of the parent A written AFTER the fork moment (first own record of B) that B does not have
     own  = records of B after its copied head that A does not have

       tail <= TAIL_TOL and own >= 1   -> "older"  : A is hidden, B carries on (nothing newer than the fork in A) - like the old rule
       own  <= OWN_TOL                 -> "copy"   : B is a pure copy (nothing / a few records of its own): B is hidden
       otherwise                       -> "fork"   : both went on: nothing hidden, B is badged "fork of A", A lists "forks"

  4. "restart": a tiny session whose first prompt is a prefix of (or equal to) the first prompt of a session that started within 30 minutes
     after it ended, same folder -> hidden as an earlier attempt.
"""
import json
import os
import re
import threading
from pathlib import Path

import readcache

READ_BYTES = {}        # reader name -> bytes read since start (head_info counts decoded characters), read by bridge_service.read_stats


def _rb(name, n):
    READ_BYTES[name] = READ_BYTES.get(name, 0) + n


HEAD_N = 12            # user/assistant uuids read from the start of a file
HEAD_MIN = 3           # at least this many of them (or all but a leading summary, for tiny files) must be found in the parent
HEAD_FIRST_MAX = 3     # ... and the first found one must be among the first records
TAIL_TOL = 2           # parent records after the fork moment that still count as "nothing newer"
OWN_TOL = 4            # records of its own that still count as a pure copy
RESTART_GAP = 30 * 60  # seconds between the end of the stub and the start of the session that replaced it
RESTART_MAX_UA = 40
MAX_FILE = 600 * 1024 * 1024
KV_FIRST_MAX = 400       # the persistent read cache stores the first user prompt only up to this many characters (a longer one, where pasted
                         # material lives, is never written to disk: such a head is read from the file again after a restart)

_UUID_TS = re.compile(rb'"uuid":"([0-9a-f-]{36})","timestamp":"([^"]+)"')
_lock = threading.RLock()
_heads = {}            # path -> {"sig", "uuids": [..], "ts": [..], "first": text, "last_ts"}
_recs = {}             # path -> {"sig", "off", "ua": [(uuid, ts)]}
_pairs = {}            # (pathA, sigA, pathB, sigB) -> result of classify or None


def _sig(p):
    try:
        st = os.stat(p)
        return (st.st_mtime, st.st_size)
    except OSError:
        return None


def _text_of(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text")
    return ""


def head_info(path):
    """{uuids, ts, first} of the first HEAD_N user/assistant records and the first real user text. Cached by (mtime, size) - a head never changes,
    so the cache is kept while the file only grows."""
    sig = _sig(path)
    if sig is None:
        return None
    with _lock:
        ent = _heads.get(str(path))
        if ent and (ent["sig"] == sig or (ent["full"] and sig[1] >= ent["size"])):
            ent["sig"] = sig
            return ent
    rc = readcache.get()
    st = None
    if rc is not None:                                      # after a restart: the stored head of an unchanged / only grown file (persistent cache)
        try:
            st = os.stat(path)
            hit = rc.kv_get("head", path, st)
        except OSError:
            hit = None
        if hit and (hit[1] or hit[0].get("full")):          # exact signature, or the same rule as above: a complete head stays valid while the file grows
            v = hit[0]
            ent = {"sig": sig, "size": st.st_size, "uuids": v["uuids"], "ts": v["ts"], "first": v["first"], "full": v["full"]}
            with _lock:
                _heads[str(path)] = ent
            if not hit[1]:
                rc.kv_put("head", path, st, v)
            return ent
    uuids, tss, first = [], [], ""
    n = 0
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                _rb("head_info", len(line))
                if '"user"' not in line and '"assistant"' not in line:
                    continue
                try:
                    o = json.loads(line)
                except Exception:
                    continue
                if not isinstance(o, dict) or o.get("type") not in ("user", "assistant") or not o.get("uuid") or o.get("isSidechain"):
                    continue
                if len(uuids) < HEAD_N:
                    uuids.append(o["uuid"])
                    tss.append(str(o.get("timestamp") or ""))
                if not first and o.get("type") == "user" and not o.get("isMeta"):
                    t = _text_of((o.get("message") or {}).get("content")).strip()
                    if t and not t.startswith("<"):
                        first = " ".join(t.split())
                n += 1
                if len(uuids) >= HEAD_N and first:
                    break
                if n > 400:
                    break
    except OSError:
        return None
    ent = {"sig": sig, "size": sig[1], "uuids": uuids, "ts": tss, "first": first, "full": bool(uuids) and bool(first)}
    with _lock:
        _heads[str(path)] = ent
    if rc is not None and st is not None and len(first) <= KV_FIRST_MAX:
        rc.kv_put("head", path, st, {"uuids": uuids, "ts": tss, "first": first, "full": ent["full"]})
    return ent


def records(path):
    """Ordered [(uuid, timestamp)] of all user/assistant records (incremental: only appended bytes are parsed)."""
    sig = _sig(path)
    if sig is None:
        return []
    rc = readcache.get()
    if rc is not None:
        r = rc.records(path)                              # persistent cache: after a restart only the appended bytes are read
        if r is not None:
            return r
    key = str(path)
    with _lock:
        ent = _recs.get(key)
        if ent and ent["sig"] == sig:
            return ent["ua"]
        if not ent or sig[1] < ent["off"]:
            ent = {"sig": None, "off": 0, "ua": []}
        ua, off = list(ent["ua"]), ent["off"]
    try:
        with open(path, "rb") as f:
            f.seek(off)
            data = f.read()
            _rb("records", len(data))
    except OSError:
        return []
    cut = data.rfind(b"\n") + 1                     # a half-written last line is read next time
    readcache.parse_records(data[:cut], ua)            # same parser as the persistent cache uses
    with _lock:
        _recs[key] = {"sig": sig, "off": off + cut, "ua": ua}
        if off + cut != sig[1]:                      # keep the signature honest: the unread tail will be re-read
            _recs[key]["sig"] = None
    return ua


def _found_in(path, uuids):
    """Indexes of `uuids` that occur as a record uuid in the file (raw byte search, nothing parsed)."""
    hits = []
    try:
        if os.path.getsize(path) > MAX_FILE:
            return hits
        rc = readcache.get()
        if rc is not None:                                   # persistent index: no parent file is read
            r = rc.has_uuids(path, uuids)                    # one sync + one query for all ids
            if r is not None:
                return [i for i, x in enumerate(r) if x]
        with open(path, "rb") as f:
            data = f.read()
        for i, u in enumerate(uuids):
            if data.find(b'"uuid":"' + u.encode("ascii", "ignore") + b'"') >= 0:
                hits.append(i)
    except (OSError, MemoryError):
        pass
    return hits


_headin = {}


def _gen():
    """Generation of the persistent cache (+1 at every rebuild); None when there is no cache."""
    rc = readcache.get()
    return rc.gen if rc is not None else None


def _head_in(child_head, parent_path, child_path=""):
    """True when the start of the child file is made of records that the parent file also holds (cached by file signatures)."""
    u = child_head["uuids"]
    if not u:
        return False
    key = (str(child_path), tuple(u), str(parent_path))     # a parent only grows: an answer for the same head stays valid
    with _lock:
        if key in _headin:
            return _headin[key]
    g0 = _gen()
    hits = _found_in(parent_path, u)
    need = HEAD_MIN if len(u) > HEAD_MIN else max(1, len(u) - 1)
    ok = len(hits) >= need and hits[0] <= HEAD_FIRST_MAX
    if not ok and g0 != _gen():
        return ok                                            # a negative answer obtained while the read cache was rebuilt is not remembered
    with _lock:
        if len(_headin) > 4000:
            _headin.clear()
        _headin[key] = ok
    return ok


def _prefill(pairs):
    """pairs: [(child_path, child_uuids, parent_path)] -> fills the _headin cache reading every parent file ONCE for all its children."""
    by_parent = {}
    for cp, u, pp in pairs:
        key = (str(cp), tuple(u), str(pp))
        with _lock:
            if key in _headin:
                continue
        by_parent.setdefault(str(pp), []).append((key, u))
    for pp, lst in by_parent.items():
        rc = readcache.get()
        data = None
        try:
            big = os.path.getsize(pp) > MAX_FILE
            if big:
                data = b""
            elif rc is None:
                with open(pp, "rb") as f:
                    data = f.read()
                _rb("prefill", len(data))
        except (OSError, MemoryError):
            data, big = b"", True
        memo = {}
        g0 = _gen()

        def has(x):
            nonlocal data
            if x not in memo:
                r = rc.has_uuid(pp, x) if (data is None and rc is not None) else None     # persistent index first (no file is read)
                if r is None:
                    if data is None:                                                      # the cache cannot answer: the old whole-file read
                        try:
                            with open(pp, "rb") as f:
                                data = f.read()
                            _rb("prefill", len(data))
                        except (OSError, MemoryError):
                            data = b""
                    r = data.find(b'"uuid":"' + x.encode("ascii", "ignore") + b'"') >= 0
                memo[x] = r
            return memo[x]
        for key, u in lst:
            need = HEAD_MIN if len(u) > HEAD_MIN else max(1, len(u) - 1)
            if data is None and rc is not None:               # persistent index: the 4 ids that decide most cases in ONE query
                todo = [x for x in u[:HEAD_FIRST_MAX + 1] if x not in memo]
                r = rc.has_uuids(pp, todo) if todo else None
                if r is not None:
                    memo.update(zip(todo, r))
            hits = [i for i in range(min(len(u), HEAD_FIRST_MAX + 1)) if has(u[i])]       # the first records decide most cases: 4 searches
            ok = bool(hits)
            if ok:
                hits += [i for i in range(HEAD_FIRST_MAX + 1, len(u)) if len(hits) < need and has(u[i])]
                ok = len(hits) >= need
            if not ok and g0 != _gen():
                continue                                      # negative answer across a cache rebuild: not remembered (_head_in asks again)
            with _lock:
                if len(_headin) > 4000:
                    _headin.clear()
                _headin[key] = ok
        del data


def classify(path_a, path_b):
    """Parent A, child B (B's head is inside A). {"kind": older|copy|fork, "own", "tail", "shared"} or None when B is not a copy of A."""
    sa, sb = _sig(path_a), _sig(path_b)
    key = (str(path_a), sa, str(path_b), sb)
    with _lock:
        if key in _pairs:
            return _pairs[key]
    ra, rb = records(path_a), records(path_b)
    set_a, set_b = {u for u, _ in ra}, {u for u, _ in rb}
    shared = set_a & set_b
    res = None
    if shared and rb:
        first_shared = next((i for i, (u, _) in enumerate(rb) if u in shared), None)
        if first_shared is not None and first_shared <= HEAD_FIRST_MAX:
            own_recs = [(i, t) for i, (u, t) in enumerate(rb) if u not in set_a and i > first_shared]
            own = len(own_recs)
            if own:
                fork_ts = min(t for _, t in own_recs)
            else:
                fork_ts = max((t for u, t in rb if u in shared), default="")
            tail = sum(1 for u, t in ra if u not in set_b and t > fork_ts)
            if tail <= TAIL_TOL and own >= 1:
                kind = "older"
            elif own <= OWN_TOL:
                kind = "copy"
            else:
                kind = "fork"
            res = {"kind": kind, "own": own, "tail": tail, "shared": len(shared), "fork_ts": fork_ts}
    with _lock:
        if len(_pairs) > 4000:
            _pairs.clear()
        _pairs[key] = res
    return res


def _birth(p):
    try:
        return os.stat(p).st_ctime
    except OSError:
        return 0.0


def analyse(items):
    """items: [{"local_id", "title", "cwd", "path"}] -> {"hidden": {local_id: {"by": id, "kind"}}, "fork_of": {child: {...}}, "forks": {parent: [..]}}.
    Cheap: only same-folder pairs whose time ranges overlap are looked at; results are cached by file signatures."""
    groups = {}
    for it in items:
        if it.get("path"):
            groups.setdefault((it.get("cwd") or "").strip().lower().rstrip("\\/"), []).append(it)
    direct = {}      # hidden id -> (kept id, kind)
    fork_of, forks = {}, {}
    for g in groups.values():
        if len(g) < 2:
            continue
        info = {it["local_id"]: head_info(it["path"]) for it in g}
        span = {}
        for it in g:
            h = info[it["local_id"]]
            if h and h["ts"] and h["ts"][0]:
                try:
                    last = os.stat(it["path"]).st_mtime
                except OSError:
                    continue
                span[it["local_id"]] = (min(t for t in h["ts"] if t), last)
        def candidates():
            for b in g:
                hb = info[b["local_id"]]
                if not hb or not hb["uuids"] or b["local_id"] not in span:
                    continue
                head_ts = min(t for t in hb["ts"] if t) if any(hb["ts"]) else ""
                he = _iso_to_epoch(head_ts) if head_ts else None
                for a in g:
                    if a is b or a["local_id"] not in span:
                        continue
                    if head_ts and span[a["local_id"]][0] > head_ts:     # the parent started after the copied records were written
                        continue
                    if he is not None and span[a["local_id"]][1] < he - 60:     # the parent's file stopped growing before those records existed
                        continue
                    yield b, a, hb
        _prefill([(b["path"], hb["uuids"], a["path"]) for b, a, hb in candidates()])
        for b, a, hb in candidates():
            if True:
                if not _head_in(hb, a["path"], b["path"]):
                    continue
                ha = info[a["local_id"]]
                if ha and _head_in(ha, b["path"], a["path"]) and _birth(b["path"]) < _birth(a["path"]):
                    continue                           # identical starts: the younger file is the child
                r = classify(a["path"], b["path"])
                if not r:
                    continue
                if r["kind"] == "older":
                    cur = direct.get(a["local_id"])
                    if not cur or r["fork_ts"] < cur[2]:
                        direct[a["local_id"]] = (b["local_id"], "older", r["fork_ts"])
                elif r["kind"] == "copy":
                    cur = direct.get(b["local_id"])
                    if not cur:
                        direct[b["local_id"]] = (a["local_id"], "copy", r["fork_ts"])
                else:
                    cur = fork_of.get(b["local_id"])
                    if not cur or r["fork_ts"] > cur["fork_ts"]:     # the nearest parent: the one that was forked last
                        fork_of[b["local_id"]] = {"local_id": a["local_id"], "title": a.get("title"), **r}
        # restart stubs: same prompt typed again a moment later
        ids = [it for it in g if it["local_id"] in span and info[it["local_id"]] and info[it["local_id"]]["first"]]
        for s in ids:
            if s["local_id"] in direct:
                continue
            hs = info[s["local_id"]]
            rs = records(s["path"])
            if len(hs["first"]) < 12 or not rs or len(rs) > RESTART_MAX_UA:
                continue
            s_last = _iso_to_epoch(max(t for _, t in rs))
            if s_last is None:
                continue
            for n in ids:
                if n is s:
                    continue
                hn = info[n["local_id"]]
                f1, f2 = hs["first"], hn["first"]
                if not (f2.startswith(f1) or f1.startswith(f2)):
                    continue
                n_first = _iso_to_epoch(min(t for t in hn["ts"] if t)) if any(hn["ts"]) else None
                if n_first is not None and 0 <= n_first - s_last <= RESTART_GAP:
                    direct[s["local_id"]] = (n["local_id"], "restart", "")
                    break
    hidden = {}
    for a in direct:
        cur, seen = direct[a][0], {a}
        while cur in direct and cur not in seen:
            seen.add(cur)
            cur = direct[cur][0]
        if cur != a:
            hidden[a] = {"by": cur, "kind": direct[a][1]}
    for child in list(fork_of):
        if child in hidden:
            fork_of.pop(child)
    for child, f in fork_of.items():
        forks.setdefault(f["local_id"], []).append({"local_id": child, "own": f["own"], "tail": f["tail"], "fork_ts": f["fork_ts"]})
    return {"hidden": hidden, "fork_of": fork_of, "forks": forks}


def _iso_to_epoch(s):
    import calendar
    import time
    try:
        return calendar.timegm(time.strptime(s[:19], "%Y-%m-%dT%H:%M:%S"))
    except Exception:
        return None
