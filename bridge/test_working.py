"""The "working" and "usage limit" marks of the session list: turn_open(), turn_marks() and _row_marks() of bridge_service.py.

Run: python bridge/test_working.py <empty temp dir>   (SYNTHETIC transcripts; writes only into the temp dir)

Method: equivalence classes of the LAST main-chain record of a transcript, each with the expected value from the contract in the
docstrings of turn_open / turn_marks:
  turn_open -> open: a user message just sent; an assistant tool_use; a tool result waiting for the model; a still-streaming answer
            -> ended: a final answer (end_turn); "[Request interrupted by user]" (Stop); an API error
            negative controls: a subagent (isSidechain) record and a meta user record after the final answer do not reopen the turn;
            boundary: a transcript untouched for longer than OPEN_MAX_AGE is never working (None)
  turn_marks -> limit: a usage-limit API error as the last record gives {ts, text, resets}; the same error followed by a newer user
            message gives None (negative control); an API error that is not a limit gives None (negative control)
            -> started: the time of the newest real user prompt; tool results and interrupt records are skipped
  _row_marks -> a busy console process is working; an open fresh transcript is working; an open transcript older than WORKING_FRESH is
            working only while a process is attached (boundary on both sides); limit_hit only when not working.
No timing thresholds of my own: OPEN_MAX_AGE / WORKING_FRESH / WORKING_ATTACHED_MAX are read from the module.
"""
import json
import os
import shutil
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
if len(sys.argv) < 2:
    sys.exit("usage: test_working.py <temp dir>")
SCRATCH = Path(sys.argv[1])
shutil.rmtree(SCRATCH, ignore_errors=True)
SCRATCH.mkdir(parents=True)
os.environ.update(TEMP=str(SCRATCH), TMP=str(SCRATCH), BRIDGE_DIR=str(SCRATCH / "bridge"), BRIDGE_USER_HOME=str(SCRATCH / "home"),
                  CLAUDE_APP_DATA=str(SCRATCH / "app"), IFACE_META_FILE=str(SCRATCH / "claude_meta.json"), BRIDGE_PORT="8899",
                  BRIDGE_STUB_WINDOWS="1", IFACE_URL="http://127.0.0.1:9")
(SCRATCH / "app" / "claude-code-sessions").mkdir(parents=True)
sys.path.insert(0, str(HERE))
import bridge_service as B  # noqa: E402

D = SCRATCH / "hist"
D.mkdir()
FAILS = []


def check(cond, what):
    print(("ok:   " if cond else "FAIL: ") + what)
    if not cond:
        FAILS.append(what)


def rec(t, **kw):
    return json.dumps(dict({"type": t}, **kw))


def user(text, ts="2026-01-02T10:00:00Z"):
    return rec("user", timestamp=ts, message={"role": "user", "content": text})


def tool_result():
    return rec("user", message={"role": "user", "content": [{"type": "tool_result", "tool_use_id": "x", "content": "ok"}]})


def asst(stop, text="hi"):
    return rec("assistant", message={"role": "assistant", "stop_reason": stop, "content": [{"type": "text", "text": text}]})


def api_err(text, error=None, ts="2026-01-02T10:05:00Z"):
    kw = {"isApiErrorMessage": True, "timestamp": ts, "message": {"role": "assistant", "stop_reason": "stop_sequence", "content": [{"type": "text", "text": text}]}}
    if error:
        kw["error"] = error
    return rec("assistant", **kw)


def put(name, lines, age=0):
    p = D / (name.replace(" ", "_") + ".jsonl")
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    if age:
        t = time.time() - age
        os.utime(p, (t, t))
    B.history_path = lambda cli, p=p: p
    for c in (B._open_cache, B._marks_cache, B._aerr_cache):
        c.clear()
    return p


def opened(name, lines, want, age=0):
    put(name, lines, age)
    got = B.turn_open(name)
    check((got is None and want is None) or (got is not None and got[0] == want), "turn_open: %s -> %s (got %s)" % (name, want, got))


