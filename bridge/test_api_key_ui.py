"""API key from the page: Settings -> Accounts -> Add API account / Replace key / Remove key / Check key, and the sign-in window request.

A REAL bridge HTTP server (bridge_service.Handler on a free high loopback port) runs inside this test, a stub of the Anthropic API runs on another
loopback port, and the web proxy (web/claude_bridge.router) is called through FastAPI's TestClient, so the whole chain page -> proxy -> bridge ->
key file -> (stub) API is covered. Nothing leaves 127.0.0.1, no claude process starts, every key is an obviously fake DUMMY string.

Methods (named per section):
  * boundary-value analysis of the key length: 19 characters refused (too short), 20 accepted (minimum), 400 accepted (maximum), 401 refused;
  * equivalence classes of invalid keys {wrong type, empty, whitespace / line break, wrong prefix, bad characters}, one representative each, and
    of the key check answers {200, 401, 400 credit balance, 429, 3xx, 500, no connection};
  * positive and negative controls: a refusal is always paired with the same call that succeeds (set without replace 409 / with replace 200;
    BRIDGE_API_CHECK_URL refused without BRIDGE_STUB_WINDOWS=1 / used with it; the global key stripped from env() / passed with
    BRIDGE_PASS_ENV_API_KEY=1);
  * state transition: no key -> saved -> replaced -> removed -> removed again (404); kind api -> sub deletes the key file (api -> api keeps it);
  * positive / negative controls of env() routing variables: ANTHROPIC_BASE_URL / ANTHROPIC_CUSTOM_HEADERS of the bridge's environment are removed
    for api profiles, kept for subscription ones, passed on with BRIDGE_PASS_ENV_API_KEY=1;
  * negative controls of a TEST web server (BRIDGE_SEND_ALLOW set): every account / key / sign-in / auto-continue / session-account route -> 403
    with the state checked unchanged; positive controls: GET settings still works, the same route works without BRIDGE_SEND_ALLOW;
  * secret-leak scan (the central security assertion): none of the fake keys, and no 12-character piece of their secret part, appears in any HTTP
    response body of the bridge or the proxy (also errors: malformed JSON, wrong types, oversized body), in any request URL, in the bridge log
    files, in everything the servers write to stdout / stderr, or in any file under the scratch dir except the key file of the account that owns
    that key; the owner-only ACL of the key file is checked with icacls (only the current user and SYSTEM) or the answer must say acl "default"
    with a note.
Run:  python bridge/test_api_key_ui.py <empty scratch dir>      (needs fastapi + httpx for the proxy checks)
Every data path is in the scratch dir; the ports are 18172 (bridge) and 18173 (stub API).
"""
import http.server
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
WEB = HERE.parent / "web"
if len(sys.argv) < 2:
    sys.exit("usage: test_api_key_ui.py <empty scratch dir>")
SCRATCH = Path(sys.argv[1]).resolve()
shutil.rmtree(SCRATCH, ignore_errors=True)
SCRATCH.mkdir(parents=True)
HOME, APP, BR, WEBDATA = SCRATCH / "home", SCRATCH / "app", SCRATCH / "bridge", SCRATCH / "webdata"
for _d in (HOME / ".claude" / "projects", APP / "claude-code-sessions", WEBDATA):
    _d.mkdir(parents=True, exist_ok=True)
PORT, STUB_PORT = 18172, 18173
KEY1 = "sk-ant-test-0000-DUMMY-first-key-0001"
KEY2 = "sk-ant-test-0000-DUMMY-second-key-0002"
KEY3 = "sk-ant-test-0000-DUMMY-third-key-0003"
GLOBAL_KEY = "sk-ant-test-0000-DUMMY-global-env-0004"
GLOBAL_TOKEN = "sk-ant-test-0000-DUMMY-global-tok-0005"
ALL_KEYS = (KEY1, KEY2, KEY3, GLOBAL_KEY, GLOBAL_TOKEN)
os.environ.pop("CLAUDE_CONFIG_DIR", None)
os.environ.pop("BRIDGE_PASS_ENV_API_KEY", None)
os.environ.update(TEMP=str(SCRATCH), TMP=str(SCRATCH), BRIDGE_DIR=str(BR), BRIDGE_USER_HOME=str(HOME), CLAUDE_APP_DATA=str(APP),
                  BRIDGE_CLAUDE_DIR=str(HOME / ".claude"), CLAUDE_ACC_ROOT=str(HOME / ".claude-acc"), BRIDGE_TRASH_DIR=str(SCRATCH / "trash"),
                  CLAUDE_EXE=str(SCRATCH / "no-claude.exe"), CLAUDE_HOME=str(HOME / ".claude"), IFACE_META_FILE=str(SCRATCH / "claude_meta.json"),
                  BRIDGE_PORT=str(PORT), BRIDGE_HOST="127.0.0.1", BRIDGE_STUB_WINDOWS="1", IFACE_URL="http://127.0.0.1:9", CONSOLE_DIRECT="0",
                  ANTHROPIC_API_KEY=GLOBAL_KEY, ANTHROPIC_AUTH_TOKEN=GLOBAL_TOKEN,
                  CLAUDE_BRIDGE_URL="http://127.0.0.1:%d" % PORT, CLAUDE_BRIDGE_TOKEN_FILE=str(BR / "state" / "bridge_token.key"),
                  BRIDGE_API_CHECK_URL="http://127.0.0.1:%d/v1/messages" % STUB_PORT, WEB_SIMPLE_DATA_DIR=str(WEBDATA), WEB_SIMPLE_AUTH_ENABLED="0",
                  BRIDGE_POOL_LOG=str(WEBDATA / "logs" / "bridge_pool.log"), CLAUDE_BRIDGE_UPLOADS=str(SCRATCH / "uploads"))

FAILS = []
TOTAL = [0]
LOG = io.StringIO()                                    # everything the bridge and the proxy write to stdout / stderr
REAL_OUT, REAL_ERR = sys.stdout, sys.stderr


class Tee:
    def __init__(self, real):
        self.real = real

    def write(self, s):
        if not s.startswith(("ok:", "FAIL:")):         # the test's own result lines are not server output
            LOG.write(s)
        return self.real.write(s)

    def flush(self):
        self.real.flush()


