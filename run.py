#!/usr/bin/env python3
"""Cross-platform launcher for PilothouseAI.

    python run.py start [web|bridge|litellm|all]     start detached services (default: all enabled ones)
    python run.py stop  [web|bridge|litellm|all]     stop ONLY the processes this launcher started (pid files)
    python run.py status                             show what runs and whether it answers
    python run.py env [web|bridge|litellm]           print the environment that would be given to a service (secrets hidden)
    python run.py run web|bridge|litellm             run one service in the foreground (for debugging / service managers)
    python run.py supervise                          stay in the foreground and (re)start the enabled services every 30 s if they are down
                                                     (this is what the Task Scheduler / systemd job should run)

Settings come from config.toml (copy config.example.toml). Secrets (API keys, password) come from the process environment or from the
.env file named in [general] env_file; they are never written to config.toml.
The services themselves only read environment variables, so you can also start them by hand: see "env" for the names.
"""
import argparse
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

try:
    import tomllib
except ImportError:                                   # Python 3.10: the "tomli" package (in requirements.txt) has the same API
    try:
        import tomli as tomllib
    except ImportError:
        tomllib = None

ROOT = Path(__file__).resolve().parent
SERVICES = ("litellm", "tts", "bridge", "web")               # start order; stop is the reverse
IS_WIN = os.name == "nt"
SECRET_HINTS = ("KEY", "PASSWORD", "SECRET", "TOKEN")


# ---------------------------------------------------------------------------------------------- config
def load_config(path):
    p = Path(path)
    if not p.exists():
        if str(path) != "config.toml":
            sys.exit("config file not found: %s" % path)
        return {}
    if tomllib is None:
        sys.exit("Reading config.toml needs Python 3.11+ or the 'tomli' package (pip install tomli)")
    with open(p, "rb") as f:
        return tomllib.load(f)


def parse_env_file(path):
    out = {}
    try:
        for line in Path(path).read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            v = v.strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                v = v[1:-1]
            out[k.strip()] = v
    except OSError:
        pass
    return out


def get(cfg, section, key, default=None):
    v = cfg.get(section, {}).get(key, default)
    return default if v is None else v


def abspath(p, base):
    if not p:
        return ""
    q = Path(os.path.expandvars(os.path.expanduser(str(p))))
    return str(q if q.is_absolute() else (base / q).resolve())


