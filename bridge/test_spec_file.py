"""Console-host spec file (it carries the full environment, an API key included): owner-only while it exists, gone after a failed launch,
and every leftover spec deleted at bridge start whatever its age.

Method: positive and negative controls with fault injection; no console host and no Claude process is started.
  1. host_client.launch_host with _spawn_elevated replaced by a stub that inspects the spec file at the moment of the spawn and then fails:
     * the spec exists and holds the environment (positive control that the inspection sees the real file)
     * Windows: icacls lists only the current user and SYSTEM, no inherited entry, no Everyone / Users / Administrators (elsewhere: mode 600)
     * after the failed spawn the spec file and any temp file of it are gone
  2. Control for the ACL observation: a file written with plain open() in the same folder DOES show inherited entries (so the check of 1.
     can tell an owner-only file from a default one), unless the scratch folder itself has no inheritable entries (then it is reported and skipped).
  3. console_path.Manager._cleanup_host_files (called at service start) on a hosts folder with:
     a fresh spec, a fresh spec temp file (deleted: negative control against the old 3-day age rule), a registry .json and a fresh event log of
     a gone host (kept: positive control that the cleanup does not wipe everything), an old event log of a gone host (deleted after 3 days).
Run: python bridge/test_spec_file.py <empty temp dir>
"""
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
if len(sys.argv) < 2:
    sys.exit("usage: test_spec_file.py <empty temp dir>")
SCRATCH = Path(sys.argv[1]).resolve()
shutil.rmtree(SCRATCH, ignore_errors=True)
SCRATCH.mkdir(parents=True)
os.environ.update(TEMP=str(SCRATCH), TMP=str(SCRATCH), BRIDGE_DIR=str(SCRATCH / "bridge"))
sys.path.insert(0, str(HERE))
import host_client  # noqa: E402
import console_path  # noqa: E402

FAILS = []
PASSED = [0]
DUMMY = "sk-ant-test-0000-DUMMY-spec-env-0001"


def check(cond, what):
    print(("ok:   " if cond else "FAIL: ") + what)
    if cond:
        PASSED[0] += 1
    else:
        FAILS.append(what)


def acl_names(path):
    out = subprocess.run(["icacls", str(path)], capture_output=True, text=True, timeout=20).stdout
    names = [m.lower() for m in re.findall(r"((?:NT AUTHORITY|BUILTIN|NT SERVICE)\\[\w ]+|[\w.-]+\\[\w.$-]+|Everyone):\(", out)]
    return out, names


ME = subprocess.run(["whoami"], capture_output=True, text=True, timeout=10).stdout.strip().lower() if os.name == "nt" else ""

# ---------------------------------------------------------------- 1. the spec at the moment of the spawn
hosts = SCRATCH / "hosts"
seen = {}


def fake_spawn(py, script, spec_path, hosts_dir):
    p = Path(spec_path)
    seen["exists"] = p.is_file()
    seen["env_ok"] = json.loads(p.read_text(encoding="utf-8")).get("env", {}).get("ANTHROPIC_API_KEY") == DUMMY
    if os.name == "nt":
        seen["acl"] = acl_names(p)
    else:
        seen["mode"] = p.stat().st_mode & 0o777
    raise RuntimeError("spawn refused by the test")


host_client._spawn_elevated = fake_spawn
spec = {"cli_id": "cli0001", "local_id": "local_0001", "argv": ["no-claude.exe"], "cwd": str(SCRATCH), "env": {"ANTHROPIC_API_KEY": DUMMY},
        "account": "paid1"}
try:
    host_client.launch_host(hosts, spec, wait=0.2, cap=0.5)
    check(False, "launch_host must raise when the spawn fails")
except RuntimeError:
    check(True, "launch_host re-raises the failed spawn")
check(seen.get("exists") is True and seen.get("env_ok") is True, "positive control: at spawn time the spec exists and carries the environment")
if os.name == "nt":
    out, names = seen.get("acl", ("", []))
    check(bool(names) and ME in names and all(n == ME or n.endswith("\\system") for n in names),
          "icacls: only the current user and SYSTEM can open the spec (%d entries)" % len(names))
    check("(i)" not in out.lower(), "icacls: no inherited entry on the spec")
    low = out.lower()
    check("everyone" not in low and "builtin\\users" not in low and "administrators" not in low, "icacls: no Everyone / Users / Administrators entry")
else:
    check(seen.get("mode") == 0o600, "spec mode is 600")
check(not list(hosts.glob("*.spec.json*")), "after the failed spawn no spec file and no temp file of it is left")

# ---------------------------------------------------------------- 2. control of the ACL observation
if os.name == "nt":
    plain = hosts / "plain.txt"
    plain.write_text("x", encoding="utf-8")
    out, names = acl_names(plain)
    if "(i)" in out.lower():
        check(True, "control: a plain file in the same folder shows inherited entries (the owner-only check can tell them apart)")
    else:
        print("note: the scratch folder has no inheritable entries; control 2 is not informative here and is skipped")
    plain.unlink()

# ---------------------------------------------------------------- 3. cleanup at service start
now = time.time()
old = now - 4 * 86400
files = {
    "cli0002.spec.json": now,                      # fresh spec: must go (it was kept for 3 days before)
    "cli0003.spec.json.123.1.tmp": now,            # fresh temp file of a spec: must go
    "cli0004.spec.json": old,                      # old spec: must go
    "cli0005.json": now,                           # registry of a gone host (not parsable as a live one): kept (registry files are never aged out here)
    "cli0005.events.jsonl": now,                   # fresh event log of a gone host: kept
    "cli0006.events.jsonl": old,                   # old event log of a gone host: deleted (3-day rule unchanged)
}
for name, t in files.items():
    p = hosts / name
    p.write_text("{}", encoding="utf-8")
    os.utime(p, (t, t))
console_path.Manager._cleanup_host_files(SimpleNamespace(hosts_dir=hosts))
left = {p.name for p in hosts.iterdir()}
check(not any(".spec.json" in n for n in left), "every spec file and spec temp file is deleted at start, fresh ones included (left: %s)" % sorted(left))
check({"cli0005.json", "cli0005.events.jsonl"} <= left, "positive control: a registry file and a fresh event log are kept")
check("cli0006.events.jsonl" not in left, "an event log older than 3 days of a gone host is deleted")

print("\n%d passed, %d failed" % (PASSED[0], len(FAILS)))
sys.exit(1 if FAILS else 0)
