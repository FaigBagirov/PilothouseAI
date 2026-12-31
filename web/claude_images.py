"""Images that Claude sessions mention, served to the Claude page (inline thumbnails and the gallery).

Rules: a file is served only if
  (1) it has an image extension AND its first bytes really are that kind of image (png, jpeg, gif, webp, svg);
  (2) its REAL path (symlinks and .. resolved) is inside the session's folder, the git worktree root of that folder or one of IMAGE_ROOTS;
  (3) it is not larger than MAX_BYTES.
The check on the roots comes first, so a path outside them answers 403 whether or not the file exists.
"""
import hashlib
import os
import re
import tempfile
import urllib.parse
from pathlib import Path

# Config constant: other folders (besides the session's own) from which images may be shown. CLAUDE_IMAGE_ROOTS (os.pathsep-separated: ";" on Windows, ":" elsewhere) adds more.
IMAGE_ROOTS = []        # none by default: a session may show images from its own folder and its git worktree root only
IMAGE_EXT = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg")
MAX_BYTES = 25 * 1024 * 1024
THUMB_DIR = Path(tempfile.gettempdir()) / "claude_page_thumbs"

_EXT_ALT = "png|jpe?g|gif|webp|svg"
# a path may contain spaces only inside quotes, backticks or markdown links; bare tokens end at whitespace
_PATTERNS = [
    re.compile(r"!\[[^\]]*\]\(\s*<?([^)\n>]+?\.(?:%s))>?(?:\s+\"[^\"]*\")?\s*\)" % _EXT_ALT, re.I),      # markdown image
    re.compile(r"\[[^\]]*\]\(\s*<?([^)\n>]+?\.(?:%s))>?\s*\)" % _EXT_ALT, re.I),                          # markdown link to an image
    re.compile(r"(file:///[^\s\"'<>)\]]+?\.(?:%s))" % _EXT_ALT, re.I),                                     # file:/// link
    re.compile(r"[\"'`]([^\"'`\n<>|*?]{1,300}?\.(?:%s))[\"'`]" % _EXT_ALT, re.I),                          # quoted path
    re.compile(r"(?<![\w/\\.:-])([A-Za-z]:[\\/][^\"'`<>|*?()\[\]\n]{1,260}?\.(?:%s))(?![\w])" % _EXT_ALT, re.I),  # Windows absolute (spaces allowed)
    re.compile(r"(?<![\w/\\.:-])((?:\./|\.\./)?(?:[\w.-]+[\\/])+[\w. -]*?[\w-]\.(?:%s))(?![\w])" % _EXT_ALT, re.I),   # relative with folders
    re.compile(r"(?<![\w/\\.:-])(/[\w.@+-]+(?:/[\w.@+ -]+)*\.(?:%s))(?![\w])" % _EXT_ALT, re.I),         # POSIX absolute
]


def extract_paths(text):
    """Image references found in a text, in order of appearance, without duplicates."""
    hits = []
    for pat in _PATTERNS:
        for m in pat.finditer(text or ""):
            p = m.group(1).strip()
            if p and "://" not in p.replace("file:///", ""):
                hits.append((m.start(1), m.end(1), p))
    hits.sort(key=lambda h: (h[0], -h[1]))
    found, end = [], -1
    for s0, e0, p in hits:
        if e0 <= end:                # lies inside a longer reference that was found already (a relative pattern hit the tail of 'D:\a b\c.png')
            continue
        end = max(end, e0)
        if p not in found:
            found.append(p)
    return found[:40]


def worktree_root(cwd):
    p = Path(cwd)
    for d in [p] + list(p.parents):
        if (d / ".git").exists():
            return str(d)
    return str(p)


def _norm(p):
    return os.path.normcase(os.path.realpath(p))


def allowed_roots(cwd):
    roots = list(IMAGE_ROOTS) + [x for x in os.environ.get("CLAUDE_IMAGE_ROOTS", "").split(os.pathsep) if x.strip()]
    if cwd:
        roots += [cwd, worktree_root(cwd)]
    out = []
    for r in roots:
        try:
            n = _norm(r)
        except (OSError, ValueError):
            continue
        if n not in out:
            out.append(n)
    return out


class ImageError(Exception):
    def __init__(self, status, text):
        super().__init__(text)
        self.status, self.text = status, text


def to_fs_path(raw, cwd):
    raw = (raw or "").strip()
    if not raw or len(raw) > 400 or "\x00" in raw or "\n" in raw:
        raise ImageError(400, "bad path")
    if raw.lower().startswith("file:///"):
        raw = urllib.parse.unquote(raw[8:])
        if not re.match(r"^[A-Za-z]:", raw):
            raw = "/" + raw
    if not os.path.isabs(raw):
        if not cwd:
            raise ImageError(403, "relative path without a session folder")
        raw = os.path.join(cwd, raw)
    # an alternate data stream (name.png:stream) or a device name is never an image file
    if ":" in raw[2:] or raw.startswith("\\\\"):
        raise ImageError(403, "path not allowed")
    return raw