class Ctx:
    def __init__(self, config_path):
        self.config_path = Path(config_path).resolve() if Path(config_path).exists() else Path(config_path)
        self.cfg = load_config(config_path)
        self.base = self.config_path.parent if self.config_path.exists() else Path.cwd()
        self.data = Path(abspath(get(self.cfg, "general", "data_dir", "data"), self.base))
        self.run_dir = self.data / "run"
        self.log_dir = self.data / "logs"
        self.python = get(self.cfg, "general", "python", "") or sys.executable
        envf = get(self.cfg, "general", "env_file", ".env")
        self.dotenv = parse_env_file(abspath(envf, self.base)) if envf else {}

    # ---- ports / urls
    def port(self, svc):
        return {"web": int(get(self.cfg, "web", "port", 8085)), "bridge": int(get(self.cfg, "bridge", "port", 8786)),
                "litellm": int(get(self.cfg, "litellm", "port", 8090)), "tts": int(get(self.cfg, "tts", "port", 8002))}[svc]

    def host(self, svc):
        return {"web": get(self.cfg, "web", "host", "127.0.0.1"), "bridge": get(self.cfg, "bridge", "host", "127.0.0.1"),
                "litellm": get(self.cfg, "litellm", "host", "127.0.0.1"), "tts": "127.0.0.1"}[svc]

    def enabled(self, svc):
        if svc == "litellm":
            return bool(get(self.cfg, "litellm", "enabled", True))
        if svc == "bridge":
            return bool(get(self.cfg, "bridge", "enabled", True))
        if svc == "tts":                              # the bundled Silero server; only when [tts] enabled = true and no external url is given
            return bool(get(self.cfg, "tts", "enabled", False)) and not get(self.cfg, "tts", "url", "")
        return True

    def tts_url(self):
        """The speech endpoint the web server uses: the explicit [tts] url, else the bundled server when it is enabled, else '' (TTS off)."""
        url = get(self.cfg, "tts", "url", "")
        if url:
            return url
        if get(self.cfg, "tts", "enabled", False):
            return "http://127.0.0.1:%d/v1/audio/speech" % self.port("tts")
        return ""

    def bridge_dir(self):
        return abspath(get(self.cfg, "bridge", "dir", "") or str(self.data / "bridge"), self.base)

    def web_data(self):
        return abspath(get(self.cfg, "web", "data_dir", "") or str(self.data / "web"), self.base)

    # ---- environment for a service
    def env_for(self, svc):
        c, B = self.cfg, self.base
        e = dict(os.environ)
        for k, v in self.dotenv.items():
            e.setdefault(k, v)                        # the real environment wins over .env
        e["PYTHONIOENCODING"] = "utf-8"
        e["PYTHONUTF8"] = "1"

        def put(name, value):
            if value is None or value == "":
                return
            if isinstance(value, bool):
                value = "1" if value else "0"
            e[name] = str(value)

        bdir = self.bridge_dir()
        token_file = abspath(get(c, "bridge", "token_file", "") or str(Path(bdir) / "state" / "bridge_token.key"), B)
        # [fs] read-only file viewer and Checklist lookup: empty roots = nothing is served. The config file and the .env file are always private.
        envf = get(c, "general", "env_file", ".env")
        fs_private = [str(self.config_path)] + ([abspath(envf, B)] if envf else []) + [abspath(x, B) for x in get(c, "fs", "private", [])]
        put("FS_ROOTS", os.pathsep.join(abspath(x, B) for x in get(c, "fs", "roots", [])))
        put("FS_PRIVATE", os.pathsep.join(fs_private))
        put("FS_MAX_FILE_MB", get(c, "fs", "max_file_mb", ""))
        if svc == "web":
            # the web process also needs the Claude config / accounts folders: the file viewer keeps them private (fsroots.py)
            put("BRIDGE_CLAUDE_DIR", abspath(get(c, "claude", "config_dir", ""), B))
            put("CLAUDE_ACC_ROOT", abspath(get(c, "claude", "accounts_root", ""), B))
            put("WEB_HOST", self.host("web"))
            put("WEB_PORT", self.port("web"))
            put("WEB_SIMPLE_DATA_DIR", self.web_data())
            put("WEB_SIMPLE_WORKDIR", abspath(get(c, "web", "default_workdir", ""), B))
            put("WEB_SIMPLE_DEFAULT_MODEL", get(c, "web", "default_model", ""))
            put("WEB_SIMPLE_AUTH_ENABLED", get(c, "web", "auth_enabled", False))
            put("WEB_ACCESS_ENABLED", get(c, "web", "web_access_enabled", False))
            put("WEB_TRUSTED_PROXY", get(c, "web", "trusted_proxy", False))
            put("WEB_LOCAL_KEY_ROUTES", get(c, "web", "local_key_routes", False))
            put("WEB_SIMPLE_TOKEN_REFRESH_AFTER", get(c, "web", "token_refresh_after", ""))
            put("WEB_SIMPLE_2FA_FILE", abspath(get(c, "web", "twofa_file", "") or str(Path(self.web_data()) / "auth_2fa.json"), B))
            put("WEB_GZIP", get(c, "web", "gzip", True))
            put("WEB_THREAD_DELTA", get(c, "web", "thread_delta", True))
            put("WEB_DATA_SAVER", get(c, "web", "data_saver", "auto"))
            put("WEB_IMAGES_ON_TAP", get(c, "web", "images_on_tap", "phone"))
            put("WEB_RAISE_PRIORITY", get(c, "web", "raise_priority", False))
            lp = get(c, "litellm", "url", "") or "http://%s:%d/v1" % (self.host("litellm"), self.port("litellm"))
            put("LITELLM_PROXY_URL", lp)
            put("GATEWAY_TIMEOUT", get(c, "litellm", "timeout", ""))
            put("TRANSCRIBE_MODEL", get(c, "models", "transcribe", ""))
            put("TRANSCRIBE_FALLBACK_MODEL", get(c, "models", "transcribe_fallback", ""))
            put("TRANSCRIBE_LANGUAGE", get(c, "models", "transcribe_language", ""))
            put("TRANSCRIBE_PROMPT", get(c, "models", "transcribe_prompt", ""))
            put("TRANSCRIBE_MAX_MB", get(c, "models", "transcribe_max_mb", ""))
            put("STT_TINYASR_EXE", get(c, "stt", "tinyasr_exe", ""))
            put("STT_TINYASR_MODELS", get(c, "stt", "tinyasr_models", ""))
            put("STT_LOCAL_PYTHON", get(c, "stt", "local_python", ""))
            put("STT_LOCAL_TMP", get(c, "stt", "local_tmp", ""))
            put("ANALYZE_IMAGE_MODEL", get(c, "models", "analyze_image", ""))
            put("SUBAGENT_MAX_DEPTH", get(c, "subagents", "max_depth", ""))
            put("SUBAGENT_MAX_STEPS", get(c, "subagents", "max_steps", ""))
            put("TTS_URL", self.tts_url())
            put("TTS_RATE_PER_MIN", get(c, "tts", "rate_per_min", ""))
            put("CLAUDE_BRIDGE_URL", "http://%s:%d" % (self.host("bridge"), self.port("bridge")))
            put("CLAUDE_BRIDGE_TOKEN_FILE", token_file)
            put("BRIDGE_DIR", bdir)
            put("BRIDGE_USER_HOME", abspath(get(c, "bridge", "user_home", ""), B))
            put("CLAUDE_BRIDGE_UPLOADS", abspath(get(c, "bridge", "uploads_dir", ""), B))
            roots = [abspath(r, B) for r in get(c, "images", "roots", [])]
            put("CLAUDE_IMAGE_ROOTS", os.pathsep.join(roots))
            put("CLAUDE_HOME", abspath(get(c, "claude", "config_dir", ""), B))
            put("CLAUDE_EXE", abspath(get(c, "claude", "exe", ""), B))
            put("CLAUDE_APP_DATA", abspath(get(c, "claude", "app_data_dir", ""), B))
            e["CLAUDE_MODELS"] = json.dumps([str(x) for x in get(c, "claude", "models", [])])
            put("CLAUDE_MODELS_FROM_DOCS", get(c, "claude", "models_from_docs", False))
            put("PUSH_VAPID_SUBJECT", get(c, "push", "vapid_subject", ""))
            put("PUSH_EXTRA_HOSTS", ",".join(get(c, "push", "extra_hosts", [])))
            put("PUSH_VAPID_FILE", abspath(get(c, "push", "vapid_file", "") or str(Path(self.web_data()) / "push_vapid.json"), B))
            put("PUSH_SUBS_FILE", abspath(get(c, "push", "subs_file", "") or str(Path(self.web_data()) / "push_subs.json"), B))
            put("BRIDGE_SEND_ALLOW", ",".join(get(c, "bridge", "send_allow", [])))
            put("BRIDGE_POOL_STATS_S", get(c, "bridge", "pool_stats_s", ""))
            put("BRIDGE_KEEPALIVE_IDLE_S", get(c, "bridge", "keepalive_idle_s", ""))      # the pool drops idle sockets 5 s before the bridge does
            put("BRIDGE_POOL_LOG", abspath(get(c, "bridge", "pool_log", ""), B))
            for name, key in (("WEB_SIMPLE_MCP_CMD", "cmd"), ("WEB_SIMPLE_GAME_MCP_CMD", "game_cmd"), ("WEB_SIMPLE_MCP_WAIT_CMD", "wait_cmd")):
                v = get(c, "mcp", key, [])
                if v:
                    e[name] = json.dumps(v)
        elif svc == "bridge":
            put("BRIDGE_HOST", self.host("bridge"))
            put("BRIDGE_PORT", self.port("bridge"))
            put("BRIDGE_DIR", bdir)
            put("BRIDGE_USER_HOME", abspath(get(c, "bridge", "user_home", ""), B))
            put("BRIDGE_CLAUDE_DIR", abspath(get(c, "claude", "config_dir", ""), B))
            put("CLAUDE_ACC_ROOT", abspath(get(c, "claude", "accounts_root", ""), B))
            put("CLAUDE_EXE", abspath(get(c, "claude", "exe", ""), B))
            put("CLAUDE_APP_DATA", abspath(get(c, "claude", "app_data_dir", ""), B))
            put("CLAUDE_BRIDGE_TOKEN_FILE", token_file)
            put("BRIDGE_TRASH_DIR", abspath(get(c, "bridge", "trash_dir", ""), B))
            put("BRIDGE_PROTECTED_PATHS", os.pathsep.join(abspath(x, B) for x in get(c, "bridge", "protected_paths", [])))
            put("BRIDGE_MAX_THREADS", get(c, "bridge", "max_threads", ""))
            put("BRIDGE_KEEPALIVE_IDLE_S", get(c, "bridge", "keepalive_idle_s", ""))
            put("BRIDGE_READ_CACHE", get(c, "bridge", "read_cache", True))
            put("BRIDGE_READ_CACHE_PATH", abspath(get(c, "bridge", "read_cache_path", ""), B))
            put("BRIDGE_READ_CACHE_MAX_MB", get(c, "bridge", "read_cache_max_mb", ""))
            put("BRIDGE_SESSIONS_TTL", get(c, "bridge", "sessions_ttl_s", ""))
            put("BRIDGE_RAISE_PRIORITY", get(c, "bridge", "raise_priority", False))
            put("BRIDGE_SPAWN_AUTO_ALLOWED", get(c, "bridge", "spawn_auto_allowed", True))
            put("BRIDGE_APP_LIVE_S", get(c, "bridge", "app_live_s", ""))
            put("BRIDGE_LIMIT_AUTO_CONTINUE", get(c, "bridge", "limit_auto_continue", True))
            put("BRIDGE_LIMIT_RETRY_TEXT", get(c, "bridge", "limit_retry_text", ""))
            put("BRIDGE_PASS_ENV_API_KEY", get(c, "bridge", "pass_env_api_key", False))
            put("BRIDGE_TERMINAL", get(c, "bridge", "terminal", "auto"))
            words = get(c, "checklist", "words", [])
            if words:                                 # empty = the English defaults of bridge/checklist.py
                e["CHECKLIST_WORDS"] = json.dumps([str(x) for x in words], ensure_ascii=True)
            put("IFACE_META_FILE", abspath(get(c, "bridge", "meta_file", "") or str(Path(self.web_data()) / "claude_meta.json"), B))
            put("WEB_SIMPLE_DATA_DIR", self.web_data())
            k = "console"
            put("CONSOLE_AUTO", get(c, k, "auto", ""))
            put("CONSOLE_AUTO_IDLE", get(c, k, "auto_idle_seconds", ""))
            put("CONSOLE_RIVAL_POLICY", get(c, k, "rival_policy", ""))
            put("CONSOLE_PERMISSION_DEFAULT", get(c, k, "permission_default", ""))
            put("CONSOLE_IDLE_CLOSE_MIN", get(c, k, "idle_close_minutes", ""))
            put("CONSOLE_THINKING_DISPLAY", get(c, k, "thinking_display", ""))
            put("CONSOLE_STRICT_MCP", get(c, k, "strict_mcp", ""))
            for key, name in (("no_instructions_excludes", "CONSOLE_NO_INSTR_EXCLUDES"), ("no_instructions_deny_read", "CONSOLE_NO_INSTR_DENY_READ")):
                lst = get(c, k, key, [])
                if lst:
                    e[name] = json.dumps([str(x) for x in lst], ensure_ascii=True)
            put("IFACE_MCP", get(c, k, "interface_mcp", ""))
            put("BRIDGE_HOST_LOG_MB", get(c, k, "host_log_mb", ""))
            put("BRIDGE_MIN_FREE_COMMIT_MB", get(c, k, "min_free_commit_mb", ""))
        elif svc == "tts":
            put("SILERO_PORT", self.port("tts"))
            put("SILERO_DEVICE", get(c, "tts", "device", "auto"))
            put("SILERO_MODEL_DIR", abspath(get(c, "tts", "model_dir", "") or str(self.data / "tts" / "models"), B))
        elif svc == "litellm":
            pass                                      # provider keys and LITELLM_MASTER_KEY come from the environment / .env
        return e

    # ---- command line
    def command(self, svc):
        if svc == "web":
            return [self.python, "server.py"], ROOT / "web"
        if svc == "bridge":
            return [self.python, "bridge_service.py"], ROOT / "bridge"
        if svc == "tts":
            return [get(self.cfg, "tts", "python", "") or self.python, "silero_server.py"], ROOT / "tts"
        cfgfile = abspath(get(self.cfg, "litellm", "config", "web/config.yaml"), self.base)
        exe = get(self.cfg, "litellm", "command", "") or "litellm"
        return [exe, "--config", cfgfile, "--host", self.host("litellm"), "--port", str(self.port("litellm"))], ROOT / "web"


