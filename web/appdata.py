"""Where the Claude desktop app keeps its data (claude-code-sessions\\, claude_desktop_config.json, claude-code\\).

An app update has MOVED its data before (Packages\\Claude_*\\LocalCache\\Roaming\\Claude  ->  %LOCALAPPDATA%\\Claude-Data\\claude_*)
and the old folder was left with an empty marker file, so code with a hard-coded path silently lost every app session and every app group.
This module is the ONE place that knows the candidate folders. Everything else asks it:

    appdata.find_app_dir()        -> Path of the data folder in use (or None)
    appdata.find_app_sessions_dir() -> Path of ...\\claude-code-sessions (may not exist)
    appdata.find_app_config()     -> Path of claude_desktop_config.json (may not exist)
    appdata.status()              -> {"path", "ok", "warning", ...} for /health, /sessions and the page banner

Candidates (in this order of listing; the winner is the freshest, not the first):
    %LOCALAPPDATA%\\Claude-Data\\claude_*\\
    %LOCALAPPDATA%\\Packages\\Claude_*\\LocalCache\\Roaming\\Claude\\
    %APPDATA%\\Claude\\
    CLAUDE_APP_DATA (env, optional; config.toml [claude] app_data_dir): a folder that is used as is and wins over everything.
Staleness (the warning "last changed N h ago although the app runs") needs BOTH the sessions/config AND the app's live top-level files (live_freshness) to be old.
"Freshest" = the newest mtime of any file of claude-code-sessions (scanned shallowly: account\\org\\local_*.json); the config file is picked the same way.
The answer is cached for a few seconds and re-resolved at most every REFRESH_S, so a future move is picked up without a restart.
The same file lives in web/ and bridge/ (both services read the app data); bridge/test_appdata.py checks that the copies are identical.
"""
import glob
import os
import subprocess
import threading
import time
from pathlib import Path

SESSIONS_NAME = "claude-code-sessions"
CONFIG_NAME = "claude_desktop_config.json"
REFRESH_S = 15                 # one scan serves every caller for this long (it stats a few hundred small files)
STALE_S = 24 * 3600            # data older than this while the app runs = suspicious
PROC_CACHE_S = 300             # the "is the desktop app running" listing is refreshed (in the background) at most this often
PROC_TIMEOUT_S = 15            # one PowerShell + WMI listing (normally 1-3 s; much more under heavy CPU load)
LIVE_NAMES = ("config.json", "Preferences", "Local State", "git-worktrees.json", "window-state.json", "lockfile", "Network")

warn_hook = None               # optional callable(str): the bridge sets blog.warn; the web server leaves it None (prints nothing)

_lock = threading.Lock()
_cache = {"key": None, "t": 0.0, "value": None}
_last_report = {"state": None}
_proc_start_lock = threading.Lock()
_proc_cache = {"t": 0.0, "v": None, "busy": False}     # last answer of the app-process listing (v: True / False / None = unknown), refreshed in a background thread


def _bases(home=None):
    """(local, roaming) folders, home-derived first (a service started through WMI may lack the user's environment), then the environment."""
    out_local, out_roam = [], []
    homes = [Path(home)] if home else []
    up = os.environ.get("USERPROFILE")
    if up and (not home or Path(up) != Path(home)):
        homes.append(Path(up))
    if not homes:
        homes.append(Path.home())
    for h in homes:
        out_local.append(h / "AppData" / "Local")
        out_roam.append(h / "AppData" / "Roaming")
    for env, lst in (("LOCALAPPDATA", out_local), ("APPDATA", out_roam)):
        v = os.environ.get(env)
        if v:
            lst.append(Path(v))
    return _uniq(out_local), _uniq(out_roam)


def _uniq(paths):
    seen, out = set(), []
    for p in paths:
        k = os.path.normcase(str(p))
        if k not in seen:
            seen.add(k)
            out.append(p)
    return out


def _override():
    v = os.environ.get("CLAUDE_APP_DATA")
    return Path(v) if v else None


