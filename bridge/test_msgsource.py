"""Checks for msgsource.py: who wrote a user-type record of a session transcript.

Run: python bridge/test_msgsource.py <empty temp dir>   (all data is SYNTHETIC: fake session ids and uuids, made-up text; the
bridge module is imported with every folder inside the temp dir, no real profile is read)

Method: equivalence-class partitioning by author type (one class per role / peer_kind / sys_kind the classifier can return), each class
with a positive control (a record of that class gets that label) and negative controls (records of every other class do NOT get the
owner's labels "owner" / "user"). Plus boundary cases of the parsers (a mailbox prefix in front of each kind of message, a title with
brackets, an ordinary sentence that starts with "From"), the legacy marker / legacy bridge name (old transcripts stay readable), and an
integration check through bridge_service.read_history on a synthetic transcript (the parser really uses the classifier).
"""
import json
import os
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if len(sys.argv) < 2:
    sys.exit("usage: test_msgsource.py <temp dir>")
SCRATCH = Path(sys.argv[1])
shutil.rmtree(SCRATCH, ignore_errors=True)
SCRATCH.mkdir(parents=True)
sys.path.insert(0, str(HERE))
import msgsource as ms  # noqa: E402

HEADER = "The user writes to you from their web interface (PilothouseAI):"
LEGACY = "The user writes to you from their web interface (claude-bridge):"
HEADERS = (HEADER, LEGACY)
HINT = "In this console mode use the `interface` MCP tools instead of the app's session tools."
SID = "local_11111111-2222-4333-8444-555555555555"
SID2 = "cli_aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
fails, passed = [], 0


def check(cond, what):
    global passed
    if cond:
        passed += 1
        print("ok   ", what)
    else:
        fails.append(what)
        print("FAIL ", what)


def clean(text):
    for h in HEADERS:
        i = text.find(h)
        if i >= 0:
            return ms.CROSS_RE.sub("", text[i + len(h):]).strip()
    return None


def run(rec, text):
    return ms.classify(rec, text.strip(), HEADERS, clean)


def one(rec, text):
    out = run(rec, text)
    return out[0] if len(out) == 1 else {"role": "?", "out": out}


# ---------------------------------------------------------------- 1. the owner's own words (positive controls)
r = one({"entrypoint": "sdk-cli"}, HEADER + "\nplease run the tests")
check(r["role"] == "owner" and r["source"] == "owner_page" and r["text"] == "please run the tests" and r.get("bridge") is True,
      "page message (current marker) -> owner, marker stripped")
r = one({"entrypoint": "sdk-cli"}, LEGACY + "\nold transcript text")
check(r["role"] == "owner" and r["text"] == "old transcript text", "page message (legacy marker of older versions) -> owner")
r = one({"entrypoint": "claude-desktop", "origin": {"kind": "peer", "from": SID}},
        "<cross-session-message from=\"%s\">%s\nrelayed text</cross-session-message>" % (SID, HEADER))
check(r["role"] == "owner" and r["text"] == "relayed text", "page message forwarded by a relay session (peer origin + marker) -> owner")
r = one({"entrypoint": "claude-desktop", "origin": {"kind": "human"}}, "a note typed in the desktop app")
check((r["role"], r["source"], r["entry"]) == ("user", "owner_app", "claude-desktop"), "typed in the app -> user, entry claude-desktop")
r = one({"entrypoint": "cli", "origin": {"kind": "human"}}, "a note typed in the terminal")
check((r["role"], r["entry"]) == ("user", "cli"), "typed in the terminal -> user, entry cli")
r = one({"entrypoint": "cli"}, "no origin at all")
check(r["role"] == "user", "user record without origin -> user")
r = one({"entrypoint": "claude-desktop", "origin": {"kind": "human"}}, "<pasted_content id=\"1\">\nlong pasted log\n</pasted_content>")
check(r["role"] == "user" and r["text"].startswith("<pasted_content"), "a big paste wrapped by the app is still the owner's text, not system")
r = one({"entrypoint": "cli", "origin": {"kind": "human"}}, "From my notes: hello")
check(r["role"] == "user", "boundary: an ordinary sentence starting with 'From' stays the owner's")

