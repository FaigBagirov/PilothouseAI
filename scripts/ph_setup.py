#!/usr/bin/env python3
"""Helper of the installers (install.ps1 / install.sh / uninstall.*). Standard library only; needs Python 3.10+ (the installers check it); `get` also needs tomllib (3.11+) or tomli.

Secrets are never taken from the command line (it is visible to other processes). They arrive in environment variables named
PH_IN_<NAME> that exist only for this one process, and they are never printed.

  init-config   --root DIR [--reset] [--web-port N] [--bridge-port N] [--litellm-port N] [--tts-port N] [--web-host H] [--auth on|off]
                [--bridge on|off] [--litellm on|off] [--litellm-command P] [--tts on|off] [--tts-python P] [--tts-device D] [--claude-exe P]
                Creates config.toml from config.example.toml when missing (or with --reset); applies the options that are given.
  set-env       --file F --keys A,B,C [--overwrite]      writes KEY=value for each PH_IN_<KEY> that is not empty (keeps an existing non-empty value
                                                          unless --overwrite)
  set-password  --file F                                 reads PH_IN_WEB_PASSWORD, writes WEB_SIMPLE_PASSWORD_HASH, removes WEB_SIMPLE_PASSWORD
  gen-key       --file F --name NAME [--prefix P]        creates a random value for NAME when it is missing or a placeholder
  has-env       --file F --name N                        exit code 0 when N has a non-empty value in the .env file
  bridge-token  --root DIR                               creates the bridge/web shared token file when missing (owner-only permissions)
  open-ui       --root DIR [--path /claude/live]         opens the web page in the default browser
  rand-password                                          prints a random password
  cuda-tag                                               prints the PyTorch wheel index tag for this machine (cu128 / cu126 / cu124 / cpu)
  get           --root DIR --key section.key [--default V]   prints a value of config.toml (or the example's default)
  port-free     PORT                                     exit code 0 when nothing listens on 127.0.0.1:PORT
  manifest      --root DIR [--set k=v ...] [--add k=v ...] [--show]   install record .pilothouse-install.json (used by the uninstaller)
"""
import argparse
import json
import os
import re
import secrets
import socket
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "web"))          # pwhash.py lives next to the web server
MANIFEST = ".pilothouse-install.json"
PLACEHOLDERS = ("", "change-me-long-random-string", "changeme")


# ------------------------------------------------------------------------------------------------ files
def restrict(path):
    """Owner-only access to a secrets file (best effort). A failure is printed as a warning on stderr; returns True on success."""
    why = ""
    try:
        if os.name == "nt":
            user = os.environ.get("USERNAME")
            if not user:
                why = "USERNAME is not set"
            else:
                r = subprocess.run(["icacls", str(path), "/inheritance:r", "/grant:r", user + ":(R,W)"], capture_output=True, text=True, timeout=30)
                if r.returncode != 0:
                    why = "icacls exit %s: %s" % (r.returncode, ((r.stdout or "") + (r.stderr or "")).strip()[:300])
        else:
            os.chmod(path, 0o600)
    except Exception as e:
        why = "%s: %s" % (type(e).__name__, e)
    if why:
        print("WARNING: could not restrict %s to the current user (%s); other local accounts may be able to read it." % (path, why), file=sys.stderr)
    return not why


def read_text(path):
    try:
        return Path(path).read_text(encoding="utf-8")
    except OSError:
        return ""


def eol_of(text):
    return "\r\n" if "\r\n" in text else "\n"


