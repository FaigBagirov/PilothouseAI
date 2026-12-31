"""readcache.py robustness: fault injection, a rebuild race, query plans, no write when nothing changed.
Design methods (named per test):
 - fault injection (a proxy around the sqlite3 connection raises the real error messages of disk full / I/O error / read-only / cannot open /
   malformed): transient errors must NOT wipe the database, the call returns None (caller's old path), nothing escapes, one log line per kind;
   corruption still rebuilds (retry limit 3);
 - fault injection into DATA: a damaged kv row (bad JSON) and non-UTF-8 bytes in a timestamp must not raise out of the public API;
 - deterministic interleaving (race) test: a hook runs a database rebuild at the exact moment between "row read" and "wipe file" / between commit and memo,
   reproducing the stale-fid hazard; the other file's rows must survive and no stale memo may be stored (method: controlled schedule, a.k.a. thread
   interleaving by hooks, instead of hoping for a lucky stress run);
 - white-box query-plan inspection: EXPLAIN QUERY PLAN of the DELETE and the lookup on `uu` must use the primary key (no SCAN);
 - contract test: a warm restart over unchanged files makes zero row changes (sqlite3 total_changes unchanged).
Numeric limit: only a busy database answer within 3 s (basis: the fastest poll of the page is 3000 ms, web/claude_live.html start(), pollT);
the rest is exact equality. All transcripts are synthetic. Run: python bridge/test_readcache_faults.py <empty temp dir>"""
import json
import os
import shutil
import sqlite3
import sys
import time
import types
from pathlib import Path

HERE = Path(__file__).resolve().parent
if len(sys.argv) < 2:
    sys.exit("usage: %s <empty temp dir>" % Path(__file__).name)
SCRATCH = Path(sys.argv[1])
shutil.rmtree(SCRATCH, ignore_errors=True)
SCRATCH.mkdir(parents=True)
os.environ.update(TEMP=str(SCRATCH), TMP=str(SCRATCH))
sys.path.insert(0, str(HERE))
import readcache as RCM  # noqa: E402
import forkdetect as FD  # noqa: E402

FAILS = []


def check(cond, what):
    print(("ok:   " if cond else "FAIL: ") + what)
    if not cond:
        FAILS.append(what)


def uid(i):
    return "%08x-0000-4000-8000-%012d" % (0xabc00000 + i, i)


