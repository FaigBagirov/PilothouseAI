"""Drag and drop of the group lists (web/ui/dnd.js, UX.dragSort), run under node with a minimal DOM (web/testlib/domstub.js).

Method: state-transition checks (press -> move -> release / cancel) over equivalence classes of the pressed element, each with its
expected callback, plus negative controls where nothing may be called:
  * a session row dragged onto another group's block -> onItemDrop(row, group) (positive)
  * a row dropped inside its own group, a press that moves under the 5 px slop (a click), a drop outside the list,
    a press on an ignored control (ignoreSel), a row after the archive heading (data-dnd-stop), a press while disabled() is true,
    a group header that movableGroup() refuses -> no callback (negative controls)
  * a group header dragged above the first group -> onGroupDrop(group, {before, after}) with the neighbours of the slot
  * a row drag shows the groups that have no rows as temporary drop headers; a drop there moves the row into that group,
    and the temporary headers are gone afterwards
  * touch: a long press (past the 400 ms hold) starts a drag and the release on the touched element drops it; a finger that moves
    more than 10 px before the hold ends is a scroll, never a drag (negative control)
  * keyboard: Alt+ArrowUp on a focused movable header -> onKeyMove(group, -1)
  * after every end path UX.dragActive is false, onActive(false) was called and no drag clone / drop line is left in the document
Basis: the contract comment at the top of web/ui/dnd.js (opts, slop 5 px mouse / 10 px touch, hold 400 ms, data-dnd-stop, temporary
targets). The geometry is synthetic: every element of the list is a 20 px row in document order.

Usage:  python web/test_dnd.py <empty temp dir>        (needs node on PATH)
"""
import json, shutil, subprocess, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if len(sys.argv) < 2:
    sys.exit("usage: test_dnd.py <temp dir>")
tmp = Path(sys.argv[1]).resolve()
shutil.rmtree(tmp, ignore_errors=True); tmp.mkdir(parents=True)

