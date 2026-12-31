"""Folders that a session's transcript mentions (absolute Windows paths), newest first. Used by the Claude page to find images that a session names
with a RELATIVE path (e.g. `mock2\1_work.png`) although the files live in another folder the session talked about earlier.
Incremental: only the bytes appended since the last call are parsed (cached per file by offset). Python standard library only."""
import json
import os
import re
import threading

_PATH = re.compile(r"(?<![\w])[A-Za-z]:[\\/][^\"'`<>|*?\r\n\t]{1,260}")
_cache = {}      # path -> {"off": int, "dirs": {dir: last line no}, "n": int}
_lock = threading.Lock()
MAX_DIRS = 400


def _strings(o, out):
    if isinstance(o, str):
        out.append(o)
    elif isinstance(o, list):
        for x in o:
            _strings(x, out)
    elif isinstance(o, dict):
        for v in o.values():
            _strings(v, out)


def _existing_dir(raw):
    """Longest existing directory that is a prefix of the matched text (a match may run on into prose after a space)."""
    raw = raw.rstrip(" .,;:)]}\\/")
    parts = raw.replace("/", "\\").split(" ")
    for k in range(len(parts), 0, -1):
        cand = " ".join(parts[:k]).rstrip(" .,;:)]}\\/")
        if len(cand) < 4:
            break
        try:
            if os.path.isdir(cand):
                return os.path.normpath(cand)
            if os.path.isfile(cand):
                return os.path.dirname(os.path.normpath(cand))
        except (OSError, ValueError):
            pass
    return None


def scan(path):
    """Parse the new part of the file; -> {raw path text: line number of last mention}."""
    try:
        size = os.path.getsize(path)
    except OSError:
        return {}
    with _lock:
        ent = _cache.get(str(path))
        if not ent or size < ent["off"]:
            ent = {"off": 0, "raw": {}, "n": 0}
        if size == ent["off"]:
            return ent["raw"]
        off, n = ent["off"], ent["n"]
    try:
        with open(path, "rb") as f:
            f.seek(off)
            data = f.read()
    except OSError:
        return {}
    cut = data.rfind(b"\n") + 1
    raw = dict(ent["raw"])
    for line in data[:cut].split(b"\n"):
        n += 1
        if b":\\\\" not in line and b":/" not in line:
            continue
        try:
            o = json.loads(line)
        except Exception:
            continue
        strs = []
        _strings(o, strs)               # messages, tool calls / results, queued prompts, attachments: any record may mention a folder
        for s in strs:
            for m in _PATH.finditer(s):
                raw[m.group(0)] = n
        if len(raw) > MAX_DIRS * 3:
            for k in sorted(raw, key=raw.get)[:len(raw) - MAX_DIRS * 2]:
                raw.pop(k)
    with _lock:
        _cache[str(path)] = {"off": off + cut, "raw": raw, "n": n}
    return raw


def hint_dirs(path, limit=60):
    """Existing folders mentioned in the transcript, most recent mention first (no duplicates)."""
    raw = scan(path)
    out, seen = [], set()
    for text in sorted(raw, key=raw.get, reverse=True):
        d = _existing_dir(text)
        if d and os.path.normcase(d) not in seen:
            seen.add(os.path.normcase(d))
            out.append(d)
            if len(out) >= limit:
                break
    return out
