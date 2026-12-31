"""Subagents panel: the bridge describes every subagent in plain facts (prompt, model, times, last step as a sentence, result head, API error).

Run: python bridge/test_subagent_summary.py <empty temp dir>   (SYNTHETIC transcripts; writes only into the temp dir)

Method: equivalence classes of a subagent transcript: still running (last record is a tool call) / finished (last record is text) /
failed (API error record); one positive check per class plus the plain-words sentence of the common tools. No numeric threshold.
"""
import json
import os
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if len(sys.argv) < 2:
    sys.exit("usage: test_subagent_summary.py <temp dir>")
SCRATCH = Path(sys.argv[1])
shutil.rmtree(SCRATCH, ignore_errors=True)
SCRATCH.mkdir(parents=True)
os.environ.update(TEMP=str(SCRATCH), TMP=str(SCRATCH), BRIDGE_DIR=str(SCRATCH / "bridge"), BRIDGE_USER_HOME=str(SCRATCH / "home"),
                  CLAUDE_APP_DATA=str(SCRATCH / "app"), IFACE_META_FILE=str(SCRATCH / "claude_meta.json"), BRIDGE_PORT="8899",
                  BRIDGE_STUB_WINDOWS="1", IFACE_URL="http://127.0.0.1:9")
sys.path.insert(0, str(HERE))
import bridge_service as B  # noqa: E402


def w(path, recs):
    path.write_text("\n".join(json.dumps(r) for r in recs) + "\n", encoding="utf-8")


def user(ts, content):
    return {"type": "user", "isSidechain": True, "timestamp": ts, "message": {"role": "user", "content": content}}


def asst(ts, blocks, **kw):
    r = {"type": "assistant", "isSidechain": True, "timestamp": ts, "message": {"role": "assistant", "model": "claude-sonnet-5-5", "content": blocks}}
    r.update(kw)
    return r


tmp = SCRATCH / "t"
tmp.mkdir()
running = tmp / "agent-run.jsonl"
w(running, [user("2026-10-28T10:00:00.000Z", "Check the tests\nsecond line of the prompt"),
            asst("2026-10-28T10:01:00.000Z", [{"type": "tool_use", "name": "Read", "input": {"file_path": "/proj/src/main.py"}}])])
r = B.subagent_summary(running)
assert r["prompt"].startswith("Check the tests"), r
assert r["model"] == "claude-sonnet-5-5", r
assert r["last_step"] == "reads file main.py", r
assert r["result"] == "" and r["error"] == "", r
assert r["last_ts"] - r["started"] == 60, r

done = tmp / "agent-done.jsonl"
w(done, [user("2026-10-28T10:00:00.000Z", [{"type": "text", "text": "Summarise"}]),
         asst("2026-10-28T10:00:10.000Z", [{"type": "tool_use", "name": "Bash", "input": {"command": "pytest -q"}}]),
         user("2026-10-28T10:00:20.000Z", [{"type": "tool_result", "content": "ok"}]),
         asst("2026-10-28T10:05:00.000Z", [{"type": "text", "text": "All good.\nSecond line.\nThird."}])])
d = B.subagent_summary(done)
assert d["result"].startswith("All good."), d
assert d["last_step"] == "" and d["prompt"] == "Summarise", d

bad = tmp / "agent-bad.jsonl"
w(bad, [user("2026-10-28T10:00:00.000Z", "x"), asst("2026-10-28T10:00:05.000Z", [{"type": "text", "text": "API Error: 529 overloaded"}], isApiErrorMessage=True)])
e = B.subagent_summary(bad)
assert "529" in e["error"], e
assert B._step_sentence("Grep", {"pattern": "foo"}) == 'searches the code for "foo"'
assert B._step_sentence("Bash", {"command": "ls"}) == "runs a command: ls"
print("OK test_subagent_summary")
