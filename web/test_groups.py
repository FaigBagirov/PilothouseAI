"""Session groups of the pages: saved group order with a revision (two tabs never overwrite each other), the page's group choice and its
rule against the app's group, group renames that keep the old names (aliases), the "working" quiet flag, and the free chat's groups.

Usage:  python web/test_groups.py <empty temp dir>     (needs requirements.txt: fastapi, httpx, uvicorn, authlib; SYNTHETIC data only)

Methods (each check names its expected value; no thresholds of my own):
  1. metafile name helpers (find_group, add_group_alias, claim_group_names): equivalence classes of the looked-up name (current name, other
     case / spacing, a title override, an old name of an own group, an old name of an app group, unknown, empty) and the priority rule
     "a group called X now beats another group's old name X"; boundary: renaming back and forth never duplicates an alias.
  2. /api/claude/bridge/prefs (in-process, fastapi TestClient): state transitions of two tabs - tab A saves on revision r, tab B saves on
     the stale r -> 409 with A's order (negative control: A's order is still stored), B re-applies on the fresh revision -> 200; a save
     that changes nothing keeps the revision; boundary values of the list: 201 ids -> 200 kept, an id of 81 characters -> cut to 80,
     duplicates kept once.
  3. /api/claude/bridge/meta/{id}: place (group_by = page, group_app = the app's group at that time), unplace removes all markers,
     group_name equal to an OLD name goes into the renamed group (no new group), an unknown group_name makes one own group;
     negative controls: a malformed session id and a malformed group id -> 400, an unknown group id -> 404, nothing written.
  4. /api/claude/bridge/group/{id}: own group rename keeps the old name in aliases; an app group rename stores a title override and the
     app's name in group_aliases; renaming another group to an old name takes that name away from the first group; negative controls:
     empty name of an own group -> 400, unknown group -> 404, malformed id -> 400.
  5. /api/claude/bridge/sessions (bridge answer and app groups replaced by synthetic ones): the page's choice wins while the app's group is
     unchanged; once the app's group differs from the one stored with the choice the app wins and the stale choice is removed from the
     file; work_quiet is true only for a working session that was opened after its turn began (negative controls: opened before,
     not working).
  6. Protection: a cross-origin request to the router is refused (403); with login on, the real server refuses the new / changed routes
     without a token (401) - negative controls; with a token the free chat's /api/chat-meta follows the same revision rule as the prefs
     (stale base_rev -> 409 with the current state, the stored state unchanged; the last-seen times survive a save).
Basis: the contracts in web/claude_bridge.py (_prefs_put, api_meta_put, api_group_rename, _apply_meta), web/server.py (put_chat_meta)
and web/metafile.py (find_group, add_group_alias, claim_group_names).
"""
import asyncio, json, os, shutil, socket, subprocess, sys, time, urllib.request, urllib.error
from pathlib import Path

HERE = Path(__file__).resolve().parent
if len(sys.argv) < 2:
    sys.exit("usage: test_groups.py <temp dir>")
tmp = Path(sys.argv[1]).resolve()
shutil.rmtree(tmp, ignore_errors=True); tmp.mkdir(parents=True)
os.environ["WEB_SIMPLE_DATA_DIR"] = str(tmp / "data")
(tmp / "data").mkdir()
os.environ["CLAUDE_BRIDGE_TOKEN_FILE"] = str(tmp / "token.key")
os.environ["BRIDGE_USER_HOME"] = str(tmp / "home")
os.environ["CLAUDE_APP_DATA"] = str(tmp / "app")
os.environ["CLAUDE_BRIDGE_URL"] = "http://127.0.0.1:9"
sys.path.insert(0, str(HERE))
import metafile  # noqa: E402

fails, passed = [], 0


def check(cond, what, extra=""):
    global passed
    if cond:
        passed += 1; print("ok   " + what)
    else:
        fails.append(what); print("FAIL " + what + ("  " + str(extra)[:400] if extra != "" else ""))


