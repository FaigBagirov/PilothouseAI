#!/usr/bin/env python3
"""Ask one free model through the PilothouseAI LiteLLM gateway (standard library only, Python 3.10+).

    python scripts/ask_model.py --model <model id> --file prompt.txt     the prompt is read from a UTF-8 file
    python scripts/ask_model.py --model <model id> < prompt.txt          or from stdin (bash, cmd; not PowerShell)
    python scripts/ask_model.py --list                                   model ids the gateway offers, one per line

Gateway address and key come from the same sources, in the same order of precedence, as in run.py:
  address: LITELLM_PROXY_URL (environment), else [litellm] url of config.toml, else http://<host>:<port>/v1 from [litellm] (127.0.0.1:8090)
  key:     LITELLM_MASTER_KEY from the environment, else from the .env file named in [general] env_file (default .env)
  config.toml: PILOTHOUSE_CONFIG / CLAUDE_WEB_CONFIG (environment), else config.toml in the install folder (the parent of scripts/);
  it is read only when the address or the key is not in the environment.
The key is sent only in the Authorization header, only to that address, and is never printed. The script never uses a proxy
(not from the environment, not from the system) and does not follow redirects.

Exit codes: 0 ok; 2 usage or config error; 3 gateway not reachable or timeout; 4 the gateway answered with an error,
with something that is not an answer, or the model returned no text.
"""
import argparse
import http.client
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

try:
    import tomllib                    # Python 3.11+
except ImportError:                   # 3.10: the same fallback as run.py
    try:
        import tomli as tomllib
    except ImportError:
        tomllib = None

ROOT = Path(__file__).resolve().parent.parent
MAX_ANSWER = 20 * 1024 * 1024         # bytes read from a good answer
MAX_ERROR_BODY = 64 * 1024            # bytes read from an error answer


def die(code, msg):
    print(msg, file=sys.stderr)
    sys.exit(code)


def clean(text):
    """Text from the gateway or a model may hold terminal control characters: replace them, keep newline and tab."""
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]", "?", text.replace("\r\n", "\n"))


def parse_env_file(path):             # the rules of parse_env_file() in run.py; a BOM from a Windows editor is tolerated
    out = {}
    try:
        for line in Path(path).read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            v = v.strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                v = v[1:-1]
            out[k.strip()] = v
    except (OSError, UnicodeError):
        pass
    return out


def load_settings():
    """Return (base url, key); the key may be empty."""
    url = os.environ.get("LITELLM_PROXY_URL") or ""
    key = os.environ.get("LITELLM_MASTER_KEY") or ""
    named = os.environ.get("PILOTHOUSE_CONFIG") or os.environ.get("CLAUDE_WEB_CONFIG")
    cfg_path = Path(named) if named else ROOT / "config.toml"
    if named and not cfg_path.exists():
        die(2, "config file not found: %s" % cfg_path)
    cfg = {}
    if (not url or not key) and cfg_path.exists():
        if tomllib is None:
            die(2, "Reading config.toml needs Python 3.11+ or the 'tomli' package (pip install tomli); "
                   "or set LITELLM_PROXY_URL and LITELLM_MASTER_KEY in the environment")
        try:
            with open(cfg_path, "rb") as f:
                cfg = tomllib.load(f)
        except (OSError, ValueError) as e:
            die(2, "cannot read %s: %s" % (cfg_path.name, type(e).__name__))
    lc, gen = cfg.get("litellm", {}), cfg.get("general", {})
    if not isinstance(lc, dict) or not isinstance(gen, dict):
        die(2, "config.toml: [litellm] and [general] must be tables")
    if not url:
        url, host, port = lc.get("url") or "", lc.get("host") or "127.0.0.1", lc.get("port") or 8090
        if not isinstance(url, str) or not isinstance(host, str) or isinstance(port, bool) or not isinstance(port, int):
            die(2, "config.toml: [litellm] url and host must be text, port a number")
        url = url or "http://%s:%d/v1" % (host, port)
    if not key:
        envf = gen.get("env_file", ".env")
        if envf and isinstance(envf, str):
            p = Path(os.path.expandvars(os.path.expanduser(envf)))
            key = parse_env_file(p if p.is_absolute() else cfg_path.parent / p).get("LITELLM_MASTER_KEY", "")
    url = url.strip().rstrip("/")
    try:
        u = urlparse(url)
        u.port                                                  # raises ValueError for a bad port
    except ValueError:
        die(2, "the gateway address has a bad port (check LITELLM_PROXY_URL or [litellm] in config.toml)")
    if u.scheme not in ("http", "https") or not u.netloc:
        die(2, "the gateway address must start with http:// or https:// (check LITELLM_PROXY_URL or [litellm] in config.toml)")
    if "@" in u.netloc:
        die(2, "the gateway address must not contain a user name or password")
    if not u.hostname or u.query or u.fragment:
        die(2, "the gateway address needs a host name and no ?query or #fragment")
    if u.scheme == "http" and (u.hostname or "").lower() not in ("127.0.0.1", "localhost", "::1"):
        print("warning: the gateway address is plain http to another computer: the key travels unencrypted", file=sys.stderr)
    return url, key


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):           # the key must go only to the configured address
        return None


_OPENER = urllib.request.build_opener(_NoRedirect, urllib.request.ProxyHandler({}))      # {} = no proxy at all


