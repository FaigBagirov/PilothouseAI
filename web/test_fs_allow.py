"""Path policy of the file viewer (web/fsroots.py): which real paths may be served from the [fs] roots.

Method: equivalence classes of a requested path, each with a positive control (a plain file inside a root is served) and negative controls
(must be refused):
  1. empty roots (the default) -> everything refused (negative control of the default);
  2. traversal: "..", ".", empty segments, backslashes, a relative path, ".." in a message path (OWASP Path Traversal);
  3. Windows path forms that bypass prefix checks: alternate data streams ("a.txt:x", "::$DATA"), device names (CON, NUL.txt, COM1, CONIN$),
     trailing dot / space, UNC "\\\\server\\share", "\\\\?\\" extended paths, file://host URLs (Microsoft docs "Naming Files, Paths, and
     Namespaces");
  4. a junction inside a root that leads OUT of it (refused) and one that stays inside (served: positive control); created with
     `cmd /c mklink /J` inside this test's temp folder and removed with `cmd /c rmdir` (never a recursive delete through a junction);
  5. secret names inside a root (.env, .env.local, *.key, *.pem, accounts.json, .credentials.json, bridge_token.key, .git/...), also in other
     letter case and through the 8.3 short name when the volume has short names (checked after realpath);
  6. private folders (FS_PRIVATE and the app's own install folder) inside a root;
  7. boundary values: the root folder itself (served), a sibling folder whose name only starts with the root's name (refused: prefix check
     with a separator), a filesystem root configured as a root (refused as too broad), a root index one past the end (refused);
  8. Claude profile files (security review finding 1): a synthetic home with .claude.json (+ a .claude.json.backup), .claude/ (the
     configured CLAUDE_HOME) and a custom accounts root with a profile -> all refused; a plain file next to them -> served (positive control);
  9. roots that are or contain a home folder or %APPDATA% (finding 2) -> refused at start; a project folder inside the home -> accepted
     (positive control); a home's AppData folder and the Claude desktop data folders (appdata.candidates) are private; well-known secret
     stores (.config, .terraform.d, .m2, browser "Login Data" / "Cookies" / "Web Data", state.vscdb, .npmrc) refused by name.
Basis of the expected results: the rules written in fsroots.py (module docstring) and the task's security requirements; no numeric
threshold is used.

Usage:  python web/test_fs_allow.py <empty temp dir>        (Windows: the junction and short-name cases need NTFS)
"""
import ctypes, os, shutil, subprocess, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
tmp = Path(sys.argv[1] if len(sys.argv) > 1 else HERE / "_tmp_fs_allow").resolve()
IS_WIN = os.name == "nt"
LINKS = [tmp / "root" / "jout", tmp / "root" / "jin"]


def unlink_junction(p):
    if os.path.lexists(p):
        if IS_WIN:
            subprocess.run(["cmd", "/c", "rmdir", str(p)], capture_output=True)
        else:
            os.unlink(p)


for p in LINKS:                                    # a junction left by a crashed run is removed first, never deleted through
    unlink_junction(p)
shutil.rmtree(tmp, ignore_errors=True); tmp.mkdir(parents=True)
for k in ("FS_ROOTS", "FS_PRIVATE", "FS_MAX_FILE_MB"):
    os.environ.pop(k, None)
import fsroots  # noqa: E402
from fsroots import FsError  # noqa: E402

fails, passed = [], 0


def check(cond, what, extra=""):
    global passed
    if cond:
        passed += 1
    else:
        fails.append(what)
        print("FAIL " + what + ("  " + str(extra)[:300] if extra else ""))


def status_of(fn, *a):
    try:
        fn(*a)
        return 200
    except FsError as e:
        return e.status


def w(p, text="x"):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


root, outside, sib = tmp / "root", tmp / "outside", tmp / "root2"
w(root / "a.txt"); w(root / "sub" / "b.md", "# B")
SECRETS = [".env", ".ENV", ".env.local", "server.key", "cert.PEM", "accounts.json", "Accounts.JSON", ".credentials.json", "bridge_token.key",
           ".git/config", "sub/.ssh/id_x", "id_ed25519"]
for s in SECRETS:
    if s != ".ENV" and s != "Accounts.JSON":
        w(root / s)
w(root / "priv" / "s.txt"); w(outside / "o.txt"); w(sib / "x.txt")

