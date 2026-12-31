"""Server side of the in-app file viewer (ui/fileview.js: on a phone or in the installed app a file link opens inside the page, in a frame).

Method: equivalence classes of the file kind (md / text / image / pdf / download / folder / missing / secret name / outside the root) x the request:
from the viewer (?view=1, Sec-Fetch-Dest iframe) and, as negative controls, a new tab (no view) and the raw file (?raw=1). Security: every path check
of fs_view.py / fsroots.py still applies to a view=1 request (secret file names and paths outside the roots are refused). One log line per
opened file, without the path.
Usage: python web/test_fs_viewer.py <scratch dir>        (needs fastapi and httpx)
"""
import logging
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TMP = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else tempfile.gettempdir()
os.makedirs(TMP, exist_ok=True)
sys.path.insert(0, HERE)

root = tempfile.mkdtemp(prefix="fsviewer_", dir=TMP)
outside = tempfile.mkdtemp(prefix="fsviewer_out_", dir=TMP)
for name, data in (("a.md", b"# T\n\ntext"), ("t.txt", b"plain"), ("d.pdf", b"%PDF-1.4\n"), ("z.zip", b"PK"), ("p.png", b"\x89PNG"), (".env", b"KEY=1")):
    with open(os.path.join(root, name), "wb") as f:
        f.write(data)
os.mkdir(os.path.join(root, "sub"))
with open(os.path.join(outside, "o.txt"), "wb") as f:
    f.write(b"outside-secret")
for k in ("FS_ROOTS", "FS_PRIVATE", "FS_MAX_FILE_MB"):
    os.environ.pop(k, None)
os.environ["FS_ROOTS"] = root

from fastapi import FastAPI
from fastapi.testclient import TestClient

import fs_view as fv

app = FastAPI()
app.include_router(fv.router)
C = TestClient(app, follow_redirects=False)
PHONE = "Mozilla/5.0 (Linux; Android 14) Mobile Safari/537.36"
PC = "Mozilla/5.0 (Windows NT 10.0)"
LOG = []


class Keep(logging.Handler):
    def emit(self, r):
        LOG.append(r.getMessage())


logging.getLogger("uvicorn.error").addHandler(Keep())
FAILS = []


def check(name, cond, extra=""):
    print("PASS" if cond else "FAIL", name, "" if cond else str(extra)[:200])
    if not cond:
        FAILS.append(name)


def get(path, view=True, dest="iframe", query="", ua=PHONE):
    q = "&".join(x for x in ("view=1" if view else "", query) if x)
    return C.get("/fs/0/" + path + ("?" + q if q else ""), headers={"sec-fetch-dest": dest, "sec-fetch-site": "same-origin", "user-agent": ua})


def csp(r):
    return r.headers.get("content-security-policy", "")


r = get("a.md")
check("viewer md: the viewer page, may be framed by our own pages only", r.status_code == 200 and "mdBody" in r.text and "frame-ancestors 'self'" in csp(r), csp(r))
r = get("sub/")
check("viewer folder: the listing page, framable by us only", r.status_code == 200 and "frame-ancestors 'self'" in csp(r) and "frame-ancestors 'none'" not in csp(r), csp(r))
for name in ("t.txt", "p.png"):
    r = get(name)
    check("viewer %s: the file itself under the sandbox CSP (framable by us)" % name, r.status_code == 200 and "sandbox" in csp(r) and "frame-ancestors 'self'" in csp(r), csp(r))
for name in ("d.pdf", "z.zip"):
    r = get(name)
    check("viewer %s: a page that offers the download, not an empty frame" % name,
          r.headers["content-type"].startswith("text/html") and 'href="?raw=1" download=' in r.text and "frame-ancestors 'self'" in csp(r), r.headers)
    r = get(name, query="raw=1")
    check("?raw=1 %s: the file itself" % name, not r.headers["content-type"].startswith("text/html"), r.headers["content-type"])
    r = get(name, view=False, dest="document")
    check("new tab %s: unchanged (the file itself)" % name, not r.headers["content-type"].startswith("text/html"), r.headers["content-type"])
r = get("gone.txt")
check("viewer missing file: the 404 page, framable by us only", r.status_code == 404 and "frame-ancestors 'self'" in csp(r), r.headers)
# security: the checks of fs_view / fsroots are not weakened by view=1
r = get(".env")
check("viewer: a secret file name is refused (403), view=1 changes nothing", r.status_code == 403 and "KEY=1" not in r.text, r.status_code)
r = C.get("/fs/0/../" + os.path.basename(outside) + "/o.txt?view=1", headers={"sec-fetch-dest": "iframe", "sec-fetch-site": "same-origin"})
check("viewer: a path outside the root is refused", r.status_code in (400, 403, 404) and "outside-secret" not in r.text, (r.status_code, r.text[:80]))
r = C.get("/fs/5/t.txt?view=1", headers={"sec-fetch-dest": "iframe", "sec-fetch-site": "same-origin"})
check("viewer: an unknown root index is refused", r.status_code in (403, 404), r.status_code)
r = C.get("/fs/0/t.txt?view=1", headers={"sec-fetch-dest": "iframe", "sec-fetch-site": "cross-site"})
check("viewer: a cross-site request is still refused", r.status_code == 403, r.status_code)
# redirects keep view=1 (a folder without the slash, the root without the slash, /fs/_open)
r = C.get("/fs/0/sub?view=1")
check("viewer folder without slash: the redirect keeps view=1", r.status_code == 307 and r.headers["location"].endswith("/sub/?view=1"), r.headers.get("location"))
r = C.get("/fs/0?view=1")
check("viewer root without slash: the redirect keeps view=1", r.status_code == 307 and r.headers["location"].endswith("/fs/0/?view=1"), r.headers.get("location"))
r = C.get("/fs/_open", params={"p": os.path.join(root, "t.txt"), "view": "1"})
check("/fs/_open with view=1: the redirect keeps view=1", r.status_code == 307 and r.headers["location"].endswith("t.txt?view=1"), r.headers.get("location"))
r = C.get("/fs/_open", params={"p": os.path.join(root, "t.txt")})
check("/fs/_open without view: unchanged", r.status_code == 307 and "view=1" not in r.headers["location"], r.headers.get("location"))
r = get("t.txt", view=False, dest="iframe")
check("inner frame of an older page: unchanged (the sandboxed file)", "sandbox" in csp(r))

del LOG[:]
get("a.md")
get("t.txt", view=False, dest="document", ua=PC)
get("t.txt", query="raw=1")
get("t.txt", view=False, dest="iframe")
check("log: one line per opened file (viewer / new window, phone / PC, extension), nothing for raw or inner frames, no path",
      LOG == ["fs open: viewer, phone, .md", "fs open: new window, PC, .txt"], LOG)

# the pages load the viewer script through a whitelist: a file that is not on it answers 404 and the feature is silently off
import claude_bridge as cb

app2 = FastAPI()
app2.include_router(cb.router)
r = TestClient(app2).get("/ui/fileview.js")
check("/ui/fileview.js is served", r.status_code == 200 and "fsView" in r.text, r.status_code)

print("failed:", len(FAILS))
sys.exit(1 if FAILS else 0)