# ---------------------------------------------------------------------------------------------- processes
def pid_file(ctx, svc):
    return ctx.run_dir / (svc + ".pid")


def read_pid(ctx, svc):
    try:
        return int(pid_file(ctx, svc).read_text().strip())
    except (OSError, ValueError):
        return 0


def pid_alive(pid):
    if pid <= 0:
        return False
    if IS_WIN:
        out = subprocess.run(["tasklist", "/FI", "PID eq %d" % pid, "/NH"], capture_output=True, text=True).stdout
        return str(pid) in out
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def health(ctx, svc, timeout=3):
    host = ctx.host(svc)
    host = "127.0.0.1" if host in ("0.0.0.0", "::") else host
    path = {"web": "/api/features", "bridge": "/health", "litellm": "/health/liveliness", "tts": "/health"}[svc]
    try:
        with urllib.request.urlopen("http://%s:%d%s" % (host, ctx.port(svc), path), timeout=timeout) as r:
            return r.status < 500
    except urllib.error.HTTPError as e:
        return e.code < 500                           # 401 = the web server answers but wants a login
    except Exception:
        return False


def bind_refusal(ctx, svc):
    """Error text when the web server would run without a login on a non-loopback address (see web/bindguard.py), else None."""
    if svc != "web":
        return None
    sys.path.insert(0, str(ROOT / "web"))
    import bindguard
    e = ctx.env_for("web")
    return bindguard.bind_refusal(e.get("WEB_HOST", "127.0.0.1"), e.get("WEB_SIMPLE_AUTH_ENABLED", "0") == "1")


