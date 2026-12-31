"""A message the CLI accepted while a turn was running is shown from the moment of its `queue-operation/enqueue` record, once. Before, a message sent
during a long turn stayed invisible until the `queued_command` attachment at the next tool boundary (minutes later), while msgmatch had already closed
the page's waiting bubble, so the message was nowhere. SYNTHETIC journals built from the record shapes of the CLI (invented texts and ids).

Method: equivalence classes of the journal record kinds that carry one message (ISTQB equivalence partitioning), each class with one representative;
boundary = the incremental read that stops between the enqueue and the record that used to show the message (the visibility gap itself); positive
controls = the record kinds whose handling must not change (peer hand-back, bridge notice, slash command).
Usage: python bridge/test_queue_enqueue.py <scratch dir>   (temp files go to that folder; without the argument to the system temp folder)"""
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
_BASE = sys.argv[1] if len(sys.argv) > 1 else None
if _BASE:
    os.makedirs(_BASE, exist_ok=True)
os.environ.setdefault("BRIDGE_DIR", tempfile.mkdtemp(prefix="bridge_qe_", dir=_BASE))
os.environ.setdefault("BRIDGE_STUB_WINDOWS", "1")
sys.path.insert(0, HERE)
import bridge_service as B  # noqa: E402
import msgmatch  # noqa: E402

H = B.HEADER
HINT = "In this console mode use the `interface` MCP tools instead of the app's session tools.\n"
SID = "aaaaaaaa-0000-4000-8000-000000000001"
fails = []


def check(name, ok, extra=""):
    print(("ok   " if ok else "FAIL ") + name + ((" " + str(extra)[:400]) if not ok else ""))
    if not ok:
        fails.append(name)


def T(sec, ms=0):
    return "2026-12-05T04:%02d:%02d.%03dZ" % (sec // 60, sec % 60, ms)


def rec(kind, uid, parent, ts, **kw):
    r = {"parentUuid": parent, "isSidechain": False, "type": kind, "uuid": uid, "timestamp": ts, "sessionId": SID, "entrypoint": "sdk-cli", "version": "2.1.0"}
    r.update(kw)
    return r


def user(uid, parent, ts, text):          # plain text content, promptSource sdk
    return rec("user", uid, parent, ts, message={"role": "user", "content": text}, promptSource="sdk", turnOrigin="sdk", userType="external")


def tool_result(uid, parent, ts, use_id):
    return rec("user", uid, parent, ts, message={"role": "user", "content": [{"type": "tool_result", "tool_use_id": use_id, "content": "ok"}]})


def asst_text(uid, parent, ts, text):
    return rec("assistant", uid, parent, ts, message={"role": "assistant", "content": [{"type": "text", "text": text}], "stop_reason": "end_turn"})


def asst_tool(uid, parent, ts, use_id, cmd="echo 1"):
    return rec("assistant", uid, parent, ts, message={"role": "assistant", "content": [{"type": "tool_use", "id": use_id, "name": "Bash", "input": {"command": cmd, "description": "step"}}], "stop_reason": "tool_use"})


def enqueue(ts, text):                    
    return {"type": "queue-operation", "operation": "enqueue", "timestamp": ts, "sessionId": SID, "content": text}


def dequeue(ts):                          # no content
    return {"type": "queue-operation", "operation": "dequeue", "timestamp": ts, "sessionId": SID}


def remove(ts, text, reason="absorbed_mid_turn"):      
    return {"type": "queue-operation", "operation": "remove", "timestamp": ts, "sessionId": SID, "content": text, "reason": reason, "commandUuid": "c-" + ts, "deliveryId": "d-" + ts}


def queued(uid, parent, ts, text, **att):                
    a = {"type": "queued_command", "prompt": text, "source_uuid": "c-" + ts, "delivery_id": "d-" + ts, "commandMode": "prompt", "timestamp": ts}
    a.update(att)
    return rec("attachment", uid, parent, ts, attachment=a)


def page(text):                            # what the bridge writes to the console for a page message
    return HINT + H + "\n" + text


def write(lines, name):
    d = tempfile.mkdtemp(prefix="hist_qe_", dir=_BASE)
    p = os.path.join(d, name)
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(json.dumps(x, ensure_ascii=False) for x in lines) + "\n")
    return p


def append(p, lines):
    with open(p, "a", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(json.dumps(x, ensure_ascii=False) for x in lines) + "\n")


def msgs(items):
    return [i for i in items if i.get("role") in ("owner", "user")]


# ---- class A: idle session - enqueue, dequeue, user record (the record order the CLI writes) -> one item, the user record's uuid
A_TXT = page("question one about the threshold")
a_lines = [user("u1", None, T(0), page("first")), asst_text("a1", "u1", T(5), "done"),
           enqueue(T(10), A_TXT), dequeue(T(10, 8)), user("u2", "a1", T(10, 200), A_TXT), asst_text("a2", "u2", T(20), "answer")]
