"""my_context: a session learns ITS OWN context size (the bridge estimate that send_message reports as "target context ~Nk").

Methods (named per check):
  * positive control with a synthetic transcript whose last usage sums to a known number (3 + 170000 + 1500 = 171503 tokens);
  * equivalence classes of the id: cli_ id, local_ id resolved through its cli id, cli_ id without a transcript (404), unknown local_ id
    (404), malformed id (400);
  * the MCP tool end to end against a real bridge server on a private loopback port: no arguments (the caller from IFACE_CALLER), another
    session by session_id, a caller without a transcript (clear error), an empty caller (no crash), and a negative control: a session_id with
    / ? % never reaches the URL.
Run: python bridge/test_my_context.py <empty temp dir>
"""
import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

HERE = Path(__file__).resolve().parent
if len(sys.argv) < 2:
    sys.exit("usage: test_my_context.py <empty temp dir>")
SCRATCH = Path(sys.argv[1])
shutil.rmtree(SCRATCH, ignore_errors=True)
SCRATCH.mkdir(parents=True)
HOME, APP, BR = SCRATCH / "home", SCRATCH / "app", SCRATCH / "bridge"
PORT = 18894
for _d in (HOME / ".claude" / "projects", APP / "claude-code-sessions"):
    _d.mkdir(parents=True, exist_ok=True)
P1 = "1b2c3d4e-0000-4000-8000-00000000abcd"
P2 = "2b2c3d4e-0000-4000-8000-00000000abcd"      # no transcript
os.environ.update(TEMP=str(SCRATCH), TMP=str(SCRATCH), BRIDGE_DIR=str(BR), BRIDGE_USER_HOME=str(HOME), CLAUDE_APP_DATA=str(APP),
                  BRIDGE_CLAUDE_DIR=str(HOME / ".claude"), CLAUDE_ACC_ROOT=str(HOME / ".claude-acc"), BRIDGE_TRASH_DIR=str(SCRATCH / "trash"),
                  CLAUDE_EXE=str(HOME / "no-claude.exe"), IFACE_META_FILE=str(SCRATCH / "claude_meta.json"), BRIDGE_PORT=str(PORT),
                  BRIDGE_HOST="127.0.0.1", IFACE_URL="http://127.0.0.1:9", CONSOLE_DIRECT="0")
sys.path.insert(0, str(HERE))
proj = HOME / ".claude" / "projects" / "slug"
proj.mkdir(parents=True)
lines = [{"type": "user", "uuid": "u1", "timestamp": "2026-01-01T10:00:01Z", "message": {"role": "user", "content": "hi"}},
         {"type": "assistant", "uuid": "u2", "parentUuid": "u1", "timestamp": "2026-01-01T10:00:02Z",
          "message": {"role": "assistant", "content": [{"type": "text", "text": "hello"}],
                      "usage": {"input_tokens": 3, "cache_read_input_tokens": 170000, "cache_creation_input_tokens": 1500, "output_tokens": 9}}}]
(proj / (P1 + ".jsonl")).write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
import bridge_service as B  # noqa: E402

FAILS = []
PASSED = [0]


def check(cond, what):
    print(("ok:   " if cond else "FAIL: ") + what)
    if cond:
        PASSED[0] += 1
    else:
        FAILS.append(what)


code, obj = B.iface_context("cli_" + P1)
check(code == 200 and obj["est_tokens"] == B.ctx_tokens(P1) == 171503 and obj["large"] is True, "cli_ id: 171503 tokens, large: %s %s" % (code, obj))
code, obj = B.iface_context("cli_" + P2)
check(code == 404, "cli_ id without transcript -> 404: %s %s" % (code, obj))
check(B.iface_context("nonsense")[0] == 400, "bad id -> 400")
check(B.iface_context("local_" + "0" * 8 + "-0000-0000-0000-" + "0" * 12)[0] == 404, "unknown local_ id -> 404")
_real_all = B.all_sessions
B.all_sessions = lambda: {"local_aaaaaaaa-0000-4000-8000-000000000001": {"cli_id": P1}}
code, obj = B.iface_context("local_aaaaaaaa-0000-4000-8000-000000000001")
B.all_sessions = _real_all
check(code == 200 and obj["est_tokens"] == 171503, "local_ id resolves through its cli_id: %s %s" % (code, obj))

srv = B.ExclusiveServer((B.HOST, PORT), B.Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()


def mcp(caller, args):
    env = dict(os.environ, IFACE_URL="http://127.0.0.1:%d" % PORT, IFACE_TOKEN_FILE=str(B.TOKEN_FILE), IFACE_CALLER=caller,
               IFACE_WAIT_SECONDS="3", IFACE_LOG_FILE=str(SCRATCH / "iface.log"))
    p = subprocess.Popen([sys.executable, "-S", str(HERE / "iface_mcp.py")], stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env)
    try:
        req = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "my_context", "arguments": args}}
        out, _ = p.communicate((json.dumps(req) + "\n").encode(), timeout=60)
        r = json.loads(out.decode().splitlines()[0])["result"]
        return r["content"][0]["text"], r["isError"]
    finally:
        p.kill()


tools = json.loads(subprocess.run([sys.executable, "-S", str(HERE / "iface_mcp.py")], input=b'{"jsonrpc":"2.0","id":1,"method":"tools/list"}\n',
                                  capture_output=True, timeout=60, env=dict(os.environ, IFACE_LOG_FILE=str(SCRATCH / "iface.log"))).stdout.decode().splitlines()[0])["result"]["tools"]
check(any(t["name"] == "my_context" for t in tools), "my_context is listed")
txt, err = mcp("cli_" + P1, {})
check(not err and "~171k" in txt and "bridge estimate" in txt and "this session, via IFACE_CALLER" in txt, "own context from IFACE_CALLER: %r" % txt)
txt, err = mcp("cli_" + P2, {"session_id": "cli_" + P1})
check(not err and "context of cli_" in txt and "~171k" in txt, "another session by session_id: %r" % txt)
txt, err = mcp("cli_" + P2, {})
check(err and "no transcript" in txt, "caller without transcript: clear error: %r" % txt)
txt, err = mcp("", {})
check(isinstance(txt, str) and txt != "", "empty IFACE_CALLER: the parent-process fallback answers, no crash: %r" % txt[:80])
txt, err = mcp("cli_" + P1, {"session_id": "local_abc/../x?y=%s"})
check(err and "bad session id" in txt, "a session_id with / ? % never reaches the URL: " + repr(txt))
srv.shutdown()
srv.server_close()

print("\nPASSED: %d, FAILS: %d" % (PASSED[0], len(FAILS)))
sys.exit(1 if FAILS else 0)