def rec(i, ts=None):
    kind = "user" if i % 2 == 0 else "assistant"
    o = {"parentUuid": None, "isSidechain": False, "type": kind, "message": {"role": kind, "content": "x"}, "uuid": uid(i),
         "timestamp": ts or "2026-10-10T10:%02d:%02d.000Z" % (i // 60 % 60, i % 60)}
    return json.dumps(o, separators=(",", ":"))


def write(p, n0, n1):
    Path(p).write_text("\n".join(rec(i) for i in range(n0, n1)) + "\n", encoding="utf-8")


def oracle_records(p):
    """The whole-file reader (the parser over the complete lines of the file)."""
    out = []
    RCM.parse_records(Path(p).read_bytes()[:Path(p).read_bytes().rfind(b"\n") + 1], out)
    return out


def fresh(name):
    d = SCRATCH / name
    shutil.rmtree(d, ignore_errors=True)
    d.mkdir(parents=True)
    logs = []
    c = RCM.ReadCache(d / "cache.sqlite", log=logs.append)
    return d, c, logs


class Proxy:
    """sqlite3.Connection is a C type (attributes cannot be patched): delegate everything, raise `exc` for the statements `pred` selects."""

    def __init__(self, real):
        self.real, self.exc, self.pred = real, None, None

    def _maybe(self, sql):
        if self.exc is not None and self.pred(sql):
            raise self.exc

    def execute(self, sql, *a):
        self._maybe(sql)
        return self.real.execute(sql, *a)

    def executemany(self, sql, *a):
        self._maybe(sql)
        return self.real.executemany(sql, *a)

    def __getattr__(self, k):
        return getattr(self.real, k)


def is_write(sql):
    return sql.lstrip().split(None, 1)[0].upper() in ("BEGIN", "INSERT", "UPDATE", "DELETE")


# ---------------------------------------------------------------- query plans (white-box)
d, c, logs = fresh("plan")
p = d / "a.jsonl"
write(p, 0, 20)
c.records(p)
c.has_uuid(p, uid(1))
for sql, args in (("DELETE FROM uu WHERE fid=?", (1,)), ("SELECT 1 FROM uu WHERE fid=? AND uuid=?", (1, uid(1))),
                  ("DELETE FROM recs WHERE fid=?", (1,)), ("DELETE FROM ua WHERE fid=?", (1,))):
    plan = " | ".join(r[3] for r in c.conn.execute("EXPLAIN QUERY PLAN " + sql, args).fetchall())
    check("USING PRIMARY KEY" in plan and "SCAN" not in plan.upper().replace("SEARCH", ""), "query plan [%s]: %s" % (sql, plan))
check(c.conn.execute("PRAGMA user_version").fetchone()[0] == RCM.SCHEMA_VERSION == 3, "schema version is 3")
c.close()
# an old (version 2) database is rebuilt, not reused
d, c, logs = fresh("oldschema")
c.close()
con = sqlite3.connect(str(d / "cache.sqlite"))
con.execute("PRAGMA user_version=2")
con.commit()
con.close()
logs2 = []
c = RCM.ReadCache(d / "cache.sqlite", log=logs2.append)
check(c.ok and c.rebuilds == 1 and any("rebuilt" in x for x in logs2), "old schema version 2 -> database rebuilt once (%r)" % logs2)
c.close()

# ---------------------------------------------------------------- transient errors never wipe
for msg in ("database or disk is full", "disk I/O error", "attempt to write a readonly database", "unable to open database file"):
    d, c, logs = fresh("trans")
    p = d / "a.jsonl"
    write(p, 0, 30)
    want = oracle_records(p)
    gen0, inode = c.gen, (d / "cache.sqlite").stat().st_ino if (d / "cache.sqlite").exists() else None
    px = Proxy(c.conn)
    c.conn = px
    px.exc, px.pred = sqlite3.OperationalError(msg), is_write
    errs = []
    try:
        r1, r2 = c.records(p), c.records(p)
        u1 = c.has_uuid(p, uid(2))
    except Exception as e:  # noqa: BLE001
        errs.append(repr(e))
        r1 = r2 = u1 = "raised"
    check(not errs and r1 is None and r2 is None and u1 is None, "[%s] no exception, every call returns None (old read path)" % msg)
    check(c.gen == gen0 and c.rebuilds == 0 and c.ok and (d / "cache.sqlite").exists(), "[%s] database kept: no wipe, no rebuild, cache still on" % msg)
    check(len([x for x in logs if msg in x]) == 1, "[%s] logged once (%d lines: %r)" % (msg, len(logs), logs))
    RCM._cache = c
    check(FD.records(p) == want, "[%s] forkdetect.records fallback equals the old code while the fault lasts" % msg)
    px.exc = None                                    # the disk recovers: the cache works again without restart
    check(c.records(p) == want and c.ok, "[%s] after the fault is gone the cache answers again (equal to the old code)" % msg)
    RCM._cache = None
    c.close()

# unopenable database at start (transient): file is left alone, cache stays off, one log line, no loop
d = SCRATCH / "openfail"
shutil.rmtree(d, ignore_errors=True)
d.mkdir(parents=True)
(d / "cache.sqlite").write_bytes(b"")
orig_connect = sqlite3.connect
calls = []


def bad_connect(*a, **k):
    calls.append(1)
    raise sqlite3.OperationalError("unable to open database file")


sqlite3.connect = bad_connect
logs = []
try:
    c = RCM.ReadCache(d / "cache.sqlite", log=logs.append)
finally:
    sqlite3.connect = orig_connect
check(not c.ok and len(calls) == 1 and c.rebuilds == 0 and (d / "cache.sqlite").exists(), "cannot-open at start: not wiped, tried once, cache off (%d connects)" % len(calls))

# corruption still rebuilds, retry limit 3 (stop after 3 and report loudly)
d, c, logs = fresh("corrupt")
p = d / "a.jsonl"
write(p, 0, 30)
want = oracle_records(p)
px = Proxy(c.conn)
c.conn = px
px.exc, px.pred = sqlite3.DatabaseError("database disk image is malformed"), lambda s: s.startswith("SELECT uuid,ts FROM recs")
n_before = c.rebuilds
r = c.records(p)
check(c.rebuilds == n_before + 1, "malformed -> exactly one rebuild")
c.conn = c.conn.real if isinstance(c.conn, Proxy) else c.conn
check(r == want or r is None, "malformed: the answer after the rebuild equals the old code (or None for this call)")
check(c.records(p) == want, "after the rebuild the cache answers equal to the old code")
d, c, logs = fresh("corrupt3")
p = d / "a.jsonl"
write(p, 0, 30)


def reproxy():
    px = Proxy(c.conn if not isinstance(c.conn, Proxy) else c.conn.real)
    px.exc, px.pred = sqlite3.DatabaseError("file is not a database"), lambda s: s.startswith("BEGIN")
    return px


# every new connection is broken again: after MAX_REBUILDS the cache is off and calls return None; no endless loop
orig_open = c._open


def open_broken():
    orig_open()
    if c.conn is not None:
        c.conn = reproxy()


c._open = open_broken
c.conn = reproxy()
res = [c.records(p) for _ in range(8)]
check(not c.ok and c.rebuilds == RCM.MAX_REBUILDS and all(x is None for x in res), "persistent corruption: %d rebuilds, then off, every call None (no endless retry)" % c.rebuilds)
check(any("switched off" in x for x in logs), "persistent corruption: 'switched off' is logged")
c.close()

# ---------------------------------------------------------------- bad data does not escape
d, c, logs = fresh("data")
p = d / "a.jsonl"
write(p, 0, 10)
st = os.stat(p)
check(c.kv_put("head", p, st, {"uuids": [uid(0)], "full": True}) is True, "kv_put works")
c.conn.execute("UPDATE kv SET val='{not json' WHERE kind='head'")
g0 = c.gen
try:
    r = c.kv_get("head", p, st)
    ex = None
except Exception as e:  # noqa: BLE001
    r, ex = "raised", repr(e)
check(ex is None and r is None, "damaged kv row (bad JSON): kv_get returns None, no exception (%s)" % ex)
check(c.gen == g0 and c.ok, "damaged kv row: no wipe")
check(c.kv_put("head", p, st, {"uuids": [uid(0)], "full": True}) is True and c.kv_get("head", p, st) == ({"uuids": [uid(0)], "full": True}, True),
      "damaged kv row is replaced by the next kv_put")
# non-UTF-8 bytes inside a timestamp (the old code raised UnicodeDecodeError here, from the same decode)
q = d / "b.jsonl"
bad = rec(1).replace('2026-10-10T10:00:01.000Z', '2026-10-10T10:00:01.\\x00').encode().replace(b"\\x00", b"\xff\xfe")
q.write_bytes(rec(0).encode() + b"\n" + bad + b"\n" + rec(2).encode() + b"\n")
try:
    r = c.records(q)
    ex = None
except Exception as e:  # noqa: BLE001
    r, ex = None, repr(e)
check(ex is None and r is not None and [u for u, _ in r] == [uid(0), uid(1), uid(2)], "bytes damaged in a timestamp: no exception, the record is kept (%s)" % ex)
RCM._cache = None
check([u for u, _ in FD.records(q)] == [uid(0), uid(1), uid(2)], "same without the cache (forkdetect fallback uses the same parser)")
# an unexpected exception inside an op never reaches the caller


px = Proxy(c.conn)
px.exc, px.pred = ValueError("boom"), lambda s: s.startswith("SELECT uuid,ts FROM recs")
c.conn = px
c.mem.clear()
try:
    r, ex = c.records(p), None
except Exception as e:  # noqa: BLE001
    r, ex = "raised", repr(e)
check(ex is None and r is None and c.ok, "unexpected ValueError inside a query: returns None, no exception")
c.conn = px.real
c.close()

# ---------------------------------------------------------------- busy timeout
d, c, logs = fresh("busy")
p = d / "a.jsonl"
write(p, 0, 30)
other = sqlite3.connect(str(d / "cache.sqlite"), isolation_level=None)
other.execute("BEGIN IMMEDIATE")                      # another writer holds the lock
t0 = time.time()
r = c.records(p)
dt = time.time() - t0
other.execute("ROLLBACK")
other.close()
check(r is None and c.rebuilds == 0 and c.ok, "busy database: None for this call, no wipe (log: %r)" % logs)
check(dt < 3.0 and RCM.BUSY_TIMEOUT < 3, "busy wait %.1f s < 3 s (basis: fastest page poll 3000 ms, web/claude_live.html start(), pollT)" % dt)
check(c.records(p) == oracle_records(p), "after the lock is gone the cache answers (equal to the old code)")
c.close()

# ---------------------------------------------------------------- rebuild in the middle of a sync (race)
d, c, logs = fresh("race")
A, B = d / "a.jsonl", d / "b.jsonl"
write(A, 0, 40)
write(B, 100, 160)
c.records(A)
c.records(B)
fb = c.conn.execute("SELECT fid FROM files WHERE path=?", (str(B),)).fetchone()[0]
fa = c.conn.execute("SELECT fid FROM files WHERE path=?", (str(A),)).fetchone()[0]
time.sleep(0.05)
with open(A, "ab") as f:                              # A is rewritten (shorter): its stored state is invalid -> _wipe_file(fid of A) is coming
    pass
write(A, 0, 20)
orig_valid = c._valid
fired = []


def valid_with_rebuild(*a, **k):
    if not fired:
        fired.append(1)
        c._wipe("race test: another thread rebuilt the database")      # the rebuild that happens between "row read" and "wipe file"
        c._open()
        c.records(B)                                                   # the new database hands out fid 1 again: B now owns it
    return orig_valid(*a, **k)


c._valid = valid_with_rebuild
r = c.records(A)
c._valid = orig_valid
fb2 = c.conn.execute("SELECT fid FROM files WHERE path=?", (str(B),)).fetchone()
nb = c.conn.execute("SELECT count(*) FROM recs WHERE fid=?", (fb2[0],)).fetchone()[0] if fb2 else -1
check(fired and fb2 is not None and nb == 60, "race: the stale wipe (old fid) did not delete the rows the new database holds for another file (rows: %d, want 60)" % nb)
check(r is None or r == oracle_records(A), "race: the interrupted call returned None or the correct answer (never a wrong one)")
check(c.records(A) == oracle_records(A) and c.records(B) == oracle_records(B), "race: afterwards both files answer equal to the old code")
# rebuild between commit and memo: no memo of the old generation may remain
d, c, logs = fresh("race2")
A = d / "a.jsonl"
write(A, 0, 40)
orig_memo = c._memo
fired2 = []


def memo_after_rebuild(*a, **k):
    if not fired2:
        fired2.append(1)
        c._wipe("race test 2")
        c._open()
    return orig_memo(*a, **k)


c._memo = memo_after_rebuild
r = c.records(A)
c._memo = orig_memo
m = c.mem.get(str(A))
check(r is None and (m is None or m["gen"] == c.gen), "race: a rebuild between commit and memo -> None for this call and no memo of the old generation is stored")
check(c.records(A) == oracle_records(A) and c.has_uuid(A, uid(3)) is True and c.has_uuid(A, uid(999)) is False, "race 2: afterwards answers equal to the old code")
c.close()
# forkdetect: a negative head-test answer obtained across a generation change is not cached
G = types.SimpleNamespace(ok=True, gen=0)


def has_uuids_gen_change(p, us):
    G.gen += 1                                           # the cache was rebuilt while this question was answered
    return [False] * len(us)


G.has_uuids = has_uuids_gen_change
parent = SCRATCH / "parent.jsonl"
write(parent, 0, 10)
RCM._cache = G
FD._headin.clear()
child_head = {"uuids": [uid(0), uid(1), uid(2), uid(3)], "ts": []}
r1 = FD._head_in(child_head, parent, "child.jsonl")
check(r1 is False and not FD._headin, "forkdetect._head_in: negative answer across a cache rebuild is NOT cached (cache: %r)" % FD._headin)
G.has_uuids = lambda p, us: [True] * len(us)                           # stable generation, real answer True -> cached normally
r2 = FD._head_in(child_head, parent, "child.jsonl")
check(r2 is True and len(FD._headin) == 1, "forkdetect._head_in: a stable answer is cached")
FD._headin.clear()
RCM._cache = None

# ---------------------------------------------------------------- no write transaction when nothing changed (contract)
d, c, logs = fresh("nowrite")
files = []
for k in range(5):
    f = d / ("f%d.jsonl" % k)
    write(f, k * 100, k * 100 + 25)
    files.append(f)
for f in files:
    c.records(f)
    c.has_uuid(f, uid(1))
    c.ua(f)
c.close()
c = RCM.ReadCache(d / "cache.sqlite", log=logs.append)      # restart: files unchanged
tc = c.conn.total_changes
for f in files:
    c.records(f)
    c.has_uuid(f, uid(1))
    c.ua(f)
check(c.conn.total_changes == tc, "warm restart over unchanged files: zero row changes (%d)" % (c.conn.total_changes - tc))
with open(files[0], "a", encoding="utf-8", newline="") as fh:
    fh.write(rec(900) + "\n")
c.records(files[0])
check(c.conn.total_changes > tc and c.records(files[0]) == oracle_records(files[0]), "a real append still writes and is read correctly")
c.close()

# ---------------------------------------------------------------- batch lookup equals the single lookups (differential, incl. a half-written last line)
d, c, logs = fresh("batch")
f = d / "a.jsonl"
write(f, 0, 30)
with open(f, "a", encoding="utf-8", newline="") as fh:
    fh.write(rec(77)[:60])                                # half-written line: its id is answered from the in-memory overlay
ids = [uid(i) for i in (0, 5, 29, 77, 500)] + ["not safe id!"]
check(c.has_uuids(f, ids) is None, "has_uuids: an id outside the safe alphabet -> None (caller asks the file)")
ids = ids[:-1]
check(c.has_uuids(f, ids) == [c.has_uuid(f, u) for u in ids] == [Path(f).read_bytes().find(b'"uuid":"' + u.encode() + b'"') >= 0 for u in ids],
      "has_uuids == has_uuid == bytes.find for present / absent / half-written ids")
c.close()

print("\nFAILED: %d" % len(FAILS) if FAILS else "\nALL OK")
sys.exit(1 if FAILS else 0)
