"""Defaults of the automatic behaviours and what a fresh install gets.

Basis of the expected values: the owner's decision (24.11): the public defaults of the automatic behaviours equal the author's own
everyday setup - console permission mode "auto", auto-continue after a usage limit On, the Auto-approve switch for create_session
offered (mode starts as Manual, cap 5 per hour), automatic take-over to the console Off (60 s quiet time), [web] data_saver "auto" -
while these stay as they were: login ON in the installer-written config.toml, [fs] roots = [] and the bind guard (no non-loopback web
host without login).

Method (equivalence classes with positive and negative controls, each class in a fresh process because the values are read at import):
  A  bridge_service.auto_behaviours() (what the page notice is built from):
     A1 no config / env at all -> the decided defaults (positive);
     A2 everything switched off by env (what run.py writes for permission_default = "manual", spawn_auto_allowed = false,
        limit_auto_continue = false, auto = "") -> nothing automatic (negative control);
     A3 automatic take-over on with another quiet time (CONSOLE_AUTO=1, CONSOLE_AUTO_IDLE=90) -> console_auto true, 90 s.
     A4 HTTP level, the real Handler in-process on a free loopback port: GET /auto_behaviours without the bridge token, with a wrong
        token, with a foreign Host or with an Origin header -> 403 (negative controls); with the token -> 200 and the same dict (positive).
     A5 perm_auto_sessions is reported and readable (0 with no sessions).
  B  run.py Ctx.env_for("bridge"): an empty config.toml and config.example.toml -> the env values that give the defaults above.
  C  scripts/ph_setup.py init-config (what install.ps1 / install.sh run): --auth on -> auth_enabled = true (the exception, negative
     control for "everything like the author"), [fs] roots = [], the automatic defaults present; a 0.0.0.0 web host with --auth off
     is refused (bind guard unchanged).

Usage:  python bridge/test_auto_defaults.py <empty temp dir>     (Python 3.11+ for tomllib)
"""
import json, os, shutil, subprocess, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
tmp = Path(sys.argv[1]).resolve()
shutil.rmtree(tmp, ignore_errors=True); tmp.mkdir(parents=True)
fails, passed = [], 0
KEYS = ("CONSOLE_PERMISSION_DEFAULT", "BRIDGE_SPAWN_AUTO_ALLOWED", "BRIDGE_LIMIT_AUTO_CONTINUE", "CONSOLE_AUTO", "CONSOLE_AUTO_IDLE",
        "CONSOLE_AUTO_ALLOW", "WEB_DATA_SAVER", "WEB_SIMPLE_AUTH_ENABLED")


def check(cond, what):
    global passed
    if cond:
        passed += 1; print("ok   ", what)
    else:
        fails.append(what); print("FAIL ", what)


CHILD = r'''
import http.client, json, os, sys, threading
sys.path.insert(0, sys.argv[1])
import bridge_service as B
res = B.auto_behaviours()
if os.environ.get("PH_HTTP") == "1":
    srv = B.ExclusiveServer((B.HOST, B.PORT), B.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    def get(headers):
        c = http.client.HTTPConnection("127.0.0.1", B.PORT, timeout=30)
        c.putrequest("GET", "/auto_behaviours", skip_host=True)
        for k, v in headers.items():
            c.putheader(k, v)
        c.endheaders()
        r = c.getresponse(); body = r.read(); c.close()
        try:
            return r.status, json.loads(body.decode("utf-8"))
        except Exception:
            return r.status, None
    host = "127.0.0.1:%d" % B.PORT
    http_res = {"no_token": get({"Host": host})[0], "bad_token": get({"Host": host, "X-Bridge-Token": "wrong"})[0],
                "bad_host": get({"Host": "evil.example:%d" % B.PORT, "X-Bridge-Token": B.BRIDGE_TOKEN})[0],
                "origin": get({"Host": host, "X-Bridge-Token": B.BRIDGE_TOKEN, "Origin": "http://evil.example"})[0]}
    code, body = get({"Host": host, "X-Bridge-Token": B.BRIDGE_TOKEN})
    http_res["ok"] = code
    http_res["same"] = body == B.auto_behaviours()
    res["_http"] = http_res
sys.stdout.write("AB=" + json.dumps(res) + "\n"); sys.stdout.flush()
os._exit(0)
'''


