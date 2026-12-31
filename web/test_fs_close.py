"""Close cross of the /fs pages (web/ui/fsclose.js, used by fs_view._page and the .md viewer), run under node with a stubbed browser.

Method: equivalence classes of the environment (desktop browser tab, phone / installed app) x history (first page of its own tab / has
earlier pages), boundary values (history.length 1 vs 2), positive and negative controls on window.close() (it must be called only for
a desktop first page), state transition of the same-document back loop (popstate with the same page goes back again, at most 50 times;
after pagehide nothing more happens), and wiring checks (the pages load the script, the route serves it, mdview.js no longer closes by itself).
Basis: the contract stated in the header of web/ui/fsclose.js (window.close() closes a whole installed-app window, so it is never called there).
No numeric threshold other than the 4 s / 200 ms / 50 limits written in the script itself.

Usage:  python web/test_fs_close.py <empty temp dir>        (needs node on PATH and requirements.txt for the wiring part)
"""
import json, re, shutil, subprocess, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
tmp = Path(sys.argv[1] if len(sys.argv) > 1 else HERE / "_tmp_fs_close").resolve()
shutil.rmtree(tmp, ignore_errors=True); tmp.mkdir(parents=True)
fails, passed = [], 0


def check(cond, what, extra=""):
    global passed
    if cond:
        passed += 1; print("ok   ", what)
    else:
        fails.append(what); print("FAIL ", what, str(extra)[:300])


RUNNER = r"""
const vm = require("vm"), fs = require("fs");
const src = fs.readFileSync(process.argv[2], "utf8");
const cases = JSON.parse(process.argv[3]);
function run(c) {
  const log = [], timers = [], handlers = {};
  const loc = { pathname: "/fs/0/a.md", search: "", replace: u => log.push("replace " + u) };
  const btn = { attrs: c.href ? { href: c.href } : {}, getAttribute(k) { return this.attrs[k] === undefined ? null : this.attrs[k]; },
                addEventListener(t, f) { this.click = f; } };
  const ctx = {
    document: { getElementById: id => (id === c.id ? btn : null) },
    history: { length: c.hist, back: () => log.push("back") },
    location: loc, navigator: { userAgent: c.ua || "Mozilla/5.0 (Windows NT 10.0)", standalone: c.standalone },
    window: { close: () => log.push("close"), matchMedia: c.display ? (q => ({ matches: q.indexOf(c.display) >= 0 })) : undefined },
    matchMedia: c.display ? (q => ({ matches: q.indexOf(c.display) >= 0 })) : undefined,
    addEventListener: (t, f) => { handlers[t] = f; },
    setTimeout: (f, ms) => { timers.push([ms, f]); },
  };
  vm.runInNewContext(src, ctx);
  if (!btn.click) { return { wired: false }; }
  btn.click({ preventDefault: () => log.push("prevent") });
  const out = { wired: true, afterClick: log.slice(), timers: timers.map(t => t[0]) };
  if (c.popstates) { for (let i = 0; i < c.popstates; i++) { handlers.popstate(); } out.backs = log.filter(x => x === "back").length; }
  if (c.pagehide) { handlers.pagehide(); const n = log.length; timers.splice(0).forEach(t => t[1]()); out.afterLeave = log.length - n; }
  else { timers.splice(0).forEach(t => t[1]()); out.afterTimers = log.slice(); }
  return out;
}
const out = {};
for (const k of Object.keys(cases)) { out[k] = run(cases[k]); }
process.stdout.write(JSON.stringify(out));
"""
(tmp / "runner.js").write_text(RUNNER, encoding="utf-8")
CASES = {
    "desk_first": {"id": "fsClose", "href": "/claude/live", "hist": 1},
    "desk_has_history": {"id": "fsClose", "href": "/claude/live", "hist": 2},
    "android": {"id": "fsClose", "href": "/claude/live", "hist": 1, "ua": "Mozilla/5.0 (Linux; Android 14; Phone)"},
    "ios_standalone": {"id": "fsClose", "href": "/claude/live", "hist": 1, "standalone": True},
    "installed_standalone": {"id": "fsClose", "href": "/claude/live", "hist": 1, "display": "standalone"},
    "installed_fullscreen_hist": {"id": "fsClose", "href": "/claude/live", "hist": 4, "display": "fullscreen"},
    "browser_display_mode": {"id": "fsClose", "href": "/claude/live", "hist": 1, "display": "browser"},
    "button_no_href": {"id": "mdClose", "hist": 1, "ua": "Mozilla/5.0 (Linux; Android 14)"},
    "no_element": {"id": "other", "href": "/claude/live", "hist": 1},
    "same_doc_steps": {"id": "fsClose", "href": "/claude/live", "hist": 3, "popstates": 80},
    "left_page": {"id": "fsClose", "href": "/claude/live", "hist": 3, "pagehide": True},
}
r = subprocess.run(["node", str(tmp / "runner.js"), str(HERE / "ui" / "fsclose.js"), json.dumps(CASES)], capture_output=True, text=True, encoding="utf-8", timeout=60)
try:
    R = json.loads(r.stdout)
