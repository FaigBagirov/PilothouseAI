"""Message rendering of web/ui/common.js (UX.renderRich / UX.renderMarkdown), run under node with a minimal DOM (web/testlib/domstub.js).

Method (named per check below): equivalence classes of the markup, boundary values of the list start number, and negative controls
(markup that must stay literal text, and HTML / script injection that must never become an element).
Basis of the expected output: CommonMark 0.31 section 5.2 (an ordered list keeps the start number of its first item), the GitHub
"alerts" syntax for callouts (> [!NOTE] / [!TIP] / [!IMPORTANT] / [!WARNING] / [!CAUTION]), and the renderer's own contract in
common.js (only createElement / textContent; :color[...] / :big / :small / ==mark== / ~~strike~~).
Security basis: OWASP XSS Prevention Cheat Sheet, rule "never insert untrusted data as HTML": message text must only ever reach the
page as text nodes, so no <script>, <img>, <iframe> element and no on* attribute may appear, and javascript: links stay text.

Usage:  python web/test_render_md.py <empty temp dir>        (needs node on PATH)
"""
import json, os, shutil, subprocess, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
tmp = Path(sys.argv[1] if len(sys.argv) > 1 else HERE / "_tmp_render").resolve()
shutil.rmtree(tmp, ignore_errors=True); tmp.mkdir(parents=True)
fails, passed = [], 0


def check(cond, what, extra=""):
    global passed
    if cond:
        passed += 1
    else:
        fails.append(what)
        print("FAIL " + what + ("  " + str(extra)[:400] if extra else ""))


DRIVER = r"""
const stub = require(process.argv[2]);
stub.install();
require(process.argv[3]);
const cases = JSON.parse(require("fs").readFileSync(process.argv[4], "utf8"));
const out = {};
for (const [k, text] of Object.entries(cases)) {
  const box = document.createElement("div");
  const before = stub.DOM.innerHTMLSets;
  let err = null;
  try { UX.renderRich(box, text); } catch (e) { err = String(e && e.stack || e); }
  const tags = [], attrs = [];
  (function walk(n) { n.children.forEach(c => { tags.push(c.tagName.toLowerCase()); Object.keys(c.attrs).forEach(a => attrs.push(a)); walk(c); }); })(box);
  out[k] = { html: box.innerHTML, text: box.textContent, tags: tags, attrs: attrs, innerHTML: stub.DOM.innerHTMLSets - before, err: err };
}
process.stdout.write(JSON.stringify(out));
"""

CASES = {
    # boundary values of the ordered-list start (CommonMark 5.2): 1 (default, no attribute), 2 (the reported case), 10 (two digits)
    "ol1": "1. one\n2. two",
    "ol2": "2. two\n3. three",
    "ol10": "10. ten\n11. eleven",
    "olgap": "1. a\n5. b\n6. c",              # a number that differs from the expected one is kept on the item
    "ul": "- a\n- b",
    "nested": "1. top\n   - inner\n2. next",
    # callouts: every kind of the GitHub alert syntax, one with a title on the marker line, one unknown kind (negative control)
    "co_note": "> [!NOTE]\n> body text", "co_tip": "> [!TIP]\n> x", "co_imp": "> [!IMPORTANT]\n> x",
    "co_warn": "> [!WARNING]\n> **careful** here", "co_caut": "> [!CAUTION]\n> x",
    "co_title": "> [!TIP] Next steps\n> do it",
    "co_unknown": "> [!FOO]\n> plain quote",
    # inline markup classes and their negative controls
    "hl": "a ==key number== b", "hl_code": "x a==b==c y",
    "red": ":red[alarm] ok", "green": ":green[fine]", "small": ":small[abc123]", "big": ":big[Title]",
    "bogus": ":pink[not a colour]", "unclosed": ":red[never closed",
    "nested_inline": ":red[**bold red**]",
    "strike": "~~gone~~", "hr": "above\n\n---\n\nbelow",
    "deep": ":red[" * 20 + "x" + "]" * 20,
    # injection: plain, inside markup, inside a table, inside a callout, in link text, and a javascript: link
    "inj_script": "<script>alert(1)</script>",
    "inj_img": "<img src=x onerror=alert(1)>",
    "inj_red": ":red[<img src=x onerror=alert(1)>]",
    "inj_hl": "==<script>x</script>==",
    "inj_table": "| a | b |\n|---|---|\n| <iframe src=x></iframe> | <b onclick=x>y</b> |",
    "inj_callout": "> [!WARNING] <script>t</script>\n> <img src=x onerror=alert(2)>",
    "inj_link": "[<img src=x onerror=1>](https://example.org/)",
    "js_link": "[click](javascript:alert(1))",
    "inj_list": "2. <svg onload=alert(1)>",
}

case_file = tmp / "cases.json"
case_file.write_text(json.dumps(CASES), encoding="utf-8")
drv = tmp / "driver.js"
drv.write_text(DRIVER, encoding="utf-8")
p = subprocess.run(["node", str(drv), str(HERE / "testlib" / "domstub.js"), str(HERE / "ui" / "common.js"), str(case_file)],
                   capture_output=True, text=True, encoding="utf-8", timeout=120)