def sniff(path):
    """Mime type from the first bytes, or None when the file is not one of the allowed image kinds."""
    with open(path, "rb") as f:
        head = f.read(4096)
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    h = head.lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    if (h.startswith(b"<svg") or h.startswith(b"<?xml") or h.startswith(b"<!--") or h.startswith(b"<!doctype svg")) and b"<svg" in h:
        return "image/svg+xml"
    return None


def _check(p, cwd):
    """-> (real, mime) for a candidate file path, or raises ImageError (the same rules for every candidate)."""
    try:
        real = os.path.realpath(p)
    except (OSError, ValueError):
        raise ImageError(403, "path not allowed")
    n = os.path.normcase(real)
    if not any(n == r or n.startswith(r.rstrip("\\/") + os.sep) for r in allowed_roots(cwd)):
        raise ImageError(403, "outside the allowed folders")
    if not (p.lower().endswith(IMAGE_EXT) and real.lower().endswith(IMAGE_EXT)):
        raise ImageError(415, "not an image file")
    if not os.path.isfile(real):
        raise ImageError(404, "image not found")
    if os.path.getsize(real) > MAX_BYTES:
        raise ImageError(413, "image is larger than %d MB" % (MAX_BYTES // 1048576))
    mime = sniff(real)
    if not mime:
        raise ImageError(415, "not an image file")
    return real, mime


def candidate_bases(cwd, raw, hints=()):
    """Folders to try for a RELATIVE image path, in order: the session folder; folders of absolute paths mentioned earlier in the session (most
    recent first) and, when the relative path starts with the name of such a folder or of one of its parents, the parent of that name
    (folder `ui-research/mock2` + relative `mock2/x.png` -> `ui-research/mock2/x.png`); the git worktree root of the session folder and the worktrees below it."""
    first = re.split(r"[\\/]+", raw.strip().lstrip("./\\"))[0].lower()
    bases = [cwd] if cwd else []
    for h in hints or ():
        bases.append(h)
        hp = Path(h)
        for x in [hp] + list(hp.parents):
            if x.name and x.name.lower() == first and str(x.parent) != str(x):
                bases.append(str(x.parent))
    if cwd:
        wr = worktree_root(cwd)
        bases.append(wr)
        try:
            bases += [str(d) for d in sorted((Path(wr) / ".claude" / "worktrees").glob("*"))[:20] if d.is_dir()]
            bases += [str(d) for d in sorted((Path(cwd) / ".claude" / "worktrees").glob("*"))[:20] if d.is_dir()]
        except OSError:
            pass
    out, seen = [], set()
    for b in bases:
        k = os.path.normcase(os.path.normpath(b))
        if k not in seen:
            seen.add(k)
            out.append(b)
    return out


_resolved = {}      # (cwd, raw) -> real path found through the hints (re-checked with isfile on every use)


def resolve_image(cwd, raw, hints=None):
    """-> (real path, mime). Raises ImageError(403 outside the roots / 404 missing / 413 too big / 415 not an image).
    A relative path that is not found under the session folder is also tried under the folders from `hints` (see candidate_bases);
    every candidate goes through the same checks (roots, extension, content, size). The 404 text lists what was tried."""
    p = to_fs_path(raw, cwd)
    try:
        return _check(p, cwd)
    except ImageError as e:
        if e.status != 404 or hints is None or os.path.isabs(raw.strip()) or raw.strip().lower().startswith("file:"):
            raise
    key = (cwd, raw)
    hit = _resolved.get(key)
    if hit and os.path.isfile(hit):
        try:
            return _check(hit, cwd)
        except ImageError:
            _resolved.pop(key, None)
    tried = [p]
    for base in candidate_bases(cwd, raw, hints)[:80]:
        cand = os.path.join(base, raw.strip())
        if cand in tried:
            continue
        try:
            res = _check(cand, cwd)
        except ImageError as e:
            if e.status != 403:                 # a folder outside the allowed roots is neither used nor named
                tried.append(cand)
            continue
        if len(_resolved) > 500:
            _resolved.clear()
        _resolved[key] = res[0]
        return res
    shown = tried[:4]
    raise ImageError(404, "image not found; tried: " + "; ".join(shown) + ("; +%d more" % (len(tried) - 4) if len(tried) > 4 else ""))


def thumbnail(real, mime, width):
    """Cached downscaled copy (Pillow), or None when it cannot be made (svg, gif, no Pillow, broken file): the caller then sends the file."""
    if mime in ("image/svg+xml", "image/gif") or width < 32:
        return None
    try:
        from PIL import Image
        st = os.stat(real)
        key = hashlib.sha1(("%s|%d|%d|%d" % (os.path.normcase(real), st.st_mtime_ns, st.st_size, width)).encode("utf-8")).hexdigest()
        THUMB_DIR.mkdir(parents=True, exist_ok=True)
        out = THUMB_DIR / (key + ".webp")
        if not out.exists():
            Image.MAX_IMAGE_PIXELS = 120_000_000
            with Image.open(real) as im:
                im.thumbnail((width, width))
                if im.mode not in ("RGB", "RGBA"):
                    im = im.convert("RGBA" if "transparency" in im.info or im.mode in ("LA", "PA") else "RGB")
                tmp = out.with_suffix(".tmp")
                im.save(tmp, "WEBP", quality=80)
                os.replace(tmp, out)
        return str(out)
    except Exception:
        return None
