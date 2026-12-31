"""Incremental transcript readers (_ua_records) and the end-first ctx_tokens: results must equal the OLD whole-file functions.
Design methods (named per test):
 - differential testing: the old implementations are copied below as the oracle; new and old run on the same files and must be equal;
 - boundary value analysis: the usage record exactly at / one byte before / after a window edge; no usage / no marker at all;
 - metamorphic / stateful testing: append in steps, half-written last line, truncation, rewrite, empty file, CRLF;
 - both paths of _ua_records: through the persistent read cache (default) and the in-memory incremental reader (cache off);
 - measurement: bytes read old vs new for a simulated active session (numbers are reported; the only check is the direction new < old).
All transcripts are synthetic (made-up ids and text); no real profile is read.
Run: python bridge/test_read_incremental.py <empty temp dir>"""
import json
import os
import random
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if len(sys.argv) < 2:
    sys.exit("usage: test_read_incremental.py <empty temp dir>")
SCRATCH = Path(sys.argv[1])
shutil.rmtree(SCRATCH, ignore_errors=True)
SCRATCH.mkdir(parents=True)
HOME, APP = SCRATCH / "home", SCRATCH / "app"
for _d in (HOME / ".claude" / "projects", APP / "claude-code-sessions"):
    _d.mkdir(parents=True, exist_ok=True)
os.environ.update(TEMP=str(SCRATCH), TMP=str(SCRATCH), BRIDGE_DIR=str(SCRATCH / "bridge"), BRIDGE_USER_HOME=str(HOME), CLAUDE_APP_DATA=str(APP),
                  BRIDGE_CLAUDE_DIR=str(HOME / ".claude"), CLAUDE_ACC_ROOT=str(HOME / ".claude-acc"), BRIDGE_TRASH_DIR=str(SCRATCH / "trash"),
                  CLAUDE_EXE=str(HOME / "no-claude.exe"), IFACE_META_FILE=str(SCRATCH / "m.json"), BRIDGE_PORT="8898", BRIDGE_HOST="127.0.0.1",
                  IFACE_URL="http://127.0.0.1:9", CONSOLE_DIRECT="0")
sys.path.insert(0, str(HERE))
import bridge_service as B  # noqa: E402

FAILS = []


def check(cond, what):
    print(("ok:   " if cond else "FAIL: ") + what)
    if not cond:
        FAILS.append(what)


# ---------------------------------------------------------------- oracle: the OLD implementations, copied unchanged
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