except Exception:
    R = {}
    fails.append("node run failed: " + r.stderr[:300])
if R:
    d = R["desk_first"]
    check(d["afterClick"] == ["prevent", "close"] and d["timers"] == [200], "desktop, first page of its tab: window.close() is called, the fallback waits 200 ms", d)
    check(d["afterTimers"] == ["prevent", "close", "replace /claude/live"], "desktop first page where close is refused: the link target is opened after the wait", d)
    d = R["desk_has_history"]
    check("close" not in d["afterTimers"] and d["afterClick"] == ["prevent", "back"] and d["timers"] == [4000], "desktop, earlier pages exist (history 2): no window.close(), one step back, 4 s fallback", d)
    check(d["afterTimers"][-1] == "replace /claude/live", "... back that did not leave the page within 4 s -> the interface", d)
    for k, why in (("android", "Android"), ("ios_standalone", "iOS standalone"), ("installed_standalone", "display-mode standalone")):
        d = R[k]
        check("close" not in d["afterTimers"] and d["afterClick"] == ["prevent", "replace /claude/live"], "%s, history 1: NEVER window.close(), straight to the interface" % why, d)
    d = R["installed_fullscreen_hist"]
    check("close" not in d["afterTimers"] and d["afterClick"] == ["prevent", "back"], "installed app (fullscreen), earlier pages: back, no window.close()", d)
    d = R["browser_display_mode"]
    check(d["afterClick"] == ["prevent", "close"], "negative control: display-mode browser is a normal desktop tab (window.close() still used)", d)
    d = R["button_no_href"]
    check(d["afterClick"] == ["prevent", "replace /claude/live"], "a button without href falls back to /claude/live", d)
    check(R["no_element"] == {"wired": False}, "a page without the close element: nothing is wired")
    d = R["same_doc_steps"]
    check(d["backs"] == 51, "same-document back steps (a dropped #anchor): back again, at most 50 extra times (1 + 50)", d)
    check(R["left_page"]["afterLeave"] == 0, "after pagehide (the back has started) no fallback navigation happens", R["left_page"])

# wiring
src = (HERE / "ui" / "fsclose.js").read_text(encoding="utf-8")
check("window.close()" in src and "Android" in src and "display-mode" in src, "script has the desktop close and the app detection")
mv = (HERE / "ui" / "mdview.js").read_text(encoding="utf-8")
check("window.close" not in mv and "mdClose" not in re.sub(r"/\*.*?\*/|//[^\n]*", "", mv, flags=re.S), "mdview.js no longer closes by itself (fsclose.js does)")
try:
    import fs_view, claude_bridge
    check('src="/ui/fsclose.js"' in fs_view._page(404, "t", "").body.decode() and 'id="fsClose"' in fs_view._page(404, "t", "").body.decode(), "error / list pages load fsclose.js and have #fsClose")
    check("fsclose.js" in fs_view.MD_PAGE and 'id="mdClose"' in fs_view.MD_PAGE, "the .md viewer loads fsclose.js and has #mdClose")
    check("fsclose.js" in claude_bridge._UI_FILES and (HERE / "ui" / "fsclose.js").exists(), "/ui/fsclose.js is whitelisted and exists")
    check("script-src 'self'" in fs_view.PAGE_CSP and "unsafe-inline" not in fs_view.PAGE_CSP.split("style-src")[0], "the page CSP still allows only same-origin scripts")
except ImportError as e:
    fails.append("wiring part needs requirements.txt: %s" % e)
print("%d passed, %d failed" % (passed, len(fails)))
for f in fails:
    print("  FAILED:", f)
sys.exit(1 if fails else 0)
