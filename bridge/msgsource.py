"""Who wrote a user-type record of a session transcript? (The owner, another session, a subagent, the harness, the bridge itself.)

Rule: only text that the owner really typed gets the owner's label. Without this module every user record that was not a tagged peer
message was shown as "You (typed in the app)", including messages that other sessions send through the interface MCP tool (the console
route writes "From <title> (<id>):" + text as a plain user prompt), mailbox deliveries and the bridge's own notices.
Pure functions, standard library only.

classify(o, text, header, clean_page_text) -> list of item specs {role, text, source, ...}; the caller adds id / ts / bridge. Roles:
  owner   typed on the web page and forwarded by the bridge (source "owner_page")
  user    the owner typed it in the app / the terminal / via the console process (source "owner_app"; `entry` says where)
  peer    another session, a subagent, the mailbox or the bridge itself (`peer_kind` = session | subagent | mailbox | bridge)
  system  notifications, reminders, notes for the model (`sys_kind` says which)
"""
import re

_ID = r"(?:local|cli)_[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
IFACE_RE = re.compile(r"^From ([^\n]{1,400}?) \((" + _ID + r")\):[ \t]*\n(.*)\Z", re.S)
# Notices written by the bridge itself start with its name on a line of their own. Older versions wrote the legacy name
# (the same one as in bridge_service.LEGACY_HEADER), so both are recognised when reading.
BRIDGE_NAME = "PilothouseAI"
_BRIDGE_NAMES = r"(?:PilothouseAI|claude-bridge)"
BRIDGE_RE = re.compile(r"^(" + _BRIDGE_NAMES + r"):[ \t]*\n(.*)\Z", re.S)
MAILBOX_RE = re.compile(r"^\[Mailbox: (\d+) message\(s\) left for you while you were not running\]\n")
CROSS_RE = re.compile(r"</?cross-session-message[^>]*>")
HANDBACK_END = "The report follows:"
CONSOLE_HINT_START = "In this console mode use the `interface` MCP tools"


def _headers(header):
    """header may be one marker line or a tuple / list of them (the current marker and legacy ones)."""
    return tuple(h for h in ((header,) if isinstance(header, str) else (header or ())) if h)


def parse_iface(text):
    """'From <title> (<session id>):\\n<body>' (the interface MCP send_message, console route) -> (title, id, body) or None."""
    m = IFACE_RE.match(text or "")
    return (m.group(1).strip(), m.group(2), m.group(3).strip()) if m else None


def split_mailbox(text, header):
    """The bridge puts '[Mailbox: N message(s) ...]' + one line per message in front of the next ordinary message to a session that was not
    running. -> (mailbox part or None, the rest). The rest starts with the console hint / the page header / a 'From ... (id):' line /
    a bridge notice."""
    if not MAILBOX_RE.match(text or ""):
        return None, text
    cut = len(text)
    pats = [re.compile(r"\n\n" + re.escape(CONSOLE_HINT_START))]
    pats += [re.compile(r"\n\n" + re.escape(h)) for h in _headers(header)]
    pats += [re.compile(r"\n\nFrom [^\n]{1,400}? \(" + _ID + r"\):[ \t]*\n"), re.compile(r"\n\n" + _BRIDGE_NAMES + r":[ \t]*\n")]
    for pat in pats:
        m = pat.search(text)
        if m and m.start() < cut:
            cut = m.start()
    return text[:cut].strip(), text[cut:].strip()


def clean_handback(body):
    """A subagent's hand-back arrives with a long notice about its authority and every line of the report indented by two spaces."""
    i = body.find(HANDBACK_END)
    if i >= 0:
        body = body[i + len(HANDBACK_END):]
    lines = body.strip("\n").split("\n")
    if lines and all(l.startswith("  ") or not l.strip() for l in lines):
        lines = [l[2:] if l.startswith("  ") else l for l in lines]
    return "\n".join(lines).strip()


def _tag(body, name):
    x = re.search(r"<%s>(.*?)</%s>" % (name, name), body, re.S)
    return x.group(1).strip() if x else None


