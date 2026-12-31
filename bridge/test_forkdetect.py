"""Checks for forkdetect.py on synthetic transcripts (argv[1] = temp folder) and, when argv[2] (a folder with copies of real transcripts) is given, on real cases."""
import glob, json, os, shutil, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import forkdetect as fd

root = Path(sys.argv[1]); shutil.rmtree(root, ignore_errors=True); root.mkdir(parents=True)
_n = [0]
def rec(uid, ts, kind="user", text="x"):
    return json.dumps({"parentUuid": None, "isSidechain": False, "type": kind, "message": {"role": kind, "content": text}, "uuid": uid, "timestamp": ts}, separators=(",", ":"))
def uid(i): return "00000000-0000-4000-8000-%012d" % i
def mk(name, recs):
    p = root / (name + ".jsonl"); p.write_text("\n".join(recs) + "\n", encoding="utf-8"); time.sleep(0.02); return {"local_id": name, "title": name, "cwd": "D:\p", "path": p}
def ts(m): return "2026-10-10T10:%02d:00.000Z" % m
base = [rec(uid(i), ts(i), "user" if i % 2 == 0 else "assistant", "prompt %d" % i) for i in range(20)]

A = mk("A", base + [rec(uid(100 + i), ts(30 + i)) for i in range(10)])               # parent that went on (10 records after the fork)
B_copy = mk("Bcopy", base[:20] + [rec(uid(200), ts(21))])                              # pure copy: one record of its own
B_fork = mk("Bfork", base[:20] + [rec(uid(300 + i), ts(21 + i)) for i in range(10)]) # divergent
r = fd.analyse([A, B_copy]); assert r["hidden"] == {"Bcopy": {"by": "A", "kind": "copy"}}, r
r = fd.analyse([A, B_fork]); assert not r["hidden"] and r["fork_of"]["Bfork"]["local_id"] == "A" and r["forks"]["A"][0]["local_id"] == "Bfork", r
# parent with nothing after the fork -> parent hidden ("older"), child carries on
P = mk("P", base); C = mk("C", base + [rec(uid(400 + i), ts(30 + i)) for i in range(8)])
r = fd.analyse([P, C]); assert r["hidden"] == {"P": {"by": "C", "kind": "older"}} and not r["fork_of"], r
# different folder: never related
C2 = dict(C, cwd="D:\other", local_id="C2"); r = fd.analyse([P, C2]); assert not r["hidden"] and not r["fork_of"], r
# unrelated sessions
U = mk("U", [rec(uid(900 + i), ts(i)) for i in range(15)]); r = fd.analyse([A, U]); assert not r["hidden"] and not r["fork_of"], r
# restart stub
S = mk("S", [rec(uid(700), "2026-10-10T11:00:00.000Z", text="Be the bridge session.")])
S2 = mk("S2", [rec(uid(701), "2026-10-10T11:01:00.000Z", text="Be the bridge session. Do nothing, wait.")] + [rec(uid(702 + i), "2026-10-10T11:02:0%d.000Z" % i, "assistant") for i in range(5)])
r = fd.analyse([S, S2]); assert r["hidden"] == {"S": {"by": "S2", "kind": "restart"}}, r
# growth: appending to the parent is picked up incrementally
with open(A["path"], "a", encoding="utf-8") as f: f.write(rec(uid(500), ts(59)) + "\n")
assert len(fd.records(A["path"])) == 31
print("synthetic checks ok")

if len(sys.argv) > 2:
    d = sys.argv[2]
    def it(pref, cwd): return {"local_id": pref, "title": pref, "cwd": cwd, "path": glob.glob(os.path.join(d, pref + "*.jsonl"))[0]}
    cases = [("6406bf17", "b56ebfcb", "W", lambda r: r["fork_of"].get("6406bf17", {}).get("local_id") == "b56ebfcb" and not r["hidden"]),
             ("798a1b01", "3be4e20d", "E", lambda r: r["hidden"].get("798a1b01", {}).get("by") == "3be4e20d"),
             ("449e1e2b", "1047eebe", "D", lambda r: r["hidden"].get("449e1e2b", {}).get("by") == "1047eebe"),
             ("a2d48e88", "03cdf301", "E", lambda r: r["hidden"].get("a2d48e88", {}).get("by") == "03cdf301")]
    for x, y, cwd, check in cases:
        t = time.time(); r = fd.analyse([it(x, cwd), it(y, cwd)]); assert check(r), (x, y, r); print("real", x, y, "ok %.2fs" % (time.time() - t), r["hidden"] or r["fork_of"])
print("ALL OK")
