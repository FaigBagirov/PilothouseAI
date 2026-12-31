"""Rewind banner of the live page (web/claude_live.html, the "Rewind" block), run under node with a minimal DOM (web/testlib/domstub.js).

Method: state-transition checks of the banner (closed -> plan shown -> committed / cancelled) with equivalence classes and negative controls:
  * the arrow on a user message rewinds to BEFORE it (its text goes into the composer); on an answer to AFTER it (empty composer)
  * "Conversation + files" is preselected only when the plan has own files; files the session did not edit ("foreign") are listed as
    never touched and there is NO control that would restore them (negative control: no checkbox besides the force one, the POST body
    never carries a "foreign" key)
  * Send commits exactly one POST /console/rollback with uuid, mode, text and files; an empty text sends nothing (negative control)
  * a 409 "changed outside Claude" answer shows the overwrite checkbox; ticking it sends force=true on the next Send
  * Cancel puts the earlier draft back; plan text with markup is shown as text (no innerHTML: counted by the DOM stub)
Basis: the contract comments of rollbackTo / rwPaint / rwCommit in claude_live.html and the bridge rule "rewind restores only the
session's own edits". No numeric threshold.

Usage:  python web/test_rewind_ui.py <empty temp dir>        (needs node on PATH)
"""
import json, shutil, subprocess, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
tmp = Path(sys.argv[1] if len(sys.argv) > 1 else HERE / "_tmp_rewind_ui").resolve()
shutil.rmtree(tmp, ignore_errors=True); tmp.mkdir(parents=True)

page = (HERE / "claude_live.html").read_text(encoding="utf-8")
a = page.index("  // the same message? Equal after normalising whitespace")
b = page.index("  // runs of 3+ consecutive tool lines collapse")
(tmp / "rewind_block.js").write_text(page[a:b], encoding="utf-8")

