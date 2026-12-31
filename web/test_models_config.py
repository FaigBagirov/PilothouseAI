"""The model list of the Claude page's session selector comes from config.toml ([claude] models -> CLAUDE_MODELS), not from the page.

Method: equivalence classes of the configured value, each with its expected list:
  * empty / not set / not a list / unparsable JSON -> the safe default (the CLI aliases opus, sonnet, haiku)  (negative controls)
  * "id" -> [id, id]; "id=Label" -> [id, Label]; a duplicate id is kept once; ids with spaces, quotes, slashes or HTML are dropped
    (negative controls), and a list in which every entry is dropped falls back to the default
  * label length boundary: 60 characters kept, 61 cut to 60
  * run.py writes the [claude] models list into CLAUDE_MODELS for the web service (end-to-end through the real launcher code)
  * one allow-list on both sides: the bridge's MODEL_PATTERN text equals the web's; equivalence classes on both: alias, full id,
    [1m] suffix (accepted); uppercase, "--model=x", "x;y", empty, ":" and other brackets (refused, and the web logs and skips them)
Basis: the contract of parse_models() in web/claude_bridge.py, MODEL_RE in bridge/bridge_service.py and the config table in README.md.

Usage:  python web/test_models_config.py <empty temp dir>     (needs requirements.txt)
"""
import json, os, shutil, subprocess, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
tmp = Path(sys.argv[1] if len(sys.argv) > 1 else HERE / "_tmp_models").resolve()
shutil.rmtree(tmp, ignore_errors=True); tmp.mkdir(parents=True)
os.environ.setdefault("WEB_SIMPLE_DATA_DIR", str(tmp / "data"))
os.environ["CLAUDE_BRIDGE_TOKEN_FILE"] = str(tmp / "token.key")
os.environ["IFACE_META_FILE"] = str(tmp / "meta.json")
sys.path.insert(0, str(HERE))
import claude_bridge as CB  # noqa: E402

fails, passed = [], 0


def check(cond, what, extra=""):
    global passed
    if cond:
        passed += 1
    else:
        fails.append(what); print("FAIL " + what + ("  " + str(extra)[:300] if extra != "" else ""))


DEF = [list(m) for m in CB.DEFAULT_MODELS]
check([m[0] for m in DEF] == ["opus", "sonnet", "haiku"], "the default is the three CLI aliases", DEF)
for raw in ("", "   ", "[]", "{}", "not json", '"opus"', "null"):
    check(CB.parse_models(raw) == DEF, "unusable value %r -> default" % raw, CB.parse_models(raw))
check(CB.parse_models(json.dumps(["claude-opus-5-5=Opus 5.5", "sonnet"])) == [["claude-opus-5-5", "Opus 5.5"], ["sonnet", "sonnet"]], "id=Label and bare id")
check(CB.parse_models(json.dumps(["opus", "opus=Again"])) == [["opus", "opus"]], "a duplicate id is kept once")
bad = ["a b", "x\"y", "../x", "<img src=x>", "=Label only", ""]
check(CB.parse_models(json.dumps(bad + ["haiku=H"])) == [["haiku", "H"]], "malformed ids are dropped", CB.parse_models(json.dumps(bad + ["haiku=H"])))
check(CB.parse_models(json.dumps(bad)) == DEF, "all entries malformed -> default")
check(CB.parse_models(json.dumps(["claude-sonnet-5-5[1m]=Sonnet 1M"])) == [["claude-sonnet-5-5[1m]", "Sonnet 1M"]], "the [1m] window suffix is allowed")
check(CB.parse_models(json.dumps(["opus=" + "L" * 60]))[0][1] == "L" * 60, "label of 60 characters kept")
check(CB.parse_models(json.dumps(["opus=" + "L" * 61]))[0][1] == "L" * 60, "label of 61 characters cut to 60")

# ONE allow-list on both sides: the web offers exactly the ids the bridge accepts (else the default selector got 400 "bad model id")
import re  # noqa: E402
bsrc = (HERE.parent / "bridge" / "bridge_service.py").read_text(encoding="utf-8")
bpat = re.search(r'^MODEL_PATTERN = r"(.*?)"', bsrc, re.M)
check(bpat and bpat.group(1) == CB.MODEL_PATTERN, "bridge and web use the same MODEL_PATTERN text", bpat and bpat.group(1))
BRE = re.compile(bpat.group(1)) if bpat else None
CLASSES = [("opus", True), ("sonnet", True), ("haiku", True), ("fable", True), ("claude-opus-5-5", True), ("claude-sonnet-5-5[1m]", True),
           ("opus[1m]", True), ("Opus", False), ("CLAUDE-OPUS-5-5", False), ("--model=x", False), ("x;y", False), ("", False),
           ("claude-opus:5", False), ("claude-opus-5-5[2m]", False), ("gpt-4", False), ("claude-ab", False)]
for mid, ok in CLASSES:
    b = bool(BRE and BRE.fullmatch(mid))
    w = CB.parse_models(json.dumps([mid + "=L"])) == [[mid, "L"]]
    check(b == ok and w == ok, "model id %r: bridge %s, web %s, expected %s" % (mid, b, w, ok))
for mid in CB.DEFAULT_MODELS:
    check(bool(BRE and BRE.fullmatch(mid[0])), "the default %r is accepted by the bridge" % mid[0])

# run.py: the [claude] models key reaches the web service's environment
root = HERE.parent
cfg = tmp / "config.toml"
cfg.write_text('[general]\ndata_dir = "%s"\n[claude]\nmodels = ["claude-opus-5-5=Opus 5.5", "sonnet"]\n' % str(tmp / "d").replace("\\", "/"), encoding="utf-8")
p = subprocess.run([sys.executable, str(root / "run.py"), "--config", str(cfg), "env", "web"], capture_output=True, text=True, encoding="utf-8", timeout=120)
line = [l for l in p.stdout.splitlines() if "CLAUDE_MODELS" in l]
check(p.returncode == 0 and line and json.loads(line[0].split("=", 1)[1].strip().strip("'\"") if "=" in line[0] else "[]") == ["claude-opus-5-5=Opus 5.5", "sonnet"],
      "run.py env web carries CLAUDE_MODELS from [claude] models", (p.returncode, line, p.stderr[-300:]))
print("%d passed, %d failed" % (passed, len(fails)))
sys.exit(1 if fails else 0)
