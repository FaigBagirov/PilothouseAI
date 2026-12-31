"""The chosen model sticks across app <-> console switches, and the page can show which model really answered.

Run: python bridge/test_model_sticky.py <empty temp dir>   (SYNTHETIC profile and transcripts; writes only into the temp dir)

Cause covered: session_overrides.json used to be keyed by the id the session had when the model was chosen (cli_<uuid>); once the
desktop app had a card local_<uuid> for the same transcript, the exact-id lookup missed it, the app card's own model showed and the console
restarted on it. Method: equivalence classes of the id form the choice was stored under (cli_<uuid>, local_<uuid>, bare uuid) x the id it is
looked up by, each a positive control; the console argv carries exactly ONE --model / --effort (the chosen one; negative control: the saved
app command line's flag is dropped) and an untouched saved line when nothing was chosen; model_check() equivalence classes: same model with
a date suffix / [1m] mark, a short alias, a different model, an unknown side.
"""
import json
import os
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if len(sys.argv) < 2:
    sys.exit("usage: test_model_sticky.py <temp dir>")
SCRATCH = Path(sys.argv[1])
shutil.rmtree(SCRATCH, ignore_errors=True)
SCRATCH.mkdir(parents=True)
HOME, APP, BR = SCRATCH / "home", SCRATCH / "app", SCRATCH / "bridge"
os.environ.update(TEMP=str(SCRATCH), TMP=str(SCRATCH), BRIDGE_DIR=str(BR), BRIDGE_USER_HOME=str(HOME), CLAUDE_APP_DATA=str(APP),
                  IFACE_META_FILE=str(SCRATCH / "claude_meta.json"), BRIDGE_PORT="8899", BRIDGE_STUB_WINDOWS="1", IFACE_URL="http://127.0.0.1:9")
sys.path.insert(0, str(HERE))
import bridge_service as B  # noqa: E402

FAILS = []


def check(cond, what):
    print(("ok:   " if cond else "FAIL: ") + what)
    if not cond:
        FAILS.append(what)


def guard(what, fn):
    """Run fn() -> bool; an exception is a FAIL (old code lacks the new functions), not a crash of the whole test."""
    try:
        check(bool(fn()), what)
    except Exception as e:
        check(False, "%s (%s: %s)" % (what, type(e).__name__, e))


SONNET, OPUS, HAIKU = "claude-sonnet-5-5", "claude-opus-5-5", "claude-haiku-5-5"
U = "1b2c3d4e-0000-4000-8000-00000000abcd"
U2 = "2b2c3d4e-0000-4000-8000-00000000abcd"
(APP / "claude-code-sessions" / "acc" / "org").mkdir(parents=True)
proj = HOME / ".claude" / "projects" / "slug"
proj.mkdir(parents=True)


def hist(uid, model_used):
    lines = [{"type": "user", "uuid": "u1", "timestamp": "2026-10-23T10:00:01Z", "cwd": str(SCRATCH), "message": {"role": "user", "content": "hi"}},
             {"type": "assistant", "uuid": "a1", "timestamp": "2026-10-23T10:00:02Z", "cwd": str(SCRATCH),
              "message": {"role": "assistant", "model": model_used, "content": [{"type": "text", "text": "hello"}],
                          "usage": {"input_tokens": 10, "cache_read_input_tokens": 100, "cache_creation_input_tokens": 0, "output_tokens": 5}}}]
    (proj / (uid + ".jsonl")).write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")


def card(uid, model):
    (APP / "claude-code-sessions" / "acc" / "org" / ("local_" + uid + ".json")).write_text(
        json.dumps({"sessionId": "local_" + uid, "cliSessionId": uid, "title": "T " + uid[:4], "cwd": str(SCRATCH), "model": model,
                    "lastActivityAt": 1790000000000}), encoding="utf-8")


def reload():
    B._all_cache.update(t=0.0, value={})
    B._cli_cache.clear()
    B._app_cache.clear()


def write_ov(d):
    B.write_json(B.OVERRIDES_FILE, d)
    reload()


(APP / "claude-code-sessions").mkdir(exist_ok=True)
hist(U, SONNET)
reload()
LID_CLI, LID_APP = "cli_" + U, "local_" + U

# --- 1. the reported shape: model chosen as cli_<uuid>, then the app gets a card whose own model is Opus
write_ov({LID_CLI: {"model": SONNET, "effort": "high"}})
check(B.all_sessions().get(LID_CLI, {}).get("model") == SONNET, "before the card: cli_ session shows the chosen model")
card(U, OPUS)
reload()
s = B.all_sessions().get(LID_APP) or {}
check(s.get("model") == SONNET, "after the app card appears (card says %s): the chosen model still wins, got %s" % (OPUS, s.get("model")))
check(s.get("effort") == "high", "effort follows too")
check(B.session_overrides(LID_APP).get("model") == SONNET, "session_overrides(local_<uuid>) finds the record kept as cli_<uuid>")
check(B.CONSOLE.overrides(LID_APP).get("model") == SONNET, "the console start sees it (CONSOLE.overrides)")

