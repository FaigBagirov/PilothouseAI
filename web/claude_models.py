"""Model list for the Claude page selector: read from the public Anthropic docs page, cached 24 h, static fallback.
OPT-IN: used only when config.toml has `[claude] models_from_docs = true` (env CLAUDE_MODELS_FROM_DOCS=1) and `[claude] models` is empty.
The one outgoing request is a plain GET of the public docs page: no key, no cookies, no account, no session or user data, a generic User-Agent.
The fetch function is injectable (tests never touch the network)."""
import json
import logging
import os
import re
import threading
import time
import urllib.request
from pathlib import Path

log = logging.getLogger("claude_models")

DOCS_URL = "https://platform.claude.com/docs/en/models/overview"
CACHE_TTL = 24 * 3600
FETCH_TIMEOUT = 20
KEEP_PER_FAMILY = 2
FAMILIES = ("fable", "opus", "sonnet", "haiku")
MIN_IDS = 3          # fewer ids than this = the page format changed (basis: the page lists several models per family)
UA = "model-list-refresh/1.0"
# minor part: 1-2 digits, not followed by more digits (so a date suffix like -20250514 never matches)
ID_RE = re.compile(r"claude-(opus|sonnet|haiku|fable)-(\d+)-(\d{1,2})(?!\d)")

STATIC = [["claude-fable-5-2", "Fable 5.2"], ["claude-fable-5-1", "Fable 5.1"], ["claude-opus-5-6", "Opus 5.6"],
          ["claude-sonnet-5-6", "Sonnet 5.6"], ["claude-opus-5-5", "Opus 5.5"], ["claude-sonnet-5-5", "Sonnet 5.5"],
          ["claude-haiku-5-5", "Haiku 5.5"]]

CACHE_FILE = Path(os.environ.get("CLAUDE_MODELS_CACHE") or (Path(os.environ.get("WEB_SIMPLE_DATA_DIR") or Path(__file__).parent) / "state" / "claude_models_cache.json"))
_lock = threading.Lock()
_refreshing = False


def enabled():
    """True only when the owner switched the docs lookup on ([claude] models_from_docs = true -> CLAUDE_MODELS_FROM_DOCS=1)."""
    return os.environ.get("CLAUDE_MODELS_FROM_DOCS", "").strip().lower() in ("1", "true", "yes", "on")


def extract_ids(html):
    """-> set of (family, major, minor) found in the page text."""
    return {(m.group(1), int(m.group(2)), int(m.group(3))) for m in ID_RE.finditer(html or "")}


def label(fam, major, minor):
    return "%s %d.%d" % (fam.capitalize(), major, minor)


def build_list(found, static=None):
    """Merge found versions with the static list; keep the KEEP_PER_FAMILY newest per family; ordered by family, newest first."""
    vers = set(found)
    for mid, _ in (STATIC if static is None else static):
        m = ID_RE.fullmatch(mid)
        if m:
            vers.add((m.group(1), int(m.group(2)), int(m.group(3))))
    out = []
    for fam in FAMILIES:
        mine = sorted((v for v in vers if v[0] == fam), key=lambda v: (v[1], v[2]), reverse=True)[:KEEP_PER_FAMILY]
        out += [["claude-%s-%d-%d" % v, label(*v)] for v in mine]
    return out


def default_fetch():
    req = urllib.request.Request(DOCS_URL, headers={"User-Agent": UA, "Accept": "text/html"})
    with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT) as r:
        return r.read().decode("utf-8", "replace")


def read_cache(path=None):
    try:
        d = json.loads(Path(path or CACHE_FILE).read_text(encoding="utf-8"))
        if isinstance(d.get("models"), list) and d["models"]:
            return d
    except Exception:
        pass
    return None


def refresh(fetch=None, path=None, now=None):
    """Fetch, parse, write the cache. True on success. A failure keeps the old cache and logs one warning; never raises."""
    path = Path(path or CACHE_FILE)
    try:
        found = extract_ids((fetch or default_fetch)())
        if len(found) < MIN_IDS:
            raise ValueError("only %d model ids on the page (format changed?)" % len(found))
        data = {"models": build_list(found), "fetched_at": int(now if now is not None else time.time())}
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        os.replace(tmp, path)
        return True
    except Exception as e:
        log.warning("model list refresh failed: %s", e)
        return False


def _bg(fetch, path):
    global _refreshing
    try:
        refresh(fetch, path)
    finally:
        with _lock:
            _refreshing = False


def get_models(fetch=None, path=None, now=None, start=None):
    """Answer at once from cache (or static); start ONE background refresh when the cache is missing/older than 24 h.
    `start(fn)` runs the refresh (default: a daemon thread); tests inject their own."""
    global _refreshing
    now = time.time() if now is None else now
    c = read_cache(path)
    if c:
        res = {"models": c["models"], "source": "cache", "fetched_at": c.get("fetched_at")}
    else:
        res = {"models": [list(p) for p in STATIC], "source": "static", "fetched_at": None}
    if not c or now - (c.get("fetched_at") or 0) > CACHE_TTL:
        with _lock:
            go = not _refreshing
            if go:
                _refreshing = True
        if go:
            job = lambda: _bg(fetch, path)
            try:
                (start or (lambda f: threading.Thread(target=f, daemon=True).start()))(job)
            except Exception:
                with _lock:
                    _refreshing = False
    return res
