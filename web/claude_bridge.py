"""Bridge: PilothouseAI web UI -> Claude Code sessions through the PilothouseAI bridge service.
Every local session (app or CLI-only) is listed and written to through a console process of the service; the relay session
is a spare (Settings switch, OFF by default); account profiles are switched in Settings; titles / groups / archive of our own are kept in
claude_meta.json next to this file.

Talks to a FORK of a chosen Claude Code session (history copied, desktop session untouched).
Follow-up messages resume that fork, so the conversation keeps its context.
Safety: read-only built-in tools only (Read/Grep/Glob), no MCP servers, no file edits, no shell.
Cost: every message is billed to the Claude subscription; big sessions cost more per message (cached history).
"""
import asyncio
import math
import concurrent.futures
import base64
import hashlib
import ctypes
import json
import logging
import re
import os
import shutil
import subprocess
import threading
import time
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request, File, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, StrictBool



def _same_origin_only(request: Request):
    """server.py allows CORS from any origin; these endpoints run Claude, so a foreign web page must not call them."""
    origin = request.headers.get("origin")
    if origin:
        host = request.headers.get("host", "")
        if not bindguard.origin_is_own(origin, host):
            raise HTTPException(403, "cross-origin request refused")


router = APIRouter(dependencies=[Depends(_same_origin_only)])
import bindguard  # noqa: E402  (next to this file)
import claude_images  # noqa: E402  (next to this file; the server runs with this folder as the working directory)
import appdata  # noqa: E402  (where the Claude desktop app keeps its data: the folder has moved between app versions; same file as bridge/appdata.py)
import stt_engines  # noqa: E402  (is the local speech engine set up: one more automatic behaviour)
import autobehav  # noqa: E402  (the list of automatic behaviours that are on: the page notice)
import metafile  # noqa: E402  (race-safe read-modify-write of claude_meta.json / claude_live_prefs.json, shared with the bridge and the MCP tools)

HERE = Path(__file__).parent
USER_HOME = Path(os.environ.get("BRIDGE_USER_HOME") or Path.home())      # same knob as the bridge service
DATA = Path(os.environ.get("WEB_SIMPLE_DATA_DIR") or HERE)
STATE_FILE = DATA / "claude_bridge_state.json"
CLAUDE_HOME = Path(os.environ.get("CLAUDE_HOME", str(USER_HOME / ".claude")))
CLAUDE_EXE = os.environ.get("CLAUDE_EXE") or shutil.which("claude") or str(USER_HOME / ".local" / "bin" / "claude.exe")
MODELS = {"haiku", "sonnet", "opus"}
DEFAULT_MODEL = "sonnet"
TIMEOUT_SEC = 600
READ_ONLY_TOOLS = "Read,Grep,Glob"


# ============================================================ LIVE SESSIONS via the PilothouseAI bridge service (127.0.0.1:8786)
# The old "relay via files" block above is superseded by bridge/bridge_service.py;
# these routes only forward authenticated requests to that service.
import urllib.parse

import bridge_pool  # noqa: E402  (keep-alive sockets to the bridge: no new TCP connection per call)
import saver  # noqa: E402  (data saver: ETag / 304 and thread deltas of the polled answers)

BRIDGE_URL = os.environ.get("CLAUDE_BRIDGE_URL", "http://127.0.0.1:8786")
POOL = bridge_pool.BridgePool(BRIDGE_URL, stats_log=bridge_pool.STATS_LOG)


# Shared secret with the bridge service (security fix M2): the service creates this file in its state folder, we only read it.
def _default_bridge_dir():
    return Path.home() / ".pilothouseai" / "bridge"


_BRIDGE_DIR = Path(os.environ.get("BRIDGE_DIR") or _default_bridge_dir())
BRIDGE_TOKEN_FILE = os.environ.get("CLAUDE_BRIDGE_TOKEN_FILE") or str(_BRIDGE_DIR / "state" / "bridge_token.key")
_token_cache = {"v": "", "t": 0.0}


def _bridge_token():
    now = time.time()
    if not _token_cache["v"] or now - _token_cache["t"] > 30:
        try:
            _token_cache["v"] = open(BRIDGE_TOKEN_FILE, encoding="utf-8").read().strip()
        except Exception:
            _token_cache["v"] = ""
        _token_cache["t"] = now
    return _token_cache["v"]


MSG_DOWN = "Bridge not reachable (retrying…). If it lasts, run in the install folder: python run.py start bridge"
MSG_NOT_RESENT = "The connection to the bridge broke after the request was sent. It may have been delivered, so it was NOT sent again: look at the session before retrying."
MSG_SLOW = "The bridge did not answer in time. If this was a message it may still have been delivered: look at the bubble before sending it again."
MSG_BUSY = "The bridge is busy and did not answer in time (retrying…)."
MSG_TOKEN = "Bridge rejected the request (token mismatch) — restart the web server after the bridge."


def _is_refused(e):
    r = getattr(e, "reason", e)
    return isinstance(r, ConnectionRefusedError) or getattr(r, "winerror", None) == 10061


def _bridge_call(method, path, body=None, timeout=30):
    """-> (status, json). A bridge that is down or restarting (connection refused / lost) is retried (2 times, backoff 0.5 s / 1.5 s) before an error is
    returned. A bridge that is BUSY (no answer in time, 503) is not asked again here (a GET): three questions instead of one kept it busy,
    the page's next poll asks anyway;
    the error carries "bridge": "down" | "token" so the page shows a small status line instead of a toast. A POST is retried only when the
    connection was refused (the request never reached the bridge), so a slow answer can never send a message twice."""
    data = json.dumps(body).encode("utf-8") if body is not None else None
    last = (503, {"error": MSG_DOWN, "bridge": "down"})
    for attempt in range(3):
        retry = False
        try:
            status, raw = POOL.request(method, path, data, {"Content-Type": "application/json", "X-Bridge-Token": _bridge_token()}, timeout)
            if status < 400:
                return status, json.loads(raw.decode("utf-8"))
            try:
                obj = json.loads(raw.decode("utf-8"))
            except Exception:
                obj = {"error": "bridge service error"}
            if status == 403:
                _token_cache["t"] = 0.0                      # re-read the token file next time
                return 403, {"error": MSG_TOKEN, "bridge": "token"}
            if status in (502, 503, 504):
                last, retry = (status, dict(obj, bridge="down", error=MSG_BUSY)), method != "GET"      # a refused message was not taken: try it again
            else:
                return status, obj
        except bridge_pool.MaybeDeliveredError:            # never resent (a message could reach the session twice); the pool logged it
            return 502, {"error": MSG_NOT_RESENT}
        except Exception as e:                               # refused, timeout, reset: not reachable right now
            last = (503, {"error": MSG_DOWN, "bridge": "down"})
            retry = method == "GET" or _is_refused(e)
            if isinstance(getattr(e, "reason", e), TimeoutError):          # connected, but no answer: a POST may have been delivered
                return 504, ({"error": MSG_BUSY, "bridge": "down"} if method == "GET" else {"error": MSG_SLOW})
        if not retry or attempt == 2:
            return last
        time.sleep(0.5 if attempt == 0 else 1.5)
    return last


# Own threads for the calls to the bridge: the default pool has only cores + 4 threads, and calls waiting for a busy bridge starved everything else of the web
# server. 32 = the largest size Python itself gives a default pool; the threads only wait.
_BRIDGE_EXEC = concurrent.futures.ThreadPoolExecutor(32, thread_name_prefix="bridge-call")


def _bridge_async(*args):
    return asyncio.get_running_loop().run_in_executor(_BRIDGE_EXEC, _bridge_call, *args)


async def _bridge_forward(method, path, body=None):
    code, obj = await _bridge_async(method, path, body)
    if code != 200:
        raise HTTPException(code, obj.get("error", "bridge error"), headers=({"X-Bridge": obj["bridge"]} if obj.get("bridge") else None))
    return obj


async def _bridge_raw(method, path, body=None, timeout=300):
    """Like _bridge_forward but keeps the whole answer (also on errors) and allows slow CLI calls."""
    code, obj = await _bridge_async(method, path, body, timeout)
    return JSONResponse(status_code=code, content=obj, headers=({"X-Bridge": obj["bridge"]} if isinstance(obj, dict) and obj.get("bridge") else None))


class BridgeSendReq(BaseModel):
    session_id: str
    text: str


# Content-Security-Policy of the two chat pages (/ and /claude/live). The pages carry inline <script> blocks, inline event attributes and inline styles, so
# script-src and style-src keep 'unsafe-inline' (a strict script-src would need the pages rewritten); everything else is closed: nothing loads from another
# host (img / media / font / connect / frames / workers only from this server, pictures also from data: and blob:), no plug-ins, no <base>, no framing by others.
# form-action 'self': a form in injected HTML cannot send data to another host. X-DNS-Prefetch-Control: off (DNS_PREFETCH_OFF) stops the browser from resolving
# the host names of links in advance, which would be a data channel through DNS look-ups.
# A drawn Mermaid diagram therefore cannot make the browser request an outside address even if the SVG filter of mermaid_blocks.js missed something.
CHAT_PAGE_CSP = ("default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; media-src 'self' blob: data:; "
                 "font-src 'self' data:; connect-src 'self'; frame-src 'self'; worker-src 'self'; manifest-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'self'; form-action 'self'")
DNS_PREFETCH_OFF = {"X-DNS-Prefetch-Control": "off"}


@router.get("/claude/live")
async def claude_live_page():
    return FileResponse(HERE / "claude_live.html", media_type="text/html; charset=utf-8", headers={"Cache-Control": "no-store", "Content-Security-Policy": CHAT_PAGE_CSP, **DNS_PREFETCH_OFF})


# Sidebar groups of the CURRENT app account. The bridge service takes the first account it finds in the app config, which is
# the previous one after an account change: its groups were shown and every new session fell into "no group".
_groups_cache = {"t": 0.0, "value": None}


