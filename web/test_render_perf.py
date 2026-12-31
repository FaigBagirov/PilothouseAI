"""Cost of the colour markup in web/ui/common.js on hostile input, and the bracket matching that keeps it linear.

Problem covered: for every unclosed ":red[" the old renderer scanned to the end of the line, so N unclosed tokens cost O(N x length).
Measured baseline of the old code (node v20.19.5, the development PC, one render under web/testlib/domstub.js): ":red[" x 20 000
(100 KB) = 3.9 s, ":red[" x 50 000 (250 KB) = 24 s. Basis of the pass limits below: that baseline. A render must take less than one tenth
of it (0.39 s for 100 KB, 2.4 s for 250 KB) on the same kind of machine; the measured times are printed with the node version.

Method:
  * stress inputs: 100 KB and 250 KB of unclosed ":red[", and a mixed case (unclosed tokens, then a closed colour and nested brackets);
  * equivalence of the output on normal inputs: explicit expected HTML for closed, nested, unclosed-then-closed, a bracket inside a link
    text, and a colour that closes on a later "]" of nested text (the old and new matching rules agree on each of them);
  * list number clamp: boundary values 999 999 (kept), 1 000 000 and a 20-digit number (shown as 999 999); display hygiene only, HTML
    itself allows any integer.

Usage:  python web/test_render_perf.py <empty temp dir>        (needs node on PATH)
"""
import json, shutil, subprocess, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
tmp = Path(sys.argv[1] if len(sys.argv) > 1 else HERE / "_tmp_perf").resolve()
shutil.rmtree(tmp, ignore_errors=True); tmp.mkdir(parents=True)

DRIVER = r"""
const stub = require(process.argv[2]);
stub.install();
require(process.argv[3]);
const R = [];
function check(ok, what, extra) { R.push([!!ok, what, extra === undefined ? "" : String(extra)]); }
function render(t) { const b = document.createElement("div"); UX.renderRich(b, t); return b; }
function timed(t) { const t0 = process.hrtime.bigint(); const b = render(t); return [Number(process.hrtime.bigint() - t0) / 1e9, b]; }
const s100 = ":red[".repeat(20000), s250 = ":red[".repeat(50000);
let [t1, b1] = timed(s100);
check(t1 < 0.39, "100 KB of unclosed :red[ renders in < 0.39 s (baseline 3.9 s)", t1.toFixed(3) + " s");
check(b1.textContent === s100 && b1.querySelectorAll("span").length === 0, "100 KB: all of it stays literal text");
let [t2, b2] = timed(s250);
check(t2 < 2.4, "250 KB of unclosed :red[ renders in < 2.4 s (baseline 24 s)", t2.toFixed(3) + " s");
const mixed = ":red[".repeat(10000) + " :green[ok] and :red[a [b] c] end";
let [t3, b3] = timed(mixed);
check(t3 < 0.39, "mixed 50 KB renders in < 0.39 s", t3.toFixed(3) + " s");
const H = t => render(t).innerHTML;
check(/<span class="md-c-green">ok<\/span>/.test(b3.innerHTML) && /<span class="md-c-red">a \[b\] c<\/span>/.test(b3.innerHTML), "mixed: the closed colours after the unclosed run still render", b3.innerHTML.slice(-160));
const EQ = [
  [":red[x]", '<div class="md-p"><span class="md-c-red">x</span></div>'],
  [":red[a [b] c]", '<div class="md-p"><span class="md-c-red">a [b] c</span></div>'],
  [":red[ :green[ok]", '<div class="md-p">:red[ <span class="md-c-green">ok</span></div>'],
  [":red[x] [y]", '<div class="md-p"><span class="md-c-red">x</span> [y]</div>'],
  [":small[:red[deep]]", '<div class="md-p"><span class="md-small"><span class="md-c-red">deep</span></span></div>'],
  [":red[[1]", '<div class="md-p">:red[[1]</div>'],
  ["[t](https://example.org/) :blue[b]", '<div class="md-p"><a class="" href="https://example.org/">t</a> <span class="md-c-blue">b</span></div>'],
];
EQ.forEach(([inp, want]) => { const got = H(inp).replace(/ target="_blank"| rel="noopener noreferrer"/g, ""); check(got === want || got === want.replace('<a class="" ', "<a "), "same output as before: " + inp, got); });
const L = n => H(n + ". a\n");
check(L("999999").indexOf('start="999999"') >= 0, "list start 999999 kept");
check(L("1000000").indexOf('start="999999"') >= 0, "list start 1000000 shown as 999999");
check(L("99999999999999999999").indexOf('start="999999"') >= 0, "20-digit list start shown as 999999", L("99999999999999999999"));
check(H("1. a\n2. b").indexOf("start=") < 0, "a list from 1 still has no start attribute (control)");
process.stdout.write(JSON.stringify({ node: process.version, res: R, t: [t1, t2, t3] }));
"""

drv = tmp / "driver.js"
drv.write_text(DRIVER, encoding="utf-8")
p = subprocess.run(["node", str(drv), str(HERE / "testlib" / "domstub.js"), str(HERE / "ui" / "common.js")],
                   capture_output=True, text=True, encoding="utf-8", timeout=300)
fails = []
if p.returncode != 0 or not p.stdout.strip():
    fails.append("node run"); print("FAIL node run", p.stderr[-800:])
else:
    out = json.loads(p.stdout)
    for ok, what, extra in out["res"]:
        if not ok:
            fails.append(what); print("FAIL " + what + ("  " + extra if extra else ""))
    print("node %s; render times 100 KB %.3f s, 250 KB %.3f s, mixed %.3f s" % (out["node"], *out["t"]))
    print("%d checks, %d failed" % (len(out["res"]), len(fails)))
sys.exit(1 if fails else 0)
