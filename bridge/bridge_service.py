"""PilothouseAI bridge service (path A: relay session).

Reads the Claude desktop app's session records and the sessions' history files (.jsonl), accepts messages from the
web interface and puts them into an inbox folder that the relay session forwards with send_message.
Python standard library only. Listens on 127.0.0.1 only; the PilothouseAI web interface (password protected) is the
only intended client.

Folders (BASE = $BRIDGE_DIR, default ~/.pilothouseai/bridge):
  inbox/    messages waiting for the relay session   (<msg id>.json, moved to inbox/done/ by the relay)
  outbox/   delivery reports written by the relay    (<msg id>.status.json)
  state/    messages.json  - every message sent from the web interface and its status
"""
import datetime
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

if os.name != "nt":                                   # console hosts use Windows job objects and process-inspection APIs
    sys.stderr.write("The PilothouseAI bridge currently supports Windows only (see README, 'Platform support'). The web part runs anywhere.\n")
    sys.exit(2)

def _default_bridge_dir():
    return Path.home() / ".pilothouseai" / "bridge"


BASE = Path(os.environ.get("BRIDGE_DIR") or _default_bridge_dir())
# A process started through WMI (detached from any session) may lack user environment variables: fall back to the user's profile.
USER_HOME = Path(os.environ.get("BRIDGE_USER_HOME") or Path.home())
# The desktop app keeps its data in a folder that has MOVED between app versions (Packages\Claude_*\LocalCache\Roaming\Claude ->
# %LOCALAPPDATA%\Claude-Data\claude_*). Never hard-code it: appdata.py lists the candidates, takes the freshest and re-resolves every
# few seconds (CLAUDE_APP_DATA = a folder used as is).
def app_sessions_dir():
    return appdata.find_app_sessions_dir(USER_HOME)


CLAUDE_DIR = Path(os.environ.get("BRIDGE_CLAUDE_DIR") or (USER_HOME / ".claude"))     # the default profile (what a plain `claude` uses)
PROJECTS = CLAUDE_DIR / "projects"
HOST, PORT = os.environ.get("BRIDGE_HOST", "127.0.0.1"), int(os.environ.get("BRIDGE_PORT", "8786"))
# Wire marker: the first line of every message typed on the page. Transcripts written by older versions carry the legacy marker,
# so both are recognised when reading (see _found_header and msgmatch.HEADER_MARKS); only HEADER is written.
HEADER = "The user writes to you from their web interface (PilothouseAI):"
LEGACY_HEADER = "The user writes to you from their web interface (claude-bridge):"


def _found_header(text):
    """The page-message marker contained in text (current one first), or None."""
    for h in (HEADER, LEGACY_HEADER):
        if h in (text or ""):
            return h
    return None
MAX_TEXT = 8000
CONSOLE_HINT = "In this console mode use the `interface` MCP tools instead of the app's session tools."   # one line before HEADER on console routes
IDLE_SECONDS = 20

INBOX, OUTBOX, STATE = BASE / "inbox", BASE / "outbox", BASE / "state"
for _d in (INBOX / "done", OUTBOX, STATE):
    _d.mkdir(parents=True, exist_ok=True)
import blog  # noqa: E402  (rotating log <BASE>/logs/bridge.log: console start/stop/exit, hand-overs, warnings; see blog.py)
blog.setup(BASE)
import atomicio  # noqa: E402  (atomic file replace that retries a transient Windows sharing violation, atomicio.py)
import metafile  # noqa: E402  (race-safe claude_meta.json access shared with the web page and the MCP tools, metafile.py)
import appdata  # noqa: E402  (where the desktop app keeps its data: the folder has moved between app versions; appdata.py picks the freshest)
import limits  # noqa: E402  (usage limit per account from the rate_limit_event lines of the consoles, limits.py)
import limit_retry  # noqa: E402  (sessions stopped by the usage limit: list + one-click retry + optional auto-continue, limit_retry.py)
import checklist  # noqa: E402  (Checklist tab: the session's STATUS*.md plan file and its last TodoWrite list, checklist.py)
import loadguard  # noqa: E402  (shared answers, dropped requests, optional process priority: the bridge must keep answering at 100 % CPU, loadguard.py)
FLIGHTS = loadguard.SingleFlight()
import assets  # noqa: E402  (what belongs to a conversation: images / files / links / commands for the side panel, assets.py)
import readimg  # noqa: E402  (images the Read tool returned: path, image note, transcript copy; see readimg.py)
import rewind  # noqa: E402  (file checkpoints of Claude Code: plan / restore / undo for the rewind of a session; only the session's own edits)
appdata.warn_hook = blog.warn

# Shared secret between the web server and this service (security fix M2): a random token in a file that only the current user can
# read. Every request except /health must carry it in X-Bridge-Token; the web server reads the same file (CLAUDE_BRIDGE_TOKEN_FILE).
TOKEN_FILE = Path(os.environ.get("CLAUDE_BRIDGE_TOKEN_FILE") or (STATE / "bridge_token.key"))


def _load_token():
    import secrets
    try:
        t = TOKEN_FILE.read_text(encoding="utf-8").strip()
        if len(t) >= 32:
            restrict_token_file(TOKEN_FILE)                    # re-applied on every start (permissions may have been changed)
            return t
    except Exception:
        pass
    t = secrets.token_hex(32)
    TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
    TOKEN_FILE.write_text(t, encoding="utf-8")
    restrict_token_file(TOKEN_FILE)
    return t


def restrict_token_file(path):
    """Best effort: only the current user may read the token file. A failure is logged as a warning (the bridge still starts)."""
    why = ""
    try:
        if os.name == "nt":
            user = os.environ.get("USERNAME")
            if not user:
                why = "USERNAME is not set"
            else:
                r = subprocess.run(["icacls", str(path), "/inheritance:r", "/grant:r", user + ":(R,W)"],
                                   capture_output=True, text=True, timeout=20)
                if r.returncode != 0:
                    why = "icacls exit %s: %s" % (r.returncode, ((r.stdout or "") + (r.stderr or "")).strip()[:300])
        else:
            os.chmod(path, 0o600)
    except Exception as e:
        why = "%s: %s" % (type(e).__name__, e)
    if why:
        blog.warn("could not restrict %s to the current user (%s); other local accounts may be able to read it", path, why)
    return not why


BRIDGE_TOKEN = _load_token()

_lock = threading.Lock()
_proc_cache = {"t": 0.0, "pids": {}, "starts": {}}


# ------------------------------------------------------------------ small helpers
def read_json(path, default):
    try:
        return json.loads(atomicio.read_text(path))      # whole file read and closed at once, retried while a writer replaces it
    except Exception:
        return default


def write_json(path, obj):
    atomicio.write_json(path, obj)          # unique temp file, per-path lock, os.replace retried on a Windows sharing violation (atomicio.py)


SID_PATTERN = r"(?:local|cli)_[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"      # local_<uuid>: a session of the app; cli_<uuid>: only a CLI history file
SID_PATH = r"(?:local|cli)_[0-9a-f-]+"


def valid_local_id(value):
    return bool(re.fullmatch(SID_PATTERN, value or ""))


# ------------------------------------------------------------------ sessions known to the app
_app_cache = {}      # path -> ((mtime_ns, size), record or None): the app's session records are re-read only when the file changes


def app_sessions():
    """{local_id: record} from the app's own session store (only the fields we need)."""
    out = {}
    root = app_sessions_dir()
    if not root.is_dir():
        return out
    seen = set()
    for p in root.glob("*/*/local_*.json"):
        key = str(p)
        seen.add(key)
        try:
            st = p.stat()
            sig = (st.st_mtime_ns, st.st_size)
        except OSError:
            continue
        ent = _app_cache.get(key)
        if ent and ent[0] == sig:                          # unchanged file: no read, no parse
            if ent[1]:
                out[ent[1]["local_id"]] = dict(ent[1])
            continue
        o = read_json(p, None)
        if not isinstance(o, dict) or not valid_local_id(o.get("sessionId")):
            _app_cache[key] = (sig, None)
            continue
        out[o["sessionId"]] = rec = {
            "local_id": o["sessionId"],
            "cli_id": o.get("cliSessionId"),
            "title": o.get("title") or o["sessionId"][:14],
            "cwd": o.get("cwd"),
            "model": o.get("model"),
            "effort": o.get("effort"),
            "archived": bool(o.get("isArchived")),
            "last_activity": int((o.get("lastActivityAt") or 0) / 1000),
            "last_focused": int((o.get("lastFocusedAt") or 0) / 1000),         # when the owner last looked at the card in the desktop app (see app_live_reason)
            "permission_mode": o.get("permissionMode"),
            # where the app keeps the parent of a fork / of a session started from another one (fields of the app's session record)
            "forked_from": o.get("forkedFromSessionId"),
            "forked_at": o.get("forkedAtMessageUuid"),
            "spawned_from": (o.get("spawnedFrom") or {}).get("sessionId") if isinstance(o.get("spawnedFrom"), dict) else None,
            "spawned_title": (o.get("spawnedFrom") or {}).get("title") if isinstance(o.get("spawnedFrom"), dict) else None,
        }
        _app_cache[key] = (sig, dict(rec))
    for k in [k for k in _app_cache if k not in seen]:
        _app_cache.pop(k, None)
    return out


# ------------------------------------------------------------------ sessions that only have a CLI history file
_cli_cache = {}      # path -> {"sig": (mtime, size), "head": {...}, "row": {...}}
_all_cache = {"t": 0.0, "value": {}}
_all_gen_lock = threading.Lock()
_all_gen = [0]       # bumped by every invalidation: a list build that started before a write must not store its stale result after it


def _invalidate_sessions():
    """Drop the all_sessions() and sessions_list() caches after a write (overrides, forks, spawned, trash). The generation bump makes a
    list build that is already running (it read the files BEFORE the write) skip storing its stale result."""
    with _all_gen_lock:
        _all_gen[0] += 1
    _all_cache["t"] = 0.0
    _sess_cache["t"] = -1e9


HEAD_BYTES, TAIL_BYTES = 256 * 1024, 512 * 1024


def _read_chunks(path, size):
    """(head text, tail text or None) of a file: first HEAD_BYTES and last TAIL_BYTES (the tail starts at a line boundary)."""
    with open(path, "rb") as f:
        head = f.read(HEAD_BYTES)
        tail = None
        if size > HEAD_BYTES:
            f.seek(max(HEAD_BYTES, size - TAIL_BYTES))
            tail = f.read()
            nl = tail.find(b"\n")
            tail = tail[nl + 1:] if nl >= 0 else b""
    _rb("cli_chunks", len(head) + (len(tail) if tail is not None else 0))
    return head.decode("utf-8", errors="replace"), (tail.decode("utf-8", errors="replace") if tail is not None else None)


def _scan_text(text, info, latest=True):
    """Update info from complete lines of a chunk (latest: the newest cwd wins - a session continued in another folder): cwd, first user text,
    latest custom / ai title, latest model."""
    for line in text.splitlines():
        if not line.startswith("{"):
            continue
        try:
            o = json.loads(line)
        except Exception:
            continue
        t = o.get("type")
        if o.get("cwd") and (latest or not info.get("cwd")):
            info["cwd"] = o["cwd"]
        if t == "custom-title" and o.get("customTitle"):
            info["custom"] = str(o["customTitle"])
        elif t == "ai-title" and o.get("aiTitle"):
            info["ai"] = str(o["aiTitle"])
        elif t == "assistant":
            m = (o.get("message") or {}).get("model")
            if m and not str(m).startswith("<"):
                info["model"] = m
        elif t == "user":
            info["has_user"] = True
            if o.get("isSidechain") and not info.get("first"):
                info["sidechain"] = True
            if not info.get("first") and not o.get("isMeta") and not o.get("isSidechain"):
                txt = _text_of((o.get("message") or {}).get("content")).strip()
                _h = _found_header(txt)
                if _h:                                       # typed on this page: the wrapper line is not part of the title
                    txt = txt.split(_h, 1)[1].strip()
                if txt and not txt.startswith("<"):
                    info["first"] = " ".join(txt.split())[:80]


def cli_sessions(known_cli_ids):
    """{cli_<uuid>: record} for every top-level ~/.claude/projects/*/<uuid>.jsonl that no app record points to (subagent files are deeper)."""
    out = {}
    if not PROJECTS.is_dir():
        return out
    seen = set()
    for p in PROJECTS.glob("*/*.jsonl"):
        cid = p.stem
        if not re.fullmatch(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", cid) or cid in known_cli_ids:
            continue
        try:
            st = p.stat()
        except OSError:
            continue
        key = str(p)
        seen.add(key)
        sig = (st.st_mtime, st.st_size)
        ent = _cli_cache.get(key)
        if not ent or ent["sig"] != sig:
            head_info = ent["head"] if ent else None
            hit = RC.kv_get("cli", p, st) if RC is not None else None      # persistent cache: the row of an unchanged file / the head of a grown one
            if hit and hit[1]:
                v = hit[0]
                ent = {"sig": sig, "head": v["head"], "info": v["info"], "complete": v["complete"]}
                _cli_cache[key] = ent
            else:
                if not head_info and hit and not hit[0]["complete"] and st.st_size > HEAD_BYTES:
                    head_info = hit[0]["head"]               # the head of a big file does not change while it grows (first bytes verified by the cache)
                try:
                    head, tail = _read_chunks(p, st.st_size)
                except OSError:
                    continue
                small = st.st_size <= HEAD_BYTES             # a small file is scanned whole every time; a big one: head once, tail on every change
                if small or not head_info:
                    head_info = {}
                    _scan_text(head, head_info)
                info = dict(head_info)
                if tail:
                    _scan_text(tail, info)                   # the tail is newer: its titles and model win
                ent = {"sig": sig, "head": head_info, "info": info, "complete": st.st_size <= HEAD_BYTES}
                _cli_cache[key] = ent
                if RC is not None:
                    RC.kv_put("cli", p, st, {"head": head_info, "info": info, "complete": ent["complete"]})
        info = ent["info"]
        if info.get("sidechain") or (ent["complete"] and not info.get("has_user")):
            continue
        title = info.get("custom") or info.get("ai") or info.get("first") or ("Session " + cid[:8])
        out["cli_" + cid] = {
            "local_id": "cli_" + cid, "cli_id": cid, "title": title, "cwd": info.get("cwd"), "model": info.get("model"), "effort": None,
            "archived": False, "last_activity": int(st.st_mtime), "permission_mode": None,
            "forked_from": None, "forked_at": None, "spawned_from": None, "spawned_title": None, "source": "cli",
        }
    for k in [k for k in _cli_cache if k not in seen]:
        _cli_cache.pop(k, None)
    return out


DELETED_FILE = STATE / "deleted_sessions.json"            # {local_id: {"ts", "trash_id"}}: hidden sessions (their files are in the trash)
SPAWNED_FILE = STATE / "spawned.json"                      # {new local_id: {"from": caller local_id, "from_title", "ts"}}
SPAWN_FILE = STATE / "spawn_requests.json"                # {request id: {...}}: create_session requests waiting for the user (no expiry)
SPAWN_MODE_FILE = STATE / "spawn_mode.json"               # {"mode": "manual"|"auto", "auto_ts": [times of automatic approvals, rolling window]}
FORKS_FILE = STATE / "forks.json"                         # {new local_id: {"from": local_id, "at": message uuid, "ts"}}
ROLLBACKS_FILE = STATE / "rollbacks.json"                 # {local_id: [{"uuid", "ts", "backup"}]}: where a session was rolled back
ROLLBACK_DIR = STATE / "rollback_backups"                 # copy of the history file taken before each rollback
OVERRIDES_FILE = STATE / "session_overrides.json"        # {id: {"model", "effort"}}: chosen on the page for sessions that are not live


def _ov_cli_id(local_id, cli_id=None):
    """Transcript uuid of a session id for the override lookup: the given one, else the card's cliSessionId, else the uuid inside the id."""
    if cli_id:
        return cli_id
    rec = app_sessions().get(local_id) if str(local_id).startswith("local_") else None
    if rec and rec.get("cli_id"):
        return rec["cli_id"]
    tail = str(local_id).split("_", 1)[-1]
    return tail if re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", tail) else None


def override_lookup(table, local_id, cli_id=None):
    """The override record of a session found under ANY of its ids: the transcript uuid, local_<uuid>, the id itself, cli_<uuid>. A model
    chosen while the session was cli_<uuid> is still found once the desktop app has a card local_<uuid> for it, and the other way round.
    Merged field-wise, the earlier alias wins."""
    return metafile.meta_get(table, local_id, _ov_cli_id(local_id, cli_id))


def session_overrides(local_id=None):
    d = read_json(OVERRIDES_FILE, {})
    d = d if isinstance(d, dict) else {}
    return d if local_id is None else override_lookup(d, local_id)


def overrides_strict():
    """session_overrides.json for a writer or for a choice that must not be guessed: a missing file is empty, an unreadable or broken one raises OSError."""
    return metafile.load(str(OVERRIDES_FILE), strict=True, default={})


def instructions_snapshot():
    """One read of the stored choices -> f(local_id, cli_id). Raises InstructionsUnknown when they cannot be read."""
    try:
        d = overrides_strict()
    except OSError as e:
        blog.error("instructions choices unknown: %s", e)
        raise InstructionsUnknown("session_overrides.json is unreadable or broken, so it is unknown whether this session must run without instructions: "
                                  "not started (%s)" % e)
    return lambda local_id, cli_id=None: bool(override_lookup(d, local_id, cli_id).get("no_instructions"))


def no_instructions_of(local_id, cli_id=None):
    """True when THIS session is to run without instructions. Raises InstructionsUnknown when that cannot be read (then nothing is started)."""
    return instructions_snapshot()(local_id, cli_id)


def _wants_no_instructions(local_id, cli_id=None):
    """For routing: unknown counts as True (the console route then refuses with the reason; the relay route could not)."""
    try:
        return no_instructions_of(local_id, cli_id)
    except InstructionsUnknown:
        return True


def all_sessions():
    """Every session of this computer: the app's records (all accounts) plus the CLI-only history files. Cached for 3 seconds."""
    now = time.time()
    if now - _all_cache["t"] < 3:
        return _all_cache["value"]
    gen = _all_gen[0]
    out = app_sessions()
    for v in out.values():
        v["source"] = "app"
    known = {v["cli_id"] for v in out.values() if v.get("cli_id")}
    out.update(cli_sessions(known))
    for lid in read_json(DELETED_FILE, {}):                  # deleted through the page (moved to the trash): hidden even if the app still has a record
        out.pop(lid, None)
    for lid, fk in read_json(FORKS_FILE, {}).items():        # real forks made on the page (no app record holds their parent)
        if lid in out and isinstance(fk, dict):
            out[lid]["forked_from"], out[lid]["forked_at"] = fk.get("from"), fk.get("at")
    for lid, sp in read_json(SPAWNED_FILE, {}).items():      # sessions created from an approved create_session request
        if lid in out and isinstance(sp, dict) and not out[lid].get("spawned_from"):
            out[lid]["spawned_from"], out[lid]["spawned_title"] = sp.get("from"), sp.get("from_title")
    raw_ov = session_overrides()
    for lid, v in out.items():
        o = override_lookup(raw_ov, lid, v.get("cli_id"))      # found under any alias of the session (uuid / local_ / cli_): the chosen model stays
        if o.get("model"):
            v["model"] = o["model"]
        if o.get("effort"):
            v["effort"] = o["effort"]
        if o.get("cwd"):                                     # "Change working folder": wins over the app's record and the transcript
            v["cwd"] = o["cwd"]
        v["perm"] = o.get("perm") or PERMISSION_DEFAULT
        v["acct_pin"] = o.get("account") or None     # this session's own account choice; None = follows the active account
        v["no_instructions"] = bool(o.get("no_instructions"))     # this session starts without CLAUDE.md files and rules (next process start)
    if _all_gen[0] == gen:
        _all_cache.update(t=now, value=out)
    return out


# ------------------------------------------------------------------ superseded copies (same title + folder, shared history, nothing newer than the fork)
_ua_cache = {}      # path -> {"sig": (mtime, size), "view": {uuid: ts}, "ts": committed {uuid: ts}, "off": bytes parsed, "mtime", "check": last bytes before off}
UA_CHECK = 64       # bytes just before the stored offset that must be unchanged for an incremental read (a rewritten file is read again whole)
READ_BYTES = {}     # reader name -> bytes read from history files since start (cheap counters, shown in /health and the 10-minute log line)


def _rb(name, n):
    READ_BYTES[name] = READ_BYTES.get(name, 0) + n


def _env_on(name, default):
    v = os.environ.get(name)
    return default if v is None or not v.strip() else v.strip().lower() not in ("0", "false", "no", "off")


def _env_float(name, default):
    """A finite number from the environment, else the default (a typo, "nan" or "inf" never reaches the code)."""
    try:
        v = float(os.environ.get(name) or default)
    except ValueError:
        return default
    return v if v == v and abs(v) != float("inf") else default


import readcache  # noqa: E402  (persistent read cache of the history files: SQLite in the bridge state folder, readcache.py)
_ua_parse = readcache.ua_parse          # same line splitting as a text-mode file (universal newlines); one copy shared with the cache
READ_CACHE_ON = _env_on("BRIDGE_READ_CACHE", True)
READ_CACHE_PATH = Path(os.environ.get("BRIDGE_READ_CACHE_PATH") or (STATE / "read_cache.sqlite"))
READ_CACHE_MAX_MB = max(0.0, _env_float("BRIDGE_READ_CACHE_MAX_MB", 1024.0))    # 0 = no limit; above it the database is dropped and rebuilt
RC = readcache.init(READ_CACHE_PATH, log=lambda m: blog.info("%s", m), enabled=READ_CACHE_ON,
                    max_bytes=int(READ_CACHE_MAX_MB * 1024 * 1024))           # None when switched off or the database cannot be used
if RC is not None:
    threading.Thread(target=RC.prune, daemon=True, name="read-cache-prune").start()    # forget files that no longer exist


def _ua_records(path):
    """{uuid: timestamp} of the user / assistant records of a history file. Incremental: a file that only grew is read from the stored
    offset (complete lines only; a half-written last line is parsed for this answer but read again next time). A shrunk, older or
    rewritten file (the bytes before the offset differ) is read whole. The answer equals a whole-file read."""
    try:
        st = path.stat()
    except OSError:
        return {}
    if RC is not None and readcache.get() is not None:
        v = RC.ua(path)                                     # persistent cache: after a restart only the appended bytes are read
        if v is not None:
            return v
    key, sig = str(path), (st.st_mtime, st.st_size)
    ent = _ua_cache.get(key)
    if ent and ent["sig"] == sig:
        return ent["view"]
    try:
        with open(path, "rb") as f:
            ts, off, check = {}, 0, b""
            if ent and 0 < ent["off"] <= st.st_size and st.st_mtime >= ent["mtime"]:
                start = max(0, ent["off"] - len(ent["check"]))
                f.seek(start)
                head = f.read(ent["off"] - start)
                _rb("ua_records", len(head))
                if head == ent["check"]:
                    ts, off, check = dict(ent["ts"]), ent["off"], ent["check"]
            f.seek(off)
            data = f.read()
            _rb("ua_records", len(data))
    except OSError:
        return {}
    cut = data.rfind(b"\n") + 1
    _ua_parse(data[:cut].decode("utf-8", errors="replace"), ts)
    new_check = (check + data[:cut])[-UA_CHECK:]
    view = ts
    if cut < len(data):
        view = dict(ts)
        _ua_parse(data[cut:].decode("utf-8", errors="replace"), view)
    _ua_cache[key] = {"sig": sig, "view": view, "ts": ts, "off": off + cut, "mtime": st.st_mtime, "check": new_check}
    return view


_sup_cache = {"key": None, "value": {}}
_sup_pairs = {}     # (path a, sig a, path b, sig b) -> fork moment of b against a, or None: only pairs with a changed file are compared again


def _fork_moment(ra, rb):
    """Timestamp of the first record of B that A lacks; None when they share nothing or B has nothing new."""
    if not rb or ra.keys().isdisjoint(rb.keys()):
        return None
    return min((t for u, t in rb.items() if u not in ra), default=None)


def superseded_map(sessions):
    """{hidden local_id: kept local_id}. A is hidden when another session B has the same trimmed title and folder, shares message uuids with A,
    and A has no user/assistant message newer than the first record of B that A lacks (the fork moment). B = the earliest fork; chains resolve to the last."""
    groups = {}
    for s in sessions.values():
        groups.setdefault(((s.get("title") or "").strip(), (s.get("cwd") or "").strip().lower()), []).append(s)
    members = [s for g in groups.values() if len(g) > 1 for s in g]
    paths = {s["local_id"]: history_path(s.get("cli_id")) for s in members}
    sigs = []
    for lid, p in sorted(paths.items(), key=lambda kv: kv[0]):
        try:
            st = p.stat() if p else None
        except OSError:
            st = None
        sigs.append((lid, str(p), (st.st_mtime, st.st_size) if st else None))
    key = tuple(sigs)
    if _sup_cache["key"] == key:
        return _sup_cache["value"]
    direct = {}
    sig_of = {lid: (path, sig) for lid, path, sig in sigs}
    pairs = {}
    for g in groups.values():
        if len(g) < 2:
            continue
        recs = {s["local_id"]: (_ua_records(paths[s["local_id"]]) if paths[s["local_id"]] else {}) for s in g}
        for a in g:
            ra = recs[a["local_id"]]
            if not ra:
                continue
            last_a = max(ra.values())
            best = None
            for b in g:
                if b is a:
                    continue
                pk = sig_of[a["local_id"]] + sig_of[b["local_id"]]
                fork = _sup_pairs[pk] if pk in _sup_pairs else _fork_moment(ra, recs[b["local_id"]])
                pairs[pk] = fork
                if fork is None:
                    continue
                if last_a <= fork and (best is None or fork < best[0]):
                    best = (fork, b["local_id"])
            if best:
                direct[a["local_id"]] = best[1]
    out = {}
    for a in direct:
        cur, seen = direct[a], {a}
        while cur in direct and cur not in seen:
            seen.add(cur)
            cur = direct[cur]
        if cur != a:
            out[a] = cur
    _sup_pairs.clear()
    _sup_pairs.update(pairs)                                   # exactly the pairs of this list: cannot grow without bound
    _sup_cache.update(key=key, value=out)
    return out


import msgmatch  # noqa: E402  (did a page message reach the transcript; see msgmatch.py)
import imagehints  # noqa: E402  (folders a transcript mentions; see imagehints.py)
import forkdetect  # noqa: E402  (terminal forks / copies by shared message uuids; see forkdetect.py)
import msgsource  # noqa: E402  (who wrote a user-type record: the owner on the page / in the app or terminal, another session, a subagent, the harness)

_fork_cache = {"key": None, "value": {"hidden": {}, "fork_of": {}, "forks": {}}}
FORK_LOG_FILE = STATE / "fork_log.json"                   # {child local_id: {"ts", "parent", "kind", ...}}: copies already reported in bridge.log


def _hide_veto(r, now=None):
    """Why a session must NOT be hidden by the automatic head rules (None = may be hidden). The web side adds: own title / group in claude_meta.json, unread output."""
    now = now or time.time()
    if r.get("group_id"):
        return "in an app group"
    if r.get("on_console") or r.get("has_process") or r.get("terminal_pid") or r.get("daemon_pid"):
        return "running (console / process)"
    if now - (r.get("last_activity") or 0) < 86400:
        return "activity in the last 24 h"
    if r.get("approvals_pending"):
        return "waiting for approval"
    return None


def fork_relations(sessions, wait=False):
    """Terminal forks / copies / compaction continuations / restarts among `sessions` (see forkdetect.analyse). Cached by file signatures."""
    items, sigs = [], []
    for s in sessions.values():
        p = history_path(s.get("cli_id"))
        if not p:
            continue
        try:
            st = p.stat()
        except OSError:
            continue
        items.append({"local_id": s["local_id"], "title": s.get("title"), "cwd": s.get("cwd"), "path": p})
        sigs.append((s["local_id"], st.st_mtime, st.st_size))
    key = tuple(sorted(sigs))
    if _fork_cache["key"] == key:
        return _fork_cache["value"]
    if wait:
        return _fork_compute(items, key)
    with _lock:
        if _fork_cache.get("busy"):
            return _fork_cache["value"]
        _fork_cache["busy"] = True
    threading.Thread(target=_fork_compute, args=(items, key), daemon=True).start()    # first scan reads big files: never block /sessions on it
    return _fork_cache["value"]


def _fork_compute(items, key):
    try:
        val = forkdetect.analyse(items)
    except Exception as e:
        blog.error("fork detection failed: %s: %s", type(e).__name__, e)
        val = _fork_cache["value"]
    _fork_cache.update(key=key, value=val, busy=False)
    with _all_gen_lock:                         # the shared /sessions answer was built without these relations: the next poll rebuilds
        _all_gen[0] += 1                        # (a list build running right now does not store its answer either)
    _sess_cache["t"] = -1e9
    return val


def _log_new_forks(rel, rows_by_id):
    """One bridge.log line (and a record in fork_log.json) the first time a terminal copy / fork of a session is seen."""
    seen = read_json(FORK_LOG_FILE, {})
    seen = seen if isinstance(seen, dict) else {}
    new = {}
    term = lambda c: c in rows_by_id and rows_by_id[c].get("source") == "cli" and not rows_by_id[c].get("forked_from") and not rows_by_id[c].get("spawned_from")
    cands = [(c, f["local_id"], "fork") for c, f in rel["fork_of"].items() if term(c)] + [(c, h["by"], "copy") for c, h in rel["hidden"].items() if h["kind"] == "copy" and term(c)]
    for child, parent, kind in cands:
        if child in seen or child not in rows_by_id or parent not in rows_by_id:
            continue
        pr = rows_by_id[parent]
        held = "console" if pr.get("on_console") else "terminal" if pr.get("terminal_pid") else "app" if pr.get("has_process") else "idle"
        new[child] = {"ts": time.time(), "parent": parent, "kind": kind, "parent_held_by": held}
        blog.info("terminal %s detected: %s %r was created from %s %r (parent state: %s); continue in the parent to avoid two histories",
                     kind, child, rows_by_id[child].get("title"), parent, pr.get("title"), held)
    if new:
        seen.update(new)
        try:
            write_json(FORK_LOG_FILE, seen)
        except Exception:
            pass


_groups_cache = {"t": 0.0, "groups": [], "assign": {}}


def app_groups():
    """Sidebar groups as the desktop app shows them: ([{id, name}] in sidebar order, {local_id: group_id}).
    Reads ONLY preferences.epitaxyPrefs.dframe-group-scopes / dframe-code-sections of the app config (cached 10 s)."""
    now = time.time()
    if now - _groups_cache["t"] < 10:
        return _groups_cache["groups"], _groups_cache["assign"]
    groups, assign = [], {}
    try:
        cfgp = appdata.find_app_config(USER_HOME)
        cfg = read_json(cfgp, {}) if cfgp else {}
        e = (cfg.get("preferences") or {}).get("epitaxyPrefs") or {}
        scopes = e.get("dframe-group-scopes") or {}
        scope = next(iter(scopes.values()), {}) if scopes else {}
        names = {g["id"]: g.get("name", "") for g in scope.get("groups", []) if isinstance(g, dict) and "id" in g}
        for k, gid in (scope.get("assignments") or {}).items():
            if k.startswith("code:"):
                assign[k[5:]] = gid
        sections = next(iter((e.get("dframe-code-sections") or {}).values()), {}).get("sections", [])
        ordered = [s["id"] for s in sorted((s for s in sections if s.get("kind") == "manual"), key=lambda s: s.get("order", 0))]
        for gid in ordered + [g for g in names if g not in ordered]:
            if gid in names:
                groups.append({"id": gid, "name": names[gid]})
    except Exception:
        pass
    _groups_cache.update(t=now, groups=groups, assign=assign)
    return groups, assign


_proc_busy = [False]
_proc_start_lock = threading.Lock()   # makes the busy check-and-set atomic: one refresh thread at a time, even under a burst of requests
_proc_fails = [0]          # failed listings in a row: a WARNING once per failure streak, an INFO line when it ends
PROC_MAX_AGE_S = 5         # a cached listing older than this is refreshed in the background (callers still get the old one at once)
PROC_TIMEOUT_S = 25        # one PowerShell + WMI listing (normally 1-3 s; much more under heavy CPU load)


def _session_processes_refresh():
    pids, starts = {}, {}
    try:
        ps = ("Get-CimInstance Win32_Process -Filter \"Name='claude.exe'\" | "
              "ForEach-Object { '{0}|{1}|{2}' -f $_.ProcessId, $_.CreationDate.ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ'), $_.CommandLine }")
        res = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True,
                             encoding="utf-8", errors="replace", timeout=PROC_TIMEOUT_S)
        for line in res.stdout.splitlines():
            m = re.search(r"--resume[= ]([0-9a-f-]{36})", line)
            if m and line.count("|") >= 2:
                pids[m.group(1)] = int(line.split("|", 1)[0])
                starts[m.group(1)] = line.split("|", 2)[1]
        _proc_cache.update(t=time.time(), pids=pids, starts=starts)
        if _proc_fails[0]:
            blog.info("session process listing works again after %d failure(s)", _proc_fails[0])
            _proc_fails[0] = 0
    except Exception as e:
        _proc_cache["t"] = time.time() - 2        # retry soon, keep the last answer
        _proc_fails[0] += 1
        if _proc_fails[0] == 1:                   # once per failure streak, not every 3 s (WMI is slow right after boot and under heavy CPU load)
            blog.warn("session process listing failed (%s: %s); the last answer is used until it works again", type(e).__name__, str(e)[:200])
    finally:
        _proc_busy[0] = False


