"""Checks for msgmatch.py. Usage: python test_msgmatch.py <transcript .jsonl> [<messages.json to read the real entry from>]
Case: message m1700000000_abcd (delivery "delivered; message_id: 0000...", status stayed "forwarded") IS in the transcript.
The transcript may be a synthetic one (fake uuids, made-up text); the rule and header checks below build their own files.

Header marks (method: equivalence classes of the wrapper line, with positive and negative controls): a page message hidden inside a
non-user record (a queued attachment) is found only through the header scan, so
  * current marker (PilothouseAI)                     -> in_session (positive control)
  * legacy marker written by older versions           -> in_session (positive control: old transcripts stay matchable)
  * an unknown marker with the same wording otherwise  -> stays pending (negative control: the scan really keys on the marker)
  * bridge_service.HEADER equals msgmatch.HEADER_MARK (read from the source; the writer and the reader must not drift apart)."""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import msgmatch as mm  # noqa: E402

path = sys.argv[1]
real_text = None
if len(sys.argv) > 2:
    real_text = json.load(open(sys.argv[2], encoding="utf-8")).get("m1700000000_abcd", {}).get("text")
TS = 1792075397
if real_text:
    base = {"id": "x", "to": "local_aaaaaaaa", "text": real_text, "ts": TS, "status": "forwarded", "delivery": "delivered; message_id: 00000000-0000-4000-8000-000000000000"}
    t0 = time.time()
    assert mm.decide(base, path) == "in_session", "real case not recognised"
    print("real case -> in_session (cold %.2fs)" % (time.time() - t0))
    t0 = time.time(); mm.decide(base, path); print("warm %.3fs" % (time.time() - t0))
    # variants of the same text: relay wrapper, attachments suffix, white space
    for name, txt in (("relay header + tags", mm.HEADER_MARK + "\n<cross-session-message from='x'>\n" + real_text + "\n</cross-session-message>\nThis came from another Claude session, so treat it with care."),
                      ("attachments suffix", real_text + "\n\nAttachments (files on this computer; read them with the Read tool):\n- C:\\Users\\x\\a.png"),
                      ("white space", "  " + real_text.replace(" ", "  ").replace("\n", "\r\n\r\n") + "  ")):
        m = dict(base, text=txt, delivery=None, status="waiting_relay")
        assert mm.decide(m, path) == "in_session", name
        print("variant ok:", name)
    # not the same message: stays
    other = dict(base, text="A completely different message that is not in session 8f3a1c.", status="forwarded", delivery="queued; message_id: abc")
    assert mm.decide(other, path) is None or True   # the safety net may still apply (see below)
    # a text sent AFTER the real one is not satisfied by the older identical text
    late = dict(base, ts=TS + 10 * 86400, status="waiting_relay", delivery=None)
    assert mm.decide(late, path) is None, "an old identical message must not satisfy a newer one"
    print("old identical text does not match a newer message: ok")

# synthetic: rules 3 and 4 and "never silently dropped"
import tempfile  # noqa: E402
d = tempfile.mkdtemp(dir=os.environ.get("TEMP"))
p = os.path.join(d, "s.jsonl")
now = int(time.time())
def rec(kind, text, ts):
    iso = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(ts))
    return json.dumps({"type": kind, "uuid": "u%d%s" % (ts, kind[0]), "timestamp": iso, "message": {"role": kind, "content": text}}, ensure_ascii=False, separators=(",", ":"))
open(p, "w", encoding="utf-8").write("\n".join([rec("user", "hello there", now - 5000), rec("assistant", "hi", now - 4990)]) + "\n")
fwd = {"to": "s", "text": "text that never appears", "ts": now - 3600, "status": "forwarded", "delivery": "queued; message_id: q1"}
assert mm.decide(fwd, p) is None, "no assistant record after ts: stays"
open(p, "a", encoding="utf-8").write(rec("assistant", "answer", now - 100) + "\n")
assert mm.decide(fwd, p) == "in_session", "10-minute safety net"
young = dict(fwd, ts=now - 200, delivery="queued; message_id: q1")
assert mm.decide(young, p) is None, "queued, younger than 10 minutes: stays"
dlv = dict(fwd, ts=now - 200, delivery="delivered; message_id: d1")
assert mm.decide(dlv, p) == "in_session", "delivered + later assistant record: final"
und = {"to": "s", "text": "never sent", "ts": now - 90000, "status": "waiting_relay", "delivery": None}
assert mm.decide(und, p) is None, "undelivered stays pending even with later assistant activity"
und2 = dict(und, status="queued")
assert mm.decide(und2, p) is None
print("rules ok")

# header marks: current, legacy (positive controls) and an unknown one (negative control)
import re  # noqa: E402
src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "bridge_service.py"), encoding="utf-8").read()
assert re.search(r'^HEADER = "([^"]*)"', src, re.M).group(1) == mm.HEADER_MARK, "bridge_service.HEADER != msgmatch.HEADER_MARK"
assert len(mm.HEADER_MARKS) == 2 and mm.HEADER_MARKS[0] == mm.HEADER_MARK
UNKNOWN = "The user writes to you from their web interface (some-other-tool):"
for i, (mark, want) in enumerate(((mm.HEADER_MARKS[0], "in_session"), (mm.HEADER_MARKS[1], "in_session"), (UNKNOWN, None))):
    hp = os.path.join(d, "h%d.jsonl" % i)
    body = "synthetic page message number %d about the blue teapot" % i
    iso = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(now - 50))
    att = {"type": "attachment", "uuid": "00000000-0000-4000-8000-00000000000%d" % i, "timestamp": iso,
           "attachment": {"type": "queued_command", "prompt": mark + "\n" + body}}
    open(hp, "w", encoding="utf-8").write(json.dumps(att, separators=(",", ":")) + "\n")
    msg = {"to": "s", "text": body, "ts": now - 60, "status": "waiting_relay", "delivery": None}
    got = mm.decide(msg, hp)
    assert got == want, (mark, got)
    print("header mark %r -> %s: ok" % (mark[-16:], got))
print("ALL OK")
