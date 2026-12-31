"""Images that a session READ with the Read tool (screenshots, PNG/JPG), for the Claude page.

Three small helpers used by bridge_service.py (standard library only):
  read_image_path(block)   the file_path of a Read tool_use block when it names an image file, else None
  result_image(content)    {"media_type", "b64_bytes"} of the first image block inside a tool_result content, else None
  find_result_image(path, use_id)   the base64 image of one tool_result, looked up in the transcript file (the fallback copy shown when the
                                    file itself is gone or outside the allowed folders): (http code, JSON object)
The base64 itself is never put into the thread items (a screenshot is 100 KB - several MB): only the fallback endpoint returns it, on demand.
"""
import json
import re
import threading

IMAGE_EXT = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg")
MEDIA_TYPES = ("image/png", "image/jpeg", "image/gif", "image/webp")      # no SVG: the copy from the transcript is a raster image the tool produced
MAX_B64_BYTES = 8 * 1024 * 1024                                            # bigger copies are refused with a reason (413), never cut
USE_ID_RE = re.compile(r"toolu_[A-Za-z0-9_-]{6,80}")
_SCANS = threading.BoundedSemaphore(2)      # at most two transcript scans at once (a scan reads a whole file, up to 100+ MB); the third caller gets 429 and retries


def read_image_path(block):
    """file_path of a Read tool_use block that names an image file."""
    if not isinstance(block, dict) or block.get("name") != "Read":
        return None
    inp = block.get("input") if isinstance(block.get("input"), dict) else {}
    p = inp.get("file_path")
    if isinstance(p, str) and p.strip().lower().endswith(IMAGE_EXT) and len(p) <= 600:
        return p.strip()
    return None


def result_image(content):
    """First image block of a tool_result content list: its media type and the size of the base64 text (the data itself stays in the transcript)."""
    if not isinstance(content, list):
        return None
    for x in content:
        if isinstance(x, dict) and x.get("type") == "image":
            src = x.get("source") if isinstance(x.get("source"), dict) else {}
            data = src.get("data")
            if src.get("type") == "base64" and isinstance(data, str) and data:
                return {"media_type": str(src.get("media_type") or ""), "b64_bytes": len(data)}
    return None


def find_result_image(path, use_id):
    """Look for the tool_result of `use_id` in the transcript `path`; (200, {"media_type", "data"}) or (code, {"error": reason})."""
    if not isinstance(use_id, str) or not USE_ID_RE.fullmatch(use_id):
        return 400, {"error": "bad tool use id"}
    if path is None:
        return 404, {"error": "transcript not found"}
    needle = use_id.encode("ascii")
    if not _SCANS.acquire(blocking=False):
        return 429, {"error": "busy: other pictures are being looked up, tap to retry"}
    try:
        with open(path, "rb") as f:
            for line in f:
                if needle not in line or b'"base64"' not in line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue           # a half-written last line of a live transcript: the next call sees it whole
                msg = rec.get("message") if isinstance(rec, dict) else None
                content = msg.get("content") if isinstance(msg, dict) else None
                if not isinstance(content, list):
                    continue
                for b in content:
                    if not (isinstance(b, dict) and b.get("type") == "tool_result" and b.get("tool_use_id") == use_id):
                        continue
                    inner = b.get("content")
                    for x in inner if isinstance(inner, list) else []:
                        src = x.get("source") if isinstance(x, dict) and x.get("type") == "image" else None
                        if not isinstance(src, dict) or src.get("type") != "base64" or not isinstance(src.get("data"), str):
                            continue
                        mt = str(src.get("media_type") or "")
                        if mt not in MEDIA_TYPES:
                            return 415, {"error": "not an image type the page can show (%s)" % mt[:40]}
                        if len(src["data"]) > MAX_B64_BYTES:
                            return 413, {"error": "the copy in the transcript is too large (%d MB)" % (len(src["data"]) // (1024 * 1024))}
                        return 200, {"media_type": mt, "data": src["data"]}
    except OSError as e:
        return 500, {"error": "cannot read the transcript: %s" % e.__class__.__name__}
    finally:
        _SCANS.release()
    return 404, {"error": "no image stored for this tool call"}
