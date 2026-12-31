"""Checks of the startup guard (web/bindguard.py): login off + a non-loopback bind host must refuse to start.

Method (named, as required for every test here):
  * Equivalence classes of the bind host: loopback (127.0.0.1, 127.x.y.z, ::1, [::1], localhost) vs reachable from the network
    (0.0.0.0, ::, a LAN address, a hostname, empty). One or more representatives per class, crossed with auth on / off.
  * Positive control: auth off + 127.0.0.1 -> the real web/server.py starts and answers /api/features.
  * Negative control: auth off + 0.0.0.0 -> web/server.py exits non-zero with the refusal message and never listens.
  * Same negative control for the launcher (run.py start web / run web) and for the installer helper (ph_setup.py init-config).

Usage:  python web/test_bind_guard.py <empty temp dir>
The process-level checks need the web dependencies (requirements.txt); they are skipped (and reported) when fastapi / authlib are missing.
The server is started on a free ephemeral port with every data path, the bridge URL and the gateway URL pointed into the temp dir or at
a closed port, so nothing outside the temp dir is touched.
"""
import os, shutil, socket, subprocess, sys, time, urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
import bindguard

tmp = Path(sys.argv[1]).resolve()
shutil.rmtree(tmp, ignore_errors=True); tmp.mkdir(parents=True)
fails = []
passed = 0


def check(cond, what):
    global passed
    if cond:
        passed += 1
        print("ok   ", what)
    else:
        fails.append(what)
        print("FAIL ", what)


# ---------------------------------------------------------------- 1. unit: equivalence classes
LOOPBACK = ["127.0.0.1", "127.8.9.10", "::1", "[::1]", "localhost", " LOCALHOST ", "::ffff:127.0.0.1"]
NETWORK = ["0.0.0.0", "::", "192.168.1.10", "10.0.0.5", "::ffff:192.168.1.10", "my-pc.lan", "", None]
for h in LOOPBACK:
    check(bindguard.is_loopback_host(h), "loopback class: %r is loopback" % (h,))
    check(bindguard.bind_refusal(h, False) is None, "auth off + %r allowed" % (h,))
for h in NETWORK:
    check(not bindguard.is_loopback_host(h), "network class: %r is not loopback" % (h,))
    msg = bindguard.bind_refusal(h, False)
    check(bool(msg) and "Refusing to start" in msg, "auth off + %r refused" % (h,))
    check(bindguard.bind_refusal(h, True) is None, "auth on + %r allowed" % (h,))


# ---------------------------------------------------------------- helpers for the process checks
def free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p


def closed_port():
    return free_port()                 # nothing listens there after close


def server_env(host, auth, port):
    e = {k: v for k, v in os.environ.items() if not k.startswith(("WEB_", "CLAUDE_", "BRIDGE_", "LITELLM_", "PUSH_"))}
    d = tmp / ("srv_%d" % port)
    d.mkdir(parents=True, exist_ok=True)
    cp = closed_port()
    e.update({"WEB_HOST": host, "WEB_PORT": str(port), "WEB_SIMPLE_AUTH_ENABLED": "1" if auth else "0",
              "WEB_SIMPLE_DATA_DIR": str(d), "WEB_SIMPLE_WORKDIR": str(d), "WEB_SIMPLE_2FA_FILE": str(d / "auth_2fa.json"),
              "BRIDGE_DIR": str(d / "bridge"), "BRIDGE_USER_HOME": str(d / "home"), "CLAUDE_HOME": str(d / "home" / ".claude"),
              "CLAUDE_BRIDGE_URL": "http://127.0.0.1:%d" % cp, "LITELLM_PROXY_URL": "http://127.0.0.1:%d/v1" % cp,
              "PUSH_VAPID_FILE": str(d / "push_vapid.json"), "PUSH_SUBS_FILE": str(d / "push_subs.json"),
              "CLAUDE_BRIDGE_UPLOADS": str(d / "uploads"), "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"})
    return e


def answers(port):
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/api/features" % port, timeout=1) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code
    except Exception:
        return 0


try:
    import fastapi, uvicorn, authlib  # noqa: F401
    have_deps = True
