"""Syntax check of every page script: each web/ui/*.js file, the service worker, and every inline <script> block of the HTML pages,
parsed by `node --check` (a syntax error in one inline block once left the whole Claude page blank).

Method: a smoke test over the complete set of scripts (no sampling), with a negative control (a deliberately broken snippet must be
rejected, so a missing or misconfigured node cannot pass silently).

Usage:  python web/test_js_syntax.py <empty temp dir>        (needs node on PATH)
"""
import re, shutil, subprocess, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
tmp = Path(sys.argv[1] if len(sys.argv) > 1 else HERE / "_tmp_syntax").resolve()
shutil.rmtree(tmp, ignore_errors=True); tmp.mkdir(parents=True)
fails, n = [], 0


def node_check(path):
    return subprocess.run(["node", "--check", str(path)], capture_output=True, text=True, encoding="utf-8", timeout=60)


bad = tmp / "broken.js"
bad.write_text("function (", encoding="utf-8")
if node_check(bad).returncode == 0:
    fails.append("negative control: a broken script was accepted")

# Vendored, minified libraries (ui/mermaid.min.js, 2 MB) are not our code: node --check of that file timed out at 60 s on a loaded machine. They are skipped.
files = [f for f in sorted((HERE / "ui").glob("*.js")) if not f.name.endswith(".min.js")] + [HERE / "sw.js", HERE / "testlib" / "domstub.js"]
for f in files:
    if not f.exists():
        continue
    n += 1
    r = node_check(f)
    if r.returncode != 0:
        fails.append("%s: %s" % (f.name, r.stderr.strip()[:300]))
for page in sorted(HERE.glob("*.html")):
    text = page.read_text(encoding="utf-8")
    for i, m in enumerate(re.finditer(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", text, re.S)):
        p = tmp / ("%s_inline_%d.js" % (page.stem, i))
        p.write_text(m.group(1), encoding="utf-8")
        n += 1
        r = node_check(p)
        if r.returncode != 0:
            fails.append("%s inline script %d: %s" % (page.name, i, r.stderr.strip()[:300]))
for f in fails:
    print("FAIL " + f)
print("%d scripts checked, %d failed" % (n, len(fails)))
sys.exit(1 if fails or n == 0 else 0)
