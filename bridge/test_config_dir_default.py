"""config.toml [claude] config_dir (BRIDGE_CLAUDE_DIR) must be honoured for every process the bridge starts under the DEFAULT account.

Run: python bridge/test_config_dir_default.py <empty temp dir>   (no claude process is started: subprocess.run / Popen are replaced by recorders;
every profile folder is a synthetic one inside the temp dir; the real user profile is never read or written)

Method:
 - "standard" = <OS user's home>/.claude (what a plain `claude` uses; USERPROFILE / HOME are redirected to a temp stand-in), never the
   bridge's user_home. Equivalence classes of the default profile folder: (1) not configured, user_home = OS home -> CLAUDE_CONFIG_DIR NOT set;
   (1b) user_home is another folder (config_dir empty or = <user_home>/.claude) -> set to <user_home>/.claude;
   (2) configured, but the same standard folder spelled differently (trailing separator, forward slashes, other letter case on Windows)
   -> still not set (today's behaviour); (3) configured to another folder -> CLAUDE_CONFIG_DIR = that folder for env(), for the
   `claude auth status` call, for the launch of a console session (bridge_service + console_path._launch), for the copy-paste commands
   (sign-in, open in terminal), for the profile's .claude.json, the `projects` junction of a new extra profile and the rewind history folders;
 - (4) a named extra profile keeps its own folder in every class; (5) API key variables of the bridge's environment are still removed;
 - negative controls: a stale CLAUDE_CONFIG_DIR in the bridge's own environment must not reach a standard-default process (class 1/2), and a
   class-3 folder must never be replaced by the standard one.
No numeric pass/fail threshold: every check is an exact equality / membership of a string.
"""
import json
import os
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if len(sys.argv) < 2:
    sys.exit("usage: test_config_dir_default.py <temp dir>")
SCRATCH = Path(sys.argv[1]).resolve()
shutil.rmtree(SCRATCH, ignore_errors=True)
SCRATCH.mkdir(parents=True)
HOME, FAKE = SCRATCH / "home", SCRATCH / "profiles" / "fake-default"     # HOME = the bridge's user_home (BRIDGE_USER_HOME), NOT the OS home
OSH = SCRATCH / "oshome"                                                  # stand-in for the OS user's home (what a plain `claude` uses)
for p in (HOME / ".claude" / "projects", OSH / ".claude" / "projects", FAKE / "projects", SCRATCH / "work"):
    p.mkdir(parents=True, exist_ok=True)
os.environ.update(TEMP=str(SCRATCH), TMP=str(SCRATCH), BRIDGE_DIR=str(SCRATCH / "bridge"), BRIDGE_USER_HOME=str(HOME),
                  CLAUDE_APP_DATA=str(SCRATCH / "app"), IFACE_META_FILE=str(SCRATCH / "claude_meta.json"), BRIDGE_PORT="8899",
                  BRIDGE_STUB_WINDOWS="1", IFACE_URL="http://127.0.0.1:9", CONSOLE_DIRECT="1", BRIDGE_CLAUDE_DIR=str(FAKE),
                  CLAUDE_ACC_ROOT=str(SCRATCH / "acc-root"), CLAUDE_EXE=str(SCRATCH / "no-claude.exe"))
os.environ.update(USERPROFILE=str(OSH), HOME=str(OSH))                    # os.path.expanduser("~") -> the stand-in: the real profile is never used
os.environ.pop("BRIDGE_PASS_ENV_API_KEY", None)
sys.path.insert(0, str(HERE))
import accounts  # noqa: E402

FAILS, PASSED = [], [0]


def check(cond, what, extra=""):
    print(("ok:   " if cond else "FAIL: ") + what + (("  [%s]" % (extra,)) if extra != "" and not cond else ""))
    if cond:
        PASSED[0] += 1
    else:
        FAILS.append(what)


EXE = str(SCRATCH / "no-claude.exe")
STALE = str(SCRATCH / "stale-from-bridge-env")
NAMED = SCRATCH / "acc-root" / "work"
NAMED.mkdir(parents=True)


def make(default_dir, base, user_home=OSH):
    base = SCRATCH / base
    base.mkdir(parents=True, exist_ok=True)
    (base / "accounts.json").write_text(json.dumps({"active": "default", "accounts": [{"name": "work", "dir": str(NAMED), "kind": "sub"}]}),
                                        encoding="utf-8")
    return accounts.Accounts(base, user_home, EXE, acc_root=SCRATCH / "acc-root", default_dir=default_dir)


