"""Persistent read cache for the session history files (transcripts) - Python standard library only (sqlite3).

Why: after every bridge restart the readers re-read every transcript (fork detection, user/assistant records, CLI-only session rows)
although the files are append-only in practice. This module keeps what the readers derive from a file in ONE SQLite database and,
after a restart, reads only the bytes that were appended since.

Per file (key = path) the database holds
  files : size / mtime / inode at the last sync, hash of the first 4 KB, and per LAYER the byte offset (end of the last complete line
          that was processed) with a hash of the 4 KB just before it (boundary hash)
  uu    : layer "u" - inverted index: every  "uuid":"<id>"  that occurs in the raw bytes -> file (answers the fork head test, which
          used to read every parent file whole);  recs: layer "r" - ordered (uuid, timestamp) of the user/assistant records
  ua    : layer "a" - {uuid: timestamp} by JSON parsing (bridge_service._ua_records)
  kv    : small per-file results with a signature (forkdetect.head_info, bridge_service.cli_sessions rows)

What is stored: session / message ids, timestamps, byte offsets and SHA-1 hashes, and the per-file results named above (session title
of at most 80 characters, working folder, model name, the first user prompt only when it is short - see forkdetect.KV_FIRST_MAX).
Message bodies are never stored. The database lives in the bridge data folder next to the bridge's other state.

Validity of a stored file state (checked on every change of the file, never trusted blindly):
  same size, mtime and inode       -> trusted as is, nothing is read
  grown, mtime not older, same inode -> the first-4-KB hash and the boundary hash of every layer must still match, then ONLY the
                                     appended bytes are read
  anything else (shrunk, same size but other mtime, mtime back, other inode, hash differs) -> the file's rows are deleted and the
                                     file is read again whole
A half-written last line is never stored: it is read again next time (and handed to the callers as an in-memory overlay, so the
answers equal a whole-file read). A corrupt database or one of another schema version is deleted and rebuilt (one log line); if that
fails MAX_REBUILDS times the cache switches itself off and every caller falls back to its whole-file code (every public method then
returns None). A database that grows past max_bytes is dropped and rebuilt at the next prune().
Writes: one SQLite transaction per file and sync (WAL, synchronous=NORMAL); a single process writes; threads share one connection
under a lock. READ_BYTES: cache_fill (bytes read from transcripts to fill the cache), cache_check (head / boundary probes), cache_db
(bytes of rows loaded back).
"""
import hashlib
import json
import os
import re
import sqlite3
import threading
from pathlib import Path

SCHEMA_VERSION = 3          # 3: inode column in files and kv; 2: uu primary key (fid, uuid). Any other version is rebuilt.
PROBE = 4096                # bytes hashed at the file start and before every stored offset
BLOCK = 32 * 1024 * 1024    # a file is read and parsed in blocks of this size (bounds peak memory)
WAL_PAGES = 30000           # ~120 MB of write-ahead log before an automatic checkpoint (the default 1000 pages makes a cold fill much
                            # slower: an fsync per checkpoint); prune() and checkpoint() also fold the log back
MAX_REBUILDS = 3            # database rebuilds after which the cache gives up (retry limit)
BUSY_TIMEOUT = 2            # seconds a statement waits for a lock; a busy database falls back to the old read path for that call

READ_BYTES = {}


def _rb(name, n):
    READ_BYTES[name] = READ_BYTES.get(name, 0) + n


# ---- parsers: the ONLY copies; forkdetect.records and bridge_service._ua_records use them in their fallback paths too
_UUID_TS = re.compile(rb'"uuid":"([0-9a-f-]{36})","timestamp":"([^"]+)"')
_UUID_ANY = re.compile(rb'"uuid":"([0-9A-Za-z_.-]{1,80})"')      # literal prefix = fast scan; equals bytes.find for such ids
SAFE_UUID = re.compile(r"[0-9A-Za-z_.-]{1,80}\Z")