check(p.returncode == 0, "node ran the renderer", p.stderr)
R = json.loads(p.stdout) if p.returncode == 0 else {}
for k, r in R.items():
    check(r["err"] is None, "no exception: " + k, r["err"])
    check(r["innerHTML"] == 0, "no innerHTML used while rendering: " + k)


def H(k):
    return R.get(k, {}).get("html", "")


# ---- lists (boundary values 1 / 2 / 10, gap, nesting) ----
check("<ol class=\"md-list\"><li>one" in H("ol1") and "start=" not in H("ol1"), "list from 1: no start attribute", H("ol1"))
check('<ol class="md-list" start="2">' in H("ol2"), "list from 2 keeps start=2", H("ol2"))
check('<ol class="md-list" start="10">' in H("ol10"), "list from 10 keeps start=10", H("ol10"))
check('<li value="5">b</li>' in H("olgap") and '<li>c</li>' in H("olgap"), "a skipped number is kept on its item, the next follows", H("olgap"))
check(H("ul").startswith('<ul class="md-list">'), "bullet list stays a ul", H("ul"))
check('<li>top<ul class="md-list"><li>inner</li></ul></li>' in H("nested"), "indented item nests inside the previous one", H("nested"))
# ---- callouts ----
for k, kind, title in (("co_note", "note", "Note"), ("co_tip", "tip", "Tip"), ("co_imp", "important", "Important"),
                       ("co_warn", "warning", "Warning"), ("co_caut", "caution", "Caution")):
    check('class="md-callout md-co-%s"' % kind in H(k) and title in R[k]["text"], "callout " + kind + " with its English title", H(k))
check("<strong>careful</strong>" in H("co_warn"), "markdown inside a callout body", H("co_warn"))
check("Next steps" in H("co_title") and "Tip" not in R["co_title"]["text"].split("Next")[0].replace("ℹ", ""), "a title on the marker line replaces the default", H("co_title"))
check("md-callout" not in H("co_unknown") and 'class="md-quote"' in H("co_unknown"), "unknown [!FOO]: a plain quote (negative control)", H("co_unknown"))
# ---- inline ----
check('<span class="md-hl">key number</span>' in H("hl"), "==x== highlights", H("hl"))
check("md-hl" not in H("hl_code") and "a==b==c" in R["hl_code"]["text"], "a==b==c stays literal (negative control)", H("hl_code"))
check('<span class="md-c-red">alarm</span>' in H("red"), ":red[x] colours", H("red"))
check('<span class="md-c-green">fine</span>' in H("green"), ":green[x] colours", H("green"))
check('<span class="md-small">abc123</span>' in H("small"), ":small[x] small text", H("small"))
check('<span class="md-big">Title</span>' in H("big"), ":big[x] big text", H("big"))
check("<span" not in H("bogus") and ":pink[not a colour]" in R["bogus"]["text"], "unknown colour stays literal (negative control)", H("bogus"))
check("<span" not in H("unclosed") and ":red[never closed" in R["unclosed"]["text"], "unclosed :red[ stays literal (negative control)", H("unclosed"))
check('<span class="md-c-red"><strong>bold red</strong></span>' in H("nested_inline"), "markup nests inside a colour", H("nested_inline"))
check("<s>gone</s>" in H("strike"), "~~x~~ strikes", H("strike"))
check('<hr class="md-hr">' in H("hr"), "--- is a rule", H("hr"))
check(R.get("deep", {}).get("err") is None and H("deep").count("<span") <= 9, "nesting depth is capped (no runaway recursion)", H("deep").count("<span"))
# ---- injection: never an element, never an event attribute, text is kept ----
BAD = {"script", "img", "iframe", "svg", "b"}
for k in ("inj_script", "inj_img", "inj_red", "inj_hl", "inj_table", "inj_callout", "inj_link", "inj_list"):
    r = R.get(k, {})
    check(not (BAD & set(r.get("tags", []))), "no HTML element from message text: " + k, r.get("tags"))
    check(not [a for a in r.get("attrs", []) if a.lower().startswith("on")], "no on* attribute: " + k, r.get("attrs"))
check("<script>alert(1)</script>" in R["inj_script"]["text"], "script text is shown literally", R["inj_script"]["text"])
check("onerror=alert(1)" in R["inj_red"]["text"] and "md-c-red" in H("inj_red"), "injection inside :red[] is text inside the colour span", H("inj_red"))
check("<a" not in H("js_link") and "javascript:" in R["js_link"]["text"], "javascript: link stays text (negative control)", H("js_link"))
check('href="https://example.org/"' in H("inj_link") and "<img" in R["inj_link"]["text"], "link text with HTML is text, the https link works", H("inj_link"))

print("%d passed, %d failed" % (passed, len(fails)))
sys.exit(1 if fails else 0)
