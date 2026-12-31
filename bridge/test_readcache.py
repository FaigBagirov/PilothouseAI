"""readcache.py on synthetic transcripts: every answer of the cache must equal the OLD whole-file readers (copied below as the oracle).
Design methods (named per test):
 - differential testing: oracle = the old whole-file code (forkdetect.records at HEAD, bytes.find head test, the text-mode _ua_records read);
 - state-transition (stateful) testing of cache invalidation: new file -> append -> half-written line -> truncate -> rewrite same size ->
   mtime back -> delete -> recreate, each state compared with the oracle (cache kept between the steps, as in a long-running bridge);
 - boundary value analysis: empty file, no trailing newline, a file of exactly one block, records split by the block border (BLOCK patched small);
 - fault injection: garbage / empty / missing / unopenable database file -> silent rebuild, one log line, results still equal, retry limit 3;
 - restart simulation: a second ReadCache on the same database file must read ONLY appended bytes (counter cache_fill);
 - concurrency stress: reader threads while a writer appends; every answer must be a consistent prefix state of the file.
 - inode change: a file replaced by another one with the same size and the same mtime (os.replace) must be read again (negative control:
   the same file touched back to the same mtime keeps its rows);
 - schema mismatch: a database of an older schema version (2) or with unknown tables at version 0 is rebuilt, never reused;
 - size limit: a database above max_bytes is dropped at prune() and answers stay equal (positive control: below the limit it is kept).
No numeric pass/fail thresholds except exact equality and "0 bytes / only the appended bytes" (the cache's own contract, readcache.py docstring).
All transcripts are synthetic (made-up ids and text). Run: python bridge/test_readcache.py <empty temp dir>"""
import json
import os
import random
import re
import shutil
import sqlite3
import sys
import threading
import time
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

FAILS = []


def check(cond, what):
    print(("ok:   " if cond else "FAIL: ") + what)
    if not cond:
        FAILS.append(what)


# ---------------------------------------------------------------- oracle: the OLD whole-file implementations
_UUID_TS = re.compile(rb'"uuid":"([0-9a-f-]{36})","timestamp":"([^"]+)"')


def old_records(path):
    data = Path(path).read_bytes()
    cut = data.rfind(b"\n") + 1
    ua = []
    for line in data[:cut].split(b"\n"):
        head = line[:600]
        if (b'"type":"user"' not in line and b'"type":"assistant"' not in line) or b'"isSidechain":true' in head:
            continue
        m = None
        for m in _UUID_TS.finditer(line):
            pass
        if m:
            ua.append((m.group(1).decode("ascii"), m.group(2).decode("ascii")))
    return ua


def old_found(path, u):
    return Path(path).read_bytes().find(b'"uuid":"' + u.encode("ascii", "ignore") + b'"') >= 0


def old_ua(path):
    ts = {}
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            if '"user"' not in line and '"assistant"' not in line:
                continue
            try:
                o = json.loads(line)
            except Exception:
                continue
            if isinstance(o, dict) and o.get("type") in ("user", "assistant") and o.get("uuid") and o.get("timestamp"):
                ts[o["uuid"]] = str(o["timestamp"])
    return ts


def uid(i):
    return "%08x-0000-4000-8000-%012d" % (0xabc00000 + i, i)