def parse_records(chunk, out):
    """forkdetect.records semantics: append (uuid, ts) of every non-sidechain user/assistant line of `chunk` (complete lines, bytes) to `out`."""
    for line in chunk.split(b"\n"):
        head = line[:600]
        if (b'"type":"user"' not in line and b'"type":"assistant"' not in line) or b'"isSidechain":true' in head:
            continue
        m = None
        for m in _UUID_TS.finditer(line):        # top-level keys only (inside message text quotes are escaped); the last match wins
            pass
        if m:
            out.append((m.group(1).decode("ascii"), m.group(2).decode("utf-8", errors="replace")))      # damaged bytes must not raise


def ua_parse(text, ts):
    """bridge_service._ua_records semantics: ts[uuid] = timestamp for every user/assistant JSON line of `text` (text-mode line splitting)."""
    import io
    for line in io.StringIO(text, newline=None):
        if '"user"' not in line and '"assistant"' not in line:
            continue
        try:
            o = json.loads(line)
        except Exception:
            continue
        if isinstance(o, dict) and o.get("type") in ("user", "assistant") and o.get("uuid") and o.get("timestamp"):
            ts[o["uuid"]] = str(o["timestamp"])


def _h(b):
    return hashlib.sha1(b).digest()


def _ino(st):
    """Inode / file index folded into 63 bits (some file systems report 128-bit ids; SQLite integers are 64-bit signed)."""
    return int(getattr(st, "st_ino", 0) or 0) % (1 << 63)


def _same_file(a, b):
    """Two stat results describe the same file state (size, mtime, inode)."""
    return a.st_size == b.st_size and a.st_mtime_ns == b.st_mtime_ns and _same_ino(_ino(a), _ino(b))


def _same_ino(a, b):
    """Inodes differ only when both are known (0 = the file system gives none)."""
    return not (a and b and a != b)


_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS files(fid INTEGER PRIMARY KEY, path TEXT UNIQUE NOT NULL, size INTEGER, mtime_ns INTEGER, ino INTEGER DEFAULT 0,
  hlen INTEGER, hhash BLOB,
  off_u INTEGER DEFAULT 0, bl_u INTEGER DEFAULT 0, bh_u BLOB,
  off_r INTEGER DEFAULT 0, bl_r INTEGER DEFAULT 0, bh_r BLOB, nrec INTEGER DEFAULT 0,
  off_a INTEGER DEFAULT 0, bl_a INTEGER DEFAULT 0, bh_a BLOB);