items, st = B.read_history(write(a_lines, "a.jsonl"), limit=100)
m = msgs(items)
check("A: one item for the idle message", len(m) == 2 and m[1]["text"] == "question one about the threshold", [(i["id"], i["text"]) for i in m])
check("A: the user record's uuid wins (rollback / search need it)", m[1]["id"] == "u2" and not m[1].get("queued") and not m[1].get("pending_read"), m[1])
check("A: order user, assistant, user, assistant", [i["role"] for i in items if i["role"] in ("owner", "user", "assistant")] == ["owner", "assistant", "owner", "assistant"], [i["role"] for i in items])

# ---- class B: running turn - enqueue at T, tool result, attachment + remove(absorbed) 6 min later 
B_TXT = page("my opinion: you found the weak spot; this makes me angry")
b_head = [user("u1", None, T(0), page("start the audit")), asst_tool("a1", "u1", T(5), "tu1", "python audit.py")]
b_gap = [enqueue(T(60), B_TXT)]
b_rest = [tool_result("r1", "a1", T(443), "tu1"), queued("q1", "r1", T(60), B_TXT), remove(T(443, 50), B_TXT), asst_text("a2", "q1", T(455), "the audit found 60 weak spots")]
p = write(b_head + b_gap, "b.jsonl")
items, st = B.read_history(p, limit=100)                     # boundary: the read stops inside the gap
m = msgs(items)
check("B gap: the message is visible right after the enqueue record", len(m) == 2 and m[1]["text"] == "my opinion: you found the weak spot; this makes me angry", [(i["id"], i["text"]) for i in m])
check("B gap: marked queued + pending_read (the session has not read it yet)", m[1].get("queued") is True and m[1].get("pending_read") is True and m[1]["ts"] == T(60), m[1])
check("B gap: id fits the page's cursor rule [A-Za-z0-9_.:-]", B.re.fullmatch(r"[A-Za-z0-9_.:-]{1,200}", m[1]["id"]) is not None and m[1]["id"].startswith("q-"), m[1]["id"])
check("B gap: msgmatch already says in_session at the enqueue (why the bubble closed) - the item now appears at the same moment",
      msgmatch.decide({"status": "forwarded", "delivery": "console: queued behind the running turn", "ts": 1796443260, "text": "my opinion: you found the weak spot; this makes me angry"}, p) == "in_session")
gap_id = m[1]["id"]
append(p, b_rest)
items, st = B.read_history(p, limit=100)                     # same in-memory parse state, incremental
m = msgs(items)
check("B: still exactly one item after the attachment (no duplicate)", len(m) == 2, [(i["id"], i["text"][:30]) for i in m])
check("B: same id and place (at the enqueue, before the tool result), pending_read gone, att_id set",
      m[1]["id"] == gap_id and m[1].get("pending_read") is None and m[1].get("att_id") == "q1" and m[1].get("queued") is True, m[1])
roles = [i["role"] + (":" + i.get("kind", "") if i["role"] == "tool" else "") for i in items]
check("B: order user, tool row, owner(queued), assistant", roles == ["owner", "tool:", "owner", "assistant"], roles)
items2, _ = B.read_history(write(b_head + b_gap + b_rest, "b2.jsonl"), limit=100)     # the same file read whole gives the same answer
check("B: whole-file read == incremental read", [(i["id"], i["text"]) for i in items2] == [(i["id"], i["text"]) for i in items])

# ---- class B': remove(absorbed) BEFORE the attachment  and the old-CLI case with no attachment at all
c_lines = b_head + [enqueue(T(60), B_TXT), tool_result("r1", "a1", T(443), "tu1"), remove(T(443, 50), B_TXT), queued("q1", "r1", T(60), B_TXT), asst_text("a2", "q1", T(455), "x")]
m = msgs(B.read_history(write(c_lines, "c.jsonl"), limit=100)[0])
check("B': remove before attachment -> one item, att_id set, not pending", len(m) == 2 and m[1].get("att_id") == "q1" and m[1].get("pending_read") is None, m)
d_lines = b_head + [enqueue(T(60), B_TXT), tool_result("r1", "a1", T(443), "tu1"), remove(T(443, 50), B_TXT), asst_text("a2", "r1", T(455), "x")]
m = msgs(B.read_history(write(d_lines, "d.jsonl"), limit=100)[0])
check("B': old CLI: remove(absorbed) without attachment -> one item, read (not pending), no att_id", len(m) == 2 and m[1].get("pending_read") is None and "att_id" not in m[1], m)

# ---- class C: the same text sent AGAIN later as a plain user record (the owner re-sent it) -> two messages, not one
e_lines = b_head + b_gap + b_rest + [enqueue(T(600), B_TXT), dequeue(T(600, 8)), user("u3", "a2", T(600, 200), B_TXT), asst_text("a3", "u3", T(610), "again")]
m = msgs(B.read_history(write(e_lines, "e.jsonl"), limit=100)[0])
check("C: a re-sent identical text after delivery is a second message (q-... then u3)", [i["id"] for i in m] == ["u1", gap_id, "u3"], [i["id"] for i in m])

