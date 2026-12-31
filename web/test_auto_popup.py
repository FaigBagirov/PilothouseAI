"""The notice "Automatic behaviours are on" of the Claude page: server list (web/autobehav.py + GET /api/claude/bridge/auto-behaviours)
and the page logic (claude_live.html).

Basis: the owner's decision (24.11): a popup warns about every automatic behaviour that is on, lists one sentence and the switch-off key
for each, is acknowledged per exact list (hash in localStorage), shows again when the list changes, can be re-opened from the "..." menu,
and the list is never served without login when the login is on.

Method (equivalence classes, positive / negative controls, state-transition testing of the acknowledgement):
  1. Unit, autobehav.items / digest:
     1a everything on (bridge answer with every behaviour on, data_saver auto) -> all 5 items, fixed order, each with text and off-key;
     1b everything off (permission manual, auto-continue off, switch not allowed, take-over off, data_saver off) -> empty list;
     1c boundary: switch allowed but mode manual, or mode auto but not allowed -> no spawn item; data_saver "on" (not automatic) -> no item;
        an unreadable part (None / missing) is NOT shown as off: unreadable() names it (the endpoint then marks the list partial);
     1d bridge not reachable (None) -> only what the web server knows (data_saver), unreadable() = the bridge;
     1f per-session auto mode with permission_default manual: 0 -> no item, N -> one item naming N (hash changes with N); with
        permission_default auto the per-session count adds nothing (the default item already covers it);
     1e digest: same list -> same hash; one behaviour switched off -> another hash; another quiet time (text changes) -> another hash.
  2. REAL server process (web/server.py) with a fake bridge on a free loopback port:
     2a login ON, no token -> 401 (negative control); 2b login ON, with the token from /api/auth/login -> 200, items + hash, partial false;
     2c the endpoint is not in the public no-login status answer (/api/status has no "items");
     2d bridge down (closed port) -> 200, partial true; 2e the bridge answers with one part unreadable (None) -> partial true, named.
  3. Page logic in node with a minimal fake DOM (the script block of claude_live.html between the AB markers):
     3a fresh device + non-empty list -> dialog opens; 3b "I understand" stores the hash, a reload with the same list -> no dialog;
     3c the list changes (new hash) -> dialog opens again; 3d partial list -> no dialog; 3e empty list -> no dialog;
     3f a server string with markup is set as text (no element is created from it); 3g the menu item re-opens it although acknowledged;
     3h "How to turn off" shows the off-keys; 3i retry after a partial first load: no new request before the gap, a successful poll
     after the gap asks again and shows the full list; at most AB_MAX_TRIES retries; after the last partial try the known part is shown
     once with the "Could not read" note and "I understand" stores nothing; pollOk calls abRetrySoon.
  4. Static: dialog markup present, menu item present, phone width: the box is min(560px, 100%) wide and the buttons wrap.

Usage:  python web/test_auto_popup.py <empty temp dir>     (needs requirements.txt; node for part 3, skipped when missing)
"""
import http.client, http.server, json, os, re, shutil, socket, subprocess, sys, threading, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import autobehav  # noqa: E402

tmp = Path(sys.argv[1]).resolve()
shutil.rmtree(tmp, ignore_errors=True); tmp.mkdir(parents=True)
fails, passed = [], 0
PASSWORD = "correct-horse-test-only-5b2d"


def check(cond, what):
    global passed
    if cond:
        passed += 1; print("ok   ", what)
    else:
        fails.append(what); print("FAIL ", what)


ALL_ON = {"permission_default": "auto", "auto_idle_s": 60, "spawn_auto_allowed": True, "spawn_cap": 5, "console_auto": True,
          "spawn_mode": "auto", "limit_auto_continue": True, "perm_auto_sessions": 3}
ALL_OFF = {"permission_default": "manual", "auto_idle_s": 60, "spawn_auto_allowed": False, "spawn_cap": 5, "console_auto": False,
           "spawn_mode": "manual", "limit_auto_continue": False, "perm_auto_sessions": 0}