CREATE TABLE IF NOT EXISTS uu(fid INTEGER NOT NULL, uuid TEXT NOT NULL, PRIMARY KEY(fid, uuid)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS recs(fid INTEGER NOT NULL, seq INTEGER NOT NULL, uuid TEXT NOT NULL, ts TEXT NOT NULL, PRIMARY KEY(fid, seq)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS ua(fid INTEGER NOT NULL, uuid TEXT NOT NULL, ts TEXT NOT NULL, PRIMARY KEY(fid, uuid)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS kv(kind TEXT NOT NULL, path TEXT NOT NULL, size INTEGER, mtime_ns INTEGER, ino INTEGER DEFAULT 0, hlen INTEGER,
  hhash BLOB, val TEXT, PRIMARY KEY(kind, path)) WITHOUT ROWID;
"""
LAYERS = ("u", "r", "a")      # u = uuid index (raw bytes), r = ordered (uuid, ts) records, a = {uuid: ts} by JSON
_FCOLS = "fid,size,mtime_ns,ino,hlen,hhash,off_u,bl_u,bh_u,off_r,bl_r,bh_r,nrec,off_a,bl_a,bh_a"


class _Fail(Exception):
    """The cache could not answer (database trouble, file vanished): the caller falls back to its old code."""


class ReadCache:
    def __init__(self, path, log=None, max_bytes=0):
        self.path = Path(path)
        self.log = log or (lambda m: None)
        self.max_bytes = int(max_bytes or 0)     # 0 = no size limit
        self.dblock = threading.RLock()
        self.guard = threading.Lock()
        self.plocks = {}
        self.mem = {}            # path -> memo of the state this process has synced (see _memo)
        self.rebuilds = 0
        self.size_resets = 0
        self.seen = set()        # error kinds already written to the log (once per kind: a disk that stays full must not flood the log)
        self.gen = 0             # +1 at every database rebuild: a sync that started before one must not commit into the new database
        self.ok = False
        self.conn = None
        with self.dblock:
            self._open()

    # ------------------------------------------------------------ database life cycle
    def _open(self):
        for attempt in range(MAX_REBUILDS + 1):
            c = None
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                c = sqlite3.connect(str(self.path), timeout=BUSY_TIMEOUT, isolation_level=None, check_same_thread=False)
                c.execute("PRAGMA journal_mode=WAL")
                c.execute("PRAGMA synchronous=NORMAL")
                c.execute("PRAGMA wal_autocheckpoint=%d" % WAL_PAGES)
                ver = c.execute("PRAGMA user_version").fetchone()[0]
                if ver not in (0, SCHEMA_VERSION):
                    raise sqlite3.DatabaseError("schema version %s" % ver)
                if ver == 0 and c.execute("SELECT count(*) FROM sqlite_master").fetchone()[0]:
                    raise sqlite3.DatabaseError("schema version 0 with tables")     # tables of an unknown layout: never trusted
                c.executescript(_SCHEMA)
                c.execute("PRAGMA user_version=%d" % SCHEMA_VERSION)
                c.execute("SELECT count(*) FROM files").fetchone()
                self.conn, self.ok = c, True
                return
            except sqlite3.Error as e:
                try:
                    if c is not None:
                        c.close()
                except Exception:
                    pass
                if not self._corrupt(e):                   # disk full / I/O error / read-only / cannot open file: the file is not
                    self._note(e)                          # destroyed -> keep it, stay off
                    break
                if self.rebuilds >= MAX_REBUILDS:
                    break
                self._wipe("cannot open (%s: %s)" % (type(e).__name__, e))
        self.conn, self.ok = None, False
        self.log("read cache switched off: database %s cannot be opened" % self.path.name)

    def _drop_files(self):
        if self.conn is not None:
            try:
                self.conn.close()
            except Exception:
                pass
            self.conn = None
        for suf in ("", "-wal", "-shm"):
            try:
                os.remove(str(self.path) + suf)
            except OSError:
                pass
        self.mem.clear()

    def _wipe(self, why):
        self.rebuilds += 1
        self.gen += 1
        self.log("read cache rebuilt (%s); transcripts will be read again once" % why)
        self._drop_files()

    _CORRUPT = ("malformed", "not a database", "encrypted", "schema version", "no such table", "no such column", "corrupt")

    @classmethod
    def _corrupt(cls, e):
        """Is the DATABASE FILE itself damaged / of another schema (rebuild is the cure)? Disk full, I/O error, read-only, cannot open,
        busy, locked are OperationalErrors about the environment: the file is fine, so they are never a reason to delete it."""
        if type(e) is sqlite3.DatabaseError:               # SQLITE_CORRUPT / SQLITE_NOTADB are raised as the plain DatabaseError
            return True
        msg = str(e).lower()
        return isinstance(e, sqlite3.DatabaseError) and any(w in msg for w in cls._CORRUPT)

    def _note(self, e):
        k = "%s: %s" % (type(e).__name__, str(e)[:80])
        with self.guard:                                   # handler threads call this concurrently
            first = k not in self.seen
            self.seen.add(k)
        if first:
            self.log("read cache: %s - this call uses the old read path (logged once per kind)" % k)

    def _recover(self, e, gen):
        """Called with dblock held after a CORRUPTION error: rebuild the database (retry limit MAX_REBUILDS, then the cache stays off)."""
        if gen != self.gen:
            return                                         # another thread has already rebuilt it
        if self.rebuilds >= MAX_REBUILDS:
            self.ok = False
            self.log("read cache switched off after %d rebuilds" % self.rebuilds)
            return
        self._wipe("%s: %s" % (type(e).__name__, e))
        self._open()

    def _run(self, op):
        """A corrupt database is rebuilt and op retried once; every other problem (database environment, damaged row, bad bytes, any
        exception) gives None for THIS call (the caller uses its old code) and never reaches the request handler."""
        for attempt in range(2):
            if not self.ok:
                return None
            gen = self.gen
            try:
                return op()
            except sqlite3.Error as e:
                with self.dblock:
                    if self._corrupt(e):
                        self._recover(e, gen)
                    else:
                        self._note(e)
                        return None
            except (_Fail, OSError):
                return None
            except Exception as e:                         # ValueError of a damaged kv row, anything unexpected: log once, fall back
                if self.conn is not None:
                    self._note(e)
                return None
        return None

    def _plock(self, key):
        with self.guard:
            lk = self.plocks.get(key)
            if lk is None:
                lk = self.plocks[key] = threading.Lock()
            return lk

    # ------------------------------------------------------------ syncing one file
    def _row(self, key, gen):
        with self.dblock:
            self._chk(gen)
            r = self.conn.execute("SELECT " + _FCOLS + " FROM files WHERE path=?", (key,)).fetchone()
        return dict(zip(_FCOLS.split(","), r)) if r else None

    def _chk(self, gen):
        """Called with dblock held: ids (fid) read in generation `gen` mean nothing in a rebuilt database (it hands out the same fids again)."""
        if gen != self.gen or self.conn is None:
            raise _Fail()

    def _rollback(self):
        try:
            self.conn.execute("ROLLBACK")
        except Exception:                                  # the real error is re-raised by the caller; a failed ROLLBACK must not hide it
            pass

    def _wipe_file(self, fid, gen):
        with self.dblock:
            self._chk(gen)
            c = self.conn
            c.execute("BEGIN")
            try:
                for t in ("uu", "recs", "ua"):
                    c.execute("DELETE FROM %s WHERE fid=?" % t, (fid,))
                c.execute("DELETE FROM files WHERE fid=?", (fid,))
                c.execute("COMMIT")
            except BaseException:
                self._rollback()
                raise

    @staticmethod
    def _read_at(f, pos, n):
        f.seek(pos)
        return f.read(n)

    def _valid(self, f, row, size, mtime_ns, ino):
        """Is the stored state of the file still a prefix state of the file? (reads at most 4 x PROBE bytes)"""
        if not _same_ino(row["ino"], ino):
            return False                         # another file under the same name (replaced / recreated)
        if row["size"] == size and row["mtime_ns"] == mtime_ns:
            return True
        if not (size > row["size"] and mtime_ns >= row["mtime_ns"]):
            return False                         # shrunk, same size with another mtime, or mtime moved back
        n, ok = 0, True
        if row["hlen"]:
            b = self._read_at(f, 0, row["hlen"])
            n += len(b)
            ok = len(b) == row["hlen"] and _h(b) == row["hhash"]
        for L in LAYERS:
            off, bl = row["off_" + L], row["bl_" + L]
            if ok and off > 0:
                b = self._read_at(f, off - bl, bl)
                n += len(b)
                ok = len(b) == bl and _h(b) == row["bh_" + L]
        _rb("cache_check", n)
        return ok

    def _sync(self, p, want):
        """Bring the stored state of file `p` up to date for the wanted layers (a set of LAYERS); returns the memo (dict) or raises _Fail.
        Caller holds the path lock."""
        key = str(p)
        try:
            st = os.stat(p)
        except OSError:
            raise _Fail()
        sig = (st.st_size, st.st_mtime_ns, _ino(st))
        gen = self.gen
        m = self.mem.get(key)
        if m is not None and m.get("gen") != gen:
            m = None                                      # memo of a database that has been rebuilt since
        if m and m["sig"] == sig and all(m["have"].get(L) for L in want):
            return m                                      # nothing changed since this process synced the file
        with open(p, "rb") as f:
            fst0 = os.fstat(f.fileno())
            row = self._row(key, gen)
            if row is not None and not self._valid(f, row, fst0.st_size, fst0.st_mtime_ns, _ino(fst0)):
                self._wipe_file(row["fid"], gen)
                self.mem.pop(key, None)
                m, row = None, None
            if row is None:
                row = {"fid": None, "nrec": 0, "hlen": 0}
                for L in LAYERS:
                    row.update({"off_" + L: 0, "bl_" + L: 0, "bh_" + L: None})
            new_hlen = new_hhash = None
            if not row["hlen"] and fst0.st_size > 0:      # first sync of this file: hash of its first bytes
                hb = self._read_at(f, 0, min(PROBE, fst0.st_size))
                _rb("cache_check", len(hb))
                new_hlen, new_hhash = len(hb), _h(hb)
            todo = {}
            for L in LAYERS:
                if L in want:
                    todo.setdefault(row["off_" + L], []).append(L)
            res, end = {}, None
            for o, names in todo.items():                  # layers that stand at the same offset share one read of the file
                r, e = self._fill(f, o, names, row)
                res.update(r)
                end = e if end is None else min(end, e)
            fst = os.fstat(f.fileno())
        fid = self._commit(row, key, end, fst.st_mtime_ns, _ino(fst), res, new_hlen, new_hhash, gen)
        return self._memo(key, fid, (end, fst.st_mtime_ns, _ino(fst)), res, m, gen)

    def _fill(self, f, off, names, row):
        """Read [off, EOF) in blocks and parse it for the layers `names`; returns ({layer: new state + rows + tail overlay}, end of file read)."""
        f.seek(off)
        recs, uus, ua = [], set(), {}
        carry, pos, last, got = b"", off, b"", 0
        fsize = os.fstat(f.fileno()).st_size
        while True:
            # read(BLOCK) allocates a BLOCK-sized buffer even when it returns 0 bytes: ask for what is left (at least one probe-sized
            # read to notice growth), never for a whole block at the end
            left = fsize - (pos + len(carry))
            if left <= 0:                                  # the file grew while it was being read: read the new part in blocks too
                fsize = os.fstat(f.fileno()).st_size
                left = fsize - (pos + len(carry))
            blk = f.read(BLOCK if left > BLOCK else max(left, PROBE))
            if not blk:
                break
            _rb("cache_fill", len(blk))
            data = carry + blk
            c = data.rfind(b"\n") + 1
            chunk, carry = data[:c], data[c:]
            if chunk:
                if "u" in names:
                    uus.update(x.decode("ascii") for x in _UUID_ANY.findall(chunk))
                if "r" in names:
                    parse_records(chunk, recs)
                if "a" in names:
                    ua_parse(chunk.decode("utf-8", errors="replace"), ua)
                last = (last + chunk)[-PROBE:]
                got += len(chunk)
            pos += c
        end = pos + len(carry)
        if got == 0:
            bl, bh = row["bl_" + names[0]], row["bh_" + names[0]]    # nothing new was stored: the stored boundary stays
        else:
            if len(last) < PROBE and off > 0:              # the new bytes are shorter than a probe: complete it with the bytes before
                n = min(off, PROBE - len(last))
                pre = self._read_at(f, off - n, n)
                _rb("cache_check", len(pre))
                last = pre + last
            bl, bh = len(last), _h(last)
        out = {}
        for L in names:
            d = {"off": pos, "bl": bl, "bh": bh}
            if L == "u":
                d.update(uus=uus, tail={x.decode("ascii") for x in _UUID_ANY.findall(carry)})
            elif L == "r":
                d.update(recs=recs, tail=None)
            else:
                view = {}
                if carry:
                    ua_parse(carry.decode("utf-8", errors="replace"), view)
                d.update(ua=ua, tail=view)
            out[L] = d
        return out, end

    def _commit(self, row, key, size, mtime_ns, ino, res, new_hlen, new_hhash, gen):
        fid, nrec = row["fid"], row["nrec"]
        with self.dblock:
            if gen != self.gen or self.conn is None:
                raise _Fail()                              # the database was rebuilt while this file was being read
            c = self.conn
            if fid is not None and (row["size"], row["mtime_ns"]) == (size, mtime_ns) and new_hlen is None and all(
                    r["off"] == row["off_" + L] and not (r.get("uus") or r.get("recs") or r.get("ua")) for L, r in res.items()):
                return fid                                 # nothing new (a warm restart over unchanged files): no write transaction
            c.execute("BEGIN")
            try:
                if fid is None:
                    fid = c.execute("INSERT INTO files(path,size,mtime_ns,ino,hlen) VALUES(?,?,?,?,0)", (key, size, mtime_ns, ino)).lastrowid
                sets, args = ["size=?", "mtime_ns=?", "ino=?"], [size, mtime_ns, ino]
                if new_hlen is not None:
                    sets += ["hlen=?", "hhash=?"]
                    args += [new_hlen, new_hhash]
                for L, r in res.items():
                    if L == "u" and r["uus"]:
                        c.executemany("INSERT OR IGNORE INTO uu(uuid,fid) VALUES(?,?)", [(x, fid) for x in r["uus"]])
                    elif L == "r":
                        if r["recs"]:
                            c.executemany("INSERT OR REPLACE INTO recs(fid,seq,uuid,ts) VALUES(?,?,?,?)",
                                          [(fid, nrec + i, a, b) for i, (a, b) in enumerate(r["recs"])])
                        sets.append("nrec=?")
                        args.append(nrec + len(r["recs"]))
                    elif L == "a" and r["ua"]:
                        c.executemany("INSERT OR REPLACE INTO ua(fid,uuid,ts) VALUES(?,?,?)", [(fid, k, v) for k, v in r["ua"].items()])
                    sets += ["off_%s=?" % L, "bl_%s=?" % L, "bh_%s=?" % L]
                    args += [r["off"], r["bl"], r["bh"]]
                c.execute("UPDATE files SET %s WHERE fid=?" % ",".join(sets), args + [fid])
                c.execute("COMMIT")
            except BaseException:
                self._rollback()
                raise
        return fid

    def _memo(self, key, fid, sig, res, old, gen):
        """Update the in-process memo of a file after a sync: loaded lists / dicts are extended into NEW objects (an old answer stays valid
        for its reader). have[L]: layer L is current for the file signature sig; tail[L]: the half-written last line's overlay."""
        m = old if (old and old.get("fid") == fid and old.get("gen") == gen) else {"fid": fid, "gen": gen, "have": {}, "tail": {}, "recs": None, "ua": None}
        if m.get("sig") != sig:                               # the file moved on: a layer that was not refreshed now is behind the file
            for L in LAYERS:
                if L not in res:
                    m["have"][L], m["tail"][L] = False, None
                    if L == "r":
                        m["recs"] = None
                    elif L == "a":
                        m["ua"] = None
        m["sig"] = sig
        for L, r in res.items():
            if L == "r" and m["recs"] is not None:
                m["recs"] = m["recs"] + r["recs"]
            elif L == "a" and m["ua"] is not None:
                d = dict(m["ua"])
                d.update(r["ua"])
                m["ua"] = d
            m["have"][L], m["tail"][L] = True, r["tail"]
        with self.dblock:
            self._chk(gen)                                    # a rebuild since this sync started: the memo must not outlive the database
            self.mem[key] = m
        return m

    # ------------------------------------------------------------ public API (each returns None when the cache cannot answer)
    def _with_file(self, p, want, fn):
        key = str(p)

        def op():
            with self._plock(key):
                m = self._sync(p, want)
                return fn(m)
        return self._run(op)

    def has_uuid(self, p, u):
        """True / False: does  "uuid":"<u>"  occur in the raw bytes of the file (== bytes.find on the whole file). None: ask the file."""
        if not SAFE_UUID.match(u):
            return None

        def fn(m):
            if u in (m["tail"].get("u") or ()):
                return True
            with self.dblock:
                self._chk(m["gen"])
                return self.conn.execute("SELECT 1 FROM uu WHERE fid=? AND uuid=?", (m["fid"], u)).fetchone() is not None
        return self._with_file(p, ("u",), fn)

    def has_uuids(self, p, us):
        """[bool] == [has_uuid(p, u) for u in us] with ONE sync and ONE query. None: ask the file instead."""
        us = list(us)
        if not us or len(us) > 500 or not all(SAFE_UUID.match(u) for u in us):
            return None

        def fn(m):
            tail = m["tail"].get("u") or ()
            with self.dblock:
                self._chk(m["gen"])
                found = {r[0] for r in self.conn.execute("SELECT uuid FROM uu WHERE fid=? AND uuid IN (%s)" % ",".join("?" * len(us)), [m["fid"]] + us)}
            return [u in tail or u in found for u in us]
        return self._with_file(p, ("u",), fn)

    def records(self, p):
        """Ordered [(uuid, ts)] of the file's user/assistant records == forkdetect.records. A missing file gives []. None: cannot answer."""
        try:
            os.stat(p)
        except OSError:
            return []

        def fn(m):
            if m["recs"] is None:
                with self.dblock:
                    self._chk(m["gen"])
                    rows = self.conn.execute("SELECT uuid,ts FROM recs WHERE fid=? ORDER BY seq", (m["fid"],)).fetchall()
                _rb("cache_db", sum(len(a) + len(b) for a, b in rows))
                m["recs"] = rows
            return m["recs"]
        return self._with_file(p, ("r",), fn)

    def ua(self, p):
        """{uuid: ts} == bridge_service._ua_records (the half-written last line is included in the answer, not stored). Missing file: {}."""
        try:
            os.stat(p)
        except OSError:
            return {}

        def fn(m):
            if m["ua"] is None:
                with self.dblock:
                    self._chk(m["gen"])
                    rows = self.conn.execute("SELECT uuid,ts FROM ua WHERE fid=?", (m["fid"],)).fetchall()
                _rb("cache_db", sum(len(a) + len(b) for a, b in rows))
                m["ua"] = dict(rows)
            if m["tail"]["a"]:
                v = dict(m["ua"])
                v.update(m["tail"]["a"])
                return v
            return m["ua"]
        return self._with_file(p, ("a",), fn)

    # ------------------------------------------------------------ small per-file results (head_info, cli_sessions rows)
    def kv_get(self, kind, p, st):
        """(value, exact) or None. exact: the signature (size, mtime, inode) is the stored one. Not exact: the file only grew, it is the
        same inode and its first bytes are unchanged (the caller decides whether such a value may still be used)."""
        key = str(p)

        def op():
            with self.dblock:
                r = self.conn.execute("SELECT size,mtime_ns,ino,hlen,hhash,val FROM kv WHERE kind=? AND path=?", (kind, key)).fetchone()
            if r is None:
                return None
            rsize, rmt, rino, hlen, hhash, val = r
            if not _same_ino(rino, _ino(st)):
                return None
            if rsize == st.st_size and rmt == st.st_mtime_ns:
                return (json.loads(val), True)
            if not (st.st_size > rsize and st.st_mtime_ns >= rmt):
                return None
            with open(p, "rb") as f:
                if not _same_file(os.fstat(f.fileno()), st):
                    return None                            # changed after the caller's stat: let the caller read it
                b = f.read(hlen)
            _rb("cache_check", len(b))
            if len(b) != hlen or _h(b) != hhash:
                return None
            return (json.loads(val), False)
        return self._run(op)

    def kv_put(self, kind, p, st, val):
        key = str(p)

        def op():
            with open(p, "rb") as f:
                if not _same_file(os.fstat(f.fileno()), st):
                    return False                           # the file changed after the value was computed: do not store it
                b = f.read(min(PROBE, st.st_size))
            _rb("cache_check", len(b))
            with self.dblock:
                self.conn.execute("INSERT OR REPLACE INTO kv(kind,path,size,mtime_ns,ino,hlen,hhash,val) VALUES(?,?,?,?,?,?,?,?)",
                                  (kind, key, st.st_size, st.st_mtime_ns, _ino(st), len(b), _h(b), json.dumps(val, ensure_ascii=False)))
            return True
        return self._run(op)

    # ------------------------------------------------------------ housekeeping
    def disk_bytes(self):
        n = 0
        for suf in ("", "-wal"):
            try:
                n += os.path.getsize(str(self.path) + suf)
            except OSError:
                pass
        return n

    def _size_reset(self):
        """The database grew past max_bytes: drop it and start an empty one (not a corruption: does not count towards MAX_REBUILDS)."""
        with self.dblock:
            size = self.disk_bytes()
            if not self.max_bytes or size <= self.max_bytes or not self.ok:
                return False
            self.size_resets += 1
            self.gen += 1
            self.log("read cache dropped: %d MB on disk > limit %d MB; transcripts will be read again once" % (size >> 20, self.max_bytes >> 20))
            self._drop_files()
            self._open()
            return True

    def prune(self):
        """Delete the rows of files that no longer exist (a rewritten / moved / deleted transcript), fold the log back, and enforce the
        size limit. Returns the number of files dropped (None when the cache cannot answer)."""
        def op():
            with self.dblock:
                gen = self.gen
                rows = self.conn.execute("SELECT fid,path FROM files").fetchall()
                kvs = self.conn.execute("SELECT kind,path FROM kv").fetchall()
            n = 0
            for fid, p in rows:
                if not os.path.exists(p):
                    with self._plock(p):
                        self._wipe_file(fid, gen)
                        self.mem.pop(p, None)
                    n += 1
            gone = [(k, p) for k, p in kvs if not os.path.exists(p)]
            if gone:
                with self.dblock:
                    self.conn.executemany("DELETE FROM kv WHERE kind=? AND path=?", gone)
            return n
        n = self._run(op)
        self.checkpoint()
        self._size_reset()
        return n

    def checkpoint(self):
        """Fold the write-ahead log into the database file and truncate it."""
        def op():
            with self.dblock:
                self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
            return True
        return self._run(op)

    def stats(self):
        def op():
            with self.dblock:
                n = self.conn.execute("SELECT count(*) FROM files").fetchone()[0]
            sz = {}
            for k, suf in (("db_bytes", ""), ("wal_bytes", "-wal")):
                try:
                    sz[k] = os.path.getsize(str(self.path) + suf)
                except OSError:
                    sz[k] = 0
            return {"files": n, "rebuilds": self.rebuilds, "size_resets": self.size_resets, **sz}
        return self._run(op) or {"files": 0, "db_bytes": 0, "wal_bytes": 0, "rebuilds": self.rebuilds, "size_resets": self.size_resets}

    def close(self):
        with self.dblock:
            if self.conn is not None:
                try:
                    self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
                except Exception:
                    pass
                try:
                    self.conn.close()
                except Exception:
                    pass
                self.conn, self.ok = None, False


_cache = None


def init(path, log=None, enabled=True, max_bytes=0):
    """Create the process-wide cache (once). enabled=False keeps it off (every reader uses its whole-file code)."""
    global _cache
    if not enabled:
        return None
    if _cache is None:
        c = ReadCache(path, log, max_bytes)
        _cache = c if c.ok else None
    return _cache


def get():
    c = _cache
    return c if (c is not None and c.ok) else None


def reset():
    """Tests: drop the process-wide cache (closes the database)."""
    global _cache
    if _cache is not None:
        _cache.close()
    _cache = None