# ---------------- 1. metafile name helpers ----------------
cands = [{"id": "a", "name": "Alpha", "aliases": ["Beta"]}, {"id": "b", "name": "Beta"}, {"id": "c", "name": "Gamma"}]
check(metafile.find_group(cands, "alpha")["id"] == "a", "find_group: current name, case-insensitive")
check(metafile.find_group(cands, "  BETA ")["id"] == "b", "find_group: a group called X now beats another group's old name X")
check(metafile.find_group(cands, "Delta") is None and metafile.find_group(cands, "") is None, "find_group: unknown / empty name -> None")
check(metafile.find_group(cands, "omega", group_aliases={"c": ["Omega"]})["id"] == "c", "find_group: old name of an app group (group_aliases)")
check(metafile.find_group(cands, "Zeta", titles={"c": "Zeta"})["id"] == "c", "find_group: title override")
check(metafile.find_group(cands, "gamma", titles={"c": "Zeta"})["id"] == "c", "find_group: the group's own name under a title override still matches")
check(metafile.add_group_alias(["Old"], "old", "New") == ["Old"], "add_group_alias: no case-insensitive duplicate")
check(metafile.add_group_alias(["New"], "Mid", "new") == ["Mid"], "add_group_alias: the new name is never kept as an alias")
_al = []
for _n in range(metafile.MAX_GROUP_ALIASES - 1):
    _al = metafile.add_group_alias(_al, "name%d" % _n, "current")
_al = metafile.add_group_alias(_al, "name%d" % (metafile.MAX_GROUP_ALIASES - 1), "current")
check(len(_al) == metafile.MAX_GROUP_ALIASES and _al[0] == "name0", "add_group_alias: exactly the cap -> all kept (boundary)")
_al = metafile.add_group_alias(_al, "one more", "current")
check(len(_al) == metafile.MAX_GROUP_ALIASES and _al[0] == "name1" and _al[-1] == "one more", "add_group_alias: cap + 1 -> the oldest alias goes, the newest is kept (boundary)")
w = []
two = [{"id": "a", "name": "A", "aliases": ["Old"]}, {"id": "b", "name": "B", "aliases": ["old"]}]
check(metafile.find_group(two, "OLD", warn=lambda m, *a: w.append(m % a))["id"] == "a" and w and "2 groups" in w[0], "ambiguous old name: the first group, with a warning", w)
d = {"groups": [{"id": "a", "name": "A", "aliases": ["X", "Keep"]}, {"id": "b", "name": "B", "aliases": ["Y"]}], "group_aliases": {"cg": ["x"], "cg2": ["Z"]}}
metafile.claim_group_names(d, "b", ["X", "B"])
check(d["groups"][0]["aliases"] == ["Keep"] and d["groups"][1]["aliases"] == ["Y"] and d["group_aliases"] == {"cg2": ["Z"]},
      "claim_group_names: the renamed group's names leave every other group's aliases", d)

try:
    import fastapi, httpx  # noqa: F401
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
except ImportError as e:
    print("SKIP  endpoint checks: missing dependency (%s); install requirements.txt" % e)
    print("\n%d passed, %d failed" % (passed, len(fails)))
    sys.exit(1 if fails else 0)

import claude_bridge as CB  # noqa: E402

APP_GROUPS = [{"id": "cg-web", "name": "Websites"}, {"id": "cg-ops", "name": "Operations"}]
APP_ASSIGN = {}
CB._current_account_groups = lambda: (APP_GROUPS, APP_ASSIGN)
app = FastAPI()
app.include_router(CB.router)
c = TestClient(app)
S1, S2, S3 = ("local_aaaaaaaa-0000-4000-8000-00000000000%d" % i for i in (1, 2, 3))

# ---------------- 2. prefs: revision + 409 ----------------
p0 = c.get("/api/claude/bridge/prefs").json()
check(p0 == {"group_order": [], "rev": 0, "default_folder": "", "default_folder_exists": False}, "prefs: no file -> empty order, revision 0, no default folder", p0)
a = c.put("/api/claude/bridge/prefs", json={"group_order": ["cg-web", "cg-ops", "_none"], "base_rev": 0})
check(a.status_code == 200 and a.json()["rev"] == 1, "prefs: tab A saves on revision 0 -> revision 1", a.text)
b = c.put("/api/claude/bridge/prefs", json={"group_order": ["_none", "cg-ops"], "base_rev": 0})
check(b.status_code == 409 and b.json().get("conflict") and b.json()["group_order"] == ["cg-web", "cg-ops", "_none"] and b.json()["rev"] == 1,
      "prefs: tab B on the stale revision -> 409 with A's order and revision", b.text)
