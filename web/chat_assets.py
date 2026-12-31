"""What a free-model chat really shared, for the chat's side panel (Images / Files / Links / Terminal), with the same rule as the Claude page:
a path counts only when it belongs to the conversation (the user's messages and uploads, the model's own text, files the model wrote or
pictures its image tools produced) - NOT when it merely appears inside the output of a tool (file listings, grep, web pages).
Pure functions on the chat's message list; the page opens a file only through the read-only viewer (/fs), i.e. only inside [fs] roots.
"""
import json
import re

PIC_RE = re.compile(r"_pics/[A-Za-z0-9._-]+\.(?:png|jpg|jpeg|gif|webp|bmp)", re.I)
_EXT = r"[A-Za-z0-9]{1,8}"
_IMG_EXT = {"png", "jpg", "jpeg", "gif", "webp", "bmp", "svg"}
_FILE_PATTERNS = [
    re.compile(r"(?<!!)\[[^\]]*\]\(\s*<?(file:///[^)\n>]+?|[A-Za-z]:[\\/][^)\n>]+?)>?\s*\)"),
    re.compile(r"(file:///[^\s\"'<>)\]]+\.%s)(?![\w])" % _EXT),
    re.compile(r"[\"'`]([A-Za-z]:[\\/][^\"'`\n<>|*?]{1,300}?\.%s)[\"'`]" % _EXT),
    re.compile(r"(?<![\w/\\.:-])([A-Za-z]:[\\/][^\s\"'`<>|*?()\[\]]{1,260}?\.%s)(?![\w\\/])(?!\.\w)" % _EXT),   # (?!\.\w): not cut at a.b of a.b.md
]
_URL = re.compile(r"https?://[^\s<>\"'`)\]}]+", re.I)
_WRAP = re.compile(r"^<untrusted>\n?(?:WARNING: this data contains text that looks like instructions to you;[^\n]*\n?)?|\n?</untrusted>$")
IMAGE_TOOLS = ("image_upload", "image_generate", "generate_image", "image_edit")
MAX_ROWS = 40                 # per message and kind: a message listing hundreds of paths cannot flood the panel


def _text(content):
    if isinstance(content, list):
        return " ".join(str(p.get("text", "")) for p in content if isinstance(p, dict))
    return str(content or "")


def _num(x):
    """A sort key that never raises: numbers as they are, anything else (None, a hand-edited string) as 0."""
    return x if isinstance(x, (int, float)) and not isinstance(x, bool) else 0


def _ext(p):
    return p.rsplit(".", 1)[-1].lower() if "." in re.split(r"[\\/]", p)[-1] else ""


def file_paths(text):
    out = []
    for pat in _FILE_PATTERNS:
        for m in pat.finditer(text or ""):
            p = m.group(1).strip().rstrip(".,;:")
            if p and _ext(p) and _ext(p) not in _IMG_EXT and p not in out:
                out.append(p)
    return out[:MAX_ROWS]


def urls(text):
    out = []
    for m in _URL.finditer(text or ""):
        u = m.group(0).rstrip(".,;:!?'\"")
        if u not in out:
            out.append(u)
    return out[:MAX_ROWS]


def collect(messages):
    """-> {images: [{path, ts, src}], files: [{path, ts, src, written?}], links: [{url, ts, src}], commands: [{id, tool, command, out, error, ts, end}]},
    newest first."""
    images, files, links, cmds = {}, {}, {}, {}
    order = []
    calls = {}
    for m in messages:
        role, ts = m.get("role"), m.get("ts")
        text = _text(m.get("content"))
        if role in ("user", "assistant"):
            for p in PIC_RE.findall(text):
                images[p] = {"path": p, "ts": ts, "src": role}
            if role == "assistant":
                for p in file_paths(text):
                    files[p] = {"path": p, "ts": ts, "src": "assistant"}
            for u in urls(text):
                links[u] = {"url": u, "ts": ts, "src": role}
        if role == "assistant":
            for tc in m.get("tool_calls") or []:
                fn = (tc.get("function") or {}).get("name") or ""
                try:
                    args = json.loads((tc.get("function") or {}).get("arguments") or "{}")
                except Exception:
                    args = {}
                if not isinstance(args, dict):
                    args = {}
                calls[tc.get("id")] = (fn, args, ts)
                if fn == "run_bash":
                    cmds[tc.get("id")] = {"id": tc.get("id"), "tool": "Bash", "description": "", "command": str(args.get("cmd") or "")[:6000], "ts": ts, "out": None, "error": False}
                    order.append(tc.get("id"))
        elif role == "tool":
            fn, args, cts = calls.get(m.get("tool_call_id"), ("", {}, None))
            body = _WRAP.sub("", text)
            if fn in IMAGE_TOOLS:                              # pictures the model's own image tools produced
                for p in PIC_RE.findall(body):
                    images[p] = {"path": p, "ts": m.get("ts"), "src": "tool"}
            if m.get("tool_call_id") in cmds:
                c = cmds[m["tool_call_id"]]
                c["out"] = body[:4000] + ("\n... (%d more characters)" % (len(body) - 4000) if len(body) > 4000 else "")
                c["error"] = body.lstrip().startswith("Error")
                c["end"] = m.get("ts")
    mentioned = set(files)
    for tid, (fn, args, ts) in calls.items():                  # a file the model wrote counts when its path is mentioned in a message of the chat
        if fn == "write_file" and isinstance(args.get("path"), str) and args["path"] in mentioned:
            files[args["path"]]["written"] = True
    srt = lambda d: sorted(d.values(), key=lambda r: _num(r.get("ts")), reverse=True)  # noqa: E731
    return {"images": srt(images), "files": srt(files), "links": srt(links), "commands": [cmds[i] for i in reversed(order) if i in cmds]}
