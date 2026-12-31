"""Account profiles for the console processes of the PilothouseAI bridge.

A profile is a CLAUDE_CONFIG_DIR. The default profile is the configured default folder (config.toml [claude] config_dir, else <user_home>/.claude);
no variable is set for it when it is the OS user's ~/.claude (what a plain `claude` uses), else CLAUDE_CONFIG_DIR points every process of it there. Every other profile lives in
<ACC_ROOT>\\<name> (default ~/.claude-acc/<name>) and shares the conversation history with the default one: its `projects`
folder is a directory junction (mklink /J, no administrator rights) to <default folder>/projects, so every transcript stays in one place.
A few harmless helper items (skills, agents, commands folders as junctions; CLAUDE.md and settings.json as hard links) are shared the same way
so that a session behaves the same under any account. Credentials are NEVER read, copied or linked here: the person logs in by hand with
the command that add() returns (or with the sign-in window, open_login_window). Only `claude auth status` (JSON without secrets) is run, and only
these keys of it are kept.

Settings file: <BASE>/accounts.json  {"active": "default", "relay": false, "accounts": [{"name": ..., "dir": ..., "kind": "sub" | "api"}]}

kind "api" = a PAID profile: its sign-in is `claude auth login --console` (Anthropic Console, API credits) and/or an optional key file
<BASE>/state/api_keys/<name>.key that env() hands to the console processes of THAT profile only as ANTHROPIC_API_KEY. An api profile is never the
active (common) account: a session uses it only when the user switched that session to it (console_path.Manager.account_for). env() of every other
profile removes ANTHROPIC_API_KEY / ANTHROPIC_AUTH_TOKEN (unless BRIDGE_PASS_ENV_API_KEY=1), so nothing bills the API by accident.
env() of an api profile also removes ANTHROPIC_BASE_URL / ANTHROPIC_CUSTOM_HEADERS inherited from the bridge (same switch). Marking an api
profile as "sub" again deletes its key file.
The key is never read for display, logged or returned; the key file gets an owner-only ACL (best effort, reported when it fails).
"""
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

import atomicio
import privfile

API_ENV_VARS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN")     # removed from the environment of a console process (unless BRIDGE_PASS_ENV_API_KEY=1): each of them outranks the login of the profile
API_ROUTE_VARS = ("ANTHROPIC_BASE_URL", "ANTHROPIC_CUSTOM_HEADERS")  # removed for api profiles: the key must go to the real API only
KINDS = ("sub", "api")
NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}")
NOTE_MAX = 120
STATUS_KEYS = ("loggedIn", "authMethod", "apiKeySource", "apiProvider", "email", "subscriptionType", "orgName")
SHARED_DIRS = ("skills", "agents", "commands")          # junctions, only when the default profile has them
SHARED_FILES = ("CLAUDE.md", "settings.json")           # hard links, only when the default profile has them
UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
TERMINAL_GAP = 5.0                                      # seconds between two "open in terminal" windows (one limit for all sessions)
TERMINAL_MODE = (os.environ.get("BRIDGE_TERMINAL") or "auto").strip().lower()      # auto = Windows Terminal when installed, else a console window; console; off = command only
LOGIN_GAP = 10.0                                        # seconds between two "open the sign-in window" requests (one limit for all profiles)
LOGIN_UNSAFE = set("'\"`$;&|<>%^") | {chr(i) for i in range(32)}   # none of these may be in a path that goes into the command line
KEY_PREFIX = "sk-ant-"                                  # every Anthropic API key starts with this
KEY_MIN, KEY_MAX = 20, 400                              # real keys are ~100-110 characters; 400 is also what _api_key() accepts when it reads the file
KEY_CHARS_RE = re.compile(r"[A-Za-z0-9_-]+")
CHECK_GAP = 5.0                                         # seconds between two "Check key" requests (each one is a PAID call)
CHECK_URL = "https://api.anthropic.com/v1/messages"     # BRIDGE_API_CHECK_URL replaces it in test stacks only (BRIDGE_STUB_WINDOWS=1)
CHECK_MODEL = "claude-haiku-4-5"                        # a small model: the check asks for ONE output token
POWERSHELL = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
NO_WINDOW = 0x08000000
NEW_CONSOLE = 0x00000010


def _truthy(v):
    return str(v or "").strip().lower() in ("1", "true", "yes", "on")


def os_home():
    """Home folder of the OS user, as the claude CLI resolves it (USERPROFILE / HOME)."""
    return Path(os.path.expanduser("~"))


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None                                        # a 3xx is reported as an HTTPError: the x-api-key header must never follow a redirect


