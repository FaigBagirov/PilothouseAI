"""Read-aloud player drag and the quote of selected text (web/ui/common.js), run under node with a minimal DOM (web/testlib/domstub.js).

Method: state-transition and equivalence-class checks with negative controls:
  Player
    * a drag of the bar moves it and stores the position as fractions of the visible area (positive); the stored value is clamped to 0..1
      when the pointer leaves the window (boundary values: beyond the left / top edge -> 0, beyond the right / bottom edge -> 1)
    * a press of under 5 px is a click, not a drag: no position is stored (negative control)
    * a press on a button of the bar never starts a drag (negative control)
    * a double tap on the grip removes the stored position (back to the default place above the composer)
  Quote
    * text selected inside the message is quoted (positive); a selection in ANOTHER message, or no selection, quotes the whole
      message (negative controls); the selection grabbed at press time survives the browser clearing it before the click
Basis: the contract comments of placeBar / wireDrag / UX.quoteSource in common.js.

Usage:  python web/test_player_quote.py <empty temp dir>        (needs node on PATH)
"""
import json, shutil, subprocess, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
tmp = Path(sys.argv[1] if len(sys.argv) > 1 else HERE / "_tmp_player").resolve()
shutil.rmtree(tmp, ignore_errors=True); tmp.mkdir(parents=True)

DRIVER = r"""
const stub = require(process.argv[2]);
stub.install();
global.innerWidth = 1000; global.innerHeight = 800;
let sel = null;
global.getSelection = () => sel;
global.Audio = function () { this.play = () => Promise.resolve(); this.pause = () => {}; this.addEventListener = () => {}; };
require(process.argv[3]);
const R = [];
function check(ok, what, extra) { R.push([!!ok, what, extra === undefined ? "" : String(extra)]); }
const KEY = "ux_tts_pos:/claude/live";
const api = () => new Promise(() => {});
const btn = document.createElement("button"); document.body.appendChild(btn);
document.documentElement.classList.remove("no-tts");      // TTS counts as configured for this test
try { UX.speak("One sentence here. Another one.", btn, api, { session: "s", label: "x" }); } catch (e) { check(false, "speak threw", e); }
const bar = document.querySelector(".tts-bar");
check(!!bar && !!bar.querySelector(".grip"), "the player bar has a drag grip");
function ev(x, y, target) { return { clientX: x, clientY: y, button: 0, isPrimary: true, pointerId: 7, target: target, type: "", preventDefault() {} }; }
function fire(type, e) { e.type = type; (bar.listeners[type] || []).forEach(f => f(e)); }
function drag(x0, y0, x1, y1, target) { fire("pointerdown", ev(x0, y0, target || bar)); fire("pointermove", ev((x0 + x1) / 2, (y0 + y1) / 2, target || bar)); fire("pointermove", ev(x1, y1, target || bar)); fire("pointerup", ev(x1, y1, target || bar)); }
(async function () {
  if (!bar) { process.stdout.write(JSON.stringify(R)); process.exit(0); }
  drag(500, 700, 502, 702);
  check(localStorage.getItem(KEY) === null, "a press under 5 px is a click, no position stored (negative control)");
  drag(500, 700, 600, 300, bar.querySelector("button"));
  check(localStorage.getItem(KEY) === null, "a press on a bar button never drags (negative control)");
  drag(0, 0, 250, 200);                                       // pressed at the bar origin (the stub bar sits at 0,0, size 0)
  const p = JSON.parse(localStorage.getItem(KEY) || "null");
  check(p && Math.abs(p.fx - 0.25) < 1e-9 && Math.abs(p.fy - 0.25) < 1e-9, "a drag stores the position as fractions (250/1000, 200/800)", JSON.stringify(p));
  check(bar.style.left === "250px" && bar.style.top === "200px", "the bar follows the pointer", bar.style.left + " " + bar.style.top);
  drag(0, 0, -300, -300);
  const q = JSON.parse(localStorage.getItem(KEY) || "null");
  check(q && q.fx === 0 && q.fy === 0, "beyond the top-left edge: clamped to 0", JSON.stringify(q));
  drag(0, 0, 5000, 5000);
  const r = JSON.parse(localStorage.getItem(KEY) || "null");
  check(r && r.fx === 1 && r.fy === 1, "beyond the bottom-right edge: clamped to 1", JSON.stringify(r));
  const grip = bar.querySelector(".grip");
  fire("pointerdown", ev(1, 1, grip)); fire("pointerup", ev(1, 1, grip));
  fire("pointerdown", ev(1, 1, grip)); fire("pointerup", ev(1, 1, grip));
  check(localStorage.getItem(KEY) === null, "a double tap on the grip resets to the default place");
  // quote
  const card = document.createElement("div"), other = document.createElement("div");
  card.appendChild(document.createTextNode("Full message text with a key line.")); other.appendChild(document.createTextNode("another"));
  document.body.appendChild(card); document.body.appendChild(other);
  const qb = document.createElement("button"); card.appendChild(qb);
  const pick = UX.quoteSource(qb, card, "Full message text with a key line.");
  function selectIn(node, text) { sel = { rangeCount: 1, isCollapsed: false, getRangeAt: () => ({ commonAncestorContainer: node.firstChild }), toString: () => text }; }
  selectIn(card, " key line ");
  check(pick() === "key line", "selected text inside the message is quoted");
  selectIn(other, "another");
  check(pick() === "Full message text with a key line.", "a selection in another message: the whole message (negative control)");
  sel = null;
  check(pick() === "Full message text with a key line.", "no selection: the whole message (negative control)");
  selectIn(card, "key");
  (qb.listeners.pointerdown || []).forEach(f => f({}));      // press: the selection is grabbed
  sel = { rangeCount: 0, isCollapsed: true };                    // the browser cleared it before the click
  check(pick() === "key", "the selection grabbed at press time survives the browser clearing it");
  process.stdout.write(JSON.stringify(R)); process.exit(0);
})().catch(e => { process.stdout.write(JSON.stringify(R.concat([[false, "exception", String(e && e.stack || e)]]))); process.exit(0); });
"""

drv = tmp / "driver.js"
drv.write_text(DRIVER, encoding="utf-8")
p = subprocess.run(["node", str(drv), str(HERE / "testlib" / "domstub.js"), str(HERE / "ui" / "common.js")],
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
