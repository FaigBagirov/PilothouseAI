"""Read-only file viewer: GET /fs/<root index>/<path below the root>, e.g. /fs/0/docs/STATUS.md.

What it serves is decided by fsroots.py ([fs] roots; EMPTY by default = nothing at all). Anyone who can log in to this site can read every
file under the roots (except the secret names and the app's own folders, see fsroots.py), so list only folders you mean to share.

URLs use the index of the root in the config, not a drive letter or an absolute path: the same scheme works on every OS, a URL can never name
a place outside the roots, and relative links between files of one root keep working. /fs/_open?p=<path as written in a message>
(a Windows path, file:///... URL or an absolute POSIX path) redirects to that URL when the path is inside a root, else shows "Not allowed".

Protection (in this order): the login middleware of server.py (the w_media cookie: a link opened in a new tab sends no Authorization
header), a same-origin check (Origin must equal Host; Sec-Fetch-Site cross-site / same-site refused), the path rules of fsroots.py, then:
  * a content-type allow-list: images (not SVG), audio, video and PDF inline; text files (including .html, .htm, .svg, .xml, .css, .js) as
    text/plain, so markup is shown, never rendered; everything else as a download;
  * X-Content-Type-Options: nosniff on every answer; a strict CSP (sandbox, nothing loads except same-origin media) on every file except
    PDF (Chrome does not draw a PDF under a sandbox CSP; the PDF viewer runs in its own process and the answer still carries nosniff and
    X-Frame-Options); our own pages (listing, errors, the .md viewer) allow only same-origin scripts and styles;
  * size caps: FS_MAX_FILE_MB per file (413), LIST_MAX entries per listing, MD_MAX for the formatted .md view (bigger -> raw text link).
GET never writes. Known limit (accepted): the path is checked, then opened when the answer is sent; a local process that can write inside a
root could swap a folder for a junction in between (it could read the target itself anyway), and hard links cannot be told apart. Comparing
an fstat of the opened file would need streaming from our own handle instead of FileResponse (Range requests for video), so it is not done.
"""
import html
import logging
import os
import re
import time
from itertools import islice
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response

import fsroots
from fsroots import FsError


def _same_origin(request: Request):
    """A foreign page must not read or embed files: Origin (when sent) must name this host, and a cross-site / same-site fetch is refused."""
    origin = request.headers.get("origin")
    if origin and origin.split("://", 1)[-1] != request.headers.get("host", ""):
        raise HTTPException(403, "cross-origin request refused")
    if request.headers.get("sec-fetch-site", "") in ("cross-site", "same-site"):
        raise HTTPException(403, "cross-site request refused")


router = APIRouter(dependencies=[Depends(_same_origin)])
_log = logging.getLogger("uvicorn.error")

LIST_MAX = 2000             # entries shown in a folder listing
# Entries read from disk at most (the review's suggested value). Measured with test_fs_view (Windows, NTFS, local disk, loopback,
# login on): a listing that reads 5 000 entries took about 1.5 s, while a parallel small request took about 0.01 s, because the routes are
# plain `def` (thread pool) and never stall the event loop. A bigger folder shows a "list is cut" line.
SCAN_MAX = 5000
MD_MAX = 1024 * 1024        # a bigger .md is not formatted: the viewer offers the raw text

MEDIA_TYPES = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp", ".bmp": "image/bmp",
    ".ico": "image/x-icon", ".avif": "image/avif",
    ".mp4": "video/mp4", ".m4v": "video/mp4", ".webm": "video/webm", ".mov": "video/quicktime", ".ogv": "video/ogg",
    ".mp3": "audio/mpeg", ".wav": "audio/wav", ".ogg": "audio/ogg", ".oga": "audio/ogg", ".opus": "audio/ogg", ".m4a": "audio/mp4",
    ".aac": "audio/aac", ".flac": "audio/flac",
    ".pdf": "application/pdf",
}
TEXT_EXT = {".txt", ".md", ".markdown", ".log", ".json", ".jsonl", ".csv", ".tsv", ".py", ".js", ".mjs", ".ts", ".yaml", ".yml", ".ini", ".cfg",
            ".toml", ".cmd", ".bat", ".ps1", ".sh", ".xml", ".sql", ".diff", ".patch", ".c", ".cpp", ".h", ".java", ".go", ".rs", ".rb", ".php",
            ".tex", ".rst", ".srt", ".vtt", ".css", ".html", ".htm", ".svg", ".xhtml"}
TEXT_NAMES = {"readme", "license", "makefile", "dockerfile"}
MD_EXT = {".md", ".markdown"}

