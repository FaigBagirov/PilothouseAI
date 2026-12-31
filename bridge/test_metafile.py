"""Tests of metafile.py (race-safe read-modify-write of small JSON side files such as claude_meta.json).

Run: python bridge/test_metafile.py <empty temp dir>   (everything is written inside that folder)

Methods:
  * equivalence classes of the file state for load(): missing file (valid empty state), valid object, unreadable / not JSON,
    JSON that is not an object; each in strict and non-strict mode;
  * negative control: strict=True on a corrupt file raises (a writer must never build on a failed read and save emptiness back);
  * fallback: strict=False serves the last good copy that this process read, not an empty state;
  * concurrency stress across PROCESSES: 4 child processes x 25 read-modify-write increments of one counter under metafile.locked();
    the requirement is "no lost update", so the only passing value is exactly 100 (a lost update makes it smaller);
  * the same stress across threads of one process (the lock is re-entrant per thread and exclusive between threads);
  * save(): atomic replace leaves no temp file, keeps a .bak copy of the previous content;
  * the bridge/ and web/ copies are identical (each service imports its own).
No timing thresholds are asserted.
"""
import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import metafile  # noqa: E402

if len(sys.argv) >= 3 and sys.argv[1] == "--child":          # child process of the cross-process stress test
    path, n = sys.argv[2], int(sys.argv[3])
    for _ in range(n):
        with metafile.locked(path):
            d = metafile.load(path, strict=True, default={})
            d["n"] = d.get("n", 0) + 1
            metafile.save(path, d, backup_every=0)
    sys.exit(0)

if len(sys.argv) < 2:
    sys.exit("usage: test_metafile.py <temp dir>")
TMP = Path(sys.argv[1])
shutil.rmtree(TMP, ignore_errors=True)
TMP.mkdir(parents=True)
fails = []


def check(cond, what):
    print(("ok: " if cond else "FAIL: ") + what)
    if not cond:
        fails.append(what)


# --- load(): equivalence classes of the file state
p = TMP / "claude_meta.json"
check(metafile.load(p) == {"groups": [], "sessions": {}}, "missing file -> empty meta state (groups + sessions)")
check(metafile.load(p, strict=True) == {"groups": [], "sessions": {}}, "missing file is a valid state also in strict mode")
check(metafile.load(TMP / "prefs.json", default={}) == {}, "missing file with default={} -> {}")
p.write_text(json.dumps({"groups": [{"id": "g1", "name": "A"}]}), encoding="utf-8")
d = metafile.load(p)
check(d["groups"][0]["id"] == "g1" and d["sessions"] == {}, "valid object: content kept, missing keys filled")
p.write_text("{not json", encoding="utf-8")
try:
    metafile.load(p, strict=True)
    check(False, "strict load of a corrupt file raises")
except OSError as e:
    check("cannot read" in str(e), "strict load of a corrupt file raises a clear OSError (%s)" % str(e)[:60])
d = metafile.load(p)
check(d["groups"] and d["groups"][0]["id"] == "g1", "non-strict load of a corrupt file serves the last good copy, not emptiness")
q = TMP / "never_good.json"
q.write_text("[1, 2]", encoding="utf-8")
check(metafile.load(q) == {"groups": [], "sessions": {}}, "JSON that is not an object, never read good before -> empty state (non-strict)")
try:
    metafile.load(q, strict=True)
    check(False, "strict load of a non-object raises")
except OSError:
    check(True, "strict load of a JSON array raises")

# --- save(): atomic, backup of the previous content
s = TMP / "s.json"
metafile.save(s, {"v": 1})
metafile.save(s, {"v": 2})
check(json.loads(s.read_text(encoding="utf-8")) == {"v": 2}, "save writes the new content")
check(json.loads((TMP / "s.json.bak").read_text(encoding="utf-8")) == {"v": 1}, "save keeps a .bak with the previous content")
check(not list(TMP.glob("s.json.*.tmp")), "no temp file left after save")

# --- threads: re-entrant per thread, exclusive between threads
c = TMP / "threads.json"


def bump(k):
    for _ in range(k):
        with metafile.locked(c):
            with metafile.locked(c):                           # re-entrant
                d = metafile.load(c, strict=True, default={})
                d["n"] = d.get("n", 0) + 1
                metafile.save(c, d, backup_every=0)


ths = [threading.Thread(target=bump, args=(25,)) for _ in range(4)]
[t.start() for t in ths]
[t.join() for t in ths]
check(json.loads(c.read_text(encoding="utf-8"))["n"] == 100, "4 threads x 25 locked increments -> exactly 100 (no lost update)")

# --- processes: the lock file excludes other processes too
x = TMP / "procs.json"
env = dict(os.environ, TEMP=str(TMP), TMP=str(TMP))
procs = [subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--child", str(x), "25"], env=env) for _ in range(4)]
codes = [pr.wait(timeout=300) for pr in procs]
n = json.loads(x.read_text(encoding="utf-8"))["n"]
check(codes == [0] * 4 and n == 100, "4 processes x 25 locked increments -> exactly 100 (got %d, exit codes %s)" % (n, codes))
check(not list(TMP.glob("procs.json.*.tmp")), "no temp file left after the process stress")

# --- the two copies are identical
web = HERE.parent / "web" / "metafile.py"
check((HERE / "metafile.py").read_bytes().replace(b"\r\n", b"\n") == web.read_bytes().replace(b"\r\n", b"\n"), "metafile.py identical in bridge/ and web/")

print("OK" if not fails else "FAILED %d: %s" % (len(fails), fails))
sys.exit(1 if fails else 0)
