r"""Did a message sent from the web page reach the session's transcript? (single source of truth for the "pending" bubbles)

The transcript is indexed incrementally (only the bytes appended since the last call are parsed): for every user record the NORMALISED
start of its text, and the time of the last assistant record. Normalising removes what the relay / console route and the page add around the
text (the "The user writes to you ..." header line, cross-session tags, the "Attachments (files on this computer...)" suffix) and collapses white space.
Python standard library only."""
import json
import os
import re
import threading
import calendar
import time

HEADER_MARK = "The user writes to you from their web interface (PilothouseAI):"      # must equal bridge_service.HEADER
# Recognised when reading: the current marker and the one older versions wrote (their transcripts stay matchable).
HEADER_MARKS = (HEADER_MARK, "The user writes to you from their web interface (claude-bridge):")
KEY_LEN = 200
_ATT = re.compile(r"\s*Attachments \(files on this computer.*", re.S | re.I)
_TAGS = re.compile(r"</?cross-session-message[^>]*>")
_CAME = re.compile(r"This came from another Claude session.*", re.S)
_CONSOLE_HINT = re.compile(r"^\s*In this console mode use the `interface` MCP tools[^\n]*\n?")

_lock = threading.Lock()
_cache = {}      # path -> {"off", "keys": {key: [epoch, ...]}, "last_asst": epoch}


def normalize(text):
    t = text or ""
    for mark in HEADER_MARKS:
        i = t.find(mark)
        if i >= 0:
            t = t[i + len(mark):]
            break
    t = _CONSOLE_HINT.sub("", t)
    t = _TAGS.sub("", t)
    t = _CAME.sub("", t)
    t = _ATT.sub("", t)
    return " ".join(t.split()).casefold()


def key_of(text):
    return normalize(text)[:KEY_LEN]


def _epoch(ts):
    try:
        return calendar.timegm(time.strptime(str(ts)[:19], "%Y-%m-%dT%H:%M:%S"))
    except Exception:
        return 0


def _text_of(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text")
    return ""


def _strings(o, out):
    if isinstance(o, str):
        out.append(o)
    elif isinstance(o, list):
        for x in o:
            _strings(x, out)
    elif isinstance(o, dict):
        for v in o.values():
            _strings(v, out)


def scan(path):
    """-> {"keys": {key: [epoch,...]}, "last_asst": epoch} for the whole file (incremental)."""
    try:
        size = os.path.getsize(path)
    except OSError:
        return {"keys": {}, "last_asst": 0}
    with _lock:
        ent = _cache.get(str(path))
        if not ent or size < ent["off"]:
            ent = {"off": 0, "keys": {}, "last_asst": 0}
        if size == ent["off"]:
            return ent
        off = ent["off"]
        keys = {k: list(v) for k, v in ent["keys"].items()}
        last_asst = ent["last_asst"]
    try:
        with open(path, "rb") as f:
            f.seek(off)
            data = f.read()
    except OSError:
        return ent
    cut = data.rfind(b"\n") + 1
    hdrs = tuple(m.encode("utf-8") for m in HEADER_MARKS)
    for line in data[:cut].split(b"\n"):
        is_user = b'"type":"user"' in line
        is_asst = b'"type":"assistant"' in line
        has_hdr = any(h in line for h in hdrs)
        if not (is_user or is_asst or has_hdr):
            continue
        try:
            o = json.loads(line)
        except Exception:
            continue
        if not isinstance(o, dict) or o.get("isSidechain"):
            continue
        t = o.get("type")
        ep = _epoch(o.get("timestamp"))
        found = []
        if t == "assistant":
            last_asst = max(last_asst, ep)
        elif t == "user":
            found.append(_text_of((o.get("message") or {}).get("content")))
        if has_hdr:        # a page message may arrive as a queued attachment or inside a system-reminder: look at every string of the record
            strs = []
            _strings(o, strs)
            for st in strs:
                for mark in HEADER_MARKS:
                    j = st.find(mark)
                    while j >= 0:
                        found.append(st[j:j + 8000])
                        j = st.find(mark, j + len(mark))
        for txt in found:
            k = key_of(txt)
            if k:
                lst = keys.setdefault(k, [])
                lst.append(ep)
                if len(lst) > 8:
                    del lst[0]
    new = {"off": off + cut, "keys": keys, "last_asst": last_asst}
    with _lock:
        _cache[str(path)] = new
    return new


def seen_in_transcript(path, text, sent_ts, slack=120):
    """True when a user record with the (normalised) text was written at or after sent_ts - slack."""
    idx = scan(path)
    k = key_of(text)
    if len(k) < 1:
        return False
    keys = idx["keys"]
    after = sent_ts - slack
    if any(t >= after for t in keys.get(k, ())):
        return True
    if len(k) >= 8:                                    # containment: one side is the start of the other (a suffix the page or the app added)
        for sk, tss in keys.items():
            if (sk.startswith(k) or (len(sk) >= 40 and k.startswith(sk))) and any(t >= after for t in tss):
                return True
    return False


def assistant_after(path, ts):
    return scan(path)["last_asst"] > ts


SAFETY_NET_S = 600


def decide(m, path, now=None):
    """New status for a message record `m` ({"status","delivery","ts","text"}) or None when it stays as it is.
    in_session when: the text is in the transcript; or the relay reported "delivered" (console ack) and the session answered later;
    or (safety net) it was forwarded / sent more than 10 minutes ago and the session has assistant activity after it.
    Never touches messages that were not delivered anywhere (waiting_relay / queued without a delivery report)."""
    if m.get("status") == "in_session" or not path:
        return None
    now = now or time.time()
    ts = m.get("ts") or 0
    if seen_in_transcript(path, m.get("text") or "", ts):
        return "in_session"
    delivery = str(m.get("delivery") or "")
    if m.get("status") in ("forwarded", "sent", "console_done") and assistant_after(path, ts):
        if delivery.lower().startswith("delivered") or m.get("status") == "console_done" or now - ts > SAFETY_NET_S:
            return "in_session"
    return None