def candidates(home=None, local=None, roaming=None):
    """Existing candidate data folders (not yet ranked). local / roaming override the base folders (tests)."""
    if local is None or roaming is None:
        l, r = _bases(home)
        local = [Path(local)] if local is not None else l
        roaming = [Path(roaming)] if roaming is not None else r
    else:
        local, roaming = [Path(local)], [Path(roaming)]
    found = []
    for base in local:
        found += sorted(Path(p) for p in glob.glob(glob.escape(str(base / "Claude-Data")) + os.sep + "claude_*"))
        found += sorted(Path(p) for p in glob.glob(glob.escape(str(base / "Packages")) + os.sep + "Claude_*" + os.sep + "LocalCache" + os.sep + "Roaming" + os.sep + "Claude"))
    for base in roaming:
        found.append(base / "Claude")
    return [p for p in _uniq(found) if _isdir(p)]


def _isdir(p):
    try:
        return p.is_dir()
    except OSError:
        return False


def _mtime(p):
    try:
        return p.stat().st_mtime
    except OSError:
        return 0.0


def sessions_freshness(sdir):
    """Newest mtime of anything shallowly inside <data>\\claude-code-sessions (account\\org\\local_*.json and the folders themselves); 0 = none."""
    best = 0.0
    if not _isdir(sdir):
        return 0.0
    try:
        best = _mtime(sdir)
        with os.scandir(sdir) as acc:
            for a in acc:
                if not a.is_dir():
                    continue
                best = max(best, _mtime(Path(a.path)))
                with os.scandir(a.path) as orgs:
                    for o in orgs:
                        if not o.is_dir():
                            continue
                        best = max(best, _mtime(Path(o.path)))
                        with os.scandir(o.path) as files:
                            for f in files:
                                if f.name.startswith("local_") and f.name.endswith(".json"):
                                    try:
                                        best = max(best, f.stat().st_mtime)
                                    except OSError:
                                        pass
    except OSError:
        pass
    return best


def live_freshness(root):
    """Newest mtime of the app's own live files at the top of the data folder (stat of a few known names, no walk); 0 = none.
    The app keeps writing these while it runs even when no app session is touched (the owner may work only from the web for days)."""
    return max((_mtime(root / n) for n in LIVE_NAMES), default=0.0)


def _app_running_refresh():
    v = None
    try:
        ps = ("(Get-CimInstance Win32_Process | Where-Object { $_.Name -in 'Claude.exe','claude.exe' -and "
              "$_.ExecutablePath -match 'WindowsApps|Claude_|Program Files|Claude-Data\\\\' -and $_.ExecutablePath -notmatch 'claude-code' } | Measure-Object).Count")
        flags = 0x08000000 if os.name == "nt" else 0
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], capture_output=True, text=True, timeout=PROC_TIMEOUT_S, creationflags=flags)
        v = int((r.stdout or "0").strip() or 0) > 0
    except Exception:
        v = None                                  # could not tell: no "stale" warning is raised on that
    _proc_cache.update(t=time.time(), v=v, busy=False)


def _app_running():
    """True when a Claude DESKTOP APP process runs (claude.exe from the package / Claude-Data install, not the CLI); None = could not tell (yet).
    Never waits for PowerShell: the listing runs in a background thread and callers get the cached answer at once (None until the first listing
    is done). Max age of the answer: PROC_CACHE_S + the duration of one listing (at most PROC_TIMEOUT_S)."""
    now = time.time()
    if os.name != "nt":                    # the desktop app data layout above is the Windows one; elsewhere: unknown
        _proc_cache.update(t=now, v=None)
        return None
    with _proc_start_lock:                        # atomic busy check-and-set: one refresh thread at a time, even under a burst of requests
        if now - _proc_cache["t"] >= PROC_CACHE_S and not _proc_cache.get("busy"):
            _proc_cache["busy"] = True
            threading.Thread(target=_app_running_refresh, daemon=True).start()
    return _proc_cache["v"]


