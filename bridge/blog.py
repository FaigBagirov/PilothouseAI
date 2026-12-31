"""Rotating log of the PilothouseAI bridge service: <BASE>/logs/bridge.log (5 MB x 5 files).

Everything that matters for "why did a console process end" goes here: console start / stop / exit (pid, exit code, reason, who asked),
hand-overs, rival process detections, idle closes, warnings and errors. stdout / stderr of the service are copied into the same file
(the production service runs without a console window, so before this log its output went nowhere).
"""
import logging
import re
import logging.handlers
import sys
import threading
import time
from pathlib import Path

_logger = logging.getLogger("bridge")
_ready = False
logging.raiseExceptions = False          # a failing log write (disk full) must never raise, print or recurse through the stderr copy
status = {"ok": True, "errors": 0, "last_error": "", "last_t": 0}   # shown in /health: log writes that failed (the service keeps running, logs are dropped)


class _SafeHandler(logging.handlers.RotatingFileHandler):
    def handleError(self, record):
        status["ok"] = False
        status["errors"] += 1
        status["last_t"] = int(time.time())
        try:
            status["last_error"] = str(sys.exc_info()[1])[:200]
        except Exception:
            pass

    def emit(self, record):
        try:
            super().emit(record)
            if not status["ok"] and time.time() - status["last_t"] > 60:
                status["ok"] = True               # writes work again
        except Exception:
            self.handleError(record)


def setup(base):
    """Open <base>/logs/bridge.log; safe to call twice. Returns the log path."""
    global _ready
    path = Path(base) / "logs" / "bridge.log"
    if _ready:
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    h = _SafeHandler(path, maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8", delay=True)
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", "%Y-%m-%d %H:%M:%S"))
    _logger.addHandler(h)
    _logger.setLevel(logging.INFO)
    _logger.propagate = False
    _ready = True
    return path


def info(msg, *a):
    _logger.info(msg, *a)


def warn(msg, *a):
    _logger.warning(msg, *a)


def error(msg, *a):
    _logger.error(msg, *a)


_QUIET = re.compile(r'^\d\d:\d\d:\d\d "GET [^"]*" 200 ')          # successful page polling would fill the log
_PROBLEM = re.compile(r"Traceback|Error|error|failed|FAILED|exception|Exception|unexpected| 4\d\d | 5\d\d ")


class _Tee:
    """Replaces sys.stdout / sys.stderr: text still goes to the original stream (when there is one) and every full line to the log."""

    def __init__(self, orig, level):
        self.orig, self.level, self.buf, self.last = orig, level, "", level
        self.lock = threading.Lock()

    def write(self, s):
        if self.orig is not None:
            try:
                self.orig.write(s)
            except Exception:
                pass
        with self.lock:
            self.buf += s
            while "\n" in self.buf:
                line, self.buf = self.buf.split("\n", 1)
                if line.strip() and not _QUIET.match(line):
                    lvl = self.level
                    if lvl == logging.WARNING and not _PROBLEM.search(line):
                        lvl = self.last if (line[:1] in " 	" or line.startswith("Traceback")) else logging.INFO   # stderr also carries ordinary messages
                    self.last = lvl
                    _logger.log(lvl, "%s", line.rstrip())
        return len(s)

    def flush(self):
        if self.orig is not None:
            try:
                self.orig.flush()
            except Exception:
                pass

    def isatty(self):
        return False

    def fileno(self):
        if self.orig is not None:
            return self.orig.fileno()
        raise OSError("no fileno")

    @property
    def encoding(self):
        return getattr(self.orig, "encoding", None) or "utf-8"


def capture_streams():
    """stdout / stderr of this process into the log, plus uncaught exceptions of the main thread and of other threads."""
    sys.stdout = _Tee(sys.stdout, logging.INFO)
    sys.stderr = _Tee(sys.stderr, logging.WARNING)

    def hook(tp, val, tb):
        _logger.error("uncaught exception", exc_info=(tp, val, tb))
    sys.excepthook = hook

    def thook(args):
        _logger.error("uncaught exception in thread %s", getattr(args.thread, "name", "?"), exc_info=(args.exc_type, args.exc_value, args.exc_traceback))
    threading.excepthook = thook
