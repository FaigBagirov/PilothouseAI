"""Allow-listed folders ("roots") of the read-only file viewer (/fs, fs_view.py) and the Checklist tab of the Claude page.

Settings (environment variables; run.py sets them from config.toml [fs]):
  FS_ROOTS        folders whose files may be viewed, os.pathsep-separated (";" on Windows, ":" elsewhere).
                  EMPTY (the default) = nothing is served: every /fs request answers "Not allowed".
                  Refused as roots (too broad, logged at start with the key name): a filesystem root ("C:\\", "/"), and any folder
                  that is or contains the user's home folder, %APPDATA% or %LOCALAPPDATA% (home folders hold many secret stores a
                  name list cannot cover). List project folders inside the home folder instead. A missing folder is skipped.
  FS_PRIVATE      extra files or folders that are never served even inside a root (os.pathsep-separated). The app's own folders are
                  always private (see private()): its install folder, data folder, bridge folder, the Claude config / accounts folders,
                  the bridge token file, every home folder's AppData and the Claude desktop app data folders (appdata.candidates()).
  FS_MAX_FILE_MB  a bigger file is refused with 413 (default 2048).

Every check runs on the REAL path (symlinks, junctions and 8.3 short names resolved by os.path.realpath), and also on the names the
request gave: a path is served only when
  (1) every given segment is a plain name: no "", ".", "..", "\\", ":" (alternate data streams), wildcard or control characters, no trailing
      dot or space, no Windows device name (CON, NUL, COM1 ...);
  (2) the real path is a normal local path (no UNC "\\\\server\\share", no "\\\\?\\" or "\\\\.\\" form) inside one of the roots
      (comparison: normcase + prefix with a separator, so "D:\\ab" is not inside "D:\\a");
  (3) no segment (given or real, below the root) is a secret name (DENY_NAMES, DENY_EXT, ".env.*") or a secret folder (DENY_DIRS);
  (4) the real path is not inside a private folder (or equal to a private file).
Read-only: nothing here writes anything.
"""
import os
import re
from pathlib import Path
from urllib.parse import unquote

IS_WIN = os.name == "nt"
HERE = Path(__file__).resolve().parent

_BAD_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f\x7f]')
_DEVICE = re.compile(r"^(con|prn|aux|nul|conin\$|conout\$|clock\$|com[0-9\u00b9\u00b2\u00b3]|lpt[0-9\u00b9\u00b2\u00b3])$", re.I)
MAX_SEGS = 60
MAX_SEG_LEN = 255
MAX_PATH_LEN = 1000

# Secret files and folders: never served, never listed, whatever the roots say (lower-case comparison).
DENY_NAMES = {".env", "accounts.json", ".credentials.json", "credentials.json", ".git-credentials", ".netrc", "_netrc", ".npmrc", ".pypirc",
              ".claude.json",                                              # Claude Code's global config (account, MCP env keys, history)
              "login data", "login data for account", "cookies", "web data", "state.vscdb",     # browser profile / editor secret stores
              "bridge_token.key", "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519", "authorized_keys", "known_hosts", ".htpasswd"}
DENY_EXT = {".key", ".pem", ".pfx", ".p12", ".ppk", ".kdbx", ".jks", ".keystore", ".gpg", ".asc"}
DENY_PREFIX = (".env.", ".claude.json.")                                   # .env.local, .claude.json.backup...
DENY_DIRS = {".git", ".ssh", ".gnupg", ".aws", ".azure", ".kube", ".docker", ".config", ".terraform.d", ".m2"}


class FsError(Exception):
    def __init__(self, status, text):
        super().__init__(text)
        self.status, self.text = status, text


def _split_env(name):
    return [x.strip() for x in os.environ.get(name, "").split(os.pathsep) if x.strip()]


def _n(p):
    return os.path.normcase(p)


def _plain_local(real):
    """A normal local absolute path: a drive path on Windows (no UNC / \\\\?\\ / \\\\.\\ form), an absolute path elsewhere."""
    if IS_WIN:
        return bool(re.match(r"^[A-Za-z]:\\", real)) and not real.startswith("\\\\")
    return real.startswith("/") and not real.startswith("//")


def _is_fs_root(real):
    return len(real.rstrip("\\/")) <= (2 if IS_WIN else 0)            # "C:\" -> "C:", "/" -> ""


def inside(real, base):
    n, b = _n(real), _n(base)
    return n == b or n.startswith(b.rstrip("\\/") + os.sep)


