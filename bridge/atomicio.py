r"""Atomic file replacement that survives a transient Windows sharing violation.

The same file lives in web\ and bridge\ (bridge\test_atomicio.py checks that the two copies are identical).

Why: on Windows os.replace(tmp, dst) fails with PermissionError (WinError 5 access denied, 32 sharing violation, 33 lock violation) while
another handle to `dst` is open without FILE_SHARE_DELETE (another bridge thread reading it, the web server, Defender, the indexer).
Microsoft documents a sharing violation as a transient condition that ends when the other handle is closed, so the right reaction is a
short bounded retry, not an immediate failure. Seen in practice: "Allow" on a session-spawn request failed with WinError 5 on a
state file of the bridge, and the same action a few minutes later worked.

  atomicio.write_json(path, obj)          # serialise first, then unique temp file, then replace_file (retried), one writer per path at a time
  atomicio.write_text(path, text)
  atomicio.replace_file(tmp, dst)         # for callers that build the temp file themselves
  atomicio.read_text(path)                # whole file read and closed at once; retried while a writer is replacing it (same bound)

Every failed attempt is logged at WARNING with the path (so the real holder can be found); after RETRY_BUDGET seconds AtomicReplaceError
(a PermissionError subclass, so old `except OSError` handlers keep working) is raised with path, attempts and elapsed time.
"""
import json
import logging
import os
import threading
import time

log = logging.getLogger("atomicio")

# Basis of the bound: the holders named above keep a handle for the length of one small read or one antivirus/indexer scan of a file of a
# few KB (milliseconds to a few hundred ms); the first delay is 10 ms and doubles up to 200 ms, so a 2 s budget is ~12 attempts, about
# 10x longer than a typical read. Longer than that is no longer "transient": the caller must hear about it (and the WARNING lines say who).
# This is a starting value; the logged elapsed times of real failures are the measured baseline to tune it with.
RETRY_BUDGET = 2.0
FIRST_DELAY = 0.01
MAX_DELAY = 0.2
_SHARING_WINERRORS = (5, 32, 33)

_guard = threading.Lock()
_path_locks = {}


class AtomicReplaceError(PermissionError):
    """os.replace kept failing with a sharing/access error for the whole retry budget."""


def _transient(e):
    return isinstance(e, PermissionError) or getattr(e, "winerror", None) in _SHARING_WINERRORS


def _norm(path):
    return os.path.normcase(os.path.abspath(str(path)))


def path_lock(path):
    """The in-process lock of one destination path (re-entrant)."""
    k = _norm(path)
    with _guard:
        if k not in _path_locks:
            _path_locks[k] = threading.RLock()
        return _path_locks[k]


def replace_file(tmp, dst, *, budget=None, _replace=os.replace, _sleep=time.sleep, _clock=time.monotonic):
    """os.replace(tmp, dst), retried while Windows reports a sharing violation. Returns the number of attempts used.
    On final failure the temp file is removed and AtomicReplaceError is raised. Other errors (missing tmp, ...) are raised at once."""
    budget = RETRY_BUDGET if budget is None else budget
    start = _clock()
    delay = FIRST_DELAY
    attempt = 0
    while True:
        attempt += 1
        try:
            _replace(tmp, dst)
            if attempt > 1:
                log.warning("atomicio: replace of %s succeeded on attempt %d after %.3f s", dst, attempt, _clock() - start)
            return attempt
        except OSError as e:
            if not _transient(e):
                raise
            elapsed = _clock() - start
            log.warning("atomicio: replace %s -> %s failed (attempt %d, %.3f s): %s", tmp, dst, attempt, elapsed, e)
            if elapsed + delay > budget:
                try:
                    os.remove(tmp)
                except OSError:
                    pass
                msg = "could not replace %s: still held open by another process or thread after %d attempts in %.3f s (%s)" % (dst, attempt, elapsed, e)
                log.warning("atomicio: %s", msg)
                raise AtomicReplaceError(e.errno, msg) from e
            _sleep(delay)
            delay = min(delay * 2, MAX_DELAY)


def read_text(path, *, encoding="utf-8-sig", budget=None, _sleep=time.sleep, _clock=time.monotonic):
    """The whole file, read in one short open/close. A PermissionError while a writer is replacing the file is retried within the same
    bound as replace_file (a reader that gave up used to look like "no data" and the next writer could save that emptiness).
    FileNotFoundError and other errors are raised at once."""
    budget = RETRY_BUDGET if budget is None else budget
    start = _clock()
    delay = FIRST_DELAY
    attempt = 0
    while True:
        attempt += 1
        try:
            with open(path, "rb") as f:
                data = f.read()
            return data.decode(encoding)
        except OSError as e:
            if not _transient(e) or isinstance(e, FileNotFoundError):
                raise
            elapsed = _clock() - start
            log.warning("atomicio: read of %s failed (attempt %d, %.3f s): %s", path, attempt, elapsed, e)
            if elapsed + delay > budget:
                raise
            _sleep(delay)
            delay = min(delay * 2, MAX_DELAY)


def write_text(path, text, *, encoding="utf-8", **kw):
    """Atomic write. `text` is already computed, so the file is opened only when its whole new content exists."""
    path = str(path)
    data = text.encode(encoding)
    tmp = "%s.%d.%d.tmp" % (path, os.getpid(), threading.get_ident())
    with path_lock(path):
        try:
            with open(tmp, "wb") as f:
                f.write(data)
        except BaseException:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise
        try:
            replace_file(tmp, path, **kw)
        except BaseException:                          # replace_file removes the temp file only after a sharing-violation timeout
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise


def write_json(path, obj, *, indent=1, ensure_ascii=False, **kw):
    write_text(path, json.dumps(obj, ensure_ascii=ensure_ascii, indent=indent), **kw)
