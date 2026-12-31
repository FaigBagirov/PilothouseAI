"""The .md viewer (web/ui/mdview.js on the page of fs_view.md_page) and the line numbers of the shared renderer (UX.renderRich in
web/ui/common.js), run under node with the minimal DOM of web/testlib/domstub.js.

Method:
  * equivalence classes of the view mode: Formatted (default), Source (?src=1), each with line numbers off / on;
  * boundary values of the line numbers: the first line (1), the first block after a fenced code block, a table, a list, a quote, a
    paragraph that spans two lines (numbered by its first line); and the negative control that WITHOUT the option no data-ln appears
    (the chat output stays unchanged);
  * negative controls for injection: raw HTML (<script>, <img onerror>, <iframe>) and a javascript: link in the file must stay text
    in both modes; no innerHTML assignment happens (counted by the DOM stub);
  * colour markup (:red[...], ==mark==) is rendered by the shared renderer (positive control);
  * the size cap: a file bigger than data-max is not fetched or formatted (boundary: size = max + 1), the page offers the raw link;
  * file paths in chat messages (UX.mdInline): equivalence classes Windows path / file:/// URL / markdown link to a path, each inside the
    [fs] roots (link to /fs/_open, positive controls) and outside (plain text, negative controls: another folder, a sibling folder whose
    name starts like the root, "..", a UNC path, a path glued to a word or a scheme, roots not loaded yet); trailing punctuation is not
    part of the path (boundary); a plain span becomes a link when the roots arrive later (state transition).
Basis: OWASP XSS Prevention Cheat Sheet ("never insert untrusted data as HTML"); the renderer contract in common.js; the viewer contract in
fs_view.py (MD_MAX). No numeric threshold besides the configured cap itself.

Usage:  python web/test_md_render.py <empty temp dir>        (needs node on PATH)
"""
import json, shutil, subprocess, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
tmp = Path(sys.argv[1] if len(sys.argv) > 1 else HERE / "_tmp_md_render").resolve()
shutil.rmtree(tmp, ignore_errors=True); tmp.mkdir(parents=True)
fails, passed = [], 0


def check(cond, what, extra=""):
    global passed
    if cond:
        passed += 1
    else:
        fails.append(what)
        print("FAIL " + what + ("  " + str(extra)[:400] if extra else ""))


FILE = ("# Title\n"                                   # 1
        "para one\n"                                  # 2
        "para two :red[red] ==mark==\n"               # 3
        "\n"                                          # 4
        "```js\n"                                     # 5
        "let x = '<b>';\n"                            # 6
        "```\n"                                       # 7
        "after code\n"                                # 8
        "\n"                                          # 9
        "| a | b |\n"                                 # 10
        "|---|---|\n"                                 # 11
        "| 1 | 2 |\n"                                 # 12
        "\n"                                          # 13
        "- item\n"                                    # 14
        "\n"                                          # 15
        "> quote\n"                                   # 16
        "\n"                                          # 17
        "<script>alert(1)</script> <img src=x onerror=alert(2)> <iframe src=//evil></iframe> [x](javascript:alert(3))\n")   # 18

DRIVER = r"""
const stub = require(process.argv[2]);
const env = stub.install();
require(process.argv[3]);
const fileText = require("fs").readFileSync(process.argv[5], "utf8");
const cases = JSON.parse(process.argv[6]);
const out = {};
function walk(n, f) { n.children.forEach(c => { f(c); walk(c, f); }); }
// renderer: line numbers on / off
{
  const a = document.createElement("div"); UX.renderRich(a, fileText, { lines: true });
  out.blocks = a.children.map(c => [c.tagName.toLowerCase(), c.className, c.getAttribute("data-ln"), c.textContent.slice(0, 20)]);
  const b = document.createElement("div"); UX.renderRich(b, fileText);
  let n = 0; walk(b, c => { if (c.getAttribute("data-ln") != null) { n++; } }); out.plainDataLn = n;
}
// the viewer page, one run per case
function runCase(c) {
  return new Promise(resolve => {
    const before = stub.DOM.innerHTMLSets;
    document.body.textContent = "";
    ["mdName", "mdFmt", "mdSrc"].forEach(id => { const e = document.createElement(id === "mdName" ? "span" : "a"); e.id = id; document.body.appendChild(e); });
    const ln = document.createElement("button"); ln.id = "mdLn"; document.body.appendChild(ln);
    const cl = document.createElement("button"); cl.id = "mdClose"; document.body.appendChild(cl);
    const main = document.createElement("main"); main.id = "mdBody"; main.setAttribute("data-size", String(c.size)); main.setAttribute("data-max", String(c.max));
    document.body.appendChild(main);
    env.store.mdview_ln = c.ln ? "1" : "0";
    window.location = { pathname: "/fs/0/a.md", search: c.search, href: "http://127.0.0.1/fs/0/a.md" + c.search };
    let fetched = 0;
    window.fetch = function (u) { fetched++; return Promise.resolve({ ok: true, status: 200, text: () => Promise.resolve(fileText) }); };
    delete require.cache[require.resolve(process.argv[4])];
    require(process.argv[4]);
    setTimeout(() => {
      const tags = [], attrs = [];
      walk(main, e => { tags.push(e.tagName.toLowerCase()); Object.keys(e.attrs).forEach(k => attrs.push(k)); });
      const lnNums = []; walk(main, e => { const v = e.getAttribute("data-ln") || e.getAttribute("data-n"); if (v != null) { lnNums.push(+v); } });
      resolve({ text: main.textContent, tags: tags, attrs: attrs, lnNums: lnNums, fetched: fetched, innerHTML: stub.DOM.innerHTMLSets - before,
                fmtOn: document.getElementById("mdFmt").classList.contains("on"), srcOn: document.getElementById("mdSrc").classList.contains("on"),
                links: main.querySelectorAll("a").map(a => a.href) });
    }, 30);
  });
}
(async () => {
  for (const [k, c] of Object.entries(cases)) { out[k] = await runCase(c); }
  process.stdout.write(JSON.stringify(out));
})();
"""