def session_processes():
    """{cli_id: pid} of running `claude.exe ... --resume=<cli_id>` processes. Never blocks a request: the WMI query runs in a background
    thread (a cached answer older than PROC_MAX_AGE_S starts a refresh); callers get the last answer AT ONCE. Max age of the answer:
    PROC_MAX_AGE_S + the duration of one listing (at most PROC_TIMEOUT_S); {} until the first listing is done; while listings fail the last
    good answer is kept (a WARNING once per failure streak)."""
    with _proc_start_lock:
        if time.time() - _proc_cache["t"] >= PROC_MAX_AGE_S and not _proc_busy[0]:
            _proc_busy[0] = True
            threading.Thread(target=_session_processes_refresh, daemon=True).start()
    return _proc_cache["pids"]


_hist_paths = {}      # cli_id -> history file path (a glob over every project folder is expensive; the path never changes)
_hist_scope = threading.local()


class hist_path_scope:
    """Inside `with hist_path_scope():` the transcript path of a session is looked up once (one session list asked for every path several times).
    For this thread and this block only."""
    def __enter__(self):
        self.outer = getattr(_hist_scope, "memo", None)
        if self.outer is None:
            _hist_scope.memo = {}
        return self

    def __exit__(self, *exc):
        if self.outer is None:
            _hist_scope.memo = None


def history_path(cli_id):
    """The transcript of a session. Shared within a hist_path_scope."""
    memo = getattr(_hist_scope, "memo", None)
    if memo is None:
        return _history_path_find(cli_id)
    if cli_id not in memo:
        memo[cli_id] = _history_path_find(cli_id)
    return memo[cli_id]


def _history_path_find(cli_id):
    if not cli_id or not re.fullmatch(r"[0-9a-f-]{36}", cli_id):
        return None
    hit = _hist_paths.get(cli_id)
    if hit is not None:
        try:
            hit.stat()
            return hit
        except OSError:
            _hist_paths.pop(cli_id, None)
    for p in PROJECTS.glob("*/" + cli_id + ".jsonl"):
        _hist_paths[cli_id] = p
        return p
    return None


