"""What belongs to a conversation: images, files, links, and its command runs (for the page's side panel: Images / Files / Links / Terminal).

Rule: a path counts only when it belongs to the conversation, NOT when it merely appears inside the output of a tool (grep dumps, logs,
directory listings). Sources:
  images : the user's own text and attachments (also pasted pictures: the "[Image: source: ...]" notes), the assistant's own text, files the assistant read
           (Read tool), wrote (Write tool) or saved with a screenshot tool (tool input only, never the tool's result text).
  files  : paths (any extension, not images) in the assistant's text and in the user's attachments; a Write target counts only when it is mentioned.
  links  : http(s) URLs in the user's text and the assistant's text.
  commands: Bash / PowerShell tool calls with their output (newest first), for the read-only terminal view.
Text of other sessions, subagent reports, notifications and system reminders is not scanned. Incremental (only the bytes appended since the last call are
parsed); a file bigger than TAIL_BYTES is read from its tail. Python standard library only. Patterns for images are the same as web/claude_images.py
(keep them in step). The lists are only NAMES taken from the transcript: nothing here opens or serves those files.
"""
import json
import os
import re
import threading

TAIL_BYTES = 64 * 1024 * 1024
KEEP = {"images": 400, "files": 400, "links": 400, "commands": 300}
IMG_EXT = ("png", "jpg", "jpeg", "gif", "webp", "svg")
_EA = "png|jpe?g|gif|webp|svg"
_IMG_PATTERNS = [
    re.compile(r"!\[[^\]]*\]\(\s*<?([^)\n>]+?\.(?:%s))>?(?:\s+\"[^\"]*\")?\s*\)" % _EA, re.I),
    re.compile(r"\[[^\]]*\]\(\s*<?([^)\n>]+?\.(?:%s))>?\s*\)" % _EA, re.I),
    re.compile(r"(file:///[^\s\"'<>)\]]+?\.(?:%s))" % _EA, re.I),
    re.compile(r"[\"'`]([^\"'`\n<>|*?]{1,300}?\.(?:%s))[\"'`]" % _EA, re.I),
    re.compile(r"(?<![\w/\\.:-])([A-Za-z]:[\\/][^\"'`<>|*?()\[\]\n]{1,260}?\.(?:%s))(?![\w])" % _EA, re.I),
    re.compile(r"(?<![\w/\\.:-])((?:\./|\.\./)?(?:[\w.-]+[\\/])+[\w. -]*?[\w-]\.(?:%s))(?![\w])" % _EA, re.I),
    re.compile(r"(?<![\w/\\.:-])(/[\w.@+-]+(?:/[\w.@+ -]+)*\.(?:%s))(?![\w])" % _EA, re.I),
]
_EXT = r"[A-Za-z0-9]{1,8}"
_FILE_PATTERNS = [
    re.compile(r"(?<!!)\[[^\]]*\]\(\s*<?(file:///[^)\n>]+?|[A-Za-z]:[\\/][^)\n>]+?)>?\s*\)"),                        # markdown link to a local file
    re.compile(r"(file:///[^\s\"'<>)\]]+\.%s)(?![\w])" % _EXT),
    re.compile(r"[\"'`]([A-Za-z]:[\\/][^\"'`\n<>|*?]{1,300}?\.%s)[\"'`]" % _EXT),                                      # quoted / backticked (spaces allowed)
    re.compile(r"(?<![\w/\\.:-])([A-Za-z]:[\\/][^\s\"'`<>|*?()\[\]]{1,260}?\.%s)(?![\w\\/])(?!\.\w)" % _EXT),       # bare, no spaces; (?!\.\w): not cut at a.ru of a.ru.md
]
_URL = re.compile(r"https?://[^\s<>\"'`)\]}]+", re.I)
_IMG_NOTE = re.compile(r"\[Image: source: ([^\]\n]+)\]")
_ATT_SPLIT = re.compile(r"Attachments \(files on this computer[^\n]*\n", re.I)
_SHOT_TOOL = re.compile(r"screenshot|snapshot|screen_?capture|capture", re.I)
_PATH_KEYS = ("file_path", "path", "filename", "fileName", "savePath", "save_path", "output", "outputPath", "output_path", "dest", "destination")
HEADERS = ()          # the page's message headers (set by bridge_service: HEADER, LEGACY_HEADER); the text before them is not the user's