def _current_account_groups():
    """([{id, name}] in sidebar order, {local_id: group_id}) of the account whose session records changed last, or None."""
    now = time.time()
    if now - _groups_cache["t"] < 10:
        return _groups_cache["value"]
    value = None
    try:
        # The app's data folder has moved between app versions: appdata.py lists the candidates and takes the freshest one.
        root = appdata.find_app_sessions_dir(USER_HOME)
        records = list(root.glob("*/*/local_*.json"))
        newest = max(records, key=lambda x: x.stat().st_mtime)
        key = newest.parent.parent.name + "/" + newest.parent.name
        cfg = appdata.find_app_config(USER_HOME)
        e = (json.loads(cfg.read_text(encoding="utf-8")).get("preferences") or {}).get("epitaxyPrefs") or {}
        scope = (e.get("dframe-group-scopes") or {}).get(key)
        if scope:
            names = {g["id"]: g.get("name", "") for g in scope.get("groups", []) if isinstance(g, dict) and "id" in g}
            assign = {k[5:]: gid for k, gid in (scope.get("assignments") or {}).items() if k.startswith("code:")}
            all_sections = e.get("dframe-code-sections") or {}
            sections = (all_sections.get(key) or next(iter(all_sections.values()), {})).get("sections", [])
            ordered = [x["id"] for x in sorted((x for x in sections if x.get("kind") == "manual"), key=lambda x: x.get("order", 0))]
            value = ([{"id": g, "name": names[g]} for g in ordered + [g for g in names if g not in ordered] if g in names], assign)
    except Exception:
        value = None
    _groups_cache.update(t=now, value=value)
    return value


# ---- Our own titles / groups / archive (claude_meta.json): they win over what the app records say, and they are the only source for
# sessions that exist only as CLI history files. {"groups": [{"id","name"}], "sessions": {id: {"title","group","archived"}}} ----
META_FILE = DATA / "claude_meta.json"
_meta_lock = metafile.locked(META_FILE)      # threads of this server + the bridge service + the MCP tools of console sessions (other processes)


def _meta_load(strict=False):
    """strict=True for read-modify-write (inside `with _meta_lock`): a file that exists but cannot be read raises, so an unreadable file is
    never saved back as an empty one. strict=False (display) serves the last good copy instead."""
    return metafile.load(META_FILE, strict=strict)


def _meta_save(d):
    metafile.save(META_FILE, d)


def _apply_meta(sess: dict, meta: dict, app_known=False):
    """Own title / archive / group over the app's record. The group chosen on the page wins over the app's group, UNTIL the user changes the
    group of that session in the app: the entry remembers the app's group at the time of the choice ("group_app"); when the app's group is
    different now (app_known: the config was read; sess["group_id"] is the app's), the app's change is the newer decision and wins.
    Returns True in that case (the caller drops the stale page choice)."""
    m = (meta.get("sessions") or {}).get(sess.get("local_id")) or {}
    if m.get("title"):
        sess["title"] = m["title"]
    if m.get("archived") is not None:
        sess["archived"] = bool(m["archived"])
    if m.get("group"):
        if app_known and "group_app" in m and (sess.get("group_id") or "") != (m["group_app"] or ""):
            return True
        sess["group_id"] = m["group"]
    return False


def _drop_stale_groups(items):
    """items: {local_id: the app's group at the time of the check}. Removes the page's group choice of those sessions (see _apply_meta)."""
    try:
        with _meta_lock:
            d = _meta_load(strict=True)
            changed = False
            for lid, app_gid in items.items():
                m = d["sessions"].get(lid)
                if not isinstance(m, dict) or "group_app" not in m:
                    continue
                if (app_gid or "") == (m["group_app"] or ""):       # changed back in the meantime
                    continue
                for k in ("group", "group_by", "group_app"):
                    m.pop(k, None)
                changed = True
                if not m:
                    d["sessions"].pop(lid, None)
            if changed:
                _meta_save(d)
    except OSError:
        pass


def _merge_groups(obj, meta):
    """Group list = the app's groups + our own ones. An own group whose name equals an app group (an old duplicate made by typing a name)
    is folded into the app group; renames kept in meta["group_titles"] (app groups) or in the own group entry win over the app's name."""
    titles = meta.get("group_titles") or {}
    groups, by_name = [], {}
    for g in obj.get("groups", []):
        g = dict(g)
        g["source"] = "app"
        by_name[(g.get("name") or "").strip().lower()] = g["id"]      # the app's own name, even if a rename override hides it
        if titles.get(g["id"]):
            g["name"] = titles[g["id"]]
        groups.append(g)
    for g in groups:
        by_name.setdefault((g.get("name") or "").strip().lower(), g["id"])
    alias = {}
    for g in meta.get("groups", []):
        gid = g.get("id")
        if not gid or any(x["id"] == gid for x in groups):
            continue
        twin = by_name.get((g.get("name") or "").strip().lower())
        if twin:
            alias[gid] = twin
            continue
        groups.append({"id": gid, "name": g.get("name", ""), "source": "own"})
    return groups, alias


def _app_data_status(bridge_status):
    """{path, ok, warning, kind, message}: what this server sees of the app data folder; when it is fine but the bridge reports a problem,
    the bridge's wins. A problem without a message (older bridge) shows its own warning text, never a wrong "not found"."""
    try:
        own = appdata.status(USER_HOME)
    except Exception as e:
        own = {"path": None, "ok": False, "warning": "%s: %s" % (type(e).__name__, e), "message": None}
    if own.get("ok") and isinstance(bridge_status, dict) and bridge_status.get("ok") is False:
        own = {"path": bridge_status.get("path"), "ok": False, "warning": bridge_status.get("warning"), "kind": bridge_status.get("kind"),
               "message": bridge_status.get("message")}
    if not own.get("ok") and not own.get("message"):
        own["message"] = own.get("warning") or ("Claude app data problem (path %s)" % (own.get("path") or "none"))
    return {k: own.get(k) for k in ("path", "ok", "warning", "kind", "message")}


@router.get("/api/claude/bridge/sessions")
async def api_bridge_sessions(request: Request = None):
    obj = await _bridge_forward("GET", "/sessions")
    cur = await asyncio.to_thread(_current_account_groups)
    obj["app_data"] = await asyncio.to_thread(_app_data_status, obj.get("app_data"))
    if cur:
        obj["groups"] = cur[0]
        for s in obj.get("sessions", []):
            s["group_id"] = cur[1].get(s.get("local_id"))
    meta = await asyncio.to_thread(_meta_load)
    obj["groups"], alias = _merge_groups(obj, meta)
    stale = {}
    for s in obj.get("sessions", []):
        app_gid = s.get("group_id")
        if _apply_meta(s, meta, bool(cur)):
            stale[s.get("local_id")] = app_gid
    if stale:                                  # the user changed these sessions' group in the app after choosing one here: the app's change is final
        await asyncio.to_thread(_drop_stale_groups, stale)
    byid = {s.get("local_id"): s for s in obj.get("sessions", [])}
    seen, base = await asyncio.to_thread(_seen_state)
    for s in obj.get("sessions", []):         # veto on automatic hiding by the head rules (restart / copy / older): a session the user uses stays visible (the bridge already vetoed running / grouped-in-app / recent / approvals)
        if not (s.get("superseded_by") and s.get("superseded_rule") == "head"):
            continue
        own = (meta.get("sessions") or {}).get(s.get("local_id")) or {}
        why = ("own title or group set on the page" if (own.get("title") or own.get("group")) else
               "in a group" if s.get("group_id") else
               "unread output" if (s.get("last_activity") or 0) > seen.get(s.get("local_id"), base) else None)
        if why:
            s["superseded_vetoed"] = {"by": s["superseded_by"], "kind": s.get("superseded_kind"), "reason": why}
            keeper = byid.get(s["superseded_by"])
            if keeper and keeper.get("older_copies"):
                keeper["older_copies"] = [o for o in keeper["older_copies"] if o.get("local_id") != s["local_id"]] or None
                if keeper["older_copies"] is None:
                    keeper.pop("older_copies")
            s["superseded_by"], s["superseded_kind"], s["superseded_rule"] = None, None, None
    for s in obj.get("sessions", []):         # a kept session inherits the group / own title of its older copies (shown only, nothing is written)
        copies = sorted((byid[o["local_id"]] for o in s.get("older_copies", []) if o.get("local_id") in byid), key=lambda x: x.get("last_activity", 0), reverse=True)
        if not s.get("group_id"):
            s["group_id"] = next((c["group_id"] for c in copies if c.get("group_id")), None)
        if not ((meta.get("sessions") or {}).get(s.get("local_id")) or {}).get("title"):
            t = next((((meta.get("sessions") or {}).get(c["local_id"]) or {}).get("title") for c in copies if ((meta.get("sessions") or {}).get(c["local_id"]) or {}).get("title")), None)
            if t:
                s["title"] = t
    for s in obj.get("sessions", []):
        if s.get("group_id") in alias:
            s["group_id"] = alias[s["group_id"]]
    stop_seen = meta.get("stop_seen") if isinstance(meta.get("stop_seen"), dict) else {}
    for s in obj.get("sessions", []):         # unread = output newer than the last time ANY device had the session open (server-side, claude_meta.json "seen")
        s["unread"] = (s.get("last_activity") or 0) > seen.get(s.get("local_id"), base)
        # the blue "working" mark goes quiet once the session was opened after the running turn began (work_since from the bridge); a new turn lights it again
        ws = s.get("work_since")
        s["work_quiet"] = bool(s.get("working") and ws and seen.get(s.get("local_id"), base) >= ws)
        hit = s.get("limit_hit")          # the orange ring is hidden once "Mark all read" cleared THIS stop (or a later one)
        s["limit_seen"] = bool(hit and (stop_seen.get(s.get("local_id"), 0) or 0) >= (hit.get("ts") or 0) > 0)
    return saver.response(request, "sessions", obj)


def _seen_state():
    """-> ({local_id: time last seen}, baseline); the baseline is set once so old sessions do not all show a dot."""
    with _meta_lock:
        d = _meta_load(strict=True)
        if not isinstance(d.get("seen_baseline"), (int, float)):
            d["seen_baseline"] = time.time()
            _meta_save(d)
        return (d.get("seen") if isinstance(d.get("seen"), dict) else {}), d["seen_baseline"]


def _mark_seen(local_id):
    _seen_state()
    with _meta_lock:
        d = _meta_load(strict=True)
        seen = d.get("seen") if isinstance(d.get("seen"), dict) else {}
        seen[local_id] = time.time()
        if len(seen) > 5000:
            for k in sorted(seen, key=seen.get)[:1000]:
                seen.pop(k, None)
        d["seen"] = seen
        _meta_save(d)