DRIVER = r"""
const stub = require(process.argv[2]);
stub.install();
global.innerWidth = 1000;
const fs = require("fs");
const R = [];
function check(ok, what, extra) { R.push([!!ok, what, extra === undefined ? "" : String(extra)]); }
const els = {};
["rewindBar", "msg", "send", "rwRestart", "messages"].forEach(id => { const e = document.createElement(id === "msg" ? "textarea" : "div"); e.id = id; e.value = ""; document.body.appendChild(e); els[id] = e; });
global.$ = id => els[id] || null;
global.selected = "local_aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";
global.files = []; global.lastItems = []; global.rendered = []; global.pendingNodes = {};
const TOASTS = [], CALLS = [];
let PLAN = null, NEXT = null;
global.UX = { toast: t => TOASTS.push(t) };
global.grow = () => {}; global.renderChips = () => {}; global.upload = () => Promise.resolve(""); global.loadThread = () => Promise.resolve();
global.clearMessages = () => {}; global.copyText = () => Promise.resolve();
global.pendingNode = p => { const d = document.createElement("div"); d.textContent = p.text; return d; };
global.api = (url, opt) => {
  CALLS.push({ url: url, body: opt && opt.body ? JSON.parse(opt.body) : null });
  if (/rollback_plan$/.test(url)) { return Promise.resolve(PLAN); }
  if (/console\/rollback$/.test(url)) { const n = NEXT; NEXT = null; return n ? Promise.reject(new Error(n)) : Promise.resolve({ state: "pausing", files_restored: 1, files_backup: "/state/b", files_stamp: "20260101-000000-000" }); }
  return new Promise(() => {});
};
global.setInterval = () => 1; global.clearInterval = () => {};
eval(fs.readFileSync(process.argv[3], "utf8") + "\n;global.__rw = { rollbackTo, rwCommit, rwCancel, get: () => rw };");
const tick = () => new Promise(r => setTimeout(r, 0));
const UUID_U = "11111111-1111-4111-8111-111111111111", UUID_A = "22222222-2222-4222-8222-222222222222";
(async function () {
  const html0 = stub.DOM.innerHTMLSets;
  PLAN = { busy: [], files: { available: true, items: [{ path: "/p/own.md", action: "restore", external: false }],
           foreign: [{ path: "/p/<b>other</b>.md", action: "restore" }], external: [], note: "n" } };
  els.msg.value = "my old draft";
  __rw.rollbackTo({ id: UUID_U, role: "owner", text: "first question" });
  await tick(); await tick();
  const bar = els.rewindBar, txt = bar.textContent;
  check(__rw.get() && __rw.get().mode === "before", "user message -> mode before");
  check(els.msg.value === "first question", "its text is put into the composer", els.msg.value);
  check(__rw.get().useFiles === true, "own files in the plan: 'Conversation + files' preselected");
  check(txt.indexOf("/p/<b>other</b>.md") >= 0 && /never touched/.test(txt), "foreign file listed as text, marked never touched");
  const boxes = bar.querySelectorAll("input").filter(i => i.type === "checkbox");
  check(boxes.length === 0, "NEGATIVE: no checkbox that could restore foreign files", boxes.length);
  check(stub.DOM.innerHTMLSets === html0, "no innerHTML while painting the plan");

  els.msg.value = "   ";
  __rw.rwCommit(); await tick();
  check(!CALLS.some(c => /console\/rollback$/.test(c.url)), "NEGATIVE: empty text sends nothing");

  els.msg.value = "edited question"; NEXT = "1 file(s) changed outside Claude since its last edit: /p/own.md";
  __rw.rwCommit(); await tick(); await tick(); await tick();
  let posts = CALLS.filter(c => /console\/rollback$/.test(c.url));
  check(posts.length === 1, "one POST per Send", posts.length);
  const b0 = posts[0].body;
  check(b0.uuid === UUID_U && b0.mode === "before" && b0.files === true && b0.force === false && b0.text === "edited question", "POST body: uuid, mode, files, force=false, text", JSON.stringify(b0));
  check(!("foreign" in b0), "NEGATIVE: the POST body has no 'foreign' key", JSON.stringify(b0));
  const force = bar.querySelectorAll("input").filter(i => i.type === "checkbox");
  check(force.length === 1 && /overwrite them anyway/.test(force[0].parentNode.textContent), "409 'changed outside' -> the overwrite checkbox appears", force.length);
  force[0].checked = true; force[0].onchange();
  __rw.rwCommit(); await tick(); await tick(); await tick();
  posts = CALLS.filter(c => /console\/rollback$/.test(c.url));
  check(posts.length === 2 && posts[1].body.force === true, "after ticking it, Send carries force=true");
  check(__rw.get() && __rw.get().done && /restored/.test(bar.textContent), "committed: the banner says what was restored");

  PLAN = { busy: [], files: { available: false, reason: "no checkpoint", items: [], foreign: [] } };
  global.selected = "local_bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb";
  els.msg.value = "draft two";
  __rw.rollbackTo({ id: UUID_A, role: "assistant", text: "an answer" });
  await tick(); await tick();
  check(__rw.get().mode === "after" && els.msg.value === "", "answer -> mode after, empty composer");
  check(__rw.get().useFiles === false && /not available: no checkpoint/.test(els.rewindBar.textContent), "no checkpoint: conversation only, the reason is shown");
  __rw.rwCancel();
  check(__rw.get() === null && els.msg.value === "draft two" && els.rewindBar.textContent === "", "Cancel restores the earlier draft and closes the banner");
  process.stdout.write(JSON.stringify(R));
})().catch(e => { R.push([false, "driver threw", String(e && e.stack || e)]); process.stdout.write(JSON.stringify(R)); });
"""
(tmp / "driver.js").write_text(DRIVER, encoding="utf-8")
p = subprocess.run(["node", str(tmp / "driver.js"), str(HERE / "testlib" / "domstub.js"), str(tmp / "rewind_block.js")],
                   capture_output=True, text=True, encoding="utf-8", timeout=120)
try:
    res = json.loads(p.stdout)
except ValueError:
    print("node failed:", p.stdout[-2000:], p.stderr[-2000:])
    sys.exit(1)
bad = 0
for ok, what, extra in res:
    print(("ok:   " if ok else "FAIL: ") + what + (("  [" + extra + "]") if extra and not ok else ""))
    bad += 0 if ok else 1
print("RESULT:", "all %d passed" % len(res) if not bad else "%d of %d FAILED" % (bad, len(res)))
sys.exit(1 if bad or len(res) < 16 else 0)          # 16 = every check of the driver ran (completeness, not a quality threshold)