def _read(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except Exception:
        return default


class Accounts:
    def __init__(self, base, user_home, claude_exe, acc_root=None, default_dir=None):
        self.file = Path(base) / "accounts.json"
        self.home = Path(user_home)
        self.default_dir = Path(default_dir) if default_dir else self.home / ".claude"   # the default profile (BRIDGE_CLAUDE_DIR of the service)
        self.acc_root = Path(acc_root or os.environ.get("CLAUDE_ACC_ROOT") or (self.home / ".claude-acc"))
        self.claude_exe = claude_exe
        self.iface = None                      # {"url", "token_file", "meta_file"}: set by the service, same dict as for the console processes
        self.lock = threading.Lock()
        self._status = {}                      # name -> (time, dict)
        self.log = lambda msg, *a: None        # set by the service (blog.info)
        self._login_lock = threading.Lock()
        self._check_lock = threading.Lock()
        self._key_lock = threading.RLock()     # one writer / remover of key files at a time (same temp file name per account)
        self._login_last = -1e9                # time.monotonic() of the last sign-in window request
        self._check_last = -1e9
        self._login_pending = {}               # name -> time.time() of its sign-in window: its status is re-read every 3 s for 10 minutes
        self._login_pre = {}                   # name -> e-mail (lower case) the profile had when its sign-in window was opened (None = signed out / unknown)
        self._login_rejected = {}              # name -> {"email", "other", "t"}: the last sign-in that landed on an e-mail already used by another profile (undone)

    # ---------------- stored settings ----------------
    def _load(self):
        d = _read(self.file, {})
        if not isinstance(d, dict):
            d = {}
        accs = [dict(a, kind="api" if a.get("kind") == "api" else "sub") for a in d.get("accounts", [])
                if isinstance(a, dict) and NAME_RE.fullmatch(str(a.get("name", ""))) and a.get("dir")]
        return {"active": str(d.get("active") or "default"), "relay": bool(d.get("relay", False)), "accounts": accs}

    def _save(self, d):
        atomicio.write_json(self.file, d)

    def relay_enabled(self):
        return self._load()["relay"]

    def set_relay(self, on):
        with self.lock:
            d = self._load()
            d["relay"] = bool(on)
            self._save(d)
        return d["relay"]

    def names(self):
        return ["default"] + [a["name"] for a in self._load()["accounts"]]

    def dir_of(self, name):
        if name == "default":
            return str(self.default_dir)
        for a in self._load()["accounts"]:
            if a["name"] == name:
                return a["dir"]
        return None

    def kind_of(self, name):
        """"api" for a paid (Console / API-key) profile, else "sub"."""
        for a in self._load()["accounts"]:
            if a["name"] == name:
                return a["kind"]
        return "sub"

    def is_api(self, name):
        return self.kind_of(name) == "api"

    def active_name(self):
        """The common account for sessions without their own choice. Never an api profile (even if accounts.json was edited by hand)."""
        d = self._load()
        return d["active"] if d["active"] in self.names() and not self.is_api(d["active"]) else "default"

    def default_is_standard(self):
        """True when the default profile is the folder a plain `claude` uses without CLAUDE_CONFIG_DIR: <OS user's home>/.claude (spelling, case
        and links ignored). The OS home, NOT the bridge's user_home: claude knows nothing about BRIDGE_USER_HOME, so a default folder under
        another user_home must be exported as well."""
        norm = lambda p: os.path.normcase(os.path.realpath(os.path.abspath(str(p))))
        return norm(self.default_dir) == norm(os_home() / ".claude")

    def config_dir(self, name=None):
        """CLAUDE_CONFIG_DIR for a process of the given (default: active) profile, or None for the standard default one (nothing is set then)."""
        n = name or self.active_name()
        if n == "default":
            return None if self.default_is_standard() else str(self.default_dir)
        return self.dir_of(n)

    def active_dir(self):
        """Config dir of the active profile, or None for the standard default one (then CLAUDE_CONFIG_DIR is not set at all)."""
        return self.config_dir()

    # ---------------- API key of an api profile: stored in a file, never shown ----------------
    def key_file(self, name):
        """Where the optional API key of an api profile lives (<BASE>/state/api_keys/<name>.key). Only the existence is ever checked outside env()."""
        return self.file.parent / "state" / "api_keys" / (name + ".key")

    def has_key(self, name):
        return NAME_RE.fullmatch(str(name)) is not None and self.is_api(name) and self.key_file(name).is_file()

    def _api_key(self, name):
        """The key of an api profile or None. Never logged, printed or returned to a page; a bad file is reported WITHOUT its content."""
        if not self.has_key(name):
            return None
        try:
            key = self.key_file(name).read_text(encoding="utf-8-sig").strip()
        except OSError as e:
            self.log("api key file of account %s unreadable: %s", name, type(e).__name__)
            return None
        if not key or len(key) > KEY_MAX or not key.isprintable() or any(c.isspace() for c in key):
            self.log("api key file of account %s ignored: it must hold one key on one line, no spaces", name)
            return None
        return key

    @staticmethod
    def validate_key(key):
        """None when the key may be stored, else the reason in words. The reason never contains the key (answers and logs must stay clean)."""
        if not isinstance(key, str):
            return "the API key is missing"
        if not key:
            return "the API key is empty"
        if any(c.isspace() for c in key):
            return "the API key contains a space or a line break: paste only the key itself, on one line"
        if not key.startswith(KEY_PREFIX):
            return 'an Anthropic API key starts with "%s"; this text does not' % KEY_PREFIX
        if len(key) < KEY_MIN:
            return "the API key is too short (at least %d characters)" % KEY_MIN
        if len(key) > KEY_MAX:
            return "the API key is too long (at most %d characters)" % KEY_MAX
        if not KEY_CHARS_RE.fullmatch(key):
            return "the API key contains characters that are not allowed (only letters, digits, - and _)"
        return None

    @staticmethod
    def _run(argv, timeout=30):
        return subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
                              stdin=subprocess.DEVNULL, creationflags=NO_WINDOW if os.name == "nt" else 0)

    def _lock_down(self, path):
        """Owner-only access for one file (privfile.lock_down: icacls on Windows, chmod 600 elsewhere). -> (True, "") or (False, why).
        Best effort by design: a failure does not stop the save (the folder is in the bridge's own state dir), but it is reported and logged."""
        return privfile.lock_down(path)

    def _write_key(self, name, key):
        """privfile.write_private: empty temp file, ACL first, then the key, atomic replace, so a reader never sees half a key and the key is
        never in a file with default rights. -> (acl_ok, acl_why). Raises OSError when the file cannot be written."""
        final = self.key_file(name)
        final.parent.mkdir(parents=True, exist_ok=True)
        acl_ok, acl_why = privfile.write_private(final, key + "\n")
        if not acl_ok:
            self.log("api key file of account %s: owner-only ACL NOT applied (%s)", name, acl_why)
        self._status.pop(name, None)
        return acl_ok, acl_why

    def _saved(self, name, replaced, acl_ok, acl_why):
        out = {"ok": True, "name": name, "key_file": True, "replaced": replaced, "acl": "owner-only" if acl_ok else "default",
               "message": "Key saved. Sessions already running under this account keep the old key until they restart."}
        if not acl_ok:
            out["acl_note"] = "The key file could not be restricted to your user (%s). It is in the bridge's own state folder." % acl_why
        return out

    def add_api(self, name, key):
        """POST /accounts/add_api {name, key}: a new kind=api profile with its key file. The key is validated BEFORE anything is created."""
        name = str(name or "").strip()
        bad = self.validate_key(key)
        if bad:
            return 400, {"error": bad, "field": "key"}
        code, obj = self.add(name, "api")
        if code != 200:
            return code, dict(obj, field="name")
        try:
            with self._key_lock:
                acl_ok, acl_why = self._write_key(name, key)
        except OSError as e:
            self.remove(name)                             # no half-made account: the profile entry goes again (its folder stays, like after Forget)
            self.log("api key file of account %s: could not be written (%s); the account was not kept", name, type(e).__name__)
            return 500, {"error": "could not write the key file: %s. The account was not created." % type(e).__name__}
        self.log("api account %s added with a key file", name)
        return 200, dict(obj, **{k: v for k, v in self._saved(name, False, acl_ok, acl_why).items() if k not in ("name", "message")},
                         message="Account \"%s\" added with its API key. Sessions use it only when you switch them to it (session menu -> Account of this session)." % name)

    def set_key(self, name, key, replace=False):
        """POST /accounts/api_key/set {name, key, replace}: store (or replace) the key of an EXISTING api profile."""
        name = str(name or "")
        if not NAME_RE.fullmatch(name) or name not in self.names():
            return 404, {"error": "unknown account"}
        if not self.is_api(name):
            return 409, {"error": "\"%s\" is a subscription account; only API accounts have a key. Mark it as API first." % name}
        bad = self.validate_key(key)
        if bad:
            return 400, {"error": bad, "field": "key"}
        try:
            with self._key_lock:                           # check + write as one step: two requests for one account cannot interleave
                had = self.key_file(name).is_file()
                if had and not replace:
                    return 409, {"error": "this account already has a key; use Replace key", "has_key": True}
                acl_ok, acl_why = self._write_key(name, key)
        except OSError as e:
            self.log("api key file of account %s: could not be written (%s)", name, type(e).__name__)
            return 500, {"error": "could not write the key file: %s" % type(e).__name__}
        self.log("api key of account %s: %s", name, "replaced" if had else "saved")
        return 200, self._saved(name, had, acl_ok, acl_why)

    def remove_key(self, name):
        """POST /accounts/api_key/remove {name}: delete the key file of an api profile."""
        name = str(name or "")
        if not NAME_RE.fullmatch(name) or name not in self.names():
            return 404, {"error": "unknown account"}
        if not self.is_api(name):
            return 409, {"error": "\"%s\" is a subscription account; it has no key" % name}
        try:
            with self._key_lock:
                self.key_file(name).unlink()
        except FileNotFoundError:
            return 404, {"error": "this account has no key file"}
        except OSError as e:
            self.log("api key file of account %s: could not be removed (%s)", name, type(e).__name__)
            return 500, {"error": "could not remove the key file: %s" % type(e).__name__}
        self._status.pop(name, None)
        self.log("api key of account %s: removed", name)
        return 200, {"ok": True, "name": name, "key_file": False,
                     "message": "Key removed. Sessions already running under this account keep the old key until they restart."}

    def check_key(self, name):
        """POST /accounts/api_key/check {name}: ONE minimal request (1 output token) with the stored key. A PAID call, never automatic.
        -> 200 {result: ok | invalid | no_credit | rate_limited | forbidden | error | unreachable}; 409 / 429 when it could not be done.
        The key and the API's message text are not returned."""
        name = str(name or "")
        if not NAME_RE.fullmatch(name) or name not in self.names():
            return 404, {"error": "unknown account"}
        if not self.is_api(name):
            return 409, {"error": "\"%s\" is a subscription account; there is no key to check" % name}
        key = self._api_key(name)
        if key is None:
            return 409, {"error": "no usable key file for this account (a Console login has no key to check)"}
        url = CHECK_URL
        if os.environ.get("BRIDGE_API_CHECK_URL"):
            if os.environ.get("BRIDGE_STUB_WINDOWS") != "1":          # a test hook: a real bridge must never send the key anywhere but the official API
                self.log("BRIDGE_API_CHECK_URL is set but this is not a test stack (BRIDGE_STUB_WINDOWS=1): the key check is refused")
                return 500, {"error": "BRIDGE_API_CHECK_URL is set, which is only allowed in test stacks (BRIDGE_STUB_WINDOWS=1). Unset it and restart the bridge."}
            url = os.environ["BRIDGE_API_CHECK_URL"]
        parts = urlparse(url)
        if not (parts.scheme == "https" or (parts.scheme == "http" and parts.hostname == "127.0.0.1")):
            return 500, {"error": "BRIDGE_API_CHECK_URL must be https:// (or http://127.0.0.1 for a test server)"}
        with self._check_lock:
            wait = CHECK_GAP - (time.monotonic() - self._check_last)
            if wait > 0:
                return 429, {"error": "a key check was made a moment ago; wait %d s" % (int(wait) + 1), "retry_after": int(wait) + 1}
            self._check_last = time.monotonic()
        body = json.dumps({"model": CHECK_MODEL, "max_tokens": 1, "messages": [{"role": "user", "content": "."}]}).encode("utf-8")
        req = urllib.request.Request(url, data=body, method="POST", headers={"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"})
        try:
            with urllib.request.build_opener(_NoRedirect).open(req, timeout=20) as r:
                status, raw = r.status, r.read(4000)
        except urllib.error.HTTPError as e:
            status, raw = e.code, e.read(4000)
        except (urllib.error.URLError, OSError) as e:
            self.log("api key of account %s: check failed, API not reachable (%s)", name, type(e).__name__)
            return 200, {"ok": False, "result": "unreachable", "paid_call": False,          # 200, not 502: the web proxy retries a 5xx as "bridge down"
                         "message": "Could not reach the Anthropic API (%s). Nothing was charged; the key is not verified." % type(e).__name__}
        try:
            err = json.loads(raw.decode("utf-8", "replace")).get("error") or {}
        except (ValueError, AttributeError):
            err = {}
        etype = err.get("type") if isinstance(err, dict) and isinstance(err.get("type"), str) and re.fullmatch(r"[a-z_]{1,40}", err["type"]) else ""
        emsg = str(err.get("message") or "").lower() if isinstance(err, dict) else ""
        if status == 200:
            result, text = "ok", "The key works."
        elif status == 401:
            result, text = "invalid", "Anthropic rejected the key (invalid or revoked)."
        elif status == 400 and "credit balance" in emsg:
            result, text = "no_credit", "The key is valid, but the credit balance is too low."
        elif status == 403:
            result, text = "forbidden", "The key is not allowed to use the API (permission denied)."
        elif status == 429:
            result, text = "rate_limited", "The key is valid but rate limited right now; try again later."
        else:
            result, text = "error", "Unexpected answer from the API (HTTP %d%s)." % (status, ", " + etype if etype else "")
        self.log("api key of account %s: checked -> %s (HTTP %d)", name, result, status)
        return 200, {"ok": result == "ok", "result": result, "message": text, "http": status, "api_error": etype, "paid_call": True}

    def env(self, name=None):
        """Environment for a console process of the given (default: active) profile. An API key in the bridge's own environment is removed
        (a subscription session must not bill the API by accident) unless BRIDGE_PASS_ENV_API_KEY=1; an api profile gets its own key file, and
        for it ANTHROPIC_BASE_URL / ANTHROPIC_CUSTOM_HEADERS of the bridge's environment are removed too (same switch), so the key cannot be
        sent to a proxy or with headers the profile's owner never chose."""
        env = dict(os.environ)
        n = name or self.active_name()
        if not _truthy(os.environ.get("BRIDGE_PASS_ENV_API_KEY")):
            for var in API_ENV_VARS:
                env.pop(var, None)
            if n != "default" and self.is_api(n):
                for var in API_ROUTE_VARS:                 # a proxy URL / extra headers from the bridge's own environment would receive the key
                    env.pop(var, None)
        d = self.config_dir(n)
        if d:
            env["CLAUDE_CONFIG_DIR"] = d
        else:
            env.pop("CLAUDE_CONFIG_DIR", None)
        key = self._api_key(n) if n != "default" else None
        if key:
            env["ANTHROPIC_API_KEY"] = key                 # ONLY the console processes of this api profile
        return env

    # ---------------- adding / switching ----------------
    def login_command(self, name):
        d = self.config_dir("default") if name == "default" else (self.dir_of(name) or str(self.acc_root / name))
        flag = " --console" if self.is_api(name) else ""    # api profile: sign in with the Anthropic Console account (API credits), not the subscription
        if not d:                                           # standard default profile: the variable must NOT be set (as for its console processes)
            return {"powershell": "Remove-Item Env:CLAUDE_CONFIG_DIR -ErrorAction SilentlyContinue; & '%s' auth login%s" % (self.claude_exe, flag),
                    "cmd": 'set "CLAUDE_CONFIG_DIR=" && "%s" auth login%s' % (self.claude_exe, flag)}
        return {"powershell": "$env:CLAUDE_CONFIG_DIR='%s'; & '%s' auth login%s" % (d, self.claude_exe, flag),
                "cmd": 'set "CLAUDE_CONFIG_DIR=%s" && "%s" auth login%s' % (d, self.claude_exe, flag)}

    # ---------------- sign-in window on the PC's desktop ("Sign in" / "Sign in again") ----------------
    # The bridge runs in the user's desktop session (run.py starts it detached), so a new console window it starts appears on that desktop.
    # The command line is built from the profile folder and the known claude executable only (login_command), handed over base64-encoded so that
    # no quoting is involved; nothing from the page goes into it except the validated profile name.
    @staticmethod
    def _plain(text):
        return bool(text) and not any(c in LOGIN_UNSAFE for c in str(text))

    def open_login_window(self, name):
        """POST /accounts/<name>/login: a visible PowerShell window on the PC that runs login_command(name)["powershell"] (-NoExit).
        BRIDGE_STUB_WINDOWS=1 (test stacks): nothing is opened, the command that WOULD run is returned."""
        name = str(name or "")
        if not NAME_RE.fullmatch(name) or name not in self.names():
            return 404, {"error": "unknown account"}
        if name == "default":
            return 400, {"error": "the default profile is the desktop app's own sign-in; sign in there, not through this window"}
        d, exe = self.dir_of(name), self.claude_exe
        if not (self._plain(d) and self._plain(exe) and self._plain(self.home)):
            return 400, {"error": "the profile folder or the claude path contains characters that are not allowed in the sign-in command",
                         "login": self.login_command(name)}
        if not os.path.isdir(d):
            return 409, {"error": "the profile folder %s does not exist" % d}
        stub = os.environ.get("BRIDGE_STUB_WINDOWS") == "1"
        if os.name != "nt" and not stub:
            return 409, {"error": "a sign-in window can only be opened on Windows. Run the command by hand instead.", "login": self.login_command(name)}
        if not stub and not os.path.isfile(exe):
            return 409, {"error": "claude not found at %s" % exe, "login": self.login_command(name)}
        ps = self.login_command(name)["powershell"]
        with self._login_lock:
            wait = LOGIN_GAP - (time.monotonic() - self._login_last)
            if wait > 0:
                return 429, {"error": "a sign-in window was requested a moment ago; wait %d s" % (int(wait) + 1), "retry_after": int(wait) + 1}
            self._login_last = time.monotonic()
            self._login_pending[name] = time.time()
            cached = self._status.get(name)
            # the state it had BEFORE the window opened. Only the first two outcomes let the duplicate guard sign the profile out:
            #   ""         = KNOWN signed out (a status younger than 60 s said loggedIn False)
            #   "<e-mail>" = KNOWN to have had this e-mail (a status younger than 60 s said loggedIn True with it); an unchanged one is the old login
            #   "?"        = uncertain: no cached status, an old cached status, or signed in without an e-mail. The guard then only warns.
            fresh = bool(cached) and isinstance(cached[1], dict) and (time.time() - cached[0]) < 60
            if fresh and cached[1].get("loggedIn") is False:
                self._login_pre[name] = ""
            elif fresh and cached[1].get("loggedIn") is True and self._mail(cached[1]):
                self._login_pre[name] = self._mail(cached[1])
            else:
                self._login_pre[name] = "?"
            if stub:
                self.log("sign-in window for account %s: STUB (BRIDGE_STUB_WINDOWS=1), nothing opened", name)
                return 200, {"ok": True, "opened": True, "stub": True, "name": name, "ps": ps}
            enc = base64.b64encode(ps.encode("utf-16-le")).decode("ascii")
            try:
                subprocess.Popen([POWERSHELL, "-NoProfile", "-NoExit", "-ExecutionPolicy", "Bypass", "-EncodedCommand", enc],
                                 cwd=str(self.home), stdin=subprocess.DEVNULL, creationflags=NEW_CONSOLE, close_fds=True)
            except OSError as e:
                self.log("sign-in window for account %s: FAILED (%s)", name, type(e).__name__)
                return 500, {"error": "could not open the sign-in window: %s" % type(e).__name__, "login": self.login_command(name)}
        self.log("sign-in window for account %s: opened", name)
        return 200, {"ok": True, "opened": True, "name": name,
                     "note": "A PowerShell window opens on the PC's desktop. If none appears (the bridge runs without a desktop), run the command by hand.",
                     "login": self.login_command(name)}

    # ---------------- "Open in terminal": continue a session in an interactive terminal on the PC ----------------
    # The window runs `claude --resume <uuid>` in the session's folder, under the profile the session runs on. Everything goes in as an argv list
    # (no shell, no command string); cwd and the uuid come from the bridge's own session record and are checked again here.
    def terminal_command(self, cwd, cli_id, profile_dir=None):
        """The command shown on the page (to copy and run by hand), PowerShell form. A single quote in a path is doubled."""
        q = lambda s: str(s).replace("'", "''")
        pre = ("$env:CLAUDE_CONFIG_DIR='%s'; " % q(profile_dir)) if profile_dir else ""
        return "%sSet-Location -LiteralPath '%s'; & '%s' --resume %s" % (pre, q(cwd), q(self.claude_exe), cli_id)

    def terminal_check(self, cwd, cli_id):
        """None when (cwd, cli_id) may be used to open a window, else the reason in words."""
        if not isinstance(cli_id, str) or not UUID_RE.fullmatch(cli_id):
            return "the session id is not a valid uuid"
        if not isinstance(cwd, str) or not os.path.isabs(cwd):
            return "the session has no absolute folder"
        if not os.path.isdir(cwd):
            return "the session's folder %s does not exist" % cwd
        if not (self._plain(cwd) and self._plain(self.claude_exe)):
            return "the folder or the claude path contains characters (quotes, $, &, ; ...) that are not allowed in a window started from the page; copy the command and run it by hand"
        if TERMINAL_MODE == "off":
            return "opening a terminal from the page is switched off ([bridge] terminal = \"off\"); copy the command and run it by hand"
        if os.name != "nt" and os.environ.get("BRIDGE_STUB_WINDOWS") != "1":
            return "a terminal window can only be opened on Windows; copy the command and run it by hand"
        return None

    def terminal_argv(self, cwd, cli_id):
        """argv of the window: Windows Terminal (`wt -d <cwd> --title .. <claude> --resume <uuid>`) when installed and allowed, else claude itself in a
        new console window (cwd set by the process start)."""
        wt = shutil.which("wt") if TERMINAL_MODE == "auto" else None
        if wt:
            return [wt, "-d", cwd, "--title", "claude " + cli_id[:8], self.claude_exe, "--resume", cli_id]
        return [self.claude_exe, "--resume", cli_id]

    def open_terminal_window(self, cwd, cli_id, env=None, profile_dir=None):
        """POST /terminal/open: a visible terminal on the PC's desktop that continues the session. BRIDGE_STUB_WINDOWS=1 (test stacks): nothing is
        opened, the argv that WOULD run is returned."""
        cmd = self.terminal_command(cwd, cli_id, profile_dir) if isinstance(cwd, str) and isinstance(cli_id, str) else ""
        bad = self.terminal_check(cwd, cli_id)
        if bad:
            return 409, {"error": bad, "command": cmd}
        argv = self.terminal_argv(cwd, cli_id)
        with self._login_lock:
            wait = TERMINAL_GAP - (time.monotonic() - getattr(self, "_term_last", -1e9))
            if wait > 0:
                return 429, {"error": "a terminal window was requested a moment ago; wait %d s" % (int(wait) + 1), "retry_after": int(wait) + 1}
            self._term_last = time.monotonic()
            if os.environ.get("BRIDGE_STUB_WINDOWS") == "1":
                self.log("terminal window for session %s: STUB (BRIDGE_STUB_WINDOWS=1), nothing opened", cli_id[:8])
                return 200, {"ok": True, "opened": True, "stub": True, "argv": argv, "command": cmd}
            if not os.path.isfile(self.claude_exe):
                return 409, {"error": "claude not found at %s" % self.claude_exe, "command": cmd}
            try:
                subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, creationflags=NEW_CONSOLE, close_fds=True)
            except OSError as e:
                self.log("terminal window for session %s: FAILED (%s)", cli_id[:8], type(e).__name__)
                return 500, {"error": "could not open the terminal window: %s" % type(e).__name__, "command": cmd}
        self.log("terminal window for session %s: opened (%s)", cli_id[:8], os.path.basename(argv[0]))
        return 200, {"ok": True, "opened": True, "command": cmd,
                     "note": "A terminal window opens on the PC's desktop. If none appears (the bridge runs without a desktop), run the command by hand."}

    @staticmethod
    def _junction(link, target):
        res = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True, text=True, timeout=20)
        return res.returncode == 0

    def add(self, name, kind="sub"):
        name = str(name or "").strip()
        if not NAME_RE.fullmatch(name) or name.lower() == "default":
            return 400, {"error": "name must be 1..32 letters, digits, - or _ (and not 'default')"}
        if kind not in KINDS:
            return 400, {"error": "kind must be 'sub' or 'api'"}
        with self.lock:
            d = self._load()
            if name in [a["name"] for a in d["accounts"]]:
                return 409, {"error": "an account with this name already exists"}
            prof = self.acc_root / name
            prof.mkdir(parents=True, exist_ok=True)
            notes = []
            projects = prof / "projects"
            target = self.default_dir / "projects"
            target.mkdir(parents=True, exist_ok=True)
            if not projects.exists():
                if not self._junction(projects, target):
                    return 500, {"error": "could not create the junction %s -> %s" % (projects, target)}
                notes.append("projects -> shared history")
            elif not (os.path.isdir(projects) and os.path.realpath(projects) == os.path.realpath(target)):
                return 409, {"error": "%s exists and is not a link to the shared history; remove or rename it first" % projects}
            for item in SHARED_DIRS:
                src, dst = self.default_dir / item, prof / item
                if src.is_dir() and not dst.exists() and self._junction(dst, src):
                    notes.append(item + " shared")
            for item in SHARED_FILES:
                src, dst = self.default_dir / item, prof / item
                if src.is_file() and not dst.exists():
                    try:
                        os.link(src, dst)
                        notes.append(item + " shared")
                    except OSError:
                        pass
            d["accounts"].append({"name": name, "dir": str(prof), "kind": kind})
            self._save(d)
        tools = self.install_tools(name)[1]
        return 200, {"ok": True, "name": name, "kind": kind, "dir": str(prof), "shared": notes, "login": self.login_command(name), "tools": tools}

    def set_kind(self, name, kind):
        """Mark an existing profile as paid ("api") or back to "sub". The default profile cannot be api. An api profile that was the active one
        stops being it. Back to "sub" deletes the profile's key file. Sessions already running under it keep their process until restarted."""
        if kind not in KINDS:
            return 400, {"error": "kind must be 'sub' or 'api'"}
        with self.lock:
            d = self._load()
            hit = [a for a in d["accounts"] if a["name"] == name]
            if name == "default" or not hit:
                return 404, {"error": "unknown account (the default account cannot be marked as API)"}
            hit[0]["kind"] = kind
            if kind == "api" and d["active"] == name:
                d["active"] = "default"
            self._save(d)
        out = {"ok": True, "name": name, "kind": kind, "login": self.login_command(name)}
        if kind == "sub":                                  # a subscription profile never keeps an API key on disk (it would be a stray secret)
            try:
                with self._key_lock:
                    self.key_file(name).unlink()
                out["key_removed"] = True
                self.log("api key of account %s: removed (the account was marked as subscription)", name)
            except FileNotFoundError:
                pass
            except OSError as e:
                self.log("api key file of account %s: could not be removed on the change to subscription (%s)", name, type(e).__name__)
                out["key_note"] = "The old API key file could not be deleted (%s); it is not used by this subscription account." % type(e).__name__
        self._status.pop(name, None)
        return 200, out

    def set_note(self, name, note):
        """Free-text "whose key" note on an account (max 120 chars, printable only; empty removes it). Longer text is refused, not cut."""
        if note is not None and not isinstance(note, str):
            return 400, {"error": "note must be text"}            # a malformed body never clears the note by accident
        note = (note or "").strip()
        if len(note) > NOTE_MAX:
            return 400, {"error": "note is too long (max %d characters)" % NOTE_MAX}
        if not note.isprintable():
            return 400, {"error": "note must contain printable characters only"}
        with self.lock:
            d = self._load()
            hit = [a for a in d["accounts"] if a["name"] == name]
            if not hit:
                return 404, {"error": "unknown account"}
            if note:
                hit[0]["owner_note"] = note
            else:
                hit[0].pop("owner_note", None)
            self._save(d)
        return 200, {"ok": True, "name": name, "owner_note": note}

    def note_of(self, name):
        for a in self._load()["accounts"]:
            if a["name"] == name and isinstance(a.get("owner_note"), str):
                return a["owner_note"]
        return ""

    # ---------------- session tools: the `interface` MCP server at user scope of a profile ----------------
    def _profile_json(self, name):
        d = self.dir_of(name)
        if not d:
            return None
        return (os_home() / ".claude.json") if name == "default" and self.default_is_standard() else Path(d) / ".claude.json"

    def tools_installed(self, name):
        """True/False from the profile's .claude.json (mcpServers.interface at user scope); no process is started."""
        p = self._profile_json(name)
        data = _read(p, {}) if p else {}
        srv = data.get("mcpServers") if isinstance(data, dict) else None
        return isinstance(srv, dict) and "interface" in srv

    def install_tools(self, name):
        """`claude mcp add --scope user interface -e ... -- <python> <iface_mcp.py>` in the profile (same as install_iface_mcp.ps1).
        Idempotent. Works without a login. Returns (status, {"installed": bool, "message": str})."""
        if name not in self.names():
            return 404, {"installed": False, "message": "unknown account"}
        if self.tools_installed(name):
            return 200, {"installed": True, "message": "Session tools: already installed"}
        cfg = self.iface
        script = Path(__file__).with_name("iface_mcp.py")
        if not cfg or not script.exists():
            return 200, {"installed": False, "message": "Session tools: not available (iface_mcp.py or interface settings missing)"}
        py = sys.executable
        if Path(py).name.lower() == "pythonw.exe":
            py = str(Path(py).with_name("python.exe"))
        argv = [self.claude_exe, "mcp", "add", "--scope", "user", "interface",
                "-e", "IFACE_URL=%s" % cfg["url"], "-e", "IFACE_TOKEN_FILE=%s" % cfg["token_file"],
                "-e", "IFACE_META_FILE=%s" % (cfg.get("meta_file") or ""), "--", py, str(script)]
        try:
            res = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=40,
                                 env=self.env(name), stdin=subprocess.DEVNULL, creationflags=0x08000000)
        except Exception as e:
            return 200, {"installed": False, "message": "Session tools: failed (%s)" % type(e).__name__}
        if res.returncode != 0 or not self.tools_installed(name):
            err = (res.stderr or res.stdout or "").strip().splitlines()
            return 200, {"installed": False, "message": "Session tools: failed (exit %s) %s" % (res.returncode, (err[-1] if err else "")[:200])}
        return 200, {"installed": True, "message": "Session tools: installed"}

    def set_active(self, name):
        with self.lock:
            if name not in self.names():
                return 404, {"error": "unknown account"}
            if self.is_api(name):
                return 409, {"error": "\"%s\" is an API-credits account: it cannot be the account of all sessions. Switch single sessions to it (session menu -> Account of this session)." % name, "api": True}
            d = self._load()
            d["active"] = name
            self._save(d)
        return 200, {"ok": True, "active": name}

    def remove(self, name):
        """Forgets the profile (the folder, its login and the junction are left on disk; the history is never touched). The key file of an api
        profile is deleted with it (a forgotten profile must not keep a secret in the bridge's state)."""
        with self.lock:
            d = self._load()
            if name == "default" or name not in [a["name"] for a in d["accounts"]]:
                return 404, {"error": "unknown account"}
            d["accounts"] = [a for a in d["accounts"] if a["name"] != name]
            if d["active"] == name:
                d["active"] = "default"
            self._save(d)
        try:
            with self._key_lock:
                self.key_file(name).unlink()
            self.log("api key of account %s: removed together with the account", name)
        except FileNotFoundError:
            pass
        except OSError as e:
            self.log("api key file of account %s: could not be removed with the account (%s)", name, type(e).__name__)
        self._status.pop(name, None)
        return 200, {"ok": True, "active": d["active"]}

    # ---------------- status ----------------
    def auth_status(self, name, max_age=60):
        asked = self._login_pending.get(name)
        if asked and time.time() - asked < 600:
            max_age = min(max_age, 3)                       # a sign-in is in progress: notice it within seconds, not a minute
        elif asked:
            self._login_pending.pop(name, None); self._login_pre.pop(name, None)
        hit = self._status.get(name)
        if hit and time.time() - hit[0] < max_age:
            return hit[1]
        out = self._fetch_status(name)
        old_login = (out.get("loggedIn") is True and name in self._login_pending and self._login_pre.get(name)
                     and self._mail(out) == self._login_pre.get(name))      # still the login from before the window opened: wait for the new one
        if out.get("loggedIn") is True and name in self._login_pending and not self.is_api(name) and not old_login:
            out = self._guard_new_login(name, out)         # a sign-in just finished: refuse an e-mail that another profile already uses
        rej = self._login_rejected.get(name)
        if out.get("loggedIn") is True:
            self._login_rejected.pop(name, None)
        elif rej and "rejected_dup" not in out:                # keep telling the page why this profile is signed out
            out = dict(out, rejected_dup={"other": rej["other"], "email": rej["email"]})
        self._status[name] = (time.time(), out)
        if out.get("loggedIn") is True and not old_login:
            self._login_pending.pop(name, None); self._login_pre.pop(name, None)
        return out

    def _fetch_status(self, name):
        """`claude auth status` of a profile, parsed (no cache, no guard)."""
        out = {"loggedIn": None}
        try:
            res = self._run_claude(name, ["auth", "status"], 25)
            text = res.stdout.strip()
            i = text.find("{")
            data = json.loads(text[i:]) if i >= 0 else {}
            if isinstance(data, dict):
                out = {k: data[k] for k in STATUS_KEYS if k in data and isinstance(data[k], (str, bool, int, type(None)))}
        except Exception as e:
            out = {"loggedIn": None, "error": type(e).__name__}
        ls = self.login_state(name)
        if out.get("loggedIn") is True and ls:
            if ls["until"]:
                out["login_until"] = ls["until"]
            if ls["mismatch"]:                              # `auth status` names the e-mail of .claude.json, the requests use the login of .credentials.json
                out["shown_email"], out["email"] = out.get("email"), ls["email"]
                out.pop("orgName", None)
        return out

    def _profile_identity(self, name):
        p = self._profile_json(name)
        oa = (_read(p, {}) if p else {}) or {}
        oa = oa.get("oauthAccount") if isinstance(oa, dict) else None
        return oa if isinstance(oa, dict) else {}

    def login_state(self, name):
        """Whose login a subscription profile REALLY uses and until when, from its files (no process, no secret leaves this function):
        {out, until, email, shown_email, mismatch}; None for an api profile. Case covered: ~/.claude held the login of one account while its .claude.json (what
        `claude auth status` prints) named another, so the page showed the wrong owner; and the login of the active account had ended (a subscription login
        has a fixed end and is not extended by use) without a word on the page. Cached until one of the files changes."""
        d = self.dir_of(name)
        if not d or self.is_api(name):
            return None
        cred = Path(d) / ".credentials.json"
        files = [cred] + [p for p in (self._profile_json(n) for n in self.names() if not self.is_api(n)) if p]
        sig = []
        for p in files:
            try:
                st = os.stat(p)
                sig.append((str(p), st.st_mtime_ns, st.st_size))
            except OSError:
                sig.append((str(p), None, None))
        cache = self.__dict__.setdefault("_login_state", {})
        hit = cache.get(name)
        if not hit or hit[0] != sig:
            if sig[0][1] is None:                               # no login file: only `claude auth status` knows (the last answer is used, nothing is started)
                known = (self._status.get(name) or (0, {}))[1].get("loggedIn")
                return {"out": True, "until": None, "email": None, "shown_email": None, "mismatch": False} if known is False else None
            data = _read(cred, None)
            if not isinstance(data, dict):                      # being rewritten right now: keep the last known state, say nothing if there is none
                return dict(hit[1]) if hit else None
            o = data.get("claudeAiOauth")
            o = o if isinstance(o, dict) else {}
            until = o.get("refreshTokenExpiresAt")
            until = int(until / 1000) if isinstance(until, (int, float)) and until > 0 else None
            own, shown = o.get("accountUuid"), self._profile_identity(name)
            mails = {}
            for n in self.names():
                i = self._profile_identity(n)
                if i.get("accountUuid") and isinstance(i.get("emailAddress"), str):
                    mails[i["accountUuid"]] = i["emailAddress"]
            mismatch = bool(own and shown.get("accountUuid") and own != shown["accountUuid"])
            has = bool(o.get("accessToken") or o.get("refreshToken"))
            hit = (sig, {"out": not has, "until": until, "email": mails.get(own) if own else shown.get("emailAddress"),
                         "shown_email": shown.get("emailAddress"), "mismatch": mismatch})
            cache[name] = hit
        st = dict(hit[1])
        st["out"] = st["out"] or bool(st["until"] and st["until"] < time.time())
        return st

    def login_states(self):
        """{name: login_state} of the subscription profiles, for the session list. Never raises."""
        res = {}
        for n in self.names():
            try:
                ls = self.login_state(n)
            except Exception as e:
                self.log("login state of %s could not be read: %s", n, type(e).__name__)
                ls = None
            if ls:
                res[n] = ls
        return res

    def _run_claude(self, name, args, timeout=25):
        """Run `claude <args>` in the profile `name` (its CLAUDE_CONFIG_DIR), no window. The one place tests replace."""
        return subprocess.run([self.claude_exe] + list(args), capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=timeout, env=self.env(name), stdin=subprocess.DEVNULL, creationflags=0x08000000)

    @staticmethod
    def _mail(st):
        e = (st or {}).get("email")
        return e.strip().lower() if isinstance(e, str) and e.strip() else None

    def _guard_new_login(self, name, out):
        """Sign-in guard: the OAuth login of a profile went to whatever account the PC browser was signed in to; if that e-mail is
        already used by another profile, the sessions of both would spend one set of limits. Undo the login (`claude auth logout`) and say why."""
        mail = self._mail(out)
        if name == "default":                                   # ~/.claude is the desktop app's own login: never signed out from here
            self._login_rejected.pop(name, None)
            return out
        if mail:
            for other in self.names():
                if other == name or other == "default" or self.is_api(other):     # default (~/.claude, the desktop app's own login) normally shares
                    continue                                                      # the e-mail of one named profile on purpose: never a conflict
                hit = self._status.get(other)              # a status read in the last minute is good enough
                if hit and time.time() - hit[0] < 60:
                    st = hit[1]
                else:
                    st = self._fetch_status(other)
                    self._status[other] = (time.time(), st)
                if st.get("loggedIn") is True and self._mail(st) == mail:
                    if self._login_pre.get(name) in (None, "?"):
                        # the e-mail the profile had before is unknown, so this may be the rightful old login and the OTHER profile the wrong one: only warn
                        self.log("sign-in of %s shows the e-mail of %s; the earlier state of %s is unknown, so no logout (warning only)", name, other, name)
                        self._login_pending.pop(name, None); self._login_pre.pop(name, None)
                        return dict(out, dup_of_login={"other": other, "email": out.get("email")})
                    failed = None
                    try:
                        res = self._run_claude(name, ["auth", "logout"], 25)
                        if getattr(res, "returncode", 0) not in (0, None):
                            failed = "exit code %s" % res.returncode
                    except Exception as e:
                        failed = type(e).__name__
                    if failed:
                        # the logout did not work: never report the profile as signed out; read the real state and report that
                        real = self._fetch_status(name)
                        self.log("sign-in of %s went to the e-mail of %s and the logout FAILED: %s; real state loggedIn=%s", name, other, failed, real.get("loggedIn"))
                        self._login_pending.pop(name, None); self._login_pre.pop(name, None)
                        if real.get("loggedIn") is False:
                            self._login_rejected[name] = {"email": out.get("email"), "other": other, "t": time.time()}
                            return {"loggedIn": False, "rejected_dup": {"other": other, "email": out.get("email")}}
                        self._login_rejected.pop(name, None)
                        return dict(real if real.get("loggedIn") is True else out, logout_failed=True, dup_of_login={"other": other, "email": out.get("email")})
                    self.log("sign-in of %s went to the e-mail of %s: login undone", name, other)
                    self._login_rejected[name] = {"email": out.get("email"), "other": other, "t": time.time()}
                    self._login_pending.pop(name, None); self._login_pre.pop(name, None)
                    return {"loggedIn": False, "rejected_dup": {"other": other, "email": out.get("email")}}
        self._login_rejected.pop(name, None)
        return out

    def email_duplicates(self, fetch=True):
        """{profile: [other non-api profiles signed in with the same e-mail, case-insensitive]} for every non-api profile that has a duplicate.
        Uses cached statuses; a profile without one is read once (fetch=False: never run `claude`, cached ones only)."""
        mails = {}
        for n in self.names():
            if self.is_api(n) or n == "default":           # default shares a named profile's e-mail on purpose (see _guard_new_login)
                continue
            st = (self._status.get(n) or (0, None))[1]
            if st is None:
                if not fetch:
                    continue
                st = self.auth_status(n)
            m = self._mail(st) if st.get("loggedIn") is True else None
            if m:
                mails[n] = m
        return {n: sorted(o for o, mo in mails.items() if mo == m and o != n) for n, m in mails.items() if any(mo == m and o != n for o, mo in mails.items())}

    def email_hint(self, name=None, max_age=600):
        """E-mail of an account for the page header, NEVER blocking: the cached `auth status` value, or None while a background refresh runs."""
        n = name or self.active_name()
        hit = self._status.get(n)
        fresh = hit and time.time() - hit[0] < max_age
        if not fresh and n not in getattr(self, "_refreshing", set()):
            self._refreshing = getattr(self, "_refreshing", set()) | {n}

            def work():
                try:
                    self.auth_status(n, max_age=0)
                finally:
                    self._refreshing = getattr(self, "_refreshing", set()) - {n}
            threading.Thread(target=work, daemon=True).start()
        st = (hit[1] if hit else None) or {}
        return st.get("email") if isinstance(st.get("email"), str) else None

    def status_hint(self, name=None):
        """The cached signed-in state of an account for the badge: True / False / None (not known yet). Never blocking (email_hint refreshes it)."""
        n = name or self.active_name()
        hit = self._status.get(n)
        v = ((hit[1] if hit else None) or {}).get("loggedIn")
        return v if isinstance(v, bool) else None

    def default_effort(self, name=None):
        """effortLevel from the profile's settings.json (what a session without its own choice runs with), else None."""
        n = name or self.active_name()
        d = self.dir_of(n)
        v = _read(Path(d) / "settings.json", {}).get("effortLevel") if d else None
        return v if isinstance(v, str) and v else None

    def listing(self, with_status=True, fresh=False):
        """fresh: re-read `auth status` now for every profile that is not known to be signed in (the "Check again" button)."""
        d = self._load()
        active = self.active_name()
        rows = []
        dups = None
        for n in self.names():
            row = {"name": n, "dir": self.dir_of(n), "active": n == active, "default": n == "default", "kind": self.kind_of(n), "api": self.is_api(n)}
            if row["api"]:
                row["key_file"] = self.has_key(n)           # only whether the optional key file exists; never its content
                row["owner_note"] = self.note_of(n)
            if with_status:
                known = (self._status.get(n) or (0, {}))[1].get("loggedIn") is True
                row["status"] = self.auth_status(n, max_age=0 if (fresh and not known) else 60)
            if dups is None:
                dups = self.email_duplicates(fetch=with_status)      # without status: cached values only, never starts claude.exe
            cached = (self._status.get(n) or (0, {}))[1]
            row["email"] = cached.get("email") if isinstance(cached.get("email"), str) and not row["api"] else None
            row["dup_of"] = dups.get(n, [])
            row["tools"] = self.tools_installed(n)
            if n != "default":
                row["login"] = self.login_command(n)
            rows.append(row)
        return {"active": active, "relay": d["relay"], "accounts": rows}