check(c.get("/api/claude/bridge/prefs").json()["group_order"] == ["cg-web", "cg-ops", "_none"], "prefs: A's order is still stored (negative control)")
b2 = c.put("/api/claude/bridge/prefs", json={"group_order": ["cg-ops", "cg-web", "_none"], "base_rev": 1})
check(b2.status_code == 200 and b2.json()["rev"] == 2, "prefs: tab B re-applies its move on the fresh revision -> 200, revision 2", b2.text)
b3 = c.put("/api/claude/bridge/prefs", json={"group_order": ["cg-ops", "cg-web", "_none"], "base_rev": 2})
check(b3.status_code == 200 and b3.json()["rev"] == 2, "prefs: a save that changes nothing keeps the revision", b3.text)
big = ["g%d" % i for i in range(201)] + ["g1", "x" * 81]
b4 = c.put("/api/claude/bridge/prefs", json={"group_order": big, "base_rev": 2}).json()
check(len(b4["group_order"]) == 200 and b4["group_order"][-1] == "g199", "prefs: 201 ids -> the first 200 are kept, duplicates once (boundary)", len(b4["group_order"]))
b5 = c.put("/api/claude/bridge/prefs", json={"group_order": ["x" * 81], "base_rev": b4["rev"]}).json()
check(b5["group_order"] == ["x" * 80], "prefs: an id of 81 characters is cut to 80 (boundary)")
check(c.put("/api/claude/bridge/prefs", json={"group_order": ["a"]}).status_code == 200, "prefs: a save without base_rev (old page) is still accepted")

# ---------------- 3. meta put ----------------
META = Path(os.environ["WEB_SIMPLE_DATA_DIR"]) / "claude_meta.json"
metafile.save(str(META), {"groups": [{"id": "m_own1", "name": "Own"}], "sessions": {}}, backup_every=0)
APP_ASSIGN[S1] = "cg-ops"
r = c.put("/api/claude/bridge/meta/" + S1, json={"group_id": "cg-web"})
m = metafile.load(str(META))["sessions"].get(S1, {})
check(r.status_code == 200 and m == {"group": "cg-web", "group_by": "page", "group_app": "cg-ops"},
      "meta: placing a session stores the group, group_by=page and the app's group at that time", m)
r = c.put("/api/claude/bridge/meta/" + S1, json={"group_id": ""})
check(r.status_code == 200 and S1 not in metafile.load(str(META))["sessions"], "meta: 'No group' removes the choice and all its markers")
before = json.dumps(metafile.load(str(META)), sort_keys=True)
check(c.put("/api/claude/bridge/meta/not-a-session", json={"group_id": "cg-web"}).status_code == 400, "meta: malformed session id -> 400 (negative control)")
check(c.put("/api/claude/bridge/meta/" + S1, json={"group_id": "bad id!"}).status_code == 400, "meta: malformed group id -> 400 (negative control)")
check(c.put("/api/claude/bridge/meta/" + S1, json={"group_id": "m_missing"}).status_code == 404, "meta: unknown group id -> 404 (negative control)")
check(json.dumps(metafile.load(str(META)), sort_keys=True) == before, "meta: refused requests wrote nothing")

# ---------------- 4. group rename with aliases ----------------
r = c.put("/api/claude/bridge/group/m_own1", json={"name": "Own renamed"})
g = next(x for x in metafile.load(str(META))["groups"] if x["id"] == "m_own1")
check(r.status_code == 200 and g["name"] == "Own renamed" and g.get("aliases") == ["Own"], "rename: an own group keeps its old name in aliases", g)
c.put("/api/claude/bridge/group/m_own1", json={"name": "OWN"})
c.put("/api/claude/bridge/group/m_own1", json={"name": "Own renamed"})
g = next(x for x in metafile.load(str(META))["groups"] if x["id"] == "m_own1")
check([x.lower() for x in g.get("aliases", [])] == ["own"], "rename back and forth: no duplicate alias, never the current name (boundary)", g)
n_groups = len(metafile.load(str(META))["groups"])
r = c.put("/api/claude/bridge/meta/" + S2, json={"group_name": "own"})
d = metafile.load(str(META))
check(r.status_code == 200 and d["sessions"][S2]["group"] == "m_own1" and len(d["groups"]) == n_groups,
      "meta: group_name equal to an OLD name (other case) goes into the renamed group, no new group", d)