# ---------------------------------------------------------------- 1. unit
lst = autobehav.items(ALL_ON, "auto")
check([x["id"] for x in lst] == ["permission_auto", "limit_auto_continue", "spawn_auto", "console_auto", "data_saver_auto"], "1a all on -> 5 items in fixed order")
check(all(x["text"] and x["off"] for x in lst), "1a every item has a sentence and a switch-off hint")
check("permission_default" in lst[0]["off"] and "limit_auto_continue" in lst[1]["off"] and "spawn_auto_allowed" in lst[2]["off"]
      and "[console] auto" in lst[3]["off"] and "data_saver" in lst[4]["off"], "1a each hint names its config key")
check(all(ord(ch) < 128 for x in lst for ch in x["text"] + x["off"]), "1a texts are plain ASCII")
check(autobehav.items(ALL_OFF, "off") == [], "1b everything off -> empty list")
# review L6: two behaviours that act without a click were missing from the notice
check("child_account_inherit" in [x["id"] for x in autobehav.items(dict(ALL_OFF, session_account_tool=True), "off")], "1b2 account inheritance by child sessions is listed (when the interface tools exist)")
check(autobehav.items(ALL_OFF, "off", False, True)[0]["id"] == "models_from_docs" and "24 hours" in autobehav.items(ALL_OFF, "off", False, True)[0]["text"], "1b2 docs model list listed when enabled")
check(not any(x["id"] == "models_from_docs" for x in autobehav.items(ALL_ON, "auto")), "1b2 docs model list not listed when off (default)")
check(not [x for x in autobehav.items(dict(ALL_OFF, spawn_auto_allowed=True, spawn_mode="manual"), "off")], "1c switch allowed, mode manual -> nothing")
check(not [x for x in autobehav.items(dict(ALL_OFF, spawn_auto_allowed=False, spawn_mode="auto"), "off")], "1c mode auto but not allowed -> nothing")
check(autobehav.items(ALL_OFF, "on") == [], "1c data_saver on (fixed, not automatic) -> nothing")
check(autobehav.unreadable(ALL_ON) == [] and autobehav.unreadable(ALL_OFF) == [], "1c every part readable -> nothing unknown")
check(autobehav.unreadable(dict(ALL_OFF, limit_auto_continue=None)) == ["auto-continue after a usage limit"],
      "1c unreadable part (None) -> named as unknown, not taken as off")
_old = dict(ALL_OFF); _old.pop("perm_auto_sessions")
check(autobehav.unreadable(_old) == ["the per-session permission modes"], "1c a part missing from the answer (older bridge) -> unknown")
check([x["id"] for x in autobehav.items(None, "auto")] == ["data_saver_auto"] and autobehav.unreadable(None) == ["the bridge (not reachable)"],
      "1d bridge not reachable -> only data_saver, the bridge named as unknown")
p0 = autobehav.items(dict(ALL_OFF, perm_auto_sessions=0), "off")
p1 = autobehav.items(dict(ALL_OFF, perm_auto_sessions=1), "off")
p2 = autobehav.items(dict(ALL_OFF, perm_auto_sessions=2), "off")
check(p0 == [] and [x["id"] for x in p1] == ["permission_auto_sessions"] and p1[0]["text"].startswith("1 session is ")
      and p2[0]["text"].startswith("2 sessions are "), "1f manual default: 0 -> nothing, 1 / 2 sessions in auto mode -> one item with the count")
check(autobehav.digest(p1) != autobehav.digest(p2), "1f the count is in the hash (another session switched to auto -> shown again)")
check("permission_auto_sessions" not in [x["id"] for x in autobehav.items(ALL_ON, "auto")], "1f auto default: no separate per-session item")
check(autobehav.items(dict(ALL_OFF, permission_default=None, perm_auto_sessions=2), "off") == []
      and "the permission mode" in autobehav.unreadable(dict(ALL_OFF, permission_default=None)), "1f unknown default: no permission item, named as unknown")
g_on = autobehav.items(dict(ALL_OFF, session_account_tool=True), "off")
check([x["id"] for x in g_on] == ["session_account_tool", "child_account_inherit"] and "set_session_account" in g_on[0]["text"] and g_on[0]["off"],
      "1g two or more account profiles (session_account_tool true) -> the tool item, then the inheritance item; false or missing -> nothing")