# ------------------------------------------------------------------ reading a session's history
def _text_of(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(x.get("text", "") for x in content if isinstance(x, dict) and x.get("type") == "text")
    return ""


def _qkey(text):
    """Key that ties the records of ONE queued message together (queue-operation enqueue / remove, queued_command attachment, user record): the CLI
    writes the same text into all of them; white space is collapsed in case a route ever changes line ends."""
    return " ".join(str(text or "").split())


_SLASH_CMD_RE = re.compile(r"<command-name>\s*(/?[^<\s]+)\s*</command-name>")
_SLASH_ARGS_RE = re.compile(r"(?s)<command-args>(.*?)</command-args>")


def _clean_bridge_text(text):
    """A message forwarded by the relay arrives wrapped (cross-session tags); keep only what the user typed."""
    h = _found_header(text)
    if not h:
        return None
    body = text[text.find(h) + len(h):]
    body = re.sub(r"</?cross-session-message[^>]*>", "", body)
    body = re.sub(r"This came from another Claude session.*", "", body, flags=re.S)
    return body.strip()


def _tool_summary(block):
    """One short line for a tool call: its name and the most telling argument."""
    inp = block.get("input") if isinstance(block.get("input"), dict) else {}
    detail = ""
    for key in ("description", "command", "file_path", "pattern", "to", "query", "url", "prompt", "skill"):
        if inp.get(key):
            detail = " ".join(str(inp[key]).split())
            break
    name = str(block.get("name") or "tool")
    return (name + (": " + detail if detail else ""))[:200]


def _tool_detail(block):
    """Full text of a tool call for the expanded row: the whole command / the arguments, one per line."""
    inp = block.get("input") if isinstance(block.get("input"), dict) else {}
    if not inp:
        return ""
    cmd = inp.get("command")
    if isinstance(cmd, str) and cmd:
        d = str(inp.get("description") or "")
        return ((d + "\n\n") if d and d != cmd else "") + cmd[:6000]
    parts = []
    for k, v in inp.items():
        v = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
        cap = 20000 if k in ("message", "prompt") else 1500          # a subagent's final report / task is shown whole in the subagent view
        parts.append("%s: %s" % (k, v[:cap] + ("..." if len(v) > cap else "")))
    return "\n".join(parts)[:24000]


def _abandoned_branches(par, leaf):
    """{uuid: root uuid of its branch} for records on a branch the conversation left (a rollback: the session was resumed at an earlier
    message and went on from there). par: uuid -> parentUuid of every record of the file; leaf: the last conversation record."""
    if not leaf or leaf not in par:
        return {}
    active, cur = set(), leaf
    while cur and cur not in active and cur in par:
        active.add(cur)
        cur = par[cur]
    kids = {}
    for u, pu in par.items():
        if pu:
            kids.setdefault(pu, []).append(u)
    dead, stack = {}, []
    for n in active:
        for k in kids.get(n, ()):
            if k not in active:
                stack.append((k, k))
    while stack:
        n, root = stack.pop()
        if n in dead:
            continue
        dead[n] = root
        stack.extend((c, root) for c in kids.get(n, ()))
    return dead


def _result_text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(x.get("text", "") for x in content if isinstance(x, dict) and x.get("type") == "text")
    return ""


def _clip_result(text, limit=6000):
    text = str(text or "")
    if len(text) <= limit:
        return text
    return text[:limit * 6 // 10] + "\n... [%d characters clipped] ...\n" % (len(text) - limit) + text[-limit * 4 // 10:]


def _secs_between(a, b):
    """Seconds between two ISO timestamps (None if either is missing or unreadable)."""
    try:
        fa = datetime.datetime.fromisoformat(str(a).replace("Z", "+00:00"))
        fb = datetime.datetime.fromisoformat(str(b).replace("Z", "+00:00"))
        d = (fb - fa).total_seconds()
        return round(d, 1) if 0 <= d < 3600 else None
    except Exception:
        return None


class _Hist:
    """Parse state of one history file: records are fed once, in order; the file only grows, so a poll parses just the new bytes."""
    def __init__(self, sidechain):
        self.sidechain = sidechain
        self.items, self.last_stop, self.last_type = [], None, None
        self.last_model = None
        self.tool_desc, self.background = {}, {}
        self.par, self.leaf = {}, None
        self.prev_ts = None
        self.tool_items = {}     # tool_use_id -> thread item (the result is attached when it arrives)
        self.tinfo = {}          # tool_use_id -> Bash / PowerShell call (command, description, background?)
        self.tasks = {}          # task key -> background task / subagent record (see bgtasks())
        self.alias = {}          # background task id / agent id -> key in tasks
        self.off = 0            # bytes consumed (always at a line boundary)
        self.start = 0          # where parsing began (0 = whole file; > 0 = only the tail of a big file)
        self.final = None       # (off, items after dropping abandoned branches)
        self.early = {}         # text key -> [items made from queue-operation/enqueue records that no later record has claimed yet] (see _queue_op)
        self.absorbed = {}      # text key -> [items claimed by a remove/absorbed_mid_turn whose queued_command attachment has not come yet]

    def _tasks_feed(self, t, o, content, prev_ts):
        ts = o.get("timestamp")
        if t == "assistant":
            for b in content:
                if not (isinstance(b, dict) and b.get("type") == "tool_use" and b.get("id")):
                    continue
                nm, inp = b.get("name"), (b.get("input") if isinstance(b.get("input"), dict) else {})
                if nm in ("Bash", "PowerShell"):
                    self.tinfo[b["id"]] = {"name": nm, "command": str(inp.get("command") or "")[:6000], "description": str(inp.get("description") or ""),
                                           "ts": ts}
                    if len(self.tinfo) > 1500:
                        self.tinfo.pop(next(iter(self.tinfo)))
                elif nm in ("Agent", "Task"):
                    self._add_task(b["id"], {"id": b["id"], "kind": "agent", "name": nm, "description": str(inp.get("description") or inp.get("subagent_type") or "subagent"),
                                             "command": str(inp.get("prompt") or "")[:6000], "subagent_type": inp.get("subagent_type"),
                                             "started": ts, "ended": None, "status": "running", "agent_id": None, "output_file": None, "output": ""})
        elif t == "user":
            res = o.get("toolUseResult") if isinstance(o.get("toolUseResult"), dict) else {}
            for b in content:
                if not (isinstance(b, dict) and b.get("type") == "tool_result"):
                    continue
                tid = b.get("tool_use_id")
                text = _result_text(b.get("content"))
                err = bool(b.get("is_error")) or bool(re.match(r"\s*Exit code [1-9]", text)) or bool(res.get("interrupted"))
                it = self.tool_items.get(tid)
                if it is not None:
                    it["result"] = {"text": _clip_result(text), "error": err}
                    if res.get("agentId") and it.get("tool") in ("Agent", "Task"):
                        it["agent_id"] = "agent-" + str(res["agentId"])         # the subagent's own transcript: the page opens its thread on a click
                    ri = readimg.result_image(b.get("content")) if it.get("read_image") else None
                    if ri:
                        it["result_image"] = ri       # only the type and size: the picture itself is fetched on demand (GET /tool_image)
                task = self.tasks.get(tid)
                if task and task["kind"] == "agent":
                    if res.get("agentId") and res.get("isAsync"):
                        task["agent_id"] = str(res["agentId"])
                        self.alias[task["agent_id"]] = tid
                    else:
                        task["ended"], task["status"] = ts, ("failed" if err else "done")
                        task["output"] = _clip_result(text, 8000)
                        if res.get("agentId"):
                            task["agent_id"] = str(res["agentId"])
                    continue
                info = self.tinfo.get(tid)
                bg = res.get("backgroundTaskId")
                if info and bg:
                    m = re.search(r"written to:\s*(\S.*?\.output)", text)
                    self._add_task(str(bg), {"id": str(bg), "kind": "shell", "name": info["name"], "description": info["description"] or info["command"].splitlines()[0][:120],
                                             "command": info["command"], "started": info["ts"], "ended": None, "status": "running", "agent_id": None,
                                             "output_file": m.group(1) if m else None, "output": ""})
                    self.alias[tid] = str(bg)

    def _add_task(self, key, rec):
        self.tasks[key] = rec
        while len(self.tasks) > 400:
            self.tasks.pop(next(iter(self.tasks)))

    def _notify(self, o):
        """<task-notification> records (queue-operation, user, attachment): a background task / agent finished."""
        parts = []
        for v in (o.get("content"), (o.get("message") or {}).get("content") if isinstance(o.get("message"), dict) else None, o.get("attachment")):
            if isinstance(v, str):
                parts.append(v)
            elif isinstance(v, list):
                parts.append(_text_of(v))
            elif isinstance(v, dict):
                parts.append(json.dumps(v, ensure_ascii=False))
        text = "\n".join(parts)
        for m in re.finditer(r"<task-notification>(.*?)</task-notification>", text, re.S):
            body = m.group(1)

            def tag(n):
                x = re.search(r"<%s>(.*?)</%s>" % (n, n), body, re.S)
                return x.group(1).strip() if x else None
            tid, tuid = tag("task-id"), tag("tool-use-id")
            key = self.alias.get(tid) or (tuid if tuid in self.tasks else None) or tid
            if not key:
                continue
            st = (tag("status") or "").lower()
            status = {"completed": "done", "failed": "failed", "killed": "stopped", "cancelled": "stopped", "canceled": "stopped", "stopped": "stopped"}.get(st, st or "done")
            task = self.tasks.get(key)
            if task is None:
                task = {"id": key, "kind": "shell", "name": "task", "description": (tag("summary") or key)[:160], "command": "", "started": None, "ended": None,
                        "status": "running", "agent_id": None, "output_file": None, "output": ""}
                self._add_task(key, task)
            task["status"], task["ended"] = status, o.get("timestamp") or task["ended"]
            if tag("output-file") and not task.get("output_file"):
                task["output_file"] = tag("output-file")
            if tag("summary"):
                task["summary"] = tag("summary")[:300]

    def _queue_op(S, o):
        """`queue-operation` records. The CLI writes `enqueue` (with the text) the moment it accepts a message; the record the thread used to show it by
        comes later: a `user` record ~0.2 s later when the session was idle (after a `dequeue`), or a `queued_command` attachment only at the next tool
        boundary when a turn was running (minutes later in a long turn). Meanwhile msgmatch.py had already found the text in the enqueue record and
        closed the page's waiting bubble, so the message was nowhere. Now an enqueue of the owner's text becomes a thread item at once (id "q-...",
        queued=True, pending_read=True until the session takes it); the later record is deduplicated against it: a `user` record replaces it (its uuid
        is the one rollback / search need), a `queued_command` attachment is dropped (the item keeps its place and gets att_id). `remove` says what
        became of a queued text: absorbed_mid_turn = read by the model (its attachment may come before or after, or not at all with older CLIs),
        delivered_to_agent = handed to a running subagent; any other reason marks the item lost. Only plain texts of the owner (page / app) are shown
        early; notices, hand-backs and slash commands keep the old path."""
        op, content = o.get("operation"), o.get("content")
        if not isinstance(content, str) or not content.strip():
            return
        text = content.strip()
        key = _qkey(text)
        if op == "enqueue":
            if text.startswith("<") or "<command-name>" in text[:200]:
                return
            rec = {"origin": {}, "entrypoint": None, "isMeta": None}
            specs = msgsource.classify(rec, text, (HEADER, LEGACY_HEADER), _clean_bridge_text)
            if len(specs) != 1 or specs[0].get("role") not in ("owner", "user"):
                return
            spec = dict(specs[0])
            spec.pop("suffix", None)
            ts = o.get("timestamp") or S.prev_ts or ""
            it = {"id": "q-" + hashlib.sha1((str(ts) + "\n" + key).encode("utf-8", "replace")).hexdigest()[:16], "ts": ts, "bridge": False, "source": None,
                  "from_id": None, "from_name": None, "queued": True, "pending_read": True, **spec}
            S.items.append(it)
            S.early.setdefault(key, []).append(it)
            if len(S.early) > 1000:                # never grows without bound (a text that no later record ever claims: the session died with it in the queue)
                S.early.pop(next(iter(S.early)))
        elif op == "remove":
            lst = S.early.get(key)
            if not lst:
                return
            it = lst.pop(0)
            if not lst:
                del S.early[key]
            it.pop("pending_read", None)
            reason = str(o.get("reason") or "")
            if reason == "absorbed_mid_turn":
                S.absorbed.setdefault(key, []).append(it)
                if len(S.absorbed) > 1000:
                    S.absorbed.pop(next(iter(S.absorbed)))
            elif reason == "delivered_to_agent":
                it["delivered_to"] = "agent"
            else:
                it["lost"] = reason or "removed"

    def _early_pop(S, text, how):
        """The item made from the enqueue record of this text, or None. how="user": the record right after a dequeue - the newest unclaimed item (same
        message, 0.2 s apart). how="att": the queued_command attachment - the oldest unclaimed item (the CLI queue is first in, first out), or the item a
        remove/absorbed_mid_turn already claimed (the attachment may come after the remove)."""
        key = _qkey(text)
        lst = S.early.get(key)
        if lst:
            it = lst.pop(-1 if how == "user" else 0)
            if not lst:
                del S.early[key]
            return it
        if how == "att":
            lst = S.absorbed.get(key)
            if lst:
                it = lst.pop(0)
                if not lst:
                    del S.absorbed[key]
                return it
        return None

    def _queued_command(S, o, att):
        """A message that arrives while a turn is running is not written as a `user` record: the CLI keeps it in its queue and, when the turn reaches a
        tool boundary, writes it as an `attachment` record of type `queued_command` (the model gets it as "The user sent a new message while you were
        working"). Without this the message was never shown in the thread. Task notifications and harness reminders stay out (announced elsewhere);
        the item carries queued=True. When the enqueue record already made the item (see _queue_op), this record only completes it."""
        prompt = att.get("prompt")
        text = (prompt if isinstance(prompt, str) else _text_of(prompt)).strip()
        if not text or text.startswith("<task-notification") or att.get("reminderId") or "<local-command-caveat>" in text[:40]:
            return
        if att.get("commandMode") not in (None, "prompt"):
            return
        early = S._early_pop(text, "att")
        if early is not None:
            early.pop("pending_read", None)
            early["att_id"] = o.get("uuid")
            return
        og = att.get("origin") if isinstance(att.get("origin"), dict) else {}
        rec = {"origin": og, "entrypoint": o.get("entrypoint"), "isMeta": att.get("isMeta")}
        base = {"id": o.get("uuid"), "ts": att.get("timestamp") or o.get("timestamp"), "bridge": False, "source": None, "from_id": None, "from_name": None, "queued": True}
        if text.startswith("<command-") or "<command-name>" in text[:200]:
            cm = _SLASH_CMD_RE.search(text)
            if cm:
                args = _SLASH_ARGS_RE.search(text)
                S.items.append({**base, "role": "user", "text": (cm.group(1) + (" " + args.group(1).strip() if args and args.group(1).strip() else "")), "source": "owner_app", "slash": True})
            return
        for spec in msgsource.classify(rec, text, (HEADER, LEGACY_HEADER), _clean_bridge_text):
            suffix = spec.pop("suffix", "")
            S.items.append({**base, **spec, "id": (base["id"] + "-t90") if suffix and base["id"] else base["id"]})

    def feed(self, line):
        S, sidechain = self, self.sidechain
        if True:
            if True:
                if "<task-notification>" in line:      # a finished task is announced in several record types (queue-operation, attachment, user)
                    for tid in re.findall(r"<task-id>([^<]+)</task-id>", line):
                        S.background.pop(tid.strip(), None)
                try:
                    o = json.loads(line)
                except Exception:
                    return
                t = o.get("type")
                u = o.get("uuid")
                if "<task-notification>" in line and not o.get("isSidechain"):
                    S._notify(o)
                prev_ts, S.prev_ts = S.prev_ts, (o.get("timestamp") or S.prev_ts)
                if u:
                    S.par[u] = o.get("parentUuid") or o.get("logicalParentUuid")
                    if t in ("user", "assistant") and not o.get("isSidechain"):
                        S.leaf = u
                if t == "attachment" and not sidechain and not o.get("isSidechain"):
                    att = o.get("attachment")
                    if isinstance(att, dict) and att.get("type") == "queued_command":
                        S._queued_command(o, att)      # a message that reached the session while it was busy (see _queued_command)
                    return
                if t == "queue-operation" and not sidechain:
                    S._queue_op(o)                     # a message the CLI has just accepted: shown now, not when its user / attachment record comes (see _queue_op)
                    return
                if t in ("user", "assistant"):
                    S.last_type = t
                    msg = o.get("message") or {}
                    if t == "assistant":
                        S.last_stop = msg.get("stop_reason")
                        if not o.get("isSidechain") and msg.get("model") and not str(msg.get("model")).startswith("<"):
                            S.last_model = msg.get("model")      # the model that really answered last (the "answered by" mark)
                    if o.get("isSidechain") and not sidechain:
                        return
                    content = msg.get("content")
                    if (not o.get("isSidechain") or sidechain) and isinstance(content, list):
                        S._tasks_feed(t, o, content, prev_ts)
                    if not o.get("isSidechain"):
                        if t == "assistant" and isinstance(content, list):
                            for block in content:
                                if isinstance(block, dict) and block.get("type") == "tool_use":
                                    S.tool_desc[block.get("id")] = _tool_summary(block)
                                    inp = block.get("input") if isinstance(block.get("input"), dict) else {}
                                    for key in ("task_id", "shell_id", "bash_id"):      # TaskStop / KillShell
                                        S.background.pop(str(inp.get(key)), None)
                        elif t == "user":
                            res = o.get("toolUseResult")
                            if isinstance(res, dict) and res.get("backgroundTaskId") and isinstance(content, list):
                                use_id = next((b.get("tool_use_id") for b in content if isinstance(b, dict) and b.get("type") == "tool_result"), None)
                                S.background[str(res["backgroundTaskId"])] = {"id": str(res["backgroundTaskId"]), "ts": o.get("timestamp"),
                                                                          "text": S.tool_desc.get(use_id) or "background task"}
                            elif "<task-notification>" in (content if isinstance(content, str) else _text_of(content)):
                                for tid in re.findall(r"<task-id>([^<]+)</task-id>", content if isinstance(content, str) else _text_of(content)):
                                    S.background.pop(tid.strip(), None)
                    first_tool_at = None      # index in S.items of the first tool row of this record: its text goes BEFORE it
                    if t == "assistant" and isinstance(msg.get("content"), list):
                        for n, block in enumerate(msg["content"]):   # what the session is doing right now
                            if isinstance(block, dict) and block.get("type") == "thinking":
                                # the transcript usually keeps only a signature (text redacted): the row shows "hidden" and how long it took
                                S.items.append({"id": "%s-t%d" % (o.get("uuid"), n), "ts": o.get("timestamp"), "bridge": False, "source": "thinking",
                                                "from_id": None, "from_name": None, "role": "tool", "kind": "thinking",
                                                "text": "thinking", "think_text": str(block.get("thinking") or "")[:20000], "think_sig": str(block.get("signature") or "")[:64],
                                                "dur_s": _secs_between(prev_ts, o.get("timestamp"))})
                            elif isinstance(block, dict) and block.get("type") == "tool_use":
                                if first_tool_at is None:
                                    first_tool_at = len(S.items)
                                it = {"id": "%s-t%d" % (o.get("uuid"), n), "ts": o.get("timestamp"), "bridge": False, "source": "tool",
                                      "from_id": None, "from_name": None, "role": "tool", "text": _tool_summary(block),
                                      "tool": block.get("name"), "detail": _tool_detail(block)}
                                if block.get("name") in ("Agent", "Task"):       # a subagent call: the page links the row to the subagent's thread (agent_id arrives with the result)
                                    inp_ = block.get("input") if isinstance(block.get("input"), dict) else {}
                                    it["use_id"], it["sub_desc"] = block.get("id"), str(inp_.get("description") or "")[:200]
                                rp = readimg.read_image_path(block)
                                if rp:
                                    it["read_image"], it["use_id"] = rp, block.get("id")       # the page shows a thumbnail of this file (exact path, not a guess from the text)
                                S.items.append(it)
                                if block.get("id"):
                                    S.tool_items[block["id"]] = it
                                    if len(S.tool_items) > 1500:
                                        S.tool_items.pop(next(iter(S.tool_items)))
                    text = _text_of(msg.get("content")).strip()
                    if not text:
                        return
                    base = {"id": o.get("uuid"), "ts": o.get("timestamp"), "bridge": False, "source": None, "from_id": None, "from_name": None}
                    if t == "assistant":
                        it_ = {**base, "role": "assistant", "text": text, "source": "assistant",
                               "api_error": bool(o.get("isApiErrorMessage")), "error_kind": o.get("error") if o.get("isApiErrorMessage") else None,
                               "final": _is_spoken_final(o)}      # False = text written mid-turn (before a tool call): shown as a message, never read aloud or alerted
                        if first_tool_at is not None:       # the model wrote the text, then called the tool: same order in the thread
                            S.items.insert(first_tool_at, it_)
                        else:
                            S.items.append(it_)
                    else:                                     # who wrote it: the owner (page / app / terminal), another session, a subagent, the harness (msgsource.py)
                        specs = msgsource.classify(o, text, (HEADER, LEGACY_HEADER), _clean_bridge_text)
                        early = S._early_pop(text, "user") if specs else None     # the enqueue record already made an item of this text: this record (with its uuid) takes its place
                        if early is not None:                                      # (only when this record yields an item itself: the message must never go away)
                            for k in range(len(S.items) - 1, -1, -1):
                                if S.items[k] is early:
                                    del S.items[k]
                                    break
                        for spec in specs:
                            suffix = spec.pop("suffix", "")    # a mailbox part split off the front of a record gets its own id
                            prev = S.items[-1] if S.items else None
                            if spec.get("sys_kind") == "image_note" and prev and prev.get("read_image") and not prev.get("image_note"):
                                prev["image_note"] = spec["text"][:1500]       # the note about a Read image belongs under its thumbnail, not in a block of its own
                                continue
                            S.items.append({**base, **spec, "id": (base["id"] + suffix) if suffix and base["id"] else base["id"]})
                elif t == "system" and o.get("subtype") == "stop_hook_summary":
                    S.last_stop = "end_turn"


def final_of_record(o):
    """-> (is_final, is_error) for one parsed jsonl record."""
    if o.get("type") != "assistant" or o.get("isSidechain"):
        return False, False
    if o.get("isApiErrorMessage"):
        return True, True
    msg = o.get("message") or {}
    content = msg.get("content")
    if msg.get("stop_reason") in (None, "tool_use") or not isinstance(content, list):
        return False, False
    if any(isinstance(b, dict) and b.get("type") == "text" and str(b.get("text") or "").strip() for b in content):
        return True, False
    return False, False


def _is_spoken_final(o):
    """True for an assistant record that is the final answer of a turn: the model stopped (stop_reason is not None / "tool_use"), the text is real (not an API
    error, not the harness' synthetic placeholder), and it is not a subagent record. Text written before a tool call is not final."""
    if o.get("isSidechain") or o.get("isApiErrorMessage"):
        return False
    msg = o.get("message") or {}
    if msg.get("model") == "<synthetic>":
        return False
    return bool(final_of_record(o)[0])


HIST_CACHE_MAX = 6
TAIL_START = 4 * 1024 * 1024        # a file bigger than this is first parsed from its last 4 MB (widened while too few items come out)
_hist_cache = {}                    # (path, sidechain) -> _Hist, least recently used first


def _hist_feed(path, S, size):
    with open(path, "rb") as f:
        f.seek(S.off)
        if S.off == S.start and S.start > 0:      # a tail window starts mid-line: skip to the next line boundary
            f.readline()
            S.off = f.tell()
        while True:
            raw = f.readline()
            if not raw or not raw.endswith(b"\n"):      # end of file or a half-written line: leave it for the next poll
                break
            S.off += len(raw)
            S.feed(raw.decode("utf-8", errors="replace"))


def read_history(path, limit=80, sidechain=False):
    """Conversation items [{role, text, ts, bridge}] plus turn state, from a session's .jsonl. Cached and incremental (by file size); a
    big file is read from its tail only (state["partial"]), widened until `limit` items are found."""
    key = (str(path), bool(sidechain))
    try:
        st_ = Path(path).stat()
        size, mtime = st_.st_size, st_.st_mtime
    except OSError:
        return [], {"idle": True, "file_age_s": None, "last_stop": None, "total": 0, "returned": 0, "background": []}
    S = _hist_cache.pop(key, None)
    if S and size < S.off:
        S = None                                          # the file got shorter (rollback / rewrite): start again
    window = TAIL_START
    while True:
        if S is None:
            S = _Hist(sidechain)
            if size > window:
                S.start = S.off = size - window
        try:
            _hist_feed(path, S, size)
        except Exception:
            pass
        if S.start > 0 and len(S.items) < limit + 20:     # too few items in the tail: widen and parse again
            window *= 4
            S = None
            if window >= size:
                S = _Hist(sidechain)
                _hist_feed_safe(path, S, size)
                break
            continue
        break
    _hist_cache[key] = S
    while len(_hist_cache) > HIST_CACHE_MAX:
        _hist_cache.pop(next(iter(_hist_cache)))
    if S.final is None or S.final[0] != S.off:
        items = S.items
        if not sidechain:
            dead = _abandoned_branches(S.par, S.leaf)
            if dead:
                def base(i):
                    return re.sub(r"-t\d+$", "", str(i.get("id") or ""))
                # Parallel tool calls also leave sibling records off the active chain; those are NOT a rollback. A dead branch counts as
                # abandoned only if it holds an assistant reply; then everything of that branch (tool lines too) goes with it.
                roots = {dead[base(i)] for i in items if i.get("role") == "assistant" and base(i) in dead}
                items = [i for i in items if base(i) not in dead or dead[base(i)] not in roots]
        S.final = (S.off, items)
    items = S.final[1]
    age = time.time() - mtime
    idle = age >= IDLE_SECONDS and (S.last_stop == "end_turn" or S.last_type is None)
    partial = S.start > 0
    return [dict(i) for i in items[-limit:]], {"idle": bool(idle), "file_age_s": int(age), "last_stop": S.last_stop, "model": S.last_model,
                                              "total": len(items) + (1 if partial else 0), "returned": min(len(items), limit),
                                              "background": [dict(b) for b in S.background.values()], "partial": partial}


def _hist_feed_safe(path, S, size):
    try:
        _hist_feed(path, S, size)
    except Exception:
        pass


# ------------------------------------------------------------------ messages from the web interface
def load_messages():
    return read_json(STATE / "messages.json", {})


def refresh_statuses(msgs, items, path=None, local_id=None):
    """Update statuses from relay reports (outbox) and from what the session history shows. `path` = the session's history file: the whole
    transcript is searched (normalised text, msgmatch.py), not only the window `items`; see msgmatch.decide for the rules (delivered + later
    assistant record, 10-minute safety net). Messages that were not delivered anywhere stay as they are."""
    changed = False
    for mid, m in msgs.items():
        rep = read_json(OUTBOX / (mid + ".status.json"), None)
        if rep and m.get("delivery") != rep.get("delivery"):
            m["delivery"] = rep.get("delivery")
            m["status"] = "forwarded"
            changed = True
        seen = any(i.get("bridge") and i["text"] == m["text"] for i in items)
        if not seen and path and m.get("to") == local_id:
            try:
                seen = msgmatch.decide(m, path) == "in_session"
            except Exception as e:
                blog.error("message match failed: %s: %s", type(e).__name__, e)
        if seen and m.get("status") != "in_session":
            m["status"] = "in_session"
            changed = True
    return changed


def send_message(local_id, text, header=None, force_console=False):
    """header: the line put before the text (default: the 'user writes' line); the interface MCP tool passes 'From <title> (<id>):'."""
    own_header = header is not None
    header = header or HEADER
    if not valid_local_id(local_id):
        return 400, {"error": "bad session id"}
    text = (text or "").strip()
    if not text or len(text) > MAX_TEXT:
        return 400, {"error": "text must be 1..%d characters" % MAX_TEXT}
    sess = all_sessions().get(local_id)
    if not sess:
        return 404, {"error": "unknown session"}
    if sess["archived"]:
        return 409, {"error": "session is archived"}
    if CONSOLE.is_locked(local_id):
        if not text.startswith(PAUSE_PREFIX):
            # on the console: talk to it directly; the same header the relay adds, so the history labels it as typed on the page
            code, obj = _console_call(CONSOLE.send, local_id, header, text, own_header)
            return code, {**obj, "route": "console"}
    if force_console or not ACCOUNTS.relay_enabled() or sess.get("source") == "cli" or _wants_no_instructions(local_id, sess.get("cli_id")):
        # Default route: every session runs through a console process of this service; it is started when needed.
        # (The relay is a spare, switched on in Settings; a CLI-only session has no app chip, so it never goes to the relay.)
        code, obj = _console_call(CONSOLE.send_direct, local_id, header, text, own_header)
        return code, {**obj, "route": "console"}
    if own_header:
        text = header + "\n" + text
    mid = "m%d_%s" % (int(time.time()), uuid.uuid4().hex[:4])
    rec = {"id": mid, "to": local_id, "text": text, "ts": int(time.time()), "status": "waiting_relay", "delivery": None}
    with _lock:
        msgs = load_messages()
        msgs[mid] = rec
        write_json(STATE / "messages.json", msgs)
        write_json(INBOX / (mid + ".json"), {"id": mid, "to": local_id, "title": sess["title"], "text": text, "ts": rec["ts"]})
    return 200, {"id": mid, "status": rec["status"], "route": "relay"}


MAILBOX = STATE / "mailbox"
MAILBOX_MAX = 50


def mailbox_items(local_id):
    return read_json(MAILBOX / (local_id + ".json"), []) if valid_local_id(local_id) else []


def mailbox_add(local_id, frm_title, frm_id, text):
    with _lock:
        items = mailbox_items(local_id)
        if len(items) >= MAILBOX_MAX:
            return None
        items.append({"from": frm_title, "from_id": frm_id, "text": text, "ts": int(time.time())})
        MAILBOX.mkdir(parents=True, exist_ok=True)
        write_json(MAILBOX / (local_id + ".json"), items)
        return len(items)


def mailbox_drop(local_id, n):
    with _lock:
        items = mailbox_items(local_id)[n:]
        f = MAILBOX / (local_id + ".json")
        if items:
            write_json(f, items)
        else:
            try:
                f.unlink()
            except OSError:
                pass


def _mailbox_prefix(local_id):
    items = mailbox_items(local_id)
    if not items:
        return "", 0
    lines = ["[Mailbox: %d message(s) left for you while you were not running]" % len(items)]
    for m in items:
        lines.append("From %s (%s) at %s: %s" % (m["from"], m["from_id"], time.strftime("%H:%M", time.localtime(m["ts"])), m["text"]))
    return "\n".join(lines) + "\n\n", len(items)


def _console_call(fn, local_id, header, text, own_header):
    """Deliver through the console; messages waiting in the mailbox of this session go in front and are removed only after a successful delivery."""
    pre, n = _mailbox_prefix(local_id)
    code, obj = fn(local_id, pre + _console_text(header, text, own_header))
    if code == 200 and n:
        mailbox_drop(local_id, n)
        obj = {**obj, "mailbox_delivered": n}
    return code, obj


_ctx_cache = {}       # path -> (size, mtime, value)
CTX_WINDOWS = (256 * 1024, 1024 * 1024, 4 * 1024 * 1024, 16 * 1024 * 1024, 64 * 1024 * 1024)      # read from the end, widened until the answer is certain


def _ctx_scan(data, partial):
    """ctx_tokens of the bytes `data` = the end of a file. partial = the file goes on before `data` (its first line may be cut).
    Returns None when the answer cannot be known from this part; otherwise exactly what a whole-file read gives."""
    r = max(data.rfind(b'"compact_boundary"'), data.rfind(b'"isCompactSummary"'))
    i = max(r, 0)
    lines = data[i:].splitlines()
    first_ok = 0 if (r >= 0 or not partial) else 1        # without a marker in the window the first (maybe cut) line is not trusted
    for k in range(len(lines) - 1, first_ok - 1, -1):
        raw = lines[k]
        if b'"usage"' not in raw:
            continue
        try:
            o = json.loads(raw)
        except ValueError:
            continue
        m = o.get("message") if isinstance(o, dict) else None
        u = m.get("usage") if isinstance(m, dict) and m.get("role") == "assistant" else None
        if isinstance(u, dict):
            n = sum(int(u.get(key) or 0) for key in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
            if n > 0:
                return n
    if partial and r < 0:
        return None                                    # a marker may lie further back, a usage record too
    chars = 0
    for raw in lines:                                  # fallback: no usage record at all
        try:
            o = json.loads(raw)
        except ValueError:
            continue
        m = o.get("message") if isinstance(o, dict) else None
        c = m.get("content") if isinstance(m, dict) else None
        if isinstance(c, str):
            chars += len(c)
        elif isinstance(c, list):
            chars += sum(len(b.get("text") or "") for b in c if isinstance(b, dict) and b.get("type") == "text")
    return chars // 4


def ctx_tokens(cli_id):
    """Context size of a session: usage of the LAST assistant record after the last compaction (input + cache_read + cache_creation
    tokens = the real size of the last turn); without any usage, chars/4 of the message text after the compaction.
    Read from the end of the file in growing windows (cached by size and mtime)."""
    path = history_path(cli_id)
    if not path:
        return 0
    try:
        st = path.stat()
    except OSError:
        return 0
    key = str(path)
    ent = _ctx_cache.get(key)
    if ent and ent[0] == st.st_size and ent[1] == st.st_mtime:
        return ent[2]
    val = None
    try:
        with open(path, "rb") as f:
            for w in CTX_WINDOWS:
                if w >= st.st_size:
                    break
                f.seek(st.st_size - w)
                data = f.read(w)
                _rb("ctx_tokens", len(data))
                val = _ctx_scan(data, True)
                if val is not None:
                    break
            if val is None:
                f.seek(0)
                data = f.read(st.st_size)
                _rb("ctx_tokens", len(data))
                val = _ctx_scan(data, False)
    except OSError:
        return 0
    if len(_ctx_cache) > 2000:
        _ctx_cache.clear()
    _ctx_cache[key] = (st.st_size, st.st_mtime, val)
    return val


def history_age_s(cli_id):
    path = history_path(cli_id)
    try:
        return time.time() - path.stat().st_mtime if path else None
    except OSError:
        return None


WARM_S = 55 * 60
BIG_CTX = 150000


def _console_text(header, text, own_header):
    return header + "\n" + text if own_header else CONSOLE_HINT + "\n" + header + "\n" + text


APP_LIVE_S = max(0, int(_env_float("BRIDGE_APP_LIVE_S", 900)))   # a card focused / driven in the app within this many seconds counts as open in the app


def app_live_reason(local_id, rec, now=None):
    """Why the session counts as OPEN IN THE DESKTOP APP (a console must not be started for it), or None.
    The app keeps no process for an idle session, so the process alone misses it.
    Signals: (1) a claude process of the app runs it now; (2) its card says the owner focused it, or the app drove a turn, in the last APP_LIVE_S seconds.
    The console's own writes do not touch the card, so a console-driven session is not mistaken for an app one."""
    if not str(local_id).startswith("local_"):
        return None
    now = now or time.time()
    cli_id = rec.get("cli_id")
    if cli_id:
        try:
            proc = CONSOLE.app_process(cli_id)
        except Exception as e:                                  # process scan failed: say so, and fall back to the card signal below
            blog.warn("app_live_reason: process scan failed for %s: %s: %s", local_id, type(e).__name__, e)
            proc = None
        if proc:
            return "an app process (pid %s) runs it" % proc.get("ProcessId")
    seen = max(rec.get("last_focused") or 0, rec.get("last_activity") or 0)
    if seen and now - seen < APP_LIVE_S:
        return "it was used in the app %d min ago" % max(0, int((now - seen) // 60))
    return None


def iface_context(sid):
    """my_context of the `interface` MCP server: the context estimate that send_message reports as "target context ~Nk" (ctx_tokens), for one session.
    sid is a local_ id or a cli_ id (a CLI-only session)."""
    if not valid_local_id(sid):
        return 400, {"error": "bad session id"}
    cli = sid[4:] if sid.startswith("cli_") else (all_sessions().get(sid) or {}).get("cli_id")
    if not cli and sid not in all_sessions():
        return 404, {"error": "unknown session"}
    if not cli or not history_path(cli):
        return 404, {"error": "no transcript for this session yet: context is 0 or unknown"}
    est = ctx_tokens(cli)
    return 200, {"session_id": sid, "cli_id": cli, "est_tokens": est, "large": est > BIG_CTX}


_iface_sends = {}          # caller local_id -> [timestamps]: loop protection for the interface MCP send_message
IFACE_RATE = (20, 600)


def iface_send(data):
    """send_message of the `interface` MCP server: another session writes to a session through this service.
    wake: auto (default) = a running console gets it at once; a session open in the desktop app gets it in its mailbox (a console copy would
    work in the same folder next to the app); any other session is started / resumed on the console. later = mailbox only. now = like auto.
    The answer carries `branch` and `why`."""
    frm, to, text = str(data.get("from") or ""), str(data.get("to") or ""), str(data.get("text") or "").strip()
    if not valid_local_id(to):
        return 400, {"error": "bad session id"}
    if not valid_local_id(frm):
        return 400, {"error": "unknown caller"}
    if frm == to:
        return 400, {"error": "refused: a session cannot send a message to itself"}
    if not text or len(text) > MAX_TEXT:
        return 400, {"error": "message must be 1..%d characters" % MAX_TEXT}
    wake = str(data.get("wake") or "auto")
    if wake not in ("auto", "now", "later"):
        return 400, {"error": "wake must be auto, now or later"}
    sess = all_sessions()
    if to not in sess:
        return 404, {"error": "unknown session"}
    now = time.time()
    with _lock:
        hist = [t for t in _iface_sends.get(frm, []) if now - t < IFACE_RATE[1]]
        if len(hist) >= IFACE_RATE[0]:
            _iface_sends[frm] = hist
            return 429, {"error": "rate limit: at most %d messages per %d minutes from one session" % (IFACE_RATE[0], IFACE_RATE[1] // 60)}
        hist.append(now)
        _iface_sends[frm] = hist
    ftitle = (sess.get(frm) or {}).get("title") or frm
    header = "From %s (%s):" % (ftitle, frm)
    if ACCOUNTS.relay_enabled() and sess[to].get("cli_id") in session_processes() and not CONSOLE.is_locked(to):
        return send_message(to, text, header)          # relay on + live app process: the relay route
    est = ctx_tokens(sess[to].get("cli_id"))
    info = {"est_tokens": est}
    if sess[to]["archived"]:
        return 409, {"error": "session is archived"}
    if not CONSOLE.is_locked(to):
        why = app_live_reason(to, sess[to])
        if why:                                         # open in the desktop app: mailbox only, no console copy next to it
            n = mailbox_add(to, ftitle, frm, text)
            if n is None:
                return 429, {"error": "mailbox of that session is full (%d)" % MAILBOX_MAX}
            blog.info("iface send %s -> %s: left in the mailbox (%d waiting); open in the desktop app (%s)", frm, to, n, why)
            return 200, {**info, "wake": "later", "route": "mailbox", "queued": n, "app_open": True,
                         "branch": "mailbox_app_live", "why": "open in the desktop app (%s)" % why,
                         "note": "delivered to mailbox: session is open in the desktop app (%s); no console was started" % why}
        if wake != "later":                             # auto: wake the console, cold or warm; only the app check above and wake=later use the mailbox
            wake = "now"
        info["wake"] = wake
        if wake == "later":
            n = mailbox_add(to, ftitle, frm, text)
            if n is None:
                return 429, {"error": "mailbox of that session is full (%d)" % MAILBOX_MAX}
            return 200, {**info, "route": "mailbox", "queued": n, "branch": "mailbox_later", "why": "wake=later: mailbox only, no console started"}
        info["branch"] = "console_start"
        info["why"] = "not running and not open in the desktop app: console started / resumed"
        if est > BIG_CTX:
            info["warning"] = "target context is large (~%dk tokens): waking it is costly, consider /compact" % (est // 1000)
    else:
        info["wake"] = "running"
        info["branch"] = "console_running"
        info["why"] = "a console already hosts the session: delivered"
    fn = CONSOLE.send if CONSOLE.is_locked(to) else CONSOLE.send_direct       # send_direct starts / resumes on the console; 409 for a busy app process
    code, obj = _console_call(fn, to, header, text, True)
    return code, {**obj, **info, "route": "console"}


def new_session_request(cwd, prompt, title, no_instructions=False):
    """Ask the relay to create a chip in the app (spawn_task); the user clicks it and the session appears. Nothing is started here."""
    cwd = str(cwd or "").strip()
    prompt = str(prompt or "").strip()
    title = " ".join(str(title or "").split())[:60] or "New session"
    if not prompt or len(prompt) > 8000:
        return 400, {"error": "prompt must be 1..8000 characters"}
    if not re.fullmatch(r"(?:[A-Za-z]:[\\/]|/).*", cwd) or ".." in cwd.replace("\\", "/").split("/") or not Path(cwd).is_dir():
        return 400, {"error": "folder must be an existing absolute path "}
    if not isinstance(no_instructions, bool):
        return 400, {"error": "no_instructions must be true or false"}
    if no_instructions and ACCOUNTS.relay_enabled():
        return 409, {"error": "the relay is on: the session would be created by the Claude app, which cannot be started without instructions. "
                              "Turn the relay off in Settings, or create the session without this box."}
    if not ACCOUNTS.relay_enabled():
        # no relay: the session is started right here, on the console (history file ~/.claude/projects/..., id cli_<uuid>)
        code, obj = CONSOLE.new_session(cwd, CONSOLE_HINT + "\n" + HEADER + "\n" + prompt, **({"no_instructions": True} if no_instructions else {}))
        return code, ({**obj, "title": title, "route": "console", "no_instructions": no_instructions} if code == 200 else obj)
    mid = "new-%d-%s" % (int(time.time()), uuid.uuid4().hex[:6])
    write_json(INBOX / (mid + ".json"), {"id": mid, "kind": "new_session", "cwd": cwd, "title": title, "text": prompt, "ts": time.time()})
    return 200, {"ok": True, "id": mid, "created_after": int(time.time())}


def new_session_status(mid):
    if not re.fullmatch(r"new-\d+-[0-9a-f]{6}", mid or ""):
        return 400, {"error": "bad id"}
    st = read_json(OUTBOX / (mid + ".status.json"), None)
    waiting = (INBOX / (mid + ".json")).exists()
    return 200, {"id": mid, "state": "queued" if waiting else ("chip" if st else "unknown"), "delivery": (st or {}).get("delivery")}


# ------------------------------------------------------------------ create_session requests (interface MCP) - created only after the user approves
SPAWN_MAX_PENDING = 10


def _spawn_load():
    """Pending requests never expire: they wait until Create / Decline. Answered ones are dropped after 7 days."""
    d = read_json(SPAWN_FILE, {})
    now = time.time()
    old = [k for k, r in d.items() if r.get("status") != "pending" and now - r.get("done_ts", r.get("ts", 0)) > 7 * 86400]
    for k in old:
        d.pop(k)
    if old:
        write_json(SPAWN_FILE, d)
    return d


# Auto-approve switch: "New sessions: Auto-approve / Manual". Offered on the page unless the config forbids it (BRIDGE_SPAWN_AUTO_ALLOWED=0,
# [bridge] spawn_auto_allowed = false); the mode starts as manual and is switched on the page. Server-side cap: at most
# SPAWN_AUTO_MAX_PER_HOUR automatic approvals per rolling SPAWN_AUTO_WINDOW_S; further requests stay pending (manual) with a note on the card.
# Basis of 5 per hour: a deliberately small, adjustable constant - every automatic session costs memory and tokens; the bridge also refuses
# new consoles when free memory is low (host_client.memory_guard).
SPAWN_AUTO_ALLOWED = _env_on("BRIDGE_SPAWN_AUTO_ALLOWED", True)
SPAWN_AUTO_MAX_PER_HOUR = 5
SPAWN_AUTO_WINDOW_S = 3600
SPAWN_MODES = ("manual", "auto")
_spawn_clock = time.time                       # injectable in tests (rolling window)


def _spawn_mode_read():
    d = read_json(SPAWN_MODE_FILE, {})
    if not isinstance(d, dict):
        d = {}
    ts = [t for t in (d.get("auto_ts") or []) if isinstance(t, (int, float))]
    mode = d.get("mode") if d.get("mode") in SPAWN_MODES else "manual"
    if not SPAWN_AUTO_ALLOWED:
        mode = "manual"                        # a stale "auto" in the state file never counts when the config does not allow it
    return {"mode": mode, "auto_ts": ts}


def spawn_mode_get():
    """-> (200, {mode, auto_allowed, cap, window_s, auto_used, auto_left}); caller does NOT hold _lock."""
    with _lock:
        st = _spawn_mode_read()
    used = sum(1 for t in st["auto_ts"] if _spawn_clock() - t < SPAWN_AUTO_WINDOW_S)
    return 200, {"mode": st["mode"], "auto_allowed": SPAWN_AUTO_ALLOWED, "cap": SPAWN_AUTO_MAX_PER_HOUR, "window_s": SPAWN_AUTO_WINDOW_S,
                 "auto_used": used, "auto_left": max(0, SPAWN_AUTO_MAX_PER_HOUR - used)}


def spawn_mode_set(mode):
    if mode not in SPAWN_MODES:
        return 400, {"error": "mode must be manual or auto"}
    if mode == "auto" and not SPAWN_AUTO_ALLOWED:
        return 403, {"error": "auto-approve of new sessions is disabled in the config ([bridge] spawn_auto_allowed)"}
    with _lock:
        st = _spawn_mode_read()
        if st["mode"] != mode:
            st["mode"] = mode
            write_json(SPAWN_MODE_FILE, st)
            blog.info("create_session requests: mode switched to %s (not retroactive: requests already waiting stay waiting)", mode)
    return spawn_mode_get()


def _spawn_note(rid, note):
    with _lock:
        d = _spawn_load()
        if rid in d and d[rid].get("status") == "pending":
            d[rid]["auto_note"] = note
            write_json(SPAWN_FILE, d)


def _spawn_auto_approve(rid):
    """Auto mode: approve request `rid` through the SAME path as the card's Allow (spawn_decide), mkdir=False (the card makes a missing folder only
    on an explicit click, so auto mode never creates folders). -> (code, obj) of the creation, or None when the request stays pending (the reason
    is stored on it)."""
    now = _spawn_clock()
    with _lock:
        st = _spawn_mode_read()
        if st["mode"] != "auto":
            return None
        st["auto_ts"] = [t for t in st["auto_ts"] if now - t < SPAWN_AUTO_WINDOW_S]
        if len(st["auto_ts"]) >= SPAWN_AUTO_MAX_PER_HOUR:
            note = "auto-approve limit reached (%d per hour): waiting for you" % SPAWN_AUTO_MAX_PER_HOUR
            blog.warn("create_session %s stays pending: %s", rid, note)
        else:
            note = None
            st["auto_ts"].append(now)              # the slot is taken before the creation (two requests at once must not both pass the cap)
        write_json(SPAWN_MODE_FILE, st)
    if note:
        _spawn_note(rid, note)
        return None
    try:
        code, obj = spawn_decide(rid, "create", False, auto=True)
    except Exception as e:
        code, obj = 500, {"error": "%s: %s" % (type(e).__name__, e)}
    if code == 200 and obj.get("status") == "created":
        blog.info("create_session %s approved automatically: session %s", rid, obj.get("session_id"))
        return code, obj
    with _lock:                                    # not created: give the slot back, the request waits for the owner with the reason
        st = _spawn_mode_read()
        if now in st["auto_ts"]:
            st["auto_ts"].remove(now)
            write_json(SPAWN_MODE_FILE, st)
    if not obj.get("host_unconfirmed"):            # spawn_decide stored the "may still start" note itself
        _spawn_note(rid, "auto-approve failed: %s" % (obj.get("error") or code))
    blog.warn("create_session %s: auto-approve failed (%s), stays pending", rid, obj.get("error") or code)
    return None


def _notify_caller(req, text):
    caller = req.get("caller")
    try:
        if CONSOLE.is_locked(caller):
            _console_call(CONSOLE.send, caller, "PilothouseAI:", text, True)
        else:
            mailbox_add(caller, "PilothouseAI", "bridge", text)
    except Exception:
        pass


def spawn_create(data):
    caller = str(data.get("caller") or "")
    sess = all_sessions()
    if not valid_local_id(caller) or caller not in sess:
        return 400, {"error": "unknown caller"}
    cwd = str(data.get("cwd") or "").strip()
    prompt = str(data.get("prompt") or "").strip()
    title = " ".join(str(data.get("title") or "").split())[:60] or "New session"
    model, effort = str(data.get("model") or "").strip() or None, str(data.get("effort") or "").strip() or None
    group = " ".join(str(data.get("group") or "").split())[:60]
    if not prompt or len(prompt) > 8000:
        return 400, {"error": "prompt must be 1..8000 characters"}
    if not re.fullmatch(r"(?:[A-Za-z]:[\\/]|/).*", cwd) or ".." in cwd.replace("\\", "/").split("/"):
        return 400, {"error": "cwd must be an absolute path "}
    if model and not MODEL_RE.fullmatch(model):
        return 400, {"error": "bad model id"}
    if effort and effort not in EFFORTS:
        return 400, {"error": "effort must be one of " + ", ".join(EFFORTS)}
    sv = data.get("successor")
    if isinstance(sv, bool):
        successor = sv
    elif isinstance(sv, str) and sv.strip().lower() in ("true", "1", "yes", "false", "0", "no"):
        successor = sv.strip().lower() in ("true", "1", "yes")
    else:                                          # mandatory mark: every NEW request says whether the child is the caller's successor; stored old requests are not checked
        return 400, {"error": "successor=true|false is required: true = the new session is YOUR successor (gets your effort); false = a child/executor/helper/analyst (default effort)"}
    account, inherited, why = child_account(caller, data.get("account"))
    if why:
        return 409, {"error": why}
    effort_inherited = False
    if not effort and successor:                   # a SUCCESSOR with no explicit effort takes the parent's own; unknown -> the profile default
        pe = str(sess[caller].get("effort") or "").strip()
        if pe in EFFORTS:
            effort, effort_inherited = pe, True
    with _lock:
        d = _spawn_load()
        if sum(1 for r in d.values() if r.get("status") == "pending" and r.get("caller") == caller) >= SPAWN_MAX_PENDING:
            return 429, {"error": "too many pending requests from this session (%d)" % SPAWN_MAX_PENDING}
        rid = "sp-%d-%s" % (int(time.time()), uuid.uuid4().hex[:6])
        d[rid] = {"id": rid, "caller": caller, "caller_title": sess[caller].get("title") or caller, "title": title, "cwd": cwd, "prompt": prompt,
                  "model": model, "effort": effort, "effort_inherited": effort_inherited, "successor": successor, "group": group, "ts": time.time(), "status": "pending",
                  "account": account, "account_inherited": inherited}
        write_json(SPAWN_FILE, d)
    acc_info = {"account": account or ACCOUNTS.active_name(), "pinned": bool(account), "inherited": inherited, "paid": bool(account) and ACCOUNTS.is_api(account),
                "parent": sess[caller].get("title") or caller, "effort": effort, "effort_inherited": effort_inherited, "successor": successor}
    res = None if acc_info["paid"] else _spawn_auto_approve(rid)      # auto mode: same code as the card's Allow; a PAID child always waits for the owner
    if res:
        return 200, {"ok": True, "id": rid, "state": "created", "auto": True, "session_id": res[1].get("session_id"), **acc_info}
    return 200, {"ok": True, "id": rid, "state": "pending", **acc_info}


def spawn_list():
    with _lock:
        d = _spawn_load()
    names = ACCOUNTS.names()
    out = [dict(r, cwd_exists=Path(r["cwd"]).is_dir(), account_paid=bool(r.get("account")) and r["account"] in names and ACCOUNTS.is_api(r["account"]))
           for r in d.values() if r.get("status") == "pending"]
    out.sort(key=lambda r: r["ts"])
    now = time.time()
    auto = sorted(({"id": r["id"], "title": r.get("title"), "session_id": r.get("session_id"), "done_ts": r.get("done_ts")}
                   for r in d.values() if r.get("auto") and r.get("status") == "created" and now - r.get("done_ts", 0) < 600), key=lambda x: x["done_ts"] or 0)
    return 200, {"requests": out, "auto_created": auto, **spawn_mode_get()[1]}


def _meta_apply(sid, title, group_name, caller=None):
    """Title and group of the interface (claude_meta.json), same rules as the MCP tools rename_session / set_group.
    The group follows metafile.pick_group: by default the creator's group; a group name is honoured only when it is a group that exists and
    is not an empty stray (an old name of the creator's own group means the creator's group); a new group is made only when the creator has
    no group. Returns a note for the creator when the name was not used as given, else None."""
    f = CONSOLE.iface["meta_file"]
    note = None
    with metafile.locked(f):                   # the web page and the MCP tools change the same file: one writer at a time, never build on a failed read
        d = metafile.load(f, strict=True)
        m = dict(d["sessions"].get(sid) or {})
        if title:
            m["title"] = title
        cg = (d["sessions"].get(caller) or {}).get("group") if caller else None
        cands = list(app_groups()[0]) + [g for g in d["groups"] if g.get("id")]
        g, how = metafile.pick_group(d, cands, group_name, cg, warn=blog.warn)
        if how == "new":
            g = {"id": "m_" + uuid.uuid4().hex[:8], "name": " ".join(str(group_name).split())[:60]}
            d["groups"].append(g)
            blog.info("create_session: group %r is unknown and the creator has no group: new group %s made", group_name, g["id"])
        elif how in ("caller-stray", "caller-unknown"):
            cname = (d.get("group_titles") or {}).get(g["id"]) or g.get("name") or g["id"]
            why = "is empty (a stray duplicate)" if how == "caller-stray" else "not found"
            note = "group «%s» %s, put into «%s» (your group); to use another group call set_group" % (group_name, why, cname)
            blog.warn("create_session: group %r %s; session %s goes into the group %s of its creator %s instead of a new group or the stray",
                      group_name, why, sid, g["id"], caller)
        if g:
            m["group"], m["group_by"] = g["id"], "mcp"
            m.pop("group_app", None)
        if m:
            d["sessions"][sid] = m
        metafile.save(f, d)
    return note


SPAWN_CLAIM_S = 180                            # a "creating" claim older than this (the bridge died mid-way) can be taken again


def _spawn_answered(r):
    """Reply for a request that is already created / being created (caller holds _lock), else None. A second approve returns the same session."""
    if r and r.get("status") == "created" and r.get("session_id"):
        return 200, {"ok": True, "status": "created", "already_approved": True, "session_id": r["session_id"]}
    if r and r.get("status") == "creating" and time.time() - r.get("claim_ts", 0) < SPAWN_CLAIM_S:
        return 409, {"error": "already approved: the session is being created right now", "status": "creating", "already_approved": True}
    return None


def _spawn_unclaim(rid):
    with _lock:
        d = _spawn_load()
        if rid in d and d[rid].get("status") == "creating":
            d[rid]["status"] = "pending"
            write_json(SPAWN_FILE, d)


SPAWN_STRAY_HOLD_S = 60        # basis: a failed host that was not confirmed dead may still register; the hold gives it time before a new start
SPAWN_AUTO_RETRIES = 1         # auto mode: one re-approve after the hold (bounded retries, never a loop)


def _spawn_later(delay, fn, *a):
    """Run fn(*a) after `delay` seconds on a daemon timer (tests replace this)."""
    t = threading.Timer(delay, fn, a)
    t.daemon = True
    t.start()


def _spawn_after_fail(rid, obj, auto):
    """The start failed: in ONE locked step the request goes back to pending and gets the reason on its card. When the console host could not
    be confirmed dead, a new start is refused for SPAWN_STRAY_HOLD_S (a later approve adopts the host first, see spawn_decide); in auto mode
    one re-approve is scheduled after the hold and the caller is told."""
    reason = obj.get("error") or "start failed"
    unconfirmed = bool(obj.get("host_unconfirmed"))
    retry = False
    with _lock:
        d = _spawn_load()
        cur = d.get(rid)
        if cur and cur.get("status") in ("creating", "pending"):
            cur["status"] = "pending"
            cur.pop("claim_pid", None)
            if unconfirmed:
                cur["hold_until"] = time.time() + SPAWN_STRAY_HOLD_S
                cur["auto_note"] = "start failed and its console host may still start - wait 1 min before Allow (%s)" % reason
                if auto and cur.get("auto_retries", 0) < SPAWN_AUTO_RETRIES:
                    cur["auto_retries"] = cur.get("auto_retries", 0) + 1
                    retry = True
            elif auto:
                cur["auto_note"] = "auto-approve failed: %s" % reason
            write_json(SPAWN_FILE, d)
    blog.warn("create_session %s (%s): the session could not be started, the request is pending again%s: %s", rid, "auto" if auto else "manual",
              (" (host not confirmed dead: Allow held %d s%s)" % (SPAWN_STRAY_HOLD_S, ", automatic re-approve after it" if retry else "")) if unconfirmed else "",
              reason)
    if retry and cur:
        _notify_caller(cur, "Your create_session request «%s» did not start yet (%s). It is tried once more automatically in about %d s."
                       % (cur.get("title"), reason, SPAWN_STRAY_HOLD_S))
        _spawn_later(SPAWN_STRAY_HOLD_S + 1, _spawn_auto_retry, rid)


def _spawn_auto_retry(rid):
    """Timer after the hold of an auto request: adopt-or-start through the normal auto path (cap, mode, notes); nothing when it was answered."""
    with _lock:
        r = _spawn_load().get(rid)
    if not r or r.get("status") != "pending" or r.get("hold_until", 0) > time.time():
        return
    try:
        _spawn_auto_approve(rid)
    except Exception as e:
        blog.warn("create_session %s: automatic re-approve failed: %s: %s", rid, type(e).__name__, e)


def _spawn_text(r):
    return (CONSOLE_HINT + "\n" + HEADER + "\nThis session was created by the session «%s» (%s) with your approval. Its request:\n%s"
            % (r["caller_title"], r["caller"], r["prompt"]))


def _spawn_adopt_earlier(rid, r, text):
    """A console host of an earlier start of this request (its cli ids are stored on the request before every launch) that is registered or
    already attached is adopted: no second session. -> (200, obj) or None."""
    for cli in reversed(r.get("cli_ids") or []):
        res = CONSOLE.adopt_registered(cli, text)
        if res:
            blog.warn("create_session %s: the console host of an earlier start (%s) is running: adopted, no second start", rid, cli)
            return res
    return None


def _spawn_finish(rid, r, sid, auto):
    """The session exists: title/group, the 'spawned by' record, request -> created, notice to the caller."""
    acc = r.get("account") or ""
    if acc:
        blog.info("session %s (created by %s) starts on account %s%s%s", sid, r["caller"], acc, " (inherited)" if r.get("account_inherited") else " (chosen in create_session)",
                  " [PAID API credits]" if ACCOUNTS.is_api(acc) else "")
    gnote = None
    try:
        gnote = _meta_apply(sid, r["title"], r.get("group"), caller=r.get("caller"))
    except Exception as e:
        blog.warn("create_session %s: title/group of session %s not stored: %s: %s", rid, sid, type(e).__name__, e)
    with _lock:                                # read-modify-write: spawn_resume_orphans may finish another request in its own thread
        sp = read_json(SPAWNED_FILE, {})
        sp[sid] = {"from": r["caller"], "from_title": r["caller_title"], "ts": int(time.time())}
        write_json(SPAWNED_FILE, sp)
    _invalidate_sessions()
    with _lock:
        d = _spawn_load()
        if rid in d:
            d[rid].update(status="created", done_ts=time.time(), session_id=sid, auto=bool(auto))
            for k in ("auto_note", "claim_pid", "hold_until"):
                d[rid].pop(k, None)
            write_json(SPAWN_FILE, d)
    on = (" on account «%s»%s" % (acc, " (API credits, paid)" if ACCOUNTS.is_api(acc) else "") + (" (inherited from %s)" % r["caller_title"] if r.get("account_inherited") else "")) if acc else ""
    eff = (", effort %s%s" % (r["effort"], " (inherited from %s)" % r["caller_title"] if r.get("effort_inherited") else "")) if r.get("effort") else ""
    if r.get("successor"):
        eff += ", as your successor"
    _notify_caller(r, "Session «%s» (%s) was created as you asked (folder %s)%s%s%s%s. Write to it with send_message."
                   % (r["title"], sid, r["cwd"], on, " (approved automatically)" if auto else "", eff, ("; " + gnote) if gnote else ""))
    return 200, {"ok": True, "status": "created", "session_id": sid}


def spawn_resume_orphans():
    """Bridge start: requests left "creating" by an EARLIER bridge process (it was restarted while a console host started) whose host is
    registered or attached now are finished here (first message, group, notice) instead of being started a second time later."""
    with _lock:
        rs = [dict(r) for r in _spawn_load().values() if r.get("status") == "creating" and r.get("claim_pid") not in (None, os.getpid()) and r.get("cli_ids")]
    n = 0
    for r in rs:
        try:
            res = _spawn_adopt_earlier(r["id"], r, _spawn_text(r))
        except Exception as e:
            blog.warn("create_session %s: resume after a bridge restart failed: %s: %s", r["id"], type(e).__name__, e)
            continue
        if res:
            _spawn_finish(r["id"], r, res[1]["session_id"], r.get("auto"))
            n += 1
    return n


def spawn_decide(rid, action, mkdir=False, auto=False):
    """Allow / Decline of a create_session request. Idempotent: a second approve (another tab, a double click) returns the same session."""
    if action not in ("create", "decline"):
        return 400, {"error": "action must be create or decline"}
    with _lock:
        d = _spawn_load()
        r = d.get(rid)
        done = _spawn_answered(r)
        if done:
            return done
        if not r or r.get("status") not in ("pending", "creating"):
            return 404, {"error": "no such pending request (already answered)"}
        if action == "create" and r.get("hold_until", 0) > time.time():
            return 409, {"error": "the last start failed and its console host may still start: wait %d s before Allow"
                         % (r["hold_until"] - time.time() + 1), "hold": True}
        if action == "decline":
            if r.get("status") == "creating" and time.time() - r.get("claim_ts", 0) < SPAWN_CLAIM_S:
                return 409, {"error": "the session is being created right now", "status": "creating"}
            r["status"], r["done_ts"] = "declined", time.time()
            write_json(SPAWN_FILE, d)
    if action == "decline":
        _notify_caller(r, "The owner declined your create_session request «%s»." % r["title"])
        return 200, {"ok": True, "status": "declined"}
    cwd = r["cwd"]
    if not Path(cwd).is_dir():
        if not mkdir:
            return 409, {"error": "folder does not exist", "need_mkdir": True}
        try:
            Path(cwd).mkdir(parents=True, exist_ok=True)
        except OSError as e:
            return 400, {"error": "could not create the folder: %s" % e}
    text = _spawn_text(r)
    with _lock:                                # claim the request: a second approve (another tab / device / a double click) must not create a second session
        d = _spawn_load()
        cur = d.get(rid)
        done = _spawn_answered(cur)
        if done:
            return done
        if not cur or cur.get("status") not in ("pending", "creating"):
            return 404, {"error": "no such pending request (already answered)"}
        if cur.get("hold_until", 0) > time.time():     # a start that failed between the two locked steps set a hold: honour it
            return 409, {"error": "the last start failed and its console host may still start: wait %d s before Allow"
                         % (cur["hold_until"] - time.time() + 1), "hold": True}
        earlier = dict(cur)                    # cli ids of earlier starts: adopted first
        cli = str(uuid.uuid4())                # stored BEFORE the launch: a bridge restart mid-launch finds the host by this id (spawn_resume_orphans)
        cur["status"], cur["claim_ts"], cur["claim_pid"] = "creating", time.time(), os.getpid()
        cur["cli_ids"] = (cur.get("cli_ids") or []) + [cli]
        write_json(SPAWN_FILE, d)
    try:
        res = _spawn_adopt_earlier(rid, earlier, text)
        acc = r.get("account") or ""
        why = None if res else _account_ready(acc)
        code, obj = res or ((409, {"error": "the account of this request is unusable: " + why}) if why
                            else CONSOLE.new_session(cwd, text, r.get("model"), r.get("effort"), cli_id=cli, account=acc or None))
    except BaseException:
        _spawn_unclaim(rid)
        raise
    if code != 200:
        _spawn_after_fail(rid, obj, auto)      # back to pending in the same locked step as the note / hold
        return code, obj
    return _spawn_finish(rid, r, obj["session_id"], auto)


MODEL_PATTERN = r"(?:claude-[a-z0-9.\-]{3,40}|fable|opus|sonnet|haiku)(?:\[1m\])?"      # the SAME text as web/claude_bridge.py MODEL_PATTERN (test_models_config checks it)
MODEL_RE = re.compile(MODEL_PATTERN)
EFFORTS = ("low", "medium", "high", "xhigh", "max")


UUID_RE = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")


def _before_end(path, user_uuid):
    """Record the conversation is resumed at to land just BEFORE the user message `user_uuid`: its nearest ancestor that is a valid end
    (a user / assistant record, not a sidechain, not an unanswered tool call). None when the message is the first of the session."""
    P = rewind.parse(path)
    recs = P["recs"]
    if user_uuid not in recs:
        return None
    cur = recs[user_uuid][0]
    seen = set()
    while cur and cur in recs and cur not in seen:
        seen.add(cur)
        if recs[cur][1] in ("user", "assistant") and not recs[cur][2]:
            try:
                _l, end = _chain_lines(path, cur)
            except OSError:
                end = None
            if end:
                return end
        cur = recs[cur][0]
    return None


def _rewind_files_plan(sess, uuid_, mode):
    """-> (available, reason, items, P, fh_dirs): what a file rewind to this point would change (nothing is changed)."""
    path = history_path(sess["cli_id"])
    if not path:
        return False, "the session has no history file", [], None, []
    try:
        P = rewind.parse(path)
    except OSError as e:
        return False, "could not read the history: %s" % e, [], None, []
    if not P["snaps"]:
        return False, "this session has no file checkpoints (it was not run with checkpointing; new console processes record them)", [], P, []
    mid = rewind.checkpoint_for(P, uuid_, mode)
    if not mid:
        return False, ("no checkpoint at this message" if mode == "before" else "nothing was asked after this message: files are as they were"), [], P, []
    fh = rewind.history_dirs(sess["cli_id"], USER_HOME, os.environ.get("CLAUDE_ACC_ROOT"), CLAUDE_DIR)
    items = rewind.plan(P, mid, fh)
    return True, "", items or [], P, fh


def _rw_log(items, limit=40):
    """Compact list of file actions for the log: 'restore /a.md; delete /b.md ... (+3)'."""
    out = ["%s%s %s" % (i["action"], " (changed outside)" if i.get("external") else "", i["path"]) for i in items[:limit]]
    return "; ".join(out) + (" ... (+%d)" % (len(items) - limit) if len(items) > limit else "") if out else "none"


def _rollback_end(path, uuid_, mode):
    """Record the conversation is resumed at: mode "before" = just before the user message uuid_, "after" = just after the message uuid_."""
    try:
        if mode == "before":
            return _before_end(path, uuid_) if path else None
        return _chain_lines(path, uuid_)[1] if path else None
    except OSError:
        return None


def _rollback_404(mode):
    return 404, {"error": "there is nothing before the first message (start a new session instead)" if mode == "before" else "that message is not in the session history"}


def rollback_plan(local_id, uuid_, mode):
    """POST /console/rollback_plan: what the rewind would do, nothing is changed. mode "before" = to just before the user message uuid_ (its text goes
    back into the composer), "after" = to just after the message uuid_ (assistant message). Files the session did not change after that point
    are listed as `foreign`: they are never restored."""
    if not UUID_RE.fullmatch(uuid_ or ""):
        return 400, {"error": "bad message id"}
    sess = all_sessions().get(local_id)
    if not sess or not sess.get("cli_id"):
        return 404, {"error": "unknown session"}
    path = history_path(sess["cli_id"])
    if not path:
        return 404, {"error": "the session has no history file"}
    mode = "before" if mode == "before" else "after"
    end = _rollback_end(path, uuid_, mode)
    if not end:
        return _rollback_404(mode)
    avail, why, items, _P, _fh = _rewind_files_plan(sess, uuid_, mode)
    own = [i for i in items if not i.get("foreign")] if avail else []
    foreign = [i for i in items if i.get("foreign") and i["action"] != "unavailable"] if avail else []
    blog.info("rollback_plan %s %s %s: own %s; foreign (never restored) %s", local_id, mode, uuid_[:8], _rw_log(own), _rw_log(foreign))
    return 200, {"ok": True, "mode": mode, "end": end, "busy": CONSOLE.live_work(local_id),
                 "files": {"available": avail, "reason": why, "items": rewind.public(own),
                           "foreign": rewind.public(foreign),
                           "external": [i["path"] for i in own if i["external"]],
                           "note": "Only files this session edited after this point are restored. Files changed by Bash commands or by other "
                                   "programs, and files edited before checkpoints started, are not tracked and stay as they are."}}


def rollback(local_id, uuid_, text, mode="after", files=False, force=False):
    """POST /console/rollback: the conversation continues from the chosen point with `text`; files=True also restores the files THIS session
    edited after that point (never a file it did not edit: those are dropped from the plan and rewind.apply refuses them as well)."""
    if not UUID_RE.fullmatch(uuid_ or ""):
        return 400, {"error": "bad message id"}
    text = (text or "").strip()
    if not text or len(text) > MAX_TEXT:
        return 400, {"error": "text must be 1..%d characters" % MAX_TEXT}
    sess = all_sessions().get(local_id)
    if not sess:
        return 404, {"error": "unknown session"}
    path = history_path(sess["cli_id"])
    mode = "before" if mode == "before" else "after"
    end = _rollback_end(path, uuid_, mode)
    if not end:
        return _rollback_404(mode)
    items, restored = [], None
    why_busy = CONSOLE.live_work(local_id)
    if why_busy:
        return 409, {"error": "the session is busy (%s): wait or stop it first" % "; ".join(why_busy), "busy": why_busy}
    if files:
        avail, why, items, _P, _fh = _rewind_files_plan(sess, uuid_, mode)
        if not avail:
            return 409, {"error": "files cannot be rewound: " + why}
        skipped = [i for i in items if i.get("foreign") is not False]
        items = [i for i in items if i["action"] != "unavailable" and i.get("foreign") is False]
        blog.info("rollback %s %s %s: files=%s force=%s; to apply: %s; left alone (not edited by this session): %s", local_id, mode,
                  uuid_[:8], files, force, _rw_log(items), _rw_log(skipped))
        ext = [i["path"] for i in items if i["external"]]
        if ext and not force:
            return 409, {"error": "%d file(s) changed outside Claude since its last edit: %s" % (len(ext), "; ".join(ext[:5])), "conflicts": ext, "can_force": True}
    backup = None
    try:                                                     # the abandoned branch stays in the file; a full copy is kept as well
        ROLLBACK_DIR.mkdir(parents=True, exist_ok=True)
        backup = ROLLBACK_DIR / ("%s.%s.jsonl" % (sess["cli_id"], time.strftime("%Y%m%d-%H%M%S")))
        shutil.copy2(path, backup)
        rewind.prune(ROLLBACK_DIR, sess["cli_id"] + ".", rewind.KEEP_TRANSCRIPT_COPIES, dirs=False)
    except OSError:
        backup = None
    if items:
        try:
            restored = rewind.apply(items, STATE, sess["cli_id"][:8])
        except (OSError, ValueError) as e:
            if backup:
                try:
                    backup.unlink()
                except OSError:
                    pass
            return 500, {"error": "could not restore the files (nothing was changed): %s" % e}
        rewind.prune(STATE / "rewind_backups", sess["cli_id"][:8] + "-", rewind.KEEP_FILE_BACKUPS, dirs=True)
        blog.info("rewind %s: %d file(s) restored for %s %s, backup %s", local_id, restored["done"], mode, uuid_[:8], restored["dir"])
    # The marker is written BEFORE the restart as "pending" (the restart can fail after the 200 answer); CONSOLE reports back through
    # _on_rollback_result: ok -> the marker is confirmed, failed -> it is removed. A non-200 answer removes it here.
    mark = {"uuid": uuid_, "ts": int(time.time()), "backup": str(backup) if backup else None, "mode": mode,
            "files": restored["dir"] if restored else None, "pending": True}
    with _lock:
        d = read_json(ROLLBACKS_FILE, {})
        d.setdefault(local_id, []).append(mark)
        write_json(ROLLBACKS_FILE, d)
    code, obj = CONSOLE.rollback(local_id, end, HEADER + "\n" + text)
    if code == 200:
        obj = {**obj, "backup": str(backup) if backup else None, "files_restored": restored["done"] if restored else 0,
               "files_backup": restored["dir"] if restored else None, "files_stamp": restored["stamp"] if restored else None}
    else:
        _rollback_mark_done(local_id, mark["ts"], False)
        if backup:
            try:
                backup.unlink()
            except OSError:
                pass
        if restored:                                          # the conversation could not be rolled back: put the files back as they were
            try:
                rewind.undo_dir(restored["dir"])
                obj = {**obj, "files_undone": True}
            except OSError as e:
                obj = {**obj, "files_undo_failed": str(e), "files_backup": restored["dir"]}
    return code, obj


def _rollback_mark_done(local_id, ts, ok):
    """ok: the 'pending' flag of the rollback marker is cleared; not ok: the marker is removed (the rollback did not happen).
    ts None = every pending marker of the session."""
    with _lock:
        d = read_json(ROLLBACKS_FILE, {})
        lst = d.get(local_id) or []
        for m in list(lst):
            if m.get("pending") and (ts is None or m.get("ts") == ts):
                if ok:
                    m.pop("pending", None)
                else:
                    lst.remove(m)
        if lst:
            d[local_id] = lst
        else:
            d.pop(local_id, None)
        write_json(ROLLBACKS_FILE, d)


def _on_rollback_result(local_id, ok, reason=""):
    blog.info("rollback of %s: %s%s", local_id, "the edited message was sent to the new console" if ok else "FAILED, marker removed", "" if ok else " (" + reason + ")")
    _rollback_mark_done(local_id, None, ok)


def rewind_undo(local_id, stamp):
    """POST /console/rewind_undo: puts back the files a rewind replaced (the backup folder named by files_stamp of the rollback answer)."""
    sess = all_sessions().get(local_id)
    if not sess or not sess.get("cli_id"):
        return 404, {"error": "unknown session"}
    if not re.fullmatch(r"[0-9]{8}-[0-9]{6}-[0-9]{3}", stamp or ""):
        return 400, {"error": "bad stamp"}
    d = rewind.find_backup(STATE, sess["cli_id"][:8], stamp)
    if not d:
        return 404, {"error": "no such backup"}
    why_busy = CONSOLE.live_work(local_id)
    if why_busy:
        return 409, {"error": "the session is busy (%s): wait or stop it first" % "; ".join(why_busy), "busy": why_busy}
    try:
        changed = rewind.undo_conflicts(d)
    except (OSError, ValueError) as e:
        return 500, {"error": "could not read the backup: %s" % e}
    if changed:
        return 409, {"error": "%d file(s) changed after the rewind (newer work would be lost): %s" % (len(changed), "; ".join(changed[:5])), "conflicts": changed}
    try:
        n = rewind.undo_dir(d)
    except OSError as e:
        return 500, {"error": "could not put the files back: %s" % e}
    return 200, {"ok": True, "restored": n}


def _chain_lines(path, uuid_):
    """Raw lines of the history file that belong to the conversation up to the record `uuid_` (that record and its ancestors through
    parentUuid), plus the uuid actually used as the end (a record that only asks for a tool is not a valid end: the conversation ends
    at the nearest earlier record that is not an unanswered tool call). (None, None) when the record is not in the file."""
    recs, order = {}, []
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.rstrip("\r\n")
            if not line.startswith("{"):
                continue
            try:
                o = json.loads(line)
            except Exception:
                continue
            u = o.get("uuid")
            if u:
                recs[u] = (o.get("parentUuid") or o.get("logicalParentUuid"), o)
            order.append((u, o.get("type"), o.get("messageId"), line))
    if uuid_ not in recs or recs[uuid_][1].get("type") not in ("user", "assistant") or recs[uuid_][1].get("isSidechain"):
        return None, None

    def tool_call(o):
        c = (o.get("message") or {}).get("content")
        return o.get("type") == "assistant" and isinstance(c, list) and any(isinstance(b, dict) and b.get("type") == "tool_use" for b in c)
    end = uuid_
    while end in recs and tool_call(recs[end][1]) and recs[end][0]:
        end = recs[end][0]
    chain, cur = set(), end
    while cur and cur in recs and cur not in chain:
        chain.add(cur)
        cur = recs[cur][0]
    keep = [line for (u, t, mid, line) in order if (u in chain) or (t == "file-history-snapshot" and mid in chain)]
    return keep, end


def fork_session(local_id, uuid_, title):
    """A REAL fork: a new Claude Code session (new id, same project folder) whose history file holds the original conversation up to and
    including the chosen message and nothing after it - the same records `claude --resume --fork-session --resume-session-at` copies (same
    uuids, parent links kept, only sessionId rewritten). It is written directly because the CLI creates its fork file only when a first
    message is sent. Claude Code then resumes it with the full context (verified: the fork knows nothing said after the chosen message)."""
    if not valid_local_id(local_id):
        return 400, {"error": "bad session id"}
    if not UUID_RE.fullmatch(uuid_ or ""):
        return 400, {"error": "bad message id"}
    sess = all_sessions().get(local_id)
    if not sess or not sess.get("cli_id"):
        return 404, {"error": "unknown session"}
    path = history_path(sess["cli_id"])
    if not path:
        return 404, {"error": "the session has no history file"}
    title = " ".join(str(title or "").split())[:120] or ((sess.get("title") or "session") + " (fork)")
    try:
        lines, end = _chain_lines(path, uuid_)
    except OSError as e:
        return 500, {"error": "could not read the history: %s" % e}
    if not lines:
        return 404, {"error": "that message is not in the session history"}
    new_id = str(uuid.uuid4())
    out = []
    for line in lines:
        o = json.loads(line)
        if "sessionId" in o:
            o["sessionId"] = new_id
        out.append(json.dumps(o, ensure_ascii=False, separators=(",", ":")))
    out.append(json.dumps({"type": "custom-title", "customTitle": title, "sessionId": new_id}, ensure_ascii=False, separators=(",", ":")))
    dest = path.parent / (new_id + ".jsonl")
    atomicio.write_text(dest, "\n".join(out) + "\n")
    new_local = "cli_" + new_id
    with _lock:
        d = read_json(FORKS_FILE, {})
        d[new_local] = {"from": local_id, "at": end, "ts": int(time.time())}
        write_json(FORKS_FILE, d)
    account, _inh, _why = child_account(local_id)        # a fork of a session switched to an api profile stays on it
    if account:
        _store_override(new_local, None, None, account=account)
    _invalidate_sessions()
    return 200, {"ok": True, "session_id": new_local, "cli_id": new_id, "title": title, "records": len(lines), "ended_at": end, "cwd": sess.get("cwd"),
                 "account": account or ACCOUNTS.active_name(), "pinned": bool(account)}


def rollback_markers(local_id, items):
    """Thread items {role: 'marker'} showing where a rollback happened: right after the last item of the message rolled back to."""
    marks = read_json(ROLLBACKS_FILE, {}).get(local_id) or []
    if not marks:
        return items
    items = list(items)

    def base(i):
        return re.sub(r"-t\d+$", "", str(i.get("id") or ""))
    for m in marks:
        idx = max((n for n, it in enumerate(items) if base(it) == m.get("uuid")), default=None)
        if idx is None:
            continue
        items.insert(idx + 1, {"id": "rb-%s-%s" % (str(m.get("uuid"))[:8], m.get("ts")), "bridge": False, "source": "marker", "from_id": None, "from_name": None,
                               "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(m.get("ts") or 0)) + "Z", "role": "marker",
                               "text": "Rolled back to the message above. Everything after it was removed from the conversation (it stays in the history file as an abandoned branch)."
                                       + (" Copy of the full history: " + m["backup"] if m.get("backup") else "")})
        if m.get("pending"):
            items[idx + 1]["text"] = "Rollback pending: the session is restarting; this is confirmed when the edited message has reached it."
    return items


def _store_override(local_id, model, effort, perm=None, account=None, cwd=None, no_instructions=None):
    """account: None = unchanged, "" = the session follows the active account again, a name = this session's own account (pin)."""
    cli_id = _ov_cli_id(local_id, (all_sessions().get(local_id) or {}).get("cli_id"))
    with _lock:
        d = overrides_strict()                              # never build on a failed read: that would drop every other session's choices
        o = metafile.meta_get(d, local_id, cli_id)          # merge what is stored under the other ids of this session
        if no_instructions is not None:                     # absent = off
            if no_instructions:
                o["no_instructions"] = True
            else:
                o.pop("no_instructions", None)
        if perm:
            o["perm"] = perm
        if model:
            o["model"] = model
        if effort:
            o["effort"] = effort
        if cwd:
            o["cwd"] = cwd
        if account is not None:
            if account:
                o["account"] = account
            else:
                o.pop("account", None)
        metafile.meta_put(d, local_id, o, cli_id)           # written under the transcript uuid; the other forms are dropped
        write_json(OVERRIDES_FILE, d)
    _invalidate_sessions()


# ------------------------------------------------------------------ per-session account choice, the common switch, inheritance by child sessions
def _dup_refusal(acc):
    """Text refusing an explicit switch TO a profile signed in with the same e-mail as another profile, else None."""
    if not acc or ACCOUNTS.is_api(acc):
        return None
    other = ACCOUNTS.email_duplicates().get(acc)
    if not other:
        return None
    o = other[0]
    return ("Account \u00ab%s\u00bb is signed in with the same e-mail as \u00ab%s\u00bb: sessions on it would spend %s's limits. Sign %s in again with its own e-mail first."
            % (acc, o, o, acc))


def _account_ready(acc):
    """None when a session may run on `acc` ("" = the active account); else the reason it may not (profile gone / api profile not signed in)."""
    if not acc:
        return None
    if acc not in ACCOUNTS.names() or not accounts_mod.NAME_RE.fullmatch(acc):
        return "account %s does not exist (profiles: %s)" % (acc, ", ".join(ACCOUNTS.names()))
    if ACCOUNTS.is_api(acc) and not (ACCOUNTS.has_key(acc) or ACCOUNTS.auth_status(acc).get("loggedIn") is True):
        return "the API account %s is not signed in yet (Settings -> Accounts)" % acc
    return None


def child_account(parent, want=None):
    """Account for a session that `parent` creates (create_session, fork) -> (account, from_parent, error). account "" = follows the common (active)
    account (no pin). `want` ("active" = no pin, or an existing profile) is always honoured. No `want`: the child takes the parent's pin, i.e. the SAME
    account the parent works on; the inherited pin is the child's own choice (the common account switch does not move it). A paid (api) pin is
    inherited too (the parent's confirmation covers the child, no extra confirm) and logged; a child whose parent is not on a paid account never gets
    one by itself. A pin that points at a profile that no longer exists is not inherited (logged loudly); an unusable api pin is refused, not downgraded."""
    want = str(want or "").strip()
    if want:
        if want == "active":
            return "", False, None
        why = _account_ready(want) or _dup_refusal(want)
        return (None, False, why) if why else (want, False, None)
    pin = (override_lookup(session_overrides(), parent, (all_sessions().get(parent) or {}).get("cli_id")) or {}).get("account") or ""
    if pin and pin not in ACCOUNTS.names():
        blog.error("session %s is pinned to account %s, which no longer exists: its child starts on the active account", parent, pin)
        return "", False, None
    why = _account_ready(pin)
    if why:
        return None, False, "the parent's account is unusable: " + why
    if pin and ACCOUNTS.is_api(pin):
        blog.info("session %s is pinned to the paid api account %s: its child inherits it (the parent's confirmation covers the child)", parent, pin)
    return pin, bool(pin), None


def session_account(local_id, account, confirm=False):
    """POST /session_account {session_id, account, confirm}: the account THIS session uses from now on. account "" / "active" = follow the active
    account again. An api (paid) profile needs confirm=true, else 409 {needs_confirm, message}: the page asks "this session will spend API credits".
    Only a signed-in api profile (Console login or key file) is accepted. The choice is stored first (survives restarts); a running process is
    closed when idle or when its work has ended (never cut) and starts again under the new account with the next message."""
    if not valid_local_id(local_id):
        return 400, {"error": "bad session id"}
    account = str(account or "").strip()
    if account == "active":
        account = ""
    if account and (account not in ACCOUNTS.names() or not accounts_mod.NAME_RE.fullmatch(account)):
        return 404, {"error": "unknown account"}
    if not all_sessions().get(local_id):
        return 404, {"error": "unknown session"}
    why_dup = _dup_refusal(account)
    if why_dup:
        blog.warn("session %s: switch to account «%s» refused: %s", local_id, account, why_dup)
        return 409, {"error": why_dup, "duplicate_login": True, "dup_of": ACCOUNTS.email_duplicates().get(account, [])}
    paid = bool(account) and ACCOUNTS.is_api(account)
    if paid:
        if not (ACCOUNTS.has_key(account) or ACCOUNTS.auth_status(account).get("loggedIn") is True):
            return 409, {"error": "the API account %s is not signed in yet: sign it in first (Settings -> Accounts)" % account, "not_signed_in": True}
        if not confirm:
            return 409, {"needs_confirm": True, "account": account,
                         "message": "This session will spend API credits (account %s). Every message from now on is billed per token, not covered by the subscription." % account}
    _store_override(local_id, None, None, account=account)
    blog.info("session %s: account choice %s%s", local_id, account or "(follows the active account)", " [PAID API credits]" if paid else "")
    rs = CONSOLE.restart_running("now", {local_id})[1]
    return 200, {"ok": True, "account": account or ACCOUNTS.active_name(), "pinned": bool(account), "paid": paid,
                 "closed": rs.get("closed", 0), "scheduled": rs.get("scheduled", 0)}


def api_pinned_sessions():
    """Sessions whose own account choice is an existing kind=api profile: [{local_id, title, account}] (archived ones too)."""
    raw, names, out = session_overrides(), ACCOUNTS.names(), []
    for lid, s in all_sessions().items():
        acc = override_lookup(raw, lid, s.get("cli_id")).get("account")
        if acc and acc in names and ACCOUNTS.is_api(acc):
            out.append({"local_id": lid, "title": s.get("title") or lid, "account": acc})
    return out


def pins_summary():
    """{sub, api, dangling}: how many sessions carry their own account choice of each kind (archived ones too). The page says how many sessions
    keep their own account when the common account is switched."""
    raw, names = session_overrides(), ACCOUNTS.names()
    out = {"sub": 0, "api": 0, "dangling": 0}
    for lid, s in all_sessions().items():
        acc = override_lookup(raw, lid, s.get("cli_id")).get("account")
        if not acc:
            continue
        out["dangling" if acc not in names else "api" if ACCOUNTS.is_api(acc) else "sub"] += 1
    return out


def stale_for_page():
    titles = {lid: s.get("title") or lid for lid, s in all_sessions().items()}
    return [dict(st, title=titles.get(st["local_id"], st["local_id"])) for st in CONSOLE.stale_sessions()]


def _backup_overrides(tag):
    """Byte-identical dated copy of session_overrides.json next to it (session_overrides.json.bak-<tag>-YYYYMMDD-HHMMSS, -N if that name exists).
    -> path of the copy. Raises OSError when the copy cannot be made (the caller must not change anything then)."""
    base = "%s.bak-%s-%s" % (OVERRIDES_FILE.name, tag, time.strftime("%Y%m%d-%H%M%S"))
    dest, n = OVERRIDES_FILE.with_name(base), 1
    while dest.exists():
        n += 1
        dest = OVERRIDES_FILE.with_name("%s-%d" % (base, n))
    shutil.copyfile(OVERRIDES_FILE, dest)
    return dest


def clear_subscription_pins(who="?", new_active=""):
    """Removes the own account choice of EVERY session that points at an existing subscription profile (all id aliases, through metafile.meta_put), so
    that all of them follow the active account. API choices and choices that point at a profile that no longer exists are never touched.
    One pass: the session list is built once, then one lock, every record changed in memory, one atomic write, the session cache invalidated once.
    Before anything is changed a dated copy of the file is written next to it; if that copy fails nothing is cleared.
    -> {cleared, moved, kept_api, backup} or {error, cleared: 0, ...}. `moved` = how many of them were on another account than new_active."""
    names = ACCOUNTS.names()
    pairs = [(lid, _ov_cli_id(lid, s.get("cli_id"))) for lid, s in all_sessions().items()]
    backup, todo, kept_api = "", [], 0
    with _lock:
        d = session_overrides()
        for lid, cli in pairs:
            o = metafile.meta_get(d, lid, cli) or {}
            acc = o.get("account")
            if not acc or acc not in names:
                continue
            if ACCOUNTS.is_api(acc):
                kept_api += 1
            else:
                todo.append((lid, cli, o, acc))
        if todo:
            try:
                backup = str(_backup_overrides("moveall"))
            except OSError as e:
                blog.error("move all sessions to %s by %s: backup of %s failed (%s): NO choice cleared", new_active, who, OVERRIDES_FILE, e)
                return {"error": "could not back up %s (%s): no session was changed" % (OVERRIDES_FILE.name, e), "cleared": 0, "moved": 0, "kept_api": kept_api, "backup": ""}
            for lid, cli, o, _acc in todo:
                o.pop("account", None)
                metafile.meta_put(d, lid, o, cli)               # written under the transcript uuid; the other alias forms are dropped
            write_json(OVERRIDES_FILE, d)
    if todo:
        _invalidate_sessions()
    moved = sum(1 for t in todo if t[3] != new_active)          # a choice for the account that is active anyway moves nothing
    blog.info("move all sessions to %s by %s: %d own account choice(s) removed (%d were on another account), %d api choice(s) kept%s", new_active, who, len(todo),
              moved, kept_api, ", backup " + backup if backup else "")
    return {"cleared": len(todo), "moved": moved, "kept_api": kept_api, "backup": backup}


def _signed_out(name):
    """Why sessions must not be moved to this account: its login has ended (they would stop with an error at their next message).
    None = signed in, or the state could not be read (unknown is not a reason to refuse)."""
    if name not in ACCOUNTS.names():
        return None
    ls = ACCOUNTS.login_state(name)
    if not (ls and ls["out"]) and ACCOUNTS.auth_status(name, max_age=0).get("loggedIn") is not False:
        return None
    return "Account \u00ab%s\u00bb is not signed in (its login has ended), sessions there would stop with an error. Press Sign in on its row first. No session was moved." % name


def set_active_http(name, confirm=False, who="?", move_all=False):
    """POST /accounts/active {name, confirm, move_all}: the common account of every session without its own choice. The switch changes the account of ALL
    such sessions, so it needs confirm=true; without it 409 {needs_confirm, message, pins} and NOTHING is changed. An api profile is refused (409).
    move_all: the sessions that chose a subscription account of their own follow the common one too (API choices stay; backup of the choices first).
    -> 200 {ok, active, stale[, cleared, moved, backup]}: the sessions whose process still runs under another account (the page offers to restart them)."""
    name = str(name or "")
    if name not in ACCOUNTS.names():
        return 404, {"error": "unknown account"}
    if ACCOUNTS.is_api(name):
        return ACCOUNTS.set_active(name)
    why_dup = _dup_refusal(name)                                # a common account with another profile's login would silently spend that one
    if why_dup:
        blog.warn("common account: switch to \u00ab%s\u00bb refused: %s", name, why_dup)
        return 409, {"error": why_dup, "duplicate_login": True, "dup_of": ACCOUNTS.email_duplicates().get(name, [])}
    why_out = _signed_out(name)                                 # also without move_all: every session without its own account follows the common one
    if why_out:
        return 409, {"error": why_out, "signed_out": True}
    if not confirm:
        pins = pins_summary()
        if move_all:
            msg = "Switch ALL sessions to account %s? Every session uses it from its next start%s%s." % (
                name, (", also the %d session(s) that chose another subscription account" % pins["sub"]) if pins["sub"] else "",
                (" (%d session(s) on API credits keep theirs)" % pins["api"]) if pins["api"] else "")
        else:
            kept = pins["sub"] + pins["api"]
            msg = "Switch ALL sessions to account %s? Every session without its own account choice uses it from its next start%s." % (
                name, (" (%d session(s) keep their own choice)" % kept) if kept else "")
        return 409, {"needs_confirm": True, "account": name, "pins": pins, "message": msg}
    code, obj = ACCOUNTS.set_active(name)
    if code != 200:
        return code, obj
    blog.info("common account switched to %s by %s%s", name, who, " (move all)" if move_all else "")
    if move_all:
        res = clear_subscription_pins(who, obj.get("active", name))
        obj = {**obj, **{k: v for k, v in res.items() if k != "error"}}
        if res.get("error"):                                    # the backup failed: the common account IS switched, but no choice was cleared - say so loudly
            return 500, {**obj, "error": "The common account is now \u00ab%s\u00bb, but %s" % (name, res["error"]), "stale": stale_for_page()}
    return 200, {**obj, "stale": stale_for_page()}


def restart_running_http(mode, ids, return_api=False, confirm=False, who="?", move_all=False):
    """POST /accounts/restart_running {mode, ids, return_api, confirm, move_all}. return_api: ALSO returns every session switched to an api profile to the
    active account (clears its choice), then the same restart: idle consoles are closed now, live ones when their work ends (never cut). Such
    sessions exist -> without confirm=true 409 {needs_confirm, api_sessions} and NOTHING is changed.
    move_all (the "Move ALL sessions" button): EVERY session goes to the active account. All subscription choices are removed first (backup of the file,
    see clear_subscription_pins) -> also {moved, backup}; working consoles stay on a list that survives a bridge restart until they moved.
    A signed-out active account is refused (409) before anything is changed."""
    if mode not in ("now", "when_idle"):
        return 400, {"error": "mode must be now or when_idle"}
    if ids is not None:
        if not isinstance(ids, list) or not all(valid_local_id(i) for i in ids):
            return 400, {"error": "ids must be a list of session ids"}
        ids = set(ids)
    why_out = _signed_out(ACCOUNTS.active_name()) if move_all else None
    if why_out:
        return 409, {"error": why_out, "signed_out": True}
    pinned = api_pinned_sessions() if return_api else []
    if pinned and not confirm:
        return 409, {"needs_confirm": True, "api_sessions": pinned,
                     "message": "%d session(s) use API credits: %s. Return them to the active account and restart?" % (len(pinned), ", ".join(p["title"] for p in pinned))}
    moved = {}
    if move_all:
        res = clear_subscription_pins(who, ACCOUNTS.active_name())
        if res.get("error"):
            return 500, {"error": "Nothing was moved: %s" % res["error"]}
        moved = {"moved": res["moved"], "backup": res["backup"]}
    for pin in pinned:
        _store_override(pin["local_id"], None, None, account="")
    if pinned:
        blog.info("restart_running with return_api by %s: %d session(s) returned from API credits to the active account: %s", who, len(pinned),
                  "; ".join("%s (was %s)" % (x["local_id"], x["account"]) for x in pinned))
    if ids is not None:
        ids = ids | {x["local_id"] for x in pinned}
    if move_all:
        CONSOLE.remember_move()
    code, obj = CONSOLE.restart_running(mode, ids)
    return code, {**obj, **moved, **({"api_returned": pinned} if return_api else {})}


def session_settings(local_id, model, effort):
    """Change the model / effort of a session. On the console: applied to its live process at once. Otherwise the relay session does it
    with set_session_model / set_session_effort (a request file in the inbox; the app may ask the user to confirm)."""
    if not valid_local_id(local_id):
        return 400, {"error": "bad session id"}
    model = (model or "").strip() or None
    effort = (effort or "").strip() or None
    if not model and not effort:
        return 400, {"error": "model or effort is required"}
    if model and not MODEL_RE.fullmatch(model):
        return 400, {"error": "bad model id"}
    if effort and effort not in EFFORTS:
        return 400, {"error": "effort must be one of " + ", ".join(EFFORTS)}
    sess = all_sessions().get(local_id)
    if not sess:
        return 404, {"error": "unknown session"}
    if CONSOLE.is_locked(local_id):
        _store_override(local_id, model, effort)          # remembered for the next start too
        return CONSOLE.apply_settings(local_id, model, effort)
    if not ACCOUNTS.relay_enabled():
        _store_override(local_id, model, effort)          # used when the session's console process is started
        return 200, {"ok": True, "route": "stored"}
    mid = "set-%d-%s" % (int(time.time()), uuid.uuid4().hex[:6])
    write_json(INBOX / (mid + ".json"), {"id": mid, "kind": "set_session", "to": local_id, "title": sess["title"],
                                         "model": model, "effort": effort, "ts": time.time()})
    return 200, {"ok": True, "route": "relay", "id": mid}


def check_new_cwd(raw, mkdir=False):
    """(folder, error, status): an absolute LOCAL path (Windows: drive letter, no UNC; elsewhere: starting with /), no `..`, that exists
    (or is created when mkdir)."""
    cwd = str(raw or "").strip().strip('"')
    pat = r"[A-Za-z]:[\\/].*" if os.name == "nt" else r"/.*"
    if not re.fullmatch(pat, cwd) or ".." in re.split(r"[\\/]", cwd) or len(cwd) > 240 or "\0" in cwd:
        return None, "the folder must be an absolute local path (no network paths, no ..)", 400
    cwd = os.path.normpath(cwd)
    if not os.path.isdir(cwd):
        if os.path.exists(cwd):
            return None, "this path is a file, not a folder", 400
        if not mkdir:
            return None, "the folder does not exist", 404
        try:
            os.makedirs(cwd)
        except OSError as e:
            return None, "the folder could not be created: %s" % e, 500
        blog.info("working folder change: created %s", cwd)
    return cwd, None, 200


def session_instructions(local_id, value, when_idle=False):
    """POST /session_instructions {session_id, no_instructions, when_idle}: whether THIS session runs without instructions (CLAUDE.md files and rules). It acts
    at the next process start: an idle console process is closed at once, a working one is never cut (409, or when_idle: closed when its work has ended).
    Only this session's own choice is stored; the permission settings of other sessions are not touched."""
    if not valid_local_id(local_id):
        return 400, {"error": "bad session id"}
    if not isinstance(value, bool):
        return 400, {"error": "no_instructions must be true or false"}
    s = all_sessions().get(local_id)
    if not s:
        return 404, {"error": "unknown session"}
    if value and any(m.get("to") == local_id and m.get("status") == "waiting_relay" for m in load_messages().values()):
        return 409, {"error": "a message of this session is still waiting for the relay and would reach the app WITH instructions: send it now or discard it first"}
    con = CONSOLE.consoles.get(local_id)
    if con and con.alive() and con.no_instructions != value and not when_idle and CONSOLE.live_work(local_id, con):
        code, obj = CONSOLE.change_instructions(local_id, value, False)        # 409, nothing stored
        return code, obj
    try:
        _store_override(local_id, None, None, no_instructions=value)
        if no_instructions_of(local_id, s.get("cli_id")) != value:
            raise OSError("the stored value does not read back")
    except (OSError, InstructionsUnknown) as e:
        blog.error("instructions switch of %s to %s failed: %s", local_id, "off" if value else "on", e)
        return 500, {"error": "the choice could not be stored: %s" % e}
    # stored: from here on never "409, refused" (a turn that began since the check above would otherwise report a refusal of a change that will happen)
    code, obj = CONSOLE.change_instructions(local_id, value, True)
    blog.info("session %s: instructions %s (%s)", local_id, "OFF" if value else "on", obj.get("route"))
    return code, dict(obj, no_instructions=value)


def change_session_cwd(local_id, raw_cwd, mkdir=False, when_idle=False):
    """POST /session_cwd: change the working folder of a session. Claude Code resumes by uuid from any folder (the transcript stays where it is and new
    records carry the new cwd), so nothing is copied: the folder is stored as an override (survives restarts of the bridge and of the console),
    an idle console process is closed and the next message starts it in the new folder with --resume <same uuid>."""
    if not valid_local_id(local_id):
        return 400, {"error": "bad session id"}
    s = all_sessions().get(local_id)
    if not s:
        return 404, {"error": "unknown session"}
    cwd, err, code = check_new_cwd(raw_cwd, mkdir)
    if err:
        return code, {"error": err, "missing": code == 404}
    old = s.get("cwd")
    if old and os.path.normcase(os.path.normpath(old)) == os.path.normcase(cwd):
        return 200, {"ok": True, "route": "unchanged", "cwd": cwd, "old": old}
    con = CONSOLE.consoles.get(local_id)
    if con and con.alive() and not when_idle and CONSOLE.live_work(local_id, con):
        return CONSOLE.change_cwd(local_id, cwd, False)             # 409, nothing stored
    _store_override(local_id, None, None, cwd=cwd)
    code, obj = CONSOLE.change_cwd(local_id, cwd, when_idle)
    blog.info("working folder of %s: %s -> %s (%s)", local_id, old, cwd, obj.get("route"))
    return code, dict(obj, cwd=cwd, old=old)


def terminal_plan(local_id):
    """GET /terminal_plan/<id>: what "Open in terminal" shows for a session. cwd, the CLI uuid and the profile come from the bridge's own record of the
    session; nothing comes from the page."""
    s = all_sessions().get(local_id)
    if not s:
        return 404, {"error": "no such session"}
    cid = s.get("cli_id") if isinstance(s.get("cli_id"), str) else ""
    cid = cid.lower()
    if not accounts_mod.UUID_RE.fullmatch(cid):
        return 409, {"error": "this session has no Claude Code session id yet (nothing was sent to it): write the first message, then open it in the terminal"}
    path = history_path(cid)
    cwd = s.get("cwd")
    acc = CONSOLE.account_for(local_id)
    pdir = ACCOUNTS.config_dir(acc) if acc else None     # None: the standard default profile (no CLAUDE_CONFIG_DIR)
    block = ACCOUNTS.terminal_check(cwd, cid) or (None if path else "the session has no history file yet")
    con = CONSOLE.consoles.get(local_id)
    if not block and con and con.alive():                  # two processes writing one transcript would fork it
        block = "the session runs on this page's console now: stop it first (a second process would write the same conversation)"
    if not block:
        block = _other_writer(cid)
    return 200, {"local_id": local_id, "cli_id": cid, "cwd": cwd, "title": s.get("title"), "account": acc,
                 "command": ACCOUNTS.terminal_command(cwd or "", cid, pdir), "can_run": not block, "run_block": block,
                 "no_instructions": _wants_no_instructions(local_id, cid),       # the page says that "Open in terminal" does not add the flag
                 "app": "off" if accounts_mod.TERMINAL_MODE == "off" else ("Windows Terminal" if accounts_mod.TERMINAL_MODE == "auto" and shutil.which("wt") else "console window")}


def _other_writer(cid):
    """A reason when another live process already continues this session (the desktop app or a terminal with `--resume <uuid>`, or a terminal
    the scan mapped to it), else None. Uses the bridge's own process scans (the same ones the console takeover uses)."""
    try:
        procs = CONSOLE.app_processes(cid, terminals=True)
    except Exception as e:                                 # no process listing: refuse rather than risk a second writer
        return "could not check for other processes of this session (%s); copy the command instead" % type(e).__name__
    if procs:
        return "another process already runs this session (pid %s: the desktop app or a terminal); close it first" % procs[0].get("ProcessId")
    try:
        t = CONSOLE.terms.by_cli_soft().get(cid)
    except Exception:
        t = None
    if t:
        return "a terminal already runs this session (pid %s); close it first" % t.get("pid")
    return None


def terminal_open(local_id):
    """POST /terminal/open/<id>: a visible terminal on the PC's desktop that continues the session (accounts.py open_terminal_window)."""
    code, plan = terminal_plan(local_id)
    if code != 200:
        return code, plan
    if not plan["can_run"]:
        return 409, {"error": plan["run_block"] or "cannot open", "command": plan["command"]}
    acc = plan.get("account")
    pdir = ACCOUNTS.config_dir(acc) if acc else None     # None: the standard default profile (no CLAUDE_CONFIG_DIR)
    return ACCOUNTS.open_terminal_window(plan["cwd"], plan["cli_id"], ACCOUNTS.env(acc), pdir)


def session_perm(local_id, mode):
    """Per-session permission mode of the console process: manual (approval cards) or auto; default = PERMISSION_DEFAULT (auto unless [console] permission_default = "manual")."""
    if not valid_local_id(local_id):
        return 400, {"error": "bad session id"}
    if mode not in ("auto", "manual"):
        return 400, {"error": "mode must be auto or manual"}
    if not all_sessions().get(local_id):
        return 404, {"error": "unknown session"}
    _store_override(local_id, None, None, mode)
    code, obj = CONSOLE.apply_perm(local_id, mode)
    obj["perm"] = mode
    return code, obj


def resolve_pending(local_id, mid, action):
    """A message still waiting for the relay (relay off, or stuck): 'resend' = send it now through the console route, 'discard' = drop it.
    Either way the relay item is removed from the inbox and from messages.json."""
    if not valid_local_id(local_id) or not re.fullmatch(r"m\d+_[0-9a-f]{4}", mid or ""):
        return 400, {"error": "bad id"}
    if action not in ("resend", "discard"):
        return 400, {"error": "action must be resend or discard"}
    with _lock:
        rec = load_messages().get(mid)
    if not rec or rec.get("to") != local_id:
        return 404, {"error": "no such waiting message"}
    if rec.get("status") != "waiting_relay":
        return 409, {"error": "the relay already took this message"}
    obj = {}
    if action == "resend":
        code, obj = send_message(local_id, rec["text"], force_console=True)
        if code != 200:
            return code, obj
    with _lock:
        msgs = load_messages()
        msgs.pop(mid, None)
        write_json(STATE / "messages.json", msgs)
    try:
        (INBOX / (mid + ".json")).unlink()
    except OSError:
        pass
    return 200, {**obj, "ok": True, "action": action}


def session_settings_status(mid):
    if not re.fullmatch(r"set-\d+-[0-9a-f]{6}", mid or ""):
        return 400, {"error": "bad id"}
    st = read_json(OUTBOX / (mid + ".status.json"), None)
    waiting = (INBOX / (mid + ".json")).exists()
    return 200, {"id": mid, "state": "queued" if waiting else ("done" if st else "unknown"), "delivery": (st or {}).get("delivery")}


def session_assets(local_id):
    """GET /assets/<id>: images, files, links and command runs that belong to the conversation (assets.py): names only, nothing is opened.
    The page checks every image path itself (claude_images); files are listed as text."""
    s = all_sessions().get(local_id)
    if not s:
        return 404, {"error": "unknown session"}
    p = history_path(s.get("cli_id"))
    out = assets.collect(p) if p else {"images": [], "files": [], "links": [], "commands": [], "partial": False}
    out["cwd"] = s.get("cwd")
    return 200, out


def session_checklist(local_id):
    """GET /checklist/<id>: the parsed STATUS*.md of the session (its folder, then parent folders inside the [fs] roots) and the todos of its last
    TodoWrite call (checklist.py). Read-only; problems come back as file_error / todos_error texts."""
    s = all_sessions().get(local_id)
    if not s:
        return 404, {"error": "unknown session"}
    return 200, checklist.build(s.get("cwd"), history_path(s.get("cli_id")))


def tool_image(local_id, use_id):
    """GET /tool_image/<id>?use=<tool_use_id>: the picture a Read call returned to the model, base64 from THIS session's transcript (the page shows it
    when the file itself is gone or outside the allowed folders). Looked up on demand and bounded (readimg.py); the thread items never carry it."""
    s = all_sessions().get(local_id)
    if not s:
        return 404, {"error": "unknown session"}
    return readimg.find_result_image(history_path(s.get("cli_id")), use_id)


def image_hints(local_id):
    """Existing folders that the session's whole transcript mentions (absolute paths), newest mention first: the page uses them to find images
    named by a relative path. Read-only; incremental by file offset (imagehints.py)."""
    s = all_sessions().get(local_id)
    if not s:
        return 404, {"error": "unknown session"}
    p = history_path(s.get("cli_id"))
    return 200, {"dirs": imagehints.hint_dirs(p) if p else [], "cwd": s.get("cwd")}


MODEL_FAMILIES = ("fable", "opus", "sonnet", "haiku")      # the CLI's model aliases (the default model list of the page uses them)


def _model_base(m):
    """A model id without the date suffix and the [1m] window mark: 'claude-sonnet-5-5-20261001[1m]' -> 'claude-sonnet-5-5'."""
    m = re.sub(r"\[[^\]]*\]$", "", str(m or "").strip())
    return re.sub(r"-20\d{6}$", "", m)


def model_check(chosen, running):
    """The model chosen for a session against the model that really answered last (the 'model' of the newest main-thread assistant record).
    {"chosen", "running", "match"}: match is True / False, or None when one side is unknown (nothing to compare; the page shows no warning)."""
    c, r = _model_base(chosen), _model_base(running)
    if c and r and not c.startswith("claude-"):                  # a short alias ("opus", "sonnet"): matches when the running id contains it
        cl, rl = c.lower(), r.lower()
        if cl in rl:
            return {"chosen": chosen, "running": running, "match": True}
        other = [f for f in MODEL_FAMILIES if f in rl]          # the running id names another known family: a real mismatch
        return {"chosen": chosen, "running": running, "match": False if (cl in MODEL_FAMILIES and other) else None}     # else unknown (no warning) rather than a false alarm
    return {"chosen": chosen or None, "running": running or None, "match": (c == r) if (c and r) else None}


def thread(local_id, limit=100):
    if not valid_local_id(local_id):
        return 400, {"error": "bad session id"}
    limit = max(10, min(int(limit or 100), 1000))
    sess = all_sessions().get(local_id)
    if not sess:
        return 404, {"error": "unknown session"}
    path = history_path(sess["cli_id"])
    items, state = read_history(path, limit=limit) if path else ([], {"idle": True, "file_age_s": None, "last_stop": None, "total": 0, "returned": 0})
    items = rollback_markers(local_id, items)
    tk = CONSOLE.thinking_for(sess["cli_id"])      # thinking text kept from the live stream (the transcript may hold only a signature)
    if tk:
        for it in items:
            if it.get("kind") == "thinking" and not it.get("think_text"):
                txt = tk.get(str(it.get("id")).rsplit("-t", 1)[0]) or tk.get(it.get("think_sig") or "-")
                if txt:
                    it["think_text"] = txt
    titles = {k: v["title"] for k, v in all_sessions().items()}
    for it in items:
        if it.get("role") == "peer" and not it.get("from_name"):
            it["from_name"] = titles.get(it.get("from_id")) or it.get("from_id") or "another session"
    with _lock:
        msgs = load_messages()
        if refresh_statuses(msgs, items, path, local_id):
            write_json(STATE / "messages.json", msgs)
    mine = [m for m in msgs.values() if m["to"] == local_id]
    stale_s, relay_on = 120, ACCOUNTS.relay_enabled()
    pending = [{"id": m["id"], "role": "owner", "text": m["text"], "ts": m["ts"], "bridge": True, "status": m["status"], "delivery": m["delivery"],
                "undelivered": m["status"] == "waiting_relay" and (not relay_on or time.time() - m["ts"] > stale_s)}
               for m in sorted(mine, key=lambda x: x["ts"]) if m["status"] != "in_session"]
    # a background task lives inside the session's process: keep only those started after the current process was born
    born = _proc_cache["starts"].get(sess["cli_id"]) if sess["cli_id"] in session_processes() else None
    state["background"] = [b for b in state.get("background", []) if born and str(b.get("ts") or "") >= born]
    return 200, {"session": sess, "turn": state, "has_process": sess["cli_id"] in session_processes(),
                 "items": items, "pending": pending, "mailbox": mailbox_items(local_id),
                 "model_check": model_check(sess.get("model"), state.get("model"))}


# ------------------------------------------------------------------ background tasks panel (shell tasks started in the background + subagents)
_agent_stat_cache = {}      # path -> ((mtime_ns, size), {"tools", "failed", "last"})


def _agent_stats(path):
    try:
        st = path.stat()
    except OSError:
        return {"tools": 0, "failed": 0, "last": ""}
    sig = (st.st_mtime_ns, st.st_size)
    ent = _agent_stat_cache.get(str(path))
    if ent and ent[0] == sig:
        return ent[1]
    tools, failed, last = 0, 0, ""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                if '"tool_use"' not in line and '"tool_result"' not in line:
                    continue
                try:
                    o = json.loads(line)
                except Exception:
                    continue
                c = (o.get("message") or {}).get("content")
                if not isinstance(c, list):
                    continue
                for b in c:
                    if not isinstance(b, dict):
                        continue
                    if b.get("type") == "tool_use":
                        tools += 1
                        last = _tool_summary(b)
                    elif b.get("type") == "tool_result" and (b.get("is_error") or re.match(r"\s*Exit code [1-9]", _result_text(b.get("content")))):
                        failed += 1
    except OSError:
        pass
    res = {"tools": tools, "failed": failed, "last": last}
    _agent_stat_cache[str(path)] = (sig, res)
    return res


def _bg_hist(local_id):
    if not valid_local_id(local_id):
        return None, None, None, (400, {"error": "bad session id"})
    sess = all_sessions().get(local_id)
    if not sess:
        return None, None, None, (404, {"error": "unknown session"})
    path = history_path(sess["cli_id"])
    if not path:
        return sess, None, None, None
    read_history(path, limit=10)                       # brings the cached parse up to date
    return sess, path, _hist_cache.get((str(path), False)), None


def bgtasks(local_id):
    sess, path, S, err = _bg_hist(local_id)
    if err:
        return err
    if not S:
        return 200, {"tasks": [], "running": 0, "finished": 0}
    cli = sess["cli_id"]
    born = _proc_cache["starts"].get(cli) if cli in session_processes() else None
    live_console = CONSOLE.is_locked(local_id)
    try:
        file_age = time.time() - path.stat().st_mtime
    except OSError:
        file_age = 1e9
    adir = path.parent / cli / "subagents"
    rows = []
    for t in S.tasks.values():
        status, running = t["status"], False
        if status == "running":
            if t["kind"] == "agent":
                running = file_age < 600 or bool(born)
            else:
                running = bool(born and str(t.get("started") or "9") >= born) or (live_console and file_age < 3600 and not born)
            if not running:
                status = "lost"                         # the process that ran it is gone; nothing reported its end
        row = {"id": t["id"], "kind": t["kind"], "name": t.get("name"), "description": t["description"], "status": status, "running": running,
               "started": t.get("started"), "ended": t.get("ended"), "subagent_type": t.get("subagent_type"),
               "dur_s": _secs_between(t.get("started"), t.get("ended")) if t.get("ended") else None}
        if t["kind"] == "agent" and t.get("agent_id"):
            row.update(_agent_stats(adir / ("agent-" + t["agent_id"] + ".jsonl")))
        rows.append(row)
    rows.sort(key=lambda r: str(r["started"] or ""), reverse=True)
    n_run = len([r for r in rows if r["running"]])
    return 200, {"tasks": rows, "running": n_run, "finished": len(rows) - n_run, "now": datetime.datetime.now(datetime.timezone.utc).isoformat()}


def bgtask_detail(local_id, task_id):
    sess, path, S, err = _bg_hist(local_id)
    if err:
        return err
    t = S.tasks.get(S.alias.get(task_id) or task_id) if S else None
    if not t:
        return 404, {"error": "unknown task"}
    out = {"id": t["id"], "kind": t["kind"], "command": t.get("command") or "", "description": t["description"], "summary": t.get("summary"),
           "output": "", "steps": []}
    if t["kind"] == "shell" and t.get("output_file"):
        f = Path(t["output_file"])
        fs = str(f).lower()
        if fs.endswith(".output") and "\\tasks\\" in fs and f.is_file():           # only the task output files of Claude Code
            try:
                with open(f, "rb") as h:
                    size = f.stat().st_size
                    h.seek(max(0, size - 96 * 1024))
                    data = h.read().decode("utf-8", errors="replace")
                lines = data.splitlines()
                out["output"] = "\n".join(lines[-200:])
                out["output_clipped"] = len(lines) > 200 or size > 96 * 1024
            except OSError:
                pass
    elif t["kind"] == "agent":
        out["output"] = t.get("output") or ""
        if t.get("agent_id"):
            af = path.parent / sess["cli_id"] / "subagents" / ("agent-" + t["agent_id"] + ".jsonl")
            if af.is_file():
                items, _ = read_history(af, limit=200, sidechain=True)
                out["steps"] = [{"text": i["text"], "role": i["role"], "result": i.get("result"), "ts": i.get("ts")} for i in items if i["role"] in ("tool", "assistant")]
                if not out["output"] and items:
                    last = [i for i in items if i["role"] == "assistant"]
                    out["output"] = last[-1]["text"] if last else ""
    return 200, out


def _subagent_dir(local_id):
    sess = all_sessions().get(local_id)
    if not sess:
        return None, None
    path = history_path(sess["cli_id"])
    return (path.parent / sess["cli_id"] / "subagents") if path else None, sess


def _rec_text(content):
    """Plain text of a message `content` (a string, or a list of text / tool_result blocks)."""
    if isinstance(content, str):
        return content
    out = []
    for b in content if isinstance(content, list) else []:
        if isinstance(b, dict):
            if b.get("type") == "text":
                out.append(str(b.get("text") or ""))
            elif b.get("type") == "tool_result":
                out.append(_rec_text(b.get("content")))
    return "\n".join(x for x in out if x)


def _step_sentence(name, inp):
    """What a tool call means in plain words ("reads file x", "runs a command: ...")."""
    inp = inp if isinstance(inp, dict) else {}
    short = lambda v, n=80: (str(v or "").replace("\n", " ").strip()[:n])
    base = lambda v: re.split(r"[\\/]", str(v or "").rstrip("\\/"))[-1]
    if name == "Read":
        return "reads file " + base(inp.get("file_path"))
    if name in ("Edit", "MultiEdit", "NotebookEdit"):
        return "edits file " + base(inp.get("file_path") or inp.get("notebook_path"))
    if name == "Write":
        return "writes file " + base(inp.get("file_path"))
    if name in ("Bash", "PowerShell"):
        return "runs a command: " + short(inp.get("command"))
    if name == "Grep":
        return "searches the code for \"" + short(inp.get("pattern"), 40) + "\""
    if name == "Glob":
        return "looks for files " + short(inp.get("pattern"), 40)
    if name in ("WebFetch", "WebSearch"):
        return "looks something up on the web: " + short(inp.get("url") or inp.get("query"), 60)
    if name in ("Agent", "Task"):
        return "starts a helper: " + short(inp.get("description"), 60)
    return "uses the tool " + str(name or "?")


def subagent_summary(f):
    """Plain facts about one subagent transcript, read from its first and last records only (the file can be large):
    prompt, model, first/last time, what it is doing now, the head of its answer, an API error."""
    out = {"prompt": "", "model": "", "started": 0, "last_ts": 0, "last_step": "", "result": "", "error": ""}
    try:
        size = f.stat().st_size
        with open(f, "rb") as fh:
            if size <= 786432:
                head = tail = fh.read().decode("utf-8", errors="replace").splitlines()
            else:
                head = fh.read(262144).decode("utf-8", errors="replace").splitlines()[:-1]    # the last line of the chunk may be cut
                fh.seek(size - 524288)
                fh.readline()
                tail = fh.read().decode("utf-8", errors="replace").splitlines()
        def recs(lines):
            for ln in lines:
                try:
                    o = json.loads(ln)
                except ValueError:
                    continue
                if isinstance(o, dict):
                    yield o
        def ts_of(o):
            try:
                return int(datetime.datetime.fromisoformat(str(o.get("timestamp")).replace("Z", "+00:00")).timestamp())
            except (ValueError, TypeError):
                return 0
        for o in recs(head):
            m = o.get("message") if isinstance(o.get("message"), dict) else {}
            if not out["started"]:
                out["started"] = ts_of(o)
            if not out["prompt"] and o.get("type") == "user" and m.get("role") == "user":
                out["prompt"] = _rec_text(m.get("content")).strip()
            if not out["model"] and o.get("type") == "assistant" and m.get("model"):
                out["model"] = str(m["model"])
            if out["prompt"] and out["model"]:
                break
        for o in recs(tail):
            out["last_ts"] = ts_of(o) or out["last_ts"]
        for o in reversed(list(recs(tail))):
            m = o.get("message") if isinstance(o.get("message"), dict) else {}
            if o.get("type") != "assistant":
                continue
            blocks = m.get("content") if isinstance(m.get("content"), list) else []
            text = _rec_text(blocks).strip()
            if o.get("isApiErrorMessage"):
                out["error"] = text[:300] or "API error"
                break
            uses = [b for b in blocks if isinstance(b, dict) and b.get("type") == "tool_use"]
            if uses and not out["last_step"]:
                out["last_step"] = _step_sentence(uses[-1].get("name"), uses[-1].get("input"))
            if text and not uses:
                out["result"] = text
                break
            if uses and out["last_step"]:
                break
    except OSError as e:
        out["error"] = "cannot read the transcript: " + str(e)
    out["prompt"], out["result"] = out["prompt"][:4000], out["result"][:4000]
    return out


def subagents_list(local_id):
    if not valid_local_id(local_id):
        return 400, {"error": "bad session id"}
    d, sess = _subagent_dir(local_id)
    if not sess:
        return 404, {"error": "unknown session"}
    rows = []
    if d and d.is_dir():
        for f in d.glob("agent-*.jsonl"):
            meta = read_json(Path(str(f)[:-6] + ".meta.json"), {})
            _, st = read_history(f, limit=1, sidechain=True)
            age = time.time() - f.stat().st_mtime
            rows.append({"id": f.stem, "description": meta.get("description") or f.stem, "agent_type": meta.get("agentType") or "",
                         "updated": int(f.stat().st_mtime), "state": "done" if (st["idle"] or age > 900) else "running", "records": st.get("total", 0),
                         **subagent_summary(f)})
    rows.sort(key=lambda r: -r["updated"])
    return 200, {"subagents": rows}


def subagent_thread(local_id, agent_id, limit=100):
    if not valid_local_id(local_id) or not re.fullmatch(r"agent-[0-9a-zA-Z]+", agent_id or ""):
        return 400, {"error": "bad id"}
    d, sess = _subagent_dir(local_id)
    f = (d / (agent_id + ".jsonl")) if d else None
    if not f or not f.is_file():
        return 404, {"error": "unknown subagent"}
    items, st = read_history(f, limit=max(10, min(int(limit or 100), 1000)), sidechain=True)
    meta = read_json(Path(str(f)[:-6] + ".meta.json"), {})
    return 200, {"id": agent_id, "description": meta.get("description") or agent_id, "agent_type": meta.get("agentType") or "",
                 "turn": st, "items": items}


_search_cache = {}


def _lines_with(path, key, chunk=32 * 1024 * 1024):
    """Lines of a history file that contain the word `key` (given in lower case), found on raw bytes chunk by chunk: a chunk without
    the word is skipped in one step. ASCII words match in any case; other words match as written, UPPER, Capitalized and Title Case
    (the caller still checks the decoded text case-insensitively)."""
    ascii_key = key.isascii()
    variants = [key.encode("utf-8")] if ascii_key else sorted({v.encode("utf-8") for v in (key, key.upper(), key.capitalize(), key.title())})
    with open(path, "rb") as f:
        while True:
            block = f.read(chunk)
            if not block:
                return
            block += f.readline()                  # finish the last line of the chunk
            hay = block.lower() if ascii_key else block
            if not any(v in hay for v in variants):
                continue
            for raw in block.splitlines():
                h = raw.lower() if ascii_key else raw
                if any(v in h for v in variants):
                    yield raw.decode("utf-8", errors="replace")


def _dead_records(path):
    """uuids on abandoned branches of a history file (after a rollback) - the same rule as in read_history."""
    par, leaf = {}, None
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                if '"uuid"' not in line:
                    continue
                try:
                    o = json.loads(line)
                except Exception:
                    continue
                u = o.get("uuid")
                if u:
                    par[u] = o.get("parentUuid") or o.get("logicalParentUuid")
                    if o.get("type") in ("user", "assistant") and not o.get("isSidechain"):
                        leaf = u
    except OSError:
        return {}
    return _abandoned_branches(par, leaf)


def slash_list(local_id):
    """Slash commands the page offers for this session (see slashcmds.py): the names of the console process' init line when known."""
    s = all_sessions().get(local_id)
    if not s:
        return 404, {"error": "unknown session"}
    import console_path
    import slashcmds
    init = console_path.LAST_INIT.get(s.get("cli_id")) or {}
    cfg = ACCOUNTS.active_dir() or str(CLAUDE_DIR)
    out = slashcmds.listing(init.get("slash_commands"), s.get("cwd"), cfg)
    out["cwd"] = s.get("cwd")
    return 200, out


def search_sessions(q, budget=12.0, max_results=40, only=None):
    """Full-text search over the conversation of the app sessions. Only real messages are searched: user and assistant text of the main
    conversation (no sidechains, no tool results, no meta / system-reminder records). A time budget keeps the service responsive:
    the newest sessions are scanned first and the answer says when it is partial.
    only=<local_id> ("Only in this session" on the page): just that session is searched and its result carries `matches` (every hit,
    oldest first: uuid, role, ts, snippet) so the page can jump from hit to hit, also far back in the history."""
    q = (q or "").strip()
    if len(q) < 2 or len(q) > 100:
        return 400, {"error": "query must be 2..100 characters"}
    key = q.lower()
    cap, ckey = 300, key
    if only is not None:
        if not valid_local_id(only) or only not in all_sessions():
            return 404, {"error": "unknown session"}
        ckey = key + "\x00" + only
        cap = 2000
    hit = _search_cache.get(ckey)
    if hit and time.time() - hit[0] < (10 if only else 60):
        return 200, hit[1]
    t0 = time.time()
    results, truncated, scanned = [], False, 0
    pool = [all_sessions()[only]] if only else sorted(all_sessions().values(), key=lambda x: x["last_activity"], reverse=True)
    for s in pool:
        if time.time() - t0 > budget or len(results) >= max_results:
            truncated = True
            break
        path = history_path(s["cli_id"])
        if not path:
            continue
        scanned += 1
        matches = []
        try:
            if True:
                for line in _lines_with(path, key):
                    if key not in line.lower():
                        continue
                    try:
                        o = json.loads(line)
                    except Exception:
                        continue
                    if o.get("type") not in ("user", "assistant") or o.get("isSidechain") or o.get("isMeta"):
                        continue
                    text = _text_of((o.get("message") or {}).get("content")).strip()
                    if not text or text.startswith("<") or "<system-reminder>" in text[:80]:
                        continue
                    if _found_header(text):
                        text = _clean_bridge_text(text) or text
                    i = text.lower().find(key)
                    if i < 0:
                        continue
                    if len(matches) < cap:
                        matches.append({"uuid": o.get("uuid"), "role": o.get("type"), "ts": o.get("timestamp"),
                                        "snippet": " ".join(text[max(0, i - 70): i + 110].split())})
        except OSError:
            continue
        if matches:                                     # matches on a branch the conversation left do not count
            dead = _dead_records(path)
            if dead:
                matches = [m for m in matches if m["uuid"] not in dead]
        if matches:
            row = {"local_id": s["local_id"], "title": s["title"], "archived": s["archived"], "count": len(matches),
                   "last_activity": s["last_activity"], **matches[0]}
            if only:
                row["matches"] = matches
            results.append(row)
    out = {"query": q, "results": results, "truncated": truncated, "scanned": scanned, "elapsed": round(time.time() - t0, 1)}
    if only:
        out["only"] = only                                # the page tells a bridge that knows `session` from an older one by this key
    if len(_search_cache) > 50:
        _search_cache.clear()
    _search_cache[ckey] = (time.time(), out)
    return 200, out


# ---- "working" and "usage limit" marks of the session list, read from the tail of the history file (cached by size + time) ----
_open_cache = {}         # cli_id -> {"sig": (size, mtime), "val": bool}
_aerr_cache = {}         # cli_id -> {"sig": (size, mtime), "val": bool}
_marks_cache = {}        # cli_id -> {"sig": (size, mtime), "val": {...}}
OPEN_TAIL = 131072       # bytes read from the end of the history file to find the last user / assistant record
OPEN_MAX_AGE = 1800      # a transcript untouched for longer than this is never "working"
WORKING_FRESH = 45       # a turn that is open and was written to within this many seconds is working
WORKING_ATTACHED_MAX = 1800     # ... and with a live process (console / app / terminal / daemon) it stays working through a long silent tool or subagent


def _iso_ts(s, fallback):
    try:
        return int(datetime.datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp())
    except Exception:
        return int(fallback)


def _tail_records(cli_id, reader):
    """-> (records of the main chain, newest first, as a generator; stat) or (None, None). Shared reader of turn_open / api_error_tail / turn_marks."""
    path = history_path(cli_id) if cli_id else None
    if not path:
        return None, None
    try:
        st = path.stat()
        with open(path, "rb") as f:
            start = max(0, st.st_size - OPEN_TAIL)
            f.seek(start)
            data = f.read()
            _rb(reader, len(data))
    except OSError:
        return None, None
    lines = data.split(b"\n")
    if start > 0:
        lines = lines[1:]

    def gen():
        for raw in reversed(lines):
            if b'"type"' not in raw or (b'"user"' not in raw and b'"assistant"' not in raw):
                continue
            try:
                o = json.loads(raw.decode("utf-8", "replace"))
            except Exception:
                continue
            if o.get("type") not in ("user", "assistant") or o.get("isSidechain") or o.get("isMeta"):
                continue
            yield o
    return gen(), st


_MISS = object()


def _cached(cache, cli_id):
    """-> (signature of the history file, cached value or _MISS); (None, None) when there is no readable file."""
    path = history_path(cli_id) if cli_id else None
    if not path:
        return None, None
    try:
        st = path.stat()
    except OSError:
        return None, None
    sig = (st.st_size, st.st_mtime)
    ent = cache.get(cli_id)
    return sig, (ent["val"] if ent and ent["sig"] == sig else _MISS)


def _store(cache, cli_id, sig, val):
    cache[cli_id] = {"sig": sig, "val": val}
    if len(cache) > 400:
        cache.pop(next(iter(cache)))


def _content_text(c):
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        return " ".join(str(b.get("text") or "") for b in c if isinstance(b, dict) and b.get("type") == "text")
    return ""


def turn_open(cli_id):
    """-> (open, seconds since the transcript was written) or None. open = the last user/assistant record of the main chain is not the end of a turn:
    a user message or tool result is waiting for the model, or the assistant is mid-turn (stop_reason tool_use / still streaming).
    Ended = assistant with end_turn / stop_sequence / max_tokens / refusal, an API error, or "[Request interrupted by user]" (Stop)."""
    sig, val = _cached(_open_cache, cli_id)
    if sig is None:
        return None
    age = time.time() - sig[1]
    if age > OPEN_MAX_AGE:
        return None
    if val is not _MISS:
        return val, age
    recs, st = _tail_records(cli_id, "turn_open")
    if recs is None:
        return None
    val = False
    for o in recs:
        msg = o.get("message") or {}
        if o["type"] == "assistant":
            val = not (o.get("isApiErrorMessage") or msg.get("stop_reason") in ("end_turn", "stop_sequence", "max_tokens", "refusal"))
        else:
            val = not _content_text(msg.get("content")).lstrip().startswith("[Request interrupted")
        break
    _store(_open_cache, cli_id, (st.st_size, st.st_mtime), val)
    return val, age


def api_error_tail(cli_id):
    """True when the newest user/assistant record of the main chain is an API error (usage limit, 429, overloaded ...): that turn is over,
    whatever the console process still says."""
    sig, val = _cached(_aerr_cache, cli_id)
    if sig is None:
        return False
    if val is not _MISS:
        return val
    recs, st = _tail_records(cli_id, "api_error_tail")
    if recs is None:
        return False
    val = False
    for o in recs:
        val = o["type"] == "assistant" and bool(o.get("isApiErrorMessage"))
        break
    _store(_aerr_cache, cli_id, (st.st_size, st.st_mtime), val)
    return val


def turn_marks(cli_id):
    """For the marks of the session list, read from the tail of the history file (cached by size + time):
      started - unix seconds of the newest REAL user prompt of the main chain (not a tool result, not a meta / interrupt record): when the running
                turn began, else None.
    The "stopped" mark is limit_retry.stop_mark()."""
    empty = {"started": None}
    sig, val = _cached(_marks_cache, cli_id)
    if sig is None:
        return empty
    if val is not _MISS:
        return val
    recs, st = _tail_records(cli_id, "turn_marks")
    if recs is None:
        return empty
    val = dict(empty)
    for o in recs:
        if o["type"] != "user":
            continue
        c = (o.get("message") or {}).get("content")
        if isinstance(c, list) and any(isinstance(b, dict) and b.get("type") == "tool_result" for b in c):
            continue                                                 # a tool result is the model's turn going on, not a prompt
        txt = _content_text(c)
        if not txt.strip() or txt.lstrip().startswith("[Request interrupted"):
            continue
        val["started"] = _iso_ts(o.get("timestamp"), st.st_mtime)
        break
    _store(_marks_cache, cli_id, (st.st_size, st.st_mtime), val)
    return val


def turn_running(con, cli, attached):
    """A turn is running right now: the console process is in a turn (and the transcript does not end in an API error), or the transcript says the turn
    is open and was written recently (longer while a process is attached). attached() -> a live process runs the session (asked only for an open turn that
    has been silent for more than WORKING_FRESH)."""
    if con and con.alive() and con.busy:
        try:
            if not (time.time() - con.last_send > 15 and api_error_tail(cli)):
                return True
        except Exception:
            return True
    if not cli:
        return False
    try:
        op = turn_open(cli)
    except Exception:
        return False
    if not (op and op[0]):
        return False
    return op[1] < WORKING_FRESH or (op[1] < WORKING_ATTACHED_MAX and bool(attached()))


def _row_marks(s, con, attached):
    """-> (working, limit_hit, work_since) of one session row. working: see turn_running. limit_hit: the "stopped" mark (limit, credits, login or payment
    stop, see limit_retry.last_stop): it stays until the model really answers again, also while a turn runs after a message sent to the stopped session."""
    cli = s.get("cli_id")
    work = turn_running(con, cli, lambda: attached)
    limit_hit, work_since = None, None
    if cli:
        try:
            path = history_path(cli)
            limit_hit = limit_retry.stop_mark(path) if path else None
            work_since = turn_marks(cli)["started"] if work else None      # when the running turn began: the page hides the blue mark once the user has looked after that
        except Exception as e:
            blog.warn("stop mark of %s failed: %s: %s", s.get("local_id"), type(e).__name__, e)
    return work, limit_hit, work_since


SESSIONS_TTL = max(0.0, _env_float("BRIDGE_SESSIONS_TTL", 2.0))      # seconds a built /sessions answer is shared by every poller (0 = no sharing)
SESSIONS_TTL_MAX = 15.0     # upper limit of the stretched age below (three periods of the page's 5 s list poll)
_sess_cache = {"t": -1e9, "val": None, "builds": 0, "took": 0.0, "gen": -1}
_sess_lock = threading.Lock()


def _sess_fresh(now):
    """May the built list be served again? Normally for SESSIONS_TTL. When a build is slow (busy PC) it is served for twice the build time, at most
    SESSIONS_TTL_MAX, so building the list never takes more than about a third of the time; after a finished POST only for one build time."""
    c = _sess_cache
    if c["val"] is None:
        return False
    ttl = SESSIONS_TTL
    if ttl > 0:
        ttl = max(ttl, min(SESSIONS_TTL_MAX, (2 if c["gen"] == FLIGHTS.generation() else 1) * c["took"]))
    return now - c["t"] < ttl


def sessions_list():
    """One build serves every poller: each open page, the web server and every session's MCP tool poll /sessions, and every call used to
    rebuild all rows. Now at most one build per SESSIONS_TTL seconds; concurrent callers wait for the same build instead of starting their
    own (single flight). The answer is at most SESSIONS_TTL old; a write that changes the list (_invalidate_sessions) drops it at once.
    A failed build is not cached."""
    c = _sess_cache
    if _sess_fresh(time.monotonic()):
        return c["val"]
    with _sess_lock:
        if _sess_fresh(time.monotonic()):                                           # built by the caller we waited for
            return c["val"]
        gen = _all_gen[0]
        fgen, t_start = FLIGHTS.generation(), time.monotonic()
        with hist_path_scope():
            val = _sessions_list()
        if _all_gen[0] == gen:                                                      # no write happened during the build
            c["val"], c["t"], c["gen"] = val, time.monotonic(), fgen
            c["took"] = c["t"] - t_start
        c["builds"] += 1
        return val


def _acct_fields(s, con, names, active, api_names):
    """Account fields of one list row: account = what its process runs under (else its target), acct_target = its own choice or the active
    account, acct_pending = a process still runs under another account than its target (it switches when its work ends), paid = API credits."""
    tgt = CONSOLE.account_for(s["local_id"], {"account": s.get("acct_pin")}, names, active)
    eff = con.account if (con and con.alive()) else tgt
    return {"account": eff, "paid": eff in api_names, "acct_target": tgt, "acct_target_paid": tgt in api_names,
            "acct_pending": bool(con and con.alive() and con.account != tgt),
            "no_instructions_running": (getattr(con, "no_instructions", False) if con and con.alive() else None)}


def approval_what(a):
    """Short human text of one pending permission request ("Edit: src/app.py") for the page's toast; never raises, at most 100 chars."""
    try:
        tool = str((a or {}).get("tool") or "tool")
        inp = (a or {}).get("input")
        arg = ""
        if isinstance(inp, dict):
            for k in ("file_path", "path", "command", "url", "pattern", "description"):
                if inp.get(k):
                    arg = str(inp[k])
                    break
        arg = " ".join(arg.split())
        return (tool + (": " + arg if arg else ""))[:100]
    except Exception as e:                            # a label for a toast must never break the session list
        blog.warn("approval_what failed: %s: %s", type(e).__name__, e)
        return "permission request"


def _sessions_list():
    procs = session_processes()
    instr_error = None
    try:
        overrides_strict()
    except OSError as e:
        instr_error = "session_overrides.json is unreadable or broken: no session is started until it is repaired (%s)" % e
        blog.error("%s", instr_error)
    relay = (BASE / "relay_heartbeat.txt")
    relay_alive = relay.exists() and time.time() - relay.stat().st_mtime < 120
    groups, assign = app_groups()
    rows = []
    terms = CONSOLE.terms.by_cli_soft()                        # sessions open in a manual terminal {cli_id: process}
    daemons = {d["cli_id"]: d for d in CONSOLE.terms.daemon_scan_soft() if d["cli_id"]}    # background sessions hosted by the claude daemon
    api_names = {n for n in ACCOUNTS.names() if ACCOUNTS.is_api(n)}                          # read once for the whole list
    acct_names, acct_active = set(ACCOUNTS.names()), ACCOUNTS.active_name()
    for s in all_sessions().values():
        t = terms.get(s["cli_id"])
        on_console = CONSOLE.is_locked(s["local_id"])
        con = CONSOLE.consoles.get(s["local_id"])
        apr, apr_ids, apr_info = 0, [], {}
        if con:
            with con.lock:
                apr_ids = [rid for rid, a in con.approvals.items() if a["status"] == "pending"]
                apr = len(apr_ids)
                apr_info = {rid: approval_what(con.approvals[rid]) for rid in apr_ids}
        work, limit_hit, work_since = _row_marks(s, con, bool(on_console or t or (s["cli_id"] in procs) or (s["cli_id"] in daemons) or (con and con.alive())))
        rows.append({**s, "working": work, "limit_hit": limit_hit, "work_since": work_since, "approvals_pending": apr, "approval_ids": apr_ids, "approval_info": apr_info, "turn_done": (int(con.turn_done) if con and con.turn_done else None), "turn_error": bool(con and con.turn_error),
                     "has_process": s["cli_id"] in procs and not t, "group_id": assign.get(s["local_id"]),
                     "on_console": on_console, "terminal_pid": (t["pid"] if (t and not on_console) else None),
                     "daemon_pid": (daemons[s["cli_id"]]["pid"] if (s["cli_id"] in daemons and not on_console) else None),
                     **_acct_fields(s, con, acct_names, acct_active, api_names)})
    rows.sort(key=lambda r: r["last_activity"], reverse=True)
    sup = dict(superseded_map(all_sessions()))
    rel = fork_relations(all_sessions())
    kinds, vetoed = {}, {}
    by_src = {r["local_id"]: r.get("source") for r in rows}
    row_of = {r["local_id"]: r for r in rows}
    for a, h in rel["hidden"].items():
        if a not in sup and h["by"] != a and by_src.get(a) == "cli":      # only history-only (CLI) sessions are hidden by the head rules; app sessions stay (they have their own record / title)
            why = _hide_veto(row_of[a])
            if why:                                                       # a session the user uses is never hidden automatically (it may still get the badge)
                vetoed[a] = {"by": h["by"], "kind": h["kind"], "reason": why}
                continue
            sup[a] = h["by"]
            kinds[a] = h["kind"]
    by_id = {r["local_id"]: r for r in rows}
    for r in rows:
        r["superseded_by"] = sup.get(r["local_id"])
        r["superseded_kind"] = (kinds.get(r["local_id"]) or "older") if r["superseded_by"] else None
        r["superseded_rule"] = ("head" if r["local_id"] in kinds else "title") if r["superseded_by"] else None     # head = forkdetect (the web side adds its own vetoes), title = old same-title rule
        r["superseded_vetoed"] = vetoed.get(r["local_id"])
        fo = rel["fork_of"].get(r["local_id"])
        if fo and (r.get("source") != "cli" or r.get("forked_from") or r.get("spawned_from")):
            fo = None                                            # app / page forks are known by their own record (forked_from); only history-only copies are terminal forks
        r["fork_of"] = {"local_id": fo["local_id"], "title": fo["title"], "own": fo["own"], "tail": fo["tail"]} if fo and fo["local_id"] in by_id else None
        r["forks"] = [{"local_id": f["local_id"], "title": by_id[f["local_id"]]["title"], "last_activity": by_id[f["local_id"]]["last_activity"], "own": f["own"], "tail": f["tail"]}
                      for f in rel["forks"].get(r["local_id"], []) if f["local_id"] in by_id and by_id[f["local_id"]].get("source") == "cli"
                      and not by_id[f["local_id"]].get("forked_from") and not by_id[f["local_id"]].get("spawned_from")]
    for a, b in sup.items():
        if b in by_id and a in by_id:
            by_id[b].setdefault("older_copies", []).append({"local_id": a, "title": by_id[a]["title"], "last_activity": by_id[a]["last_activity"]})
    try:
        _log_new_forks(rel, by_id)
    except Exception as e:
        blog.error("fork log failed: %s: %s", type(e).__name__, e)
    return 200, {"relay_enabled": ACCOUNTS.relay_enabled(), "relay_alive": relay_alive, "account": ACCOUNTS.active_name(), "logins": ACCOUNTS.login_states(), "api_accounts": sorted(api_names),
                 "instructions_switch": True, "instructions_error": instr_error,
                 "account_email": ACCOUNTS.email_hint(), "account_signed_in": ACCOUNTS.status_hint(), "effort_default": ACCOUNTS.default_effort(),
                 "groups": groups, "sessions": rows, "app_data": _app_data()}


def _app_data():
    """Where the desktop app data was found and whether it looks right (appdata.status), for /sessions and /health. Never raises."""
    try:
        ad = appdata.status(USER_HOME)
        return {k: ad.get(k) for k in ("path", "ok", "warning", "kind", "message")}
    except Exception as e:
        return {"path": None, "ok": False, "warning": "%s: %s" % (type(e).__name__, e), "kind": "error", "message": None}


# ------------------------------------------------------------------ console path (takeover by button)
from console_path import InstructionsUnknown, Manager, PAUSE_TEXT, PERMISSION_DEFAULT  # noqa: E402
import host_client  # noqa: E402
from console_path import Console as _ConsoleCls  # noqa: E402
import accounts as accounts_mod  # noqa: E402  (NAME_RE)
from accounts import Accounts  # noqa: E402

PAUSE_PREFIX = PAUSE_TEXT[:24]  # a pause request typed by the takeover itself always goes through the relay, never to the console


def _history_state(cli_id, contains=None):
    path = history_path(cli_id)
    if not path:
        return {"idle": True, "contains": False}
    items, state = read_history(path, limit=200)
    state["contains"] = bool(contains) and any(contains in i["text"] for i in items if i.get("bridge"))
    # background tasks live inside the session process: only those started after the current app process was born count
    session_processes()
    born = _proc_cache["starts"].get(cli_id)
    state["background_live"] = len([b for b in state.get("background", []) if born and str(b.get("ts") or "") >= born])
    return state


CLAUDE_EXE = os.environ.get("CLAUDE_EXE") or shutil.which("claude") or str(USER_HOME / ".local" / "bin" / ("claude.exe" if os.name == "nt" else "claude"))
ACCOUNTS = Accounts(BASE, USER_HOME, CLAUDE_EXE, default_dir=CLAUDE_DIR)
ACCOUNTS.log = blog.info                 # key file changes, key checks and sign-in window requests are logged (never the key)
CONSOLE = Manager(BASE, CLAUDE_EXE, all_sessions, _history_state, send_message)
CONSOLE.accounts = ACCOUNTS
CONSOLE.iface = {"url": "http://%s:%d" % (HOST, PORT), "token_file": TOKEN_FILE,
                 "meta_file": os.environ.get("IFACE_META_FILE") or str(Path(os.environ.get("WEB_SIMPLE_DATA_DIR") or (Path(__file__).resolve().parent.parent / "web")) / "claude_meta.json")}
ACCOUNTS.iface = CONSOLE.iface
CONSOLE.overrides = session_overrides
CONSOLE.no_instructions_of = no_instructions_of
CONSOLE.instructions_snapshot = instructions_snapshot
CONSOLE.store_override = _store_override
CONSOLE.relay_on = ACCOUNTS.relay_enabled
from extras import Extras  # noqa: E402
EXTRAS = Extras(CLAUDE_EXE, ACCOUNTS.env)      # connectors (MCP) and plugins of the active account profile

LIMITS = limits.Store(STATE / "limits.json")          # latest usage windows per account (survives restarts)
_ConsoleCls.rate_limit_hook = staticmethod(LIMITS.record_event)


def limits_snapshot():
    """GET /limits: per existing account the usage windows (limits.py). Accounts without a received rate_limit_event are listed with has_data=false."""
    active = ACCOUNTS.active_name()
    dups = ACCOUNTS.email_duplicates(fetch=False)           # the 15 s poll never starts claude.exe
    return 200, LIMITS.snapshot([{"name": n, "api": ACCOUNTS.is_api(n), "active": n == active, "email": None if ACCOUNTS.is_api(n) else ACCOUNTS.email_hint(n), "dup_of": dups.get(n, [])} for n in ACCOUNTS.names()])


def _limit_account_of(s):
    return CONSOLE.account_for(s["local_id"])


def _limit_busy(lid, s):
    """limit_retry: is a turn of this session running (then it is not sent to). The process scans run only for an open, silent turn of a stopped session."""
    cli = s.get("cli_id")
    con = CONSOLE.consoles.get(lid)
    return turn_running(con, cli, lambda: CONSOLE.is_locked(lid) or bool(con and con.alive()) or cli in CONSOLE.terms.by_cli_soft() or cli in session_processes()
                        or any(d["cli_id"] == cli for d in CONSOLE.terms.daemon_scan_soft()))


limit_retry.configure(all_sessions=all_sessions, history_path=history_path, account_of=_limit_account_of, valid_id=valid_local_id, now=time.time,
                      sleep=time.sleep, send=lambda lid, text, cid: send_message(lid, text), auto_file=STATE / "limit_auto.json",
                      is_paid=ACCOUNTS.is_api, busy=_limit_busy)          # auto-continue never spends API credits: sessions on an api profile are skipped


def auto_behaviours():
    """GET /auto_behaviours: the EFFECTIVE state of every automatic behaviour the bridge runs (config default or the choice kept by the
    bridge), for the page's "Automatic behaviours are on" notice (web/autobehav.py turns it into the list). One unreadable part = None
    (the web server then marks the list partial: an unknown state is never shown as off).
    perm_auto_sessions = sessions whose effective permission mode is "auto" (a choice made on the page, or the default)."""
    import console_path
    out = {"permission_default": PERMISSION_DEFAULT, "auto_idle_s": console_path.AUTO_IDLE_SECONDS,
           "spawn_auto_allowed": bool(SPAWN_AUTO_ALLOWED), "spawn_cap": SPAWN_AUTO_MAX_PER_HOUR}
    try:        # the MCP tool set_session_account can move sessions between account profiles only when there are two or more
        out["session_account_tool"] = len(ACCOUNTS.names()) > 1
    except Exception:
        out["session_account_tool"] = False
    try:        # the duplicate-login guard acts only when there are two or more named subscription profiles to compare
        out["duplicate_login_guard"] = sum(1 for n in ACCOUNTS.names() if n != "default" and not ACCOUNTS.is_api(n)) > 1
    except Exception:
        out["duplicate_login_guard"] = False
    try:        # login watch: banner and push when a login ends; needs at least one subscription profile
        out["login_watch"] = any(not ACCOUNTS.is_api(n) for n in ACCOUNTS.names())
    except Exception:
        out["login_watch"] = False
    out["account_move_pending"] = len(getattr(CONSOLE, "account_move", {}) or {})
    for key, get in (("console_auto", lambda: bool(CONSOLE.auto)), ("spawn_mode", lambda: spawn_mode_get()[1]["mode"]),
                     ("limit_auto_continue", lambda: bool(limit_retry.auto_get()["enabled"])),
                     ("perm_auto_sessions", lambda: sum(1 for v in all_sessions().values() if v.get("perm") == "auto"))):
        try:
            out[key] = get()
        except Exception as e:
            blog.warn("auto_behaviours: %s unreadable (%s: %s)", key, type(e).__name__, e)
            out[key] = None
    return out


def _history_age(cli_id):
    """Seconds since the session's history file changed (None if unknown): a cheap pre-filter for auto-takeover."""
    path = history_path(cli_id)
    try:
        return time.time() - Path(path).stat().st_mtime if path else None
    except OSError:
        return None


def _history_size(cli_id):
    path = history_path(cli_id)
    try:
        return Path(path).stat().st_size if path else 0
    except OSError:
        return 0


CONSOLE.history_age = _history_age
CONSOLE.on_rollback_result = _on_rollback_result
assets.HEADERS = (HEADER, LEGACY_HEADER)
CONSOLE.history_size = _history_size
CONSOLE.history_path = history_path
CONSOLE.terms.projects = PROJECTS


# ------------------------------------------------------------------ deleting a session = moving it to a recoverable trash (trash.py)
from trash import Trash  # noqa: E402

# The trash lives under the bridge folder unless BRIDGE_TRASH_DIR ([bridge] trash_dir) says otherwise; entries in a previous trash folder stay
# listed / restorable until they have been moved. Moving across volumes = copy + verify (size, sha256) + remove (trash.py _move).
# Folders that can never be trashed (the trash refuses a session whose folder is one of these or contains one). BRIDGE_PROTECTED_PATHS adds more (os.pathsep-separated).
_PROTECTED = [str(USER_HOME)] + [x for x in (os.environ.get("SystemRoot"), os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)")) if x]     + ([] if os.name == "nt" else ["/usr", "/etc", "/bin", "/var"]) + [x for x in os.environ.get("BRIDGE_PROTECTED_PATHS", "").split(os.pathsep) if x.strip()]
TRASH = Trash(os.environ.get("BRIDGE_TRASH_DIR") or (BASE / "trash"), PROJECTS,
              _PROTECTED,
              [Path(__file__).resolve().parent, BASE], legacy_roots=[USER_HOME / ".claude" / "trash-interface"])


def _running_reasons(s):
    """Why the session cannot be deleted now: a list of texts (empty = nothing runs)."""
    _proc_cache["t"] = 0.0
    why = []
    lid, cid = s["local_id"], s.get("cli_id")
    if CONSOLE.is_locked(lid):
        why.append("it runs on the console of this interface (stop it first)")
    t = CONSOLE.terms.by_cli(max_age=0).get(cid)
    if t:
        why.append("it is open in a terminal (pid %s)" % t.get("pid"))
    d = {x["cli_id"]: x for x in CONSOLE.terms.daemon_scan(max_age=0) if x["cli_id"]}.get(cid)
    if d:
        why.append("the claude daemon hosts it (pid %s)" % d.get("pid"))
    pid = session_processes().get(cid)
    if pid and not t and not d and not CONSOLE.is_locked(lid):
        why.append("a Claude process (the app) runs it (pid %s)" % pid)
    return why


def _delete_context(local_id):
    sess = all_sessions()
    s = sess.get(local_id)
    if not s:
        return None, (404, {"error": "no such session"})
    path = history_path(s.get("cli_id"))
    if not path:
        return None, (404, {"error": "the session has no history file"})
    return (s, Path(path)), None


def delete_plan(local_id):
    ctx, err = _delete_context(local_id)
    if err:
        return err
    s, path = ctx
    others = [v.get("cwd") for k, v in all_sessions().items() if k != local_id and v.get("cwd")]
    ok, reason, kind = TRASH.folder_option(s.get("cwd"), s["cli_id"], others, path.parent)
    app_rec = s.get("source") == "app"
    return 200, {"local_id": local_id, "title": s["title"], "cwd": s.get("cwd"), "last_activity": s.get("last_activity"), "source": s.get("source"),
                 "transcript": str(path), "has_subfolder": (path.parent / s["cli_id"]).is_dir(), "running": _running_reasons(s),
                 "folder_allowed": ok, "folder_reason": reason, "folder_kind": kind, "app_record": app_rec,
                 "app_note": ("The Claude app keeps its own record of this session and will still list it; delete it in the app too "
                              "(its record cannot be edited safely while the app runs).") if app_rec else ""}


def delete_session(local_id, with_folder, meta):
    ctx, err = _delete_context(local_id)
    if err:
        return err
    s, path = ctx
    why = _running_reasons(s)
    if why:
        return 409, {"error": "cannot delete: " + "; ".join(why)}
    kind = None
    if with_folder:
        others = [v.get("cwd") for k, v in all_sessions().items() if k != local_id and v.get("cwd")]
        ok, reason, kind = TRASH.folder_option(s.get("cwd"), s["cli_id"], others, path.parent)
        if not ok:
            return 409, {"error": "the project folder cannot be deleted: " + reason}
    ov = session_overrides(local_id)
    try:
        man = TRASH.delete(s, path, bool(with_folder), {"meta": meta or None, "override": ov or None, "folder_kind": kind})
    except Exception as e:
        return 500, {"error": "moving to the trash failed (nothing was lost): %s" % e}
    with _lock:
        dele = read_json(DELETED_FILE, {})
        dele[local_id] = {"ts": time.time(), "trash_id": man["id"]}
        write_json(DELETED_FILE, dele)
        if ov:
            allov = session_overrides()
            metafile.meta_put(allov, local_id, {}, s.get("cli_id"))      # every alias of the session
            write_json(OVERRIDES_FILE, allov)
    _invalidate_sessions()
    return 200, {"ok": True, "trash_id": man["id"], "folder_removed": man["folder_removed"], "app_record": s.get("source") == "app"}


def trash_restore(entry_id):
    code, obj = TRASH.restore(entry_id)
    if code != 200:
        return code, obj
    man = obj["manifest"]
    with _lock:
        dele = read_json(DELETED_FILE, {})
        dele.pop(man.get("local_id"), None)
        write_json(DELETED_FILE, dele)
        ov = (man.get("extra") or {}).get("override")
        if ov:
            allov = session_overrides()
            metafile.meta_put(allov, man["local_id"], ov, man.get("cli_id"))
            write_json(OVERRIDES_FILE, allov)
    _invalidate_sessions()
    return 200, {"ok": True, "local_id": man.get("local_id"), "meta": (man.get("extra") or {}).get("meta"), "title": man.get("title")}


def trash_purge(entry_id, confirm):
    code, obj = TRASH.purge(entry_id, confirm)
    if code == 200:
        with _lock:                                     # the session is gone for good: its tombstone is no longer needed (an app record would show again)
            pass
    return code, obj


# ------------------------------------------------------------------ HTTP
_reserve = threading.local()      # .on = True in a thread that serves a connection above the slot limit: only /health is answered there
SLOW_REQUEST_S = float(os.environ.get("BRIDGE_SLOW_REQUEST_S", "2"))     # a request slower than this is logged at WARNING (route + ms)


class Handler(BaseHTTPRequestHandler):
    server_version = "PilothouseAI-bridge/0.1"
    # HTTP/1.1 keep-alive: with HTTP/1.0 every request was a new TCP connection that ended in TIME_WAIT (at ~2 calls/s from the page,
    # Windows ephemeral ports can run out). Every answer goes through _reply with a Content-Length, so a client may reuse the socket.
    # `timeout` is the idle limit of a kept connection (it also bounds a stalled body read); then the connection thread is released.
    protocol_version = "HTTP/1.1"
    timeout = float(os.environ.get("BRIDGE_KEEPALIVE_IDLE_S") or "30")
    _body_done = True
    _capture = None                                      # a list while a shared answer is computed: _reply stores (code, object) there instead of sending

    def setup(self):
        if getattr(_reserve, "on", False):
            self.timeout = 5                             # a reserve slot is for one quick question, not for an idle kept connection
        super().setup()

    def log_message(self, fmt, *args):
        sys.stderr.write("%s %s\n" % (time.strftime("%H:%M:%S"), fmt % args))

    def log_error(self, fmt, *args):
        if fmt.startswith("Request timed out"):         # an idle kept connection was closed: normal with keep-alive, not worth a log line
            return
        super().log_error(fmt, *args)

    def _begin(self):
        """Per request: a request body that the handler does not read (guard refusal, unknown path, oversized) would be taken for the start
        of the next request on a kept connection; _reply then closes the connection instead."""
        self._body_done = not (self.headers.get("Content-Length") not in (None, "", "0") or self.headers.get("Transfer-Encoding"))

    def _read_body(self, limit):
        n = int(self.headers.get("Content-Length") or 0)
        if n < 0 or self.headers.get("Transfer-Encoding"):
            raise ValueError("bad body length")
        raw = self.rfile.read(min(n, limit))
        self._body_done = n <= limit and len(raw) == n
        return raw

    def _reply(self, code, obj):
        if self._capture is not None:
            self._capture.append((code, obj))
            return
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"))

    def _send(self, code, body):
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if not self._body_done:
            self.send_header("Connection", "close")      # also sets close_connection
        self.end_headers()
        self.wfile.write(body)

    def _guard(self):
        host = (self.headers.get("Host") or "").lower()
        if host not in ("127.0.0.1:%d" % PORT, "localhost:%d" % PORT) or self.headers.get("Origin"):
            self._reply(403, {"error": "forbidden"})
            return False
        if urlparse(self.path).path != "/health":
            import hmac
            if not hmac.compare_digest(self.headers.get("X-Bridge-Token", "").encode("utf-8"), BRIDGE_TOKEN.encode("utf-8")):
                self._reply(403, {"error": "forbidden (bridge token)"})
                return False
        return True

    def _safe(self, fn):
        """Run a handler; any exception (MemoryError, OSError, a bug) is logged and answered, the server and the other requests go on.
        A request that takes longer than SLOW_REQUEST_S is logged at WARNING with its route and duration (the bridge stopped
        answering for minutes and nothing in the log said which route was slow)."""
        t0 = time.monotonic()
        try:
            fn()
        except (BrokenPipeError, ConnectionError, TimeoutError):
            pass                                           # the client went away
        except BaseException as e:
            if isinstance(e, (KeyboardInterrupt, SystemExit)):
                raise
            HEALTH["handler_errors"] += 1
            try:
                blog.error("handler %s %s failed: %s: %s", self.command, self.path.split("?")[0], type(e).__name__, e)
                self._reply(503 if isinstance(e, MemoryError) else 500, {"error": "%s: %s" % (type(e).__name__, str(e)[:200])})
            except BaseException:
                pass
        finally:
            dt = time.monotonic() - t0
            if dt > SLOW_REQUEST_S:
                try:
                    blog.warn("slow request: %s %s took %d ms", self.command, str(self.path).split("?")[0], int(dt * 1000))
                except BaseException:
                    pass

    def do_GET(self):
        self._begin()
        self._safe(self._get_shared)

    def do_POST(self):
        self._begin()
        if getattr(_reserve, "on", False):
            self.close_connection = True
            return self._safe(self._busy)
        try:
            self._safe(self._do_POST)
        finally:
            FLIGHTS.bump()                                 # whoever reads after this answer must not get a list computed before the change

    def _busy(self):
        HEALTH["rejected_busy"] += 1
        self._body_done = False                            # the body was not read: the connection is closed
        self._reply(503, {"error": "the bridge is busy", "busy": True})

    def _get_shared(self):
        """GET: identical overlapping reads share one computation, a request whose client has gone is not computed (loadguard.py)."""
        path = urlparse(self.path).path
        if getattr(_reserve, "on", False):
            self.close_connection = True
            if path != "/health":
                return self._busy()
            return self._reply(200, health_brief()) if self._guard() else None
        kind = loadguard.shared_kind(path)
        if kind is None:
            return self._do_GET()
        if not self._guard():
            return

        def compute():
            self._capture = got = []
            try:
                self._do_GET()
            finally:
                self._capture = None
            code, obj = got[0]
            return code, json.dumps(obj, ensure_ascii=False).encode("utf-8")
        res = FLIGHTS.run(kind, self.path, compute, lambda: loadguard.client_gone(self.connection))
        if res is None:
            self.close_connection = True
            return
        self._send(*res)

    def _do_GET(self):
        if not self._guard():
            return
        u = urlparse(self.path)
        if u.path == "/sessions":
            return self._reply(*sessions_list())
        m = re.fullmatch("/image_hints/(" + SID_PATH + ")", u.path)
        if m:
            return self._reply(*image_hints(m.group(1)))
        m = re.fullmatch("/assets/(" + SID_PATH + ")", u.path)
        if m and valid_local_id(m.group(1)):
            return self._reply(*session_assets(m.group(1)))
        m = re.fullmatch("/checklist/(" + SID_PATH + ")", u.path)
        if m and valid_local_id(m.group(1)):
            return self._reply(*session_checklist(m.group(1)))
        m = re.fullmatch("/terminal_plan/(" + SID_PATH + ")", u.path)
        if m and valid_local_id(m.group(1)):
            return self._reply(*terminal_plan(m.group(1)))
        m = re.fullmatch("/tool_image/(" + SID_PATH + ")", u.path)
        if m and valid_local_id(m.group(1)):
            return self._reply(*tool_image(m.group(1), (parse_qs(u.query).get("use") or [""])[0]))
        m = re.fullmatch("/thread/(" + SID_PATH + ")", u.path)
        if m:
            q = parse_qs(u.query)
            return self._reply(*thread(m.group(1), (q.get("limit") or ["100"])[0]))
        m = re.fullmatch(r"/session_settings/(set-[0-9]+-[0-9a-f]+)", u.path)
        if m:
            return self._reply(*session_settings_status(m.group(1)))
        m = re.fullmatch(r"/newsession/(new-[0-9]+-[0-9a-f]+)", u.path)
        if m:
            return self._reply(*new_session_status(m.group(1)))
        m = re.fullmatch("/bgtasks/(" + SID_PATH + ")", u.path)
        if m:
            return self._reply(*bgtasks(m.group(1)))
        m = re.fullmatch("/bgtask/(" + SID_PATH + ")/([0-9A-Za-z_.-]{1,80})", u.path)
        if m:
            return self._reply(*bgtask_detail(m.group(1), m.group(2)))
        m = re.fullmatch("/subagents/(" + SID_PATH + ")", u.path)
        if m:
            return self._reply(*subagents_list(m.group(1)))
        m = re.fullmatch("/subagent/(" + SID_PATH + ")/(agent-[0-9a-zA-Z]+)", u.path)
        if m:
            q = parse_qs(u.query)
            return self._reply(*subagent_thread(m.group(1), m.group(2), (q.get("limit") or ["100"])[0]))
        m = re.fullmatch("/session_delete_plan/(" + SID_PATH + ")", u.path)
        if m:
            return self._reply(*delete_plan(m.group(1)))
        if u.path == "/trash":
            return self._reply(200, {"entries": TRASH.listing(), "root": str(TRASH.root)})
        if u.path == "/spawn":
            return self._reply(*spawn_list())
        if u.path == "/spawn/mode":
            return self._reply(*spawn_mode_get())
        m = re.fullmatch("/iface/context/(" + SID_PATH + ")", u.path)
        if m:
            return self._reply(*iface_context(m.group(1)))
        if u.path == "/iface/info":
            return self._reply(200, {"relay_enabled": ACCOUNTS.relay_enabled()})
        m = re.fullmatch("/slash/(" + SID_PATH + ")", u.path)
        if m:
            return self._reply(*slash_list(m.group(1)))
        if u.path == "/search":
            sq = parse_qs(u.query)
            return self._reply(*search_sessions((sq.get("q") or [""])[0], only=((sq.get("session") or [""])[0] or None)))
        m = re.fullmatch("/console/precheck/(" + SID_PATH + ")", u.path)
        if m and valid_local_id(m.group(1)):
            return self._reply(*CONSOLE.precheck(m.group(1)))
        m = re.fullmatch("/console/events/(" + SID_PATH + ")", u.path)
        if m and valid_local_id(m.group(1)):
            return self._reply(*CONSOLE.events(m.group(1), (parse_qs(u.query).get("since") or ["0"])[0]))
        m = re.fullmatch("/console/status/(" + SID_PATH + ")", u.path)
        if m and valid_local_id(m.group(1)):
            return self._reply(*CONSOLE.status(m.group(1)))
        if u.path == "/console/terminals":
            return self._reply(*CONSOLE.terminals_listing())
        if u.path == "/mcp":
            return self._reply(*EXTRAS.mcp_list())
        if u.path == "/plugins":
            return self._reply(*EXTRAS.plugins_list())
        if u.path == "/plugins/available":
            return self._reply(*EXTRAS.plugins_available((parse_qs(u.query).get("q") or [""])[0][:80]))
        if u.path == "/accounts":
            q = parse_qs(u.query)
            return self._reply(200, ACCOUNTS.listing(with_status=(q.get("status") or ["1"])[0] != "0", fresh=(q.get("fresh") or ["0"])[0] == "1"))
        if u.path == "/accounts/stale":
            return self._reply(200, {"active": ACCOUNTS.active_name(), "stale": stale_for_page()})
        if u.path == "/accounts/pins_summary":
            return self._reply(200, pins_summary())
        if u.path == "/limits":
            return self._reply(*limits_snapshot())
        if u.path == "/limit_retry":
            return self._reply(200, limit_retry.page_listing())
        if u.path == "/auto_behaviours":
            return self._reply(200, auto_behaviours())
        if u.path == "/health":
            return self._reply(200, health_brief() if parse_qs(u.query).get("brief") else health_report())
        if u.path.startswith("/debug/") and os.environ.get("BRIDGE_DEBUG_FAULTS") == "1":      # test hooks, only when the env switch is set
            return self._reply(*debug_fault(u.path, parse_qs(u.query)))
        self._reply(404, {"error": "not found"})

    def _do_POST(self):
        if not self._guard():
            return
        path = urlparse(self.path).path
        if path in ("/mcp/add", "/mcp/remove") or path.startswith("/plugins/"):
            try:
                data = json.loads(self._read_body(20000).decode("utf-8") or "{}")
            except Exception:
                return self._reply(400, {"error": "bad json"})
            if path == "/mcp/add":
                return self._reply(*EXTRAS.mcp_add(data))
            if path == "/mcp/remove":
                return self._reply(*EXTRAS.mcp_remove(data.get("name")))
            return self._reply(*EXTRAS.plugin_action(path[len("/plugins/"):], data))
        m = re.fullmatch("/terminal/open/(" + SID_PATH + ")", path)
        if m and valid_local_id(m.group(1)):               # "Open in terminal": a visible terminal on the PC (accounts.py)
            self._read_body(1000)
            return self._reply(*terminal_open(m.group(1)))
        m = re.fullmatch(r"/accounts/([A-Za-z0-9][A-Za-z0-9_-]{0,31})/login", path)
        if m:                                              # "Sign in" / "Sign in again": a visible PowerShell window on the PC (accounts.py)
            self._read_body(1000)
            return self._reply(*ACCOUNTS.open_login_window(m.group(1)))
        if path in ("/accounts/add_api", "/accounts/api_key/set", "/accounts/api_key/remove", "/accounts/api_key/check"):
            try:                                           # the body may carry an API key: it is never echoed, logged or kept beyond this call
                data = json.loads(self._read_body(4000).decode("utf-8") or "{}")
                if not isinstance(data, dict):
                    raise ValueError
            except Exception:
                return self._reply(400, {"error": "bad json"})
            if path == "/accounts/add_api":
                return self._reply(*ACCOUNTS.add_api(data.get("name"), data.get("key")))
            if path == "/accounts/api_key/set":
                return self._reply(*ACCOUNTS.set_key(data.get("name"), data.get("key"), data.get("replace") is True))
            if path == "/accounts/api_key/remove":
                return self._reply(*ACCOUNTS.remove_key(data.get("name")))
            return self._reply(*ACCOUNTS.check_key(data.get("name")))
        if path in ("/accounts/add", "/accounts/kind", "/accounts/note", "/accounts/active", "/accounts/remove", "/accounts/install_tools", "/accounts/restart_running", "/settings"):
            try:
                data = json.loads(self._read_body(10000).decode("utf-8") or "{}")
            except Exception:
                return self._reply(400, {"error": "bad json"})
            if path == "/accounts/add":
                return self._reply(*ACCOUNTS.add(data.get("name"), "api" if data.get("kind") == "api" else "sub"))
            if path == "/accounts/kind":
                return self._reply(*ACCOUNTS.set_kind(str(data.get("name") or ""), str(data.get("kind") or "")))
            if path == "/accounts/note":
                return self._reply(*ACCOUNTS.set_note(str(data.get("name") or ""), data.get("note")))
            if path == "/accounts/active":
                return self._reply(*set_active_http(str(data.get("name") or ""), data.get("confirm") is True, who="page", move_all=data.get("move_all") is True))
            if path == "/accounts/install_tools":
                return self._reply(*ACCOUNTS.install_tools(str(data.get("name") or "")))
            if path == "/accounts/remove":
                return self._reply(*ACCOUNTS.remove(str(data.get("name") or "")))
            if path == "/accounts/restart_running":
                return self._reply(*restart_running_http(str(data.get("mode") or "now"), data.get("ids"), data.get("return_api") is True,
                                                         data.get("confirm") is True, who="page", move_all=data.get("move_all") is True))
            if "relay" in data:
                ACCOUNTS.set_relay(bool(data["relay"]))
            return self._reply(200, {"relay": ACCOUNTS.relay_enabled(), "active": ACCOUNTS.active_name()})
        if path not in ("/send", "/newsession", "/console/start", "/console/stop", "/console/approve", "/console/interrupt", "/console/auto", "/console/rollback", "/console/rollback_plan", "/console/rewind_undo", "/session_fork", "/console/cancel_pending", "/console/takeover", "/session_settings", "/session_perm", "/session_instructions", "/session_cwd", "/iface/send", "/pending", "/session_delete", "/trash/restore", "/trash/purge", "/spawn/create", "/spawn/decide", "/spawn/mode", "/session_account", "/limit_retry/send", "/limit_retry/auto"):
            return self._reply(404, {"error": "not found"})
        try:
            data = json.loads(self._read_body(100000).decode("utf-8"))
        except Exception:
            return self._reply(400, {"error": "bad json"})
        sid = data.get("session_id")
        if path == "/session_delete":
            if not valid_local_id(data.get("session_id")):
                return self._reply(400, {"error": "bad session id"})
            return self._reply(*delete_session(data["session_id"], bool(data.get("with_folder")), data.get("meta") if isinstance(data.get("meta"), dict) else None))
        if path == "/trash/restore":
            return self._reply(*trash_restore(str(data.get("id") or "")))
        if path == "/trash/purge":
            return self._reply(*trash_purge(str(data.get("id") or ""), data.get("confirm") is True))
        if path == "/session_fork":
            if not valid_local_id(sid):
                return self._reply(400, {"error": "bad session id"})
            return self._reply(*fork_session(sid, str(data.get("uuid") or ""), data.get("title")))
        if path == "/session_perm":
            return self._reply(*session_perm(sid, data.get("mode")))
        if path == "/session_instructions":
            return self._reply(*session_instructions(sid, data.get("no_instructions"), data.get("when_idle") is True))
        if path == "/session_cwd":
            return self._reply(*change_session_cwd(sid, data.get("cwd"), data.get("mkdir") is True, data.get("when_idle") is True))
        if path == "/session_account":
            return self._reply(*session_account(sid, data.get("account"), data.get("confirm") is True))
        if path == "/limit_retry/send":
            return self._reply(*limit_retry.send_batch(data.get("ids"), data.get("text")))
        if path == "/limit_retry/auto":
            return self._reply(*limit_retry.auto_set(data.get("enabled")))
        if path == "/session_settings":
            return self._reply(*session_settings(sid, data.get("model"), data.get("effort")))
        if path == "/newsession":
            return self._reply(*new_session_request(data.get("cwd"), data.get("prompt"), data.get("title"), data.get("no_instructions", False)))
        if path == "/spawn/create":
            return self._reply(*spawn_create(data))
        if path == "/spawn/decide":
            return self._reply(*spawn_decide(str(data.get("id") or ""), str(data.get("action") or ""), bool(data.get("mkdir"))))
        if path == "/spawn/mode":
            return self._reply(*spawn_mode_set(str(data.get("mode") or "")))
        if path == "/iface/send":
            return self._reply(*iface_send(data))
        if path == "/pending":
            return self._reply(*resolve_pending(sid, str(data.get("id") or ""), str(data.get("action") or "")))
        if path == "/send":
            return self._reply(*send_message(sid, data.get("text")))
        if not valid_local_id(sid):
            return self._reply(400, {"error": "bad session id"})
        if path == "/console/start":
            return self._reply(*CONSOLE.start(sid, bool(data.get("when_idle"))))
        if path == "/console/takeover":
            pid = data.get("pid")
            return self._reply(*CONSOLE.terminal_takeover(sid, str(data.get("mode") or "idle"), int(pid) if str(pid or "").isdigit() else None, bool(data.get("confirm"))))
        if path == "/console/cancel_pending":
            return self._reply(*CONSOLE.cancel_pending(sid))
        if path == "/console/stop":
            return self._reply(*CONSOLE.stop(sid))
        if path == "/console/interrupt":
            return self._reply(*CONSOLE.interrupt(sid))
        if path == "/console/rollback":
            return self._reply(*rollback(sid, str(data.get("uuid") or ""), data.get("text"), str(data.get("mode") or "after"), data.get("files") is True,
                                         data.get("force") is True))
        if path == "/console/rollback_plan":
            return self._reply(*rollback_plan(sid, str(data.get("uuid") or ""), str(data.get("mode") or "after")))
        if path == "/console/rewind_undo":
            return self._reply(*rewind_undo(sid, str(data.get("stamp") or "")))
        if path == "/console/auto":
            return self._reply(*CONSOLE.set_auto(sid, bool(data.get("on"))))
        return self._reply(*CONSOLE.approve(sid, str(data.get("request_id") or ""), bool(data.get("allow"))))


def read_stats():
    """{reader: bytes read from history files since start} of this module, forkdetect and the persistent read cache."""
    d = dict(READ_BYTES)
    for k, v in dict(forkdetect.READ_BYTES).items():
        d["fork_" + k] = v
    d.update(dict(readcache.READ_BYTES))       # cache_fill / cache_check / cache_db: what the persistent cache itself read
    return d


def health_brief():
    """GET /health?brief=1 (the watchdog) and every /health above the slot limit: counters in memory only, no lock, no disk."""
    return {"ok": True, "pid": os.getpid(), "uptime_s": int(time.time() - HEALTH["started"]), "threads": threading.active_count(), "shared": dict(FLIGHTS.stats),
            "server": {k: HEALTH[k] for k in ("server_restarts", "handler_errors", "accept_errors", "rejected_busy", "last_server_error")}}


def health_report():
    """GET /health (no token): liveness plus the guards. Counts only, no session data."""
    out = health_brief()
    try:
        out["hosts"] = CONSOLE.hosts_health()
    except Exception as e:
        out["hosts"] = {"error": "%s: %s" % (type(e).__name__, e)}
    ad = _app_data()
    out["app_data"] = {k: ad[k] for k in ("ok", "kind")}
    out["read_bytes"] = read_stats()                          # counters only (bytes read from transcripts per reader)
    out["read_cache"] = RC.stats() if RC is not None else None      # file count and database size; no paths
    out["sessions_builds"] = _sess_cache["builds"]       # no path here: /health needs no token (the path is in the token-guarded /sessions)
    out["disk"] = {"bridge_dir_free_mb": host_client.disk_free_mb(BASE), "log_ok": blog.status["ok"], "log_errors": blog.status["errors"],
                   "log_last_error": blog.status["last_error"]}
    return out


def debug_fault(path, q):
    """Test hooks (only with BRIDGE_DEBUG_FAULTS=1): /debug/memoryerror (handler raises MemoryError), /debug/oserror (handler raises OSError),
    /debug/accept_memoryerror (the next accept raises MemoryError), /debug/hang?s=N (the accept thread sleeps N seconds)."""
    if path == "/debug/memoryerror":
        raise MemoryError("simulated MemoryError in a handler")
    if path == "/debug/oserror":
        raise OSError(28, "No space left on device (simulated)")
    if path == "/debug/accept_memoryerror":
        FAULT["accept_memoryerror"] = 1
        return 200, {"armed": True}
    if path == "/debug/hang":
        FAULT["hang_accept_s"] = float((q.get("s") or ["60"])[0])
        return 200, {"armed": FAULT["hang_accept_s"]}
    return 404, {"error": "unknown debug hook"}


def _trim_caches():
    """Hard caps for the dictionaries that grow with the number of sessions / searches (called by the housekeeping thread every minute)."""
    for c, cap in ((_app_cache, 4000), (_cli_cache, 4000), (_ua_cache, 2000), (_ctx_cache, 2000), (_agent_stat_cache, 2000), (_search_cache, 50)):
        try:
            if len(c) > cap:
                c.clear()
        except Exception:
            pass


def serve_supervised(srv):
    """serve_forever in a loop: an exception in the accept loop (MemoryError, OSError ...) is logged and the loop starts again."""
    n = 0
    while True:
        try:
            srv.serve_forever(poll_interval=0.5)
            return
        except (KeyboardInterrupt, SystemExit):
            raise
        except BaseException as e:
            n += 1
            HEALTH["server_restarts"] += 1
            HEALTH["last_server_error"] = "%s: %s" % (type(e).__name__, str(e)[:160])
            try:
                blog.error("accept loop failed (#%d): %s: %s - restarting it", n, type(e).__name__, e)
            except BaseException:
                pass
            time.sleep(min(5.0, 0.5 * n))


def _already_running():
    """True when something on HOST:PORT already answers /health (a second service must not start)."""
    import urllib.request
    try:
        with urllib.request.urlopen("http://%s:%d/health?brief=1" % (HOST, PORT), timeout=3) as r:
            return r.status == 200
    except Exception:
        return False


HEALTH = {"started": time.time(), "server_restarts": 0, "handler_errors": 0, "accept_errors": 0, "rejected_busy": 0, "last_server_error": ""}
FAULT = {"accept_memoryerror": 0, "hang_accept_s": 0.0}      # test hooks (BRIDGE_DEBUG_FAULTS=1 only)
MAX_HANDLER_THREADS = int(os.environ.get("BRIDGE_MAX_THREADS", "96"))


class ExclusiveServer(ThreadingHTTPServer):
    """On Windows two sockets may listen on one port; SO_EXCLUSIVEADDRUSE forbids that (and SO_REUSEADDR is what allows it).
    Also: at most MAX_HANDLER_THREADS requests are handled at once (a flood answers 503 instead of exhausting memory / threads), a failure to
    start a thread (MemoryError, RuntimeError) drops that one connection only, and handler errors are logged in one line."""
    allow_reuse_address = False
    request_queue_size = 64
    _slots = threading.BoundedSemaphore(MAX_HANDLER_THREADS)
    _reserve_slots = threading.BoundedSemaphore(8)       # above the limit: threads that answer only /health (the watchdog must not take a full bridge for a dead one)

    def get_request(self):
        if FAULT["hang_accept_s"] > 0:                  # test: the accept thread is stuck (nothing is served until it ends)
            t, FAULT["hang_accept_s"] = FAULT["hang_accept_s"], 0.0
            time.sleep(t)
        if FAULT["accept_memoryerror"] > 0:
            FAULT["accept_memoryerror"] -= 1
            raise MemoryError("simulated MemoryError in the accept loop")
        return super().get_request()

    def process_request(self, request, client_address):
        if not self._slots.acquire(blocking=False):
            if self._reserve_slots.acquire(blocking=False):
                try:
                    threading.Thread(target=self._reserve_thread, args=(request, client_address), daemon=True).start()
                    return
                except BaseException:                       # no thread could be started: the raw 503 below
                    self._reserve_slots.release()
            HEALTH["rejected_busy"] += 1
            try:
                request.sendall(b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            except OSError:
                pass
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException as e:                      # no thread could be started
            self._slots.release()
            HEALTH["accept_errors"] += 1
            blog.error("could not start a handler thread: %s: %s", type(e).__name__, e)
            self.shutdown_request(request)

    def _reserve_thread(self, request, client_address):
        _reserve.on = True
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._reserve_slots.release()

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()

    def handle_error(self, request, client_address):
        HEALTH["handler_errors"] += 1
        e = sys.exc_info()[1]
        if not isinstance(e, (ConnectionError, TimeoutError)):
            blog.error("request from %s failed: %s: %s", client_address, type(e).__name__, e)

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


if __name__ == "__main__":
    if _already_running():
        sys.stderr.write("The PilothouseAI bridge is already running on http://%s:%d - not starting a second copy.\n" % (HOST, PORT))
        sys.exit(3)
    try:
        srv = ExclusiveServer((HOST, PORT), Handler)
    except OSError as e:
        sys.stderr.write("PilothouseAI bridge: port %d is in use (%s) - not starting.\n" % (PORT, e))
        sys.exit(3)
    blog.capture_streams()
    if loadguard.priority_enabled():                     # opt-in: [bridge] raise_priority = true
        loadguard.raise_priority(lambda m: blog.info("%s", m))
    blog.info("service starting: pid %d, port %d, base %s, python %s", os.getpid(), PORT, BASE, sys.executable)
    import atexit
    atexit.register(lambda: blog.info("service exiting: pid %d (console hosts and their claude processes keep running)", os.getpid()))
    sys.stderr.write("PilothouseAI bridge service on http://%s:%d (base %s)\n" % (HOST, PORT, BASE))
    def _prewarm():                      # fill the session caches before the first page load asks (the cold pass reads every history head)
        try:
            sessions_list()
        except Exception as e:
            sys.stderr.write("prewarm failed (%s)\n" % type(e).__name__)
    def _resume_spawns():                # create_session requests a previous bridge left mid-launch (their console host may have registered since)
        try:
            n = spawn_resume_orphans()
            if n:
                blog.warn("create_session: %d request(s) left mid-launch by the previous bridge were finished (their console host was running)", n)
        except Exception as e:
            blog.warn("create_session resume after restart failed: %s: %s", type(e).__name__, e)
    threading.Thread(target=_resume_spawns, daemon=True).start()
    threading.Thread(target=_prewarm, daemon=True).start()
    try:
        (STATE / "bridge.pid").write_text(str(os.getpid()), encoding="utf-8")      # for the watchdog (bridge_watchdog.py)
    except OSError:
        pass

    def _housekeeping():
        n = 0
        while True:
            time.sleep(60)
            _trim_caches()
            n += 1
            if RC is not None and n % 10 == 0:          # every 10 minutes: forget deleted transcripts, fold the log back, enforce the size limit
                try:
                    RC.prune()
                    blog.info("read stats: %s", json.dumps(read_stats(), sort_keys=True))
                except Exception as e:
                    blog.warn("read cache housekeeping failed: %s: %s", type(e).__name__, e)
            try:
                appdata.resolve(USER_HOME)                  # re-resolve the app data folder (a move is noticed and logged even when nobody asks)
            except Exception as e:
                blog.warn("app data check failed: %s: %s", type(e).__name__, e)
    threading.Thread(target=_housekeeping, daemon=True).start()

    def _limit_auto_loop():              # own thread: a tick can last minutes (consoles start one by one); with the switch Off it sends nothing
        while True:
            time.sleep(limit_retry.AUTO_POLL_S)
            try:
                limit_retry.auto_tick()
            except Exception as e:       # auto_tick never raises; this is the last net for the thread
                blog.error("limit auto-continue tick failed: %s: %s", type(e).__name__, e)
    threading.Thread(target=_limit_auto_loop, daemon=True).start()
    serve_supervised(srv)