def free_port():
    import socket
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p


def auto_state(name, extra):
    d = tmp / name
    home = d / "home"
    for x in (home / ".claude" / "projects", d / "app" / "claude-code-sessions"):
        x.mkdir(parents=True, exist_ok=True)
    env = {k: v for k, v in os.environ.items() if k not in KEYS}
    env.update(TEMP=str(d), TMP=str(d), BRIDGE_DIR=str(d / "bridge"), BRIDGE_USER_HOME=str(home), CLAUDE_APP_DATA=str(d / "app"),
               BRIDGE_CLAUDE_DIR=str(home / ".claude"), CLAUDE_ACC_ROOT=str(home / ".claude-acc"), BRIDGE_TRASH_DIR=str(d / "trash"),
               CLAUDE_EXE=str(home / "no-claude.exe"), IFACE_META_FILE=str(d / "claude_meta.json"), BRIDGE_PORT=str(free_port()),
               BRIDGE_HOST="127.0.0.1", IFACE_URL="http://127.0.0.1:9", CONSOLE_DIRECT="0", PYTHONIOENCODING="utf-8")
    env.update(extra)
    p = subprocess.run([sys.executable, "-c", CHILD, str(HERE)], cwd=str(d), env=env, capture_output=True, text=True, timeout=180)
    for line in p.stdout.splitlines():
        if line.startswith("AB="):
            return json.loads(line[3:])
    return {"error": (p.stderr or p.stdout)[-400:]}


# ---------------------------------------------------------------- A
a1 = auto_state("a1", {"PH_HTTP": "1"})
check(a1.get("permission_default") == "auto", "A1 default: permission_default = auto (%s)" % a1.get("permission_default", a1))
check(a1.get("limit_auto_continue") is True, "A1 default: auto-continue after a usage limit is On")
check(a1.get("spawn_auto_allowed") is True and a1.get("spawn_mode") == "manual", "A1 default: Auto-approve switch offered, mode starts as manual")
check(a1.get("spawn_cap") == 5, "A1 the 5-per-hour cap of auto-approved sessions is kept")
check(a1.get("console_auto") is False and a1.get("auto_idle_s") == 60, "A1 default: automatic take-over Off, quiet time 60 s")
check(a1.get("perm_auto_sessions") == 0, "A5 perm_auto_sessions reported (0 with no sessions)")
h = a1.get("_http") or {}
check(h.get("no_token") == 403 and h.get("bad_token") == 403, "A4 GET /auto_behaviours without / with a wrong bridge token -> 403 (%s)" % h)
check(h.get("bad_host") == 403 and h.get("origin") == 403, "A4 foreign Host or an Origin header -> 403")
check(h.get("ok") == 200 and h.get("same") is True, "A4 with the token -> 200 and the same dict (positive control)")
a2 = auto_state("a2", {"CONSOLE_PERMISSION_DEFAULT": "manual", "BRIDGE_SPAWN_AUTO_ALLOWED": "0", "BRIDGE_LIMIT_AUTO_CONTINUE": "0", "CONSOLE_AUTO": "0"})
check(a2.get("permission_default") == "manual" and a2.get("limit_auto_continue") is False and a2.get("spawn_auto_allowed") is False
      and a2.get("spawn_mode") == "manual" and a2.get("console_auto") is False, "A2 everything switched off by env -> nothing automatic (%s)" % a2)
a3 = auto_state("a3", {"CONSOLE_AUTO": "1", "CONSOLE_AUTO_IDLE": "90"})
check(a3.get("console_auto") is True and a3.get("auto_idle_s") == 90, "A3 CONSOLE_AUTO=1, CONSOLE_AUTO_IDLE=90 -> take-over on, 90 s (%s)" % a3)