check(autobehav.items(dict(ALL_OFF, session_account_tool=False), "off") == [] and "session_account_tool" not in [x["id"] for x in autobehav.items(ALL_ON, "auto")],
      "1g tool flag false or missing (older bridge) -> no item")
d_on = autobehav.items(dict(ALL_OFF, duplicate_login_guard=True), "off")
check([x["id"] for x in d_on] == ["duplicate_login_guard"] and "signs that profile" in d_on[0]["text"] and d_on[0]["off"]
      and autobehav.items(dict(ALL_OFF, duplicate_login_guard=False), "off") == [] and "duplicate_login_guard" not in [x["id"] for x in autobehav.items(ALL_ON, "auto")],
      "1h two or more named subscription profiles (duplicate_login_guard true) -> one item; false or missing -> nothing")
w_on = autobehav.items(dict(ALL_OFF, login_watch=True), "off")
check([x["id"] for x in w_on] == ["login_watch"] and "push notification" in w_on[0]["text"] and w_on[0]["off"]
      and autobehav.items(dict(ALL_OFF, login_watch=False), "off") == [] and autobehav.items(ALL_OFF, "off") == [],
      "1i login watch true -> one item (banner + push); false or missing -> nothing")
m_on = autobehav.items(dict(ALL_OFF, account_move_pending=2), "off")
check([x["id"] for x in m_on] == ["account_move_pending"] and "2 running sessions" in m_on[0]["text"]
      and autobehav.items(dict(ALL_OFF, account_move_pending=0), "off") == [] and m_on[0]["text"] != autobehav.items(dict(ALL_OFF, account_move_pending=3), "off")[0]["text"],
      "1j sessions waiting after Move ALL -> one item with the count (the notice shows again when it changes); 0 or missing -> nothing")
h1 = autobehav.digest(autobehav.items(ALL_ON, "auto"))
check(h1 == autobehav.digest(autobehav.items(dict(ALL_ON), "auto")) and re.fullmatch(r"[0-9a-f]{16}", h1), "1e same list -> same 16-hex hash")
check(h1 != autobehav.digest(autobehav.items(dict(ALL_ON, limit_auto_continue=False), "auto")), "1e one behaviour off -> another hash")
check(h1 != autobehav.digest(autobehav.items(dict(ALL_ON, auto_idle_s=90), "auto")), "1e another quiet time -> another hash")
check("after 0 seconds" in autobehav.items(dict(ALL_ON, auto_idle_s=0), "auto")[3]["text"]
      and "after 60 seconds" in autobehav.items(dict(ALL_ON, auto_idle_s="x"), "auto")[3]["text"], "1e quiet time 0 stays 0; not a number -> 60")
check(autobehav.digest([]) != h1, "1e empty list has its own hash")


# ---------------------------------------------------------------- 2. real server + fake bridge
def free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p


class FakeBridge(http.server.BaseHTTPRequestHandler):
    state = dict(ALL_ON, spawn_mode="manual", console_auto=False)

    def do_GET(self):
        body = json.dumps(self.state if self.path == "/auto_behaviours" else {}).encode()
        self.send_response(200 if self.path == "/auto_behaviours" else 404)
        self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(body)))
        self.end_headers(); self.wfile.write(body)

    def log_message(self, *a):
        pass


