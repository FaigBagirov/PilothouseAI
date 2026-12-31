"""Checklist tab drawing (web/ui/checklist.js), run under node with the minimal DOM of web/testlib/domstub.js and the shared renderer.

Method: equivalence classes of the panel data: a plan with every item state (one row per state, the state class and the needs_owner
highlight), item numbers, a callout, todos (completed / in_progress / pending), a file_error (shown, plan hidden) and no file at all;
state transitions of the toggles ("Open only" hides done rows; "Line no." adds line numbers) and of the search (a word, an item number
"#7", "line 9" jumps to the nearest item at or above the line; nothing found); negative controls: item text with <script> / <img onerror>
creates no element and no innerHTML assignment happens; a path outside the [fs] roots is plain text, inside it a viewer link.
Basis: the contract comments of checklist.js and bridge/checklist.py (states); OWASP XSS Prevention Cheat Sheet. No numeric threshold.

Usage:  python web/test_checklist_ui.py <empty temp dir>        (needs node on PATH)
"""
import json, shutil, subprocess, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
tmp = Path(sys.argv[1] if len(sys.argv) > 1 else HERE / "_tmp_checklist_ui").resolve()
shutil.rmtree(tmp, ignore_errors=True); tmp.mkdir(parents=True)

DRIVER = r"""
const stub = require(process.argv[2]);
stub.install();
require(process.argv[3]);
require(process.argv[4]);
const R = [];
function check(ok, what, extra) { R.push([!!ok, what, extra === undefined ? "" : String(extra)]); }
const html0 = stub.DOM.innerHTMLSets;
const STATES = ["done", "waiting", "in_work", "postponed", "todo", "blocked", "needs_owner", "other"];
const items = STATES.map((s, k) => ({ id: String(k + 1), text: "item " + s + (s === "todo" ? " <script>alert(1)</script> <img src=x onerror=alert(2)>" : ""), detail: "", state: s, line: 10 + k }));
const data = {
  file: { name: "STATUS.md", path: "D:\\proj\\.claude\\STATUS.md", mtime: Math.floor(Date.now() / 1000) - 120, size: 10, source: "convention" },
  file_error: null, title: "T", counts: { done: 1, waiting: 1, in_work: 1, postponed: 1, todo: 1, blocked: 1, needs_owner: 1, other: 1 },
  sections: [{ title: "Plan", state: null, line: 9, items: items, callouts: [{ md: "> [!WARNING] careful", line: 8 }] }],
  todos: [{ content: "a", status: "completed" }, { content: "b", status: "in_progress", activeForm: "Doing b" }, { content: "c", status: "pending" }]
};
const box = document.createElement("div"); document.body.appendChild(box);
const opts = { state: {}, onState: function () { ChecklistUI.render(box, data, opts); } };
ChecklistUI.render(box, data, opts);
let rows = box.querySelectorAll(".ck-item");
check(rows.length === 8, "one row per item", rows.length);
check(STATES.every((s, k) => rows[k].classList.contains("ck-s-" + s)), "each row carries its state class");
check(box.querySelectorAll(".ck-s-needs_owner").length === 1 && box.querySelectorAll(".ck-m-needs_owner").length >= 1, "needs_owner row and mark present");
check(rows[0].querySelector(".ck-id").textContent === "1.", "item numbers shown as '1.'");
check(box.querySelectorAll(".md-callout").length === 1, "callout drawn by the shared renderer");
check(box.querySelectorAll(".ck-todo").length === 3 && box.textContent.indexOf("Doing b") >= 0 && box.textContent.indexOf("1 of 3 done") >= 0, "todos: active form and summary");
const tags = []; (function walk(n) { n.children.forEach(c => { tags.push(c.tagName.toLowerCase()); walk(c); }); })(box);
check(tags.indexOf("script") < 0 && tags.indexOf("img") < 0 && box.textContent.indexOf("<script>alert(1)</script>") >= 0, "item HTML stays text (negative control)");
check(box.querySelector(".ck-fpath").querySelectorAll("a").length === 0, "file path: roots unknown -> plain text");
// toggles
box.querySelectorAll(".ck-toggle")[0].onclick();
rows = box.querySelectorAll(".ck-item");
check(rows.length === 7 && !box.querySelector(".ck-s-done"), "Open only hides the done row", rows.length);
box.querySelectorAll(".ck-toggle")[0].onclick();
box.querySelectorAll(".ck-toggle")[1].onclick();
check(box.querySelectorAll(".ck-ln").filter(e => e.parentNode.classList.contains("ck-item")).length === 8 && box.querySelector(".ck-item").querySelector(".ck-ln").textContent === "10", "Line no. shows the file line");
box.querySelectorAll(".ck-toggle")[1].onclick();
// search
opts.state.query = "blocked"; ChecklistUI.render(box, data, opts);
rows = box.querySelectorAll(".ck-item");
check(rows.length === 1 && rows[0].classList.contains("ck-s-blocked") && box.querySelectorAll("mark").length >= 1, "word search: one hit, highlighted", rows.length);
opts.state.query = "#7"; ChecklistUI.render(box, data, opts);
rows = box.querySelectorAll(".ck-item");
check(rows.length === 1 && rows[0].querySelector(".ck-id").textContent === "7.", "item number search #7", rows.length);
opts.state.query = "line 12"; ChecklistUI.render(box, data, opts);
check(box.querySelectorAll(".ck-cur").length === 1 && box.querySelector(".ck-cur").classList.contains("ck-s-in_work"), "line 12 jumps to the item on line 12");
opts.state.query = "line 5"; ChecklistUI.render(box, data, opts);
check(box.querySelectorAll(".ck-cur").length === 0 && box.textContent.indexOf("No item on line 5") >= 0, "boundary: a line above every item -> no target");
opts.state.query = "zzzz"; ChecklistUI.render(box, data, opts);
check(box.querySelectorAll(".ck-item").length === 0 && box.textContent.indexOf("Nothing found") >= 0, "nothing found");
opts.state.query = "";
// path link inside the roots
UX.fsSetRoots({ roots: ["D:\\proj"], case_insensitive: true });
ChecklistUI.render(box, data, opts);
const fa = box.querySelector(".ck-fpath").querySelectorAll("a");
check(fa.length === 1 && fa[0].href.indexOf("/fs/_open?p=") === 0, "file path inside a root -> viewer link");
// error / no file
ChecklistUI.render(box, { file: null, file_error: "the file is too big", todos: [] }, { state: {} });
check(box.querySelectorAll(".ck-err").length === 1 && box.querySelectorAll(".ck-item").length === 0, "file_error shown, no plan");
ChecklistUI.render(box, { file: null, file_error: null, todos: [] }, { state: {} });
check(box.textContent.indexOf("No STATUS*.md") >= 0, "no file: the hint is shown");
check(stub.DOM.innerHTMLSets === html0, "no innerHTML assignment");
process.stdout.write(JSON.stringify(R));
"""

drv = tmp / "driver.js"; drv.write_text(DRIVER, encoding="utf-8")
p = subprocess.run(["node", str(drv), str(HERE / "testlib" / "domstub.js"), str(HERE / "ui" / "common.js"), str(HERE / "ui" / "checklist.js")],
                   capture_output=True, text=True, encoding="utf-8", timeout=120)
if p.returncode != 0:
    print(p.stderr[-2000:])
    sys.exit(1)
res = json.loads(p.stdout)
bad = [r for r in res if not r[0]]
for ok, what, extra in res:
    print(("ok:   " if ok else "FAIL: ") + what + ("" if ok or not extra else "  (" + extra + ")"))
print("RESULT: %s" % ("all %d passed" % len(res) if not bad else "%d of %d failed" % (len(bad), len(res))))
sys.exit(1 if bad else 0)
