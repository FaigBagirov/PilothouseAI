"""Focus mode on a phone (web/ui/focus.js), run under node with the minimal DOM of web/testlib/domstub.js:
  1. a vertical two-finger swipe does not scroll the thread (touchmove is cancelled, the scroll position is restored), a pinch is not cancelled,
     a one-finger touch is untouched, the touchmove listener is registered non-passive (it must be able to cancel);
  2. the top-bar title shows the open session's name (and the context size when the page has it) while focus mode is on, follows renames, and
     returns to the original title when focus mode is off or no session is open.
Method: equivalence classes of the gesture (vertical swipe / pinch / one finger / below the 10 px dead zone), boundary values (9 px vs 10 px of
travel), positive and negative controls (preventDefault called or not), state transition of the title (focus off -> on -> rename -> no session -> off).
Basis: the contract in the header comment of focus.js (swipe must not scroll the thread; pinch and one-finger scroll untouched).
Usage:  python web/test_focus_peek.py <empty temp dir>        (needs node on PATH)
"""
import json, shutil, subprocess, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
tmp = Path(sys.argv[1] if len(sys.argv) > 1 else HERE / "_tmp_focus_peek").resolve()
shutil.rmtree(tmp, ignore_errors=True); tmp.mkdir(parents=True)
fails, passed = [], 0


def check(cond, what, extra=""):
    global passed
    if cond:
        passed += 1; print("ok   ", what)
    else:
        fails.append(what); print("FAIL ", what, str(extra)[:300])


RUNNER = r"""
const stub = require(process.argv[2]);
const env = stub.install();
env.store.ux_focus_claude = "1";                       // focus mode is on after load
const opts = {};
const realAdd = document.addEventListener;
document.addEventListener = function (t, f, o) { (opts[t] = opts[t] || []).push(o); return realAdd.call(document, t, f, o); };
let moCb = null;
global.MutationObserver = function (cb) { moCb = cb; this.observe = function () {}; };
global.visualViewport = { scale: 1 };
function mk(tag, id, cls) { const e = document.createElement(tag); if (id) { e.id = id; } if (cls) { e.className = cls; } return e; }
const top = mk("div", "", "topbar"), title = mk("div", "", "title"); title.textContent = "Claude sessions"; top.appendChild(title); document.body.appendChild(top);
const head = mk("div", "", "head"), nm = mk("span", "curName"); nm.textContent = "Select a session"; head.appendChild(nm); document.body.appendChild(head);
const ci = mk("span", "ctxInd"); const cf = mk("span", "", "ctxfull"); ci.appendChild(cf); head.appendChild(ci);
const msgs = mk("div", "messages"); msgs.scrollTop = 500; document.body.appendChild(msgs);
document.documentElement.style.setProperty = function () {};
const realQs = document.querySelector;
document.querySelector = function (s) { return s === ".topbar .title" ? title : realQs.call(document, s); };   // the stub has no descendant selectors
require(process.argv[3]);
const out = {};
function touch(y1, y2, x1, x2) { return [{ clientX: x1, clientY: y1 }, { clientX: x2, clientY: y2 }]; }
function fire(type, touches) {
  const ev = { type: type, touches: touches, cancelable: true, prevented: false, preventDefault() { this.prevented = true; } };
  (document.listeners[type] || []).forEach(f => f(ev)); return ev;
}
function gesture(startPair, movePair, scrollDuring) {
  msgs.scrollTop = 500;
  fire("touchstart", startPair);
  if (scrollDuring) { msgs.scrollTop = 420; }
  const ev = fire("touchmove", movePair);
  const res = { prevented: ev.prevented, scrollTop: msgs.scrollTop };
  fire("touchend", []);
  return res;
}
out.passive = (opts.touchmove || []).map(o => !!(o && o.passive));
// vertical two-finger swipe, 80 px down, fingers keep their distance (100 px apart)
out.swipe = gesture(touch(100, 100, 100, 200), touch(180, 180, 100, 200), true);
out.swipe9 = gesture(touch(100, 100, 100, 200), touch(109, 109, 100, 200), false);
out.swipe10 = gesture(touch(100, 100, 100, 200), touch(110, 110, 100, 200), false);
out.pinch = gesture(touch(100, 100, 100, 200), touch(100, 100, 60, 240), false);
out.one = gesture([{ clientX: 1, clientY: 1 }], [{ clientX: 1, clientY: 90 }], true);
// title
out.t0 = title.textContent;
nm.textContent = "Session A"; moCb && moCb();
out.t1 = title.textContent; out.t1title = title.title || "";
ci.classList.add("on"); cf.textContent = "ctx 123k / 1M (12%)"; moCb && moCb();
out.t2 = title.textContent; out.t2title = title.title || "";
nm.textContent = "Session B"; moCb && moCb();
out.t3 = title.textContent;
nm.textContent = "Select a session"; moCb && moCb();
out.t4 = title.textContent;
nm.textContent = "Session C"; moCb && moCb(); out.t5 = title.textContent;
process.stdout.write(JSON.stringify(out));
"""
(tmp / "runner.js").write_text(RUNNER, encoding="utf-8")
r = subprocess.run(["node", str(tmp / "runner.js"), str(HERE / "testlib" / "domstub.js"), str(HERE / "ui" / "focus.js")], capture_output=True, text=True, encoding="utf-8", timeout=60)
try:
    R = json.loads(r.stdout)
except Exception:
    R = {}
    fails.append("node run failed: " + (r.stderr or r.stdout)[:500]); print(fails[-1])
if R:
    check(R["passive"] == [False], "touchmove is registered once, with passive: false", R["passive"])
    check(R["swipe"]["prevented"] and R["swipe"]["scrollTop"] == 500, "vertical two-finger swipe: cancelled and the thread scroll position restored", R["swipe"])
    check(not R["swipe9"]["prevented"], "boundary: 9 px of common travel is inside the dead zone, not cancelled", R["swipe9"])
    check(R["swipe10"]["prevented"], "boundary: 10 px of common travel starts the cancel", R["swipe10"])
    check(not R["pinch"]["prevented"], "negative control: a pinch (fingers move apart) is not cancelled", R["pinch"])
    check(not R["one"]["prevented"] and R["one"]["scrollTop"] == 420, "negative control: a one-finger touch is untouched (the thread may scroll)", R["one"])
    check(R["t0"] == "Claude sessions", "no session open: the original title", R["t0"])
    check(R["t1"] == "Session A" and R["t1title"] == "Session A", "focus on, session open: the title shows its name", R)
    check("Session A" in R["t2"] and "ctx 123k / 1M (12%)" in R["t2"], "context size is appended when the page has it", R["t2"])
    check("\u00b7" in R["t2title"], "the tooltip carries name and context", R["t2title"])
    check("Session B" in R["t3"] and "Session A" not in R["t3"], "a rename is followed", R["t3"])
    check(R["t4"] == "Claude sessions", "no session open again: the original title is back", R["t4"])
    check("Session C" in R["t5"], "state transition: a session opens again -> its name", R["t5"])
print("%d passed, %d failed" % (passed, len(fails)))
sys.exit(1 if fails else 0)
