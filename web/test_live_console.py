"""Live block of the Claude page (web/ui/console.js) while a turn runs: text written mid-turn is a visible bubble, the "Working" block
(thinking rows and tool steps) is folded, and a text the thread already shows is never drawn twice. Run under node with a minimal DOM
(web/testlib/domstub.js) and a scripted fake bridge (no server, no browser).

Method: a state-transition test of one synthetic turn (think -> tool -> text -> hand-over -> same text again -> new text -> click ->
result), each transition checked against the contract written in console.js; positive and negative controls:
  * the bubble stays visible while the block is folded   (positive)    / thinking and tool rows are folded (negative: hidden)
  * handOver removes ONLY the bubble whose text the thread drew (positive) / a different streaming bubble stays (negative)
  * the same text event after a hand-over draws nothing (dedupe)        / a later DIFFERENT text is drawn (control that drawing still works)
  * a click opens the block for the rest of the turn; the next turn starts folded again (state reset at the turn end)
Basis: the contract comments in console.js (renderEvent, handOver, updateMaster); no timing thresholds are asserted, the waits only
bound a hang (poll period 600 ms, turn-end clean-up 1.5 s + 0.4 s in console.js).

Usage:  python web/test_live_console.py <empty temp dir>        (needs node on PATH)
"""
import json, shutil, subprocess, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
tmp = Path(sys.argv[1] if len(sys.argv) > 1 else HERE / "_tmp_live").resolve()
shutil.rmtree(tmp, ignore_errors=True); tmp.mkdir(parents=True)

DRIVER = r"""
const stub = require(process.argv[2]);
stub.install();
require(process.argv[3]);
const results = [];
function check(ok, what, extra) { results.push([!!ok, what, extra === undefined ? "" : String(extra)]); }
const live = document.createElement("div"), bar = document.createElement("div"), cards = document.createElement("div");
document.body.appendChild(bar); document.body.appendChild(cards); document.body.appendChild(live);
let batches = [], seq = 0;
function api(path) {
  if (path.indexOf("status/") >= 0) { return Promise.resolve({ locked: true, allowed: true, busy: true, state: "running", relay: false }); }
  if (path.indexOf("events/") >= 0) { const evs = batches.shift() || []; seq += evs.length; return Promise.resolve({ events: evs, seq: seq }); }
  return Promise.resolve({});
}
ConsoleUI.init({ live: live, bar: bar, cards: cards, api: api, toast: function () {}, onTurnEnd: function () { return Promise.resolve(); } });
const sleep = ms => new Promise(r => setTimeout(r, ms));
async function feed(evs) { batches.push(evs); for (let i = 0; i < 40 && batches.length; i++) { await sleep(100); } await sleep(50); }
const bubbles = () => live.querySelectorAll(".con-live-bubble");
const master = () => live.querySelector(".con-master");
(async function () {
  ConsoleUI.setSession("local_aaaaaaaa-0000-4000-8000-000000000001");
  await sleep(300);
  await feed([{ kind: "warmup" }]);                               // the first batch of a session is skipped only when it ends with a finished turn
  await feed([{ kind: "think", state: "start" }, { kind: "think", state: "end", dur: 2, text: "plan" },
              { kind: "tool", id: "t1", name: "Bash", input: { command: "ls" } },
              { kind: "delta", text: "Looking at the " }, { kind: "text", text: "Looking at the logs first." }]);
  const css = (document.getElementById("conStyle") || {}).textContent || "";
  check(bubbles().length === 1 && bubbles()[0].textContent === "Looking at the logs first.", "mid-turn text is one bubble", bubbles().length);
  check(live.classList.contains("live-collapsed"), "Working block is folded by default");
  check(master() && /^▸ Working/.test(master().textContent), "header says folded Working", master() && master().textContent);
  check(css.indexOf(".con-live.live-collapsed > :not(.con-master):not(.con-live-bubble)") >= 0, "the fold rule exempts text bubbles (bubble stays visible)");
  check(live.querySelectorAll(".con-step").length === 1 && live.querySelectorAll(".con-think").length === 1, "thinking and tool rows exist (they are what folds)");
  // a second text starts streaming, then the thread draws only the first one
  await feed([{ kind: "tool", id: "t2", name: "Read", input: { file_path: "a.txt" } }, { kind: "delta", text: "Still streaming" }]);
  ConsoleUI.handOver(["Looking   at the logs\nfirst."]);         // whitespace differs: normalised match
  check(bubbles().length === 1 && bubbles()[0].textContent === "Still streaming", "handOver removed only the drawn text; the streaming one stays", Array.prototype.map.call(bubbles(), b => b.textContent).join("|"));
  // the same text event arrives again (late poll): no second copy
  await feed([{ kind: "text", text: "Still streaming" }, { kind: "tool", id: "t3", name: "Bash", input: { command: "pwd" } }]);
  ConsoleUI.handOver(["Still streaming"]);
  check(bubbles().length === 0, "after both hand-overs no live bubble is left", bubbles().length);
  await feed([{ kind: "text", text: "Still streaming" }]);
  check(bubbles().length === 0, "the handed text event draws nothing (dedupe)", bubbles().length);
  await feed([{ kind: "delta", text: "Done" }, { kind: "text", text: "Done." }]);
  check(bubbles().length === 1 && bubbles()[0].textContent === "Done.", "a later different text is drawn (control)", bubbles().length);
  // a click opens the block for this turn
  master().click();
  check(!live.classList.contains("live-collapsed") && /^▾/.test(master().textContent), "a click opens the Working block", master().textContent);
  await feed([{ kind: "result", is_error: false }]);
  await sleep(2600);
  check(live.childNodes.length === 0, "the turn end clears the live block", live.childNodes.length);
  await feed([{ kind: "think", state: "start" }]);
  check(live.classList.contains("live-collapsed"), "the next turn starts folded again");
  process.stdout.write(JSON.stringify(results));
  process.exit(0);
})().catch(e => { process.stdout.write(JSON.stringify(results.concat([[false, "exception", String(e && e.stack || e)]]))); process.exit(0); });
"""

drv = tmp / "driver.js"
drv.write_text(DRIVER, encoding="utf-8")
p = subprocess.run(["node", str(drv), str(HERE / "testlib" / "domstub.js"), str(HERE / "ui" / "console.js")],
                   capture_output=True, text=True, encoding="utf-8", timeout=120)
fails = []
if p.returncode != 0 or not p.stdout.strip():
    fails.append("node run")
    print("FAIL node run", p.stderr[-800:])
else:
    for ok, what, extra in json.loads(p.stdout):
        if not ok:
            fails.append(what)
            print("FAIL " + what + ("  " + extra if extra else ""))
    print("%d checks, %d failed" % (len(json.loads(p.stdout)), len(fails)))
sys.exit(1 if fails else 0)
