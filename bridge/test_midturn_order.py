"""Order and "final" flag of the thread items of ONE assistant transcript record: the text of the record comes BEFORE its tool_use rows
(the model wrote the text, then called the tool); thinking stays first; text written before a tool call is marked final=False, so the
pages show it as a message but never read it aloud or alert about it.

Run: python bridge/test_midturn_order.py <empty temp dir>   (SYNTHETIC transcript; every bridge folder is inside the temp dir)

Method: equivalence classes of assistant records by stop_reason (tool_use = mid-turn, end_turn = final, None = still streaming,
an API error record, a "<synthetic>" placeholder, a subagent (sidechain) record), each with its expected "final" value; plus the order
check of one record with thinking + text + two tool calls. Basis: the Anthropic Messages API stop_reason values (tool_use / end_turn)
and the transcript layout of Claude Code (one JSON record per line).
"""
import json
import os
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if len(sys.argv) < 2:
    sys.exit("usage: test_midturn_order.py <temp dir>")
TMP = Path(sys.argv[1])
shutil.rmtree(TMP, ignore_errors=True)
TMP.mkdir(parents=True)
os.environ["BRIDGE_DIR"] = str(TMP / "bridge")
os.environ["IFACE_META_FILE"] = str(TMP / "iface_meta.json")
os.environ["BRIDGE_STUB_WINDOWS"] = "1"
sys.path.insert(0, str(HERE))

import bridge_service as B  # noqa: E402

fails = []


def check(name, ok, extra=""):
    print(("ok   " if ok else "FAIL ") + name + (" " + str(extra)[:300] if extra and not ok else ""))
    if not ok:
        fails.append(name)


def rec(t, content, uid, parent, top=None, **msg_extra):
    o = {"type": t, "uuid": uid, "parentUuid": parent, "isSidechain": False, "timestamp": "2026-01-01T10:00:%02d.000Z" % len(uid),
         "message": {"role": t, "content": content, **msg_extra}}
    o.update(top or {})
    return json.dumps(o)


LONG = "Looking at the logs first. " * 10
lines = [
    rec("user", "why?", "u0", None),
    rec("assistant", [{"type": "thinking", "thinking": "hmm", "signature": "s"}, {"type": "text", "text": LONG}, {"type": "tool_use", "id": "toolu_A", "name": "Bash", "input": {"command": "ls"}},
                      {"type": "tool_use", "id": "toolu_B", "name": "Bash", "input": {"command": "pwd"}}], "a1", "u0", stop_reason="tool_use"),
    rec("user", [{"type": "tool_result", "tool_use_id": "toolu_A", "content": "x"}, {"type": "tool_result", "tool_use_id": "toolu_B", "content": "y"}], "u1", "a1"),
    rec("assistant", [{"type": "text", "text": "Final answer."}], "a2", "u1", stop_reason="end_turn"),
]
tp = TMP / "t.jsonl"
tp.write_text("\n".join(lines) + "\n", encoding="utf-8")
items, _st = B.read_history(tp, limit=100)
roles = [i["id"] for i in items]
check("thinking, then text, then both tool rows, then the next record", roles == ["u0", "a1-t0", "a1", "a1-t2", "a1-t3", "a2"], roles)
txt = [i for i in items if i["id"] == "a1"][0]
check("the mid-turn text is not final", txt.get("final") is False, txt)
check("the real final stays final", [i for i in items if i["id"] == "a2"][0].get("final") is True)
check("the final record stays last", items[-1]["id"] == "a2", roles)

# equivalence classes of B._is_spoken_final (one record each)
def rec_o(stop, text="t", top=None, model=None):
    m = {"role": "assistant", "content": [{"type": "text", "text": text}], "stop_reason": stop}
    if model:
        m["model"] = model
    o = {"type": "assistant", "uuid": "x", "isSidechain": False, "message": m}
    o.update(top or {})
    return o


check("end_turn with text -> final", B._is_spoken_final(rec_o("end_turn")) is True)
check("tool_use -> not final (mid-turn)", B._is_spoken_final(rec_o("tool_use")) is False)
check("stop_reason None (streaming) -> not final", B._is_spoken_final(rec_o(None)) is False)
check("API error record -> not final (not read aloud)", B._is_spoken_final(rec_o("stop_sequence", top={"isApiErrorMessage": True})) is False)
check("synthetic placeholder -> not final", B._is_spoken_final(rec_o("end_turn", model="<synthetic>")) is False)
check("subagent (sidechain) record -> not final", B._is_spoken_final(rec_o("end_turn", top={"isSidechain": True})) is False)
check("end_turn with only whitespace text -> not final", B._is_spoken_final(rec_o("end_turn", text="   ")) is False)
print("FAILED: %s" % fails if fails else "OK")
sys.exit(1 if fails else 0)