FILE_CSP = "sandbox; default-src 'none'; img-src 'self'; media-src 'self'; style-src 'unsafe-inline'; frame-ancestors 'self'; base-uri 'none'; form-action 'none'"
PAGE_CSP = ("default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self'; connect-src 'self'; "
            "frame-ancestors 'self'; base-uri 'none'; form-action 'none'")      # 'self': the in-app viewer (ui/fileview.js) shows these pages in a frame of our own page
CLOSE_HREF = "/claude/live"

_CSS = ("body{font:15px/1.5 system-ui,sans-serif;margin:0;padding:16px 64px 16px 16px;background:#14161a;color:#dde1e7}a{color:#7cb7ff;text-decoration:none}"
        "a:hover{text-decoration:underline}h1{font-size:18px;word-break:break-all}table{border-collapse:collapse;width:100%}"
        "td{padding:6px 8px;border-bottom:1px solid #2a2e35;vertical-align:top}td.n{word-break:break-all}td.m{color:#8a919c;white-space:nowrap;text-align:right}"
        "a.btn{display:inline-block;padding:8px 14px;border:1px solid #3a6ea5;border-radius:6px;background:#1d3b5c;color:#fff}"
        ".err{padding:12px;border:1px solid #6b2b2b;background:#2a1717;border-radius:6px}"
        ".fsclose{position:fixed;top:8px;right:8px;display:inline-flex;align-items:center;justify-content:center;min-width:44px;min-height:44px;"
        "border-radius:8px;background:rgba(255,255,255,.12);color:#fff;font-size:18px;text-decoration:none}")


def _headers(extra=None):
    h = {"X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-cache", "Referrer-Policy": "no-referrer",
         "Cross-Origin-Resource-Policy": "same-origin", "X-DNS-Prefetch-Control": "off"}
    h.update(extra or {})
    return h


def _page(status, title, body):
    doc = ('<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
           '<title>%s</title><style>%s</style></head><body>%s<a class="fsclose" id="fsClose" href="%s" title="Close" aria-label="Close">&#10005;</a><script src="/ui/fsclose.js"></script></body></html>'
           % (html.escape(title), _CSS, body, CLOSE_HREF))
    return HTMLResponse(doc, status_code=status, headers=_headers({"Cache-Control": "no-store", "Content-Security-Policy": PAGE_CSP}))


def _no_view_page(name):
    """Inside the in-app viewer (ui/fileview.js) a PDF or a download would show an empty frame (Android draws no PDF in a frame): say so and offer the
    file as a download, which needs no second window."""
    return _page(200, name, '<h1>%s</h1><div class="err">This file is not shown inside the app.</div>'
                            '<p><a class="btn" href="?raw=1" download="%s">Download</a></p>' % (html.escape(name), html.escape(name, quote=True)))


def _log_open(request, ext):
    """One line per file opened from a page: how (in-app viewer or a new window), on a phone or a PC, and the extension. No path, no content."""
    dest = request.headers.get("sec-fetch-dest", "")
    if dest not in ("document", "iframe") or request.query_params.get("raw") == "1":
        return
    how = "viewer" if request.query_params.get("view") == "1" else ("new window" if dest == "document" else "")
    if how:
        phone = re.search(r"Android|iPhone|iPad|Mobile", request.headers.get("user-agent", ""))
        _log.warning("fs open: %s, %s, %s", how, "phone" if phone else "PC", ext if re.fullmatch(r"\.[a-z0-9]{1,8}", ext) else "other")


def error_page(e):
    title = {403: "Not allowed", 404: "Not found", 400: "Bad path", 413: "Too large"}.get(e.status, "Error")
    note = ("Only the folders listed in the [fs] roots setting can be viewed, read-only." if e.status == 403 else "")
    body = '<h1>%s</h1><div class="err">%s<br>%s</div><p><a href="/fs/">Allowed folders</a></p>' % (html.escape(title), html.escape(e.text), html.escape(note))
    return _page(e.status, title, body)


def _fmt_size(n):
    for u in ("B", "KB", "MB", "GB"):
        if n < 1024 or u == "GB":
            return ("%d %s" % (n, u)) if u == "B" else ("%.1f %s" % (n, u))
        n /= 1024.0


def roots_page():
    rs = fsroots.roots()
    if not rs:
        return error_page(FsError(403, "no folders are allowed: the [fs] roots list in config.toml is empty (the safe default)"))
    rows = "".join('<tr><td class="n">&#128193; <a href="/fs/%d/">%s</a></td></tr>' % (i, html.escape(r)) for i, r in enumerate(rs))
    return _page(200, "Allowed folders", "<h1>Allowed folders</h1><table>%s</table>" % rows)