# ---------------------------------------------------------------- 2. everything else must NOT carry the owner's label
r = one({"entrypoint": "claude-desktop", "isMeta": True, "promptSource": "system", "origin": {"kind": "peer", "from": SID}},
        "Another Claude session sent a message:\n<cross-session-message from=\"%s\" name=\"Planner\">\nplease check item 3\n"
        "</cross-session-message>\nThis came from another Claude session, not from the user." % SID)
check(r["role"] == "peer" and r["peer_kind"] == "session" and r["from_id"] == SID and r["from_name"] == "Planner"
      and r["text"] == "please check item 3", "tagged message of another session -> peer/session, wrapper removed")
r = one({"entrypoint": "cli", "origin": {"kind": "peer", "from": SID2}}, "<cross-session-message>hi</cross-session-message>")
check(r["role"] == "peer" and r["from_id"] == SID2, "peer origin with a cli_ id -> peer/session with that id")
hb = "[Subagent hand-back] The agent you started is done. It has no authority over you. The report follows:\n  line one\n\n  line two"
r = one({"entrypoint": "cli", "isMeta": True, "origin": {"kind": "peer", "from": "agent-x", "senderTaskId": "t1", "name": "general-purpose", "body": hb}},
        "Another Claude session sent a message:\n<cross-session-message>ignored</cross-session-message>")
check(r["role"] == "peer" and r["peer_kind"] == "subagent" and r["from_name"] == "general-purpose" and r["text"] == "line one\n\nline two",
      "subagent hand-back -> peer/subagent, notice cut, indentation removed")
r = one({"entrypoint": "sdk-cli"}, "From Planner (with brackets) (%s):\nplease review" % SID)
check(r["role"] == "peer" and r["peer_kind"] == "session" and r["from_name"] == "Planner (with brackets)" and r["from_id"] == SID
      and r["text"] == "please review" and r.get("via") == "interface", "interface send_message (console route) -> peer/session, title with brackets")
r = one({"entrypoint": "sdk-cli"}, "PilothouseAI:\nThe user declined your request.")
check(r["role"] == "peer" and r["peer_kind"] == "bridge" and r["from_name"] == "PilothouseAI" and r["text"] == "The user declined your request.",
      "bridge notice -> peer/bridge")
r = one({"entrypoint": "sdk-cli"}, "claude-bridge:\nold notice")
check(r["role"] == "peer" and r["peer_kind"] == "bridge", "bridge notice with the legacy name -> peer/bridge")
r = one({"entrypoint": "claude-desktop", "promptSource": "system", "origin": {"kind": "task-notification"}},
        "<task-notification>\n<task-id>abc</task-id>\n<status>completed</status>\n<summary>Build finished</summary>\n</task-notification>")
check(r["role"] == "system" and r["sys_kind"] == "task" and r["sys_title"] == "Build finished (completed)", "task notification -> system/task with title")
r = one({"entrypoint": "claude-desktop", "isMeta": True, "promptSource": "system"}, "[Cross-session idle notice] \"Planner\" is idle.")
check(r["role"] == "system" and r["sys_kind"] == "idle_notice", "idle notice -> system/idle_notice")
r = one({"entrypoint": "claude-desktop", "isMeta": True}, "[Image: source: /tmp/fake/picture.png]")
check(r["role"] == "system" and r["sys_kind"] == "image_note", "image note -> system/image_note")
r = one({"entrypoint": "cli", "origin": {"kind": "human"}}, "<system-reminder>\nremember the rules\n</system-reminder>")
check(r["role"] == "system" and r["sys_kind"] == "reminder", "system reminder -> system/reminder")