def old_ctx(path):
    data = path.read_bytes()
    i = max(data.rfind(b'"compact_boundary"'), data.rfind(b'"isCompactSummary"'), 0)
    lines = data[i:].splitlines()
    chars = 0
    for raw in reversed(lines):
        if b'"usage"' not in raw:
            continue
        try:
            o = json.loads(raw)
        except ValueError:
            continue
        m = o.get("message") if isinstance(o, dict) else None
        u = m.get("usage") if isinstance(m, dict) and m.get("role") == "assistant" else None
        if isinstance(u, dict):
            n = sum(int(u.get(k) or 0) for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
            if n > 0:
                return n
    for raw in lines:
        try:
            o = json.loads(raw)
        except ValueError:
            continue
        m = o.get("message") if isinstance(o, dict) else None
        c = m.get("content") if isinstance(m, dict) else None
        if isinstance(c, str):
            chars += len(c)
        elif isinstance(c, list):
            chars += sum(len(b.get("text") or "") for b in c if isinstance(b, dict) and b.get("type") == "text")
    return chars // 4


def new_ctx(path, cli="x"):
    B.history_path = lambda c, _p=path: _p
    return B.ctx_tokens(cli)


_n = [0]


def rec(kind="assistant", pad=0, usage=None, ts=None):
    _n[0] += 1
    msg = {"role": kind, "content": [{"type": "text", "text": "t" * pad}]}
    if usage is not None:
        msg["usage"] = {"input_tokens": usage, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}
    return {"type": kind, "uuid": "u%06d" % _n[0], "timestamp": ts or "2030-01-01T10:%02d:%02dZ" % (_n[0] // 60 % 60, _n[0] % 60), "message": msg}


def dump(objs, nl="\n"):
    return "".join(json.dumps(o) + nl for o in objs).encode("utf-8")


# ---------------------------------------------------------------- 1. _ua_records, stateful differential (append / partial line / truncate / rewrite / empty / CRLF)
def eq_ua(path, what, mode="cache"):
    B._ua_cache.pop(str(path), None) if what.startswith("cold:") else None
    new, old = B._ua_records(path), old_ua(path)
    check(new == old and list(new) == list(old), "_ua_records == old: [%s] %s (%d records)" % (mode, what, len(old)))


def section1(mode):
    p = SCRATCH / ("grow_%s.jsonl" % mode)
    p.write_bytes(b"")
    eq_ua(p, mode=mode, what="empty file")
    objs = [rec(pad=50) for _ in range(40)]
    p.write_bytes(dump(objs))
    eq_ua(p, mode=mode, what="first read")
    for step in range(6):                                           # append in steps
        with open(p, "ab") as f:
            f.write(dump([rec(pad=random.randint(0, 3000), usage=7) for _ in range(5)]))
        eq_ua(p, mode=mode, what="append step %d" % step)
    line = json.dumps(rec(pad=10)).encode()
    with open(p, "ab") as f:                                        # half-written last line
        f.write(line[:30])
    eq_ua(p, mode=mode, what="partial tail (garbage, not json)")
    with open(p, "ab") as f:
        f.write(line[30:])
    eq_ua(p, mode=mode, what="partial tail completed WITHOUT newline (old reads it)")
    with open(p, "ab") as f:
        f.write(b"\n")
    eq_ua(p, mode=mode, what="newline added")
    with open(p, "ab") as f:
        f.write(dump([rec(), rec()], nl="\r\n"))
    eq_ua(p, mode=mode, what="CRLF records appended")
    with open(p, "ab") as f:
        f.write(b'{"type":"user","uuid":"cr1","timestamp":"2030-01-01T11:00:00Z"}\r{"type":"user","uuid":"cr2","timestamp":"2030-01-01T11:00:01Z"}\n')
    eq_ua(p, mode=mode, what="lone CR as line break (universal newlines)")
    with open(p, "ab") as f:
        f.write("{\"type\":\"user\",\"uuid\":\"\u0436\",\"timestamp\":\"t\"}\n".encode("utf-8") + b'\xff\xfe{"type":"user"}\n')
    eq_ua(p, mode=mode, what="non-ASCII uuid and invalid utf-8 bytes")
    data = p.read_bytes()
    p.write_bytes(data[:len(data) // 2])
    os.utime(p, (os.stat(p).st_atime, os.stat(p).st_mtime + 5))
    eq_ua(p, mode=mode, what="truncated to half (newer mtime)")
    p.write_bytes(dump([rec(pad=5) for _ in range(300)]))
    eq_ua(p, mode=mode, what="rewritten bigger with different content")
    before = p.read_bytes()
    mod = bytearray(before)
    mod[len(mod) - 40] = ord("Z")                                   # rewritten in place, same size, newer mtime
    p.write_bytes(bytes(mod))
    os.utime(p, (os.stat(p).st_atime, os.stat(p).st_mtime + 7))
    eq_ua(p, mode=mode, what="same size, bytes changed near the end")
    objs = [rec(pad=5) for _ in range(300)]
    p.write_bytes(dump(objs))                                       # rewrite with other content, same prefix check bytes impossible -> full read
    with open(p, "ab") as f:
        f.write(dump([rec()]))
    os.utime(p, (os.stat(p).st_atime, os.stat(p).st_mtime - 100))
    eq_ua(p, mode=mode, what="mtime goes back")
    p.write_bytes(b"")
    eq_ua(p, mode=mode, what="emptied again")
    check(B._ua_records(SCRATCH / "missing.jsonl") == {}, "[%s] missing file -> {}" % mode)


check(B.RC is not None, "the persistent read cache is on by default")
section1("cache")
_rc = B.RC
B.RC = None
section1("memory")
B.RC = _rc


# ---------------------------------------------------------------- 2. ctx_tokens, boundary values of the windows
W = B.CTX_WINDOWS[0]


def ctxfile(name, before, tail):
    q = SCRATCH / name
    q.write_bytes(before + tail)
    return q


use = dump([rec(usage=111, pad=20)])
filler = lambda n: dump([rec("user", pad=n)])
for delta in (-3, -1, 0, 1, 2, 3):                              # usage record starts at distance W+delta from the end of the file
    L = len(use)
    fill_len = W + delta - L
    pad_line = (b"x" * (max(fill_len, 1) - 1)) + b"\n" if fill_len > 0 else b""
    q = ctxfile("edge%+d.jsonl" % delta, filler(10) + use + pad_line, b"")
    check(new_ctx(q) == old_ctx(q) == 111, "window edge: usage record %+d bytes around the 256 KB edge -> %s / %s" % (delta, new_ctx(q), old_ctx(q)))
q = ctxfile("nousage_big.jsonl", b"", dump([rec("user", pad=100000) for _ in range(40)]))
check(new_ctx(q) == old_ctx(q) and old_ctx(q) > 0, "no usage anywhere (4 MB): chars/4 fallback equal %s" % old_ctx(q))
q = ctxfile("nousage_small.jsonl", b"", dump([rec("user", pad=100)]))
check(new_ctx(q) == old_ctx(q), "no usage, tiny file")
q = ctxfile("empty_ctx.jsonl", b"", b"")
check(new_ctx(q) == old_ctx(q) == 0, "empty file -> 0")
mk = dump([{"type": "system", "subtype": "compact_boundary", "uuid": "cb"}])
q = ctxfile("marker_far.jsonl", dump([rec(usage=999)]) + mk, dump([rec("user", pad=W * 3)]))
check(new_ctx(q) == old_ctx(q), "compact marker before window, no usage after it (fallback after marker): %s" % old_ctx(q))
q = ctxfile("marker_in.jsonl", dump([rec(usage=999)] + [rec("user", pad=50000) for _ in range(10)]) + mk, dump([rec("user", pad=300)]))
check(new_ctx(q) == old_ctx(q), "marker inside window, usage only before it: %s" % old_ctx(q))
q = ctxfile("marker_then_usage.jsonl", dump([rec(usage=999)] + [rec("user", pad=50000) for _ in range(10)]) + mk, dump([rec(usage=42)]))
check(new_ctx(q) == old_ctx(q) == 42, "usage after marker")
q = ctxfile("usage_far.jsonl", dump([rec(usage=555)]), dump([rec("user", pad=70000) for _ in range(60)]))
check(new_ctx(q) == old_ctx(q) == 555, "usage 4 MB from the end (several window widenings)")
q = ctxfile("usage_zero.jsonl", dump([rec(usage=77)]), dump([rec("user", pad=3000) for _ in range(300)] + [rec(usage=0)]))
check(new_ctx(q) == old_ctx(q) == 77, "newest usage record is 0 -> older one is used")
q = ctxfile("usage_first_line.jsonl", dump([rec(usage=31)]), dump([rec("user", pad=3000) for _ in range(300)]))
check(new_ctx(q) == old_ctx(q) == 31, "usage record is the very first line")
q = ctxfile("crlf.jsonl", dump([rec(usage=5)], "\r\n"), dump([rec("user", pad=3000) for _ in range(300)], "\r\n") + dump([rec(usage=6)], "\r\n"))
check(new_ctx(q) == old_ctx(q) == 6, "CRLF file")
# cache by (size, mtime)
q = SCRATCH / "cache.jsonl"
q.write_bytes(dump([rec(usage=10)]))
a1 = new_ctx(q)
with open(q, "ab") as f:
    f.write(dump([rec(usage=20)]))
a2 = new_ctx(q)
check((a1, a2) == (10, 20) and a2 == old_ctx(q), "ctx cache follows growth: %s -> %s" % (a1, a2))

# ---------------------------------------------------------------- 4. bytes read, simulated active session (measurement; no threshold)
base = SCRATCH / "active.jsonl"
if True:
    with open(base, "wb") as f:
        while f.tell() < 30e6:
            f.write(dump([rec(pad=2000, usage=100000) for _ in range(500)]))
size0 = base.stat().st_size
B.READ_BYTES.clear()
B.readcache.READ_BYTES.clear()
B._ua_cache.pop(str(base), None)
B._ctx_cache.pop(str(base), None)
old_total = 0
for step in range(50):
    with open(base, "ab") as f:
        f.write(dump([rec(pad=2400, usage=100000 + step)]) + dump([rec("user", pad=2400)]))
    os.utime(base, (os.stat(base).st_atime, os.stat(base).st_mtime + step + 1))
    a, b = B._ua_records(base), new_ctx(base)
    old_total += 2 * base.stat().st_size                       # old: _ua_records and ctx_tokens each read the whole file every step
    if step in (0, 49):
        check(a == old_ua(base) and b == old_ctx(base), "active session step %d equal to old" % step)
new_total = B.READ_BYTES.get("ua_records", 0) + B.READ_BYTES.get("ctx_tokens", 0) + sum(B.readcache.READ_BYTES.values())     # _ua_records goes through the persistent read cache (its counters cache_*)
print("BYTES (active session, base %.1f MB, 50 steps x ~5 KB): old %.1f MB, new %.2f MB (ua_records %.2f MB, ctx_tokens %.2f MB)" % (
    size0 / 1e6, old_total / 1e6, new_total / 1e6, B.READ_BYTES.get("ua_records", 0) / 1e6, B.READ_BYTES.get("ctx_tokens", 0) / 1e6))
check(new_total < old_total, "new reads fewer bytes than old (just the direction; numbers above)")

# ---------------------------------------------------------------- 5. the counter line
s = B.read_stats()
check(("ua_records" in s or "cache_fill" in s) and "ctx_tokens" in s, "read_stats has the readers: %s" % sorted(s))
print("\nFAILED: %d" % len(FAILS) if FAILS else "\nALL OK")
sys.exit(1 if FAILS else 0)