def call(req, timeout, key):
    """Send the request; return the body bytes. Exits 3 / 4 on failure. The key never reaches a message."""
    try:
        with _OPENER.open(req, timeout=timeout) as r:
            body = r.read(MAX_ANSWER + 1)
        if len(body) > MAX_ANSWER:
            die(4, "the answer is larger than %d MB" % (MAX_ANSWER >> 20))
        return body
    except urllib.error.HTTPError as e:
        try:
            body = e.read(MAX_ERROR_BODY).decode("utf-8", "replace")
        except Exception:
            body = ""
        try:
            j = json.loads(body)
            err = j.get("error", j) if isinstance(j, dict) else j
            body = err.get("message", err) if isinstance(err, dict) else err
        except ValueError:
            pass
        body = str(body).replace(key, "***") if key else str(body)
        die(4, "gateway error %s: %s" % (e.code, clean(body[:500])))
    except (http.client.InvalidURL, ValueError):
        die(2, "the gateway address is not valid (check LITELLM_PROXY_URL or [litellm] in config.toml)")
    except http.client.HTTPException as e:                 # not HTTP, or the body is shorter than announced
        die(4, "the gateway answer is not valid HTTP (%s)" % type(e).__name__)
    except (urllib.error.URLError, OSError, TimeoutError) as e:   # refused, DNS, reset, timeout
        die(3, "gateway not reachable or timed out (%s)" % type(getattr(e, "reason", e)).__name__)


def read_prompt(a):
    """The prompt as text: from --file, else from stdin. Exits 2 when it is missing, not UTF-8 or too long."""
    limit = a.max_chars * 4 + 4                            # a character is at most 4 bytes (+ a BOM): never read more than needed
    if a.file is not None:
        try:
            with open(a.file, "rb") as f:
                data = f.read(limit)
        except OSError as e:
            die(2, "cannot read the prompt file: %s" % type(e).__name__)
    elif sys.stdin.isatty():
        die(2, "no prompt: use --file prompt.txt, or pipe it in (bash, cmd): python scripts/ask_model.py --model <id> < prompt.txt")
    else:
        data = sys.stdin.buffer.read(limit)
    try:
        prompt = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        if len(data) >= limit:
            die(2, "the prompt is longer than --max-chars %d" % a.max_chars)
        die(2, "the prompt is not UTF-8: save the file as UTF-8")
    if "\x00" in prompt:                                    # UTF-16 without a BOM looks like UTF-8 with NUL characters
        die(2, "the prompt is not UTF-8: save the file as UTF-8")
    if not prompt.strip():
        die(2, "the prompt is empty")
    if len(prompt) > a.max_chars:
        die(2, "the prompt has more than --max-chars %d characters; shorten it or raise --max-chars" % a.max_chars)
    return prompt


def main():
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description="Send one prompt (from --file or stdin) to a model of the PilothouseAI gateway.")
    ap.add_argument("--model", help="model id as listed by --list")
    ap.add_argument("--file", help="read the prompt from this UTF-8 file (stdin when absent)")
    ap.add_argument("--timeout", type=float, default=120, help="seconds to wait for the gateway per network operation, not in total (default 120)")
    ap.add_argument("--system", default="", help="optional system text")
    ap.add_argument("--list", action="store_true", help="print the model ids and exit")
    ap.add_argument("--max-chars", type=int, default=400000, help="refuse a longer prompt (default 400000)")
    a = ap.parse_args()                                    # argparse exits with 2 on a usage error
    if not a.list and not a.model:
        die(2, "--model is required (or use --list)")
    if not 0 < a.timeout <= 86400 or not 0 < a.max_chars <= 100_000_000:         # the first test also rejects nan
        die(2, "--timeout must be 1 to 86400 seconds (above 0) and --max-chars 1 to 100000000")
    prompt = "" if a.list else read_prompt(a)
    base, key = load_settings()
    if not key:
        die(2, "no gateway key: set LITELLM_MASTER_KEY in the environment or in the .env file of the install folder")
    if not key.isascii() or not key.isprintable():
        die(2, "the gateway key has characters that cannot be sent")
    headers = {"Authorization": "Bearer " + key}
    if a.list:
        raw = call(urllib.request.Request(base + "/models", headers=headers), a.timeout, key)
        try:
            data = json.loads(raw.decode("utf-8", "replace")).get("data")
            ids = [str(m.get("id", "")) for m in data] if isinstance(data, list) else []
        except (ValueError, AttributeError, TypeError):
            die(4, "the gateway answered, but not with a model list")
        ids = [i for i in ids if i]
        if not ids:
            die(4, "the gateway offers no models")
        print(clean("\n".join(ids)))
        return 0
    msgs = ([{"role": "system", "content": a.system}] if a.system else []) + [{"role": "user", "content": prompt}]
    headers["Content-Type"] = "application/json"
    req = urllib.request.Request(base + "/chat/completions", data=json.dumps({"model": a.model, "messages": msgs}).encode("utf-8"),
                                 headers=headers, method="POST")
    raw = call(req, a.timeout, key)
    try:
        text = json.loads(raw.decode("utf-8", "replace"))["choices"][0]["message"]["content"]
    except (ValueError, KeyError, IndexError, TypeError):
        die(4, "the gateway answered, but not with a chat answer")
    if not isinstance(text, str) or not text.strip():
        die(4, "the model returned no text")
    print(clean(text))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (SystemExit, KeyboardInterrupt):
        raise
    except Exception as e:                                 # last guard: the type name only, so no value (a key) can leak
        die(4, "unexpected error: " + type(e).__name__)