CASES = {
    "fmt": {"search": "", "ln": False, "size": len(FILE), "max": 1048576},
    "fmt_ln": {"search": "", "ln": True, "size": len(FILE), "max": 1048576},
    "src": {"search": "?src=1", "ln": False, "size": len(FILE), "max": 1048576},
    "src_ln": {"search": "?src=1", "ln": True, "size": len(FILE), "max": 1048576},
    "big": {"search": "", "ln": False, "size": 1048577, "max": 1048576},
}

drv = tmp / "driver.js"; drv.write_text(DRIVER, encoding="utf-8")
fp = tmp / "file.md"; fp.write_text(FILE, encoding="utf-8")
r = subprocess.run(["node", str(drv), str(HERE / "testlib" / "domstub.js"), str(HERE / "ui" / "common.js"), str(HERE / "ui" / "mdview.js"),
                    str(fp), json.dumps(CASES)], capture_output=True, text=True, encoding="utf-8", timeout=120)
if r.returncode != 0:
    print(r.stderr[-2000:])
    sys.exit(1)
o = json.loads(r.stdout)

# line numbers of the shared renderer
got = {b[3][:10]: b[2] for b in o["blocks"]}
check(o["blocks"][0][2] == "1", "boundary: the first block is line 1", o["blocks"][:2])
check(got.get("para onepa") == "2", "a two-line paragraph is numbered by its first line (2)", got)
check(any(b[1] == "codeblock" and b[2] == "5" for b in o["blocks"]), "the fenced code block is line 5 (its opening fence)", o["blocks"])
check(got.get("after code") == "8", "boundary: the first block after a code block is line 8", got)
check(any(b[1] == "md-tablewrap" and b[2] == "10" for b in o["blocks"]), "a table is numbered by its header row (10)")
check(any(b[0] in ("ul", "ol") and b[2] == "14" for b in o["blocks"]), "a list is line 14")
check(any(b[1] == "md-quote" and b[2] == "16" for b in o["blocks"]), "a quote is line 16")
check(o["plainDataLn"] == 0, "negative control: without the option no data-ln (chat output unchanged)")

BAD_TAGS = {"script", "img", "iframe", "object", "embed"}
for k in ("fmt", "fmt_ln", "src", "src_ln"):
    c = o[k]
    check(c["fetched"] == 1, "%s: the file is fetched once" % k)
    check(not (BAD_TAGS & set(c["tags"])), "%s: raw HTML in the file creates no script/img/iframe element" % k, c["tags"])
    check(not [a for a in c["attrs"] if a.startswith("on")], "%s: no on* attribute" % k, c["attrs"])
    check("<script>alert(1)</script>" in c["text"], "%s: the raw HTML is shown as text" % k)
    check(not [h for h in c["links"] if str(h).lower().startswith("javascript")], "%s: no javascript: link" % k, c["links"])
    check(c["innerHTML"] == 0, "%s: no innerHTML assignment" % k)
