"""Side panel rows (web/ui/panel.js), run under node with a minimal DOM (web/testlib/domstub.js; like a browser it refuses invalid tag names).

Method: equivalence classes of a Terminal card - finished / failed (error: true) / still running - each expanded by a click (state
transition closed -> open -> closed), with the expected body: the command, then the output; a failed card's output has class "err"
(the failed class used to throw while expanding: regression check). Files: no link while the [fs] roots are unknown or the path is
outside them (negative controls, including a sibling folder whose name starts like the root); a viewer link (/fs/_open) once the path is
inside a root (positive control). Links: only http(s) URLs become anchors (negative control: a javascript: URL is dropped). Transcript text is never parsed as
HTML (innerHTML assignments counted by the DOM stub). Basis: the contract comments of panel.js. No numeric threshold.

Usage:  python web/test_panel.py <empty temp dir>        (needs node on PATH)
"""
import json, shutil, subprocess, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
tmp = Path(sys.argv[1] if len(sys.argv) > 1 else HERE / "_tmp_panel").resolve()
shutil.rmtree(tmp, ignore_errors=True); tmp.mkdir(parents=True)

DRIVER = r"""
const stub = require(process.argv[2]);
stub.install();
require(process.argv[4]);          // ui/common.js (UX.fsPathEl: file names become viewer links only inside the [fs] roots)
require(process.argv[3]);
const R = [];
function check(ok, what, extra) { R.push([!!ok, what, extra === undefined ? "" : String(extra)]); }
const html0 = stub.DOM.innerHTMLSets;
const box = document.createElement("div"); document.body.appendChild(box);
const rows = [
  { id: "t1", tool: "Bash", command: "echo ok", out: "ok", error: false, ts: "2026-01-01T10:00:00Z" },
  { id: "t2", tool: "Bash", command: "exit 3", out: "<b>boom</b>", error: true, ts: "2026-01-01T10:00:01Z" },
  { id: "t3", tool: "PowerShell", command: "Start-Sleep 99", out: null, error: false, ts: "2026-01-01T10:00:02Z" }
];
try { PanelUI.term(box, rows); check(true, "term() draws the three cards"); } catch (e) { check(false, "term() threw", e); }
const cards = box.querySelectorAll(".pn-term");
check(cards.length === 3, "three cards", cards.length);
function open(card) { const h = card.querySelector(".th"); try { h.click(); return null; } catch (e) { return e; } }
const e2 = open(cards[1]);
check(!e2, "a FAILED card expands without an error (regression: invalid tag name)", e2 && e2.name);
const pres = cards[1].querySelectorAll("pre");
check(pres.length === 2 && pres[0].textContent === "exit 3", "failed card: the command first", pres.length);
check(pres.length === 2 && pres[1].className === "err" && pres[1].textContent === "<b>boom</b>", "failed card: the output with class err, as text", pres[1] && pres[1].className);
check(cards[1].querySelector(".th").getAttribute("aria-expanded") === "true", "failed card: aria-expanded true");
open(cards[1]);
check(cards[1].querySelector(".th").getAttribute("aria-expanded") === "false", "a second click closes it");
const e1 = open(cards[0]), p1 = cards[0].querySelectorAll("pre");
check(!e1 && p1.length === 2 && p1[1].className === "" && p1[1].textContent === "ok", "finished card: output without the err class");
const e3 = open(cards[2]), p3 = cards[2].querySelectorAll("pre");
check(!e3 && p3.length === 2 && p3[1].textContent === "(no output yet)", "running card: '(no output yet)'");

const fb = document.createElement("div"); document.body.appendChild(fb);
PanelUI.files(fb, [{ path: "D:\\proj\\report.md", ts: "2026-01-01T10:00:00Z", src: "assistant", written: true }]);
check(fb.textContent.indexOf("report.md") >= 0 && fb.querySelectorAll("a").length === 0, "files: roots unknown -> the name is shown, NO link (negative control)");
UX.fsSetRoots({ roots: ["D:\\proj"], case_insensitive: true });
const fa = fb.querySelectorAll("a");
check(fa.length === 1 && fa[0].href === "/fs/_open?p=" + encodeURIComponent("D:\\proj\\report.md") && fa[0].target === "_blank", "files: inside an [fs] root -> the name becomes a viewer link once the roots load", fa.length && fa[0].href);
const fo = document.createElement("div"); document.body.appendChild(fo);
PanelUI.files(fo, [{ path: "D:\\other\\x.md", ts: "", src: "assistant" }, { path: "D:\\proj2\\y.md", ts: "", src: "assistant" }]);
check(fo.querySelectorAll("a").length === 0, "files: outside the roots (also a sibling folder whose name starts like the root) -> plain text (negative control)");
UX.fsSetRoots({ roots: [], case_insensitive: true });
check(fb.querySelectorAll("button").length === 1 && fb.querySelector("button").textContent === "Copy path", "files: only a Copy path button");
const lb = document.createElement("div"); document.body.appendChild(lb);
PanelUI.links(lb, [{ url: "https://example.com/a", ts: "", src: "user" }, { url: "javascript:alert(1)", ts: "", src: "user" }]);
const as = lb.querySelectorAll("a");
check(as.length === 1 && as[0].href === "https://example.com/a" && as[0].rel === "noopener noreferrer", "links: only the https URL is an anchor (javascript: dropped)", as.length);
check(stub.DOM.innerHTMLSets === html0, "no innerHTML with row data");
process.stdout.write(JSON.stringify(R));
"""
(tmp / "driver.js").write_text(DRIVER, encoding="utf-8")
p = subprocess.run(["node", str(tmp / "driver.js"), str(HERE / "testlib" / "domstub.js"), str(HERE / "ui" / "panel.js"), str(HERE / "ui" / "common.js")],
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
sys.exit(1 if bad or len(res) < 13 else 0)          # 13 = every check of the driver ran (completeness, not a quality threshold)