def check(cond, what):
    TOTAL[0] += 1
    print(("ok:   " if cond else "FAIL: ") + what)
    if not cond:
        FAILS.append(what)


def guard(what, fn):
    """fn() -> bool; an exception is a FAIL of that check, not a crash of the whole test."""
    try:
        check(bool(fn()), what)
    except Exception as e:
        check(False, "%s (%s: %s)" % (what, type(e).__name__, e))


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


sys.stdout, sys.stderr = Tee(REAL_OUT), Tee(REAL_ERR)
sys.path.insert(0, str(HERE))
import bridge_service as B  # noqa: E402

sys.path.insert(0, str(WEB))
ACC = B.ACCOUNTS
ACC.install_tools = lambda name: (200, {"installed": True, "message": "stub"})              # nothing may run the claude executable
ACC.auth_status = lambda name, max_age=60: {"loggedIn": not ACC.is_api(name)}
ACC._junction = staticmethod(lambda link, target: (Path(link).mkdir(parents=True, exist_ok=True), True)[1])      # no mklink in the test
for _n in ("sub2",):
    (HOME / ".claude-acc" / _n).mkdir(parents=True)
ACC.file.parent.mkdir(parents=True, exist_ok=True)
ACC.file.write_text(json.dumps({"active": "default", "relay": False, "accounts": [
    {"name": "sub2", "dir": str(HOME / ".claude-acc" / "sub2"), "kind": "sub"}]}), encoding="utf-8")

# ---------------------------------------------------------------- stub of the Anthropic API (records every request)
STUB = {"status": 200, "body": {"id": "msg_x", "type": "message"}, "seen": [], "redirect": False}