DRIVER = r"""
const stub = require(process.argv[2]);
stub.install();
const E = stub.Element.prototype;
Object.defineProperty(E, "isConnected", { get: function () { for (let n = this; n; n = n.parentNode) { if (n === document.documentElement) { return true; } } return false; } });
global.cancelAnimationFrame = (t) => clearTimeout(t);
global.getSelection = () => ({ removeAllRanges() {} });
E.cloneNode = function () { const c = document.createElement(this.tagName); c.className = this.className; c.textContent = this.textContent; return c; };   // the drag clone: a shallow copy is enough here
const ROW = 20;
let list = null;
E.getBoundingClientRect = function () {               // synthetic layout: the list's children are 20 px rows, 200 px wide
  if (this === list) { const n = list.children.length; return { left: 0, top: 0, right: 200, bottom: n * ROW, width: 200, height: n * ROW }; }
  if (list && this.parentNode === list) { const i = list.children.indexOf(this); return { left: 0, top: i * ROW, right: 200, bottom: (i + 1) * ROW, width: 200, height: ROW }; }
  return { left: 0, top: 0, right: 0, bottom: 0, width: 0, height: 0 };
};
require(process.argv[3]);
const R = [];
function check(ok, what, extra) { R.push([!!ok, what, extra === undefined ? "" : JSON.stringify(extra)]); }

list = document.createElement("div"); document.body.appendChild(list);
function head(gid) { const h = document.createElement("div"); h.className = "ghead"; h.dataset.gid = gid; h.textContent = gid; const mv = document.createElement("span"); mv.className = "gmove"; const b = document.createElement("button"); mv.appendChild(b); h.appendChild(mv); list.appendChild(h); return h; }
function row(sid) { const c = document.createElement("div"); c.className = "card"; c.dataset.sid = sid; const t = document.createElement("div"); t.className = "t"; t.textContent = sid; c.appendChild(t); list.appendChild(c); return c; }
function build() {
  list.textContent = "";
  const n = {};
  n.hA = head("ga"); n.a1 = row("s_a1"); n.a2 = row("s_a2");
  n.hB = head("gb"); n.b1 = row("s_b1");
  n.hN = head("_none"); n.n1 = row("s_n1");
  const stop = document.createElement("div"); stop.className = "arch"; stop.setAttribute("data-dnd-stop", ""); list.appendChild(stop);
  n.x1 = row("s_x1");
  return n;
}
let calls = [], active = [], disabled = false;
UX.dragSort({
  list: list, groupSel: ".ghead", itemSel: ".card", ignoreSel: ".gmove",
  movableGroup: (gid) => gid !== "_none",
  disabled: () => disabled,
  nameOf: (kind, id) => id,
  allTargets: () => [{ gid: "ga", name: "A" }, { gid: "gb", name: "B" }, { gid: "gc", name: "C" }, { gid: "_none", name: "No group" }],
  onGroupDrop: (gid, ref) => calls.push(["group", gid, ref]),
  onItemDrop: (sid, gid) => calls.push(["item", sid, gid]),
  onActive: (on) => active.push(on),
  onKeyMove: (gid, d) => calls.push(["key", gid, d])
});
const y = (el) => list.children.indexOf(el) * ROW + ROW / 2;      // middle of an element of the list
function docFire(type, e) { (document.listeners[type] || []).slice().forEach(f => f(e)); }
function mouse(target, x0, y0, x1, y1) {
  (list.listeners.mousedown || []).forEach(f => f({ button: 0, clientX: x0, clientY: y0, target: target }));
  docFire("mousemove", { buttons: 1, clientX: x0 + (x1 - x0) / 2, clientY: y0 + (y1 - y0) / 2, preventDefault() {} });
  docFire("mousemove", { buttons: 1, clientX: x1, clientY: y1, preventDefault() {} });
  docFire("mouseup", { clientX: x1, clientY: y1 });
}
function clean(what) {
  check(UX.dragActive === false, what + ": UX.dragActive is false afterwards");
  check(document.querySelectorAll(".dnd-ghost, .dnd-line, .dnd-temp").length === 0, what + ": no drag clone, drop line or temporary header is left");
}
function run(what, fn, want) {
  calls = []; active = [];
  const n = build();
  fn(n);
  check(JSON.stringify(calls) === JSON.stringify(want), what, calls);
  clean(what);
  return n;
}

run("a row dragged onto another group -> onItemDrop(row, group)", (n) => mouse(n.a1, 50, y(n.a1), 60, y(n.b1)), [["item", "s_a1", "gb"]]);
check(JSON.stringify(active) === "[true,false]", "onActive(true) at the start and onActive(false) at the end of a drag", active);
run("a row dropped inside its own group -> nothing (negative control)", (n) => mouse(n.a1, 50, y(n.a1), 60, y(n.a2)), []);
run("a press that moves under the 5 px slop is a click, not a drag (negative control)", (n) => mouse(n.a1, 50, y(n.a1), 52, y(n.a1) + 2), []);
check(active.length === 0, "a click never reports a drag", active);
run("a drop outside the list cancels (negative control)", (n) => mouse(n.a1, 50, y(n.a1), 500, y(n.b1)), []);
run("a press on an ignored control (ignoreSel) never drags (negative control)", (n) => mouse(n.hB.querySelector("button"), 50, y(n.hB), 60, y(n.hA)), []);
run("a row after the archive heading (data-dnd-stop) is not draggable (negative control)", (n) => mouse(n.x1, 50, y(n.x1), 60, y(n.b1)), []);
disabled = true;
run("nothing drags while disabled() is true (negative control)", (n) => mouse(n.a1, 50, y(n.a1), 60, y(n.b1)), []);
disabled = false;
run("a header refused by movableGroup() does not drag (negative control)", (n) => mouse(n.hN, 50, y(n.hN), 60, y(n.hA) - 8), []);
run("a group header dragged above the first group -> onGroupDrop(group, {before: first, after: null})", (n) => mouse(n.hB, 50, y(n.hB), 60, 1), [["group", "gb", { before: "ga", after: null }]]);
run("a group dropped back on its own slot -> nothing (negative control)", (n) => mouse(n.hB, 50, y(n.hB), 60, y(n.hB) - 9), []);

// a row drag shows the groups without rows (gc) as temporary drop headers
calls = []; active = [];
let n = build();
(list.listeners.mousedown || []).forEach(f => f({ button: 0, clientX: 50, clientY: y(n.a1), target: n.a1 }));
docFire("mousemove", { buttons: 1, clientX: 50, clientY: y(n.a1) + 30, preventDefault() {} });
const temp = list.querySelector('.ghead[data-gid="gc"]');
check(!!temp && temp.classList.contains("dnd-temp") && UX.dragActive === true, "during a row drag an empty group appears as a temporary drop header");
check(!!temp && list.children.indexOf(temp) === list.children.indexOf(n.hN) - 1, "the temporary header sits in the page's group order (before the next shown group)");
if (temp) { docFire("mousemove", { buttons: 1, clientX: 50, clientY: y(temp), preventDefault() {} }); docFire("mouseup", { clientX: 50, clientY: y(temp) }); }
check(JSON.stringify(calls) === JSON.stringify([["item", "s_a1", "gc"]]), "a drop on the temporary header moves the row into that group", calls);
clean("temporary header drop");

// touch: long press, move, release on the touched element
(async function () {
  calls = []; active = [];
  n = build();
  const t0 = { clientX: 50, clientY: y(n.a1) };
  (list.listeners.touchstart || []).forEach(f => f({ touches: [t0], target: n.a1 }));
  await new Promise(r => setTimeout(r, 450));
  check(UX.dragActive === true, "touch: a long press past the hold starts a drag");
  const t1 = { clientX: 50, clientY: y(n.b1) };
  (list.listeners.touchmove || []).forEach(f => f({ touches: [t1], cancelable: true, preventDefault() {} }));
  (n.a1.listeners.touchend || []).slice().forEach(f => f({ changedTouches: [t1], cancelable: true, preventDefault() {}, currentTarget: n.a1 }));
  check(JSON.stringify(calls) === JSON.stringify([["item", "s_a1", "gb"]]), "touch: the release on the touched row drops it onto the group under the finger", calls);
  clean("touch drag");

  calls = []; active = [];
  n = build();
  (list.listeners.touchstart || []).forEach(f => f({ touches: [{ clientX: 50, clientY: y(n.a1) }], target: n.a1 }));
  (list.listeners.touchmove || []).forEach(f => f({ touches: [{ clientX: 50, clientY: y(n.a1) + 15 }], cancelable: true, preventDefault() {} }));
  await new Promise(r => setTimeout(r, 450));
  check(UX.dragActive === false && calls.length === 0, "touch: a finger moving over 10 px before the hold is a scroll, never a drag (negative control)", calls);
  (n.a1.listeners.touchend || []).slice().forEach(f => f({ changedTouches: [], currentTarget: n.a1 }));
  clean("touch scroll");

  calls = [];
  n = build();
  (list.listeners.keydown || []).forEach(f => f({ altKey: true, key: "ArrowUp", target: n.hB, preventDefault() {} }));
  (list.listeners.keydown || []).forEach(f => f({ altKey: true, key: "ArrowUp", target: n.hN, preventDefault() {} }));
  (list.listeners.keydown || []).forEach(f => f({ altKey: false, key: "ArrowUp", target: n.hA, preventDefault() {} }));
  check(JSON.stringify(calls) === JSON.stringify([["key", "gb", -1]]), "keyboard: Alt+ArrowUp on a movable header moves it; a refused header and a plain ArrowUp do nothing", calls);
  process.stdout.write(JSON.stringify(R)); process.exit(0);
})().catch(e => { process.stdout.write(JSON.stringify(R.concat([[false, "exception", String(e && e.stack || e)]]))); process.exit(0); });
"""

drv = tmp / "driver.js"
drv.write_text(DRIVER, encoding="utf-8")
p = subprocess.run(["node", str(drv), str(HERE / "testlib" / "domstub.js"), str(HERE / "ui" / "dnd.js")],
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
sys.exit(1 if fails or not p.stdout.strip() else 0)