check(o["fmt"]["fmtOn"] and not o["fmt"]["srcOn"], "Formatted is the default mode")
check(o["src"]["srcOn"] and "pre" in o["src"]["tags"] and "span" not in o["src"]["tags"], "Source mode: one <pre> without line spans")
check("span" in o["fmt"]["tags"] and o["fmt"]["lnNums"] == [], "Formatted: colour markup rendered, no line numbers when off")
check(o["fmt_ln"]["lnNums"][:2] == [1, 2], "Formatted with line numbers: blocks carry their lines", o["fmt_ln"]["lnNums"])
check(o["src_ln"]["lnNums"] == list(range(1, FILE.count("\n") + 2)), "Source with line numbers: every source line numbered", o["src_ln"]["lnNums"][-3:])
check(o["big"]["fetched"] == 0 and "?raw=1" in o["big"]["links"], "boundary: size = cap + 1 is not fetched; the raw link is offered", o["big"])

# ---- file paths in chat messages
LINKS_DRIVER = r"""
const stub = require(process.argv[2]);
stub.install();
require(process.argv[3]);
const cases = JSON.parse(process.argv[4]);
const out = {};
const early = document.createElement("div"); document.body.appendChild(early);
UX.mdInline(early, "early D:\\proj\\e.md");
out.early_before = early.querySelectorAll("a").length;
UX.fsSetRoots({ roots: ["D:\\proj"], case_insensitive: true });
out.early_after = early.querySelectorAll("a").map(a => a.href);
for (const [k, t] of Object.entries(cases)) {
  const d = document.createElement("div"); UX.mdInline(d, t);
  out[k] = { links: d.querySelectorAll("a").map(a => [a.href, a.textContent, a.target, a.rel]), text: d.textContent };
}
process.stdout.write(JSON.stringify(out));
"""
LCASES = {
    "win": "see D:\\proj\\a.md.",
    "fwd": "D:/proj/sub/b.md",
    "url": "open file:///D:/proj/b%20c.md now",
    "mdlink": "[the plan](D:\\proj\\x.md)",
    "mdurl": "[plan](file:///D:/proj/x.md)",
    "case": "d:\\PROJ\\A.md",
    "paren": "(D:\\proj\\p.md)",
    "outside": "D:\\other\\a.md",
    "sibling": "D:\\proj2\\a.md",
    "dotdot": "D:\\proj\\..\\other\\a.md",
    "unc": "\\\\server\\proj\\a.md",
    "glued": "xD:\\proj\\a.md and ftp://D:/proj/a.md",
    "jsmd": "[x](javascript:alert(1))",
    "code": "`D:\\proj\\a.md`",
}
ld = tmp / "links_driver.js"; ld.write_text(LINKS_DRIVER, encoding="utf-8")
r2 = subprocess.run(["node", str(ld), str(HERE / "testlib" / "domstub.js"), str(HERE / "ui" / "common.js"), json.dumps(LCASES)],
                    capture_output=True, text=True, encoding="utf-8", timeout=120)
if r2.returncode != 0:
    print(r2.stderr[-2000:])
    check(False, "links driver ran")
else:
    L = json.loads(r2.stdout)
    from urllib.parse import quote as _q

    def op(p):
        return "/fs/_open?p=" + _q(p, safe="-_.!~*'()")
    check(L["early_before"] == 0, "roots not loaded yet -> the path is plain text (negative control)")
    check(L["early_after"] == [op("D:\\proj\\e.md")], "state transition: the span becomes a link when the roots arrive", L["early_after"])
    check(L["win"]["links"] == [[op("D:\\proj\\a.md"), "D:\\proj\\a.md", "_blank", "noopener noreferrer"]] and L["win"]["text"].endswith("a.md."),
          "Windows path inside a root -> link; the trailing dot is not part of it", L["win"])
    check(len(L["fwd"]["links"]) == 1, "forward-slash path inside a root -> link", L["fwd"])
    check(L["url"]["links"] and L["url"]["links"][0][0] == op("file:///D:/proj/b%20c.md"), "file:/// URL inside a root -> link", L["url"])
    check(L["mdlink"]["links"] == [[op("D:\\proj\\x.md"), "the plan", "_blank", "noopener noreferrer"]], "markdown link to a path inside a root -> link with its label", L["mdlink"])
    check(len(L["mdurl"]["links"]) == 1 and L["mdurl"]["links"][0][1] == "plan", "markdown link to file:/// inside a root -> link", L["mdurl"])
    check(len(L["case"]["links"]) == 1, "case-insensitive roots (Windows) -> link", L["case"])
    check(L["paren"]["links"] and L["paren"]["links"][0][1] == "D:\\proj\\p.md", "a closing parenthesis is not part of the path", L["paren"])
    for k in ("outside", "sibling", "dotdot", "unc", "glued", "jsmd", "code"):
        check(L[k]["links"] == [], "negative control: %s stays plain text" % k, L[k])

print("\n%d passed, %d failed" % (passed, len(fails)))
sys.exit(1 if fails else 0)