@router.post("/api/claude/bridge/seen/{local_id}")
async def api_seen(local_id: str):
    if not _SESSION_ID_RE.fullmatch(local_id):
        raise HTTPException(400, "bad session id")
    await asyncio.to_thread(_mark_seen, local_id)
    return {"ok": True}


class SeenItem(BaseModel):
    id: str
    seen: bool = False                   # mark the answers as seen (the grey dot)
    upto: float | None = None            # seen only up to this time: keeps the blue "working" mark of a running turn
    stop_ts: float | None = None         # limit_hit.ts of the orange ring that was cleared; a LATER stop shows the ring again


class SeenGroupReq(BaseModel):
    items: list[SeenItem]


def _time_ok(v):
    """None, or a finite number of seconds, 0 or more (0 = "none", sent by the page for a quiet turn; NaN / infinity / negative values are refused)."""
    return v is None or (math.isfinite(v) and v >= 0)


def _mark_group_seen(items):
    """"Mark all read" of a group: one atomic write of claude_meta.json for all its sessions. Only the look changes: the bridge (retry list,
    auto-continue) does not read "stop_seen" and is told nothing."""
    _seen_state()
    now = time.time()
    with _meta_lock:
        d = _meta_load(strict=True)
        for name in ("seen", "stop_seen"):
            d[name] = d.get(name) if isinstance(d.get(name), dict) else {}
        for it in items:
            if it.seen:      # a time never moves back: an older value would bring a cleared mark back
                d["seen"][it.id] = max(d["seen"].get(it.id) or 0, min(now, it.upto) if it.upto else now)
            if it.stop_ts:
                d["stop_seen"][it.id] = max(d["stop_seen"].get(it.id) or 0, min(now, it.stop_ts))     # a mark can never lie in the future
        for name in ("seen", "stop_seen"):
            if len(d[name]) > 5000:
                for k in sorted(d[name], key=d[name].get)[:1000]:
                    d[name].pop(k, None)
        _meta_save(d)


@router.post("/api/claude/bridge/seen_group")
async def api_seen_group(req: SeenGroupReq):
    if len(req.items) > 2000 or not all(_SESSION_ID_RE.fullmatch(it.id) for it in req.items):
        raise HTTPException(400, "bad session list")
    if not all(_time_ok(v) for it in req.items for v in (it.upto, it.stop_ts)):
        raise HTTPException(400, "bad time value")
    await asyncio.to_thread(_mark_group_seen, req.items)
    return {"ok": True}


class MetaReq(BaseModel):
    title: str | None = None
    group_id: str | None = None         # id of an existing group (app or own); "" = no group of ours (the app's group, if any, shows again)
    group_name: str | None = None       # name of a group: an existing one (app or own) is reused, an unknown name creates an own group
    archived: bool | None = None


def _existing_groups(d):
    """Groups a session can be moved to: the app's current groups (their ids) and our own ones."""
    cur = _current_account_groups()
    app = [dict(g) for g in (cur[0] if cur else [])]
    titles = d.get("group_titles") or {}
    for g in app:
        if titles.get(g["id"]):
            g["name"] = titles[g["id"]]
    return app + [dict(g) for g in d.get("groups", []) if g.get("id") and not any(a["id"] == g["id"] for a in app)]


@router.put("/api/claude/bridge/meta/{local_id}")
async def api_meta_put(local_id: str, req: MetaReq):
    if not _SESSION_ID_RE.fullmatch(local_id):
        raise HTTPException(400, "bad session id")
    if req.group_id and not _GROUP_ID_RE.fullmatch(req.group_id):
        raise HTTPException(400, "bad group id")
    with _meta_lock:
        d = _meta_load(strict=True)
        cur = _current_account_groups()
        app_now = (cur[1].get(local_id) or "") if cur else None      # the app's group of this session right now (None: not readable)
        m = dict(d["sessions"].get(local_id) or {})

        def place(gid):                      # the user's explicit choice on the page: stronger than the app's group and than other sessions' set_group
            m["group"], m["group_by"] = gid, "page"
            if app_now is None:
                m.pop("group_app", None)
            else:
                m["group_app"] = app_now

        def unplace():
            for k in ("group", "group_by", "group_app"):
                m.pop(k, None)
        if req.title is not None:
            t = " ".join(req.title.split())[:120]
            if t:
                m["title"] = t
            else:
                m.pop("title", None)
        if req.group_id is not None:
            if not req.group_id:
                unplace()
            else:
                if not any(g["id"] == req.group_id for g in _existing_groups(d)):
                    raise HTTPException(404, "unknown group")
                place(req.group_id)
        elif req.group_name is not None:
            name = " ".join(req.group_name.split())[:60]
            if not name:
                unplace()
            else:
                g = metafile.find_group(_existing_groups(d), name, None, d.get("group_aliases"))   # current name or an old name of a renamed group
                if not g:
                    g = {"id": "m_" + uuid.uuid4().hex[:8], "name": name}
                    d["groups"].append(g)
                place(g["id"])
        if req.archived is not None:
            m["archived"] = bool(req.archived)
        if m:
            d["sessions"][local_id] = m
        else:
            d["sessions"].pop(local_id, None)
        _meta_save(d)
    return {"ok": True, "meta": m}


class GroupReq(BaseModel):
    name: str = ""


@router.put("/api/claude/bridge/group/{group_id}")
async def api_group_rename(group_id: str, req: GroupReq):
    """Rename a group. An own group is renamed in place; for an app group only an override title is stored here (the app's files are never written).
    An empty name removes the override of an app group."""
    if not _GROUP_ID_RE.fullmatch(group_id):
        raise HTTPException(400, "bad group id")
    name = " ".join(req.name.split())[:60]
    with _meta_lock:
        d = _meta_load(strict=True)
        own = next((g for g in d["groups"] if g.get("id") == group_id), None)
        # the old name is kept as an alias: create_session / set_group of a session that still uses the old name finds this group
        # instead of making a second one
        if own:
            if not name:
                raise HTTPException(400, "empty name")
            old = (d.get("group_titles") or {}).get(group_id) or own.get("name")
            own["aliases"] = metafile.add_group_alias(own.get("aliases"), old, name)
            if own.get("name") and own["name"] != old:
                own["aliases"] = metafile.add_group_alias(own["aliases"], own["name"], name)
            metafile.claim_group_names(d, group_id, [name, old, own.get("name")])
            own["name"] = name
            if not own["aliases"]:
                own.pop("aliases")
        else:
            cur = next((g for g in _existing_groups(d) if g["id"] == group_id), None)
            if not cur:
                raise HTTPException(404, "unknown group")
            titles = d.setdefault("group_titles", {})
            ga = d.setdefault("group_aliases", {})
            ga[group_id] = metafile.add_group_alias(ga.get(group_id), cur.get("name"), name or None)
            metafile.claim_group_names(d, group_id, [name, cur.get("name")])
            if not ga[group_id]:
                ga.pop(group_id)
            if name:
                titles[group_id] = name
            else:
                titles.pop(group_id, None)
        _meta_save(d)
    return {"ok": True}


