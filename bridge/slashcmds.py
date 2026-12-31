"""slashcmds.py - the list of slash commands the web page offers for ONE session (GET /slash/<local_id>).

Names come from the console process' system/init message (`slash_commands`, remembered per cli id in console_path.LAST_INIT) when the
session has run on the console; otherwise from the files the CLI itself reads (project and user .claude/commands/**/*.md,
.claude/skills/*/SKILL.md) plus the built-in names below. Descriptions: the `description:` of the command/skill file, else the table here.

kind of an entry
  send  the CLI runs it itself when it arrives as a user message in stream-json mode
  ui    the page maps it to an interface action (`ui` = action name the page knows: model, effort, perm, new, rename, stop)
  na    does nothing useful headless ("isn't available in this environment", opens a browser, needs a terminal): shown greyed with a hint
Stdlib only; read-only; never raises.
"""
import re
from pathlib import Path

NA_HINT = "not available in the web interface"

# name -> (kind, ui action or "", description)
BUILTIN = {
    "compact": ("send", "", "Summarise the conversation to free context (arguments = focus)"),
    "context": ("send", "", "Show how the context window is used"),
    "usage": ("send", "", "Show plan usage and limits"),
    "cost": ("send", "", "Show usage / cost (same as /usage)"),
    "mcp": ("send", "", "List / reconnect / enable / disable MCP servers"),
    "list-agents": ("send", "", "List the other Claude sessions"),
    "agents": ("send", "", "Where subagent files live"),
    "output-style": ("send", "", "Show or set the output style"),
    "reload-skills": ("send", "", "Re-read skills from disk"),
    "reload-plugins": ("send", "", "Re-read plugins from disk"),
    "autocompact": ("send", "", "Show the auto-compact window"),
    "advisor": ("send", "", "Show or set the advisor model (fable|opus|sonnet|off)"),
    "goal": ("send", "", "Set a goal condition for the session"),
    "color": ("send", "", "Set the session colour"),
    "config": ("send", "", "Change settings: /config key=value"),
    "init": ("send", "", "Create a CLAUDE.md for this folder (uses the model)"),
    "doctor": ("send", "", "Check the installation (uses the model, asks for tool permission)"),
    "recap": ("send", "", "Short recap of the session"),
    "insights": ("send", "", "Usage insights"),
    "security-review": ("send", "", "Security review of the pending changes"),
    "code-review": ("send", "", "Review the current diff"),
    "simplify": ("send", "", "Review changed code for reuse and simplification"),
    "loop": ("send", "", "Run a prompt repeatedly on an interval"),
    "schedule": ("send", "", "Create or manage scheduled agents"),
    "update-config": ("send", "", "Change Claude Code settings.json"),
    "verify": ("send", "", "Verify a change by running the app"),
    "debug": ("send", "", "Debug a problem"),
    "batch": ("send", "", "Run a large change in parallel batches"),
    "skill-doctor": ("send", "", "Check skills"),
    "ultrareview": ("send", "", "Deep multi-agent review"),
    "import": ("send", "", "Import memory from another assistant"),
    "team-onboarding": ("send", "", "Team onboarding"),
    "model": ("ui", "model", "Choose the model (selector in the header)"),
    "effort": ("ui", "effort", "Choose the effort level (selector in the header)"),
    "think": ("ui", "effort", "Same as /effort"),
    "permissions": ("ui", "perm", "Permission mode: manual or auto"),
    "mode": ("ui", "perm", "Permission mode: manual or auto"),
    "rename": ("ui", "rename", "Rename this session"),
    "clear": ("ui", "new", "Start a new session in this folder (a real /clear would change the session id)"),
    "new": ("ui", "new", "Start a new session in this folder"),
    "stop": ("ui", "stop", "Stop the running turn"),
    "login": ("na", "", ""), "logout": ("na", "", ""), "resume": ("na", "", ""), "ide": ("na", "", ""), "terminal-setup": ("na", "", ""),
    "vim": ("na", "", ""), "theme": ("na", "", ""), "help": ("na", "", ""), "status": ("na", "", ""), "exit": ("na", "", ""),
    "quit": ("na", "", ""), "focus": ("na", "", ""), "fast": ("na", "", ""), "extra-usage": ("na", "", "opens a browser on the computer"),
    "usage-credits": ("na", "", "opens a browser on the computer"), "heapdump": ("na", "", ""), "doctor-terminal": ("na", "", ""),
}
# names the CLI always has (shown when the session has not reported its own list yet)
DEFAULT_NAMES = ["compact", "context", "usage", "cost", "mcp", "list-agents", "init", "config", "output-style", "reload-skills", "goal",
                 "model", "effort", "permissions", "rename", "clear", "new", "stop", "code-review", "simplify", "security-review"]
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}$")


