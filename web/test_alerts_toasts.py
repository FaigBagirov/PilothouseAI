"""Toasts (web/ui/common.js) and the permission-request alert (web/ui/notify.js), run under node with a minimal DOM
(web/testlib/domstub.js) and a fake AudioContext that only counts the notes played.

Method: equivalence classes with positive and negative controls:
  Toasts
    * the same plain notice twice -> ONE toast with a counter "(x2)" (positive); a different text -> a second toast (control)
    * a toast that carries a button (an action toast) is never merged into (negative control)
    * swipe: a horizontal drag of >= 80 px hides the toast, a 40 px drag does not (boundary values around the documented 80 px threshold)
    * the toast stylesheet is translucent (an rgba background with alpha below 1)
  Permission request (Notify.show type "approvals")
    * a new request: two notes (the double sound), an orange "apr" toast naming the session and the action, with an Open button (positive)
    * the same request key again: nothing (one alert per request) (negative control)
    * "quiet" (the request is already on the screen): sound only, no toast
    * the "Distinct sound" switch off: toast without sound; the "Permission requests" switch off: neither (the mute controls)
    * a turn alert ("turn") with notifications not enabled: no sound and no toast (negative control: the approval cue is the only
      alert that works without the system notification)
Basis: the contracts in the comments of common.js (UX.toast, swipeAway) and notify.js (cue, Notify.show, Notify.once).

Usage:  python web/test_alerts_toasts.py <empty temp dir>        (needs node on PATH)
"""
import json, shutil, subprocess, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
tmp = Path(sys.argv[1] if len(sys.argv) > 1 else HERE / "_tmp_alerts").resolve()
shutil.rmtree(tmp, ignore_errors=True); tmp.mkdir(parents=True)

DRIVER = r"""
const stub = require(process.argv[2]);
stub.install();
let notes = 0;
function Osc() { this.frequency = {}; } Osc.prototype.connect = function () {}; Osc.prototype.start = function () { notes++; }; Osc.prototype.stop = function () {};
function Gain() { this.gain = { value: 0, setValueAtTime() {}, linearRampToValueAtTime() {}, exponentialRampToValueAtTime() {} }; } Gain.prototype.connect = function () {};
global.AudioContext = function () { this.currentTime = 0; this.state = "running"; this.destination = {}; };
AudioContext.prototype.createOscillator = function () { return new Osc(); };
AudioContext.prototype.createGain = function () { return new Gain(); };
global.innerWidth = 1000; global.innerHeight = 800;
require(process.argv[3]); require(process.argv[4]);
const R = [];
function check(ok, what, extra) { R.push([!!ok, what, extra === undefined ? "" : String(extra)]); }
const sleep = ms => new Promise(r => setTimeout(r, ms));
const toasts = () => document.getElementById("toasts").children;
(async function () {
  UX.toast("Saved"); UX.toast("Saved");
  check(toasts().length === 1 && toasts()[0].textContent === "Saved (×2)", "same notice twice: one toast with a counter", toasts()[0].textContent);
  UX.toast("Other");
  check(toasts().length === 2, "a different notice is a second toast (control)");
  const t = UX.toast("Act"); const b = document.createElement("button"); t.appendChild(b); UX.toast("Act");
  check(toasts().length === 4, "a toast with a button is never merged into (negative control)", toasts().length);
  const css = (document.getElementById("toast-css") || {}).textContent || "";
  const m = /\.toast \{ background: rgba\(\d+,\d+,\d+,(\.\d+|0\.\d+)\)/.exec(css);
  check(m && parseFloat(m[1]) < 1, "toast background is translucent", m && m[1]);
  // swipe: drag 40 px (stays), drag 120 px (hidden)
  function drag(el, dx) {
    const L = el.listeners; const ev = (x) => ({ clientX: x, clientY: 10, button: 0, pointerId: 1, target: el, preventDefault() {}, stopPropagation() {} });
    L.pointerdown.forEach(f => f(ev(100))); L.pointermove.forEach(f => f(ev(100 + dx / 2))); L.pointermove.forEach(f => f(ev(100 + dx))); L.pointerup.forEach(f => f(ev(100 + dx)));
  }
  const s1 = UX.toast("swipe short"); drag(s1, 40); await sleep(250);
  check(!!s1.parentNode, "a 40 px drag keeps the toast (below the 80 px threshold)");
  const s2 = UX.toast("swipe long"); drag(s2, 120); await sleep(250);
  check(!s2.parentNode, "a 120 px drag hides the toast");
  document.getElementById("toasts").textContent = "";
  // permission request
  notes = 0;
  Notify.show("approvals", "Approval needed: S", "", "apr:r1", "/claude/live?s=x", { name: "Build", what: "Bash: npm test" });
  await sleep(120);
  const ap = Array.prototype.filter.call(toasts(), x => x.classList.contains("apr"));
  check(notes === 2, "new request: two notes (double sound)", notes);
  check(ap.length === 1 && /Build/.test(ap[0].textContent) && /Bash: npm test/.test(ap[0].textContent) && ap[0].querySelector("button") && ap[0].querySelector("button").textContent === "Open",
        "new request: orange toast with session, action and an Open button", ap.length && ap[0].textContent);
  notes = 0;
  Notify.show("approvals", "Approval needed: S", "", "apr:r1", "/", { name: "Build", what: "x" }); await sleep(120);
  check(notes === 0 && toasts().length === 1, "the same request key again: nothing (negative control)", [notes, toasts().length]);
  notes = 0;
  Notify.show("approvals", "A", "", "apr:r2", "/", { name: "B", quiet: true }); await sleep(120);
  check(notes === 2 && toasts().length === 1, "quiet request: sound only, no toast", [notes, toasts().length]);
  localStorage.setItem("notify_prefs", JSON.stringify({ apprSound: false })); notes = 0;
  Notify.show("approvals", "A", "", "apr:r3", "/", { name: "B" }); await sleep(120);
  check(notes === 0 && toasts().length === 2, "distinct-sound switch off: toast without sound", [notes, toasts().length]);
  localStorage.setItem("notify_prefs", JSON.stringify({ approvals: false })); notes = 0;
  Notify.show("approvals", "A", "", "apr:r4", "/", { name: "B" }); await sleep(120);
  check(notes === 0 && toasts().length === 2, "permission-requests switch off: no sound, no toast", [notes, toasts().length]);
  localStorage.setItem("notify_prefs", JSON.stringify({})); notes = 0;
  Notify.show("turn", "Session finished: B", "", "cturn:x:1", "/"); await sleep(120);
  check(notes === 0 && toasts().length === 2, "turn alert with notifications not enabled: silent (negative control)", [notes, toasts().length]);
  process.stdout.write(JSON.stringify(R)); process.exit(0);
})().catch(e => { process.stdout.write(JSON.stringify(R.concat([[false, "exception", String(e && e.stack || e)]]))); process.exit(0); });
"""

drv = tmp / "driver.js"
drv.write_text(DRIVER, encoding="utf-8")
p = subprocess.run(["node", str(drv), str(HERE / "testlib" / "domstub.js"), str(HERE / "ui" / "common.js"), str(HERE / "ui" / "notify.js")],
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