_cache = {"key": None, "roots": [], "private": []}
_KEY_ENV = ("FS_ROOTS", "FS_PRIVATE", "HOME", "USERPROFILE", "BRIDGE_USER_HOME", "APPDATA", "LOCALAPPDATA", "WEB_SIMPLE_DATA_DIR", "BRIDGE_DIR",
            "CLAUDE_HOME", "BRIDGE_CLAUDE_DIR", "CLAUDE_ACC_ROOT", "CLAUDE_APP_DATA", "CLAUDE_BRIDGE_TOKEN_FILE", "CLAUDE_BRIDGE_UPLOADS")


def _load():
    key = tuple(os.environ.get(k, "") for k in _KEY_ENV)
    if _cache["key"] == key:
        return
    roots = []
    for r in _split_env("FS_ROOTS"):
        try:
            real = os.path.realpath(os.path.expanduser(r))
        except (OSError, ValueError):
            continue
        if not os.path.isabs(r) or not _plain_local(real) or _is_fs_root(real) or not os.path.isdir(real):
            print("fs: [fs] roots entry %r skipped (must be an existing absolute folder, not a filesystem root, not a network path)" % r, flush=True)
            continue
        wide = [s for s in _sensitive() if inside(s, real)]
        if wide:
            print("fs: [fs] roots entry %r REFUSED: it is or contains %s (the home folder / AppData hold secret stores); list a project folder "
                  "inside it instead" % (r, wide[0]), flush=True)
            continue
        if all(_n(real) != _n(x) for x in roots):
            roots.append(real)
    _cache.update(key=key, roots=roots, private=_private())


def _homes():
    out = [os.path.expanduser("~")]
    for name in ("USERPROFILE", "BRIDGE_USER_HOME"):
        v = os.environ.get(name, "").strip()
        if v:
            out.append(v)
    return out


def _sensitive():
    """Folders a root may not be equal to or contain: the home folders and the AppData folders."""
    out = []
    for c in _homes() + [os.environ.get(k, "").strip() for k in ("APPDATA", "LOCALAPPDATA")]:
        if not c:
            continue
        try:
            out.append(os.path.realpath(c))
        except (OSError, ValueError):
            continue
    return out


def _private():
    cands = [str(HERE.parent)]                                    # the app's install folder (config, .env, data by default)
    for h in _homes():                                            # AppData of every home and the Claude desktop app data folders
        cands.append(os.path.join(h, "AppData"))
        try:
            import appdata                                         # next to this file (web/ and bridge/ have the same copy)
            cands += [str(p) for p in appdata.candidates(h)]
        except Exception as e:                                     # a broken probe must not open the folders: they stay listed below
            print("fs: appdata.candidates failed: %s" % e.__class__.__name__, flush=True)
    for k in ("APPDATA", "LOCALAPPDATA"):
        if os.environ.get(k, "").strip():
            cands.append(os.environ[k].strip())
    for name in ("WEB_SIMPLE_DATA_DIR", "BRIDGE_DIR", "CLAUDE_HOME", "BRIDGE_CLAUDE_DIR", "CLAUDE_ACC_ROOT", "CLAUDE_APP_DATA",
                 "CLAUDE_BRIDGE_TOKEN_FILE", "CLAUDE_BRIDGE_UPLOADS"):
        v = os.environ.get(name, "").strip()
        if v:
            cands.append(v)
    home = os.environ.get("BRIDGE_USER_HOME", "").strip()
    for h in ([home] if home else []) + [os.path.expanduser("~")]:      # default Claude profile, extra account profiles, the app's bridge folder
        cands += [os.path.join(h, ".claude"), os.path.join(h, ".claude-acc"), os.path.join(h, ".pilothouseai")]
    tok = os.environ.get("CLAUDE_BRIDGE_TOKEN_FILE", "").strip()
    if tok:
        cands.append(os.path.dirname(tok))
    cands += _split_env("FS_PRIVATE")
    out = []
    for c in cands:
        try:
            real = os.path.realpath(c)
        except (OSError, ValueError):
            continue
        if real and all(_n(real) != _n(x) for x in out):
            out.append(real)
    return out


def roots():
    """The usable roots (real paths, original case), in config order; the index is part of the /fs URL."""
    _load()
    return list(_cache["roots"])


def private():
    _load()
    return list(_cache["private"])


def max_file_bytes():
    try:
        mb = int(os.environ.get("FS_MAX_FILE_MB", "") or 2048)
    except ValueError:
        mb = 2048
    return max(1, mb) * 1024 * 1024


def denied_name(name):
    low = name.lower().rstrip(". ")
    return low in DENY_NAMES or low in DENY_DIRS or os.path.splitext(low)[1] in DENY_EXT or low.startswith(DENY_PREFIX)