r = c.put("/api/claude/bridge/group/cg-web", json={"name": "Sites"})
d = metafile.load(str(META))
check(r.status_code == 200 and d["group_titles"].get("cg-web") == "Sites" and d.get("group_aliases", {}).get("cg-web") == ["Websites"],
      "rename: an app group gets a title override and its app name in group_aliases", d)
r = c.put("/api/claude/bridge/meta/" + S3, json={"group_name": "WEBSITES"})
d = metafile.load(str(META))
check(d["sessions"][S3]["group"] == "cg-web" and len(d["groups"]) == n_groups, "meta: the old name of a renamed app group finds it (no new group)")
d["groups"].append({"id": "m_own2", "name": "Other"})
metafile.save(str(META), d, backup_every=0)
r = c.put("/api/claude/bridge/group/m_own2", json={"name": "own"})
gs = {x["id"]: x for x in metafile.load(str(META))["groups"]}
check(r.status_code == 200 and not gs["m_own1"].get("aliases") and gs["m_own2"]["name"] == "own" and gs["m_own2"].get("aliases") == ["Other"],
      "rename to another group's old name: that alias leaves the other group (one name -> one group)", gs)
r = c.put("/api/claude/bridge/meta/" + S3, json={"group_name": "Brand new"})
d = metafile.load(str(META))
newg = [x for x in d["groups"] if x["name"] == "Brand new"]
check(r.status_code == 200 and len(newg) == 1 and newg[0]["id"].startswith("m_") and d["sessions"][S3]["group"] == newg[0]["id"],
      "meta: an unknown group_name makes exactly one own group", newg)
check(c.put("/api/claude/bridge/group/m_own2", json={"name": "  "}).status_code == 400, "rename: empty name of an own group -> 400 (negative control)")
check(c.put("/api/claude/bridge/group/m_missing", json={"name": "x"}).status_code == 404, "rename: unknown group -> 404 (negative control)")
check(c.put("/api/claude/bridge/group/bad%20id", json={"name": "x"}).status_code == 400, "rename: malformed group id -> 400 (negative control)")

# ---------------- 5. sessions: page choice vs app group, work_quiet ----------------
now = time.time()
d = metafile.load(str(META))
d["sessions"] = {S1: {"group": "cg-web", "group_by": "page", "group_app": "cg-ops"},
                 S2: {"group": "cg-web", "group_by": "page", "group_app": ""},
                 S3: {"title": "Three"}}
d["seen_baseline"] = now - 1000
d["seen"] = {S1: now - 10, S2: now - 500}
metafile.save(str(META), d, backup_every=0)
APP_ASSIGN.clear(); APP_ASSIGN.update({S1: "cg-ops", S2: "cg-ops"})       # S1: unchanged in the app since the choice; S2: put into cg-ops in the app later
rows = [{"local_id": S1, "title": "One", "last_activity": now - 20, "working": True, "work_since": now - 100},
        {"local_id": S2, "title": "Two", "last_activity": now - 20, "working": True, "work_since": now - 100},
        {"local_id": S3, "title": "x", "last_activity": now - 20, "working": False, "work_since": None}]


async def fake_forward(method, path, body=None):
    return {"groups": [], "sessions": [dict(x) for x in rows]}
CB._bridge_forward = fake_forward
j = c.get("/api/claude/bridge/sessions").json()
by = {s["local_id"]: s for s in j["sessions"]}
check(by[S1]["group_id"] == "cg-web", "sessions: the page's choice wins while the app's group is unchanged", by[S1].get("group_id"))
check(by[S2]["group_id"] == "cg-ops", "sessions: the app's later change wins over an older page choice", by[S2].get("group_id"))
time.sleep(0.2)
st = metafile.load(str(META))["sessions"]
check("group" not in st.get(S2, {}) and st[S1]["group"] == "cg-web", "sessions: the stale page choice is removed from the file, the valid one kept", st)
check(by[S1]["work_quiet"] is True, "work_quiet: opened after the turn began -> quiet")
check(by[S2]["work_quiet"] is False, "work_quiet: opened before the turn began -> not quiet (negative control)")
check(by[S3]["work_quiet"] is False and by[S3]["title"] == "Three", "work_quiet: a session that is not working is never quiet (negative control); own title applied")
check(c.put("/api/claude/bridge/prefs", json={"group_order": []}, headers={"Origin": "http://evil.example", "Host": "testserver"}).status_code == 403,
      "a cross-origin request to the router is refused (negative control)")