_cache = {}
_lock = threading.Lock()


def is_image(path):
    return path.lower().rsplit(".", 1)[-1] in IMG_EXT if "." in path.rsplit("\\", 1)[-1].rsplit("/", 1)[-1] else False


def image_paths(text):
    hits = []
    for pat in _IMG_PATTERNS:
        for m in pat.finditer(text or ""):
            p = m.group(1).strip()
            if p and "://" not in p.replace("file:///", ""):
                hits.append((m.start(1), m.end(1), p))
    hits.sort(key=lambda h: (h[0], -h[1]))
    out, end = [], -1
    for s0, e0, p in hits:
        if e0 <= end:
            continue
        end = max(end, e0)
        if p not in out:
            out.append(p)
    return out[:40]


def file_paths(text):
    """Local files (not images) named in a text; absolute Windows paths and file:/// links only."""
    out = []
    for pat in _FILE_PATTERNS:
        for m in pat.finditer(text or ""):
            p = m.group(1).strip().rstrip(".,;:")
            if not p or is_image(p):
                continue
            if "." not in re.split(r"[\\/]", p.replace("file:///", ""))[-1]:
                continue                                    # a folder
            if p not in out:
                out.append(p)
    return out[:40]


def urls(text):
    out = []
    for m in _URL.finditer(text or ""):
        u = m.group(0).rstrip(".,;:!?'\"")
        if u not in out:
            out.append(u)
    return out[:40]