# --- 2. the other direction: chosen on the card, the session shows as cli_ (card removed / not listed)
write_ov({LID_APP: {"model": HAIKU}})
for p in (APP / "claude-code-sessions").rglob("local_*.json"):
    p.unlink()
reload()
check((B.all_sessions().get(LID_CLI) or {}).get("model") == HAIKU, "choice kept as local_<uuid> is found for cli_<uuid>")

# --- 3. a new choice is written under the transcript uuid and the old forms are dropped
card(U, OPUS)
write_ov({LID_CLI: {"model": SONNET, "perm": "auto"}, LID_APP: {"effort": "low"}})
B._store_override(LID_APP, HAIKU, None)
d = B.read_json(B.OVERRIDES_FILE, {})
check(list(d) == [U], "one record, under the bare transcript uuid; keys: %s" % list(d))
check(d.get(U, {}).get("model") == HAIKU and d.get(U, {}).get("perm") == "auto" and d.get(U, {}).get("effort") == "low",
      "new model wins, perm / effort of the old forms are merged in: %s" % d.get(U))
check(B.all_sessions()[LID_APP]["model"] == HAIKU and B.all_sessions()[LID_APP]["perm"] == "auto", "listing shows model and perm")

# --- 4. console command line: the app's saved line carries ITS model; the chosen one must be the only --model
C = B.CONSOLE
saved = "C:/x/claude.exe --output-format stream-json --verbose --input-format stream-json --include-partial-messages --permission-prompt-tool stdio --resume %s --model %s --effort low" % (U, OPUS)
(C.state_dir / (U + ".cmdline.json")).write_text(json.dumps({"cmdline": saved}), encoding="utf-8")
argv = C._argv_base(U, HAIKU, "high")
ms = [argv[i + 1] for i, a in enumerate(argv) if a == "--model"]
es = [argv[i + 1] for i, a in enumerate(argv) if a == "--effort"]
check(ms == [HAIKU], "exactly one --model, the chosen one: %s" % ms)
check(es == ["high"], "exactly one --effort: %s" % es)
argv = C._argv_base(U, None, None)
check([argv[i + 1] for i, a in enumerate(argv) if a == "--model"] == [OPUS], "no choice: the saved line is replayed untouched")

# --- 5. chosen vs running model is visible
guard("model_check: same model with date suffix / [1m] matches", lambda: B.model_check(SONNET, SONNET + "-20261001[1m]")["match"] is True)
guard("model_check: short alias of the running family matches", lambda: B.model_check("opus", OPUS + "-20261001")["match"] is True)
guard("model_check: alias of another family is a mismatch (the default model list uses aliases)", lambda: B.model_check("opus", SONNET)["match"] is False)
guard("model_check: an unknown alias is no false alarm (None)", lambda: B.model_check("best", SONNET)["match"] is None)
guard("model_check: different model is a mismatch", lambda: B.model_check(SONNET, OPUS)["match"] is False)
guard("model_check: unknown side is None, not a warning", lambda: B.model_check(SONNET, None)["match"] is None and B.model_check(None, OPUS)["match"] is None)
hist(U2, OPUS + "-20261001")          # the app answered with Opus although Sonnet was chosen
card(U2, OPUS)
write_ov({"local_" + U2: {"model": SONNET}})
code, t = B.thread("local_" + U2)
mc = t.get("model_check") if code == 200 else None
guard("thread() carries model_check with match False for chosen Sonnet / answered by Opus: %s" % mc,
      lambda: mc and mc["chosen"] == SONNET and mc["running"].startswith(OPUS) and mc["match"] is False)
hist(U2, SONNET)
reload()
code, t = B.thread("local_" + U2)
guard("after an answer by the chosen model the mark is gone (match True)", lambda: t["model_check"]["match"] is True)

import console_path as CP  # noqa: E402
# _drop_value_flags: both forms of a value flag go, other flags stay (the "--model=value" form is refused by replay_argv_ok today; dropped anyway)
check(CP._drop_value_flags(["x", "--model", "a", "--verbose", "--effort", "low"], ("--model", "--effort")) == ["x", "--verbose"], "drop: --model a / --effort low")
check(CP._drop_value_flags(["x", "--model=a", "--effort=low", "--verbose"], ("--model", "--effort")) == ["x", "--verbose"], "drop: --model=a / --effort=low")
check(CP._drop_value_flags(["x", "--modelx=a", "--resume", "id"], ("--model",)) == ["x", "--modelx=a", "--resume", "id"], "drop: a longer flag name is not touched (negative control)")
print("%d failure(s)" % len(FAILS))
sys.exit(1 if FAILS else 0)