class StubApi(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            body = {}
        STUB["seen"].append({"path": self.path, "key_header": self.headers.get("x-api-key"), "max_tokens": body.get("max_tokens"),
                             "version": self.headers.get("anthropic-version")})
        raw = json.dumps(STUB["body"]).encode()
        self.send_response(STUB["status"])
        if STUB["redirect"]:
            self.send_header("Location", "http://127.0.0.1:%d/elsewhere" % STUB_PORT)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    do_GET = do_POST

    def log_message(self, fmt, *args):
        pass


stub = http.server.ThreadingHTTPServer(("127.0.0.1", STUB_PORT), StubApi)
threading.Thread(target=stub.serve_forever, daemon=True).start()
srv = B.ExclusiveServer(("127.0.0.1", PORT), B.Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()

HAVE_WEB = True
try:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import claude_bridge as CM
    app = FastAPI()
    app.include_router(CM.router)
    web = TestClient(app)
except ImportError as e:
    web, HAVE_WEB = None, False
    print("SKIPPED the proxy checks - %s (use the venv python that has fastapi and httpx)" % e)

RESPONSES = []                                          # (where, text) of every answer: scanned for the keys at the end
URLS = []


def bridge(path, body=None, raw=None):
    """-> (status, parsed JSON). raw: bytes sent as they are (broken JSON)."""
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request("http://127.0.0.1:%d%s" % (PORT, path), data=data, method="POST" if data is not None else "GET",
                                 headers={"X-Bridge-Token": B.BRIDGE_TOKEN, "Content-Type": "application/json"})
    URLS.append(path)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            code, text = r.status, r.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        code, text = e.code, e.read().decode("utf-8")
    RESPONSES.append(("bridge " + path, text))
    try:
        return code, json.loads(text)
    except ValueError:
        return code, {}


def proxy(path, body=None, method="post", **kw):
    URLS.append(path)
    r = getattr(web, method)(path, **({"json": body} if body is not None else {}), **kw)
    RESPONSES.append(("proxy %s %s" % (method, path), r.text))
    return r.status_code, (r.json() if r.headers.get("content-type", "").startswith("application/json") else {})


keyfile = ACC.key_file


def filekey(name):
    return keyfile(name).read_text(encoding="utf-8").strip()


def pieces(key, n=12):
    s = key[len("sk-ant-"):]
    return {s[i:i + n] for i in range(len(s) - n + 1)}


PIECES = set()
for _k in ALL_KEYS:
    PIECES |= pieces(_k)


def leaks(text):
    return [k[:14] for k in ALL_KEYS if k in text] + (["a 12-char piece"] if any(p in text for p in PIECES) else [])


# ---------------------------------------------------------------- 1. validate_key: boundary values and equivalence classes
sk = "sk-ant-"
ok_cases = {"minimum 20 characters": sk + "a" * 13, "400 characters (maximum)": sk + "a" * 393, "normal dummy key": KEY1, "underscore and hyphen": sk + "a_b-c_d-e_f-g_"}
for what, key in ok_cases.items():
    check(ACC.validate_key(key) is None, "validate_key accepts %s" % what)
bad_cases = [
    ("19 characters (one below the minimum)", sk + "a" * 12, "too short"),
    ("401 characters (one above the maximum)", sk + "a" * 394, "too long"),
    ("empty string", "", "empty"),
    ("None", None, "missing"), ("integer", 12, "missing"), ("list", [KEY1], "missing"), ("dict", {"k": KEY1}, "missing"), ("bytes", KEY1.encode(), "missing"),
    ("space inside", "sk-ant-test-0000 DUMMY-first-key-0001", "space or a line break"),
    ("trailing newline", KEY1 + "\n", "space or a line break"),
    ("leading space", " " + KEY1, "space or a line break"),
    ("tab inside", "sk-ant-test-0000\tDUMMY-first-key-0001", "space or a line break"),
    ("non-breaking space inside", "sk-ant-test-0000" + chr(160) + "DUMMY-first-key-0001", "space or a line break"),
    ("other provider prefix", "sk-proj-test-0000-DUMMY-first-key-0001", 'starts with'),
    ("prefix in capitals", "SK-ANT-test-0000-DUMMY-first-key-0001", 'starts with'),
    ("a bare word", "not-a-key", 'starts with'),
    ("exclamation mark", "sk-ant-test-0000-DUMMY-first-key!01", "not allowed"),
    ("slash", "sk-ant-test-0000/DUMMY-first-key-0001", "not allowed"),
    ("dot", "sk-ant-test-0000.DUMMY-first-key-0001", "not allowed"),
    ("non-ASCII letter", "sk-ant-test-0000-DUMMY-f" + chr(239) + "rst-key-0001", "not allowed"),
]
for what, key, word in bad_cases:
    msg = ACC.validate_key(key)
    clean = not isinstance(key, str) or not key or (key not in msg and not any(key[i:i + 12] in msg for i in range(max(0, len(key) - 11))))
    check(msg is not None and word in msg and clean, "validate_key refuses %s with a reason containing '%s' and not the key" % (what, word))
check(len(sk + "a" * 12) == 19 and len(sk + "a" * 13) == 20 and len(sk + "a" * 393) == 400 and len(sk + "a" * 394) == 401, "(sanity) the boundary keys are 19 / 20 / 400 / 401 characters long")

# ---------------------------------------------------------------- 2. add_api over the bridge
code, obj = bridge("/accounts/add_api", {"name": "paid1", "key": "not-a-key"})
check(code == 400 and obj.get("field") == "key" and "paid1" not in ACC.names(), "add_api with a bad key: 400, field=key, no account created")
code, obj = bridge("/accounts/add_api", {"name": "bad name!", "key": KEY1})
check(code == 400 and obj.get("field") == "name" and not (BR / "state" / "api_keys").exists(), "add_api with a bad name: 400, field=name, no key file or folder created")
for nm in ("default", "x" * 33, ""):
    code, obj = bridge("/accounts/add_api", {"name": nm, "key": KEY1})
    check(code == 400 and not (BR / "state" / "api_keys").exists(), "add_api with the name %r (reserved / 33 characters / empty): 400, nothing written" % (nm if len(nm) < 10 else nm[:5] + "..."))
code, obj = bridge("/accounts/add_api", {"name": "paid1", "key": KEY1})
check(code == 200 and obj.get("ok") and obj.get("kind") == "api" and obj.get("key_file") is True, "add_api creates the profile (kind api) and reports key_file true")
check(ACC.is_api("paid1") and filekey("paid1") == KEY1, "the key file holds the key (one line)")
check(not list((BR / "state" / "api_keys").glob("*.tmp")), "no .tmp file is left behind (temp file + atomic replace)")
check(not leaks(json.dumps(obj)) and "key" not in obj, "the add_api answer has no key")
check(obj.get("acl") in ("owner-only", "default") and (obj.get("acl") == "owner-only" or bool(obj.get("acl_note"))), "the answer says which ACL was applied (a note when it was not owner-only)")
if obj.get("acl") == "owner-only":
    out = subprocess.run(["icacls", str(keyfile("paid1"))], capture_output=True, text=True, timeout=20).stdout
    me = subprocess.run(["whoami"], capture_output=True, text=True, timeout=10).stdout.strip().lower()
    names = [m.lower() for m in re.findall(r"((?:NT AUTHORITY|BUILTIN|NT SERVICE)\\[\w ]+|[\w.-]+\\[\w.$-]+|Everyone):\(", out)]
    check(bool(names) and all(n == me or n.endswith("\\system") for n in names) and me in names,
          "icacls: only the current user and SYSTEM can open the key file (%d entries)" % len(names))
    check("everyone" not in out.lower() and "builtin\\users" not in out.lower() and "administrators" not in out.lower(), "icacls: no Everyone / Users / Administrators entry")
else:
    print("note: ACL not applied on this machine; the 'acl default + note' branch was checked instead")
code, obj = bridge("/accounts/add_api", {"name": "paid1", "key": KEY2})
check(code == 409 and filekey("paid1") == KEY1, "add_api with an existing name: 409 and the first key is untouched")
code, obj = bridge("/accounts?status=0")
rows = {r["name"]: r for r in obj.get("accounts", [])}
check(code == 200 and rows.get("paid1", {}).get("key_file") is True and rows["paid1"].get("api") is True and rows["paid1"].get("kind") == "api", "GET /accounts: the api account says key_file true")
check("key_file" not in rows.get("sub2", {"key_file": 1}) and "key_file" not in rows.get("default", {"key_file": 1}), "GET /accounts: subscription and default rows have no key_file field")
check(not any(k in json.dumps(rows["paid1"]) for k in ("sk-ant", "x-api-key")), "GET /accounts: no key material in the row")
code, obj = bridge("/accounts/add", {"name": "paid0", "kind": "api"})
check(code == 200 and obj.get("kind") == "api" and not keyfile("paid0").exists(), "an api profile can exist without a key file (Console login)")
rows = {r["name"]: r for r in bridge("/accounts?status=0")[1].get("accounts", [])}
check(rows["paid0"].get("key_file") is False, "...and the listing says key_file false for it")

# ---------------------------------------------------------------- 3. set / replace / remove (state transition: saved -> replaced -> removed -> removed again)
code, obj = bridge("/accounts/api_key/set", {"name": "paid1", "key": KEY2})
check(code == 409 and obj.get("has_key") is True and filekey("paid1") == KEY1, "negative control: set without replace on an account that has a key -> 409, file untouched")
code, obj = bridge("/accounts/api_key/set", {"name": "paid1", "key": KEY2, "replace": "true"})
check(code == 409 and filekey("paid1") == KEY1, "replace must be the JSON true: the string 'true' does not replace (409)")
code, obj = bridge("/accounts/api_key/set", {"name": "paid1", "key": KEY2, "replace": True})
check(code == 200 and obj.get("replaced") is True and filekey("paid1") == KEY2, "positive control: set with replace -> 200, replaced true, the file holds the new key")
check(not list((BR / "state" / "api_keys").glob("*.tmp")), "no .tmp file after the replace")
check(ACC.env("paid1").get("ANTHROPIC_API_KEY") == KEY2, "env() of the api profile carries the NEW key")
code, obj = bridge("/accounts/api_key/set", {"name": "paid1", "key": "oops", "replace": True})
check(code == 400 and obj.get("field") == "key" and filekey("paid1") == KEY2, "a bad replacement key: 400 and the old key stays")
code, obj = bridge("/accounts/api_key/set", {"name": "sub2", "key": KEY1})
check(code == 409 and not keyfile("sub2").exists(), "a subscription account cannot get a key: 409, no file")
code, obj = bridge("/accounts/api_key/set", {"name": "nope", "key": KEY1})
check(code == 404, "set for an unknown account: 404")
code, obj = bridge("/accounts/api_key/set", {"name": "../escape", "key": KEY1})
check(code == 404 and not (BR / "state" / "escape.key").exists(), "set with a path-like name: 404, nothing written outside the key folder")
code, obj = bridge("/accounts/api_key/remove", {"name": "sub2"})
check(code == 409, "remove on a subscription account: 409")
code, obj = bridge("/accounts/api_key/remove", {"name": "paid1"})
check(code == 200 and obj.get("key_file") is False and not keyfile("paid1").exists(), "remove deletes the key file")
code, obj = bridge("/accounts/api_key/remove", {"name": "paid1"})
check(code == 404, "remove again: 404 (no key file)")
code, obj = bridge("/accounts/api_key/set", {"name": "paid1", "key": KEY1})
check(code == 200 and obj.get("replaced") is False and filekey("paid1") == KEY1, "after the remove a first set needs no replace (replaced false)")
code, obj = bridge("/accounts/add_api", {"name": "paid3", "key": KEY3})
check(code == 200 and filekey("paid3") == KEY3, "a second api account with its own key")
code, obj = bridge("/accounts/remove", {"name": "paid3"})
check(code == 200 and "paid3" not in ACC.names() and not keyfile("paid3").exists(), "forgetting an api account also deletes its key file")

# ---------------------------------------------------------------- 4. env(): the key reaches only the console of its own api profile
code, obj = bridge("/accounts/kind", {"name": "sub2", "kind": "api"})
code, obj = bridge("/accounts/api_key/set", {"name": "sub2", "key": KEY3})
check(code == 200 and obj.get("replaced") is False and keyfile("sub2").exists(), "a profile marked API can get a key (first key: replaced false)")
e = ACC.env("sub2")
check(e.get("ANTHROPIC_API_KEY") == KEY3 and e.get("CLAUDE_CONFIG_DIR") == str(HOME / ".claude-acc" / "sub2"), "env(sub2) as an api profile: its own key and its own config dir")
code, obj = bridge("/accounts/kind", {"name": "sub2", "kind": "sub"})
check(code == 200 and obj.get("key_removed") is True and not keyfile("sub2").exists(),
      "kind api -> sub deletes the key file of that profile (a subscription profile keeps no API key on disk)")
code, obj = bridge("/accounts/kind", {"name": "paid1", "kind": "api"})
check(code == 200 and "key_removed" not in obj and filekey("paid1") == KEY1, "negative control: marking an api profile as api again keeps its key file")
e = ACC.env("sub2")
check("ANTHROPIC_API_KEY" not in e and "ANTHROPIC_AUTH_TOKEN" not in e, "negative control: marked subscription again -> its key file is ignored, the bridge's own global key is stripped as well")
for n in ("default", "paid0"):
    e = ACC.env(n)
    check("ANTHROPIC_API_KEY" not in e and "ANTHROPIC_AUTH_TOKEN" not in e, "env(%s): no ANTHROPIC_API_KEY / ANTHROPIC_AUTH_TOKEN although the bridge's own environment has both" % n)
e = ACC.env()
# the scratch user_home is not the OS user's home, so its .claude is exported (a plain claude would use the real profile otherwise)
check("ANTHROPIC_API_KEY" not in e and "ANTHROPIC_AUTH_TOKEN" not in e and e.get("CLAUDE_CONFIG_DIR") == str(ACC.default_dir),
      "env() of the active (default) profile: no key, config dir = the bridge's default profile folder")
check(os.environ.get("ANTHROPIC_API_KEY") == GLOBAL_KEY, "(sanity) the bridge's own environment really has the global fake key")
check(ACC.set_active("sub2")[0] == 200 and "ANTHROPIC_API_KEY" not in ACC.env() and ACC.env().get("CLAUDE_CONFIG_DIR") == str(HOME / ".claude-acc" / "sub2"),
      "env() of an active subscription profile: its config dir, no key")
ACC.set_active("default")
os.environ["BRIDGE_PASS_ENV_API_KEY"] = "1"
try:
    check(ACC.env("default").get("ANTHROPIC_API_KEY") == GLOBAL_KEY and ACC.env("default").get("ANTHROPIC_AUTH_TOKEN") == GLOBAL_TOKEN,
          "positive control: BRIDGE_PASS_ENV_API_KEY=1 -> the global key and token are passed on")
    check(ACC.env("paid1").get("ANTHROPIC_API_KEY") == KEY1, "BRIDGE_PASS_ENV_API_KEY=1: an api profile still gets its OWN key, not the global one")
    os.environ["BRIDGE_PASS_ENV_API_KEY"] = "0"
    check("ANTHROPIC_API_KEY" not in ACC.env("default"), "BRIDGE_PASS_ENV_API_KEY=0 is not on: the global key is stripped")
finally:
    os.environ.pop("BRIDGE_PASS_ENV_API_KEY", None)
check(ACC.env("paid1").get("ANTHROPIC_API_KEY") == KEY1, "env(paid1) with the key file: its own key (state after the switch tests)")
# a proxy URL / extra headers in the bridge's own environment must not receive the key of an api profile
ROUTE = {"ANTHROPIC_BASE_URL": "http://127.0.0.1:9/not-a-proxy", "ANTHROPIC_CUSTOM_HEADERS": "X-Test-Only: 1"}
os.environ.update(ROUTE)
try:
    e = ACC.env("paid1")
    check(not any(k in e for k in ROUTE) and e.get("ANTHROPIC_API_KEY") == KEY1,
          "negative control: env(api profile) has no ANTHROPIC_BASE_URL / ANTHROPIC_CUSTOM_HEADERS from the bridge's environment")
    e = ACC.env("paid0")
    check(not any(k in e for k in ROUTE), "env(api profile without a key file, Console login): routing variables removed as well")
    e = ACC.env("default")
    check(all(e.get(k) == v for k, v in ROUTE.items()), "positive control: a subscription session keeps the bridge's routing variables")
    os.environ["BRIDGE_PASS_ENV_API_KEY"] = "1"
    e = ACC.env("paid1")
    check(all(e.get(k) == v for k, v in ROUTE.items()), "BRIDGE_PASS_ENV_API_KEY=1: the routing variables are passed on to the api profile too")
finally:
    os.environ.pop("BRIDGE_PASS_ENV_API_KEY", None)
    for _k in ROUTE:
        os.environ.pop(_k, None)

# ---------------------------------------------------------------- 5. check key against the stub
ACC._check_last = -1e9
code, obj = bridge("/accounts/api_key/check", {"name": "paid0"})
check(code == 409 and not STUB["seen"], "check on an api account without a key file: 409, no request made")
code, obj = bridge("/accounts/api_key/check", {"name": "sub2"})
check(code == 409 and not STUB["seen"], "check on a subscription account: 409, no request made")
check(bridge("/accounts/api_key/check", {"name": "ghost"})[0] == 404, "check on an unknown account: 404")
ACC._check_last = -1e9


def do_check(status, body, name="paid1"):
    STUB.update(status=status, body=body)
    ACC._check_last = -1e9
    return bridge("/accounts/api_key/check", {"name": name})


code, obj = do_check(200, {"id": "msg_1"})
check(code == 200 and obj.get("result") == "ok" and obj.get("ok") is True and obj.get("paid_call") is True, "check: 200 from the API -> ok, marked as a paid call")
seen = STUB["seen"][-1]
check(len(STUB["seen"]) == 1 and seen["key_header"] == KEY1 and seen["max_tokens"] == 1 and seen["path"] == "/v1/messages" and seen["version"] == "2023-06-01",
      "exactly ONE request: path /v1/messages, x-api-key equals the stored key, max_tokens 1, anthropic-version header")
code, obj = do_check(401, {"type": "error", "error": {"type": "authentication_error", "message": "invalid x-api-key " + KEY1}})
check(code == 200 and obj.get("result") == "invalid" and not leaks(json.dumps(obj)) and "invalid x-api-key" not in json.dumps(obj), "check: 401 -> invalid; the API's message text (which echoes the key) is not passed on")
code, obj = do_check(400, {"type": "error", "error": {"type": "invalid_request_error", "message": "Your credit balance is too low to access the Anthropic API."}})
check(code == 200 and obj.get("result") == "no_credit" and obj.get("ok") is False, "check: 400 with 'credit balance' -> no_credit")
code, obj = do_check(400, {"type": "error", "error": {"type": "invalid_request_error", "message": "something else"}})
check(code == 200 and obj.get("result") == "error", "negative control: a 400 WITHOUT 'credit balance' is a plain error, not no_credit")
code, obj = do_check(429, {"type": "error", "error": {"type": "rate_limit_error", "message": "slow down"}})
check(code == 200 and obj.get("result") == "rate_limited", "check: 429 from the API -> rate_limited")
code, obj = do_check(403, {"type": "error", "error": {"type": "permission_error", "message": "no"}})
check(code == 200 and obj.get("result") == "forbidden", "check: 403 -> forbidden")
code, obj = do_check(500, {"type": "error", "error": {"type": "api_error", "message": "boom"}})
check(code == 200 and obj.get("result") == "error" and "500" in obj.get("message", "") and "boom" not in obj.get("message", ""), "check: 500 -> error with the HTTP code, not the API text")
STUB["status"] = 200
n0 = len(STUB["seen"])
code, obj = bridge("/accounts/api_key/check", {"name": "paid1"})
check(code == 429 and obj.get("retry_after") and len(STUB["seen"]) == n0, "a second check within 5 s: 429 with retry_after, no request made (each check is a paid call)")
STUB.update(status=302, redirect=True, body={})
ACC._check_last = -1e9
n0 = len(STUB["seen"])
code, obj = bridge("/accounts/api_key/check", {"name": "paid1"})
check(code == 200 and obj.get("result") == "error" and "302" in obj.get("message", "") and len(STUB["seen"]) == n0 + 1 and all(s["path"] == "/v1/messages" for s in STUB["seen"]),
      "a redirect is NOT followed: the key header went to the first URL only (no request to /elsewhere)")
STUB.update(status=200, redirect=False, body={"id": "x"})
# not a test stack: the override URL must be refused and nothing sent
n0 = len(STUB["seen"])
os.environ["BRIDGE_STUB_WINDOWS"] = "0"
ACC._check_last = -1e9
code, obj = bridge("/accounts/api_key/check", {"name": "paid1"})
check(code == 500 and "test stacks" in obj.get("error", "") and len(STUB["seen"]) == n0, "negative control: BRIDGE_API_CHECK_URL with BRIDGE_STUB_WINDOWS=0 -> 500, the stub received nothing")
os.environ.pop("BRIDGE_STUB_WINDOWS", None)
ACC._check_last = -1e9
code, obj = bridge("/accounts/api_key/check", {"name": "paid1"})
check(code == 500 and len(STUB["seen"]) == n0, "BRIDGE_STUB_WINDOWS unset: refused as well, the stub received nothing")
os.environ["BRIDGE_STUB_WINDOWS"] = "1"
ACC._check_last = -1e9
code, obj = bridge("/accounts/api_key/check", {"name": "paid1"})
check(code == 200 and obj.get("result") == "ok" and len(STUB["seen"]) == n0 + 1, "positive control: with BRIDGE_STUB_WINDOWS=1 the same call reaches the stub")
# https-only rule
CHECK_URL_OK = os.environ["BRIDGE_API_CHECK_URL"]
for bad_url in ("http://example.invalid/v1/messages", "http://127.0.0.1.evil.example/v1/messages", "ftp://127.0.0.1/v1/messages", "http://localhost:%d/v1/messages" % STUB_PORT):
    os.environ["BRIDGE_API_CHECK_URL"] = bad_url
    ACC._check_last = -1e9
    n1 = len(STUB["seen"])
    code, obj = bridge("/accounts/api_key/check", {"name": "paid1"})
    check(code == 500 and "https" in obj.get("error", "") and len(STUB["seen"]) == n1, "check URL %s is refused (only https or http://127.0.0.1): 500, no request" % bad_url.split("/v1")[0])
# unreachable: a closed loopback port
os.environ["BRIDGE_API_CHECK_URL"] = "http://127.0.0.1:%d/v1/messages" % free_port()
ACC._check_last = -1e9
code, obj = bridge("/accounts/api_key/check", {"name": "paid1"})
check(code == 200 and obj.get("result") == "unreachable" and obj.get("ok") is False and not leaks(json.dumps(obj)), "API not reachable (closed port): 200 result 'unreachable' (not a 5xx the proxy would retry), no key in the answer")
os.environ["BRIDGE_API_CHECK_URL"] = CHECK_URL_OK

# ---------------------------------------------------------------- 6. two writers of one key at once
errs = []


def writer(k):
    for _ in range(12):
        c_, o_ = ACC.set_key("paid1", k, True)
        if c_ != 200:
            errs.append((c_, o_.get("error")))


ths = [threading.Thread(target=writer, args=(k,)) for k in (KEY1, KEY2, KEY1, KEY2)]
[t.start() for t in ths]
[t.join() for t in ths]
check(not errs and filekey("paid1") in (KEY1, KEY2) and not list((BR / "state" / "api_keys").glob("*.tmp")), "boundary (many writers): 4 threads replacing one key 48 times: no error, one whole key, no .tmp (%s)" % errs[:2])
bridge("/accounts/api_key/set", {"name": "paid1", "key": KEY1, "replace": True})

# ---------------------------------------------------------------- 7. bad bodies: generic errors, no echo
code, obj = bridge("/accounts/api_key/set", raw=('{"name": "paid1", "key": "' + KEY2 + '"').encode())
check(code == 400 and obj.get("error") == "bad json", "broken JSON that contains a key: generic 400 'bad json'")
code, obj = bridge("/accounts/api_key/set", [KEY2])
check(code == 400, "a JSON list instead of an object: 400")
code, obj = bridge("/accounts/api_key/set", raw=b'"' + KEY2.encode() + b'"')
check(code == 400, "a JSON string instead of an object: 400")
code, obj = bridge("/accounts/add_api", raw=b'\xff\xfe' + KEY2.encode())
check(code == 400, "a body that is not UTF-8: 400")
code, obj = bridge("/accounts/api_key/set", {"name": "paid1", "key": 12345, "replace": True})
check(code == 400 and filekey("paid1") == KEY1, "a non-string key: 400, the file is untouched")
code, obj = bridge("/accounts/add_api", {"name": ["paid9"], "key": KEY2})
check(code in (400, 409) and "paid9" not in ACC.names(), "a name that is a list: refused, nothing created (%s)" % code)

# ---------------------------------------------------------------- 8. sign-in window request (stub: nothing opens)
code, obj = bridge("/accounts/paid1/login", {})
check(code == 200 and obj.get("stub") is True and obj.get("opened") is True and obj.get("ps"), "login request with BRIDGE_STUB_WINDOWS=1: 200, stub true, the command is returned, no window")
check("auth login --console" in obj.get("ps", "") and "ANTHROPIC" not in obj.get("ps", ""), "the api profile's command is `auth login --console` and carries no key variable")
code, obj = bridge("/accounts/paid1/login", {})
check(code == 429 and obj.get("retry_after"), "negative control: a second login request within 10 s -> 429")
ACC._login_last = -1e9
code, obj = bridge("/accounts/sub2/login", {})
check(code == 200 and obj.get("stub") is True and "--console" not in obj.get("ps", ""), "positive control: after the gap another profile (subscription) -> 200, no --console")
ACC._login_last = -1e9
code, obj = bridge("/accounts/nobody/login", {})
check(code == 404, "login for an unknown profile name: 404")
code, obj = bridge("/accounts/bad%20name/login", {})
check(code == 404, "login with a name that is not a valid profile name: 404")

# ---------------------------------------------------------------- 9. the web proxy
if HAVE_WEB:
    ACC._check_last = -1e9
    code, obj = proxy("/api/claude/bridge/accounts/api-add", {"name": "paid2", "key": KEY2})
    check(code == 200 and obj.get("key_file") is True and ACC.is_api("paid2") and filekey("paid2") == KEY2, "proxy: api-add creates the account and its key file")
    code, obj = proxy("/api/claude/bridge/accounts/api-add", {"name": "paid4", "key": "nope"})
    check(code == 400 and obj.get("field") == "key" and "paid4" not in ACC.names(), "proxy: a bad key -> 400 with the reason, nothing created")
    code, obj = proxy("/api/claude/bridge/accounts/api-key/set", {"name": "paid2", "key": KEY3})
    check(code == 409 and filekey("paid2") == KEY2, "proxy: set without replace -> 409 passed through (the body, not a generic error)")
    code, obj = proxy("/api/claude/bridge/accounts/api-key/set", {"name": "paid2", "key": KEY3, "replace": True})
    check(code == 200 and obj.get("replaced") is True and filekey("paid2") == KEY3, "proxy: set with replace")
    code, obj = proxy("/api/claude/bridge/accounts/api-key/set", {"name": "paid2", "key": 12345})
    check(code == 400, "proxy: a non-string key -> 400 from the bridge, not a pydantic 422 that would echo the body")
    code, obj = proxy("/api/claude/bridge/accounts/api-key/set", {"name": ["x"], "key": {"a": 1}, "replace": "maybe"})
    check(code in (400, 404, 409), "proxy: wrong types in every field -> a bridge answer, never a 422 echo (%s)" % code)
    ACC._check_last = -1e9
    STUB.update(status=200, body={"id": "ok"})
    n0 = len(STUB["seen"])
    code, obj = proxy("/api/claude/bridge/accounts/api-key/check", {"name": "paid2"})
    check(code == 200 and obj.get("result") == "ok" and STUB["seen"][-1]["key_header"] == KEY3 and len(STUB["seen"]) == n0 + 1, "proxy: check reaches the stub once with the stored key")
    ACC._check_last = -1e9
    n0 = len(STUB["seen"])
    os.environ["BRIDGE_API_CHECK_URL"] = "http://127.0.0.1:%d/v1/messages" % free_port()
    t0 = time.time()
    code, obj = proxy("/api/claude/bridge/accounts/api-key/check", {"name": "paid2"})
    os.environ["BRIDGE_API_CHECK_URL"] = CHECK_URL_OK
    check(code == 200 and obj.get("result") == "unreachable" and len(STUB["seen"]) == n0,     # a proxy retry would hit the 5 s check limiter and answer 429
          "proxy: unreachable API -> one answer 'unreachable' (no retry of the paid POST, no 429 from the limiter)")
    r = web.post("/api/claude/bridge/accounts/api-add", content=b'{"name": "x", "key": "' + KEY1.encode(), headers={"content-type": "application/json"})
    RESPONSES.append(("proxy bad json", r.text))
    check(r.status_code == 400 and not leaks(r.text), "proxy: broken JSON containing a key -> 400, not echoed")
    r = web.post("/api/claude/bridge/accounts/api-add", content=b'\xff' + KEY1.encode(), headers={"content-type": "application/json"})
    RESPONSES.append(("proxy non-utf8", r.text))
    check(r.status_code == 400 and not leaks(r.text), "proxy: a body that is not UTF-8 -> 400, not echoed")
    r = web.post("/api/claude/bridge/accounts/api-add", content=b'{"name": "x", "key": "' + b"A" * 9000 + b'"}', headers={"content-type": "application/json"})
    RESPONSES.append(("proxy big body", r.text))
    check(r.status_code == 413, "boundary: a body over 8000 bytes -> 413 (refused before it is read in full)")
    r = web.post("/api/claude/bridge/accounts/api-add", json=[KEY1])
    RESPONSES.append(("proxy list body", r.text))
    check(r.status_code == 400 and not leaks(r.text), "proxy: a JSON list body -> 400, not echoed")
    for method in ("get", "put", "delete", "patch"):
        r = getattr(web, method)("/api/claude/bridge/accounts/api-add?key=" + KEY1)
        URLS.append("/api/claude/bridge/accounts/api-add?[%s with a key in the query]" % method)
        RESPONSES.append(("proxy " + method, r.text))
        check(r.status_code in (404, 405) and not leaks(r.text), "proxy: %s with a key in the query string is refused (%d) and not echoed" % (method.upper(), r.status_code))
    r = web.get("/api/claude/bridge/accounts/api-key/set?key=" + KEY1 + "&name=paid2")
    RESPONSES.append(("proxy get key set", r.text))
    check(r.status_code in (404, 405) and filekey("paid2") == KEY3 and not leaks(r.text), "proxy: GET api-key/set with the key in the URL does nothing (%d)" % r.status_code)
    r = web.post("/api/claude/bridge/accounts/api-key/set?key=" + KEY1, json={"name": "paid2", "key": KEY2, "replace": True})
    RESPONSES.append(("proxy post with query key", r.text))
    check(r.status_code == 200 and filekey("paid2") == KEY2, "proxy: a key in the query string is ignored, only the JSON body counts")
    r = web.post("/api/claude/bridge/accounts/api-key/frob", json={"name": "paid2"})
    RESPONSES.append(("proxy frob", r.text))
    check(r.status_code == 404, "proxy: an unknown key operation -> 404")
    code, obj = proxy("/api/claude/bridge/accounts/api-key/remove", {"name": "paid2"})
    check(code == 200 and not keyfile("paid2").exists(), "proxy: remove")
    code, obj = proxy("/api/claude/bridge/accounts/api-key/remove", {"name": "paid2"})
    check(code == 404, "proxy: remove again -> 404 passed through")
    code, obj = proxy("/api/claude/bridge/settings?status=0", method="get")
    check(code == 200 and {a["name"] for a in obj.get("accounts", [])} >= {"default", "paid1", "paid2"}, "proxy: GET settings lists the accounts")
    ACC._login_last = -1e9
    code, obj = proxy("/api/claude/bridge/accounts/paid1/login", {})
    check(code == 200 and obj.get("stub") is True, "proxy: login request -> stub true (nothing opened)")
    code, obj = proxy("/api/claude/bridge/accounts/paid1/login", {})
    check(code == 429, "proxy: a second login request within 10 s -> 429 passed through")
    code, obj = proxy("/api/claude/bridge/accounts/no%20such/login", {})
    check(code == 404, "proxy: login with an invalid profile name -> 404")
    ACC._login_last = -1e9
    code, obj = proxy("/api/claude/bridge/accounts/nobody/login", {})
    check(code == 404, "proxy: login for an unknown profile -> 404")
    # routes of the same area that the page calls
    code, obj = proxy("/api/claude/bridge/accounts/active", {"name": "sub2"})
    check(code == 409 and obj.get("needs_confirm") is True and ACC.active_name() == "default", "proxy: common switch without confirm -> 409 needs_confirm, nothing changed")
    code, obj = proxy("/api/claude/bridge/accounts/active", {"name": "sub2", "confirm": True})
    check(code == 200 and obj.get("active") == "sub2" and ACC.active_name() == "sub2", "proxy: common switch with confirm -> 200")
    code, obj = proxy("/api/claude/bridge/accounts/active", {"name": "default", "confirm": True})
    check(code == 200 and ACC.active_name() == "default", "proxy: switch back (A -> B -> A)")
    code, obj = proxy("/api/claude/bridge/accounts/active", {"name": "paid1", "confirm": True})
    check(code == 409 and obj.get("api") is True and ACC.active_name() == "default", "proxy: an api profile as the common account -> 409")
    code, obj = proxy("/api/claude/bridge/accounts/frob", {"name": "x"})
    check(code == 404, "proxy: unknown accounts action -> 404")
    code, obj = proxy("/api/claude/bridge/session-account", {"session_id": "nope", "account": ""})
    check(code == 400, "proxy: session-account with a malformed id -> 400")
    code, obj = proxy("/api/claude/bridge/session-account", {"session_id": "local_00000000-0000-4000-8000-000000000000", "account": "paid1"})
    check(code == 409 or code == 404, "proxy: session-account for an unknown session is refused by the bridge (%s)" % code)
    code, obj = proxy("/api/claude/bridge/accounts-pins", method="get")
    check(code == 200 and set(obj) == {"sub", "api", "dangling"}, "proxy: accounts-pins -> {sub, api, dangling}")
    code, obj = proxy("/api/claude/bridge/accounts-stale", method="get")
    check(code == 200 and obj.get("stale") == [] and obj.get("active") == "default", "proxy: accounts-stale -> no stale console")
    code, obj = proxy("/api/claude/bridge/limits", method="get")
    check(code == 200 and {a["account"] for a in obj.get("accounts", [])} >= {"default", "paid1"} and all(a["has_data"] is False for a in obj["accounts"]),
          "proxy: limits lists every account, none has data (no rate_limit_event seen)")
    code, obj = proxy("/api/claude/bridge/limit-retry", method="get")
    check(code == 200, "proxy: limit-retry list answers 200")
    code, obj = proxy("/api/claude/bridge/session-account", {"account": "x"})
    check(code == 422, "proxy: a body without session_id -> 422 (a route that carries no key; key routes never answer 422)")
    # a TEST server (BRIDGE_SEND_ALLOW set) must not change accounts, keys, sign-ins or auto-continue (negative controls, state checked unchanged)
    CM._SEND_ALLOW = ["local_00000000-0000-4000-8000-0000000000aa"]
    try:
        n_stub, auto0, active0 = len(STUB["seen"]), B.limit_retry.auto_get()["enabled"], ACC.active_name()
        ACC._check_last = ACC._login_last = -1e9
        refused = [
            ("/api/claude/bridge/accounts/api-add", {"name": "paid9", "key": KEY2}),
            ("/api/claude/bridge/accounts/api-key/set", {"name": "paid1", "key": KEY2, "replace": True}),
            ("/api/claude/bridge/accounts/api-key/remove", {"name": "paid1"}),
            ("/api/claude/bridge/accounts/api-key/check", {"name": "paid1"}),
            ("/api/claude/bridge/accounts/kind", {"name": "paid1", "kind": "sub"}),
            ("/api/claude/bridge/accounts/active", {"name": "sub2", "confirm": True}),
            ("/api/claude/bridge/accounts/add", {"name": "paid9", "kind": "api"}),
            ("/api/claude/bridge/accounts/remove", {"name": "paid1"}),
            ("/api/claude/bridge/accounts/restart_running", {"name": ""}),
            ("/api/claude/bridge/accounts/paid1/login", {}),
            ("/api/claude/bridge/limit-retry/auto", {"enabled": not auto0}),
            ("/api/claude/bridge/session-account", {"session_id": "local_00000000-0000-4000-8000-0000000000aa", "account": "paid1", "confirm": True}),
        ]
        for path, body in refused:
            code, obj = proxy(path, body)
            check(code == 403, "test server: POST %s -> 403 (got %s)" % (path.replace("/api/claude/bridge", ""), code))
        check("paid9" not in ACC.names() and ACC.is_api("paid1") and filekey("paid1") == KEY1 and ACC.active_name() == active0
              and len(STUB["seen"]) == n_stub and B.limit_retry.auto_get()["enabled"] == auto0,
              "test server: nothing changed (no new account, paid1 still api with its key, active account, no paid check sent, auto switch)")
        code, obj = proxy("/api/claude/bridge/settings?status=0", method="get")
        check(code == 200, "positive control: a test server still reads the settings (GET)")
    finally:
        CM._SEND_ALLOW = []
    code, obj = proxy("/api/claude/bridge/accounts/kind", {"name": "sub2", "kind": "sub"})
    check(code == 200, "positive control: without BRIDGE_SEND_ALLOW the same accounts route works (kind -> 200)")

# the same read routes straight on the bridge
for p in ("/accounts/pins_summary", "/accounts/stale", "/limits", "/limit_retry"):
    code, obj = bridge(p)
    check(code == 200, "bridge: GET %s -> 200" % p)

# ---------------------------------------------------------------- 10. the key is nowhere else (secret-leak scan)
time.sleep(0.5)
logtext = LOG.getvalue()
check(not leaks(logtext), "no key (nor a 12-char piece of one) in anything the servers wrote to stdout / stderr (%d bytes; request log lines carry the path only)" % len(logtext))
bad = [(w, leaks(t)) for w, t in RESPONSES if leaks(t)]
check(not bad, "no key in any of the %d HTTP responses of the bridge and the proxy%s" % (len(RESPONSES), " -> %s" % bad[:2] if bad else ""))
check(len(RESPONSES) >= 90,"(sanity) the scan really covered many responses (%d)" % len(RESPONSES))
check(all(("sk-ant" not in u and "DUMMY" not in u and "key=" not in u) for u in URLS), "no key in any request URL the test sent (%d URLs)" % len(URLS))
logs = list((BR / "logs").glob("*")) if (BR / "logs").exists() else []
check(len(logs) >= 1 and any(p.stat().st_size > 0 for p in logs), "(sanity) the bridge wrote a log file under the scratch dir (%d file(s))" % len(logs))
hits, scanned = [], 0
holders = {}
for root, _dirs, files in os.walk(SCRATCH):
    for f in files:
        p = Path(root) / f
        try:
            data = p.read_bytes()
        except OSError:
            continue
        scanned += 1
        text = data.decode("utf-8", "replace")
        in_keydir = p.suffix == ".key" and p.parent.name == "api_keys"
        if in_keydir:
            holders[p.stem] = text.strip()
            if any(k in text for k in (GLOBAL_KEY, GLOBAL_TOKEN)):
                hits.append("global key in %s" % p.name)
            continue
        found = leaks(text)
        if found:
            hits.append("%s in %s" % (found, p.relative_to(SCRATCH)))
check(scanned >= 5 and not hits, "no key in any of the %d files under the scratch dir except key files%s" % (scanned, " -> " + "; ".join(hits[:4]) if hits else ""))
check(all(v in (KEY1, KEY2, KEY3) for v in holders.values()) and holders.get("paid1") == KEY1 and "paid2" not in holders and "paid3" not in holders,
      "the key files left are exactly the expected ones, each with its own key: %s" % sorted(holders))
check(not list((BR / "state" / "api_keys").glob("*.tmp")), "no .tmp key file left at the end")

srv.shutdown()
stub.shutdown()
sys.stdout, sys.stderr = REAL_OUT, REAL_ERR
print("\n%d checks, %d failed" % (TOTAL[0], len(FAILS)))
sys.exit(1 if FAILS else 0)
