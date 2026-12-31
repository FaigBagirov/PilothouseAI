"""Default folder of new sessions (web/claude_bridge.py: _default_folder_put, _prefs_get, _folder_shape_ok, _isdir_cached), security review M2.

Threat: os.path.isabs() accepts a UNC path (\\\\host\\share\\x); os.path.isdir() on it makes this computer open an SMB connection (NTLM hash goes out), and the stored
value was asked again on every GET /prefs of every device. Method: equivalence classes of the path form {drive path, POSIX path, UNC, device path, //host,
/\\host, relative, with "..", empty} with positive and negative controls; negative controls assert that isdir is NOT called (spy) for a refused form;
boundary: 400 characters accepted, 401 refused; the isdir result is cached (spy counts calls, a fake clock moves past the 30 s TTL).
Synthetic data only; the prefs file is in the temp dir.
Usage:  python web/test_default_folder.py <empty temp dir>
"""
import os, shutil, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
tmp = Path(sys.argv[1]).resolve()
shutil.rmtree(tmp, ignore_errors=True); (tmp / "data").mkdir(parents=True)
os.environ.update({"WEB_SIMPLE_DATA_DIR": str(tmp / "data"), "CLAUDE_BRIDGE_TOKEN_FILE": str(tmp / "token.key"), "BRIDGE_USER_HOME": str(tmp / "home"),
                   "CLAUDE_APP_DATA": str(tmp / "app"), "CLAUDE_BRIDGE_URL": "http://127.0.0.1:9"})
sys.path.insert(0, str(HERE))
fails, passed = [], 0


def check(cond, what, extra=""):
    global passed
    if cond:
        passed += 1; print("ok   " + what)
    else:
        fails.append(what); print("FAIL " + what + "  " + str(extra)[:300])


try:
    import fastapi  # noqa: F401
except ImportError as e:
    print("SKIP  missing dependency (%s)" % e); sys.exit(0)
import claude_bridge as CB  # noqa: E402

real = tmp / "real"; real.mkdir()
CALLS = []
real_isdir = os.path.isdir
CB.os.path.isdir = lambda p: (CALLS.append(p), real_isdir(p))[1]
NOW = [1000.0]
CB.time.monotonic = lambda: NOW[0]

good = [str(real), str(real).replace("\\", "/")]
for f in good:
    CALLS.clear()
    code, body = CB._default_folder_put(f)
    check(code == 200 and body["default_folder"] == f, "positive control: existing local folder accepted: " + f[-20:], (code, body))
refused = ["\\\\evil.example\\share\\x", "\\\\?\\C:\\Windows", "\\\\.\\pipe\\x", "//evil.example/share", "/\\evil.example\\share", "\\rooted", "relative\\dir", "relative/dir",
           "C:rel", "C:\\a\\..\\b", "/tmp/../etc", "x" * 5]
for f in refused:
    CALLS.clear()
    code, body = CB._default_folder_put(f)
    check(code == 400 and not CALLS, "negative control: %r refused with 400 and no isdir call (calls %s)" % (f, CALLS), (code, body))
CALLS.clear()
check(CB._default_folder_put("C:\\" + "a" * 397)[0] == 400 and CALLS == ["C:\\" + "a" * 397], "boundary: 400 characters pass the shape check (then 400 because the folder does not exist)", CALLS)
CALLS.clear()
check(CB._default_folder_put("C:\\" + "a" * 398)[0] == 400 and not CALLS, "boundary: 401 characters refused without isdir")
code, body = CB._default_folder_put("")
check(code == 200 and body["default_folder"] == "", "an empty value clears the default folder")

# a stored UNC value (from an older version) is never asked about
import metafile  # noqa: E402
metafile.save(CB.PREFS_FILE, {"default_folder": "\\\\evil.example\\share\\x"}, indent=None)
CALLS.clear()
p = CB._prefs_get()
check(p["default_folder"] == "\\\\evil.example\\share\\x" and p["default_folder_exists"] is False and not CALLS, "GET /prefs with a stored UNC value: exists False, isdir not called", CALLS)
# the isdir answer is cached
CB._default_folder_put(str(real)); CALLS.clear(); CB._ISDIR_CACHE.clear()
for _ in range(5):
    p = CB._prefs_get()
check(p["default_folder_exists"] is True and len(CALLS) == 1, "5 x GET /prefs within 30 s -> one isdir call (got %d)" % len(CALLS))
NOW[0] += 31
CB._prefs_get()
check(len(CALLS) == 2, "after the 30 s TTL the disk is asked again")
shutil.rmtree(real); NOW[0] += 31
check(CB._prefs_get()["default_folder_exists"] is False, "a folder removed later is noticed after the TTL")
print("\n%d passed, %d failed" % (passed, len(fails)))
sys.exit(1 if fails else 0)