def call(port, path, token=None, body=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    try:
        h = {"Host": "127.0.0.1:%d" % port}
        if token:
            h["Authorization"] = "Bearer " + token
        data = json.dumps(body).encode() if body is not None else None
        if data is not None:
            h["Content-Type"] = "application/json"
        c.request("POST" if data is not None else "GET", path, data, h)
        r = c.getresponse()
        raw = r.read()
        try:
            return r.status, json.loads(raw.decode("utf-8"))
        except Exception:
            return r.status, {}
    except Exception:
        return 0, {}
    finally:
        c.close()


PREFIXES = ("WEB_", "CLAUDE_", "BRIDGE_", "LITELLM_", "PUSH_", "FORWARDED_")


class Server:
    def __init__(self, name, bridge_port):
        self.port = free_port()
        d = tmp / name; d.mkdir()
        tok = d / "bridge_token.key"; tok.write_text("test-token", encoding="utf-8")
        e = {k: v for k, v in os.environ.items() if not k.startswith(PREFIXES)}
        e.update({"WEB_SIMPLE_DATA_DIR": str(d), "WEB_SIMPLE_WORKDIR": str(d), "WEB_SIMPLE_2FA_FILE": str(d / "auth_2fa.json"),
                  "BRIDGE_DIR": str(d / "bridge"), "BRIDGE_USER_HOME": str(d / "home"), "CLAUDE_HOME": str(d / "home" / ".claude"),
                  "CLAUDE_BRIDGE_URL": "http://127.0.0.1:%d" % bridge_port, "CLAUDE_BRIDGE_TOKEN_FILE": str(tok),
                  "LITELLM_PROXY_URL": "http://127.0.0.1:%d/v1" % free_port(),
                  "PUSH_VAPID_FILE": str(d / "push_vapid.json"), "PUSH_SUBS_FILE": str(d / "push_subs.json"),
                  "CLAUDE_BRIDGE_UPLOADS": str(d / "uploads"), "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1",
                  "WEB_HOST": "127.0.0.1", "WEB_PORT": str(self.port), "WEB_SIMPLE_AUTH_ENABLED": "1", "WEB_SIMPLE_PASSWORD": PASSWORD,
                  "WEB_DATA_SAVER": "auto"})
        self.logf = open(d / "server.log", "wb")
        self.p = subprocess.Popen([sys.executable, "server.py"], cwd=str(HERE), env=e, stdout=self.logf, stderr=subprocess.STDOUT)

    def __enter__(self):
        for _ in range(120):
            if self.p.poll() is not None or call(self.port, "/api/status")[0]:
                break
            time.sleep(0.5)
        return self

    def __exit__(self, *a):
        self.p.terminate()
        try:
            self.p.wait(timeout=15)
        except subprocess.TimeoutExpired:
            self.p.kill()
        self.logf.close()


try:
    import fastapi, uvicorn  # noqa: F401
except ImportError as e:
    print("SKIP  server part: missing dependency (%s)" % e)
    fastapi = None

if fastapi is not None:
    bport = free_port()
    fb = http.server.ThreadingHTTPServer(("127.0.0.1", bport), FakeBridge)
    threading.Thread(target=fb.serve_forever, daemon=True).start()
    EP = "/api/claude/bridge/auto-behaviours"
    try:
        with Server("srv", bport) as s:
            code, _ = call(s.port, EP)
            check(code == 401, "2a login on, no token -> 401 (got %s)" % code)
            code, j = call(s.port, "/api/auth/login", body={"password": PASSWORD})
            token = j.get("token") if code == 200 else None
            check(bool(token), "login with the test password gives a token (got %s)" % code)
            code, j = call(s.port, EP, token)
            ids = [x.get("id") for x in j.get("items", [])]
            check(code == 200 and ids == ["permission_auto", "limit_auto_continue", "data_saver_auto"] and j.get("partial") is False
                  and j.get("unknown") == [], "2b login on + token -> 200, the ON items of the bridge state + data_saver, partial false (%s %s)" % (code, ids))
            check(j.get("hash") == autobehav.digest(j.get("items", [])), "2b hash = digest of the served list")
            code, st = call(s.port, "/api/status")
            check(code == 200 and "items" not in st and "permission_auto" not in json.dumps(st), "2c public /api/status does not carry the list")
            FakeBridge.state = dict(FakeBridge.state, limit_auto_continue=None)
            code, j = call(s.port, EP, token)
            check(code == 200 and j.get("partial") is True and j.get("unknown") == ["auto-continue after a usage limit"]
                  and "limit_auto_continue" not in [x.get("id") for x in j.get("items", [])], "2e one part unreadable -> partial true, named (%s)" % j.get("unknown"))
            fb.shutdown(); fb.server_close()
            code, j = call(s.port, EP, token)
            check(code == 200 and j.get("partial") is True and [x.get("id") for x in j.get("items", [])] == ["data_saver_auto"]
                  and j.get("unknown") == ["the bridge (not reachable)"],
                  "2d bridge down -> 200, partial true, only data_saver (%s %s)" % (code, j))
    finally:
        try:
            fb.server_close()
        except Exception:
            pass

# ---------------------------------------------------------------- 3. page logic in node
page = (HERE / "claude_live.html").read_text(encoding="utf-8")
m = re.search(r"\n(  var AB = \{.*?)\n  // Background polls", page, re.S)
check(bool(m), "3 the AB block is found in claude_live.html")
block = m.group(1) if m else ""
check("innerHTML" not in block and "insertAdjacentHTML" not in block, "3 the AB block never writes HTML")
NODE = shutil.which("node")
if m and NODE:
    harness = r'''
var store = {}, els = {}, created = 0, timers = [];
function El(id) { this.id = id; this.children = []; this.style = {}; this._t = ""; this.cls = {}; this.handlers = {};
  var me = this; this.classList = { add: function (c) { me.cls[c] = 1; }, remove: function (c) { delete me.cls[c]; }, contains: function (c) { return !!me.cls[c]; } }; }
Object.defineProperty(El.prototype, "textContent", { get: function () { return this._t + this.children.map(function (c) { return c.textContent; }).join("|"); },
  set: function (v) { this._t = String(v); this.children = []; } });
El.prototype.appendChild = function (c) { this.children.push(c); return c; };
El.prototype.addEventListener = function (k, f) { this.handlers[k] = f; };
El.prototype.setAttribute = function () {};
El.prototype.focus = function () {};
var document = { getElementById: function (id) { return els[id] || (els[id] = new El(id)); },
                 createElement: function (t) { created++; var e = new El(""); e.tag = t; return e; } };
var UX = { get: function (k) { return k in store ? store[k] : null; }, set: function (k, v) { store[k] = String(v); }, toast: function () {} };
var answer = null, calls = 0, NOW = 1000000;
Date.now = function () { return NOW; };
function api(p) { calls++; return Promise.resolve(JSON.parse(JSON.stringify(answer))); }
function tick() { return new Promise(function (r) { r(); }).then(function () {}).then(function () {}); }
function setTimeout(f) { timers.push(f); }
var BLOCK_HERE;
function isOpen() { return document.getElementById("abDialog").classList.contains("open"); }
function reset() { document.getElementById("abDialog").classList.remove("open"); }
var out = {};
var A = { items: [{ id: "x", text: "<img src=x onerror=alert(1)>", off: "[k] a = 1" }], hash: "h1", partial: false };
(async function () {
  answer = A; await abLoad(false); out.a = isOpen();
  var li = document.getElementById("abList").children[0];
  out.f = !!li && li.children.length === 1 && li.children[0].tag === "div" && li.children[0]._t === "<img src=x onerror=alert(1)>";
  document.getElementById("abHow").onclick(); out.h = document.getElementById("abList").textContent.indexOf("Turn off: [k] a = 1") >= 0;
  document.getElementById("abOk").onclick(); out.b_store = store.ux_auto_ack === "h1" && !isOpen();
  await abLoad(false); out.b = !isOpen();
  answer = { items: A.items, hash: "h2", partial: false }; await abLoad(false); out.c = isOpen(); reset();
  answer = { items: A.items, hash: "h3", partial: true }; await abLoad(false); out.d = !isOpen();
  answer = { items: [], hash: "h4", partial: false }; await abLoad(false); out.e = !isOpen();
  answer = { items: A.items, hash: "h1", partial: false }; store.ux_auto_ack = "h1";
  document.getElementById("mmAutoB").onclick(); await new Promise(function (r) { r(); }); await null; await null; out.g = isOpen(); reset();
  // 3i retry after a partial first load
  store = {}; AB.tries = 0; AB.need = false; AB.shownPartial = false; AB.last = NOW;
  answer = { items: A.items, hash: "p1", partial: true, unknown: ["the bridge (not reachable)"] }; await abLoad(false);
  out.i_partial_hidden = !isOpen() && AB.need === true;
  var c0 = calls; NOW += 5000; abRetrySoon(); await tick(); out.i_gap = calls === c0;
  answer = { items: A.items, hash: "f1", partial: false, unknown: [] };
  NOW += 20000; abRetrySoon(); await tick(); await tick(); out.i_retry_full = calls === c0 + 1 && isOpen() && AB.need === false; reset();
  store = {}; AB.tries = 0; AB.need = true; AB.shownPartial = false;
  answer = { items: A.items, hash: "p2", partial: true, unknown: ["auto-continue after a usage limit"] };
  var opened = [];
  for (var k = 0; k < 8; k++) { NOW += 21000; abRetrySoon(); await tick(); await tick(); opened.push(isOpen()); reset(); }
  out.i_bounded = AB.tries === 5 && calls === c0 + 1 + 5;
  out.i_last_shows = opened.filter(function (x) { return x; }).length === 1 && opened[4] === true;
  answer = { items: A.items, hash: "p2", partial: true, unknown: ["auto-continue after a usage limit"] }; await abLoad(true);
  out.i_note = document.getElementById("abPartial")._t.indexOf("Could not read: auto-continue after a usage limit") === 0;
  document.getElementById("abOk").onclick(); out.i_no_ack = !("ux_auto_ack" in store);
  console.log("RES=" + JSON.stringify(out));
})();
'''.replace("var BLOCK_HERE;", block)
    js = tmp / "ab_harness.js"; js.write_text(harness, encoding="utf-8")
    p = subprocess.run([NODE, str(js)], capture_output=True, text=True, timeout=60)
    res = {}
    for line in p.stdout.splitlines():
        if line.startswith("RES="):
            res = json.loads(line[4:])
    if not res:
        print(p.stdout[-500:], p.stderr[-800:])
    check(res.get("a") is True, "3a fresh device + non-empty list -> dialog opens")
    check(res.get("b_store") is True and res.get("b") is True, "3b I understand stores the hash; same list again -> no dialog")
    check(res.get("c") is True, "3c the list changed (new hash) -> dialog again")
    check(res.get("d") is True, "3d partial list -> no dialog")
    check(res.get("e") is True, "3e empty list -> no dialog")
    check(res.get("f") is True, "3f server text with markup is set as plain text")
    check(res.get("g") is True, "3g the menu item re-opens the notice although acknowledged")
    check(res.get("h") is True, "3h How to turn off shows the off-keys")
    check(res.get("i_partial_hidden") is True, "3i partial first load -> no dialog, a retry is due")
    check(res.get("i_gap") is True, "3i a successful poll within the gap does not ask again")
    check(res.get("i_retry_full") is True, "3i a successful poll after the gap asks again; the full list opens the dialog")
    check(res.get("i_bounded") is True, "3i at most 5 retries while the answer stays partial")
    check(res.get("i_last_shows") is True, "3i after the last partial retry the known part is shown once")
    check(res.get("i_note") is True, "3i the note names what could not be read")
    check(res.get("i_no_ack") is True, "3i I understand on a partial list stores no acknowledgement")
elif not NODE:
    print("SKIP  part 3: node not found")
check(re.search(r"function pollOk\(k\) \{[^}]*abRetrySoon\(\)", page) is not None, "3i every successful poll (pollOk) triggers abRetrySoon")

# ---------------------------------------------------------------- 4. static
check('id="abDialog" role="dialog"' in page and "Automatic behaviours are on" in page and ">I understand<" in page and ">How to turn off<" in page,
      "4 dialog markup with title and both buttons")
check('id="mmAutoB" role="menuitem"' in page, "4 menu item Automatic behaviours")
check(re.search(r"#abBox \{ width: min\(560px, 100%\);", page) and re.search(r"#abBtns \{[^}]*flex-wrap: wrap", page) and "#abList {" in page
      and "overflow-wrap: anywhere" in page, "4 phone width: box min(560px, 100%), buttons wrap, long keys break")

print("\n%d passed, %d failed" % (passed, len(fails)))
sys.exit(1 if fails else 0)
