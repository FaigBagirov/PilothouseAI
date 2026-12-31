"""Search field and the in-session find bar (web/ui/search.js), run under node with a minimal DOM (web/testlib/domstub.js).

Method: equivalence classes of the find-bar input and the option boxes, with negative controls:
  * a click on a result card opens the session at THAT hit: update(q, true, false, <uuid>) -> counter "k / N" for the clicked hit (positive)
  * no start id -> the newest hit; "first" -> the oldest (the documented start values)
  * up / down wrap around at both ends (boundary values: first - 1 -> last, last + 1 -> first)
  * the remote answer (every hit of the whole session) replaces the local count; an empty remote answer gives "0" (negative control)
  * the hit is highlighted with <mark class="sx">; message text with HTML stays text (no element made from it: negative control)
  * inactive / empty query hides the bar and removes every mark
  * option boxes: defaults titles+texts on, thread off; a change is saved at once and restored by a fresh attach
Basis: the contract in the header comment of search.js.

Usage:  python web/test_search_ui.py <empty temp dir>        (needs node on PATH)
"""
import json, shutil, subprocess, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
tmp = Path(sys.argv[1] if len(sys.argv) > 1 else HERE / "_tmp_search").resolve()
shutil.rmtree(tmp, ignore_errors=True); tmp.mkdir(parents=True)

DRIVER = r"""
const stub = require(process.argv[2]);
stub.install();
require(process.argv[3]);
const R = [];
function check(ok, what, extra) { R.push([!!ok, what, extra === undefined ? "" : String(extra)]); }
const before = document.createElement("div"), box = document.createElement("div"), host = document.createElement("div");
host.appendChild(before); before.appendChild(box); document.body.appendChild(host);
const ids = ["11111111-0000-4000-8000-000000000001", "11111111-0000-4000-8000-000000000002", "11111111-0000-4000-8000-000000000003", "11111111-0000-4000-8000-000000000004"];
const texts = ["the zebra one", "no hit here", "zebra <img src=x onerror=alert(1)> two", "zebra three"];
ids.forEach((id, i) => { const m = document.createElement("div"); m.className = "msg"; m.dataset.id = id; m.appendChild(document.createTextNode(texts[i])); box.appendChild(m); });
const node = id => box.querySelector('[data-id="' + id + '"]');
let remoteIds = null;
const fb = SearchUI.findBar({ before: host.firstChild, box: box, msgSel: ".msg", idOf: n => n.dataset.id, nodeOf: node,
  remote: q => Promise.resolve(remoteIds === null ? null : { ids: remoteIds }) });
const bar = host.querySelector(".sx-find"), cnt = () => bar.querySelector(".sx-cnt").textContent;
const tick = () => new Promise(r => setTimeout(r, 0));
(async function () {
  fb.update("zebra", true);
  check(bar.classList.contains("show"), "active query shows the bar");
  check(cnt() === "3 / 3" && stub.DOM.scrolledTo === node(ids[3]), "no start id: the newest hit", cnt());
  fb.update("zebra", true, false, "first");
  check(cnt() === "1 / 3" && stub.DOM.scrolledTo === node(ids[0]), "start 'first': the oldest hit", cnt());
  fb.update("zebra", true, false, ids[2]);
  check(cnt() === "2 / 3" && stub.DOM.scrolledTo === node(ids[2]), "start = clicked hit id: 2 / 3", cnt());
  const marks = node(ids[2]).querySelectorAll("mark");
  check(marks.length === 1 && marks[0].className === "sx" && marks[0].textContent === "zebra", "the hit is marked", marks.length);
  check(node(ids[2]).querySelectorAll("img").length === 0 && node(ids[2]).textContent === texts[2], "message HTML stays text (negative control)");
  check(node(ids[2]).classList.contains("sx-cur"), "the current hit carries sx-cur");
  fb.next(); check(cnt() === "3 / 3", "down: next newer", cnt());
  fb.next(); check(cnt() === "1 / 3", "down at the newest wraps to the oldest", cnt());
  fb.prev(); check(cnt() === "3 / 3", "up at the oldest wraps to the newest", cnt());
  check(node(ids[2]).querySelectorAll("mark").length === 0 && node(ids[2]).textContent === texts[2], "marks of the old hit are removed, text intact");
  remoteIds = ["11111111-0000-4000-8000-0000000000aa", ids[0], ids[2], ids[3]];
  fb.update("zebra", true, false, ids[2]); await tick(); await tick();
  check(cnt() === "3 / 4", "remote hits (whole session) replace the local count", cnt());
  remoteIds = [];
  fb.update("zebra", true); await tick(); await tick();
  check(cnt() === "0", "remote: no hits -> 0 (negative control)", cnt());
  remoteIds = null;
  fb.update("", false);
  check(!bar.classList.contains("show") && box.querySelectorAll("mark").length === 0 && box.querySelectorAll(".sx-cur").length === 0, "inactive: bar hidden, marks gone");
  // option boxes
  const inp = Object.assign(document.createElement("input"), { value: "" }), holder = document.createElement("div"); holder.appendChild(inp); document.body.appendChild(holder);
  let changed = null;
  const sx = SearchUI.attach({ input: inp, page: "t", onChange: o => { changed = o; } });
  const o = sx.opts();
  check(o.titles === true && o.texts === true && o.thread === false, "defaults: titles and texts on, this-session off", JSON.stringify(o));
  const th = holder.querySelector("#sx-t-thread"); th.checked = true; th.onchange();
  check(changed && changed.thread === true, "a box change calls onChange with the new options");
  check(JSON.parse(localStorage.getItem("search_opts_t")).thread === true, "the change is saved at once");
  const inp2 = Object.assign(document.createElement("input"), { value: "" }), h2 = document.createElement("div"); h2.appendChild(inp2); document.body.appendChild(h2);
  check(SearchUI.attach({ input: inp2, page: "t" }).opts().thread === true, "a fresh attach restores the saved options");
  process.stdout.write(JSON.stringify(R)); process.exit(0);
})().catch(e => { process.stdout.write(JSON.stringify(R.concat([[false, "exception", String(e && e.stack || e)]]))); process.exit(0); });
"""

drv = tmp / "driver.js"
drv.write_text(DRIVER, encoding="utf-8")
p = subprocess.run(["node", str(drv), str(HERE / "testlib" / "domstub.js"), str(HERE / "ui" / "search.js")],
                   capture_output=True, text=True, encoding="utf-8", timeout=120)
fails = []
if p.returncode != 0 or not p.stdout.strip():
    fails.append("node run"); print("FAIL node run", p.stderr[-800:])
else:
    res = json.loads(p.stdout)
    for ok, what, extra in res:
        if not ok:
            fails.append(what); print("FAIL " + what + ("  " + extra if extra else ""))
    print("%d checks, %d failed" % (len(res), len(fails)))
sys.exit(1 if fails else 0)