try:
    # 1. empty roots: nothing at all
    check(fsroots.roots() == [], "empty FS_ROOTS -> no roots")
    check(status_of(fsroots.resolve, "0", "a.txt") == 403, "empty roots: /fs/0/a.txt refused (default deny)")
    check(status_of(fsroots.from_user_path, str(root / "a.txt")) == 403, "empty roots: a message path is refused")

    os.environ["FS_ROOTS"] = str(root)
    os.environ["FS_PRIVATE"] = str(root / "priv")
    check(len(fsroots.roots()) == 1, "one root configured")
    # positive controls
    check(status_of(fsroots.resolve, "0", "a.txt") == 200, "positive: file inside the root is served")
    check(status_of(fsroots.resolve, "0", "sub/b.md") == 200, "positive: file in a subfolder is served")
    check(status_of(fsroots.resolve, "0", "") == 200, "boundary: the root folder itself")
    check(status_of(fsroots.from_user_path, str(root / "sub" / "b.md")) == 200, "positive: message path inside the root")
    check(status_of(fsroots.resolve, "0", "missing.txt") == 404, "missing file inside the root -> 404")
    check(status_of(fsroots.resolve, "1", "a.txt") == 403, "boundary: root index one past the end -> 403")
    check(status_of(fsroots.resolve, "x", "a.txt") == 403, "non-numeric root index -> 403")
    if IS_WIN:
        check(status_of(fsroots.from_user_path, "file:///" + str(root / "a.txt").replace("\\", "/").replace(" ", "%20")) == 200,
              "positive: file:/// URL inside the root")
        check(status_of(fsroots.from_user_path, str(root / "a.txt").replace("\\", "/")) == 200, "positive: forward-slash Windows path")

    # 2. traversal
    for rest in ("../outside/o.txt", "sub/../a.txt", "./a.txt", "sub//b.md", "..", "sub\\b.md", "..\\outside\\o.txt", "sub/b.md/.."):
        check(status_of(fsroots.resolve, "0", rest) == 403, "traversal refused: %r" % rest)
    check(status_of(fsroots.from_user_path, str(root) + os.sep + ".." + os.sep + "outside" + os.sep + "o.txt") == 403, "message path with '..' refused")
    check(status_of(fsroots.from_user_path, "a.txt") == 403, "relative message path refused")
    check(status_of(fsroots.from_user_path, str(outside / "o.txt")) == 403, "message path outside the roots -> 403")
    check(status_of(fsroots.from_user_path, str(sib / "x.txt")) == 403, "boundary: sibling folder 'root2' is not inside 'root' (prefix + separator)")

    # 3. Windows path forms
    for rest in ("a.txt:evil", "a.txt::$DATA", "con", "NUL.txt", "com1.md", "CONIN$", "a.txt.", "a.txt ", "a*.txt", "a?.txt", "a\x01.txt"):
        check(status_of(fsroots.resolve, "0", rest) == 403, "refused name: %r" % rest)
    for raw in ("\\\\server\\share\\a.txt", "//server/share/a.txt", "\\\\?\\" + str(root / "a.txt"), "\\\\.\\" + str(root / "a.txt"),
                "file://server/share/a.txt", str(root / "a.txt") + ":evil", ""):
        check(status_of(fsroots.from_user_path, raw) in (400, 403), "refused message path: %r" % raw[:40])

    # 4. junctions
    if IS_WIN:
        r1 = subprocess.run(["cmd", "/c", "mklink", "/J", str(LINKS[0]), str(outside)], capture_output=True)
        r2 = subprocess.run(["cmd", "/c", "mklink", "/J", str(LINKS[1]), str(root / "sub")], capture_output=True)
        if r1.returncode == 0 and r2.returncode == 0:
            check(status_of(fsroots.resolve, "0", "jout/o.txt") == 403, "junction leading out of the root -> 403")
            check(status_of(fsroots.from_user_path, str(LINKS[0] / "o.txt")) == 403, "message path through an escaping junction -> 403")
            check(status_of(fsroots.resolve, "0", "jin/b.md") == 200, "positive: junction that stays inside the root is served")
        else:
            check(False, "could not create the junctions", (r1.stderr, r2.stderr))
    else:
        os.symlink(str(outside), str(LINKS[0]))
        check(status_of(fsroots.resolve, "0", "jout/o.txt") == 403, "symlink leading out of the root -> 403")

    # 5. secret names
    for s in SECRETS:
        check(status_of(fsroots.resolve, "0", s) == 403, "secret refused inside a root: %s" % s)
        check(status_of(fsroots.from_user_path, str(root / s)) == 403, "secret refused as a message path: %s" % s)
    if IS_WIN:
        buf = ctypes.create_unicode_buffer(1024)
        n = ctypes.windll.kernel32.GetShortPathNameW(str(root / "accounts.json"), buf, 1024)
        short = os.path.basename(buf.value) if n else ""
        if short and short.lower() != "accounts.json":
            check(status_of(fsroots.resolve, "0", short) == 403, "8.3 short name of accounts.json (%s) refused after realpath" % short)
        else:
            print("NOTE 8.3 short names are off on this volume: short-name case not applicable")

    # 6. private folders
    check(status_of(fsroots.resolve, "0", "priv/s.txt") == 403, "FS_PRIVATE folder inside a root -> 403")
    app_dir = os.path.normcase(os.path.realpath(HERE.parent))
    check(any(os.path.normcase(p) == app_dir for p in fsroots.private()), "the app's install folder is always private")

    # 7. a filesystem root as a root
    os.environ["FS_ROOTS"] = os.path.splitdrive(str(tmp))[0] + "\\" if IS_WIN else "/"
    check(fsroots.roots() == [], "boundary: a filesystem root is refused as a root")
    os.environ["FS_ROOTS"] = str(root) + os.pathsep + str(tmp / "nope")
    check(len(fsroots.roots()) == 1, "a root that does not exist is skipped")
    check(fsroots.url_of(str(root / "sub" / "b.md")) == "/fs/0/sub/b.md", "url_of gives the root-index URL")

    # 8. Claude profile files
    fake = tmp / "fake"
    fh, acc = fake / "fakehome", fake / "acc"
    for rel in (".claude.json", ".claude.json.backup.1700000000", ".claude/settings.json", ".claude/projects/p/s.jsonl"):
        w(fh / rel)
    for rel in ("p1/.claude.json", "p1/settings.json", "p1/projects/x.jsonl", "p1/history.jsonl"):
        w(acc / rel)
    w(fake / "notes.txt")
    os.environ.update({"FS_ROOTS": str(fake), "CLAUDE_HOME": str(fh / ".claude"), "CLAUDE_ACC_ROOT": str(acc)})
    os.environ.pop("FS_PRIVATE", None)
    check(status_of(fsroots.resolve, "0", "notes.txt") == 200, "positive: a plain file next to the profile is served")
    for rel in ("fakehome/.claude.json", "fakehome/.claude.json.backup.1700000000", "fakehome/.claude/settings.json",
                "fakehome/.claude/projects/p/s.jsonl", "acc/p1/.claude.json", "acc/p1/settings.json", "acc/p1/projects/x.jsonl", "acc/p1/history.jsonl"):
        check(status_of(fsroots.resolve, "0", rel) == 403, "Claude profile file refused: %s" % rel)
    os.environ.pop("CLAUDE_HOME"); os.environ.pop("CLAUDE_ACC_ROOT")
    check(status_of(fsroots.resolve, "0", "acc/p1/settings.json") == 200, "control: without CLAUDE_ACC_ROOT the folder is an ordinary one (the setting is what protects it)")
    check(status_of(fsroots.resolve, "0", "fakehome/.claude.json") == 403, ".claude.json is refused by name even without the settings")

    # 9. home / AppData as roots, AppData private, secret stores by name
    home = tmp / "h1"
    w(home / "proj" / "x.txt"); w(home / "AppData" / "Roaming" / "Claude" / "claude_desktop_config.json")
    os.environ["BRIDGE_USER_HOME"] = str(home)
    for r, what in ((home, "the home folder itself"), (tmp, "a folder that contains the home folder")):
        os.environ["FS_ROOTS"] = str(r)
        check(fsroots.roots() == [], "root refused: %s" % what, fsroots.roots())
    os.environ["FS_ROOTS"] = str(home / "proj")
    check(len(fsroots.roots()) == 1 and status_of(fsroots.resolve, "0", "x.txt") == 200, "positive: a project folder inside the home is accepted")
    os.environ["FS_ROOTS"] = str(home / "AppData")
    check(len(fsroots.roots()) == 1 and status_of(fsroots.resolve, "0", "Roaming/Claude/claude_desktop_config.json") == 403,
          "a home's AppData folder is private (desktop app config refused)")
    import appdata
    cands = [str(p) for p in appdata.candidates(str(home))]
    check(cands and all(any(fsroots.inside(c, p) for p in fsroots.private()) for c in cands), "appdata.candidates() folders are private", cands)
    os.environ.pop("BRIDGE_USER_HOME")
    ad = tmp / "ad"; w(ad / "x.txt")
    old_ad = os.environ.get("APPDATA")
    os.environ["APPDATA"] = str(ad); os.environ["FS_ROOTS"] = str(ad)
    check(fsroots.roots() == [], "root refused: equal to %APPDATA%")
    if old_ad is None:
        os.environ.pop("APPDATA")
    else:
        os.environ["APPDATA"] = old_ad
    store = tmp / "stores"
    STORES = [".config/gh/hosts.yml", ".config/gcloud/creds.json", ".terraform.d/credentials.tfrc.json", ".m2/settings.xml",
              "Chrome/User Data/Default/Login Data", "Chrome/User Data/Default/Cookies", "Chrome/User Data/Default/Web Data",
              "Code/User/globalStorage/state.vscdb", ".npmrc", ".pypirc", ".netrc", "_netrc", ".docker/config.json", ".kube/config", ".azure/x"]
    for s in STORES:
        w(store / s)
    w(store / "plain.txt")
    os.environ["FS_ROOTS"] = str(store)
    check(status_of(fsroots.resolve, "0", "plain.txt") == 200, "positive: plain file among the secret stores")
    for s in STORES:
        check(status_of(fsroots.resolve, "0", s) == 403, "secret store refused by name: %s" % s)
finally:
    for p in LINKS:
        unlink_junction(p)

print("\n%d passed, %d failed" % (passed, len(fails)))
sys.exit(1 if fails else 0)
