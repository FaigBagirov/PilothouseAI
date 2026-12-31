"""Mermaid diagrams (web/ui/mermaid_blocks.js + the hook in web/ui/common.js): a ```mermaid block becomes a Code / Diagram block, other languages stay
plain code blocks, a syntax error leaves the code plus one "Diagram error" line, the library file is served from this server (no CDN) and carries its
licence notice.

Method: equivalence classes of the block language {mermaid, python, mermaid with an empty body} x render outcome {ok, error}; positive control (the
SVG of a fake `mermaid.render` reaches the block), negative controls (a non-mermaid block and an empty mermaid block are not touched; an error shows the
code and one line), boundary (a very long error message is cut), static checks of the wiring (whitelist, script tags, licence notice, no CDN URL).
The real mermaid library is NOT run here (it needs a browser): `window.mermaid` is a fake with the same two calls (initialize, render).
Run under node with the minimal DOM of web/testlib/domstub.js. Synthetic data only.
Usage:  python web/test_mermaid_blocks.py <empty temp dir>        (needs node on PATH)
"""
import json, re, shutil, subprocess, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
tmp = Path(sys.argv[1] if len(sys.argv) > 1 else HERE / "_tmp_mermaid").resolve()
shutil.rmtree(tmp, ignore_errors=True); tmp.mkdir(parents=True)
fails, passed = [], 0


def check(cond, what, extra=""):
    global passed
    if cond:
        passed += 1; print("ok   ", what)
    else:
        fails.append(what); print("FAIL ", what, str(extra)[:300])


def read(p):
    return Path(p).read_text(encoding="utf-8", errors="replace")


# ---- static wiring
bridge = read(HERE / "claude_bridge.py")
check('"mermaid_blocks.js"' in bridge and '"mermaid.min.js"' in bridge, "both mermaid files are in the /ui/ whitelist of claude_bridge.py")
for name in ("mermaid_blocks.js", "mermaid.min.js"):
    check((HERE / "ui" / name).is_file(), "web/ui/%s exists" % name)
for page in ("claude_live.html", "index.html", "fs_view.py"):
    t = read(HERE / page)
    check(t.find("/ui/mermaid_blocks.js") != -1 and t.find("/ui/mermaid_blocks.js") < t.find("/ui/common.js"), "%s loads mermaid_blocks.js before common.js" % page)
lib = read(HERE / "ui" / "mermaid.min.js")
check("@license" in lib and "DOMPurify" in lib, "the library keeps its @license comments")
blocks = read(HERE / "ui" / "mermaid_blocks.js")
check(re.search(r"https?://", blocks) is None, "mermaid_blocks.js contains no URL (the library is loaded from /ui/ only)")
check('securityLevel: "strict"' in blocks, "mermaid is initialised with securityLevel strict")
check((ROOT / "THIRD-PARTY-NOTICES.md").is_file() and "MIT License" in read(ROOT / "THIRD-PARTY-NOTICES.md"), "THIRD-PARTY-NOTICES.md carries the MIT notice")

DRIVER = r"""
const stub = require(process.argv[2]);
stub.install();
let renders = [];
window.mermaid = {
  initialize: function () {},
  render: function (id, code) {
    renders.push(code);
    if (/BAD/.test(code)) { return Promise.reject(new Error("Parse error on line 2\n" + "x".repeat(400))); }
    return Promise.resolve({ svg: "<svg></svg>" });
  }
};
require(process.argv[3]);     // mermaid_blocks.js
require(process.argv[4]);     // common.js
const sleep = ms => new Promise(r => setTimeout(r, ms));
function walk(n, f) { n.childNodes.forEach(c => { f(c); walk(c, f); }); }
function info(box) {
  const tags = [], classes = [], texts = [];
  walk(box, e => { if (e.tagName) { tags.push(e.tagName.toLowerCase()); classes.push(e.className || ""); } });
  return { cls: box.className, view: box.getAttribute("data-view"), tags: tags, classes: classes, text: box.textContent };
}
(async () => {
  const out = {};
  const run = (md) => { const c = document.createElement("div"); UX.renderRich(c, md); return c; };
  const ok = run("```mermaid\ngraph TD\n  A-->B\n```");
  const bad = run("```mermaid\nBAD diagram\n```");
  const py = run("```python\nprint(1)\n```");
  const empty = run("```mermaid\n   \n```");
  await sleep(300);
  out.ok = info(ok.childNodes[0]); out.bad = info(bad.childNodes[0]); out.py = info(py.childNodes[0]); out.empty = info(empty.childNodes[0]);
  out.renders = renders.length;
  out.badErr = bad.childNodes[0].textContent;
  process.stdout.write(JSON.stringify(out));
  process.exit(0);
})().catch(e => { process.stdout.write(JSON.stringify({ error: String(e && e.stack || e) })); process.exit(0); });
"""
(tmp / "driver.js").write_text(DRIVER, encoding="utf-8")
r = subprocess.run(["node", str(tmp / "driver.js"), str(HERE / "testlib" / "domstub.js"), str(HERE / "ui" / "mermaid_blocks.js"), str(HERE / "ui" / "common.js")],
                   capture_output=True, text=True, encoding="utf-8", timeout=120)
try:
    R = json.loads(r.stdout)
except Exception:
    R = {}
    fails.append("node run failed: " + (r.stderr or r.stdout)[:500]); print(fails[-1])
if R.get("error"):
    fails.append("driver error: " + R["error"][:400]); print(fails[-1]); R = {}
if R:
    o = R["ok"]
    check("mmblock" in o["cls"] and o["view"] == "diagram", "mermaid block: class mmblock, diagram view by default", o["cls"])
    check("svg" in o["tags"], "positive control: the SVG returned by render is in the block", o["tags"])
    check(o["text"].count("Copy") == 1 and "Code" in o["text"] and "Diagram" in o["text"], "the header has Copy and the Code / Diagram toggle", o["text"])
    b = R["bad"]
    check(b["view"] == "code" and "Diagram error: Parse error on line 2" in b["text"], "an error shows the code view and a 'Diagram error' line", b["text"][:200])
    check(len(R["badErr"].split("Diagram error: ")[1].split("BAD")[0]) < 200, "boundary: a very long error message is cut", len(R["badErr"]))
    p = R["py"]
    check("mmblock" not in p["cls"] and "svg" not in p["tags"] and "print(1)" in p["text"], "negative control: a python block stays a plain code block")
    e = R["empty"]
    check("mmblock" not in e["cls"], "negative control: an empty mermaid block is not drawn", e["cls"])
    check(R["renders"] == 2, "render was called once per mermaid block with a body (2)", R["renders"])
print("%d passed, %d failed" % (passed, len(fails)))
sys.exit(1 if fails else 0)