def check_segment(s):
    if (not s or s in (".", "..") or len(s) > MAX_SEG_LEN or _BAD_CHARS.search(s) or s[-1] in ". "
            or _DEVICE.match(s.split(".", 1)[0].strip(" "))):
        raise FsError(403, "path not allowed")


def split_url_rest(rest):
    """'a b/c.md' (already URL-decoded by the router) -> (['a b', 'c.md'], trailing_slash). Raises FsError on anything suspicious."""
    if rest is None or len(rest) > MAX_PATH_LEN:
        raise FsError(400, "bad path")
    if rest == "":
        return [], True
    segs = rest.split("/")
    trailing = segs[-1] == ""
    if trailing:
        segs = segs[:-1]
    if len(segs) > MAX_SEGS:
        raise FsError(400, "path too deep")
    for s in segs:
        check_segment(s)
    return segs, trailing


def _root_of(real):
    for i, r in enumerate(roots()):
        if inside(real, r):
            return i, r
    return None, None


def check_real(real, given_segs=()):
    """Raises FsError(403) unless `real` may be served (see the module rules). -> (root index, root)."""
    if not _plain_local(real):
        raise FsError(403, "path not allowed")
    idx, root = _root_of(real)
    if root is None:
        raise FsError(403, "outside the allowed folders")
    below = os.path.relpath(real, root).split(os.sep) if _n(real) != _n(root) else []
    for s in list(given_segs) + [x for x in below if x not in ("", ".")]:
        if denied_name(s):
            raise FsError(403, "this kind of file is never served")
    for p in private():
        if inside(real, p):
            raise FsError(403, "this file belongs to the app itself and is never served")
    return idx, root


def resolve(index, rest):
    """URL /fs/<index>/<rest> -> (real path, trailing slash). Raises FsError (403 outside / refused, 404 missing)."""
    rs = roots()
    if not rs:
        raise FsError(403, "no folders are allowed (the [fs] roots list is empty)")
    if not re.fullmatch(r"[0-9]{1,3}", index or "") or int(index) >= len(rs):
        raise FsError(403, "path not allowed")
    segs, trailing = split_url_rest(rest)
    given = os.path.join(rs[int(index)], *segs) if segs else rs[int(index)]
    try:
        real = os.path.realpath(given)
    except (OSError, ValueError):
        raise FsError(403, "path not allowed")
    check_real(real, segs)
    if not os.path.exists(real):
        raise FsError(404, "not found")
    return real, trailing


def from_user_path(raw):
    """A path as written in a message: 'D:\\a b\\c.md', 'D:/a/c.md', 'file:///D:/a%20b/c.md', 'file:///home/u/c.md' (and '/home/u/c.md' off
    Windows) -> the real path. Raises FsError(403) for anything else (relative, UNC, \\\\?\\, ADS, device names, '..')."""
    p = (raw or "").strip()
    if not p or len(p) > MAX_PATH_LEN or "\x00" in p:
        raise FsError(400, "bad path")
    if p[:8].lower() == "file:///":
        p = unquote(p[8:])
        if not IS_WIN:
            p = "/" + p
    elif p[:5].lower() == "file:":
        raise FsError(403, "path not allowed")                  # file://host/share = a network path
    if IS_WIN:
        m = re.match(r"^([A-Za-z]):[\\/](.*)$", p, re.S)
        if not m:
            raise FsError(403, "path not allowed")
        head, tail = m.group(1).upper() + ":\\", m.group(2)
    else:
        if not p.startswith("/") or p.startswith("//"):
            raise FsError(403, "path not allowed")
        head, tail = "/", p[1:]
    segs = [s for s in re.split(r"[\\/]", tail)]
    if segs and segs[-1] == "":
        segs = segs[:-1]
    if len(segs) > MAX_SEGS:
        raise FsError(400, "path too deep")
    for s in segs:
        check_segment(s)
    try:
        real = os.path.realpath(os.path.join(head, *segs))
    except (OSError, ValueError):
        raise FsError(403, "path not allowed")
    check_real(real, segs)
    return real


def url_of(real):
    """The /fs URL of a real path that passed check_real."""
    from urllib.parse import quote
    idx, root = _root_of(real)
    if root is None:
        return None
    rel = os.path.relpath(real, root) if _n(real) != _n(root) else ""
    parts = [x for x in rel.split(os.sep) if x and x != "."]
    return "/fs/%d/" % idx + "/".join(quote(x, safe="") for x in parts)