def _scan(home, local, roaming, now):
    over = _override()
    cands = [over] if (over and _isdir(over)) else candidates(home, local, roaming)
    best_dir, best_t = None, -1.0
    ranked = []
    for c in cands:
        t = sessions_freshness(c / SESSIONS_NAME)
        ranked.append({"path": str(c), "sessions_mtime": t, "config_mtime": _mtime(c / CONFIG_NAME)})
        if t > best_t:
            best_dir, best_t = c, t
    if best_t <= 0:                       # no candidate has session records: fall back to the one with the freshest config, else the first
        best_dir, bc = None, -1.0
        for c, r in zip(cands, ranked):
            if r["config_mtime"] > bc:
                best_dir, bc = c, r["config_mtime"]
        if best_dir is None and cands:
            best_dir = cands[0]
    cfg_dir, cfg_t = None, 0.0
    for c, r in zip(cands, ranked):
        if r["config_mtime"] > cfg_t:
            cfg_dir, cfg_t = c, r["config_mtime"]
    if over and _isdir(over):
        cfg_dir = over if (over / CONFIG_NAME).exists() else cfg_dir
    sessions = (best_dir / SESSIONS_NAME) if best_dir else None
    config = (cfg_dir / CONFIG_NAME) if cfg_dir else None
    fresh = max(best_t, 0.0, cfg_t)
    live_t = live_freshness(best_dir) if best_dir else 0.0
    warning, kind, message = None, None, None
    if best_dir is None:
        warning = "Claude app data not found (looked for Claude-Data\\claude_*, Packages\\Claude_*\\LocalCache\\Roaming\\Claude, %APPDATA%\\Claude)"
        kind, message = "not_found", "Claude app data not found — groups and app sessions may be missing"
    elif best_t <= 0:
        warning = "Claude app data folder %s has no claude-code-sessions records" % best_dir
        kind, message = "no_sessions", "Claude app data folder has no session records — app sessions and groups may be missing (path %s)" % best_dir
    elif now - max(fresh, live_t) > STALE_S:          # sessions AND the app's live files are all old: only then it looks like the wrong folder
        running = _app_running()
        if running:
            h = int((now - max(fresh, live_t)) // 3600)
            warning = "Claude app data %s was last changed %d h ago although the Claude app is running: the app may keep its data elsewhere" % (best_dir, h)
            kind, message = "stale", "Claude app data has not changed for %d h although the app is running — it may keep its data elsewhere (path %s)" % (h, best_dir)
    return {"dir": best_dir, "sessions": sessions, "config": config, "candidates": ranked, "warning": warning, "kind": kind, "message": message,
            "ok": warning is None, "fresh": fresh, "live": live_t, "resolved_at": now}


def resolve(home=None, local=None, roaming=None, force=False, now=None):
    """The cached resolution (dict with dir / sessions / config / ok / warning / candidates). Logs a WARNING once per change."""
    key = (str(home), str(local), str(roaming), os.environ.get("CLAUDE_APP_DATA"))
    t = time.time() if now is None else now
    with _lock:
        c = _cache
        if not force and c["value"] is not None and c["key"] == key and t - c["t"] < REFRESH_S:
            return c["value"]
        val = _scan(home, local, roaming, t)
        c.update(key=key, t=t, value=val)
    _report(val)
    return val


def _report(val):
    state = (str(val["dir"]) if val["dir"] else None, val["warning"])
    if _last_report["state"] == state:
        return
    prev = _last_report["state"]
    _last_report["state"] = state
    if val["warning"]:
        msg = "WARNING app data: %s" % val["warning"]
    elif prev is not None and prev[0] != state[0]:
        msg = "app data folder changed: %s -> %s" % (prev[0], state[0])
    else:
        msg = None
    if msg and warn_hook:
        try:
            warn_hook(msg)
        except Exception:
            pass


def find_app_dir(home=None, **kw):
    return resolve(home, **kw)["dir"]


def find_app_sessions_dir(home=None, **kw):
    """Path of claude-code-sessions in the freshest data folder; when nothing exists, a path in the newest known layout (never raises)."""
    v = resolve(home, **kw)
    if v["sessions"]:
        return v["sessions"]
    l, _ = _bases(home)
    return l[0] / "Claude-Data" / "claude_unknown" / SESSIONS_NAME


def find_app_config(home=None, **kw):
    """Path of claude_desktop_config.json (freshest), or None when no candidate has one."""
    v = resolve(home, **kw)
    return v["config"]


def status(home=None, **kw):
    """{"path", "ok", "warning"} (+ candidates) for /health, /sessions and the page banner."""
    v = resolve(home, **kw)
    cands = [{"path": c["path"], "age_s": (int(v["resolved_at"] - c["sessions_mtime"]) if c["sessions_mtime"] else None)} for c in v["candidates"]]
    return {"path": str(v["dir"]) if v["dir"] else None, "ok": v["ok"], "warning": v["warning"], "kind": v["kind"], "message": v["message"],
            "candidates": cands}