# ---- Send (rule): EVERY session is written to through the bridge relay session, which also wakes sleeping
# sessions. Only a session that the user put on the console by hand ("Move to console") is written to through its console process.
# Nothing here ever starts a console job by itself. ----
_console_jobs: dict[str, dict] = {}      # kept only so that /thread keeps its shape; always empty now
_SESSION_ID_RE = re.compile(r"(local|cli)_[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_GROUP_ID_RE = re.compile(r"[A-Za-z0-9_.:-]{1,80}")         # ids of app groups (uuids) and own groups (m_<hex>)
_CLI_ID_RE = re.compile(r"[0-9a-f-]{36}")


@router.get("/api/claude/bridge/thread/{local_id}")
async def api_bridge_thread(local_id: str, limit: int = 100, delta: int = 0, request: Request = None):
    limit = max(10, min(limit, 1000))
    obj = await _bridge_forward("GET", "/thread/%s?limit=%d" % (local_id, limit))
    if isinstance(obj.get("session"), dict):
        _apply_meta(obj["session"], await asyncio.to_thread(_meta_load))
    now = time.time()
    for jid, job in list(_console_jobs.items()):
        keep = {"console_done": 15, "console_error": 600}.get(job["status"])
        if keep and job["done_at"] and now - job["done_at"] > keep:
            _console_jobs.pop(jid, None)
    shown = {i.get("text") for i in obj.get("items", []) if i.get("source") == "owner_page"}
    pending = obj.setdefault("pending", [])
    busy = False
    for job in _console_jobs.values():
        if job["to"] != local_id:
            continue
        busy = busy or job["status"] == "console_running"
        if job["status"] == "console_done" and job["text"] in shown:
            continue
        pending.append({"id": job["id"], "role": "owner", "text": job["text"], "ts": job["ts"], "bridge": True,
                        "status": job["status"], "delivery": job["delivery"]})
    obj["console_busy"] = busy

    def finish():
        # CPU work (image references of every item, two JSON passes for the ETag / delta) off the event loop: a 1000-item thread takes
        # long enough to hold up every other request otherwise
        for it in obj.get("items", []):
            paths = _image_paths(it.get("text") or "")
            if paths:
                it["images"] = paths
        # scope = session + window size: a page that asks for more history ("Show earlier") is another scope, its validators never mix
        return saver.response(request, "thread|%s|%d" % (local_id, limit), obj, bool(delta), saver.THREADS)
    return await asyncio.to_thread(finish)


_paths_cache = {}            # sha256 of an item text -> its image references (a pure function of the text); bounded, oldest out first
_paths_lock = threading.Lock()
_PATHS_CACHE_MAX = 20000     # about 20 windows of 1000 items; one entry is a hash and a short list


def _image_paths(text):
    if not text:
        return []
    key = hashlib.sha256(text.encode("utf-8", "replace")).digest()
    with _paths_lock:
        hit = _paths_cache.get(key)
    if hit is not None:
        return list(hit)
    paths = claude_images.extract_paths(text)
    with _paths_lock:
        _paths_cache[key] = tuple(paths)
        while len(_paths_cache) > _PATHS_CACHE_MAX:
            _paths_cache.pop(next(iter(_paths_cache)))
    return paths


# ---- Images mentioned in a session (inline thumbnails, gallery): served only from the session's folders, see claude_images.py ----
_cwd_cache = {"t": 0.0, "v": {}}


def _session_cwd(local_id):
    now = time.time()
    if now - _cwd_cache["t"] > 10:
        code, obj = _bridge_call("GET", "/sessions")
        if code == 200:
            _cwd_cache.update(t=now, v={s["local_id"]: s.get("cwd") for s in obj.get("sessions", [])})
    return _cwd_cache["v"].get(local_id, KeyError)


_hint_cache = {}      # session -> (time, [folders the transcript mentions]); asked from the bridge only when a relative image path is not found


def _session_hints(local_id):
    hit = _hint_cache.get(local_id)
    if hit and time.time() - hit[0] < 30:
        return hit[1]
    code, obj = _bridge_call("GET", "/image_hints/" + local_id)
    dirs = [d for d in (obj.get("dirs") or []) if isinstance(d, str)] if code == 200 and isinstance(obj, dict) else []
    if len(_hint_cache) > 200:
        _hint_cache.clear()
    _hint_cache[local_id] = (time.time(), dirs)
    return dirs


def _resolve_with_hints(session, cwd, path):
    """Under the session folder first; a relative path that is not there is looked for in the folders the session mentioned (claude_images)."""
    try:
        return claude_images.resolve_image(cwd, path)
    except claude_images.ImageError as e:
        if e.status != 404:
            raise
    return claude_images.resolve_image(cwd, path, _session_hints(session))


@router.get("/api/claude/bridge/image")
async def api_bridge_image(session: str, path: str, w: int = 0):
    if not _SESSION_ID_RE.fullmatch(session):
        raise HTTPException(400, "bad session id")
    cwd = await asyncio.to_thread(_session_cwd, session)
    if cwd is KeyError:
        raise HTTPException(404, "unknown session")
    try:
        real, mime = await asyncio.to_thread(_resolve_with_hints, session, cwd, path)
    except claude_images.ImageError as e:
        raise HTTPException(e.status, e.text)
    headers = {"Cache-Control": "private, max-age=300", "X-Content-Type-Options": "nosniff"}
    if mime == "image/svg+xml":
        headers["Content-Security-Policy"] = "sandbox; default-src 'none'; style-src 'unsafe-inline'; img-src data:"
    if w:
        t = await asyncio.to_thread(claude_images.thumbnail, real, mime, max(32, min(w, 1600)))
        if t:
            return FileResponse(t, media_type="image/webp", headers=headers)
    return FileResponse(real, media_type=mime, headers=headers)


_TOOLIMG_MAGIC = {"image/png": lambda b: b.startswith(b"\x89PNG\r\n\x1a\n"), "image/jpeg": lambda b: b.startswith(b"\xff\xd8\xff"),
                  "image/gif": lambda b: b[:6] in (b"GIF87a", b"GIF89a"), "image/webp": lambda b: b[:4] == b"RIFF" and b[8:12] == b"WEBP"}


@router.get("/api/claude/bridge/toolimage")
async def api_bridge_toolimage(session: str, use: str):
    """The picture a Read call returned to the model, taken from THIS session's transcript (shown when the file is gone or outside the allowed folders).
    No file path is involved: the bridge looks the tool call id up in the session's own transcript."""
    if not _SESSION_ID_RE.fullmatch(session):
        raise HTTPException(400, "bad session id")
    if not re.fullmatch(r"toolu_[A-Za-z0-9_-]{6,80}", use):
        raise HTTPException(400, "bad tool use id")
    code, obj = await asyncio.to_thread(_bridge_call, "GET", "/tool_image/%s?use=%s" % (session, urllib.parse.quote(use, safe="")), None, 120)
    if code != 200 or not isinstance(obj, dict):
        raise HTTPException(code if isinstance(code, int) and 400 <= code < 600 else 502, (obj.get("error") if isinstance(obj, dict) else None) or "bridge error")
    try:
        raw = base64.b64decode(obj.get("data") or "", validate=True)
    except ValueError:
        raise HTTPException(502, "the transcript copy is not valid base64")
    mime = obj.get("media_type")
    if mime not in _TOOLIMG_MAGIC or not raw or not _TOOLIMG_MAGIC[mime](raw):
        raise HTTPException(415, "not an image")          # the declared type must match the first bytes (same rule as the files: claude_images)
    return Response(content=raw, media_type=mime, headers={"Cache-Control": "private, max-age=300", "X-Content-Type-Options": "nosniff"})


@router.get("/api/claude/bridge/checklist/{local_id}")
async def api_bridge_checklist(local_id: str):
    """The Checklist tab: the session's STATUS*.md parsed into items and its last TodoWrite list (bridge/checklist.py). Read-only."""
    if not _SESSION_ID_RE.fullmatch(local_id):
        raise HTTPException(400, "bad session id")
    return await _bridge_forward("GET", "/checklist/" + local_id)


@router.get("/api/claude/bridge/assets/{local_id}")
async def api_bridge_assets(local_id: str):
    """Everything the side panel shows: images (each checked by the same rules as GET /image: session folder / git root / CLAUDE_IMAGE_ROOTS),
    file NAMES (listed as text only: this route opens no file), http(s) links and the session's command runs (read-only terminal view)."""
    if not _SESSION_ID_RE.fullmatch(local_id):
        raise HTTPException(400, "bad session id")
    obj = await _bridge_forward("GET", "/assets/" + local_id)
    cwd = obj.get("cwd")
    imgs, seen = [], set()
    for r in obj.get("images", [])[:200]:
        p = r.get("path")
        if not isinstance(p, str) or not p or p in seen:
            continue
        seen.add(p)
        try:
            real, _ = await asyncio.to_thread(_resolve_with_hints, local_id, cwd, p)
            imgs.append({"path": p, "ts": r.get("ts"), "src": r.get("src"), "ok": True, "size": os.path.getsize(real)})
        except claude_images.ImageError as e:
            imgs.append({"path": p, "ts": r.get("ts"), "src": r.get("src"), "ok": False, "reason": e.text})
        except OSError:                                      # removed / locked between the check and the size: one row, not a failed list
            imgs.append({"path": p, "ts": r.get("ts"), "src": r.get("src"), "ok": False, "reason": "unreadable"})
    files = [{"path": r.get("path"), "ts": r.get("ts"), "src": r.get("src"), "written": bool(r.get("written"))}
             for r in obj.get("files", [])[:200] if isinstance(r.get("path"), str)]
    links = [r for r in obj.get("links", [])[:200] if re.match(r"https?://", str(r.get("url") or ""), re.I)]
    return {"images": imgs, "files": files, "links": links, "commands": obj.get("commands", [])[:300], "partial": bool(obj.get("partial"))}


@router.get("/api/claude/bridge/images/{local_id}")
async def api_bridge_images(local_id: str):
    """Every image the session mentions (newest first, no duplicates), with whether the file can be shown."""
    if not _SESSION_ID_RE.fullmatch(local_id):
        raise HTTPException(400, "bad session id")
    obj = await _bridge_forward("GET", "/thread/%s?limit=1000" % local_id)
    cwd = (obj.get("session") or {}).get("cwd")
    seen, rows = set(), []
    for it in reversed(obj.get("items", [])):
        for p in claude_images.extract_paths(it.get("text") or ""):
            if p in seen:
                continue
            seen.add(p)
            try:
                real, _ = await asyncio.to_thread(_resolve_with_hints, local_id, cwd, p)
                rows.append({"path": p, "ts": it.get("ts"), "ok": True, "size": os.path.getsize(real)})
            except claude_images.ImageError as e:
                rows.append({"path": p, "ts": it.get("ts"), "ok": False, "reason": e.text})
    return {"images": rows[:300]}


# Shared static files of the pages: /ui/common.css and /ui/common.js (whitelisted names only).
_UI_FILES = {"fileview.js": "application/javascript; charset=utf-8", "common.css": "text/css; charset=utf-8", "scrollbars.css": "text/css; charset=utf-8", "common.js": "application/javascript; charset=utf-8", "composer.css": "text/css; charset=utf-8", "console.js": "application/javascript; charset=utf-8", "images.js": "application/javascript; charset=utf-8", "notify.js": "application/javascript; charset=utf-8", "search.js": "application/javascript; charset=utf-8", "slash.js": "application/javascript; charset=utf-8", "overflow.js": "application/javascript; charset=utf-8", "qr.js": "application/javascript; charset=utf-8", "limits.js": "application/javascript; charset=utf-8", "settings.js": "application/javascript; charset=utf-8", "settings.css": "text/css; charset=utf-8", "limitretry.js": "application/javascript; charset=utf-8", "panel.js": "application/javascript; charset=utf-8", "focus.js": "application/javascript; charset=utf-8", "dnd.js": "application/javascript; charset=utf-8", "mdview.js": "application/javascript; charset=utf-8", "fsclose.js": "application/javascript; charset=utf-8", "checklist.js": "application/javascript; charset=utf-8", "mermaid_blocks.js": "application/javascript; charset=utf-8", "mermaid.min.js": "application/javascript; charset=utf-8"}


@router.get("/ui/{name}")
async def ui_static(name: str):
    if name not in _UI_FILES:
        raise HTTPException(404, "not found")
    return FileResponse(HERE / "ui" / name, media_type=_UI_FILES[name], headers={"Cache-Control": "no-cache"})


# Test servers set BRIDGE_SEND_ALLOW=<local_id>[,<local_id>] so that "Send" can only reach the named test session(s).
_SEND_ALLOW = [x.strip() for x in os.environ.get("BRIDGE_SEND_ALLOW", "").split(",") if x.strip()]


def _test_server_refuses(what):
    """A TEST server (BRIDGE_SEND_ALLOW set) shares the real bridge: it must not change accounts, keys, sign-ins or automatic sends."""
    if _SEND_ALLOW:
        raise HTTPException(403, "this TEST server does not " + what)


@router.post("/api/claude/bridge/send")
async def api_bridge_send(req: BridgeSendReq):
    if _SEND_ALLOW and req.session_id not in _SEND_ALLOW:
        raise HTTPException(403, "this TEST server may only write to the allowed test session")
    if not _SESSION_ID_RE.fullmatch(req.session_id):
        raise HTTPException(400, "bad session id")
    text = req.text.strip()
    if not 1 <= len(text) <= 8000:
        raise HTTPException(400, "text must be 1..8000 characters")
    if (_meta_load().get("sessions", {}).get(req.session_id) or {}).get("archived"):
        raise HTTPException(409, "session is archived")
    # The service decides the route: the console process of the session (started when needed) or, only when the spare relay is switched
    # on in Settings, the relay session. A busy app process of the same session is never taken over (409).
    out = await _bridge_forward("POST", "/send", {"session_id": req.session_id, "text": text})
    await asyncio.to_thread(_mark_seen, req.session_id)       # the sender is looking at the session: his own message is not "unread" on his other devices
    return out


# ---- Real fork: a new session whose history is the original conversation up to (and including) one message ----
class ForkReq(BaseModel):
    session_id: str
    uuid: str
    title: str = ""
    group_id: str | None = None


@router.post("/api/claude/bridge/fork")
async def api_bridge_fork(req: ForkReq):
    if not _SESSION_ID_RE.fullmatch(req.session_id):
        raise HTTPException(400, "bad session id")
    if _SEND_ALLOW and req.session_id not in _SEND_ALLOW:
        raise HTTPException(403, "this TEST server may only drive the allowed test session")
    obj = await _bridge_forward("POST", "/session_fork", {"session_id": req.session_id, "uuid": req.uuid, "title": req.title})
    new_id = obj.get("session_id")
    if new_id:
        with _meta_lock:                               # own title and the same group as the original (the title is also written into the history file)
            d = _meta_load(strict=True)
            m = d["sessions"].setdefault(new_id, {})
            m["title"] = obj.get("title") or req.title
            if req.group_id and any(g["id"] == req.group_id for g in _existing_groups(d)):
                m["group"], m["group_by"] = req.group_id, "page"
            _meta_save(d)
    return obj


# ---- Model / effort of a session (on the console: at once; otherwise through the relay session) ----
class SettingsReq(BaseModel):
    session_id: str
    model: str = ""
    effort: str = ""


@router.post("/api/claude/bridge/session-settings")
async def api_session_settings(req: SettingsReq):
    _check_console_session(req.session_id)
    return await _bridge_forward("POST", "/session_settings", {"session_id": req.session_id, "model": req.model, "effort": req.effort})


# ---- create_session requests of sessions (interface MCP): the user approves or declines on the page; no expiry ----
class SpawnDecideReq(BaseModel):
    action: str
    mkdir: bool = False


@router.get("/api/claude/bridge/spawn")
async def api_spawn_list():
    return await _bridge_forward("GET", "/spawn")


# An approve may wait for a console host that registers late (bridge cap 90 s) plus the first message: the page must not give up before that.
SPAWN_DECIDE_TIMEOUT_S = 150


@router.post("/api/claude/bridge/spawn/{rid}")
async def api_spawn_decide(rid: str, req: SpawnDecideReq):
    if not re.fullmatch(r"sp-\d+-[0-9a-f]{6}", rid):
        raise HTTPException(400, "bad request id")
    return await _bridge_raw("POST", "/spawn/decide", {"id": rid, "action": req.action, "mkdir": req.mkdir}, SPAWN_DECIDE_TIMEOUT_S)


class SpawnModeReq(BaseModel):
    mode: str


@router.get("/api/claude/bridge/spawn-mode")
async def api_spawn_mode_get():
    return await _bridge_forward("GET", "/spawn/mode")


@router.post("/api/claude/bridge/spawn-mode")
async def api_spawn_mode_set(req: SpawnModeReq):
    if req.mode not in ("manual", "auto"):
        raise HTTPException(400, "mode must be manual or auto")
    return await _bridge_raw("POST", "/spawn/mode", {"mode": req.mode}, 30)


class PermReq(BaseModel):
    session_id: str
    mode: str


@router.post("/api/claude/bridge/session-perm")
async def api_session_perm(req: PermReq):
    _check_console_session(req.session_id)
    return await _bridge_forward("POST", "/session_perm", {"session_id": req.session_id, "mode": req.mode})


@router.get("/api/claude/bridge/session-settings/{mid}")
async def api_session_settings_status(mid: str):
    return await _bridge_forward("GET", "/session_settings/" + mid)


# ---- Connectors (MCP servers) and plugins of the ACTIVE account profile; all work is done by the claude CLI inside the bridge service ----
@router.get("/api/claude/bridge/mcp")
async def api_mcp_list():
    return await _bridge_raw("GET", "/mcp", None, 150)


@router.post("/api/claude/bridge/mcp/{action}")
async def api_mcp_action(action: str, request: Request):
    if action not in ("add", "remove"):
        raise HTTPException(404, "not found")
    return await _bridge_raw("POST", "/mcp/" + action, await request.json(), 90)


@router.get("/api/claude/bridge/plugins")
async def api_plugins_list():
    return await _bridge_raw("GET", "/plugins", None, 90)


@router.get("/api/claude/bridge/plugins-available")
async def api_plugins_available(q: str = ""):
    return await _bridge_raw("GET", "/plugins/available?q=" + urllib.parse.quote(q[:80]), None, 120)


@router.post("/api/claude/bridge/plugins/{action}")
async def api_plugins_action(action: str, request: Request):
    if action not in ("install", "uninstall", "enable", "disable", "marketplace_add", "marketplace_remove", "marketplace_update"):
        raise HTTPException(404, "not found")
    return await _bridge_raw("POST", "/plugins/" + action, await request.json(), 280)


# ---- Settings: relay switch (spare, OFF by default) and account profiles (all state lives in the bridge service) ----
class RelayReq(BaseModel):
    relay: bool


class AccountReq(BaseModel):
    name: str = ""
    kind: str = ""                    # add / kind: "api" = a paid API-credits profile, else a subscription one
    confirm: bool = False             # active: the user confirmed the switch of all sessions; restart_running + return_api: confirmed the api session list
    mode: str = ""                    # restart_running: "now" (default) or "when_idle"
    ids: list[str] | None = None      # restart_running: only these sessions
    return_api: bool = False          # restart_running: also return the sessions switched to an api profile to the active account
    move_all: bool = False            # active / restart_running: every session goes to the active account (their own subscription choices are removed first)


@router.get("/api/claude/bridge/settings")
async def api_settings_get(status: int = 1, fresh: int = 0):
    return await _bridge_forward("GET", "/accounts?status=%d&fresh=%d" % (1 if status else 0, 1 if fresh else 0))


@router.get("/api/claude/bridge/accounts-pins")
async def api_accounts_pins():
    """How many sessions carry their own account choice: {sub, api, dangling} (the switch confirmation names them)."""
    return await _bridge_forward("GET", "/accounts/pins_summary")


@router.get("/api/claude/bridge/accounts-stale")
async def api_accounts_stale():
    """Console processes that still run under another account than their target (after a switch)."""
    return await _bridge_forward("GET", "/accounts/stale")


@router.post("/api/claude/bridge/settings/relay")
async def api_settings_relay(req: RelayReq):
    return await _bridge_forward("POST", "/settings", {"relay": req.relay})


async def _key_body(request: Request, allowed):
    """JSON body of a request that may carry an API key. Read by hand (no pydantic model): a 422 validation answer would echo the submitted value.
    Only the listed fields go on to the bridge; nothing here logs the body, and the errors below never contain it."""
    raw = b""
    async for chunk in request.stream():                   # bounded: a key request is a few hundred bytes
        raw += chunk
        if len(raw) > 8000:
            raise HTTPException(413, "request too large")
    try:
        data = json.loads(raw.decode("utf-8") or "{}")
    except ValueError:                                     # also UnicodeDecodeError; the message never carries the body
        raise HTTPException(400, "bad json")
    if not isinstance(data, dict):
        raise HTTPException(400, "bad json")
    return {k: data[k] for k in allowed if k in data}


@router.post("/api/claude/bridge/accounts/note")
async def api_accounts_note(request: Request):
    """Settings -> Accounts -> "Key note" of an account: {name, note} (the bridge refuses over 120 characters)."""
    return await _bridge_raw("POST", "/accounts/note", await _key_body(request, ("name", "note")), 30)       # raw: the 400 body says why

@router.post("/api/claude/bridge/accounts/api-add")
async def api_accounts_api_add(request: Request):
    """Settings -> Accounts -> Add API account: {name, key} -> a kind=api profile with a key file (the bridge validates and writes it)."""
    _test_server_refuses("add accounts or API keys")
    return await _bridge_raw("POST", "/accounts/add_api", await _key_body(request, ("name", "key")), 120)


@router.post("/api/claude/bridge/accounts/api-key/{op}")
async def api_accounts_api_key(op: str, request: Request):
    """Set / replace / remove / check the API key of an api profile. POST + JSON body only: the key is never in a URL or query string."""
    if op not in ("set", "remove", "check"):
        raise HTTPException(404, "not found")
    _test_server_refuses("change or check API keys")
    return await _bridge_raw("POST", "/accounts/api_key/" + op, await _key_body(request, ("name", "key", "replace")), 60)


@router.post("/api/claude/bridge/accounts/{name}/login")
async def api_accounts_login(name: str):
    """"Sign in" / "Sign in again": the bridge opens a visible PowerShell window on the PC with the login command of that profile."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}", name):
        raise HTTPException(404, "not found")
    _test_server_refuses("open sign-in windows")
    return await _bridge_raw("POST", "/accounts/" + name + "/login", {}, 60)       # raw: the 409 body carries the command to copy


@router.post("/api/claude/bridge/accounts/{action}")
async def api_accounts_action(action: str, req: AccountReq | None = None):
    if action not in ("add", "kind", "active", "remove", "install_tools", "restart_running"):
        raise HTTPException(404, "not found")
    if action == "restart_running":
        _test_server_refuses("restart console processes")
    if action in ("add", "kind", "active", "remove"):
        _test_server_refuses("change accounts")
    body = {"name": req.name if req else ""}
    if action in ("add", "kind"):
        body["kind"] = "api" if (req and req.kind == "api") else "sub"
    if action == "active":
        body["confirm"] = bool(req and req.confirm)
        body["move_all"] = bool(req and req.move_all)
        return await _bridge_raw("POST", "/accounts/active", body, 60)          # raw: the 409 body carries the confirmation text
    if action == "restart_running":
        body.update(mode="when_idle" if (req and req.mode == "when_idle") else "now", ids=(req.ids if req and req.ids else None), move_all=bool(req and req.move_all))
        if req and req.return_api:
            body.update(return_api=True, confirm=bool(req.confirm))
            return await _bridge_raw("POST", "/accounts/" + action, body, 60)   # raw: the 409 body lists the api sessions for the confirm
    return await _bridge_forward("POST", "/accounts/" + action, body)


class AcctReq(BaseModel):
    session_id: str
    account: str = ""                 # "" = follow the active account; an api profile needs confirm=True
    confirm: bool = False


@router.post("/api/claude/bridge/session-account")
async def api_session_account(req: AcctReq):
    """Switch ONE session to another account profile (e.g. a paid API-credits one). 409 {needs_confirm, message} until confirm is true."""
    _test_server_refuses("switch the account of a session")
    _check_console_session(req.session_id)
    return await _bridge_raw("POST", "/session_account", {"session_id": req.session_id, "account": req.account, "confirm": req.confirm}, 60)


# ---- Usage limits per account and the sessions stopped by the limit ----
@router.get("/api/claude/bridge/limits")
async def api_limits():
    """Usage limit per account (read-only): the latest rate_limit_event windows the bridge saw."""
    return await _bridge_forward("GET", "/limits")


@router.get("/api/claude/bridge/limit-retry")
async def api_limit_retry_list():
    out = await _bridge_forward("GET", "/limit_retry")
    if _SEND_ALLOW:                                           # a TEST server only shows (and may only write to) its allowed sessions
        out = dict(out, items=[r for r in out.get("items", []) if r.get("local_id") in _SEND_ALLOW])
    return out


class LimitAutoReq(BaseModel):
    enabled: bool


@router.post("/api/claude/bridge/limit-retry/auto")
async def api_limit_auto(req: LimitAutoReq):
    """Switch "Auto-continue after the limit" On / Off (kept by the bridge; default Off unless [bridge] limit_auto_continue = true)."""
    _test_server_refuses("switch auto-continue")
    return await _bridge_forward("POST", "/limit_retry/auto", {"enabled": req.enabled})


class LimitRetryReq(BaseModel):
    ids: list[str]
    text: str = ""


@router.post("/api/claude/bridge/limit-retry/send")
async def api_limit_retry_send(req: LimitRetryReq):
    if _SEND_ALLOW and any(i not in _SEND_ALLOW for i in req.ids):
        raise HTTPException(403, "this TEST server may only write to the allowed test session")
    if not req.ids or not all(_SESSION_ID_RE.fullmatch(i) for i in req.ids):
        raise HTTPException(400, "bad session id")
    body = {"ids": req.ids}
    if req.text.strip():
        body["text"] = req.text.strip()
    return await _bridge_raw("POST", "/limit_retry/send", body, timeout=600)      # the batch pauses between sessions: slower than a single send


# ---- Page preferences shared by all devices of the user (order of the session groups on /claude/live) ----
PREFS_FILE = DATA / "claude_live_prefs.json"


class PrefsReq(BaseModel):
    group_order: list[str] = []
    base_rev: int | None = None           # revision the page based its change on; a different one = another tab / device saved in between (409)


_prefs_lock = metafile.locked(PREFS_FILE)          # every open page saves here: one writer at a time, atomic replace


def _prefs_clean(order):
    out = []
    for x in order:
        if isinstance(x, str) and x and x[:80] not in out:
            out.append(x[:80])
    return out[:200]


_DRIVE_PATH_RE = re.compile(r"[A-Za-z]:[\\/]")
_ISDIR_CACHE = {}                                  # folder -> (time, is a folder): GET /prefs is polled by every device, so the disk is asked at most once per 30 s per folder
_ISDIR_TTL = 30.0


def _folder_shape_ok(folder):
    """A default folder must be a plain local absolute path: a Windows drive path (C:\\x, C:/x) or a POSIX path with one leading slash, no ".." part, no NUL.
    UNC (\\\\host\\share), device (\\\\?\\, \\\\.\\) and //host/share forms are refused: asking the disk about them makes this computer open a network connection."""
    f = folder if isinstance(folder, str) else ""
    if not f or len(f) > 400 or "\x00" in f or ".." in f.replace("\\", "/").split("/"):
        return False
    return bool(_DRIVE_PATH_RE.match(f)) or (f.startswith("/") and f[1:2] not in ("/", "\\"))


def _isdir_cached(folder, fresh=False):
    now = time.monotonic()
    hit = _ISDIR_CACHE.get(folder)
    if hit and not fresh and now - hit[0] < _ISDIR_TTL:
        return hit[1]
    ok = os.path.isdir(folder)
    if len(_ISDIR_CACHE) >= 16:
        _ISDIR_CACHE.clear()
    _ISDIR_CACHE[folder] = (now, ok)
    return ok


def _prefs_get():
    d = metafile.load(PREFS_FILE, default={})
    rev = d.get("rev") if isinstance(d.get("rev"), int) else 0
    folder = d.get("default_folder") if isinstance(d.get("default_folder"), str) else ""
    return {"group_order": _prefs_clean(d.get("group_order", [])), "rev": rev,
            "default_folder": folder, "default_folder_exists": bool(folder) and _folder_shape_ok(folder) and _isdir_cached(folder)}


def _default_folder_put(folder):
    """The default folder of new sessions ("" = none), shared by every device. -> (http status, body). The folder is never created here."""
    folder = str(folder or "").strip()
    if folder and not _folder_shape_ok(folder):
        return 400, {"error": "the folder must be an absolute local path on a drive (C:\\...) or a POSIX path; network and device paths are not accepted"}
    if folder and not _isdir_cached(folder, fresh=True):
        return 400, {"error": "the folder is not on the disk: " + folder}
    with _prefs_lock:
        d = metafile.load(PREFS_FILE, strict=True, default={})
        metafile.save(PREFS_FILE, dict(d, default_folder=folder), indent=None)
    return 200, {"ok": True, "default_folder": folder}


def _prefs_put(req):
    """-> (http status, body). A save based on an older revision is refused with the current state, so two tabs never overwrite each other."""
    order = _prefs_clean(req.group_order)
    with _prefs_lock:
        d = metafile.load(PREFS_FILE, strict=True, default={})
        rev = d.get("rev") if isinstance(d.get("rev"), int) else 0
        if req.base_rev is not None and req.base_rev != rev:
            return 409, {"error": "The group order was changed on another device or tab", "conflict": True,
                         "group_order": _prefs_clean(d.get("group_order", [])), "rev": rev}
        if _prefs_clean(d.get("group_order", [])) != order:
            rev += 1
            metafile.save(PREFS_FILE, dict(d, group_order=order, rev=rev), indent=None)
    return 200, {"ok": True, "group_order": order, "rev": rev}


@router.get("/api/claude/bridge/prefs")
async def api_prefs_get():
    return await asyncio.to_thread(_prefs_get)


@router.put("/api/claude/bridge/prefs")
async def api_prefs_put(req: PrefsReq):
    code, body = await asyncio.to_thread(_prefs_put, req)
    return JSONResponse(status_code=code, content=body)


class DefaultFolderReq(BaseModel):
    folder: str = ""


# its own address: a PUT of /prefs with no group_order would empty the order of the groups
@router.put("/api/claude/bridge/prefs/default-folder")
async def api_default_folder_put(req: DefaultFolderReq):
    code, body = await asyncio.to_thread(_default_folder_put, req.folder)
    return JSONResponse(status_code=code, content=body)


# ---- Full console mode of the bridge service: talk to a long-lived process, permission cards, stop, give back (all logic is in the service) ----
_CONSOLE_CHANGING = {"pausing", "waiting_idle", "stopping_app", "starting_console", "returning", "handing_over"}


class ConsoleReq(BaseModel):
    session_id: str
    request_id: str = ""
    allow: bool = False
    on: bool = False
    uuid: str = ""
    text: str = ""
    when_idle: bool = False
    mode: str = "idle"
    pid: int = 0
    confirm: bool = False
    files: bool = False          # rollback: also restore the files this session edited after the point (never files it did not edit)
    force: bool = False          # rollback: overwrite own files that changed outside Claude since its last edit
    stamp: str = ""              # rewind_undo: which file backup to put back


def _check_console_session(session_id: str):
    if not _SESSION_ID_RE.fullmatch(session_id):
        raise HTTPException(400, "bad session id")
    if _SEND_ALLOW and session_id not in _SEND_ALLOW:
        raise HTTPException(403, "this TEST server may only drive the allowed test session")


# ---- Deleting a session = moving it to the bridge service's trash (never a permanent deletion here) ----
@router.get("/api/claude/bridge/session-delete-plan/{local_id}")
async def api_delete_plan(local_id: str):
    _check_console_session(local_id)
    return await _bridge_forward("GET", "/session_delete_plan/" + local_id)


class DeleteReq(BaseModel):
    session_id: str
    with_folder: bool = False


@router.post("/api/claude/bridge/session-delete")
async def api_session_delete(req: DeleteReq):
    _check_console_session(req.session_id)
    with _meta_lock:
        meta = dict((_meta_load().get("sessions") or {}).get(req.session_id) or {})
    obj = await _bridge_forward("POST", "/session_delete", {"session_id": req.session_id, "with_folder": req.with_folder, "meta": meta or None})
    with _meta_lock:                                  # the files are in the trash now: drop our own title / group / archive entry (kept in the manifest)
        d = _meta_load(strict=True)
        if d["sessions"].pop(req.session_id, None) is not None:
            _meta_save(d)
    return obj


@router.get("/api/claude/bridge/trash")
async def api_trash_list():
    return await _bridge_forward("GET", "/trash")


class TrashReq(BaseModel):
    id: str
    confirm: bool = False


@router.post("/api/claude/bridge/trash/restore")
async def api_trash_restore(req: TrashReq):
    obj = await _bridge_forward("POST", "/trash/restore", {"id": req.id})
    if obj.get("meta") and obj.get("local_id"):
        with _meta_lock:
            d = _meta_load(strict=True)
            d["sessions"][obj["local_id"]] = obj["meta"]
            _meta_save(d)
    return obj


@router.post("/api/claude/bridge/trash/purge")
async def api_trash_purge(req: TrashReq):
    if req.confirm is not True:
        raise HTTPException(400, "permanent deletion needs an explicit confirmation")
    return await _bridge_forward("POST", "/trash/purge", {"id": req.id, "confirm": True})


@router.get("/api/claude/bridge/console/status/{local_id}")
async def api_console_status(local_id: str):
    if not _SESSION_ID_RE.fullmatch(local_id):
        raise HTTPException(400, "bad session id")
    return await _bridge_forward("GET", "/console/status/" + local_id)


# The model list of the session selector comes from config.toml ([claude] models -> CLAUDE_MODELS, a JSON list of "id" or "id=Label").
# The default uses the CLI's own aliases, which always mean the newest model of each family, so the list never goes stale.
DEFAULT_MODELS = [["opus", "Opus (newest)"], ["sonnet", "Sonnet (newest)"], ["haiku", "Haiku (newest)"]]
# The ids the bridge accepts for a session model (bridge_service.MODEL_PATTERN, same text): a full claude-* id or a CLI alias, optional [1m].
MODEL_PATTERN = r"(?:claude-[a-z0-9.\-]{3,40}|fable|opus|sonnet|haiku)(?:\[1m\])?"
_MODEL_RE = re.compile(MODEL_PATTERN)
_log = logging.getLogger("pilothouse.claude_bridge")


def parse_models(raw):
    """CLAUDE_MODELS (JSON list of "id" / "id=Label" strings) -> [[id, label], ...]; anything unusable -> the default list."""
    try:
        items = json.loads(raw) if raw and raw.strip() else []
    except ValueError:
        items = []
    out, seen = [], set()
    for x in items if isinstance(items, list) else []:
        mid, _, label = str(x).partition("=")
        mid, label = mid.strip(), label.strip()
        if not _MODEL_RE.fullmatch(mid):                    # the bridge would refuse it ("bad model id"): not offered
            if mid:
                _log.warning("[claude] models: %r is not a model id the bridge accepts (claude-<name>, fable, opus, sonnet or haiku, optional [1m]); skipped", mid[:80])
            continue
        if mid not in seen:
            seen.add(mid)
            out.append([mid, (label or mid)[:60]])
    return out or [list(m) for m in DEFAULT_MODELS]


def claude_models_enabled():
    """True when the model list is really read from the docs page: [claude] models_from_docs is on and no explicit model list is set (autobehav notice)."""
    import claude_models
    try:
        explicit = bool(json.loads(os.environ.get("CLAUDE_MODELS", "") or "[]"))
    except ValueError:
        explicit = False
    return claude_models.enabled() and not explicit


def selector_models():
    """The selector list: [claude] models when set; else the CLI aliases (always the newest of each family). Only when the owner switched
    `[claude] models_from_docs` on (and `models` is empty) the full ids read from the public Anthropic docs page (24 h cache, static fallback,
    claude_models.py) follow the aliases."""
    raw = os.environ.get("CLAUDE_MODELS", "")
    out = parse_models(raw)
    try:
        explicit = bool(json.loads(raw)) if raw and raw.strip() else False
    except ValueError:
        explicit = False
    import claude_models
    if explicit or not claude_models.enabled():
        return out
    try:
        have = {m[0] for m in out}
        for mid, label in claude_models.get_models()["models"]:
            if mid not in have and _MODEL_RE.fullmatch(mid):
                out.append([mid, str(label)[:60]])
    except Exception:
        pass                                              # the aliases stay
    return out


@router.get("/api/claude/bridge/models")
async def api_bridge_models():
    """Models offered in the session selector of the Claude page (config: [claude] models, optionally [claude] models_from_docs)."""
    # plus the page defaults of the data saver ([web] data_saver, images_on_tap): the page reads them once at load, like the model list
    ds = os.environ.get("WEB_DATA_SAVER", "auto").strip().lower()
    tap = os.environ.get("WEB_IMAGES_ON_TAP", "phone").strip().lower()
    return {"models": selector_models(),
            "data_saver": ds if ds in ("auto", "on", "off") else "auto",
            "images_on_tap": tap if tap in ("phone", "always", "never") else "phone"}


@router.get("/api/claude/bridge/auto-behaviours")
async def api_auto_behaviours():
    """Automatic behaviours that are ON (bridge state + [web] data_saver) for the page notice; behind the login like every /api/ path.
    "partial": true = the bridge did not answer or could not read a part ("unknown" names them): the list holds only what is known; the
    page shows it with a note, never stores an acknowledgement for it and asks again later."""
    code, obj = await asyncio.to_thread(_bridge_call, "GET", "/auto_behaviours")
    b = obj if code == 200 and isinstance(obj, dict) else None
    lst = autobehav.items(b, os.environ.get("WEB_DATA_SAVER", "auto"), stt_engines.tinyasr_configured(), claude_models_enabled())
    unknown = autobehav.unreadable(b)
    return {"items": lst, "hash": autobehav.digest(lst), "partial": bool(unknown), "unknown": unknown}


@router.get("/api/claude/bridge/slash/{local_id}")
async def api_bridge_slash(local_id: str):
    """Slash commands offered for the composer of this session (names from the console process' init line, command/skill files, built-ins)."""
    if not _SESSION_ID_RE.fullmatch(local_id):
        raise HTTPException(400, "bad session id")
    return await _bridge_forward("GET", "/slash/" + local_id)


@router.get("/api/claude/bridge/search")
async def api_bridge_search(q: str = "", session: str = ""):
    if not 2 <= len(q.strip()) <= 100:
        raise HTTPException(400, "query must be 2..100 characters")
    if session and not _SESSION_ID_RE.fullmatch(session):
        raise HTTPException(400, "bad session id")
    obj = await _bridge_forward("GET", "/search?q=" + urllib.parse.quote(q.strip()) + ("&session=" + urllib.parse.quote(session) if session else ""))
    meta = await asyncio.to_thread(_meta_load)
    for r in obj.get("results", []):
        _apply_meta(r, meta)
    return obj


@router.get("/api/claude/bridge/console/precheck/{local_id}")
async def api_console_precheck(local_id: str):
    if not _SESSION_ID_RE.fullmatch(local_id):
        raise HTTPException(400, "bad session id")
    return await _bridge_forward("GET", "/console/precheck/" + local_id)


@router.get("/api/claude/bridge/console/events/{local_id}")
async def api_console_events(local_id: str, since: int = 0):
    if not _SESSION_ID_RE.fullmatch(local_id):
        raise HTTPException(400, "bad session id")
    return await _bridge_forward("GET", "/console/events/%s?since=%d" % (local_id, max(0, since)))


class PendingReq(BaseModel):
    session_id: str
    id: str
    action: str


@router.post("/api/claude/bridge/pending")
async def api_pending_action(req: PendingReq):
    """A message stuck waiting for the relay: resend through the console route, or discard it."""
    _check_console_session(req.session_id)
    if req.action not in ("resend", "discard"):
        raise HTTPException(400, "action must be resend or discard")
    return await _bridge_forward("POST", "/pending", {"session_id": req.session_id, "id": req.id, "action": req.action})


@router.post("/api/claude/bridge/console/{action}")
async def api_console_action(action: str, req: ConsoleReq):
    if action not in ("start", "stop", "interrupt", "approve", "auto", "rollback", "rollback_plan", "rewind_undo", "cancel_pending", "takeover"):
        raise HTTPException(404, "not found")
    _check_console_session(req.session_id)
    body = {"session_id": req.session_id}
    if action == "approve":
        body.update(request_id=req.request_id, allow=req.allow)
    if action == "auto":
        body.update(on=req.on)
    if action in ("rollback", "rollback_plan"):
        body.update(uuid=req.uuid, mode="before" if req.mode == "before" else "after")
    if action == "rollback":
        body.update(text=req.text, files=req.files, force=req.force)
    if action == "rewind_undo":
        body.update(stamp=req.stamp)
    if action == "start":
        body.update(when_idle=req.when_idle)
    if action == "takeover":
        body.update(mode=req.mode, pid=req.pid or None, confirm=req.confirm)
    return await _bridge_forward("POST", "/console/" + action, body)


# ---- Working folder of a session and "Open in terminal" (the bridge checks the folder; the terminal command is built from its own session record) ----
class CwdReq(BaseModel):
    session_id: str
    cwd: str
    mkdir: bool = False
    when_idle: bool = False


@router.post("/api/claude/bridge/session-cwd")
async def api_session_cwd(req: CwdReq):
    _check_console_session(req.session_id)
    _cwd_cache["t"] = 0.0                                   # the next lookup of the session folder (images) sees the new one
    return await _bridge_raw("POST", "/session_cwd", {"session_id": req.session_id, "cwd": req.cwd, "mkdir": req.mkdir, "when_idle": req.when_idle}, 60)


@router.get("/api/claude/bridge/terminal-plan/{local_id}")
async def api_terminal_plan(local_id: str):
    if not _SESSION_ID_RE.fullmatch(local_id):
        raise HTTPException(400, "bad session id")
    return await _bridge_forward("GET", "/terminal_plan/" + local_id)


@router.post("/api/claude/bridge/terminal-open/{local_id}")
async def api_terminal_open(local_id: str):
    _check_console_session(local_id)
    _test_server_refuses("open terminal windows")
    return await _bridge_raw("POST", "/terminal/open/" + local_id, {}, 90)       # raw: the 409 / 400 body carries the command to copy


# ---- New session: the bridge relay creates a chip in the app, the user clicks it. Test servers set BRIDGE_NEWSESSION_DRY=1: nothing is forwarded. ----
_NEWSESSION_DRY = os.environ.get("BRIDGE_NEWSESSION_DRY") == "1"


class InstrReq(BaseModel):
    session_id: str
    no_instructions: StrictBool
    when_idle: bool = False


@router.post("/api/claude/bridge/session-instructions")
async def api_session_instructions(req: InstrReq):
    """"Without instructions" on / off for ONE session (bridge: /session_instructions). Raw answer: the 409 {can_when_idle} body reaches the page."""
    _check_console_session(req.session_id)
    return await _bridge_raw("POST", "/session_instructions", {"session_id": req.session_id, "no_instructions": req.no_instructions, "when_idle": req.when_idle}, 60)


class NewSessionReq(BaseModel):
    cwd: str
    prompt: str
    title: str = ""
    no_instructions: StrictBool = False
    group_id: str = ""                  # group chosen in the "New session" window: an existing one ...
    group_name: str = ""                # ... or the name of a new one
    save_default: StrictBool | None = None      # the box "default folder": True = store cwd, False = remove the default, None = leave it


async def _new_session_extras(req, obj):
    """The group and the default folder are stored by the SAME request that created the session, so closing the page right after
    "Create" loses nothing. A failure here never undoes the session: the answer says what was not stored and why."""
    if req.group_id or req.group_name.strip():
        sid = obj.get("session_id")
        obj["group_set"] = False
        if not sid:
            obj["group_error"] = "relay"                # the session does not exist yet: the page sets the group when it appears
        else:
            try:
                body = MetaReq(group_id=req.group_id) if req.group_id else MetaReq(group_name=req.group_name)
                await api_meta_put(sid, body)           # the same store as "Move to a group"
                obj["group_set"] = True
            except HTTPException as e:
                obj["group_error"] = str(e.detail)
            except Exception as e:
                obj["group_error"] = "%s: %s" % (type(e).__name__, e)
    if req.save_default is not None:
        try:
            code, body = await asyncio.to_thread(_default_folder_put, req.cwd if req.save_default else "")
        except Exception as e:
            code, body = 500, {"error": "%s: %s" % (type(e).__name__, e)}
        obj["default_saved"] = code == 200
        if code != 200:
            obj["default_error"] = body.get("error", "")
    return obj


@router.post("/api/claude/bridge/newsession")
async def api_bridge_newsession(req: NewSessionReq):
    if _NEWSESSION_DRY:
        if not req.prompt.strip() or not req.cwd.strip():
            raise HTTPException(400, "folder and first message are required")
        return {"ok": True, "id": "new-%d-dry000" % int(time.time()), "created_after": int(time.time()), "dry": True, "no_instructions": req.no_instructions}
    body = {"cwd": req.cwd, "prompt": req.prompt, "title": req.title}
    if req.no_instructions:
        # an older bridge would ignore the field and start the session WITH instructions: ask first
        if not (await _bridge_forward("GET", "/sessions")).get("instructions_switch"):
            raise HTTPException(409, "the bridge cannot start a session without instructions yet (restart it after the update): nothing was created")
        body["no_instructions"] = True
    obj = await _bridge_forward("POST", "/newsession", body)
    return await _new_session_extras(req, obj)


@router.get("/api/claude/bridge/newsession/{mid}")
async def api_bridge_newsession_status(mid: str):
    if _NEWSESSION_DRY:
        return {"id": mid, "state": "queued", "dry": True}
    return await _bridge_forward("GET", "/newsession/" + mid)


# ---- Subagents of a session (read-only view of Claude Code's own transcripts) ----
@router.get("/api/claude/bridge/subagents/{local_id}")
async def api_bridge_subagents(local_id: str):
    return await _bridge_forward("GET", "/subagents/" + local_id)


@router.get("/api/claude/bridge/bgtasks/{local_id}")
async def api_bridge_bgtasks(local_id: str):
    return await _bridge_forward("GET", "/bgtasks/" + local_id)


@router.get("/api/claude/bridge/bgtask/{local_id}/{task_id}")
async def api_bridge_bgtask(local_id: str, task_id: str):
    return await _bridge_forward("GET", "/bgtask/%s/%s" % (local_id, task_id))


@router.get("/api/claude/bridge/subagent/{local_id}/{agent_id}")
async def api_bridge_subagent(local_id: str, agent_id: str, limit: int = 100):
    return await _bridge_forward("GET", "/subagent/%s/%s?limit=%d" % (local_id, agent_id, max(10, min(limit, 1000))))


# ---- File attachments: saved into the bridge folder, the full path is added to the message so the session can Read it ----
UPLOAD_DIR = Path(os.environ.get("CLAUDE_BRIDGE_UPLOADS") or (_BRIDGE_DIR / "uploads"))
MAX_UPLOAD = 25 * 1024 * 1024


@router.post("/api/claude/bridge/upload")
async def api_bridge_upload(file: UploadFile = File(...)):
    data = await file.read()
    if len(data) > MAX_UPLOAD:
        raise HTTPException(413, "file is larger than 25 MB")
    name = re.sub(r"[^A-Za-z0-9._-]", "_", os.path.basename(file.filename or "file"))[:80] or "file"
    day = UPLOAD_DIR / time.strftime("%Y-%m-%d")
    day.mkdir(parents=True, exist_ok=True)
    path = day / (uuid.uuid4().hex[:8] + "_" + name)
    path.write_bytes(data)
    return {"ok": True, "path": str(path), "name": name, "size": len(data)}


# ---- Big attachments (up to 1 GB): sent in parts, written straight to disk (no multipart: Starlette would spool it to the system TEMP) ----
MAX_UPLOAD_BIG = 1024 * 1024 * 1024
UPLOAD_CHUNK = 8 * 1024 * 1024
UPLOAD_CHUNK_MAX = 16 * 1024 * 1024
UPLOAD_MIN_FREE = 5 * 1024 * 1024 * 1024
UPLOAD_IDLE = 30 * 60
UPLOAD_MAX_OPEN = 64               # uploads in progress at the same time (a message with 19 attachments is the largest normal case)
UPLOAD_SWEEP_EVERY = 5 * 60        # seconds between two sweeps of abandoned uploads, independent of new uploads
PART_SUFFIX = ".~part"             # "~" is not in the set a sanitised file name keeps ([A-Za-z0-9._-]), so a finished file can never end like this
_uploads = {}            # id -> {path, part, name, size, received, t, busy}
_uploads_lock = threading.Lock()


def _upload_drop(uid):
    u = _uploads.pop(uid, None)
    if u:
        try:
            os.remove(u["part"])
        except OSError:
            pass


def _upload_sweep():
    now = time.time()
    for uid in [k for k, v in _uploads.items() if now - v["t"] > UPLOAD_IDLE and not v["busy"]]:
        _upload_drop(uid)
    known = {v["part"] for v in _uploads.values()}
    try:                                      # .part files a restarted server forgot
        for p in UPLOAD_DIR.glob("*/*" + PART_SUFFIX):
            if str(p) not in known and now - p.stat().st_mtime > UPLOAD_IDLE:
                p.unlink()
    except OSError:
        pass


_sweeper = {"task": None, "loop": None}


async def _upload_sweeper():
    """Runs on the event loop (the same thread that changes _uploads) every UPLOAD_SWEEP_EVERY seconds, so an abandoned upload and its partial file
    do not wait for somebody to start the next upload."""
    while True:
        await asyncio.sleep(UPLOAD_SWEEP_EVERY)
        try:
            with _uploads_lock:
                _upload_sweep()
        except Exception as e:
            print("upload sweep failed: %s" % type(e).__name__, flush=True)


def _upload_sweeper_start():
    loop = asyncio.get_running_loop()
    t = _sweeper["task"]
    if t is None or t.done() or _sweeper["loop"] is not loop:
        _sweeper["task"], _sweeper["loop"] = loop.create_task(_upload_sweeper()), loop


class _UploadStart(BaseModel):
    name: str = "file"
    size: int


@router.post("/api/claude/bridge/upload/start")
async def api_bridge_upload_start(body: _UploadStart):
    # async on purpose: start, part and finish all touch _uploads on the event-loop thread, with no await between a check and the change it guards
    size = body.size
    if size <= 0:
        raise HTTPException(400, "file is empty")
    if size > MAX_UPLOAD_BIG:
        raise HTTPException(413, "file is larger than 1 GB")
    with _uploads_lock:
        _upload_sweep()
        if len(_uploads) >= UPLOAD_MAX_OPEN:
            raise HTTPException(429, "too many uploads in progress (%d at most); wait until the running ones are finished" % UPLOAD_MAX_OPEN)
        # disk space is guarded below (the unreceived bytes of every upload in progress are reserved)
        UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
        reserved = sum(u["size"] - u["received"] for u in _uploads.values())
        if shutil.disk_usage(str(UPLOAD_DIR)).free - reserved - size < UPLOAD_MIN_FREE:
            raise HTTPException(507, "not enough free disk space on the server for this file (5 GB must stay free)")
        name = re.sub(r"[^A-Za-z0-9._-]", "_", os.path.basename(body.name or "file"))[:80] or "file"
        day = UPLOAD_DIR / time.strftime("%Y-%m-%d")
        day.mkdir(parents=True, exist_ok=True)
        path = day / (uuid.uuid4().hex[:8] + "_" + name)
        part = str(path) + PART_SUFFIX
        open(part, "wb").close()
        uid = uuid.uuid4().hex
        _uploads[uid] = {"path": str(path), "part": part, "name": name, "size": size, "received": 0, "t": time.time(), "busy": False}
    _upload_sweeper_start()
    return {"id": uid, "chunk": UPLOAD_CHUNK}


def _upload_write(f, data):
    f.write(data)


@router.put("/api/claude/bridge/upload/{uid}")
async def api_bridge_upload_chunk(uid: str, request: Request, offset: int = 0):
    from starlette.concurrency import run_in_threadpool
    u = _uploads.get(uid)
    if not u:
        raise HTTPException(404, "unknown upload")
    if u["busy"]:
        raise HTTPException(409, detail="a part of this upload is already being written")
    if offset != u["received"]:
        return JSONResponse({"detail": "wrong offset", "received": u["received"]}, status_code=409)
    u["busy"] = True
    n = 0
    try:
        f = await run_in_threadpool(open, u["part"], "r+b")
        try:
            await run_in_threadpool(f.seek, offset)
            async for piece in request.stream():
                if not piece:
                    continue
                n += len(piece)
                if n > UPLOAD_CHUNK_MAX or offset + n > u["size"]:
                    raise HTTPException(400, "part is too large")
                await run_in_threadpool(_upload_write, f, piece)
            await run_in_threadpool(f.flush)
        except BaseException:
            try:
                await run_in_threadpool(f.truncate, offset)
            except Exception:
                pass
            raise
        finally:
            await run_in_threadpool(f.close)
        u["received"] = offset + n
        u["t"] = time.time()
    finally:
        u["busy"] = False
    return {"received": u["received"]}


@router.post("/api/claude/bridge/upload/{uid}/finish")
async def api_bridge_upload_finish(uid: str):
    # no await below: the busy check, the removal from _uploads and the rename cannot interleave with a part being started
    u = _uploads.get(uid)
    if not u:
        raise HTTPException(404, "unknown upload")
    if u["busy"]:
        raise HTTPException(409, "a part of this upload is still being written")
    if u["received"] != u["size"]:
        return JSONResponse({"detail": "upload is not complete", "received": u["received"]}, status_code=409)
    with _uploads_lock:
        if _uploads.pop(uid, None) is None:
            raise HTTPException(404, "unknown upload")
    os.replace(u["part"], u["path"])
    return {"ok": True, "path": u["path"], "name": u["name"], "size": u["size"]}
