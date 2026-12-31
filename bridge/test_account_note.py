"""'Key note' of an API account (accounts.Accounts.set_note / note_of / the list row) and the 'signed in with an API key' status key.

Method: boundary-value analysis of the note length (0 = clears, 1, 120 = accepted, 121 = refused, not cut), equivalence classes of invalid values
{wrong type, control characters, unknown account}, state transition (set -> replaced -> cleared), negative control (a refused call leaves the stored note
unchanged), positive control (the list row of an api account carries owner_note, a subscription account's row does not).
Synthetic data only; nothing leaves the scratch dir.
Usage:  python bridge/test_account_note.py <scratch dir>   (without the argument: the system temp folder)
"""
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import accounts  # noqa: E402

base = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(tempfile.gettempdir()) / "account_note_test"
shutil.rmtree(base, ignore_errors=True)
base.mkdir(parents=True)
home = base / "home"
for n in ("paid1", "sub1"):
    (home / ".claude-acc" / n).mkdir(parents=True)
(home / ".claude").mkdir()
A = accounts.Accounts(base, home, "claude")
A.file.write_text(json.dumps({"active": "default", "relay": False, "accounts": [
    {"name": "paid1", "dir": str(home / ".claude-acc" / "paid1"), "kind": "api"},
    {"name": "sub1", "dir": str(home / ".claude-acc" / "sub1")}]}), encoding="utf-8")
fails = []


def check(cond, what):
    print(("ok:   " if cond else "FAIL: ") + what)
    if not cond:
        fails.append(what)


check("apiKeySource" in accounts.STATUS_KEYS, "the status keys include apiKeySource")
check(A.set_note("paid1", "team A, test key") == (200, {"ok": True, "name": "paid1", "owner_note": "team A, test key"}), "set a note")
check(A.note_of("paid1") == "team A, test key", "note_of returns it")
check(A.set_note("paid1", "x" * 120)[0] == 200 and len(A.note_of("paid1")) == 120, "boundary: 120 characters accepted")
code, obj = A.set_note("paid1", "y" * 121)
check(code == 400 and "too long" in obj["error"] and A.note_of("paid1") == "x" * 120, "boundary: 121 characters refused, not cut; the stored note is unchanged")
check(A.set_note("paid1", 5)[0] == 400 and A.note_of("paid1") == "x" * 120, "wrong type refused, the note is not cleared by accident")
check(A.set_note("paid1", "a\x00b")[0] == 400 and A.set_note("paid1", "a\nb")[0] == 400, "control characters refused")
check(A.set_note("ghost", "n")[0] == 404, "unknown account -> 404")
check(A.set_note("paid1", "  new  ")[1]["owner_note"] == "new", "leading and trailing spaces are trimmed")
check(A.set_note("paid1", "")[0] == 200 and A.note_of("paid1") == "", "an empty note clears it")
A.set_note("paid1", "kept for the list")
rows = {r["name"]: r for r in A.listing(with_status=False)["accounts"]}
check(rows["paid1"].get("owner_note") == "kept for the list", "positive control: the api account row carries owner_note")
check("owner_note" not in rows["sub1"], "negative control: a subscription account row has no owner_note")
print("\nALL OK" if not fails else "\n%d FAILED:\n- %s" % (len(fails), "\n- ".join(fails)))
sys.exit(1 if fails else 0)
