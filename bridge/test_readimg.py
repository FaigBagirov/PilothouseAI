"""Read-tool images (bridge/readimg.py + the thread items of bridge_service.py): the path comes from the tool_use input, the image note is
folded into the Read row, the transcript copy is found on demand and never put into the thread.

Run: python bridge/test_readimg.py <empty temp dir>   (SYNTHETIC transcripts; writes only into the temp dir)

Method: equivalence classes of a Read call (image file / code file / other tool / no path) and of a stored copy (raster type / SVG /
over the size cap / unknown id / malformed id / missing transcript), each with its expected answer code; boundary value of the size cap
(MAX_B64_BYTES + 1 is refused with 413, never cut); the concurrency cap of 2 scans (a 3rd caller gets 429). No other numeric threshold.
"""
import base64
import json
import os
import shutil
import sys
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
if len(sys.argv) < 2:
    sys.exit("usage: test_readimg.py <temp dir>")
TMP = Path(sys.argv[1])
shutil.rmtree(TMP, ignore_errors=True)
TMP.mkdir(parents=True)
os.environ.update(TEMP=str(TMP), TMP=str(TMP), BRIDGE_DIR=str(TMP / "bridge"), BRIDGE_USER_HOME=str(TMP / "home"), CLAUDE_APP_DATA=str(TMP / "app"),
                  IFACE_META_FILE=str(TMP / "iface_meta.json"), BRIDGE_STUB_WINDOWS="1", BRIDGE_PORT="8899", IFACE_URL="http://127.0.0.1:9")
sys.path.insert(0, HERE)

import readimg  # noqa: E402
import bridge_service as B  # noqa: E402

fails = []


def check(name, ok, extra=""):
    print(("ok   " if ok else "FAIL ") + name + (" " + str(extra)[:300] if extra and not ok else ""))
    if not ok:
        fails.append(name)


PNG = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"0" * 64).decode()
UID = "toolu_01ABCDEFghijklmnop"
UID2 = "toolu_01ZZZZZZZZZZ"
NOTE = "[Image: original 1440x7000, displayed at 411x2000. Multiply coordinates by 3.50 to map to original image.]"

# 1. pure helpers
check("path from Read input", readimg.read_image_path({"name": "Read", "input": {"file_path": "D:\\tmp\\shot.PNG"}}) == "D:\\tmp\\shot.PNG")
check("not an image file", readimg.read_image_path({"name": "Read", "input": {"file_path": "D:\\tmp\\notes.txt"}}) is None)
check("not the Read tool", readimg.read_image_path({"name": "Write", "input": {"file_path": "D:\\tmp\\shot.png"}}) is None)
check("no file_path", readimg.read_image_path({"name": "Read", "input": {}}) is None)
ri = readimg.result_image([{"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": PNG}}, {"type": "text", "text": "x"}])
check("result image", ri == {"media_type": "image/png", "b64_bytes": len(PNG)}, ri)
check("no image in result", readimg.result_image("text") is None and readimg.result_image([{"type": "text", "text": "x"}]) is None)


# 2. a synthetic transcript
def rec(t, content, uid, parent, **kw):
    return json.dumps({"type": t, "uuid": uid, "parentUuid": parent, "isSidechain": False, "timestamp": "2026-10-24T10:00:%02d.000Z" % len(uid), "message": {"role": t, "content": content}, **kw})


def asst(tid, name, inp, uid, parent):
    return rec("assistant", [{"type": "tool_use", "id": tid, "name": name, "input": inp}], uid, parent)


def result(tid, content, uid, parent):
    return rec("user", [{"type": "tool_result", "tool_use_id": tid, "content": content}], uid, parent)


lines = [
    rec("user", "show me the screenshot", "u0", None),
    asst(UID, "Read", {"file_path": "D:\\tmp\\readimg\\shot.png"}, "a1", "u0"),
    result(UID, [{"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": PNG}}], "u1", "a1"),
    rec("user", NOTE, "u2", "u1", isMeta=True),
    rec("user", "[Image: source: D:\\tmp\\other.png]", "u3", "u2", isMeta=True),          # no Read before it: a standalone note
    asst(UID2, "Read", {"file_path": "D:\\x\\code.py"}, "a2", "u3"),
    result(UID2, "print(1)", "u4", "a2"),
    rec("assistant", [{"type": "text", "text": "done"}], "a3", "u4"),
]
tp = TMP / "t.jsonl"
tp.write_text("\n".join(lines) + "\n", encoding="utf-8")

items, st = B.read_history(tp, limit=100)
reads = [i for i in items if i.get("tool") == "Read"]
img = reads[0]
check("Read image row has read_image", img.get("read_image") == "D:\\tmp\\readimg\\shot.png", img)
check("Read image row keeps the tool use id", img.get("use_id") == UID, img)
check("Read image row says the transcript has a copy", (img.get("result_image") or {}).get("media_type") == "image/png", img)
check("no base64 inside the thread item", PNG not in json.dumps(items))
check("the note is folded into the Read row", img.get("image_note") == NOTE, img)
check("the folded note is not a separate system block", not any(i.get("sys_kind") == "image_note" and i.get("text") == NOTE for i in items))
check("a note with no Read before it stays a system block", any(i.get("sys_kind") == "image_note" and "other.png" in i.get("text", "") for i in items), [i.get("sys_kind") for i in items])
check("a Read of a code file has no read_image", "read_image" not in reads[1], reads[1])

# 4. the fallback copy
code, obj = readimg.find_result_image(str(tp), UID)
check("fallback copy found", code == 200 and obj["media_type"] == "image/png" and obj["data"] == PNG, (code, obj))
check("unknown tool use id: 404 with a reason", readimg.find_result_image(str(tp), "toolu_01NOSUCHID99")[0] == 404)
check("bad tool use id: 400", readimg.find_result_image(str(tp), "../etc")[0] == 400)
check("missing transcript: reason", readimg.find_result_image(str(TMP / "missing.jsonl"), UID)[0] == 500)
big = TMP / "big.jsonl"
big.write_text(result(UID, [{"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "A" * (readimg.MAX_B64_BYTES + 1)}}], "b1", None) + "\n", encoding="utf-8")
check("too large: 413, never cut", readimg.find_result_image(str(big), UID)[0] == 413)
svg = TMP / "svg.jsonl"
svg.write_text(result(UID, [{"type": "image", "source": {"type": "base64", "media_type": "image/svg+xml", "data": PNG}}], "b2", None) + "\n", encoding="utf-8")
check("svg copy refused: 415", readimg.find_result_image(str(svg), UID)[0] == 415)

# 4b. at most two scans at once: the third caller is told to retry (429), nothing is dropped silently
held = [readimg._SCANS.acquire(blocking=False) for _ in range(2)]
check("two scans can run at once", all(held))
check("the third concurrent scan answers 429 with a reason", readimg.find_result_image(str(tp), UID)[0] == 429)
for _ in range(2):
    readimg._SCANS.release()
check("after the scans end a lookup works again", readimg.find_result_image(str(tp), UID)[0] == 200)

# 5. the HTTP route of the bridge
with open(os.path.join(HERE, "bridge_service.py"), encoding="utf-8") as fh:
    check("bridge has the /tool_image route", "/tool_image/" in fh.read())

print("FAILED: %s" % fails if fails else "OK")
sys.exit(1 if fails else 0)
