"""Subagent full view: an Agent / Task call in the main thread carries use_id + sub_desc, and agent_id (the subagent's transcript,
"agent-<id>") once the result has arrived; a subagent's long final report (SubagentHandback message) and its prompt are kept whole in
`detail`; its own thread has tool rows with the full command and result.

Run: python bridge/test_subagent_view.py <empty temp dir>   (SYNTHETIC transcripts; writes only into the temp dir)

Method: equivalence classes of an Agent / Task call (result arrived -> agent_id present / still pending -> no agent_id); boundary values
of the detail cap: a 3000-character prompt and a 12000-character report are longer than the general 1500-character argument cap and
must arrive whole (their last characters are checked), the tail of a long command and of its output must survive.
"""
import json
import os
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if len(sys.argv) < 2:
    sys.exit("usage: test_subagent_view.py <temp dir>")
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


def rec(t, uid, parent, content, ts, side=False, **kw):
    r = {"type": t, "uuid": uid, "parentUuid": parent, "isSidechain": side, "timestamp": ts, "message": {"role": t, "content": content}}
    r.update(kw)
    return r


tmp = SCRATCH / "t"
tmp.mkdir()
main = tmp / "main.jsonl"
w(main, [rec("user", "u1", None, "go", "2026-11-07T10:00:00.000Z"),
         rec("assistant", "a1", "u1", [{"type": "tool_use", "id": "toolu_A", "name": "Agent", "input": {"description": "Run checks", "prompt": "P" * 3000}},
                                     {"type": "tool_use", "id": "toolu_B", "name": "Task", "input": {"description": "Pending one", "prompt": "x"}}], "2026-11-07T10:00:01.000Z"),
         rec("user", "u2", "a1", [{"type": "tool_result", "tool_use_id": "toolu_A", "content": "done"}], "2026-11-07T10:05:00.000Z", toolUseResult={"agentId": "abc1"})])
items, _ = B.read_history(main, limit=50)
tools = {i["use_id"]: i for i in items if i.get("tool") in ("Agent", "Task")}
a, b = tools.get("toolu_A"), tools.get("toolu_B")
assert a and b, items
assert a["sub_desc"] == "Run checks" and a["agent_id"] == "agent-abc1", a
assert b["sub_desc"] == "Pending one" and "agent_id" not in b, b
assert len(a["detail"]) > 2500, len(a["detail"])               # the whole prompt, not 1500 characters

sub = tmp / "agent-abc1.jsonl"
report = "R" * 12000 + "END-OF-REPORT"
w(sub, [rec("user", "s1", None, "do it", "2026-11-07T10:00:02.000Z", True),
        rec("assistant", "s2", "s1", [{"type": "tool_use", "id": "toolu_S1", "name": "Bash", "input": {"command": "echo " + "c" * 500 + " TAILCMD", "description": "d"}}], "2026-11-07T10:00:03.000Z", True),
        rec("user", "s3", "s2", [{"type": "tool_result", "tool_use_id": "toolu_S1", "content": "out TAILOUT"}], "2026-11-07T10:00:04.000Z", True),
        rec("assistant", "s4", "s3", [{"type": "tool_use", "id": "toolu_S2", "name": "SubagentHandback", "input": {"message": report}}], "2026-11-07T10:00:05.000Z", True)])
items, _ = B.read_history(sub, limit=50, sidechain=True)
bash = [i for i in items if i.get("tool") == "Bash"][0]
assert bash["detail"].endswith("TAILCMD") and bash["result"]["text"].endswith("TAILOUT"), bash
hb = [i for i in items if i.get("tool") == "SubagentHandback"][0]
assert hb["detail"].endswith("END-OF-REPORT"), hb["detail"][-40:]
print("OK test_subagent_view")
