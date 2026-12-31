"""Permission card of the Claude page (web/ui/console.js, makeCard / richCard): Write / Edit of a prose file (.md, .txt ...) is shown as formatted
text through the shared renderer (UX.renderRich, DOM built with textContent); code files, Bash and other tools stay in a monospace <pre>.

Method: equivalence classes of the tool (Write / Edit / Bash) x file kind (prose / code / README-like name without extension), positive controls
(formatted elements exist, no raw markup characters left), negative controls (code file and Bash stay <pre> with the raw text), security
negative control (OWASP XSS Prevention Cheat Sheet: untrusted text is never inserted as HTML: an <img onerror>, a <script> and a javascript: link
in the file text must not become elements, and no innerHTML assignment happens), boundary (empty content, missing file_path).
Run under node with the minimal DOM of web/testlib/domstub.js. Synthetic data only.
Usage:  python web/test_perm_card.py <empty temp dir>        (needs node on PATH)
"""
import json, shutil, subprocess, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
tmp = Path(sys.argv[1] if len(sys.argv) > 1 else HERE / "_tmp_perm_card").resolve()
shutil.rmtree(tmp, ignore_errors=True); tmp.mkdir(parents=True)
fails, passed = [], 0


def check(cond, what, extra=""):
    global passed
    if cond:
        passed += 1; print("ok   ", what)
    else:
        fails.append(what); print("FAIL ", what, str(extra)[:300])


DRIVER = r"""
const stub = require(process.argv[2]);
stub.install();
require(process.argv[3]);     // common.js: UX.renderRich
require(process.argv[4]);     // console.js
const MD = "# Plan title\n\nSome **bold** words and `inline code`.\n\n- first item\n- second item";
const XSS = "<img src=x onerror=\"window.__x=1\"> <script>window.__x=1</script> [click](javascript:window.__x=1)";
const cases = {
  write_md: { tool: "Write", input: { file_path: "/p/notes.md", content: MD } },
  edit_txt: { tool: "Edit", input: { file_path: "/p/a.txt", old_string: "old **x**", new_string: "new **y**" } },
  write_readme: { tool: "Write", input: { file_path: "/p/README", content: MD } },
  write_py: { tool: "Write", input: { file_path: "/p/a.py", content: MD } },
  bash: { tool: "Bash", input: { command: MD } },
  xss_md: { tool: "Write", input: { file_path: "/p/x.md", content: XSS } },
  empty_md: { tool: "Write", input: { file_path: "/p/e.md", content: "" } },
  no_path: { tool: "Write", input: { content: MD } },
  win_path: { tool: "Write", input: { file_path: "C:\\proj\\docs\\n.markdown", content: "**b**" } },
};
const live = document.createElement("div"), bar = document.createElement("div"), cards = document.createElement("div");
document.body.appendChild(bar); document.body.appendChild(cards); document.body.appendChild(live);
let current = [];
function api(path) {
  if (path.indexOf("status/") >= 0) { return Promise.resolve({ locked: true, allowed: true, busy: true, state: "running", relay: false, approvals: current }); }
  if (path.indexOf("events/") >= 0) { return Promise.resolve({ events: [], seq: 0 }); }
  return Promise.resolve({});
}
ConsoleUI.init({ live: live, bar: bar, cards: cards, api: api, toast: function () {}, onTurnEnd: function () { return Promise.resolve(); } });
const sleep = ms => new Promise(r => setTimeout(r, ms));
function walk(n, f) { n.childNodes.forEach(c => { f(c); walk(c, f); }); }
(async () => {
  ConsoleUI.setSession("local_aaaaaaaa-0000-4000-8000-000000000001");
  const out = {};
  const sets0 = stub.DOM.innerHTMLSets;
  for (const k of Object.keys(cases)) {
    current = [{ request_id: "r_" + k, tool: cases[k].tool, input: cases[k].input, status: "pending" }];
    for (let i = 0; i < 30 && !cards.childNodes.some(c => c.getAttribute && c.getAttribute("data-rid") === "r_" + k); i++) { await sleep(100); }
    const card = cards.childNodes.find(c => c.getAttribute && c.getAttribute("data-rid") === "r_" + k);
    if (!card) { out[k] = { missing: true }; continue; }
    const tags = [], classes = []; walk(card, e => { if (e.tagName) { tags.push(e.tagName.toLowerCase()); classes.push(e.className || ""); } });
    out[k] = { tags: tags, classes: classes, text: card.textContent, hasMd: classes.some(c => c.indexOf("con-card-md") >= 0) };
    current = [];
    await sleep(700);
  }
  out.innerHTMLSets = stub.DOM.innerHTMLSets - sets0;
  out.x = typeof window.__x === "undefined" ? null : window.__x;
  process.stdout.write(JSON.stringify(out));
  process.exit(0);
})().catch(e => { process.stdout.write(JSON.stringify({ error: String(e && e.stack || e) })); process.exit(0); });
"""
(tmp / "driver.js").write_text(DRIVER, encoding="utf-8")
r = subprocess.run(["node", str(tmp / "driver.js"), str(HERE / "testlib" / "domstub.js"), str(HERE / "ui" / "common.js"), str(HERE / "ui" / "console.js")],
                   capture_output=True, text=True, encoding="utf-8", timeout=180)
try:
    R = json.loads(r.stdout)
except Exception:
    R = {}
    fails.append("node run failed: " + (r.stderr or r.stdout)[:500]); print(fails[-1])
if R.get("error"):
    fails.append("driver error: " + R["error"][:400]); print(fails[-1]); R = {}
if R:
    miss = [k for k, v in R.items() if isinstance(v, dict) and v.get("missing")]
    check(not miss, "every case drew a card", miss)
    w = R["write_md"]
    check(w["hasMd"] and "strong" in w["tags"] and "li" in w["tags"] and "pre" not in w["tags"] and "**" not in w["text"], "Write x.md: formatted (strong, li), no <pre>, no raw ** left", w)
    check("File: /p/notes.md" in w["text"], "the card names the file")
    e = R["edit_txt"]
    check(e["hasMd"] and "was:" in e["text"] and "now:" in e["text"] and e["tags"].count("strong") == 2 and "**" not in e["text"], "Edit a.txt: both 'was:' and 'now:' parts formatted", e)
    check(R["write_readme"]["hasMd"], "README without an extension counts as prose")
    check(R["win_path"]["hasMd"] and "strong" in R["win_path"]["tags"], "a Windows path with backslashes and .markdown is recognised")
    p = R["write_py"]
    check(not p["hasMd"] and "pre" in p["tags"] and "strong" not in p["tags"] and "**bold**" in p["text"], "negative control: Write a.py stays a raw monospace <pre>", p)
    b = R["bash"]
    check(not b["hasMd"] and "pre" in b["tags"] and "strong" not in b["tags"], "negative control: Bash stays a raw <pre>", b)
    x = R["xss_md"]
    check(x["hasMd"] and "img" not in x["tags"] and "script" not in x["tags"] and "onerror" in x["text"], "security: <img onerror> and <script> in a .md stay visible text, no element", x)
    check(R["x"] is None, "security: the payload never ran (window.__x unset)")
    check(R["innerHTMLSets"] == 0, "security: no innerHTML assignment while drawing the cards", R["innerHTMLSets"])
    check(R["empty_md"]["hasMd"], "boundary: empty content still draws a card without an error")
    check(not R["no_path"]["hasMd"] and "pre" in R["no_path"]["tags"], "boundary: no file_path -> the old <pre> card")
print("%d passed, %d failed" % (passed, len(fails)))
sys.exit(1 if fails else 0)