def start(ctx, svc):
    refusal = bind_refusal(ctx, svc)
    if refusal:
        print("%-8s %s" % (svc, refusal))
        return False
    pid = read_pid(ctx, svc)
    if pid and pid_alive(pid):
        print("%-8s already running (pid %d)" % (svc, pid))
        return True
    if health(ctx, svc, 1):
        print("%-8s port %d already answers (not started by this launcher; left alone)" % (svc, ctx.port(svc)))
        return True
    cmd, cwd = ctx.command(svc)
    ctx.run_dir.mkdir(parents=True, exist_ok=True)
    ctx.log_dir.mkdir(parents=True, exist_ok=True)
    log = open(ctx.log_dir / (svc + ".log"), "ab")
    kw = {"cwd": str(cwd), "env": ctx.env_for(svc), "stdin": subprocess.DEVNULL, "stdout": log, "stderr": subprocess.STDOUT}
    if IS_WIN:
        # The service must survive this launcher and must NOT be tied to a job object it could be killed with.
        # (The bridge itself starts its console hosts with CREATE_BREAKAWAY_FROM_JOB.)
        kw["creationflags"] = 0x00000008 | 0x00000200 | 0x08000000     # DETACHED_PROCESS | NEW_PROCESS_GROUP | NO_WINDOW
    else:
        kw["start_new_session"] = True
    try:
        p = subprocess.Popen(cmd, **kw)
    except FileNotFoundError:
        print("%-8s cannot start: %s not found" % (svc, cmd[0]))
        return False
    pid_file(ctx, svc).write_text(str(p.pid))
    for _ in range(60):
        time.sleep(0.5)
        if p.poll() is not None:
            print("%-8s exited with code %s, see %s" % (svc, p.returncode, ctx.log_dir / (svc + ".log")))
            return False
        if health(ctx, svc, 1):
            print("%-8s started (pid %d) on %s:%d" % (svc, p.pid, ctx.host(svc), ctx.port(svc)))
            return True
    print("%-8s started (pid %d) but does not answer yet; see %s" % (svc, p.pid, ctx.log_dir / (svc + ".log")))
    return True