# ---- class D: enqueue removed for other reasons / never followed
D1 = page("note for the subagent")
f_lines = b_head + [enqueue(T(60), D1), remove(T(61), D1, reason="delivered_to_agent"), tool_result("r1", "a1", T(443), "tu1"), asst_text("a2", "r1", T(455), "x")]
m = msgs(B.read_history(write(f_lines, "f.jsonl"), limit=100)[0])
check("D: delivered_to_agent -> shown once, delivered_to=agent, not pending", len(m) == 2 and m[1].get("delivered_to") == "agent" and m[1].get("pending_read") is None, m)
g_lines = b_head + [enqueue(T(60), D1), remove(T(61), D1, reason="cleared"), tool_result("r1", "a1", T(443), "tu1"), asst_text("a2", "r1", T(455), "x")]
m = msgs(B.read_history(write(g_lines, "g.jsonl"), limit=100)[0])
check("D: an unknown remove reason -> shown, marked lost=<reason>", len(m) == 2 and m[1].get("lost") == "cleared", m)
h_lines = b_head + [enqueue(T(60), D1)]
m = msgs(B.read_history(write(h_lines, "h.jsonl"), limit=100)[0])
check("D: enqueue with nothing after it (process gone / still queued) -> visible, pending_read", len(m) == 2 and m[1].get("pending_read") is True, m)

# ---- class E: positive controls - record kinds whose handling must not change
PEER = "<agent-message from=\"a0000000000000001\">\n[Subagent hand-back] The text below is the final report of a subagent this session delegated to.\n  report line\n</agent-message>"
NOTE = "claude-bridge:\nSession «x (6)» (cli_bbbbbbbb-0000-4000-8000-000000000002) was created as you asked. Write to it with send_message."
SLASH = "<command-message>context</command-message>\n<command-name>/context</command-name>"
i_lines = b_head + [enqueue(T(60), PEER), enqueue(T(61), NOTE), enqueue(T(62), SLASH), {"type": "queue-operation", "operation": "enqueue", "timestamp": T(63), "sessionId": SID},
                    tool_result("r1", "a1", T(443), "tu1"),
                    queued("q1", "r1", T(60), PEER, isMeta=True, origin={"kind": "peer", "from": "a0000000000000001", "senderTaskId": "a0000000000000001", "name": "general-purpose", "body": "[Subagent hand-back] report"}),
                    queued("q2", "q1", T(61), NOTE), remove(T(443, 50), PEER), remove(T(443, 50), NOTE), asst_text("a2", "q2", T(455), "x")]
items, _ = B.read_history(write(i_lines, "i.jsonl"), limit=100)
check("E: hand-back / bridge notice / slash / empty enqueue make no early item", len(msgs(items)) == 1, [(i["role"], i["id"]) for i in items])
peers = [i for i in items if i["role"] == "peer"]
check("E: the hand-back and the bridge notice still come from their attachments, as before", [p.get("peer_kind") for p in peers] == ["subagent", "bridge"] and [p["id"] for p in peers] == ["q1", "q2"], peers)

# ---- class F: two identical texts, one queued mid-turn and one sent to the idle session - two items, the right records
SHORT = page("A")
j_lines = [user("u1", None, T(0), page("first")), asst_tool("a1", "u1", T(5), "tu1"), enqueue(T(60), SHORT), tool_result("r1", "a1", T(100), "tu1"), queued("q1", "r1", T(60), SHORT), remove(T(100, 50), SHORT),
           asst_text("a2", "q1", T(110), "ok"), enqueue(T(200), SHORT), dequeue(T(200, 8)), user("u2", "a2", T(200, 200), SHORT), asst_text("a3", "u2", T(210), "ok again")]
m = msgs(B.read_history(write(j_lines, "j.jsonl"), limit=100)[0])
check("F: 'A' twice -> two items: the queued one (q-...) and the idle one (u2)", len(m) == 3 and m[1]["id"].startswith("q-") and m[1].get("att_id") == "q1" and m[2]["id"] == "u2", [(i["id"], i.get("att_id")) for i in m])

# ---- class F': a user record whose classify result is empty must not delete the early item 
_orig = B.msgsource.classify
B.msgsource.classify = lambda o, text, header, clean: [] if o.get("type") == "user" and o.get("uuid") == "u2" else _orig(o, text, header, clean)
try:
    m = msgs(B.read_history(write(a_lines, "a2.jsonl"), limit=100)[0])
finally:
    B.msgsource.classify = _orig
check("F': empty classify for the user record -> the early item stays (message never lost)", len(m) == 2 and m[1]["id"].startswith("q-") and m[1]["text"] == "question one about the threshold", m)

# ---- class G: a sub-agent view (sidechain) never gets early items
k_lines = [user("u1", None, T(0), "hi"), enqueue(T(1), page("x")), asst_text("a1", "u1", T(2), "x")]
m = msgs(B.read_history(write(k_lines, "k.jsonl"), limit=100, sidechain=True)[0])
check("G: sidechain read ignores queue operations", all(not i["id"].startswith("q-") for i in m), m)

print("test_queue_enqueue:", "OK" if not fails else "FAIL %s" % fails)
sys.exit(1 if fails else 0)
