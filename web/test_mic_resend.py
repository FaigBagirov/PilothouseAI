"""Kept microphone recording (web/ui/common.js: UX.micStore + the resend / discard buttons of UX.bindMic), run under node with the minimal DOM of
web/testlib/domstub.js, a fake IndexedDB and a fake FileReader. Synthetic data only (a 3-byte "audio" blob).

Method: state transition testing of the one pending recording: none -> stored (found after a "reload") -> resend fails (kept) -> resend succeeds
(removed, text goes into the input) -> discard (removed); equivalence classes of the server answer (ok with text / ok but empty text / ok:false /
request error / login error), positive and negative controls (buttons hidden without a pending recording; a failed resend never deletes it;
no IndexedDB at all = the buttons still work from memory).
Basis: the behaviour stated in the comments of UX.bindMic ("only one recording is kept; success or the x removes it").
Usage:  python web/test_mic_resend.py <empty temp dir>        (needs node on PATH)
"""
import json, shutil, subprocess, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
tmp = Path(sys.argv[1] if len(sys.argv) > 1 else HERE / "_tmp_mic_resend").resolve()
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
stub.install();
const withDb = process.argv[4] !== "nodb";
const data = new Map();               // the fake IndexedDB store: key -> value
if (withDb) {
  global.indexedDB = { open() {
    const req = {};
    setTimeout(() => { req.result = { createObjectStore() {}, close() {}, transaction() {
      const t = {};
      t.objectStore = () => ({
        get: k => { const r = { result: data.get(k) }; setTimeout(() => t.oncomplete && t.oncomplete(), 0); return r; },
        put: (v, k) => { data.set(k, v); setTimeout(() => t.oncomplete && t.oncomplete(), 0); return {}; },
        delete: k => { data.delete(k); setTimeout(() => t.oncomplete && t.oncomplete(), 0); return {}; } });
      return t; } };
      req.onupgradeneeded && req.onupgradeneeded(); req.onsuccess && req.onsuccess(); }, 0);
    return req; } };
}
global.FileReader = function () { this.readAsDataURL = function () { const self = this; setTimeout(() => { self.result = "data:audio/webm;base64,QUJD"; self.onload(); }, 0); }; };
require(process.argv[3]);
const sleep = ms => new Promise(r => setTimeout(r, ms));
const wrap = document.createElement("div"); document.body.appendChild(wrap);
const btn = document.createElement("button"), cancel = document.createElement("button"), input = document.createElement("textarea");
input.value = ""; wrap.appendChild(btn); wrap.appendChild(cancel);
const errs = [], calls = []; let answer = { ok: true, text: "hello" };
function bind() {
  UX.bindMic({ btn: btn, cancel: cancel, input: input, onError: m => errs.push(m), grow: () => {},
    api: (u, opt) => { calls.push(JSON.parse(opt.body)); const a = answer; return a instanceof Error ? Promise.reject(a) : Promise.resolve(a); } });
}
const kids = () => ({ rs: wrap.childNodes.find(c => c.id === "micResend"), ds: wrap.childNodes.find(c => c.id === "micDiscard") });
const shown = () => { const k = kids(); return k.rs && k.ds ? [k.rs.style.display !== "none", k.ds.style.display !== "none"] : null; };
(async () => {
  const out = {};
  bind(); await sleep(20);
  out.initial = shown();                                                         // nothing stored: hidden
  if (!withDb) { process.stdout.write(JSON.stringify(out)); return; }
  data.clear(); data.set("pending:/claude/live", { blob: { size: 3 }, mime: "audio/webm", lang: "en", ts: 1 });
  const b2 = document.createElement("div"); // a second page load (new bindMic) finds the stored recording
  while (wrap.childNodes.length) { wrap.removeChild(wrap.childNodes[0]); }
  wrap.appendChild(btn); wrap.appendChild(cancel); bind(); await sleep(150);
  out.afterReload = shown();
  answer = { ok: false, error: "boom" }; kids().rs.onclick(); await sleep(150);
  out.afterFail = { shown: shown(), kept: data.has("pending:/claude/live"), msg: errs[errs.length - 1], body: calls[calls.length - 1], input: input.value };
  answer = new Error("HTTP 401"); kids().rs.onclick(); await sleep(150);
  out.afterLogin = { kept: data.has("pending:/claude/live"), msg: errs[errs.length - 1] };
  answer = { ok: true, text: "" }; kids().rs.onclick(); await sleep(150);
  out.afterEmpty = { shown: shown(), kept: data.has("pending:/claude/live"), input: input.value };
  data.set("pending:/claude/live", { blob: { size: 3 }, mime: "audio/webm", lang: "", ts: 2 });
  while (wrap.childNodes.length) { wrap.removeChild(wrap.childNodes[0]); }
  wrap.appendChild(btn); wrap.appendChild(cancel); bind(); await sleep(150);
  answer = { ok: true, text: "hello world" }; kids().rs.onclick(); await sleep(150);
  out.afterOk = { shown: shown(), kept: data.has("pending:/claude/live"), input: input.value, hasLang: "language" in calls[calls.length - 1] };
  data.set("pending:/claude/live", { blob: { size: 3 }, mime: "audio/mp4", lang: "de", ts: 3 });
  while (wrap.childNodes.length) { wrap.removeChild(wrap.childNodes[0]); }
  wrap.appendChild(btn); wrap.appendChild(cancel); bind(); await sleep(150);
  out.beforeDiscard = shown();
  kids().ds.onclick(); await sleep(150);
  out.afterDiscard = { shown: shown(), kept: data.has("pending:/claude/live") };
  process.stdout.write(JSON.stringify(out));
})();
"""
(tmp / "runner.js").write_text(RUNNER, encoding="utf-8")


def run(*extra):
    r = subprocess.run(["node", str(tmp / "runner.js"), str(HERE / "testlib" / "domstub.js"), str(HERE / "ui" / "common.js")] + list(extra),
                       capture_output=True, text=True, encoding="utf-8", timeout=60)
    try:
        return json.loads(r.stdout)
    except Exception:
        fails.append("node run failed: " + (r.stderr or r.stdout)[:500]); print(fails[-1]); return None


R = run()
if R:
    check(R["initial"] == [False, False], "no stored recording: resend and discard buttons are hidden", R["initial"])
    check(R["afterReload"] == [True, True], "a recording stored by an earlier page load is found: both buttons shown", R["afterReload"])
    a = R["afterFail"]
    check(a["shown"] == [True, True] and a["kept"] and "saved" in a["msg"] and a["body"]["language"] == "en" and a["body"]["format"] == "webm" and a["input"] == "",
          "resend, server says ok:false: recording kept, message says it is saved, stored language and format are re-sent", a)
    check(R["afterLogin"]["kept"] and "sign in" in R["afterLogin"]["msg"], "resend, login error (HTTP 401): kept, message asks to sign in", R["afterLogin"])
    a = R["afterEmpty"]
    check(not a["kept"] and a["shown"] == [False, False] and a["input"] == "", "resend, ok but no speech: removed (it cannot be recognised), nothing typed into the input", a)
    a = R["afterOk"]
    check(not a["kept"] and a["shown"] == [False, False] and a["input"] == "hello world" and not a["hasLang"], "resend succeeds: text appended to the input, recording removed, no language key when none was stored", a)
    check(R["beforeDiscard"] == [True, True], "a new stored recording: buttons shown again", R["beforeDiscard"])
    check(R["afterDiscard"] == {"shown": [False, False], "kept": False}, "discard: removed from the store and the buttons hide", R["afterDiscard"])
R = run("nodb")
if R:
    check(R["initial"] == [False, False], "no IndexedDB (negative control): the page still works, buttons hidden when nothing is pending", R["initial"])
print("%d passed, %d failed" % (passed, len(fails)))
sys.exit(1 if fails else 0)