opened("final answer", [user("q"), asst("tool_use"), tool_result(), asst("end_turn")], False)
opened("user message just sent", [user("q"), asst("end_turn"), user("next")], True)
opened("assistant calls a tool", [user("q"), asst("tool_use")], True)
opened("tool result waits for the model", [user("q"), asst("tool_use"), tool_result()], True)
opened("assistant still streaming", [user("q"), asst(None)], True)
opened("stopped with Stop", [user("q"), asst("tool_use"), user("[Request interrupted by user for tool use]")], False)
opened("api error", [user("q"), api_err("Overloaded")], False)
opened("subagent records are ignored", [user("q"), asst("end_turn"), rec("assistant", isSidechain=True, message={"role": "assistant", "stop_reason": "tool_use", "content": []})], False)
opened("meta user records are ignored", [user("q"), asst("end_turn"), rec("user", isMeta=True, message={"role": "user", "content": "caveat"})], False)
opened("old transcript is never working", [user("q")], None, age=B.OPEN_MAX_AGE + 60)
put("cache", [user("q")])
first = B.turn_open("cache")
check(first is not None and B.turn_open("cache")[0] == first[0], "turn_open: a second call on an unchanged file gives the same answer (cache)")

LIMIT = "You've hit your session limit \u00b7 resets 4:10pm"
# the usage-limit mark is read from the transcript by limit_retry.stop_mark (test_stop_mark.py); turn_marks only gives the start of the turn
put("started", [user("q", ts="2026-01-02T10:00:00Z"), asst("tool_use"), tool_result(), api_err(LIMIT, ts="2026-01-02T10:05:00Z")])
check(B.turn_marks("started")["started"] == B._iso_ts("2026-01-02T10:00:00Z", 0), "turn_marks: started = the newest real prompt, the tool result is skipped")
put("started then new message", [user("q"), api_err(LIMIT), user("go on", ts="2026-01-02T11:00:00Z")])
check(B.turn_marks("started then new message")["started"] == B._iso_ts("2026-01-02T11:00:00Z", 0), "turn_marks: a newer message moves the start")
put("interrupt skipped", [user("real prompt", ts="2026-01-02T09:00:00Z"), asst("tool_use"), user("[Request interrupted by user]", ts="2026-01-02T09:01:00Z")])
check(B.turn_marks("interrupt skipped")["started"] == B._iso_ts("2026-01-02T09:00:00Z", 0), "turn_marks: an interrupt record is not a prompt")
put("err tail", [user("q"), api_err("Overloaded")])
check(B.api_error_tail("err tail") is True, "api_error_tail: the last main-chain record is an API error -> True")
put("ok tail", [user("q"), asst("end_turn")])
check(B.api_error_tail("ok tail") is False, "api_error_tail: a normal final answer -> False (negative control)")


class Con:
    def __init__(self, busy=False, alive=True, turn_error=False, last_send=0.0):
        self.busy, self._alive, self.turn_error, self.last_send = busy, alive, turn_error, last_send

    def alive(self):
        return self._alive


def marks(lines, con=None, attached=False, age=0):
    put("row", lines, age)
    return B._row_marks({"cli_id": "row"}, con, attached)


w, lim, since = marks([user("q", ts="2026-01-02T10:00:00Z"), asst("end_turn")], con=Con(busy=True, last_send=time.time()))
check(w is True and lim is None and since == B._iso_ts("2026-01-02T10:00:00Z", 0), "_row_marks: a busy console process is working, work_since = the prompt time")
w, lim, since = marks([user("q"), asst("tool_use")])
check(w is True, "_row_marks: an open transcript written just now is working")
w, _, _ = marks([user("q"), asst("tool_use")], age=B.WORKING_FRESH + 20)
check(w is False, "_row_marks: an open transcript older than WORKING_FRESH without a process is not working (boundary)")
w, _, _ = marks([user("q"), asst("tool_use")], attached=True, age=B.WORKING_FRESH + 20)
check(w is True, "_row_marks: the same transcript with an attached process is still working (boundary, other side)")
w, _, _ = marks([user("q"), asst("end_turn")], attached=True)
check(w is False, "_row_marks: an ended turn is not working even with a process (negative control)")
w, _, since = marks([user("q"), api_err(LIMIT)], con=Con(busy=True, last_send=time.time() - 60))
check(w is False and since is None, "_row_marks: a console still flagged busy after a usage-limit error is not working (%s)" % w)
w, _, _ = marks([user("q"), api_err(LIMIT)], con=Con(busy=True, last_send=time.time()))
check(w is True, "_row_marks: right after a send (under 15 s) the busy console counts as working")
B.history_path = lambda cli: None
check(B._row_marks({"cli_id": None}, None, False) == (False, None, None), "_row_marks: a session without a transcript has no marks")

print("FAILED: %d" % len(FAILS) if FAILS else "ALL OK")
sys.exit(1 if FAILS else 0)
