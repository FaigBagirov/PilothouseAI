"""Full-text search of the bridge (search_sessions): the all-sessions list and the "Only in this session" mode (only=<id>) that gives the
page every hit of one session, so its find bar can show "1 / N" and jump between them.

Run: python bridge/test_search_only.py <empty temp dir>   (SYNTHETIC transcripts; every bridge folder is inside the temp dir)

Method: equivalence classes of the request, each with its expected answer:
  * no `only`  -> one row per session that has a hit, no `matches` list (positive), sessions without a hit absent (negative)
  * only=<known session> -> exactly that session, `matches` = every hit oldest first, `only` echoed (positive); the other session with the
    same word is NOT listed (negative control)
  * only=<well-formed but unknown id> -> 404; only=<malformed id> -> 404 (negative controls)
  * query length boundary values: 1 char -> 400, 2 chars -> 200, 100 chars -> 200, 101 chars -> 400 (the documented 2..100 range)
  * records that must not count: tool results, sidechain (subagent) records, meta records (negative controls)
Basis: the contract in the docstring of bridge_service.search_sessions.
"""
import json
import os
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if len(sys.argv) < 2:
    sys.exit("usage: test_search_only.py <temp dir>")
TMP = Path(sys.argv[1])
shutil.rmtree(TMP, ignore_errors=True)
TMP.mkdir(parents=True)
HOME = TMP / "home"
os.environ.update(BRIDGE_DIR=str(TMP / "bridge"), IFACE_META_FILE=str(TMP / "iface_meta.json"), BRIDGE_STUB_WINDOWS="1",
                  BRIDGE_USER_HOME=str(HOME), CLAUDE_APP_DATA=str(TMP / "app"), BRIDGE_CLAUDE_DIR=str(HOME / ".claude"))
sys.path.insert(0, str(HERE))
import bridge_service as B  # noqa: E402

fails = []


def check(name, ok, extra=""):
    print(("ok   " if ok else "FAIL ") + name + (" " + str(extra)[:300] if extra and not ok else ""))
    if not ok:
        fails.append(name)


U1 = "aaaaaaaa-0000-4000-8000-000000000001"
U2 = "aaaaaaaa-0000-4000-8000-000000000002"
U3 = "aaaaaaaa-0000-4000-8000-000000000003"


def rec(t, uid, text, parent=None, **top):
    o = {"type": t, "uuid": uid, "parentUuid": parent, "timestamp": "2026-01-01T10:00:%02d.000Z" % int(uid[-2:], 16) if uid[-2:].isalnum() else "",
         "isSidechain": False, "message": {"role": t, "content": text}}
    o.update(top)
    return o


def write(path, recs):
    path.write_text("\n".join(json.dumps(r) for r in recs) + "\n", encoding="utf-8")


d = TMP / "t"
d.mkdir()
s1 = [rec("user", "00000000-0000-4000-8000-000000000011", "first zebra question"),
      rec("assistant", "00000000-0000-4000-8000-000000000012", [{"type": "text", "text": "a zebra answer"}], "00000000-0000-4000-8000-000000000011"),
      rec("user", "00000000-0000-4000-8000-000000000013", [{"type": "tool_result", "tool_use_id": "x", "content": "zebra in a tool result"}], "00000000-0000-4000-8000-000000000012"),
      rec("assistant", "00000000-0000-4000-8000-000000000014", [{"type": "text", "text": "subagent zebra"}], "00000000-0000-4000-8000-000000000013", isSidechain=True),
      rec("user", "00000000-0000-4000-8000-000000000015", "meta zebra", "00000000-0000-4000-8000-000000000014", isMeta=True),
      rec("user", "00000000-0000-4000-8000-000000000016", "last ZEBRA here", "00000000-0000-4000-8000-000000000013")]
s2 = [rec("user", "00000000-0000-4000-8000-000000000021", "a zebra in the other session")]
s3 = [rec("user", "00000000-0000-4000-8000-000000000031", "nothing to find")]
for u, recs in ((U1, s1), (U2, s2), (U3, s3)):
    write(d / (u + ".jsonl"), recs)
SESS = {"local_" + u: {"local_id": "local_" + u, "cli_id": u, "title": "session " + u[-1], "archived": False, "last_activity": 1000 + i}
        for i, u in enumerate((U1, U2, U3))}
B.all_sessions = lambda: SESS
B.history_path = lambda cli: d / (cli + ".jsonl")

code, out = B.search_sessions("zebra")
ids = sorted(r["local_id"] for r in out.get("results", []))
check("all sessions: the two sessions with a hit are listed", code == 200 and ids == ["local_" + U1, "local_" + U2], (code, ids))
check("all sessions: no matches list without only", all("matches" not in r for r in out.get("results", [])))
r1 = [r for r in out["results"] if r["local_id"] == "local_" + U1][0]
check("count excludes tool results, sidechain and meta records", r1["count"] == 3, r1)

code, out = B.search_sessions("zebra", only="local_" + U1)
check("only: 200 and only that session", code == 200 and [r["local_id"] for r in out["results"]] == ["local_" + U1], (code, out))
m = out["results"][0].get("matches") or []
check("only: every hit, oldest first, case-insensitive", [x["uuid"][-2:] for x in m] == ["11", "12", "16"], m)
check("only: the session id is echoed", out.get("only") == "local_" + U1)
code, out = B.search_sessions("zebra", only="local_" + U3)
check("only: a session without hits gives an empty list", code == 200 and out["results"] == [] and out.get("only") == "local_" + U3, out)
code, _ = B.search_sessions("zebra", only="local_bbbbbbbb-0000-4000-8000-000000000009")
check("only: unknown session -> 404", code == 404, code)
code, _ = B.search_sessions("zebra", only="local_../x")
check("only: malformed id -> 404", code == 404, code)
for q, want in (("z", 400), ("ze", 200), ("z" * 100, 200), ("z" * 101, 400)):
    code, _ = B.search_sessions(q)
    check("query length %d -> %d" % (len(q), want), code == want, code)
print("FAILED: %s" % fails if fails else "OK")
sys.exit(1 if fails else 0)
