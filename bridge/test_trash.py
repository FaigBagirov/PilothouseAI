"""Unit checks for trash.py (cross-volume move simulated by making os.rename fail). Works only inside a temp folder given as argv[1]."""
import json, os, shutil, subprocess, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import trash

root = Path(sys.argv[1]); shutil.rmtree(root, ignore_errors=True); root.mkdir(parents=True)
proj = root / "projects" / "slug"; proj.mkdir(parents=True)
cid = "11111111-2222-3333-4444-555555555555"
tr = proj / (cid + ".jsonl"); tr.write_text('{"x":1}\n' * 1000, encoding="utf-8"); SZ = tr.stat().st_size
side = proj / cid; (side / "sub").mkdir(parents=True); (side / "sub" / "a.txt").write_text("hello", encoding="utf-8")
T = trash.Trash(root / "newtrash", root / "projects", [], [], legacy_roots=[root / "oldtrash"])
sess = {"cli_id": cid, "local_id": "cli_" + cid, "title": "t", "cwd": str(root), "last_activity": 1, "source": "cli"}

real_rename = os.rename
def fail_rename(a, b): raise OSError("different volume (simulated)")

os.rename = fail_rename          # every move is copy + verify + remove
try:
    man = T.delete(sess, tr, False, {})
    assert not tr.exists() and not side.exists(), "originals must be gone"
    d = T.root / man["id"].split("~")[0] / "slug" / cid
    assert (d / (cid + ".jsonl")).stat().st_size == SZ and (d / cid / "sub" / "a.txt").read_text() == "hello"
    print("delete across volumes ok:", man["id"])
    code, obj = T.restore(man["id"]); assert code == 200, obj
    assert tr.stat().st_size == SZ and (side / "sub" / "a.txt").read_text() == "hello" and not d.exists()
    print("restore across volumes ok")
    # corrupted copy must be refused and leave the original alone
    orig_copy = shutil.copy2
    def bad_copy(s, t, **k):
        orig_copy(s, t, **k); Path(t).write_bytes(b"corrupt")
    shutil.copy2 = bad_copy
    try:
        try:
            trash._move(tr, root / "elsewhere" / "x.jsonl"); raise SystemExit("corrupt copy was accepted")
        except OSError as e:
            assert tr.exists() and not (root / "elsewhere" / "x.jsonl").exists(); print("verification failure keeps the original:", str(e)[:60])
    finally:
        shutil.copy2 = orig_copy
finally:
    os.rename = real_rename

# legacy root: an entry in the old folder is listed, restorable and purgeable
os.rename = fail_rename
try:
    T2 = trash.Trash(root / "oldtrash", root / "projects", [], [])
    man = T2.delete(sess, tr, False, {})
    assert any(e["id"] == man["id"] and e["legacy"] for e in T.listing()), "legacy entry not listed"
    code, obj = T.restore(man["id"]); assert code == 200 and tr.exists(); print("legacy entry restored through the new Trash ok")
    man = T2.delete(sess, tr, False, {})
    code, obj = T.purge(man["id"], True); assert code == 200 and not (root / "oldtrash" / man["id"].split("~")[0]).exists(); print("legacy purge ok")
    tr.write_text('{"x":1}\n' * 1000, encoding="utf-8"); (side / "sub").mkdir(parents=True, exist_ok=True); (side / "sub" / "a.txt").write_text("hello", encoding="utf-8")
    man = T2.delete(sess, tr, False, {})
finally:
    os.rename = real_rename

print("ALL OK")