def _text_of(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(x.get("text", "") for x in content if isinstance(x, dict) and x.get("type") == "text")
    return ""


def _result_text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(x.get("text", "") for x in content if isinstance(x, dict) and x.get("type") == "text")
    return ""


class _State:
    def __init__(self):
        self.off = 0
        self.start = 0
        self.images, self.files, self.links = {}, {}, {}      # key -> record (insertion order = first mention; ts = last mention)
        self.written = {}                                      # Write targets: path -> ts
        self.cmds = {}                                         # tool_use id -> command record
        self.cmd_order = []
        self.n = 0

    def add(self, store, key, rec):
        old = store.get(key)
        if old:
            old["ts"] = rec["ts"]
            old["n"] = old.get("n", 1) + 1
            return
        store[key] = dict(rec, n=1)
        cap = KEEP["images" if store is self.images else "files" if store is self.files else "links"]
        while len(store) > cap:
            store.pop(next(iter(store)))

    def feed(self, o):
        t = o.get("type")
        if t not in ("user", "assistant") or o.get("isSidechain"):
            return
        ts = o.get("timestamp") or ""
        msg = o.get("message") or {}
        content = msg.get("content")
        if t == "assistant":
            if not isinstance(content, list):
                return
            for b in content:
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "text":
                    self._text(b.get("text") or "", ts, "assistant")
                elif b.get("type") == "tool_use":
                    self._tool_use(b, ts)
            return
        # user record
        og = o.get("origin") if isinstance(o.get("origin"), dict) else {}
        if og.get("kind") in ("peer", "task-notification"):
            return
        if isinstance(content, list):
            for b in content:
                if isinstance(b, dict) and b.get("type") == "tool_result":
                    self._tool_result(b, o)
        text = _text_of(content).strip()
        if not text:
            return
        if o.get("isMeta") or o.get("isCompactSummary"):
            m = _IMG_NOTE.search(text)
            if m:                                              # a picture the user pasted / attached in the app
                self.add(self.images, m.group(1).strip(), {"path": m.group(1).strip(), "ts": ts, "src": "attachment"})
            return
        if text.startswith("<"):
            return
        self._text(text, ts, "user")

    def _text(self, text, ts, who):
        if who == "user":
            for h in HEADERS:
                if h and h in text:
                    text = text.split(h, 1)[1]
                    break
        att = ""
        m = _ATT_SPLIT.search(text) if who == "user" else None
        if m:
            att = text[m.end():]
        for p in image_paths(text):
            self.add(self.images, p, {"path": p, "ts": ts, "src": "attachment" if (att and p in att) else who})
        if who == "assistant":                                 # files: what the session names itself, and what the user attached (not paths merely typed)
            for p in file_paths(text):
                self.add(self.files, p, {"path": p, "ts": ts, "src": "assistant"})
        for p in file_paths(att):
            self.add(self.files, p, {"path": p, "ts": ts, "src": "attachment"})
        for u in urls(text):
            self.add(self.links, u, {"url": u, "ts": ts, "src": who})

    def _tool_use(self, b, ts):
        name = str(b.get("name") or "")
        inp = b.get("input") if isinstance(b.get("input"), dict) else {}
        tid = b.get("id")
        if name in ("Bash", "PowerShell"):
            rec = {"id": tid, "tool": name, "description": str(inp.get("description") or ""), "command": str(inp.get("command") or "")[:6000], "ts": ts,
                   "bg": bool(inp.get("run_in_background")), "out": None, "error": False, "end": None}
            self.cmds[tid] = rec
            self.cmd_order.append(tid)
            while len(self.cmd_order) > KEEP["commands"]:
                self.cmds.pop(self.cmd_order.pop(0), None)
            return
        paths = [str(inp.get(k)) for k in _PATH_KEYS if isinstance(inp.get(k), str)]
        if name == "Read":
            for p in paths:
                if is_image(p):
                    self.add(self.images, p, {"path": p, "ts": ts, "src": "read"})
        elif name in ("Write", "NotebookEdit"):
            for p in paths:
                if is_image(p):
                    self.add(self.images, p, {"path": p, "ts": ts, "src": "written"})
                else:
                    self.written[p] = ts
        elif name.startswith("mcp__") and _SHOT_TOOL.search(name):
            for p in paths:
                if is_image(p):
                    self.add(self.images, p, {"path": p, "ts": ts, "src": "screenshot"})

    def _tool_result(self, b, o):
        rec = self.cmds.get(b.get("tool_use_id"))
        if not rec:
            return
        text = _result_text(b.get("content"))
        res = o.get("toolUseResult") if isinstance(o.get("toolUseResult"), dict) else {}
        rec["out"] = text[:4000] + ("\n... (%d more characters)" % (len(text) - 4000) if len(text) > 4000 else "")
        rec["error"] = bool(b.get("is_error")) or bool(re.match(r"\s*Exit code [1-9]", text)) or bool(res.get("interrupted"))
        rec["end"] = o.get("timestamp")


def scan(path):
    """-> _State of the file, parsed up to its current end (incremental)."""
    try:
        size = os.path.getsize(path)
    except OSError:
        return None
    with _lock:
        st = _cache.get(str(path))
        if st is None or size < st.off:
            st = _State()
            if size > TAIL_BYTES:
                st.start = st.off = size - TAIL_BYTES
            _cache[str(path)] = st
            while len(_cache) > 6:
                _cache.pop(next(iter(_cache)))
        else:
            _cache[str(path)] = _cache.pop(str(path))         # most recently used last
        if size == st.off:
            return st
        try:
            with open(path, "rb") as f:
                f.seek(st.off)
                if st.off == st.start and st.start > 0:
                    f.readline()
                    st.off = f.tell()
                data = f.read()
        except OSError:
            return st
        cut = data.rfind(b"\n") + 1
        for line in data[:cut].split(b"\n"):
            if not line or (b'"user"' not in line and b'"assistant"' not in line):
                continue
            try:
                o = json.loads(line)
            except Exception:
                continue
            try:
                st.feed(o)
            except Exception:
                pass
        st.off += cut
        return st


def collect(path):
    """The lists for the page: newest first. Written files that are never mentioned are not listed."""
    st = scan(path)
    if st is None:
        return {"images": [], "files": [], "links": [], "commands": [], "partial": False}
    with _lock:
        files = []
        for rec in st.files.values():
            r = dict(rec)
            r["written"] = rec["path"] in st.written
            files.append(r)
        out = {
            "images": [dict(r) for r in st.images.values()][::-1],
            "files": files[::-1],
            "links": [dict(r) for r in st.links.values()][::-1],
            "commands": [dict(st.cmds[i]) for i in st.cmd_order if i in st.cmds][::-1],
            "partial": st.start > 0,
        }
    out["images"].sort(key=lambda r: r.get("ts") or "", reverse=True)
    out["files"].sort(key=lambda r: r.get("ts") or "", reverse=True)
    out["links"].sort(key=lambda r: r.get("ts") or "", reverse=True)
    return out