def stop(ctx, svc):
    pid = read_pid(ctx, svc)
    if not pid or not pid_alive(pid):
        print("%-8s not running (no live pid file)" % svc)
        pid_file(ctx, svc).unlink(missing_ok=True)
        return
    # No process-tree kill on purpose: the bridge's console hosts must survive a bridge restart.
    if IS_WIN:
        # A venv's python.exe is a small launcher that starts the real interpreter as its child: stop that child too, but only
        # a direct child that runs the same script (never the console hosts, which run console_host.py).
        script = Path(ctx.command(svc)[0][-1]).name if svc != "litellm" else ""
        if svc == "litellm":
            # litellm.exe -> venv python -> base python is a three-level chain, and the gateway has no detached children to protect
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
        elif script:
            ps =("Get-CimInstance Win32_Process -Filter 'ParentProcessId=%d' | Where-Object { $_.CommandLine -like '*%s*' } "
                  "| ForEach-Object { $_.ProcessId }" % (pid, script))
            out = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True).stdout
            for child in [int(x) for x in out.split() if x.isdigit()]:
                subprocess.run(["taskkill", "/PID", str(child), "/F"], capture_output=True)
        subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True)
    else:
        import signal
        os.kill(pid, signal.SIGTERM)
    for _ in range(20):
        if not pid_alive(pid):
            break
        time.sleep(0.5)
    pid_file(ctx, svc).unlink(missing_ok=True)
    print("%-8s stopped (pid %d)" % (svc, pid))