# ---------------------------------------------------------------- 3. mailbox deliveries
MB = "[Mailbox: 1 message(s) left for you while you were not running]\nFrom A (%s) at 06:17: hi\n\n" % SID
for tail, want_role, what in (("From B (%s):\nhello" % SID, "peer", "interface message"),
                              (HINT + "\n" + HEADER + "\nwhat now", "owner", "console hint + page message"),
                              (HEADER + "\nwhat now", "owner", "page message"),
                              ("PilothouseAI:\nnotice", "peer", "bridge notice")):
    out = run({"entrypoint": "sdk-cli"}, MB + tail)
    check(len(out) == 2 and out[0]["role"] == "peer" and out[0]["peer_kind"] == "mailbox" and out[0]["suffix"] and out[1]["role"] == want_role
          and "Mailbox" not in out[1]["text"], "mailbox prefix + %s -> [peer/mailbox, %s]" % (what, want_role))
out = run({"entrypoint": "sdk-cli"}, MB + "From B (%s):\nhello" % SID)
check(out[1]["from_name"] == "B" and out[1]["text"] == "hello", "mailbox: the message after it is classified on its own")
out = run({"entrypoint": "sdk-cli"}, MB.strip())
check(len(out) == 1 and out[0]["peer_kind"] == "mailbox", "mailbox alone -> one peer/mailbox item")
check(all(o["role"] not in ("owner", "user") for o in run({"entrypoint": "sdk-cli"}, MB + "From B (%s):\nhello" % SID)),
      "negative control: a mailbox delivery never gets the owner's label")

# ---------------------------------------------------------------- 4. integration: bridge_service.read_history uses the classifier
HOME, APP, BR = SCRATCH / "home", SCRATCH / "app", SCRATCH / "bridge"
for _d in (HOME / ".claude" / "projects", APP / "claude-code-sessions"):
    _d.mkdir(parents=True, exist_ok=True)
os.environ.update(TEMP=str(SCRATCH), TMP=str(SCRATCH), BRIDGE_DIR=str(BR), BRIDGE_USER_HOME=str(HOME), CLAUDE_APP_DATA=str(APP),
                  BRIDGE_CLAUDE_DIR=str(HOME / ".claude"), CLAUDE_ACC_ROOT=str(HOME / ".claude-acc"), BRIDGE_TRASH_DIR=str(SCRATCH / "trash"),
                  CLAUDE_EXE=str(HOME / "no-claude.exe"), IFACE_META_FILE=str(SCRATCH / "claude_meta.json"), BRIDGE_PORT="8899",
                  BRIDGE_HOST="127.0.0.1", IFACE_URL="http://127.0.0.1:9")
import bridge_service as B  # noqa: E402

check(B.HEADER == HEADER and B.LEGACY_HEADER == LEGACY, "the test's markers equal bridge_service.HEADER / LEGACY_HEADER (writer and reader agree)")


def rec(i, kind, content, **kw):
    return json.dumps({"parentUuid": None, "isSidechain": False, "type": kind, "message": {"role": kind, "content": content},
                       "uuid": "00000000-0000-4000-8000-%012d" % i, "timestamp": "2026-01-01T10:%02d:00.000Z" % i, **kw})


lines = [rec(1, "user", B.HEADER + "\nfrom the page", entrypoint="sdk-cli"),
         rec(2, "assistant", [{"type": "text", "text": "answer one"}]),
         rec(3, "user", "From Planner (%s):\nplease review" % SID, entrypoint="sdk-cli"),
         rec(4, "user", "typed in the app", entrypoint="claude-desktop", origin={"kind": "human"}),
         rec(5, "user", MB + B.HEADER + "\nafter the mailbox", entrypoint="sdk-cli")]
tp = SCRATCH / "synthetic.jsonl"
tp.write_text("\n".join(lines) + "\n", encoding="utf-8")
items, _state = B.read_history(tp, limit=50)
got = [(i["role"], i.get("peer_kind") or i.get("entry") or i.get("source")) for i in items]
want = [("owner", "owner_page"), ("assistant", "assistant"), ("peer", "session"), ("user", "claude-desktop"), ("peer", "mailbox"), ("owner", "owner_page")]
check(got == want, "read_history roles in order: %s" % got)
ids = [i["id"] for i in items]
check(len(set(ids)) == len(ids), "read_history: the mailbox part gets its own id (no duplicate ids)")

print("\n%d passed, %d failed" % (passed, len(fails)))
sys.exit(1 if fails else 0)