def sys_kind(text):
    if "<task-notification>" in text:
        return "task"
    if text.startswith("[Cross-session idle notice]"):
        return "idle_notice"
    if text.startswith("[Image:"):
        return "image_note"
    if "<system-reminder>" in text[:60] or text.startswith("<system-reminder"):
        return "reminder"
    return "system"


def task_summary(text):
    """First line for a finished background task / subagent."""
    s = _tag(text, "summary") or ""
    st = _tag(text, "status") or ""
    return (s or "background task") + ((" (" + st + ")") if st else "")


def peer_from_origin(og, text):
    """Message tagged by the harness as coming from another session or from a subagent -> peer spec."""
    fid = og.get("fromSession") or (og.get("from") if str(og.get("from", "")).startswith(("local_", "cli_")) else None)
    sub = bool(og.get("senderTaskId")) or (og.get("from") and not fid)
    tag = re.search(r'<cross-session-message[^>]*name="([^"]*)"', text)
    body = og.get("body") or CROSS_RE.sub("", text)
    body = re.sub(r"(?s)^\s*Another Claude session sent a message:\s*", "", body)
    body = re.sub(r"(?s)This came from another Claude session.*$", "", body).strip()
    body = re.sub(r"(?s)^<agent-message[^>]*>\s*", "", body)
    body = re.sub(r"(?s)\s*</agent-message>\s*$", "", body).strip()
    if sub or "[Subagent hand-back]" in body[:60]:
        return {"role": "peer", "text": clean_handback(body), "source": "peer", "peer_kind": "subagent", "from_id": None, "from_name": og.get("name") or "subagent"}
    name = og.get("name") or (tag.group(1) if tag else None)
    iface = parse_iface(body)
    if iface:
        name, fid, body = (name or iface[0]), (fid or iface[1]), iface[2]
    return {"role": "peer", "text": body, "source": "peer", "peer_kind": "session", "from_id": fid, "from_name": name}


def classify(o, text, header, clean_page_text):
    """o = the transcript record, text = its stripped text, header = the page marker line (or a tuple: current + legacy markers),
    clean_page_text(text) = what the owner typed after the marker."""
    og = o.get("origin") if isinstance(o.get("origin"), dict) else {}
    kind = og.get("kind")
    out = []
    mb, text = split_mailbox(text, header)
    if mb:
        out.append({"role": "peer", "text": mb, "source": "peer", "peer_kind": "mailbox", "from_id": None, "from_name": "mailbox", "suffix": "-m"})
    if not text:
        return out
    entry = o.get("entrypoint")
    iface = parse_iface(text)
    bridge_note = BRIDGE_RE.match(text)
    if any(h in text for h in _headers(header)):            # typed on the web page, forwarded by the relay / the console process
        out.append({"role": "owner", "text": clean_page_text(text) or "", "bridge": True, "source": "owner_page"})
    elif kind == "peer":
        out.append(peer_from_origin(og, text))
    elif iface:                                              # another session's send_message through the interface MCP (console route)
        t, i, b = iface
        out.append({"role": "peer", "text": b, "source": "peer", "peer_kind": "session", "from_id": i, "from_name": t, "via": "interface"})
    elif bridge_note:                                        # notices written by the bridge itself (create_session decisions ...)
        out.append({"role": "peer", "text": bridge_note.group(2).strip(), "source": "peer", "peer_kind": "bridge", "from_id": None,
                    "from_name": BRIDGE_NAME, "via": "interface"})
    elif kind in ("task-notification",) or o.get("promptSource") == "system" or o.get("isMeta"):
        if text.startswith("<") or kind or o.get("isMeta"):
            out.append({"role": "system", "text": text[:2000], "source": "system", "sys_kind": sys_kind(text),
                        "sys_title": task_summary(text) if "<task-notification>" in text else None})
    elif kind == "human" or not kind:
        if text.startswith("<pasted_content"):               # the app wraps a big paste of the owner's: still the owner's text
            out.append({"role": "user", "text": text, "source": "owner_app", "entry": entry})
        elif text.startswith("<") or "<system-reminder>" in text[:60]:
            out.append({"role": "system", "text": text[:2000], "source": "system", "sys_kind": sys_kind(text), "sys_title": None})
        else:
            out.append({"role": "user", "text": text, "source": "owner_app", "entry": entry})
    return out
