"""Tiny stdio MCP server "interface" for console sessions of the PilothouseAI bridge (stdlib only).

Gives a console claude.exe the few session tools the desktop app normally provides: list_sessions, send_message, read_session,
set_group, rename_session, create_session, set_session_model, and my_context (the bridge's context estimate of a session).
It talks to the bridge on 127.0.0.1 with the bridge token (read from a file, never printed).
Env set by the bridge when it launches the console:
  IFACE_CALLER      local id of the session this process belongs to
  IFACE_URL         bridge base url, e.g. http://127.0.0.1:8786
  IFACE_TOKEN_FILE  path of the bridge token file
  IFACE_META_FILE   claude_meta.json of the web interface (interface groups / titles)
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request
import uuid

import metafile  # race-safe claude_meta.json access shared with the web page and the bridge service (metafile.py, next to this file)

URL = os.environ.get("IFACE_URL", "http://127.0.0.1:8786").rstrip("/")
if os.environ.get("IFACE_DEBUG_FILE"):          # test aid: which env names does Claude Code pass to a stdio MCP server (names only, never values)?
    with open(os.environ["IFACE_DEBUG_FILE"], "a", encoding="utf-8") as _f:
        _f.write(json.dumps({"pid": os.getpid(), "ppid": os.getppid(), "env_names": sorted(os.environ), "argv": sys.argv}) + "\n")
CALLER = os.environ.get("IFACE_CALLER", "")
CALLER_SOURCE = "IFACE_CALLER" if CALLER else "none"      # where caller_id() got the id: IFACE_CALLER / CLAUDE_CODE_SESSION_ID / ancestor pid / none
_caller_done = False
META = os.environ.get("IFACE_META_FILE", "")
MAXMSG = 8000
UUID_RE = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
NOTE = " (interface groups/titles, not the app sidebar)"

TOOLS = [
    {"name": "list_sessions", "description": "List sessions",
     "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}, "group": {"type": "string"}, "limit": {"type": "integer"}}}},
    {"name": "send_message", "description": "Message another session. wake=auto (default): a console that runs the session gets the text; a session that is open in the desktop app (used there in the last 15 min) gets it in the mailbox only (NOT injected into the app); any other (sleeping) session is started / resumed on the console and gets it. wake=now: same as auto. wake=later: mailbox only, nothing is started. The answer names the branch taken and why.",
     "inputSchema": {"type": "object", "properties": {"session_id": {"type": "string"}, "message": {"type": "string"}, "wake": {"type": "string", "enum": ["auto", "now", "later"]}, "urgent": {"type": "boolean"}}, "required": ["session_id", "message"]}},
    {"name": "my_context", "description": "Context size of THIS session (the calling one) as the bridge estimates it, the same number send_message reports as \"target context ~Nk\". Optional session_id asks about another session.",
     "inputSchema": {"type": "object", "properties": {"session_id": {"type": "string"}}}},
    {"name": "read_session", "description": "Last messages of a session",
     "inputSchema": {"type": "object", "properties": {"session_id": {"type": "string"}, "limit": {"type": "integer"}}, "required": ["session_id"]}},
    {"name": "set_group", "description": "Set interface group. The name must be an existing group (current or old name); an old name of your own group means your group. An existing group with no live (non-archived) session is refused unless create=true (then it is used as it is, no duplicate). An unknown name is refused while you are in a group, unless create=true (then a new group is made).",
     "inputSchema": {"type": "object", "properties": {"session_id": {"type": "string"}, "group": {"type": "string"}, "create": {"type": "boolean", "description": "Default false. true = use the named group even if it has no live session, and make a new group when no group has this name."}}, "required": ["session_id", "group"]}},
    {"name": "rename_session", "description": "Set interface title",
     "inputSchema": {"type": "object", "properties": {"session_id": {"type": "string"}, "title": {"type": "string"}}, "required": ["session_id", "title"]}},
    {"name": "create_session", "description": "Ask the owner to create a session (needs the owner's approval unless the owner switched new sessions to Auto-approve). The new session INHERITS your account profile: unless you pass `account`, it starts on the account your session is pinned to (a session that follows the common account gets a child that follows it too). Your effort level is inherited ONLY with successor=true (a lead's successor at handover); otherwise the profile default is used unless you pass `effort`. A paid (API) pin is inherited and logged; a paid child always waits for the owner's approval. The new session goes into YOUR group by default. An explicit group name is used only if that group exists and has live (non-archived) sessions; otherwise the session goes into your group (create_session has no create option: use set_group(..., create=true) afterwards to move it into an empty or new group).",
     "inputSchema": {"type": "object", "properties": {"title": {"type": "string"}, "cwd": {"type": "string"}, "prompt": {"type": "string"}, "model": {"type": "string"}, "effort": {"type": "string", "description": "Optional: low / medium / high / xhigh / max. Default: the profile default; with successor=true, your own session's effort. An explicit value always wins."}, "successor": {"type": "boolean", "description": "REQUIRED: true = this new session is YOUR successor (you hand over your role to it; it gets your effort); false = a child/executor/helper/analyst (gets the default effort). Your account is inherited either way."}, "group": {"type": "string", "description": "Optional. Default: your own group. An explicit name is honoured only if that group exists with live sessions; else your group is used."}, "account": {"type": "string", "description": "Optional. Default: inherited from your session (its account pin; no pin = the new session follows the common account like you). \"active\" = the common account explicitly; or the name of an existing account profile."}}, "required": ["title", "cwd", "prompt", "successor"]}},
    {"name": "set_session_model", "description": "Set model/effort of a session",
     "inputSchema": {"type": "object", "properties": {"session_id": {"type": "string"}, "model": {"type": "string"}, "effort": {"type": "string"}}, "required": ["session_id", "model"]}},
    {"name": "set_session_account", "description": "Move an EXISTING session, or every live member of a group, to another Claude account (profile name as the bridge knows it; \"active\" = follow the common account again). Give exactly one of session_id or group. The session journal/history is kept. A running console restarts under the new account: an idle one at once, a busy one after its current work (never cut). With group: one call per live (non-archived) member; the calling session is skipped (restarting yourself would cut this answer) unless it is the only target; stops after 3 failures in a row; the answer lists every session and the ok/failed total. A paid / API account is refused: only the owner can move a session there, by hand on the page.",
     "inputSchema": {"type": "object", "properties": {"session_id": {"type": "string"}, "group": {"type": "string", "description": "Group name (current or old name). Exactly one of session_id / group."}, "account": {"type": "string"}}, "required": ["account"]}},
]


def _token():
    with open(os.environ["IFACE_TOKEN_FILE"], encoding="utf-8") as f:
        return f.read().strip()


def bridge(method, path, body=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(URL + path, data=data, method=method,
                                 headers={"X-Bridge-Token": _token(), "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.status, json.loads(r.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode("utf-8"))
        except Exception:
            return e.code, {"error": "HTTP %d" % e.code}
    except Exception as e:
        return 0, {"error": "bridge unreachable: %s" % e}


def meta_load(strict=False):
    """strict=True (inside metafile.locked, before a save): a file that exists but cannot be read raises; it is never treated as an
    empty one and saved over. strict=False (read-only listing): the last good copy or an empty state."""
    return metafile.load(META, strict=strict)


def meta_save(d):
    metafile.save(META, d)


def ago(ts):
    try:
        s = max(0, int(time.time() - float(ts)))
    except (TypeError, ValueError):
        return "?"
    return "%ds" % s if s < 90 else "%dm" % (s // 60) if s < 5400 else "%dh" % (s // 3600) if s < 172800 else "%dd" % (s // 86400)


def _process_table():
    import subprocess
    ps = "Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,CommandLine | ConvertTo-Json -Compress"
    out = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, encoding="utf-8", timeout=30).stdout
    rows = json.loads(out or "[]")
    return {r["ProcessId"]: r for r in rows if isinstance(r, dict)}


def caller_id():
    """Session of this MCP server. Console: IFACE_CALLER (set by the bridge). App / user scope: env CLAUDE_CODE_SESSION_ID if the CLI passes it,
    else the session uuid in the command line (--resume / --session-id) of the nearest ancestor claude process, mapped to a local id by the bridge."""
    global CALLER, CALLER_SOURCE, _caller_done
    if CALLER or _caller_done:
        return CALLER
    _caller_done = True
    import re
    cli = ""
    src = "none"
    for k in ("CLAUDE_CODE_SESSION_ID", "CLAUDE_SESSION_ID"):
        m = re.fullmatch(UUID_RE, os.environ.get(k, ""))
        if m:
            cli, src = m.group(0), "env " + k
    if not cli:
        try:
            tbl, pid = _process_table(), os.getppid()
            for _ in range(8):
                row = tbl.get(pid)
                if not row:
                    break
                m = re.search(r"--(?:resume|session-id)[= ]\"?(" + UUID_RE + ")", row.get("CommandLine") or "")
                if m:
                    cli, src = m.group(1), "ancestor pid %s" % pid
                    break
                pid = row.get("ParentProcessId")
        except Exception:
            pass
    if cli:
        code, obj = bridge("GET", "/sessions")
        for s_ in (obj.get("sessions", []) if code == 200 else []):
            if s_.get("cli_id") == cli:
                CALLER = s_["local_id"]
                break
        else:
            CALLER = "cli_" + cli
    CALLER_SOURCE = src
    return CALLER


def t_list(a):
    code, obj = bridge("GET", "/sessions")
    if code != 200:
        return obj.get("error", "error"), True
    meta = meta_load()
    names = {g["id"]: g.get("name", "") for g in obj.get("groups", [])}
    names.update({g["id"]: g.get("name", "") for g in meta["groups"] if g.get("id")})
    names.update(meta.get("group_titles") or {})
    q, grp = str(a.get("query") or "").lower(), str(a.get("group") or "").lower()
    limit = max(1, min(int(a.get("limit") or 30), 200))
    rows = []
    for s in obj.get("sessions", []):
        m = meta["sessions"].get(s["local_id"]) or {}
        if m.get("archived", s.get("archived")):
            continue
        title = m.get("title") or s.get("title") or ""
        gname = names.get(m.get("group") or s.get("group_id"), "")
        if q and q not in title.lower() and q not in (s.get("cwd") or "").lower():
            continue
        if grp and grp not in gname.lower():
            continue
        state = "console" if s.get("on_console") else "app" if s.get("has_process") else "idle"
        rows.append("%s | %s | %s | %s | %s | %s" % (s["local_id"], title, gname, s.get("cwd") or "", state, ago(s.get("last_activity"))))
        if len(rows) >= limit:
            break
    return "id | title | group | cwd | state | last\n" + "\n".join(rows), False


def t_send(a):
    sid, msg = str(a.get("session_id") or ""), str(a.get("message") or "")
    if not caller_id():
        return "caller unknown", True
    if sid == CALLER:
        return "refused: cannot send to yourself", True
    if not msg.strip() or len(msg) > MAXMSG:
        return "message must be 1..%d chars" % MAXMSG, True
    code, obj = bridge("POST", "/iface/send", {"from": CALLER, "to": sid, "text": msg, "wake": str(a.get("wake") or "auto"), "urgent": bool(a.get("urgent"))})
    if code == 200:
        if obj.get("app_open"):                  # open in the desktop app: nothing was started, the text waits in the mailbox
            return obj.get("note", "delivered to mailbox: session is open in the desktop app") + " [branch=mailbox_app_live]; it is NOT injected into the app - tell the owner or wait until the session writes back", False
        r = "%s via %s" % ("queued in mailbox (target will see it on its next run)" if obj.get("route") == "mailbox" else "sent", obj.get("route", "?"))
        if obj.get("started"):
            r += ", session started"
        r += "; wake=%s, target context ~%dk tokens" % (obj.get("wake", "?"), obj.get("est_tokens", 0) // 1000)
        if obj.get("branch"):
            r += "; branch=%s: %s" % (obj["branch"], obj.get("why", ""))
        if obj.get("warning"):
            r += "\nWARNING: " + obj["warning"]
        return r, False
    return obj.get("error", "error %s" % code), True


def t_my_context(a):
    sid = str(a.get("session_id") or "").strip()
    own = not sid
    if own:
        sid = caller_id()
        if not sid:
            return "caller unknown: cannot tell which session asks (pass session_id)", True
    import re
    if not re.fullmatch(r"(?:local|cli)_[0-9a-f-]{1,64}", sid):      # goes into a URL path: nothing else (no /, ?, %) may reach the bridge
        return "bad session id (expected local_<uuid> or cli_<uuid>)", True
    code, obj = bridge("GET", "/iface/context/%s" % sid)
    if code != 200:
        return obj.get("error", "error %s" % code), True
    n = int(obj.get("est_tokens") or 0)
    who = "context of %s (this session, via %s)" % (sid, CALLER_SOURCE) if own else "context of %s" % sid
    r = "%s ~%dk tokens (bridge estimate, %d)" % (who, n // 1000, n)
    if obj.get("large"):
        r += "; large: consider /compact or a handover"
    return r, False


def t_read(a):
    sid = str(a.get("session_id") or "")
    limit = max(1, min(int(a.get("limit") or 20), 100))
    code, obj = bridge("GET", "/thread/%s?limit=%d" % (sid, max(10, limit * 3)))
    if code != 200:
        return obj.get("error", "error %s" % code), True
    out = []
    for it in obj.get("items", []):
        if it.get("role") not in ("owner", "assistant", "peer") or not (it.get("text") or "").strip():
            continue
        who = "assistant" if it["role"] == "assistant" else "user"
        out.append("[%s] %s" % (who, " ".join(it["text"].split())[:600]))
    return "\n".join(out[-limit:]) or "(no messages)", False


def _known(sid):
    code, obj = bridge("GET", "/thread/%s?limit=10" % sid)
    return code == 200


def t_group(a):
    sid, name = str(a.get("session_id") or ""), " ".join(str(a.get("group") or "").split())[:60]
    if not META:
        return "meta file not configured", True
    if not _known(sid):
        return "unknown session", True
    note = ""
    me = caller_id() if name else None       # BEFORE the lock: for app-scope processes it may run a slow process query
    code, obj = bridge("GET", "/sessions")   # asked before the lock: the bridge call must not hold the other writers
    app_groups = list(obj.get("groups", []) if code == 200 else [])
    with metafile.locked(META):              # one writer at a time across the page, the bridge and every console's MCP server
        d = meta_load(strict=True)
        m = dict(d["sessions"].get(sid) or {})
        if m.get("group") and m.get("group_by") == "page":
            # the user put this session into its group by hand on the page: another session's set_group must not silently undo that.
            # Sessions nobody placed by hand, and sessions placed by tools, can still be moved.
            gn = next((g.get("name") for g in app_groups + d["groups"] if g.get("id") == m["group"]), m["group"])
            return ("not changed: the user placed this session into the group \"%s\" by hand on the page. Ask the user to move it, "
                    "or leave it there." % gn), True
        if not name:
            for k in ("group", "group_by", "group_app"):
                m.pop(k, None)
        else:
            # one rule with create_session (metafile.pick_group): an old name of the caller's own group and an empty stray group of that
            # name mean the caller's group; an unknown name never silently makes a group while the caller has one
            cg = (d["sessions"].get(me) or {}).get("group") if me else None
            cands = app_groups + [g for g in d["groups"] if g.get("id")]
            g, how = metafile.pick_group(d, cands, name, cg, honour_empty=bool(a.get("create")))
            if how == "caller-stray":
                return ("not changed: group \"%s\" exists but has no live session, so it is treated as a stray duplicate and the session was NOT moved. "
                        "Pass create=true to put it into that existing empty group, or use your own group." % name), True
            if how == "caller-unknown":
                if not a.get("create"):
                    return ("not changed: no group is called \"%s\" (also not as an old name). Use the exact name of an existing group, "
                            "or pass create=true to make a new group." % name), True
                g, how = None, "new"
            if how == "new":
                g = {"id": "m_" + uuid.uuid4().hex[:8], "name": name}
                d["groups"].append(g)
            m["group"], m["group_by"] = g["id"], "mcp"
            m.pop("group_app", None)
        if m:
            d["sessions"][sid] = m
        else:
            d["sessions"].pop(sid, None)
        meta_save(d)
    return "group set" + note + NOTE, False


def t_rename(a):
    sid, title = str(a.get("session_id") or ""), " ".join(str(a.get("title") or "").split())[:120]
    if not META:
        return "meta file not configured", True
    if not _known(sid):
        return "unknown session", True
    with metafile.locked(META):              # one writer at a time across the page, the bridge and every console's MCP server
        d = meta_load(strict=True)
        m = dict(d["sessions"].get(sid) or {})
        if title:
            m["title"] = title
        else:
            m.pop("title", None)
        if m:
            d["sessions"][sid] = m
        else:
            d["sessions"].pop(sid, None)
        meta_save(d)
    return "title set" + NOTE, False


SUCCESSOR_REQUIRED = "successor is REQUIRED (true or false): true = this new session is YOUR successor (you hand over your role to it; it gets your effort); false = a child/executor/helper/analyst (gets the default effort). Your account is inherited either way."


def t_create(a):
    if not caller_id():
        return "caller unknown", True
    sv = a.get("successor")
    if isinstance(sv, str) and sv.strip().lower() in ("true", "false"):   # some clients send JSON booleans as strings
        a["successor"] = sv = sv.strip().lower() == "true"
    if not isinstance(sv, bool):
        return SUCCESSOR_REQUIRED, True
    code, obj = bridge("POST", "/spawn/create", {"caller": CALLER, "title": a.get("title"), "cwd": a.get("cwd"), "prompt": a.get("prompt"),
                                                 "model": a.get("model"), "effort": a.get("effort"), "group": a.get("group"), "account": a.get("account"), "successor": a.get("successor")})
    eff = ("; effort %s%s" % (obj.get("effort"), " (inherited from your session, successor)" if obj.get("effort_inherited") else " (as you asked)")) if obj.get("effort") else ""
    if obj.get("successor"):
        eff += "; marked as your successor"
    acc = ""
    if code == 200 and obj.get("pinned"):
        acc = "; account %s%s%s" % (obj.get("account"), " (API credits, paid)" if obj.get("paid") else "", " (inherited)" if obj.get("inherited") else "")
    if code == 200 and obj.get("state") == "created":          # the owner switched requests to Auto-approve: nothing to wait for
        return "created automatically (session %s%s%s); a message with the details follows" % (obj.get("session_id"), acc, eff), False
    if code == 200:
        return "waiting for the owner's approval (request id %s%s%s); you will get a message when the owner answers" % (obj.get("id"), acc, eff), False
    return obj.get("error", "error %s" % code), True


def t_set_model(a):
    code, obj = bridge("POST", "/session_settings", {"session_id": str(a.get("session_id") or ""), "model": a.get("model"), "effort": a.get("effort")})
    if code == 200:
        return {"console": "applied to the running process", "stored": "saved, applies at the next start"}.get(obj.get("route"), "requested (route %s)" % obj.get("route")), False
    return obj.get("error", "error %s" % code), True


PAID_MSG = "paid/API account: not changed - only the owner can move a session to a paid account, by hand on the page (session menu -> account)"
ACCOUNT_STOP_AFTER = 3          # at most 3 failures in a row, then stop and report (retry limit)


def _account_one(sid, account, confirm):
    """One POST /session_account -> (ok, text)."""
    code, obj = bridge("POST", "/session_account", {"session_id": sid, "account": account, "confirm": bool(confirm)})
    if code == 200:
        when = "restarted now" if obj.get("closed") else "will restart after its current work" if obj.get("scheduled") else "no running process: applies at its next start"
        return True, "%s -> account %s%s (%s)" % (sid, obj.get("account"), " [PAID API]" if obj.get("paid") else "", when)
    if code == 409 and obj.get("needs_confirm"):
        return False, "%s: %s" % (sid, PAID_MSG)
    return False, "%s: %s" % (sid, obj.get("error") or "error %s" % code)


def _group_targets(name):
    """Live (non-archived) sessions of the group `name` -> (rows, error). A row is a bridge /sessions row."""
    if not META:
        return None, "meta file not configured"
    if metafile is None:
        return None, "metafile.py is missing next to iface_mcp.py: nothing was changed"
    code, obj = bridge("GET", "/sessions")
    if code != 200:
        return None, "bridge error %s: nothing was changed" % code
    meta = meta_load()
    cands = [g for g in obj.get("groups", [])] + [g for g in meta["groups"] if g.get("id")]
    g = metafile.find_group(cands, name, meta.get("group_titles"), meta.get("group_aliases"))
    if not g:
        return None, "unknown group \"%s\": use the exact name of an existing group (an old name works too)" % name
    rows = []
    for s_ in obj.get("sessions", []):
        m = metafile.meta_get(meta["sessions"], s_["local_id"], s_.get("cli_id"))
        if m.get("archived", s_.get("archived")):
            continue
        if (m.get("group") or s_.get("group_id")) == g["id"]:
            rows.append(s_)
    return rows, None


def t_set_account(a):
    sid, grp, account = str(a.get("session_id") or "").strip(), " ".join(str(a.get("group") or "").split()), str(a.get("account") or "").strip()
    confirm = False     # never from a session: a paid/API account is the owner's decision, made by hand on the page
    if bool(sid) == bool(grp):
        return "give exactly one of session_id or group", True
    if not account:
        return "account is required (a profile name, or \"active\" to follow the common account)", True
    if sid:
        ok, text = _account_one(sid, account, confirm)
        return text, not ok
    rows, err = _group_targets(grp)
    if err:
        return err, True
    me = caller_id()

    def is_me(r):
        return bool(me) and me in (r.get("local_id"), "cli_%s" % r.get("cli_id") if r.get("cli_id") else None)
    targets = [r for r in rows if not is_me(r)]
    lines = []
    if len(targets) < len(rows):
        if targets or len(rows) > 1:
            lines.append("skipped (the calling session, restarting itself would cut this answer): %s" % me)
        else:
            targets = rows                     # the caller is the only target
    if not targets:
        return "group \"%s\" has no live session" % grp, True
    ok_n = fail_n = streak = 0
    for r in targets:
        ok, text = _account_one(r["local_id"], account, confirm)
        lines.append(("ok:     " if ok else "FAILED: ") + text)
        ok_n, fail_n = ok_n + ok, fail_n + (not ok)
        streak = 0 if ok else streak + 1
        if streak >= ACCOUNT_STOP_AFTER:
            lines.append("stopped after %d failures in a row; %d session(s) not tried" % (streak, len(targets) - ok_n - fail_n))
            break
    lines.append("total: %d ok, %d failed" % (ok_n, fail_n))
    return "\n".join(lines), fail_n > 0


HANDLERS = {"create_session": t_create, "set_session_model": t_set_model, "set_session_account": t_set_account, "list_sessions": t_list, "send_message": t_send, "read_session": t_read, "my_context": t_my_context, "set_group": t_group, "rename_session": t_rename}


def reply(i, result=None, error=None):
    msg = {"jsonrpc": "2.0", "id": i}
    if error:
        msg["error"] = error
    else:
        msg["result"] = result
    sys.stdout.write(json.dumps(msg, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def main():
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except ValueError:
            continue
        i, method = req.get("id"), req.get("method")
        if i is None:
            continue                                   # notifications need no answer
        if method == "initialize":
            reply(i, {"protocolVersion": (req.get("params") or {}).get("protocolVersion") or "2024-11-05",
                      "capabilities": {"tools": {}}, "serverInfo": {"name": "interface", "version": "1"}})
        elif method == "tools/list":
            reply(i, {"tools": TOOLS})
        elif method == "tools/call":
            p = req.get("params") or {}
            h = HANDLERS.get(p.get("name"))
            if not h:
                reply(i, error={"code": -32602, "message": "unknown tool"})
                continue
            try:
                text, err = h(p.get("arguments") or {})
            except Exception as e:
                text, err = "error: %s" % e, True
            reply(i, {"content": [{"type": "text", "text": text}], "isError": err})
        elif method == "ping":
            reply(i, {})
        else:
            reply(i, error={"code": -32601, "message": "method not found"})


if __name__ == "__main__":
    main()