def listing(real, index):
    rows, shown = [], 0
    try:
        with os.scandir(real) as it:
            entries = list(islice(it, SCAN_MAX))
        entries.sort(key=lambda x: (not x.is_dir(follow_symlinks=False), x.name.lower()))
    except OSError as e:
        raise FsError(403, "cannot list this folder: %s" % e.__class__.__name__)
    for en in entries:
        if shown >= LIST_MAX:
            rows.append('<tr><td colspan="2">... the list is cut at %d entries</td></tr>' % LIST_MAX)
            break
        try:
            fsroots.check_segment(en.name)
            er = os.path.realpath(en.path)
            fsroots.check_real(er, [en.name])            # secrets, private folders and links that lead out of the roots are not even listed
            st = os.stat(er)
            isdir = os.path.isdir(er)
        except (FsError, OSError, ValueError):
            continue
        shown += 1
        href = quote(en.name, safe="") + ("/" if isdir else "")
        meta = "%s &nbsp; %s" % (time.strftime("%Y-%m-%d %H:%M", time.localtime(st.st_mtime)), "" if isdir else _fmt_size(st.st_size))
        rows.append('<tr><td class="n">%s<a href="%s">%s</a></td><td class="m">%s</td></tr>' % ("&#128193; " if isdir else "", href, html.escape(en.name), meta))
    root = fsroots.roots()[int(index)]
    up = '<tr><td class="n"><a href="../">.. (up)</a></td><td></td></tr>' if os.path.normcase(real) != os.path.normcase(root) else ""
    body = "<h1>%s</h1><table>%s%s</table>" % (html.escape(real), up, "".join(rows) or '<tr><td colspan="2">empty folder</td></tr>')
    return _page(200, real, body)


def _is_utf8(real):
    try:
        with open(real, "rb") as f:
            head = f.read(65536)
    except OSError:
        return True
    for cut in range(4):                                   # a multi-byte character may be cut at the end of the sample
        try:
            head[:len(head) - cut].decode("utf-8")
            return True
        except UnicodeDecodeError:
            continue
    return False


def file_response(real):
    ext = os.path.splitext(real)[1].lower()
    name = os.path.basename(real)
    size = os.path.getsize(real)
    if size > fsroots.max_file_bytes():
        raise FsError(413, "the file is bigger than the [fs] max_file_mb limit")
    mt = MEDIA_TYPES.get(ext)
    if mt is None and (ext in TEXT_EXT or name.lower() in TEXT_NAMES):
        mt = "text/plain; charset=utf-8" if _is_utf8(real) else "text/plain"     # markup (.html, .svg ...) is shown as text, never rendered
    if mt is None:
        return FileResponse(real, media_type="application/octet-stream",
                            headers=_headers({"Content-Disposition": "attachment; filename*=UTF-8''" + quote(name, safe=""), "Content-Security-Policy": FILE_CSP}))
    h = {"Content-Disposition": "inline; filename*=UTF-8''" + quote(name, safe="")}
    if ext == ".pdf":
        h["X-Frame-Options"] = "SAMEORIGIN"                 # no sandbox CSP: Chrome does not draw a PDF under it
    else:
        h["Content-Security-Policy"] = FILE_CSP
    return FileResponse(real, media_type=mt, headers=_headers(h))       # Starlette answers Range requests (video seeking)