def env_of(acc, name=None):
    os.environ.update(CLAUDE_CONFIG_DIR=STALE, ANTHROPIC_API_KEY="DUMMY-not-a-key", ANTHROPIC_AUTH_TOKEN="DUMMY-not-a-token")
    try:
        return acc.env(name)
    finally:
        for v in ("CLAUDE_CONFIG_DIR", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
            os.environ.pop(v, None)


class Res:
    returncode, stdout, stderr = 0, '{"loggedIn": true, "email": "someone@example.invalid"}', ""


RUNS = []
accounts.subprocess.run = lambda argv, **k: (RUNS.append((argv, k.get("env"))), Res())[1]


def auth_env(acc, name):
    RUNS.clear()
    acc._status.clear()
    os.environ["CLAUDE_CONFIG_DIR"] = STALE
    try:
        acc.auth_status(name)
    finally:
        os.environ.pop("CLAUDE_CONFIG_DIR", None)
    return RUNS[-1][1] if RUNS else {}


check(accounts.os_home() == OSH, "setup: the OS home is the temp stand-in (real profile untouched)", accounts.os_home())
if accounts.os_home() != OSH:
    sys.exit("the OS home could not be redirected: stopping before anything runs")
std = str(OSH / ".claude")
spellings = [("not configured (None)", None), ("standard as given", std), ("trailing separator", std + os.sep),
             ("forward slashes", std.replace("\\", "/"))]
if os.name == "nt":
    spellings.append(("other letter case", std.upper()))

# (1) + (2): standard default profile -> the variable is NOT set (also not the stale one of the bridge's environment)
for label, dd in spellings:
    a = make(dd, "base-std")
    e = env_of(a, "default")
    check("CLAUDE_CONFIG_DIR" not in e, "standard default (%s): env() has no CLAUDE_CONFIG_DIR (NEGATIVE: stale bridge value dropped)" % label,
          e.get("CLAUDE_CONFIG_DIR"))
    check(a.config_dir("default") is None and a.active_dir() is None, "standard default (%s): config_dir / active_dir are None" % label)
    check("CLAUDE_CONFIG_DIR" not in auth_env(a, "default"), "standard default (%s): `auth status` runs without CLAUDE_CONFIG_DIR" % label)
    if dd is not None:                                 # bridge user_home is a fake folder, the default folder is the OS one: still standard
        a = make(dd, "base-std-fakehome", user_home=HOME)
        check("CLAUDE_CONFIG_DIR" not in env_of(a, "default"), "OS-home .claude (%s) with a different bridge user_home: not set" % label)

# user_home differs from the OS home: its .claude is NOT what a plain claude uses -> must be exported (the install-test case)
for label, dd in (("config_dir empty", None), ("config_dir = <user_home>/.claude", HOME / ".claude")):
    a = make(dd, "base-fakehome", user_home=HOME)
    e = env_of(a, "default")
    check(e.get("CLAUDE_CONFIG_DIR") == str(HOME / ".claude"), "fake user_home, %s: CLAUDE_CONFIG_DIR = <user_home>/.claude" % label,
          e.get("CLAUDE_CONFIG_DIR"))
    check(auth_env(a, "default").get("CLAUDE_CONFIG_DIR") == str(HOME / ".claude"), "fake user_home, %s: `auth status` gets it too" % label)
    check(a._profile_json("default") == HOME / ".claude" / ".claude.json", "fake user_home, %s: .claude.json in <user_home>/.claude" % label)
    check(str(HOME / ".claude") in a.login_command("default")["powershell"], "fake user_home, %s: sign-in command sets it" % label)

a = make(None, "base-std")
lc = a.login_command("default")
check("CLAUDE_CONFIG_DIR='" not in lc["powershell"] and "Remove-Item Env:CLAUDE_CONFIG_DIR" in lc["powershell"]
      and 'set "CLAUDE_CONFIG_DIR=" &&' in lc["cmd"], "standard default: sign-in command clears the variable instead of setting it", lc)
check(a._profile_json("default") == OSH / ".claude.json", "standard default: .claude.json is <OS home>/.claude.json")
check(a.terminal_command(str(SCRATCH / "work"), "00000000-0000-4000-8000-0000000000a0", a.config_dir("default")).startswith("Set-Location"),
      "standard default: open-in-terminal command has no CLAUDE_CONFIG_DIR")

# (3) another folder -> set for every process / command of the default profile
a = make(FAKE, "base-fake")
e = env_of(a, "default")
check(e.get("CLAUDE_CONFIG_DIR") == str(FAKE), "configured default: env() sets CLAUDE_CONFIG_DIR to it (NEGATIVE: not the stale value)",
      e.get("CLAUDE_CONFIG_DIR"))
check(env_of(a).get("CLAUDE_CONFIG_DIR") == str(FAKE), "configured default: env() of the active (default) account sets it too")
check(a.active_dir() == str(FAKE), "configured default: active_dir() is the configured folder")
check(auth_env(a, "default").get("CLAUDE_CONFIG_DIR") == str(FAKE), "configured default: `auth status` runs with CLAUDE_CONFIG_DIR = it")
check(RUNS and RUNS[-1][0][1:] == ["auth", "status"], "auth status argv recorded (no real process)", RUNS[-1][0] if RUNS else None)
lc = a.login_command("default")
check(("$env:CLAUDE_CONFIG_DIR='%s';" % FAKE) in lc["powershell"] and ('set "CLAUDE_CONFIG_DIR=%s"' % FAKE) in lc["cmd"],
      "configured default: sign-in command sets it", lc)
check(a._profile_json("default") == FAKE / ".claude.json", "configured default: .claude.json is read from the configured folder")
cmd = a.terminal_command(str(SCRATCH / "work"), "00000000-0000-4000-8000-0000000000a0", a.config_dir("default"))
check(cmd.startswith("$env:CLAUDE_CONFIG_DIR='%s';" % FAKE), "configured default: open-in-terminal command sets it", cmd)
JUNCTIONS = []
a._junction = lambda link, target: (JUNCTIONS.append((Path(link), Path(target))), True)[1]
a.iface = None
code, out = a.add("second")
proj = [t for l, t in JUNCTIONS if l.name == "projects"]
check(code == 200 and proj == [FAKE / "projects"], "configured default: a new extra profile links `projects` to <configured>/projects", (code, JUNCTIONS))
check(all(str(OSH / ".claude") not in str(t) and str(HOME / ".claude") not in str(t) for _, t in JUNCTIONS),
      "NEGATIVE: no junction points into the OS-home or user_home .claude")

# (4) a named account keeps its own folder in both classes
for label, dd in (("standard default", None), ("configured default", FAKE)):
    a = make(dd, "base-named-%d" % (dd is None))
    check(env_of(a, "work").get("CLAUDE_CONFIG_DIR") == str(NAMED), "%s: named account env() -> its own folder" % label)
    check(auth_env(a, "work").get("CLAUDE_CONFIG_DIR") == str(NAMED), "%s: named account `auth status` -> its own folder" % label)
    check(a._profile_json("work") == NAMED / ".claude.json", "%s: named account .claude.json in its own folder" % label)

# (5) API key variables of the bridge's environment are still removed (both classes, default and named)
for dd in (None, FAKE):
    a = make(dd, "base-key-%d" % (dd is None))
    for n in ("default", "work"):
        e = env_of(a, n)
        check("ANTHROPIC_API_KEY" not in e and "ANTHROPIC_AUTH_TOKEN" not in e, "API key vars stripped (%s, default dir %s)" % (n, "std" if dd is None else "configured"))

# rewind: the file-history of the default profile is looked up in the configured folder
import rewind  # noqa: E402
CLI = "1b2c3d4e-0000-4000-8000-00000000c0f1"
(FAKE / "file-history" / CLI).mkdir(parents=True)
fh = [Path(p) for p in rewind.history_dirs(CLI, HOME, SCRATCH / "acc-root", FAKE)]
check(FAKE / "file-history" / CLI in fh, "rewind: history folder of the configured default profile is found", fh)
check(rewind.history_dirs(CLI, HOME, SCRATCH / "acc-root") == [], "NEGATIVE control: without default_dir the standard folder has none")

# bridge service with BRIDGE_CLAUDE_DIR = the fake profile: ACCOUNTS, terminal and the console launch env
import bridge_service as B  # noqa: E402
C = sys.modules[type(B.CONSOLE).__module__]
check(Path(B.ACCOUNTS.default_dir) == FAKE, "service: ACCOUNTS default folder = BRIDGE_CLAUDE_DIR", B.ACCOUNTS.default_dir)
check(B.ACCOUNTS.config_dir("default") == str(FAKE), "service: default account config_dir = BRIDGE_CLAUDE_DIR")


class Stop(Exception):
    pass


LAUNCH = []


def fake_popen(argv, **k):
    LAUNCH.append((argv, k.get("env")))
    raise Stop()


C.subprocess.Popen = fake_popen
B.CONSOLE.account_for = lambda local_id, ov=None, names=None, active=None: "default"
os.environ["CLAUDE_CONFIG_DIR"] = STALE
try:
    B.CONSOLE._launch("local_cfgdir", {"cli_id": CLI, "cwd": str(SCRATCH / "work")})
except Stop:
    pass
except Exception as ex:
    print("launch raised %r" % ex)
finally:
    os.environ.pop("CLAUDE_CONFIG_DIR", None)
check(len(LAUNCH) == 1 and (LAUNCH[0][1] or {}).get("CLAUDE_CONFIG_DIR") == str(FAKE),
      "service: console session launch of the default account gets CLAUDE_CONFIG_DIR = BRIDGE_CLAUDE_DIR",
      (LAUNCH[0][1] or {}).get("CLAUDE_CONFIG_DIR") if LAUNCH else "no launch")
B.CONSOLE.account_for = lambda local_id, ov=None, names=None, active=None: "work"
B.ACCOUNTS.dir_of = lambda n, _o=B.ACCOUNTS.dir_of: str(NAMED) if n == "work" else _o(n)
LAUNCH.clear()
try:
    B.CONSOLE._launch("local_cfgdir", {"cli_id": CLI, "cwd": str(SCRATCH / "work")})
except Exception:
    pass
check(len(LAUNCH) == 1 and (LAUNCH[0][1] or {}).get("CLAUDE_CONFIG_DIR") == str(NAMED), "service: a named account's launch keeps its own folder")

print("\n%d passed, %d failed" % (PASSED[0], len(FAILS)))
if FAILS:
    print("FAILED: %s" % FAILS)
sys.exit(1 if FAILS else 0)