except ImportError as e:
    have_deps = False
    print("SKIP  process checks of web/server.py: missing dependency (%s); install requirements.txt" % e)

# ---------------------------------------------------------------- 2. negative control: server.py, auth off + 0.0.0.0
if have_deps:
    port = free_port()
    p = subprocess.run([sys.executable, "server.py"], cwd=str(HERE), env=server_env("0.0.0.0", False, port),
                       capture_output=True, text=True, timeout=120)
    check(p.returncode != 0, "server.py auth off + 0.0.0.0 exits non-zero (got %s)" % p.returncode)
    check("Refusing to start" in p.stderr, "server.py prints the refusal message")
    check(answers(port) == 0, "server.py auth off + 0.0.0.0 never listened")

# ---------------------------------------------------------------- 3. positive control: server.py, auth off + 127.0.0.1
if have_deps:
    port = free_port()
    log = open(tmp / "server_pos.log", "wb")
    p = subprocess.Popen([sys.executable, "server.py"], cwd=str(HERE), env=server_env("127.0.0.1", False, port), stdout=log, stderr=subprocess.STDOUT)
    status = 0
    try:
        for _ in range(120):                       # up to 60 s for a cold start
            if p.poll() is not None:
                break
            status = answers(port)
            if status:
                break
            time.sleep(0.5)
    finally:
        p.terminate()
        try:
            p.wait(timeout=15)
        except subprocess.TimeoutExpired:
            p.kill()
        log.close()
    check(status == 200, "server.py auth off + 127.0.0.1 starts and answers /api/features (status %s; log %s)" % (status, tmp / "server_pos.log"))

# ---------------------------------------------------------------- 4. launcher and installer helper (stdlib only)
cfgdir = tmp / "launcher"
cfgdir.mkdir()
port = free_port()
(cfgdir / "config.toml").write_text(
    '[general]\ndata_dir = "data"\nenv_file = ""\n[web]\nhost = "0.0.0.0"\nport = %d\nauth_enabled = false\n'
    '[litellm]\nenabled = false\n[bridge]\nenabled = false\n[tts]\nenabled = false\n' % port, encoding="utf-8")
env = {k: v for k, v in os.environ.items() if not k.startswith(("WEB_", "PILOTHOUSE_", "CLAUDE_WEB_"))}
for cmd in ("start", "run"):
    p = subprocess.run([sys.executable, str(ROOT / "run.py"), cmd, "web", "--config", str(cfgdir / "config.toml")],
                       capture_output=True, text=True, timeout=60, env=env)
    check(p.returncode != 0 and "Refusing to start" in (p.stdout + p.stderr), "run.py %s web: auth off + 0.0.0.0 refused (exit %s)" % (cmd, p.returncode))
check(answers(port) == 0, "run.py did not start a server on the refused config")
check(not (cfgdir / "data" / "run" / "web.pid").exists(), "run.py wrote no pid file for the refused config")

inst = tmp / "installer"
inst.mkdir()
shutil.copy(ROOT / "config.example.toml", inst / "config.example.toml")
ph = [sys.executable, "-I", str(ROOT / "scripts" / "ph_setup.py"), "init-config", "--root", str(inst)]
p = subprocess.run(ph + ["--web-host", "0.0.0.0", "--auth", "off"], capture_output=True, text=True, timeout=60)
check(p.returncode != 0 and "Refusing to start" in p.stderr and not (inst / "config.toml").exists(),
      "ph_setup init-config: auth off + 0.0.0.0 refused, config.toml not written (exit %s)" % p.returncode)
p = subprocess.run(ph + ["--web-host", "127.0.0.1", "--auth", "off"], capture_output=True, text=True, timeout=60)
check(p.returncode == 0 and (inst / "config.toml").exists(), "ph_setup init-config: auth off + 127.0.0.1 allowed (exit %s)" % p.returncode)
p = subprocess.run(ph + ["--web-host", "0.0.0.0", "--auth", "on"], capture_output=True, text=True, timeout=60)
check(p.returncode == 0, "ph_setup init-config: auth on + 0.0.0.0 allowed (exit %s)" % p.returncode)

print("\n%d passed, %d failed" % (passed, len(fails)))
sys.exit(1 if fails else 0)