def pick(ctx, which, only_enabled=True):
    if which in (None, "all"):
        return [s for s in SERVICES if (ctx.enabled(s) or not only_enabled)]
    return [which]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["start", "stop", "status", "env", "run", "supervise"])
    ap.add_argument("service", nargs="?", choices=list(SERVICES) + ["all"])
    ap.add_argument("--config", default=os.environ.get("PILOTHOUSE_CONFIG") or os.environ.get("CLAUDE_WEB_CONFIG", "config.toml"))
    a = ap.parse_args()
    ctx = Ctx(a.config)
    if a.command == "start":
        ok = True
        for s in pick(ctx, a.service):
            ok = start(ctx, s) and ok
        return 0 if ok else 1
    if a.command == "supervise":
        print("supervising: %s (Ctrl+C to stop the supervisor; the services keep running)" % ", ".join(pick(ctx, None)), flush=True)
        while True:
            for s in pick(ctx, None):
                try:
                    start(ctx, s)
                except Exception as e:                  # a supervisor must not die
                    print("%s: %s: %s" % (s, type(e).__name__, e), flush=True)
            time.sleep(30)
    if a.command == "stop":
        for s in reversed(pick(ctx, a.service, only_enabled=False)):
            stop(ctx, s)
        return 0
    if a.command == "status":
        for s in SERVICES:
            if s == "tts" and not ctx.enabled(s):
                continue                                  # the bundled TTS server is optional: nothing to report while it is off
            pid = read_pid(ctx, s)
            print("%-8s %-9s pid=%-7s answers=%s%s" % (s, "enabled" if ctx.enabled(s) else "disabled", pid if pid and pid_alive(pid) else "-",
                                                      health(ctx, s), "" if ctx.enabled(s) else "  (not managed)"))
        return 0
    if not a.service or a.service == "all":
        ap.error("this command needs one service")
    if a.command == "env":
        base = dict(os.environ)
        for k, v in sorted(ctx.env_for(a.service).items()):
            if k in base and base[k] == v and k not in ("PYTHONUTF8",):
                continue
            print("%s=%s" % (k, "***" if any(h in k.upper() for h in SECRET_HINTS) else v))
        return 0
    refusal = bind_refusal(ctx, a.service)
    if refusal:
        print(refusal, file=sys.stderr)
        return 2
    cmd, cwd = ctx.command(a.service)
    return subprocess.call(cmd, cwd=str(cwd), env=ctx.env_for(a.service))


if __name__ == "__main__":
    sys.exit(main())
