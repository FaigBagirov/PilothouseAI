"""Checks of findings H7 (permission default) and H3 (owner-only file permissions are best effort and a failure is reported).

Method:
  * H7, equivalence classes of CONSOLE_PERMISSION_DEFAULT (default "auto" as in the owner's setup, decided 24.11; the page lists it in
    "Automatic behaviours"): unset / empty / unknown value / "auto" -> "auto"; "manual" in any case or with spaces -> "manual".
    Each class is checked in a fresh process (the value is read at import). Plus: config.example.toml ships permission_default = "auto".
  * H3, positive and negative control of scripts/ph_setup.py restrict() on Windows: the real USERNAME -> success, no warning;
    a USERNAME that does not exist -> icacls fails, restrict() returns False and prints a WARNING (before the fix the error was swallowed).

Usage:  python bridge/test_security_defaults.py <empty temp dir>
"""
import os, shutil, subprocess, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
tmp = Path(sys.argv[1]).resolve()
shutil.rmtree(tmp, ignore_errors=True); tmp.mkdir(parents=True)
fails, passed = [], 0


def check(cond, what):
    global passed
    if cond:
        passed += 1; print("ok   ", what)
    else:
        fails.append(what); print("FAIL ", what)


# ---------------------------------------------------------------- H7
def perm_default(value):
    env = {k: v for k, v in os.environ.items() if k != "CONSOLE_PERMISSION_DEFAULT"}
    if value is not None:
        env["CONSOLE_PERMISSION_DEFAULT"] = value
    p = subprocess.run([sys.executable, "-c", "import console_path; print(console_path.PERMISSION_DEFAULT)"], cwd=str(HERE), env=env,
                       capture_output=True, text=True, timeout=60)
    return p.stdout.strip().splitlines()[-1] if p.stdout.strip() else "ERR " + p.stderr[-300:]


for v, want in ((None, "auto"), ("", "auto"), ("bogus", "auto"), ("manual", "manual"), (" MANUAL ", "manual"), ("auto", "auto"), (" AUTO ", "auto")):
    got = perm_default(v)
    check(got == want, "CONSOLE_PERMISSION_DEFAULT=%r -> %s (got %s)" % (v, want, got))
try:
    import tomllib
    cfg = tomllib.loads((ROOT / "config.example.toml").read_text(encoding="utf-8"))
    check(cfg["console"]["permission_default"] == "auto", "config.example.toml: permission_default = auto")
except ImportError:
    print("SKIP  config.example.toml check (needs Python 3.11+)")

# ---------------------------------------------------------------- H3
if os.name == "nt":
    sys.path.insert(0, str(ROOT / "scripts"))
    import contextlib, io
    import ph_setup
    f = tmp / "secret.txt"; f.write_text("x", encoding="utf-8")
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        ok = ph_setup.restrict(f)
    check(ok and "WARNING" not in err.getvalue(), "restrict() with the real USERNAME succeeds silently (positive control)")
    g = tmp / "secret2.txt"; g.write_text("x", encoding="utf-8")
    real = os.environ.get("USERNAME")
    os.environ["USERNAME"] = "no-such-user-ph-test-7f3a"
    err = io.StringIO()
    try:
        with contextlib.redirect_stderr(err):
            ok = ph_setup.restrict(g)
    finally:
        if real is None:
            os.environ.pop("USERNAME", None)
        else:
            os.environ["USERNAME"] = real
    check(not ok and "WARNING: could not restrict" in err.getvalue(), "restrict() with an unknown USERNAME returns False and warns (negative control)")
else:
    print("SKIP  icacls checks (Windows only)")

print("\n%d passed, %d failed" % (passed, len(fails)))
sys.exit(1 if fails else 0)
