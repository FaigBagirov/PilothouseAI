"""Connectors (MCP servers) and plugins of Claude Code for the ACTIVE account profile.

Everything goes through the claude CLI (`claude mcp ...`, `claude plugin ...`) run with the environment of the active profile
(CLAUDE_CONFIG_DIR, or none for the default one). Nothing here reads or writes the profile's files itself.
Secrets are never returned: values of environment variables and headers are not listed at all, URLs lose their query string and
user info, and token-looking words in commands and messages are masked.
"""
import json
import re
import subprocess
import tempfile
import threading
import time

NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
PLUGIN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,80}(@[A-Za-z0-9][A-Za-z0-9_.-]{0,80})?")
ENV_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}=[^\r\n\x00]{0,2000}")
HEADER_RE = re.compile(r"[A-Za-z0-9-]{1,64}:[^\r\n\x00]{0,2000}")
SECRET_WORDS = re.compile(r"(?i)((?:token|key|secret|passw(?:or)?d|auth(?:orization)?|bearer|apikey|api_key)\s*[=:]\s*|bearer\s+)\S+")
LIST_LINE = re.compile(r"^(?P<name>.+?): (?P<target>.+) - (?P<sym>\S+)\s*(?P<status>.*)$")
AVAILABLE_CACHE_S = 60
CWD = tempfile.gettempdir()          # neutral folder: no project-scoped (.mcp.json) servers are touched


def mask(text):
    text = SECRET_WORDS.sub(lambda m: m.group(1) + "***", text or "")
    text = re.sub(r"(https?://)[^/\s@]+@", r"\1", text)                  # user:password@host
    return re.sub(r"(https?://[^\s?#]+)\?\S+", r"\1?…", text)            # query strings often carry tokens


def run(exe, args, env, timeout=60):
    """-> (returncode, stdout, stderr); a timeout gives (124, "", "timed out")."""
    try:
        res = subprocess.run([exe] + list(args), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
                             env=env, cwd=CWD, stdin=subprocess.DEVNULL, creationflags=0x08000000)
        return res.returncode, res.stdout, res.stderr
    except subprocess.TimeoutExpired:
        return 124, "", "timed out"
    except OSError as e:
        return 127, "", "%s: %s" % (type(e).__name__, e)


def _json_tail(text):
    """The CLI prints either a JSON document or one JSON line (last line)."""
    text = (text or "").strip()
    for cand in (text, text.splitlines()[-1] if text else ""):
        try:
            return json.loads(cand)
        except Exception:
            continue
    i = text.find("[") if text.find("[") >= 0 else text.find("{")
    try:
        return json.loads(text[i:]) if i >= 0 else None
    except Exception:
        return None