# ---------------------------------------------------------------- B
for k in KEYS:
    os.environ.pop(k, None)
sys.path.insert(0, str(ROOT))
import run  # noqa: E402
empty = tmp / "b_empty" / "config.toml"; empty.parent.mkdir(); empty.write_text("", encoding="utf-8")
e = run.Ctx(str(empty)).env_for("bridge")
check(e.get("BRIDGE_SPAWN_AUTO_ALLOWED") == "1" and e.get("BRIDGE_LIMIT_AUTO_CONTINUE") == "1",
      "B1 empty config.toml: run.py passes spawn_auto_allowed and limit_auto_continue on (%s, %s)" % (e.get("BRIDGE_SPAWN_AUTO_ALLOWED"), e.get("BRIDGE_LIMIT_AUTO_CONTINUE")))
check(e.get("CONSOLE_PERMISSION_DEFAULT") is None and e.get("CONSOLE_AUTO") is None, "B1 empty config.toml: permission mode and take-over left to the code defaults")
ex = tmp / "b_example" / "config.toml"; ex.parent.mkdir(); shutil.copy(ROOT / "config.example.toml", ex)
c = run.Ctx(str(ex))
e = c.env_for("bridge")
check(e.get("CONSOLE_PERMISSION_DEFAULT") == "auto" and e.get("BRIDGE_SPAWN_AUTO_ALLOWED") == "1" and e.get("BRIDGE_LIMIT_AUTO_CONTINUE") == "1"
      and e.get("CONSOLE_AUTO") is None, "B2 config.example.toml: permission auto, spawn switch offered, auto-continue on, take-over off")
w = c.env_for("web")
check(w.get("WEB_DATA_SAVER") == "auto" and w.get("WEB_SIMPLE_AUTH_ENABLED") == "0", "B2 config.example.toml: data_saver auto; template login off (loopback only)")

# ---------------------------------------------------------------- C
try:
    import tomllib
except ImportError:
    tomllib = None
if tomllib is None:
    print("SKIP  C (needs Python 3.11+)")
else:
    inst = tmp / "c_install"; inst.mkdir()
    shutil.copy(ROOT / "config.example.toml", inst)
    p = subprocess.run([sys.executable, "-I", str(ROOT / "scripts" / "ph_setup.py"), "init-config", "--root", str(inst), "--auth", "on"],
                       capture_output=True, text=True, timeout=60)
    cfg = tomllib.loads((inst / "config.toml").read_text(encoding="utf-8")) if (inst / "config.toml").exists() else {}
    check(p.returncode == 0 and cfg.get("web", {}).get("auth_enabled") is True, "C1 installer-written config.toml: login ON (exception kept; rc %s)" % p.returncode)
    check(cfg.get("fs", {}).get("roots") == [], "C2 installer-written config.toml: [fs] roots = [] (deny-all file viewer kept)")
    check(cfg.get("console", {}).get("permission_default") == "auto" and cfg.get("bridge", {}).get("limit_auto_continue") is True
          and cfg.get("bridge", {}).get("spawn_auto_allowed") is True and cfg.get("console", {}).get("auto") == ""
          and cfg.get("web", {}).get("data_saver") == "auto", "C3 installer-written config.toml: the automatic defaults as decided")
    bad = tmp / "c_bind"; bad.mkdir()
    shutil.copy(ROOT / "config.example.toml", bad)
    p = subprocess.run([sys.executable, "-I", str(ROOT / "scripts" / "ph_setup.py"), "init-config", "--root", str(bad), "--auth", "off", "--web-host", "0.0.0.0"],
                       capture_output=True, text=True, timeout=60)
    check(p.returncode != 0 and not (bad / "config.toml").exists(), "C4 bind guard unchanged: 0.0.0.0 without login is refused, nothing written")

print("\n%d passed, %d failed" % (passed, len(fails)))
sys.exit(1 if fails else 0)