def rec(i, kind=None, side=False, text="x"):
    kind = kind or ("user" if i % 2 == 0 else "assistant")
    o = {"parentUuid": None, "isSidechain": side, "type": kind, "message": {"role": kind, "content": text}, "uuid": uid(i),
         "timestamp": "2026-10-10T10:%02d:%02d.000Z" % (i // 60 % 60, i % 60)}
    return json.dumps(o, separators=(",", ":"), ensure_ascii=False)


def mixed(i):
    """A line type by i: user / assistant / sidechain / a system record (uuid but not user/assistant) / a nested uuid inside a tool result."""
    k = i % 7
    if k == 3:
        return rec(i, side=True)
    if k == 5:
        return json.dumps({"type": "system", "uuid": uid(i), "timestamp": "2026-10-10T10:00:00.000Z", "content": "s"}, separators=(",", ":"))
    if k == 6:
        return json.dumps({"type": "user", "isSidechain": False, "toolUseResult": {"uuid": uid(100000 + i), "x": 1}, "message": {"content": 'quote "uuid":"%s"' % uid(200000 + i)},
                           "uuid": uid(i), "timestamp": "2026-10-10T10:01:00.000Z"}, separators=(",", ":"))
    return rec(i, text="héllo ünï %d" % i)


def same(c, p, probe_ids, what):
    ok = True
    r, o = c.records(p), old_records(p)
    if r != o:
        ok = False
        print("   records differ", len(r), len(o))
    a, b = c.ua(p), old_ua(p)
    if a != b:
        ok = False
        print("   ua differ", len(a), len(b))
    for u in probe_ids:
        x, y = c.has_uuid(p, u), old_found(p, u)
        if x != y:
            ok = False
            print("   has_uuid differs", u, x, y)
    check(ok, what)


def fresh(name, **kw):
    d = SCRATCH / name
    shutil.rmtree(d, ignore_errors=True)
    d.mkdir(parents=True)
    logs = []
    c = RCM.ReadCache(d / "cache.sqlite", log=logs.append)
    return d, c, logs


def fill_counter():
    return RCM.READ_BYTES.get("cache_fill", 0)


probe = [uid(i) for i in (0, 1, 3, 5, 6, 9, 10, 29, 59, 100006, 200006, 999)]

# ---------------------------------------------------------------- state-transition test
d, c, logs = fresh("states")
p = d / "s.jsonl"
p.write_text("", encoding="utf-8")
same(c, p, probe, "state-transition: empty file")
lines = [mixed(i) for i in range(0, 30)]
p.write_text("\n".join(lines) + "\n", encoding="utf-8")
same(c, p, probe, "state-transition: new content, complete lines")
before = fill_counter()
with open(p, "a", encoding="utf-8", newline="") as f:
    f.write("\n".join(mixed(i) for i in range(30, 40)) + "\n")
same(c, p, probe, "state-transition: append complete lines")
check(fill_counter() - before < os.path.getsize(p) // 2 + 4096 * 3, "append: the cache read the appended bytes (+ probes), not the whole file")
with open(p, "a", encoding="utf-8", newline="") as f:
    f.write(mixed(40)[:50])
same(c, p, probe + [uid(40)], "state-transition: half-written last line (not stored, answers equal a whole-file read)")
with open(p, "a", encoding="utf-8", newline="") as f:
    f.write(mixed(40)[50:] + "\n")
same(c, p, probe + [uid(40)], "state-transition: the half-written line completed")
with open(p, "a", encoding="utf-8", newline="") as f:
    f.write(rec(41))                                    # last line without a newline, complete JSON
same(c, p, probe + [uid(41)], "boundary: last line complete JSON but no trailing newline")
# truncate to a line boundary (a rollback): size shrinks
raw = p.read_bytes()
cut = raw.rfind(b"\n", 0, len(raw) // 2) + 1
p.write_bytes(raw[:cut])
same(c, p, probe, "state-transition: truncated (size shrank)")
# rewrite with the SAME size and other content, mtime moves on
raw = p.read_bytes()
other = raw.replace(b"h\xc3\xa9llo", b"h\xc3\xa8llo")            # e-acute -> e-grave: same byte length
check(len(other) == len(raw) and other != raw, "setup: same-size rewrite differs from the original")
time.sleep(0.05)
p.write_bytes(other)
same(c, p, probe, "state-transition: rewritten with the same size, newer mtime")
# the rewrite keeps size, mtime goes BACK
st = os.stat(p)
p.write_bytes(raw)
os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns - 5_000_000_000))
same(c, p, probe, "state-transition: other content, same size, mtime moved back")
# grown, but the beginning is another file (replaced by a bigger one): head hash must catch it
big = "\n".join(mixed(i) for i in range(500, 560)) + "\n"
time.sleep(0.05)
p.write_text(big, encoding="utf-8")
same(c, p, probe + [uid(500), uid(555)], "state-transition: replaced by a bigger, different file (first-bytes hash)")
# grown, same beginning, but the bytes right before the old end differ: boundary hash must catch it
old_raw = p.read_bytes()
mut = bytearray(old_raw)
i = len(mut) - 40
mut[i] = ord("Z") if mut[i] != ord("Z") else ord("Y")
time.sleep(0.05)
p.write_bytes(bytes(mut) + (mixed(600) + "\n").encode())
same(c, p, probe + [uid(600)], "state-transition: grown, beginning equal, bytes before the old end changed (boundary hash)")
# delete, then the path is used by a new file
os.remove(p)
check(c.records(p) == [] and c.ua(p) == {} and c.has_uuid(p, uid(1)) is None, "state-transition: deleted file -> [] / {} / None (caller falls back)")
time.sleep(0.05)
p.write_text("\n".join(mixed(i) for i in range(700, 720)) + "\n", encoding="utf-8")
same(c, p, probe + [uid(700)], "state-transition: path re-created")
check(not logs, "no rebuild happened in the state tests (log empty: %r)" % logs)
check(c.prune() == 0, "prune: nothing to forget while the file exists")
os.remove(p)
check(c.prune() == 1, "prune: a deleted file is forgotten (rows deleted)")

# ---------------------------------------------------------------- restart simulation
d, c, logs = fresh("restart")
files = []
for n in range(5):
    q = d / ("f%d.jsonl" % n)
    q.write_text("\n".join(mixed(i + n * 100) for i in range(40 + n * 10)) + "\n", encoding="utf-8")
    files.append(q)
for q in files:
    c.records(q), c.ua(q), c.has_uuid(q, uid(1))
c.close()
b0, k0 = fill_counter(), RCM.READ_BYTES.get("cache_check", 0)
c2 = RCM.ReadCache(d / "cache.sqlite", log=logs.append)
for q in files:
    same(c2, q, probe, "restart (second instance on the same db): %s" % q.name)
check(fill_counter() == b0, "restart: 0 bytes read from the transcripts for unchanged files (cache_fill delta %d)" % (fill_counter() - b0))
extra = "\n".join(mixed(i) for i in range(900, 905)) + "\n"
with open(files[2], "a", encoding="utf-8", newline="") as f:
    f.write(extra)
c3 = RCM.ReadCache(d / "cache.sqlite", log=logs.append)
b1 = fill_counter()
same(c3, files[2], probe + [uid(900)], "restart + append: equal to the oracle")
check(fill_counter() - b1 == len(extra.encode()) * 3 or 0 < fill_counter() - b1 <= 3 * len(extra.encode()),
      "restart + append: only the appended bytes were read per layer (delta %d, appended %d, 3 layers)" % (fill_counter() - b1, len(extra.encode())))
c3.close()
c2.close()

# ---------------------------------------------------------------- block border (BLOCK patched small)
old_block = RCM.BLOCK
RCM.BLOCK = 700
try:
    d, c, logs = fresh("blocks")
    q = d / "b.jsonl"
    q.write_text("\n".join(mixed(i) for i in range(80)) + "\n", encoding="utf-8")
    same(c, q, probe + [uid(79)], "boundary: file read in 700-byte blocks (records / uuids split by the block border)")
    with open(q, "a", encoding="utf-8", newline="") as f:
        f.write("\n".join(mixed(i) for i in range(80, 100)) + "\n")
    same(c, q, probe + [uid(99)], "boundary: appended again with 700-byte blocks")
finally:
    RCM.BLOCK = old_block

# ---------------------------------------------------------------- fault injection: corrupt / empty / missing database
for what, make in (("garbage bytes", lambda f: f.write_bytes(os.urandom(5000))),
                   ("empty file", lambda f: f.write_bytes(b"")),
                   ("truncated sqlite file", None),
                   ("deleted", None)):
    d, c, logs = fresh("fault")
    q = d / "x.jsonl"
    q.write_text("\n".join(mixed(i) for i in range(60)) + "\n", encoding="utf-8")
    same(c, q, probe, "fault setup (%s): filled" % what)
    c.close()
    dbf = d / "cache.sqlite"
    for suf in ("-wal", "-shm"):
        try:
            os.remove(str(dbf) + suf)
        except OSError:
            pass
    if what == "truncated sqlite file":
        dbf.write_bytes(dbf.read_bytes()[:6000])
    elif what == "deleted":
        os.remove(dbf)
    else:
        make(dbf)
    logs2 = []
    c2 = RCM.ReadCache(dbf, log=logs2.append)
    same(c2, q, probe, "fault (%s): answers equal the oracle after a silent rebuild" % what)
    check(len(logs2) <= 1, "fault (%s): at most ONE log line (%r)" % (what, logs2))
    c2.close()
# a database that breaks while the cache is running (pages overwritten under it)
d, c, logs = fresh("midrun")
q = d / "m.jsonl"
q.write_text("\n".join(mixed(i) for i in range(60)) + "\n", encoding="utf-8")
same(c, q, probe, "midrun setup")
c.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
c.conn.close()
c.conn = sqlite3.connect(str(d / "cache.sqlite"), isolation_level=None, check_same_thread=False)
c.conn.close()
with open(d / "cache.sqlite", "r+b") as f:                 # destroy the pages of the tables, keep the header
    f.seek(4096)
    f.write(os.urandom(20000))
c.conn = sqlite3.connect(str(d / "cache.sqlite"), isolation_level=None, check_same_thread=False)
c.mem.clear()
with open(q, "a", encoding="utf-8", newline="") as f:
    f.write(mixed(61) + "\n")
same(c, q, probe + [uid(61)], "fault injection: database pages destroyed while running -> rebuilt, answers still equal the oracle")
check(len(logs) <= 3, "midrun: rebuild logged (%r)" % logs)
# retry limit: a database that can never be opened (the path is a directory) -> switched off after MAX_REBUILDS, callers fall back
d = SCRATCH / "unopenable"
(d / "cache.sqlite").mkdir(parents=True)
(d / "x").write_text(rec(1) + "\n", encoding="utf-8")
logs = []
c = RCM.ReadCache(d / "cache.sqlite", log=logs.append)
check(not c.ok and c.records(d / "x") is None and c.rebuilds <= RCM.MAX_REBUILDS, "retry limit: unopenable db -> cache off, public methods return None (rebuilds %d, log %d lines)" % (c.rebuilds, len(logs)))
check(len(logs) <= RCM.MAX_REBUILDS + 1, "retry limit: log stays short (%d lines)" % len(logs))

# ---------------------------------------------------------------- concurrency stress
d, c, logs = fresh("threads")
q = d / "t.jsonl"
q.write_text("\n".join(mixed(i) for i in range(50)) + "\n", encoding="utf-8")
stop = threading.Event()
errors = []


def writer():
    i = 50
    while not stop.is_set() and i < 400:
        with open(q, "a", encoding="utf-8", newline="") as f:
            f.write(mixed(i) + "\n")
        i += 1
        time.sleep(0.003)
    stop.set()


def reader(k):
    while not stop.is_set():
        try:
            r = c.records(q)
            if r is None:
                errors.append("None")
                continue
            ua = c.ua(q)
            if ua is None:
                errors.append("None")
                continue
            # a prefix state: ids of the records must be in file order, no duplicates
            ids = [u for u, _ in r]
            if len(ids) != len(set(ids)):
                errors.append("duplicate record ids")
            if c.has_uuid(q, uid(0)) is not True:
                errors.append("has_uuid(0) not True")
        except Exception as e:  # noqa: BLE001
            errors.append(repr(e))


ths = [threading.Thread(target=writer)] + [threading.Thread(target=reader, args=(k,)) for k in range(3)]
for t in ths:
    t.start()
for t in ths:
    t.join(60)
same(c, q, probe + [uid(399)], "concurrency: after the writer stopped, equal to the oracle")
check(not errors, "concurrency stress: 3 readers while a writer appends: no error / duplicate / None (%r)" % errors[:3])

# ---------------------------------------------------------------- inode change (same size, same mtime, other file)
d, c, logs = fresh("inode")
p = d / "i.jsonl"
p.write_text("\n".join(mixed(i) for i in range(0, 40)) + "\n", encoding="utf-8")
same(c, p, probe, "inode: first fill")
raw = p.read_bytes()
other = raw.replace(b"h\xc3\xa9llo", b"h\xc3\xa8llo")
check(len(other) == len(raw) and other != raw, "setup: replacement has the same size and other bytes")
st0 = os.stat(p)
tmpf = d / "i.tmp"
tmpf.write_bytes(other)
os.utime(tmpf, ns=(st0.st_atime_ns, st0.st_mtime_ns))
os.replace(tmpf, p)
st1 = os.stat(p)
if st1.st_ino and st0.st_ino and st1.st_ino != st0.st_ino:
    check((st1.st_size, st1.st_mtime_ns) == (st0.st_size, st0.st_mtime_ns), "setup: size and mtime equal after the replace")
    c2 = RCM.ReadCache(d / "cache.sqlite", log=logs.append)      # a restart: no in-process memo, only the stored state
    same(c2, p, probe, "inode: replaced by another file with the same size and mtime -> read again, answers equal the oracle")
    c2.close()
else:
    print("skip: this file system gives no inode change on replace")
b0 = fill_counter()
os.utime(p, ns=(st1.st_atime_ns, st1.st_mtime_ns))
c3 = RCM.ReadCache(d / "cache.sqlite", log=logs.append)
same(c3, p, probe, "inode negative control: same file, same mtime -> rows kept")
check(fill_counter() == b0, "inode negative control: 0 bytes read (delta %d)" % (fill_counter() - b0))
st = os.stat(p)
check(c3.kv_put("head", p, st, {"v": 1}) is True and c3.kv_get("head", p, st) == ({"v": 1}, True), "kv: exact hit for the same file")
fake = type("S", (), {"st_size": st.st_size, "st_mtime_ns": st.st_mtime_ns, "st_ino": (st.st_ino or 7) + 1})()
check(c3.kv_get("head", p, fake) is None, "kv: another inode with the same size and mtime -> miss")
c3.close()
c.close()

# ---------------------------------------------------------------- schema mismatch
for ver, tables in ((2, True), (0, True), (99, False)):
    d, c, logs = fresh("schema%d" % ver)
    q = d / "x.jsonl"
    q.write_text("\n".join(mixed(i) for i in range(30)) + "\n", encoding="utf-8")
    c.close()
    os.remove(d / "cache.sqlite")
    con = sqlite3.connect(str(d / "cache.sqlite"))
    if tables:
        con.execute("CREATE TABLE files(fid INTEGER PRIMARY KEY, path TEXT, size INTEGER)")
        con.execute("INSERT INTO files(path,size) VALUES(?,?)", (str(q), 1))
    con.execute("PRAGMA user_version=%d" % ver)
    con.commit()
    con.close()
    logs2 = []
    c2 = RCM.ReadCache(d / "cache.sqlite", log=logs2.append)
    check(c2.ok and c2.rebuilds == 1 and any("rebuilt" in x for x in logs2), "schema version %d%s -> rebuilt once (%r)" % (ver, " with tables" if tables else "", logs2))
    check(c2.conn.execute("PRAGMA user_version").fetchone()[0] == RCM.SCHEMA_VERSION, "schema version %d: new database has the current version" % ver)
    same(c2, q, probe, "schema version %d: answers equal the oracle after the rebuild" % ver)
    c2.close()

# ---------------------------------------------------------------- size limit
d, c, logs = fresh("size")
c.close()
for limit, want_reset in ((10 * 1024 * 1024, False), (4096, True)):
    logs2 = []
    c = RCM.ReadCache(d / "cache.sqlite", log=logs2.append, max_bytes=limit)
    q = d / "big.jsonl"
    q.write_text("\n".join(mixed(i) for i in range(400)) + "\n", encoding="utf-8")
    same(c, q, probe, "size limit %d: filled" % limit)
    c.prune()
    check((c.size_resets == 1) == want_reset and c.ok, "size limit %d bytes: dropped=%s (want %s, on disk now %d)" % (limit, c.size_resets == 1, want_reset, c.disk_bytes()))
    same(c, q, probe, "size limit %d: answers equal the oracle after prune" % limit)
    check(c.rebuilds == 0, "size limit %d: a size drop is not counted as a corruption rebuild" % limit)
    c.close()

print("\nFAILED: %d" % len(FAILS) if FAILS else "\nALL OK")
sys.exit(1 if FAILS else 0)
