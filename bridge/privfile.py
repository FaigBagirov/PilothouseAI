"""Owner-only files for secrets (API key files, console-host spec files that carry the full environment).

  ok, why = privfile.lock_down(path)              # owner-only ACL on an existing file; best effort, (False, reason) when it fails
  ok, why = privfile.write_private(path, text)    # empty temp file -> ACL -> content -> fsync -> atomic replace

Windows: no inherited rights, full control for the current user and SYSTEM only (icacls). Elsewhere: chmod 600.
The secret is never written into a file with default rights: the ACL is set on the EMPTY temp file first. A failed ACL does not stop the
write (the files live in the bridge's own state folder); the caller reports / logs the returned reason.
"""
import os
import re
import subprocess
import threading

import atomicio

NO_WINDOW = 0x08000000
_who = [None]
_who_lock = threading.Lock()
_seq = [0]


def _run(argv, timeout=30):
    return subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
                          stdin=subprocess.DEVNULL, creationflags=NO_WINDOW if os.name == "nt" else 0)


def _whoami():
    with _who_lock:
        if _who[0] is None:
            who = _run(["whoami"], 10).stdout.strip()
            if re.fullmatch(r"[\w .$-]+(\\[\w .$-]+)?", who):
                _who[0] = who                       # cached: the user of this process does not change
        return _who[0]


def lock_down(path):
    """Owner-only access for one file. -> (True, "") or (False, why)."""
    try:
        if os.name != "nt":
            os.chmod(path, 0o600)
            return True, ""
        who = _whoami()
        if not who:
            return False, "cannot determine the Windows user"
        res = _run(["icacls", str(path), "/inheritance:r", "/grant:r", who + ":F", "*S-1-5-18:F"], 20)
        if res.returncode != 0:
            return False, "icacls exit %s: %s" % (res.returncode, (res.stderr or res.stdout).strip()[:150])
    except (OSError, subprocess.SubprocessError) as e:
        return False, "%s: %s" % (type(e).__name__, str(e)[:150])
    return True, ""


def write_private(path, text):
    """Write `text` (UTF-8) to `path` so that it never exists with default rights. -> (acl_ok, acl_why). Raises OSError when the file
    cannot be written (the temp file is removed then)."""
    final = str(path)
    with _who_lock:
        _seq[0] += 1
        n = _seq[0]
    tmp = "%s.%d.%d.tmp" % (final, os.getpid(), n)          # unique per writer: two threads never share a temp file
    fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        os.close(fd)                                        # empty file first: the ACL is in place before any secret is written
        acl_ok, acl_why = lock_down(tmp)
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        atomicio.replace_file(tmp, final)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise
    return acl_ok, acl_why