class Extras:
    def __init__(self, claude_exe, env_func):
        self.exe, self.env = claude_exe, env_func
        self._avail = None                   # (time, config dir key, parsed `claude plugin list --available` output): repeated GETs must not start a process each
        self._avail_lock = threading.Lock()

    # ---------------- connectors (MCP) ----------------
    def mcp_list(self):
        rc, out, err = run(self.exe, ["mcp", "list"], self.env(), timeout=120)     # it health-checks every server: can take a while
        if rc != 0:
            return 502, {"error": mask((err or out).strip()[:300]) or "claude mcp list failed"}
        rows = []
        for line in out.splitlines():
            m = LIST_LINE.match(line.strip())
            if not m:
                continue
            name = m.group("name")
            readonly = name.startswith("claude.ai ") or name.startswith("plugin:")
            ok = m.group("sym") in ("✓", "√")
            rows.append({"name": name, "target": mask(m.group("target")), "ok": ok, "status": mask((m.group("sym") + " " + m.group("status")).strip()[:200]),
                         "readonly": readonly, "kind": "claude.ai" if name.startswith("claude.ai ") else ("plugin" if name.startswith("plugin:") else "own")})
        return 200, {"servers": rows}

    def mcp_add(self, d):
        name = str(d.get("name") or "").strip()
        transport = str(d.get("transport") or "stdio").strip()
        if not NAME_RE.fullmatch(name):
            return 400, {"error": "name: 1..64 letters, digits, . _ -"}
        if transport not in ("stdio", "http", "sse"):
            return 400, {"error": "transport must be stdio, http or sse"}
        env_pairs = [str(x) for x in (d.get("env") or []) if str(x).strip()][:30]
        headers = [str(x) for x in (d.get("headers") or []) if str(x).strip()][:30]
        if not all(ENV_RE.fullmatch(x) for x in env_pairs):
            return 400, {"error": "environment values must look like KEY=value"}
        if not all(HEADER_RE.fullmatch(x) for x in headers):
            return 400, {"error": "headers must look like Name: value"}
        if transport == "stdio":
            command = str(d.get("command") or "").strip()
            args = [str(a) for a in (d.get("args") or [])][:60]
            if not command or command.startswith("-") or "\n" in command:
                return 400, {"error": "command is required"}
            cli = ["mcp", "add", name, "-s", "user"]
            for e in env_pairs:
                cli += ["-e", e]
            cli += ["--", command] + args
        else:
            url = str(d.get("url") or "").strip()
            if not re.fullmatch(r"https?://[^\s]{3,1000}", url):
                return 400, {"error": "url must start with http:// or https://"}
            cli = ["mcp", "add", name, url, "-s", "user", "-t", transport]
            for h in headers:
                cli += ["-H", h]
        rc, out, err = run(self.exe, cli, self.env(), timeout=60)
        text = mask((out + "\n" + err).strip())
        text = re.sub(r"\n?File modified:.*", "", text).strip()
        if rc != 0:
            return 409, {"error": text[:400] or "claude mcp add failed"}
        return 200, {"ok": True, "message": text[:300]}

    def mcp_remove(self, name):
        name = str(name or "").strip()
        if name.startswith("claude.ai ") or name.startswith("plugin:"):
            return 400, {"error": "this connector belongs to the account or to a plugin: manage it there"}
        if not NAME_RE.fullmatch(name):
            return 400, {"error": "bad name"}
        rc, out, err = run(self.exe, ["mcp", "remove", name, "-s", "user"], self.env(), timeout=60)
        if rc != 0:
            return 409, {"error": mask((err or out).strip()[:300]) or "claude mcp remove failed"}
        return 200, {"ok": True}

    # ---------------- plugins ----------------
    def plugins_list(self):
        env = self.env()
        rc1, out1, err1 = run(self.exe, ["plugin", "list", "--json"], env, timeout=60)
        rc2, out2, err2 = run(self.exe, ["plugin", "marketplace", "list", "--json"], env, timeout=60)
        if rc1 != 0:
            return 502, {"error": mask((err1 or out1).strip()[:300]) or "claude plugin list failed"}
        inst = _json_tail(out1)
        mk = _json_tail(out2) if rc2 == 0 else []
        plugins = [{"id": p.get("id"), "version": p.get("version"), "scope": p.get("scope"), "enabled": bool(p.get("enabled"))}
                   for p in (inst if isinstance(inst, list) else []) if isinstance(p, dict) and p.get("id")]
        markets = [{"name": m.get("name"), "source": m.get("source"), "repo": m.get("repo") or m.get("url") or m.get("path")}
                   for m in (mk if isinstance(mk, list) else []) if isinstance(m, dict) and m.get("name")]
        return 200, {"plugins": plugins, "marketplaces": markets}

    def plugins_available(self, q="", limit=40):
        env = self.env()
        key = (env or {}).get("CLAUDE_CONFIG_DIR") or ""
        with self._avail_lock:               # one process at a time; an answer younger than 60 s is reused (a GET route must not be a way to start processes in a loop)
            hit = self._avail
            if hit and hit[1] == key and time.monotonic() - hit[0] < AVAILABLE_CACHE_S:
                d = hit[2]
            else:
                rc, out, err = run(self.exe, ["plugin", "list", "--available", "--json"], env, timeout=90)
                if rc != 0:
                    return 502, {"error": mask((err or out).strip()[:300]) or "claude plugin list failed"}
                d = _json_tail(out) or {}
                self._avail = (time.monotonic(), key, d)
        installed = {p.get("id") for p in d.get("installed", []) if isinstance(p, dict)}
        q = (q or "").strip().lower()
        rows = []
        for p in d.get("available", []):
            if not isinstance(p, dict) or not p.get("pluginId") or p["pluginId"] in installed:
                continue
            hay = ((p.get("name") or "") + " " + (p.get("description") or "")).lower()
            if q and q not in hay:
                continue
            rows.append({"id": p["pluginId"], "name": p.get("name"), "description": (p.get("description") or "")[:200],
                         "marketplace": p.get("marketplaceName"), "installs": p.get("installCount") or 0})
        rows.sort(key=lambda r: -r["installs"])
        return 200, {"available": rows[:max(1, min(limit, 100))], "total": len(rows)}

    def plugin_action(self, action, d):
        env = self.env()
        self._avail = None                   # installed / available lists change
        if action in ("install", "uninstall", "enable", "disable"):
            pid = str(d.get("plugin") or "").strip()
            if not PLUGIN_RE.fullmatch(pid):
                return 400, {"error": "plugin id must look like name or name@marketplace"}
            cli = ["plugin", action, pid, "--json"] + (["-s", "user"] if action in ("install", "uninstall") else [])
            sha = str(d.get("accept_command") or "")
            if action == "install" and sha:
                if not re.fullmatch(r"[0-9a-f]{64}", sha):
                    return 400, {"error": "bad confirmation"}
                cli += ["--accept-command", sha]
        elif action == "marketplace_add":
            src = str(d.get("source") or "").strip()
            if not src or src.startswith("-") or len(src) > 400 or "\n" in src:
                return 400, {"error": "source: a GitHub repo (owner/repo), a git URL or a folder path"}
            cli = ["plugin", "marketplace", "add", src, "--scope", "user", "--json"]
        elif action in ("marketplace_remove", "marketplace_update"):
            name = str(d.get("name") or "").strip()
            if not NAME_RE.fullmatch(name):
                return 400, {"error": "bad marketplace name"}
            cli = ["plugin", "marketplace", "remove" if action == "marketplace_remove" else "update", name]
        else:
            return 404, {"error": "unknown action"}
        rc, out, err = run(self.exe, cli, env, timeout=240)
        obj = _json_tail(out) if isinstance(_json_tail(out), dict) else {}
        msg = mask(str(obj.get("message") or (err or out)).strip())[:500]
        shown = obj.get("shownCommand")
        if rc != 0 and isinstance(shown, dict) and shown.get("sha256"):
            return 409, {"needs_confirm": True, "command": mask(str(shown.get("command") or shown)[:400]), "sha256": shown["sha256"],
                         "error": "this plugin is installed by running a command declared by its marketplace; confirm it first"}
        if rc != 0:
            return 409, {"error": msg or "the command failed"}
        return 200, {"ok": True, "message": msg}