# ---------------- 6. real server: login protection + free chat groups ----------------
PREFIXES = ("WEB_", "CLAUDE_", "BRIDGE_", "LITELLM_", "PUSH_", "FORWARDED_")
PASSWORD = "correct-horse-test-only-5d2a"


def free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p


def call(port, path, body=None, method=None, token=None):
    data = json.dumps(body).encode() if body is not None else None
    h = {"Content-Type": "application/json"}
    if token:
        h["Authorization"] = "Bearer " + token
    req = urllib.request.Request("http://127.0.0.1:%d%s" % (port, path), data=data, method=method or ("POST" if data else "GET"), headers=h)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = resp.read().decode("utf-8")
            try:
                return resp.status, json.loads(raw or "null")
            except ValueError:
                return resp.status, raw                # not JSON (a script)
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode("utf-8") or "null")
        except Exception:
            return e.code, None
    except Exception:
        return 0, None


try:
    import uvicorn, authlib  # noqa: F401
except ImportError as e:
    print("SKIP  real-server checks: missing dependency (%s)" % e)
else:
    port, closed = free_port(), free_port()
    sd = tmp / "srv"; sd.mkdir()
    env = {k: v for k, v in os.environ.items() if not k.startswith(PREFIXES)}
    env.update({"WEB_SIMPLE_DATA_DIR": str(sd), "WEB_SIMPLE_WORKDIR": str(sd), "WEB_SIMPLE_2FA_FILE": str(sd / "auth_2fa.json"),
                "BRIDGE_DIR": str(sd / "bridge"), "BRIDGE_USER_HOME": str(sd / "home"), "CLAUDE_HOME": str(sd / "home" / ".claude"),
                "CLAUDE_BRIDGE_URL": "http://127.0.0.1:%d" % closed, "LITELLM_PROXY_URL": "http://127.0.0.1:%d/v1" % closed,
                "PUSH_VAPID_FILE": str(sd / "push_vapid.json"), "PUSH_SUBS_FILE": str(sd / "push_subs.json"),
                "CLAUDE_BRIDGE_UPLOADS": str(sd / "uploads"), "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1",
                "WEB_HOST": "127.0.0.1", "WEB_PORT": str(port), "WEB_SIMPLE_AUTH_ENABLED": "1", "WEB_SIMPLE_PASSWORD": PASSWORD})
    logf = open(sd / "server.log", "wb")
    proc = subprocess.Popen([sys.executable, "server.py"], cwd=str(HERE), env=env, stdout=logf, stderr=subprocess.STDOUT)
    try:
        for _ in range(120):                       # up to 60 s for a cold start
            if proc.poll() is not None or call(port, "/api/features")[0]:
                break
            time.sleep(0.5)
        for meth, path, body in (("GET", "/api/claude/bridge/prefs", None), ("PUT", "/api/claude/bridge/prefs", {"group_order": []}),
                                 ("PUT", "/api/claude/bridge/meta/" + S1, {"group_id": ""}), ("PUT", "/api/claude/bridge/group/m_own1", {"name": "x"}),
                                 ("GET", "/api/chat-meta", None), ("PUT", "/api/chat-meta", {"groups": []}), ("GET", "/ui/dnd.js", None)):
            code, _ = call(port, path, body, meth)
            if path == "/ui/dnd.js":
                check(code == 200, "the page script /ui/dnd.js is served (static, whitelisted)", code)
            else:
                check(code == 401, "login on, no token: %s %s -> 401 (negative control)" % (meth, path), code)
        code, login = call(port, "/api/auth/login", {"password": PASSWORD})
        tok = (login or {}).get("token", "")
        check(code == 200 and bool(tok), "login with the right password gives a token", code)
        code, m0 = call(port, "/api/chat-meta", token=tok)
        check(code == 200 and m0.get("rev") == 0 and m0.get("groups") == [], "chat-meta: no file -> empty state, revision 0", m0)
        code, m1 = call(port, "/api/chat-meta", {"groups": [{"id": "g1", "name": "One"}], "assign": {"c1": "g1"}, "archived": [], "base_rev": 0}, "PUT", tok)
        check(code == 200 and m1.get("rev") == 1 and m1["assign"] == {"c1": "g1"}, "chat-meta: tab A saves on revision 0 -> revision 1", m1)
        code, m2 = call(port, "/api/chat-meta", {"groups": [], "assign": {}, "archived": [], "base_rev": 0}, "PUT", tok)
        check(code == 409 and (m2 or {}).get("conflict") and m2.get("groups") == [{"id": "g1", "name": "One"}] and m2.get("rev") == 1,
              "chat-meta: tab B on the stale revision -> 409 with the current state", m2)
        code, m3 = call(port, "/api/chat-meta", token=tok)
        check(m3.get("groups") == [{"id": "g1", "name": "One"}], "chat-meta: the stored state is unchanged after the 409 (negative control)", m3)
        raw = json.loads((sd / "chat_meta.json").read_text(encoding="utf-8"))
        raw["seen"] = {"c1": 123.0}
        (sd / "chat_meta.json").write_text(json.dumps(raw), encoding="utf-8")
        code, m4 = call(port, "/api/chat-meta", {"groups": [{"id": "g1", "name": "One"}, {"id": "g2", "name": "Two"}], "assign": {}, "archived": ["c9"], "base_rev": 1}, "PUT", tok)
        raw = json.loads((sd / "chat_meta.json").read_text(encoding="utf-8"))
        check(code == 200 and m4.get("rev") == 2 and raw.get("seen") == {"c1": 123.0} and "base_rev" not in raw,
              "chat-meta: a save on the fresh revision -> revision 2; the last-seen times are kept, base_rev is not stored", raw)
        code, m5 = call(port, "/api/chat-meta", {"groups": [{"id": "g1", "name": "One"}, {"id": "g2", "name": "Two"}], "assign": {}, "archived": ["c9"], "base_rev": 2}, "PUT", tok)
        check(code == 200 and m5.get("rev") == 2, "chat-meta: a save that changes nothing keeps the revision", m5)
        size0 = (sd / "chat_meta.json").stat().st_size
        many = [{"id": "g%d" % i, "name": "G%d" % i} for i in range(101)]
        code, _ = call(port, "/api/chat-meta", {"groups": many, "assign": {}, "archived": [], "base_rev": 2}, "PUT", tok)
        check(code == 413 and (sd / "chat_meta.json").stat().st_size == size0, "chat-meta: 101 groups (cap 100 + 1) -> 413, nothing written (boundary, negative control)", code)
        code, m6 = call(port, "/api/chat-meta", {"groups": many[:100], "assign": {}, "archived": ["c9"], "base_rev": 2}, "PUT", tok)
        check(code == 200 and len(m6.get("groups", [])) == 100, "chat-meta: exactly 100 groups -> stored (boundary)", code)
        code, _ = call(port, "/api/chat-meta", {"groups": [{"id": "x" * 41, "name": "n"}], "assign": {}, "archived": [], "base_rev": m6.get("rev")}, "PUT", tok)
        check(code == 400, "chat-meta: a 41-character group id -> 400 (negative control)", code)
        code, _ = call(port, "/api/chat-meta", {"groups": [{"id": "g1", "name": "One"}], "assign": {"c1": "g1"}, "archived": ["a" * 61], "base_rev": m6.get("rev")}, "PUT", tok)
        check(code == 400, "chat-meta: a 61-character archived id -> 400 (negative control)", code)
        code, _ = call(port, "/api/chat-meta", {"groups": [], "assign": {}, "archived": ["c%d" % i for i in range(5001)], "base_rev": m6.get("rev")}, "PUT", tok)
        check(code == 413, "chat-meta: 5001 archived chats (cap 5000 + 1) -> 413", code)
        code, m7 = call(port, "/api/chat-meta", {"groups": [{"id": "g1", "name": "One"}], "assign": {"c1": "g1", "c2": "nope"}, "archived": [], "base_rev": m6.get("rev")}, "PUT", tok)
        raw = json.loads((sd / "chat_meta.json").read_text(encoding="utf-8"))
        check(code == 200 and raw.get("assign") == {"c1": "g1"} and set(raw) <= {"groups", "assign", "archived", "rev", "seen", "seen_baseline"},
              "chat-meta: an assignment to an unknown group is dropped; only the known keys are stored", raw)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
        logf.close()

print("\n%d passed, %d failed" % (passed, len(fails)))
sys.exit(1 if fails else 0)
