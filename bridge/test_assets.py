"""What belongs to a conversation (bridge/assets.py): the lists of the side panel's Images / Files / Links / Terminal tabs.

Run: python bridge/test_assets.py <empty temp dir>   (SYNTHETIC transcript; writes only into the temp dir)

Method: equivalence classes of where a path appears, each with its expected list and source:
  positive: the user's text, the user's attachments, the assistant's text, a Read / screenshot tool INPUT, a pasted-image note;
  negative controls: a path inside a TOOL RESULT (grep output), text of another session, a system reminder, a subagent's text, a written file
  nobody mentioned - none of them may be listed. Commands: one Bash call with its output. The header the page adds to a message is skipped.
No numeric threshold.
"""
import json
import os
import shutil
import sys

if len(sys.argv) < 2:
    sys.exit("usage: test_assets.py <temp dir>")
d = sys.argv[1]
shutil.rmtree(d, ignore_errors=True)
os.makedirs(d)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import assets  # noqa: E402

assets.HEADERS = ("The user writes to you from their web interface (PilothouseAI):",)
p = os.path.join(d, "s.jsonl")
T = "2026-10-19T10:00:0%dZ"
recs = [
    {"type": "user", "timestamp": T % 1, "message": {"content": "D:\\before_header\\x.png The user writes to you from their web interface (PilothouseAI):\nlook at D:\\proj\\shot_user.png and https://example.com/a. Attachments (files on this computer, read them at these paths):\nD:\\up\\2026\\att.png\nD:\\up\\2026\\notes.txt"}},
    {"type": "assistant", "timestamp": T % 2, "message": {"content": [
        {"type": "text", "text": "I made `D:\\proj\\out\\result.png` and wrote D:\\proj\\report.md, see [log](file:///D:/proj/run%20log.txt). Docs: https://docs.example.org/x."},
        {"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": "D:\\proj\\read_me.png"}},
        {"type": "tool_use", "id": "t2", "name": "Write", "input": {"file_path": "D:\\proj\\never_mentioned.md", "content": "x"}},
        {"type": "tool_use", "id": "t3", "name": "Bash", "input": {"command": "grep -r png D:\\other", "description": "find pictures"}},
        {"type": "tool_use", "id": "t4", "name": "mcp__x__take_screenshot", "input": {"filename": "D:\\proj\\shots\\s1.png"}}]}},
    {"type": "user", "timestamp": T % 3, "message": {"content": [{"type": "tool_result", "tool_use_id": "t3", "content": "D:\\other\\Some Folder\\photo_leak.png\nD:\\other\\leaked_file.txt\nhttps://leak.example/z"}]}},
    {"type": "user", "timestamp": T % 4, "isMeta": True, "message": {"content": "[Image: source: C:\\Temp\\app\\p\\abc\\images\\1.png]"}},
    {"type": "user", "timestamp": T % 5, "origin": {"kind": "peer"}, "message": {"content": "from another session: D:\\peer\\peer_pic.png https://peer.example"}},
    {"type": "user", "timestamp": T % 6, "message": {"content": "<system-reminder>D:\\sys\\rem.png</system-reminder>"}},
    {"type": "assistant", "isSidechain": True, "timestamp": T % 7, "message": {"content": [{"type": "text", "text": "D:\\sub\\sub_pic.png"}]}},
]
with open(p, "w", encoding="utf-8") as f:
    for r in recs:
        f.write(json.dumps(r, ensure_ascii=False) + "\n")
r = assets.collect(p)
imgs = {x["path"]: x["src"] for x in r["images"]}
files = {x["path"]: x for x in r["files"]}
links = {x["url"] for x in r["links"]}
print(imgs, list(files), links)
assert imgs["D:\\proj\\shot_user.png"] == "user" and imgs["D:\\up\\2026\\att.png"] == "attachment" and imgs["D:\\proj\\out\\result.png"] == "assistant"
assert imgs["D:\\proj\\read_me.png"] == "read" and imgs["D:\\proj\\shots\\s1.png"] == "screenshot" and imgs["C:\\Temp\\app\\p\\abc\\images\\1.png"] == "attachment"
for bad in ("photo_leak", "peer_pic", "rem.png", "sub_pic", "before_header"):
    assert not any(bad in k for k in imgs), bad
assert set(files) == {"D:\\up\\2026\\notes.txt", "D:\\proj\\report.md", "file:///D:/proj/run%20log.txt"}, set(files)
assert files["D:\\up\\2026\\notes.txt"]["src"] == "attachment"
assert not any("never_mentioned" in k or "leaked_file" in k for k in files), "a written file nobody mentioned / a path inside tool output must not be listed"
assert links == {"https://example.com/a", "https://docs.example.org/x"}, links
c = r["commands"]
assert len(c) == 1 and c[0]["tool"] == "Bash" and "photo_leak" in c[0]["out"] and c[0]["description"] == "find pictures"
print("synthetic ok")
print("OK test_assets")
