"""Usage limit per account: shows in the settings menu how much of the limit each account has used.

Source (no credentials needed): every console process the bridge hosts prints stream-json lines
    {"type":"rate_limit_event","rate_limit_info":{"status":"allowed","resetsAt":...,"rateLimitType":"five_hour",...,
     "unifiedWindows":{"five_hour":{"utilization":0.41,"resetsAt":1794487800,"status":"allowed"},
                       "seven_day":{"utilization":0.46,"resetsAt":1794945600,"status":"allowed"}}},"session_id":"..."}
Console._line (console_path.py) hands each such line to record_event(account, line_obj, ts); the account is the profile the process runs under.

Per account the store keeps the LATEST value of every window (five_hour, seven_day: utilization 0..1, resetsAt, API status) and the time it was
received. Windows are merged one by one (an event that carries only one window does not erase the other). A record older than the stored one is ignored
(records replayed after a bridge restart arrive in order, but an older host log must never overwrite a newer value).
The state is kept in a small file (atomicio.write_json) so that it survives a restart of the bridge.

A window whose resetsAt is in the past is reported as "expired": the window has rolled over, the real value is 0 until the next answer updates it.
No thresholds or colours are invented here: the numbers are shown as they are; "status" is the API's own field.
"""
import json
import logging
import math
import threading
import time

import atomicio

log = logging.getLogger("bridge")

WINDOWS = ("five_hour", "seven_day")      # the two windows the API reports in unifiedWindows (seen in the real stream)
WRITE_EVERY_S = 60                        # basis: an event comes with every turn; an unchanged value is written at most once a minute (a restart loses < 1 min of "as of")


def _num(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def parse_event(o):
    """The line object of a rate_limit_event -> {"status": str, "windows": {name: {"utilization", "resets_at", "status"}}} or None when it carries no usable window
    (not this kind of line, no unifiedWindows, a malformed window: skipped one by one)."""
    if not isinstance(o, dict) or o.get("type") != "rate_limit_event":
        return None
    info = o.get("rate_limit_info")
    if not isinstance(info, dict):
        return None
    uw = info.get("unifiedWindows")
    if not isinstance(uw, dict):
        return None
    out = {}
    for name in WINDOWS:
        w = uw.get(name)
        if not isinstance(w, dict) or not _num(w.get("utilization")) or w["utilization"] < 0:
            continue
        r = w.get("resetsAt")
        out[name] = {"utilization": float(w["utilization"]), "resets_at": int(r) if _num(r) and r > 0 else None,
                     "status": w["status"] if isinstance(w.get("status"), str) else ""}
    if not out:
        return None
    return {"status": info["status"] if isinstance(info.get("status"), str) else "", "windows": out}


def parse_line(line):
    """Raw stdout line -> parse_event result (None for anything else, including broken JSON)."""
    if not isinstance(line, str) or "rate_limit_event" not in line:
        return None
    try:
        return parse_event(json.loads(line))
    except ValueError:
        return None


class Store:
    def __init__(self, path, now=time.time):
        self.path, self.now = path, now
        self.lock = threading.Lock()
        self.data = {}                    # account -> {window: {"u", "r", "s", "t"}}
        self._written = {}                # account -> t of the last value written to the file
        try:
            d = json.loads(atomicio.read_text(path))
            for acct, ws in (d.get("accounts") or {}).items():
                if isinstance(ws, dict):
                    self.data[str(acct)] = {k: v for k, v in ws.items() if k in WINDOWS and isinstance(v, dict) and _num(v.get("u")) and _num(v.get("t"))
                                                 and (v.get("r") is None or _num(v.get("r"))) and isinstance(v.get("s", ""), str)}
        except FileNotFoundError:
            pass
        except (OSError, ValueError, AttributeError) as e:      # a broken file: start empty, say so (the next event rewrites it)
            log.warning("limits: cannot read %s (%s: %s): starting empty", path, type(e).__name__, e)

    def record_event(self, account, o, ts=None):
        """Console hook. Returns True when something was stored. Never raises."""
        try:
            p = parse_event(o)
            if not p or not account:
                return False
            return self.record(str(account), p, ts)
        except Exception as e:
            log.warning("limits: event of %s not handled: %s: %s", account, type(e).__name__, e)
            return False

    def record(self, account, parsed, ts=None):
        ts = float(ts) if _num(ts) else float(self.now())
        changed = False
        with self.lock:
            cur = self.data.setdefault(account, {})
            for name, w in parsed["windows"].items():
                old = cur.get(name)
                if old and old["t"] > ts:
                    continue                                     # an older record never replaces a newer one
                new = {"u": w["utilization"], "r": w["resets_at"], "s": w["status"], "t": ts}
                if not old or (old["u"], old["r"], old["s"]) != (new["u"], new["r"], new["s"]):
                    changed = True
                cur[name] = new
            if not cur:
                self.data.pop(account, None)
                return False
            due = changed or ts - self._written.get(account, 0) >= WRITE_EVERY_S
            if due:
                self._save_locked(account, ts)
        return True

    def _save_locked(self, account, ts):
        try:
            atomicio.write_json(self.path, {"accounts": self.data})
            for a in self.data:
                self._written[a] = ts                       # the whole file was written: every account's value is on disk now
        except (OSError, TypeError, ValueError) as e:
            log.warning("limits: cannot write %s: %s", self.path, e)

    def snapshot(self, accounts, now=None):
        """accounts: [{"name", "api": bool, "active": bool}] (the profiles that exist). -> {"now", "accounts": [{"account", "api", "active", "has_data", "as_of",
        "windows": {name: {"utilization", "resets_at", "status", "expired", "ts"}}}]}. An expired window shows utilization 0 (rolled over)."""
        now = float(self.now() if now is None else now)
        rows = []
        with self.lock:
            for a in accounts:
                ws = self.data.get(a["name"]) or {}
                out = {}
                for name in WINDOWS:
                    w = ws.get(name)
                    if not w:
                        continue
                    expired = w["r"] is not None and w["r"] <= now
                    out[name] = {"utilization": 0.0 if expired else w["u"], "resets_at": w["r"], "status": "" if expired else w["s"], "expired": expired, "ts": int(w["t"])}
                rows.append({"account": a["name"], "api": bool(a.get("api")), "active": bool(a.get("active")), "has_data": bool(out),
                             "as_of": max((x["ts"] for x in out.values()), default=None), "windows": out,
                             "email": a.get("email"), "dup_of": list(a.get("dup_of") or [])})
        return {"now": int(now), "accounts": rows}