MD_PAGE = """<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>%(name)s</title><link rel="stylesheet" href="/ui/common.css"><style>
body{font:15px/1.55 system-ui,sans-serif;margin:0;background:#14161a;color:#dde1e7}
.bar{position:sticky;top:0;z-index:2;display:flex;flex-wrap:wrap;gap:6px;align-items:center;padding:8px 64px 8px 16px;background:#14161a;border-bottom:1px solid #2a2e35}
.bar .name{flex:1 1 200px;min-width:0;word-break:break-all;color:#8a919c;font-size:13px}
.bar a.btn,.bar button.btn{display:inline-block;padding:8px 14px;border:1px solid #3a6ea5;border-radius:6px;background:#1d3b5c;color:#fff;text-decoration:none;font:inherit;font-size:14px;cursor:pointer}
.bar .btn.on{font-weight:700;outline:2px solid #3a6ea5}
.fsclose{position:absolute;top:4px;right:8px;display:inline-flex;align-items:center;justify-content:center;min-width:44px;min-height:44px;border:0;border-radius:8px;background:rgba(255,255,255,.12);color:#fff;font-size:18px;cursor:pointer}
.doc{max-width:960px;margin:0 auto;padding:12px 16px 40px;overflow-wrap:anywhere}
.doc.wl{position:relative;padding-left:52px}.doc.wl>[data-ln]{position:relative}
.doc.wl>[data-ln]::before{content:attr(data-ln);position:absolute;left:-46px;width:36px;text-align:right;font:11px/1.9 ui-monospace,Consolas,monospace;color:#8a919c;opacity:.75;user-select:none;-webkit-user-select:none}
pre.src{margin:0;padding:12px 16px 40px;white-space:pre-wrap;word-break:break-word;font:13px/1.45 ui-monospace,Consolas,monospace}
pre.src.srcn .sl{display:block;position:relative;padding-left:48px;min-height:1.45em}
pre.src.srcn .sl::before{content:attr(data-n);position:absolute;left:4px;width:34px;text-align:right;color:#8a919c;opacity:.75;user-select:none;-webkit-user-select:none;font-size:11px}
.note{padding:12px 16px;color:#8a919c}
</style></head><body><div class="bar"><span class="name" id="mdName">%(name)s</span>
<a class="btn" id="mdFmt" href="?">Formatted</a><a class="btn" id="mdSrc" href="?src=1">Source</a><a class="btn" href="?raw=1">Raw</a>
<button class="btn" type="button" id="mdLn">Line numbers</button>
<button class="fsclose" type="button" id="mdClose" title="Close" aria-label="Close">&#10005;</button></div>
<main id="mdBody" data-size="%(size)d" data-max="%(max)d"><div class="note">Loading...</div></main>
<script src="/ui/mermaid_blocks.js"></script><script src="/ui/common.js"></script><script src="/ui/mdview.js"></script><script src="/ui/fsclose.js"></script></body></html>"""


def md_page(real):
    """The .md viewer: a fixed page that holds no file text; ui/mdview.js fetches ?raw=1 and renders it with the shared renderer (ui/common.js:
    createElement / textContent only, so raw HTML in the file stays text)."""
    doc = MD_PAGE % {"name": html.escape(os.path.basename(real)), "size": os.path.getsize(real), "max": MD_MAX}
    return HTMLResponse(doc, headers=_headers({"Cache-Control": "no-store", "Content-Security-Policy": PAGE_CSP}))


@router.get("/fs/_roots.json")
def fs_roots_json():
    """For the pages: which paths in messages may become viewer links (the server checks every request again)."""
    return JSONResponse({"roots": fsroots.roots(), "case_insensitive": fsroots.IS_WIN}, headers=_headers({"Cache-Control": "no-store"}))


@router.get("/fs/_open")
def fs_open(p: str = "", view: str = ""):
    try:
        real = fsroots.from_user_path(p)
        if not os.path.exists(real):
            raise FsError(404, "not found")
        url = fsroots.url_of(real)
        return RedirectResponse(url + ("/" if os.path.isdir(real) and not url.endswith("/") else "") + ("?view=1" if view == "1" else ""), status_code=307,
                                headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
    except FsError as e:
        return error_page(e)


@router.get("/fs")
@router.get("/fs/")
def fs_index():
    return roots_page()


@router.get("/fs/{index}")
def fs_root_noslash(request: Request, index: str):
    if not index.isdigit() or len(index) > 3:
        return error_page(FsError(403, "path not allowed"))
    return RedirectResponse("/fs/%s/" % index + ("?view=1" if request.query_params.get("view") == "1" else ""), status_code=307)


@router.get("/fs/{index}/{rest:path}")
def fs_get(request: Request, index: str, rest: str = ""):         # plain def: Starlette runs it in its thread pool (disk I/O off the event loop)
    try:
        real, trailing = fsroots.resolve(index, rest)
        if os.path.isdir(real):
            if not trailing:
                return RedirectResponse(quote(request.url.path, safe="/") + "/" + ("?view=1" if request.query_params.get("view") == "1" else ""), status_code=307)
            _log_open(request, "folder")
            return listing(real, index)
        if not os.path.isfile(real):
            raise FsError(403, "not a regular file")
        ext = os.path.splitext(real)[1].lower()
        _log_open(request, ext)
        if ext in MD_EXT and request.query_params.get("raw") != "1":
            return md_page(real)
        resp = file_response(real)
        if request.query_params.get("view") == "1" and request.query_params.get("raw") != "1" and (ext == ".pdf" or resp.headers.get("content-disposition", "").startswith("attachment")):
            return _no_view_page(os.path.basename(real))        # the in-app viewer asks: a PDF or a download would be an empty frame
        return resp
    except FsError as e:
        return error_page(e)