def _front(path):
    """description from the YAML front matter (first line of it); '' when none."""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            head = f.read(4000)
    except OSError:
        return ""
    m = re.match(r"\ufeff?---\s*\n(.*?)\n---", head, re.S)
    if not m:
        return ""
    lines = m.group(1).splitlines()
    for i, ln in enumerate(lines):
        mm = re.match(r"description:\s*(.*)$", ln)
        if mm:
            v = mm.group(1).strip()
            if v in (">", "|", ">-", "|-", ">+", "|+"):
                v = " ".join(x.strip() for x in lines[i + 1:i + 4] if x.startswith((" ", "\t"))).strip()
            return v.strip("\"'")[:140]
    return ""


def _scan_dir(cfg, out, source):
    """Commands and skills below one .claude-like folder."""
    cmds = Path(cfg) / "commands"
    try:
        if cmds.is_dir():
            for p in sorted(cmds.rglob("*.md"))[:300]:
                rel = p.relative_to(cmds).with_suffix("")
                name = ":".join(rel.parts)
                if NAME_RE.match(name):
                    out.setdefault(name, {"name": name, "desc": _front(p), "source": source})
        sk = Path(cfg) / "skills"
        if sk.is_dir():
            for d in sorted(sk.iterdir())[:300]:
                f = d / "SKILL.md"
                if d.is_dir() and f.is_file() and NAME_RE.match(d.name):
                    out.setdefault(d.name, {"name": d.name, "desc": _front(f), "source": source + " skill"})
    except OSError:
        pass


def scan(cwd, user_cfg):
    out = {}
    p = Path(cwd) if cwd else None
    for _ in range(5):
        if not p:
            break
        _scan_dir(p / ".claude", out, "project")
        if p.parent == p:
            break
        p = p.parent
    if user_cfg:
        _scan_dir(user_cfg, out, "user")
    return out


def listing(names, cwd, user_cfg):
    """[{name, desc, kind, ui, hint, source}]: project/user commands first, then skills and built-ins; sorted by name inside each group."""
    found = scan(cwd, user_cfg)
    base = list(dict.fromkeys([n for n in (names or []) if isinstance(n, str) and NAME_RE.match(n)]))
    live = bool(base)
    if not base:
        base = list(found) + [n for n in DEFAULT_NAMES if n not in found]
    for extra in [k for k, v in BUILTIN.items() if v[0] in ("ui", "na")] + ["cost"]:      # page-side aliases, and the commands that only say "not available" (shown greyed)
        if extra not in base:
            base.append(extra)
    items = []
    for n in base:
        f = found.get(n)
        b = BUILTIN.get(n)
        if f:
            kind, ui, desc, src = "send", "", f["desc"], f["source"]
        elif b:
            kind, ui, desc, src = b[0], b[1], b[2], "built-in"
        else:
            kind, ui, desc, src = "send", "", "", ("plugin" if ":" in n else "skill")
        if kind == "ui" and b and not f:
            pass
        hint = NA_HINT + (" (" + b[2] + ")" if b and kind == "na" and b[2] else "") if kind == "na" else ""
        items.append({"name": n, "desc": desc, "kind": kind, "ui": ui, "hint": hint, "source": src})
    order = {"project": 0, "user": 1, "project skill": 2, "user skill": 3, "skill": 4, "plugin": 5, "built-in": 6}
    items = [i for i in items if not i["name"].startswith("_")]
    items.sort(key=lambda i: (order.get(i["source"], 7), i["kind"] == "na", i["name"]))
    return {"commands": items, "live": live}