# ------------------------------------------------------------------------------------------------ toml editing
def toml_value(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    return json.dumps(str(v), ensure_ascii=False)


def set_toml(text, section, key, value):
    """Replace the value of `key` inside [section], keeping the trailing comment; add the key when it is not there."""
    nl = eol_of(text)
    lines = text.split(nl)
    sec_re = re.compile(r"^\s*\[([^\]]+)\]\s*(#.*)?$")
    start = None
    for i, ln in enumerate(lines):
        m = sec_re.match(ln)
        if m and m.group(1).strip() == section:
            start = i
            break
    if start is None:
        lines += ["", "[%s]" % section, "%s = %s" % (key, toml_value(value))]
        return nl.join(lines)
    key_re = re.compile(r"^(\s*" + re.escape(key) + r"\s*=\s*)(\"(?:[^\"\\]|\\.)*\"|'[^']*'|\[[^\]]*\]|[^#\s]+)(\s*(?:#.*)?)$")
    end = len(lines)
    for i in range(start + 1, len(lines)):
        if sec_re.match(lines[i]):
            end = i
            break
        m = key_re.match(lines[i])
        if m:
            lines[i] = m.group(1) + toml_value(value) + (m.group(3) or "")
            return nl.join(lines)
    lines.insert(start + 1, "%s = %s" % (key, toml_value(value)))
    return nl.join(lines)


def web_bind_refusal(text):
    """The startup guard of web/bindguard.py applied to a config.toml text: login off + non-loopback [web] host is refused."""
    try:
        import tomllib
    except ImportError:
        try:
            import tomli as tomllib
        except ImportError:
            return None                               # Python < 3.11 without tomli: run.py and server.py still refuse at start
    import bindguard
    try:
        web = tomllib.loads(text).get("web", {})
    except Exception:
        return None
    return bindguard.bind_refusal(web.get("host", "127.0.0.1"), bool(web.get("auth_enabled", False)))


def cmd_init_config(a):
    root = Path(a.root)
    cfg, example = root / "config.toml", root / "config.example.toml"
    if a.reset or not cfg.exists():
        if not example.exists():
            sys.exit("config.example.toml not found in %s" % root)
        text = example.read_text(encoding="utf-8")
        state = "created"
    else:
        text = cfg.read_text(encoding="utf-8")
        state = "kept"
    onoff = lambda v: v == "on"
    edits = [("web", "port", a.web_port), ("bridge", "port", a.bridge_port), ("litellm", "port", a.litellm_port), ("tts", "port", a.tts_port),
             ("web", "host", a.web_host), ("litellm", "command", a.litellm_command), ("tts", "python", a.tts_python),
             ("tts", "device", a.tts_device), ("claude", "exe", a.claude_exe)]
    for sec, key, val in edits:
        if val is not None:
            text = set_toml(text, sec, key, val)
    for sec, key, val in (("web", "auth_enabled", a.auth), ("bridge", "enabled", a.bridge), ("litellm", "enabled", a.litellm), ("tts", "enabled", a.tts)):
        if val is not None:
            text = set_toml(text, sec, key, onoff(val))
    refusal = web_bind_refusal(text)
    if refusal:
        sys.exit("config.toml not written. " + refusal)
    cfg.write_text(text, encoding="utf-8")
    print("config.toml %s%s" % (state, " and updated" if state == "kept" and any(v is not None for _, _, v in edits) else ""))


def cmd_get(a):
    try:
        import tomllib
    except ImportError:
        try:
            import tomli as tomllib
        except ImportError:
            sys.exit("needs Python 3.11+ or tomli")
    root = Path(a.root)
    val = None
    for name in ("config.toml", "config.example.toml"):
        p = root / name
        if p.exists():
            d = tomllib.loads(p.read_text(encoding="utf-8"))
            sec, key = a.key.split(".", 1)
            if key in d.get(sec, {}):
                val = d[sec][key]
                break
    if val is None:
        val = a.default if a.default is not None else ""
    print(("true" if val else "false") if isinstance(val, bool) else val)


# ------------------------------------------------------------------------------------------------ .env
def env_lines(path):
    t = read_text(path)
    return t, (t.split(eol_of(t)) if t else [])


def env_get(lines, name):
    for ln in lines:
        s = ln.strip()
        if s.startswith(name + "=") and not s.startswith("#"):
            v = s.split("=", 1)[1].strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                v = v[1:-1]
            return v
    return None


def env_put(lines, name, value):
    new = "%s=%s" % (name, value)
    for i, ln in enumerate(lines):
        if ln.strip().startswith(name + "=") and not ln.strip().startswith("#"):
            lines[i] = new
            return
    while lines and lines[-1] == "":
        lines.pop()
    lines.append(new)


def env_remove(lines, name):
    lines[:] = [ln for ln in lines if not (ln.strip().startswith(name + "=") and not ln.strip().startswith("#"))]


def env_save(path, text, lines):
    nl = eol_of(text) if text else "\n"
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    out = nl.join(lines)
    if not out.endswith(nl):
        out += nl
    p.write_text(out, encoding="utf-8", newline="")
    restrict(p)


def cmd_set_env(a):
    text, lines = env_lines(a.file)
    if not lines:
        ex = Path(a.file).parent / ".env.example"
        text = read_text(ex)
        lines = text.split(eol_of(text)) if text else []
    done, kept = [], []
    for name in [k.strip() for k in a.keys.split(",") if k.strip()]:
        v = os.environ.get("PH_IN_" + name, "")
        if not v:
            continue
        cur = env_get(lines, name)
        if cur not in (None,) + PLACEHOLDERS and not a.overwrite:
            kept.append(name)
            continue
        env_put(lines, name, v)
        done.append(name)
    env_save(a.file, text, lines)
    print("set: %s; kept existing: %s" % (", ".join(done) or "-", ", ".join(kept) or "-"))


def cmd_set_password(a):
    import pwhash
    pw = os.environ.get("PH_IN_WEB_PASSWORD", "")
    if not pw:
        sys.exit("no password given")
    text, lines = env_lines(a.file)
    if not lines:
        text = read_text(Path(a.file).parent / ".env.example")
        lines = text.split(eol_of(text)) if text else []
    env_put(lines, "WEB_SIMPLE_PASSWORD_HASH", pwhash.hash_password(pw))
    env_remove(lines, "WEB_SIMPLE_PASSWORD")
    env_save(a.file, text, lines)
    print("password hash written to %s" % a.file)


def cmd_gen_key(a):
    text, lines = env_lines(a.file)
    if not lines:
        text = read_text(Path(a.file).parent / ".env.example")
        lines = text.split(eol_of(text)) if text else []
    if env_get(lines, a.name) in (None,) + PLACEHOLDERS:
        env_put(lines, a.name, (a.prefix or "") + secrets.token_urlsafe(36))
        print("%s generated" % a.name)
    else:
        print("%s kept" % a.name)
    env_save(a.file, text, lines)


def load_ctx(root):
    """The launcher's own view of the config (paths, ports), so the installer never guesses a different location than run.py."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("ph_run", str(Path(root) / "run.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod, mod.Ctx(str(Path(root) / "config.toml"))


def cmd_has_env(a):
    _, lines = env_lines(a.file)
    v = env_get(lines, a.name)
    sys.exit(0 if v and v not in PLACEHOLDERS else 1)


def cmd_open_ui(a):
    import webbrowser
    mod, ctx = load_ctx(a.root)
    host = ctx.host("web")
    host = "127.0.0.1" if host in ("0.0.0.0", "::") else host
    webbrowser.open("http://%s:%d%s" % (host, ctx.port("web"), a.path))


def cmd_bridge_token(a):
    mod, ctx = load_ctx(a.root)
    tf = mod.abspath(mod.get(ctx.cfg, "bridge", "token_file", "") or str(Path(ctx.bridge_dir()) / "state" / "bridge_token.key"), ctx.base)
    p = Path(tf)
    try:
        if len(p.read_text(encoding="utf-8").strip()) >= 32:
            print("bridge token kept")
            return
    except OSError:
        pass
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(secrets.token_hex(32), encoding="utf-8")     # same form the bridge writes itself
    restrict(p)
    print("bridge token created")


def cmd_rand_password(a):
    alphabet = "abcdefghijkmnopqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    print("".join(secrets.choice(alphabet) for _ in range(16)))


# ------------------------------------------------------------------------------------------------ misc
def cmd_cuda_tag(a):
    """nvidia-smi prints 'CUDA Version: 12.8' (older drivers) or 'CUDA UMD Version: 13.3' (newer). A driver runs wheels built for the
    same or an older CUDA, so 13.x uses the newest index we know to exist (cu128)."""
    try:
        out = subprocess.run(["nvidia-smi"], capture_output=True, text=True, timeout=20).stdout
    except Exception:
        print("cpu")
        return
    m = re.search(r"CUDA\s+(?:UMD\s+)?Version:\s*(\d+)\.(\d+)", out)
    if not m:
        print("cpu")
        return
    ver = (int(m.group(1)), int(m.group(2)))
    for need, tag in (((12, 8), "cu128"), ((12, 6), "cu126"), ((12, 4), "cu124")):
        if ver >= need:
            print(tag)
            return
    print("cpu")


def cmd_port_free(a):
    s = socket.socket()
    s.settimeout(1)
    try:
        s.connect(("127.0.0.1", int(a.port)))
        sys.exit(1)
    except OSError:
        sys.exit(0)
    finally:
        s.close()


def cmd_manifest(a):
    p = Path(a.root) / MANIFEST
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        d = {}
    for kv in a.set or []:
        k, v = kv.split("=", 1)
        d[k] = v
    for kv in a.add or []:
        k, v = kv.split("=", 1)
        d.setdefault(k, [])
        if v not in d[k]:
            d[k].append(v)
    if a.set or a.add:
        p.write_text(json.dumps(d, indent=2, ensure_ascii=False), encoding="utf-8")
    if a.show:
        print(json.dumps(d, indent=2, ensure_ascii=False))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("init-config")
    p.add_argument("--root", required=True)
    p.add_argument("--reset", action="store_true")
    for n in ("web-port", "bridge-port", "litellm-port", "tts-port"):
        p.add_argument("--" + n, type=int)
    for n in ("web-host", "litellm-command", "tts-python", "tts-device", "claude-exe"):
        p.add_argument("--" + n)
    for n in ("auth", "bridge", "litellm", "tts"):
        p.add_argument("--" + n, choices=["on", "off"])
    p.set_defaults(fn=cmd_init_config)

    p = sub.add_parser("get")
    p.add_argument("--root", required=True)
    p.add_argument("--key", required=True)
    p.add_argument("--default")
    p.set_defaults(fn=cmd_get)

    p = sub.add_parser("set-env")
    p.add_argument("--file", required=True)
    p.add_argument("--keys", required=True)
    p.add_argument("--overwrite", action="store_true")
    p.set_defaults(fn=cmd_set_env)

    p = sub.add_parser("set-password")
    p.add_argument("--file", required=True)
    p.set_defaults(fn=cmd_set_password)

    p = sub.add_parser("gen-key")
    p.add_argument("--file", required=True)
    p.add_argument("--name", required=True)
    p.add_argument("--prefix", default="")
    p.set_defaults(fn=cmd_gen_key)

    p = sub.add_parser("bridge-token")
    p.add_argument("--root", required=True)
    p.set_defaults(fn=cmd_bridge_token)

    p = sub.add_parser("has-env")
    p.add_argument("--file", required=True)
    p.add_argument("--name", required=True)
    p.set_defaults(fn=cmd_has_env)

    p = sub.add_parser("open-ui")
    p.add_argument("--root", required=True)
    p.add_argument("--path", default="/")
    p.set_defaults(fn=cmd_open_ui)

    sub.add_parser("rand-password").set_defaults(fn=cmd_rand_password)
    sub.add_parser("cuda-tag").set_defaults(fn=cmd_cuda_tag)

    p = sub.add_parser("port-free")
    p.add_argument("port")
    p.set_defaults(fn=cmd_port_free)

    p = sub.add_parser("manifest")
    p.add_argument("--root", required=True)
    p.add_argument("--set", action="append")
    p.add_argument("--add", action="append")
    p.add_argument("--show", action="store_true")
    p.set_defaults(fn=cmd_manifest)

    a = ap.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
