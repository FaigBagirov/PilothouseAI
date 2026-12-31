"""Retry of sessions stopped by the usage limit: one button that sends a retry to every session the limit stopped.

Detection: a session is STOPPED when, after its last real answer of the model, the main thread
(not a side chain, not isMeta) has an assistant record with isApiErrorMessage == true of one of four kinds (last_stop(), the newest wins):
    limit    error "rate_limit"
    credits  apiError "model_requires_usage_credits" / apiErrorCode "credits_required" / error "billing_error": waiting for a reset does not help
    login    error "authentication_failed"
    payment  error "oauth_org_not_allowed"
Only a REAL answer or tool call of the model ends the stop. A user message (typed, from another session, auto-continue), a placeholder record (model "<synthetic>",
e.g. "No response requested.") and any other API error are not answers: the mark in the session list must not vanish when a message arrives.
The list mark shows all four kinds (stop_mark); the retry list and auto-continue take only "limit", and never a session whose turn is running.
Text variants seen: "You've hit your 5-hour limit | resets 1pm (Europe/Berlin)", "... session limit ...", "... weekly limit | resets Nov 10, 12pm ...".
The reset moment is quotaLimits.resetsAt (unix seconds; also apiErrorParams.rate_limit_info.resetsAt); the "resets ..." text is kept for display.

All state is injected with configure() (the bridge passes its own helpers), so the tests run on fixture journals without the service.

AUTO-CONTINUE (sessions continue their work by themselves after the limit resets): auto_tick() (called once a minute by a bridge thread) sends the
same DEFAULT_TEXT through the same send_batch() as the button to every listed session whose reset moment has passed (+ AUTO_MARGIN_S), once per stop record.
Sessions that run under a paid API-credits profile (is_paid) are never continued automatically. Switch On/Off (default On; env BRIDGE_LIMIT_AUTO_CONTINUE=0/false/no/off makes the default Off) and the per-session bookkeeping live in a small state file (injected: auto_file). Credits errors are never listed (see above).
"""
import json
import logging
import os
import re
import threading
import time

import atomicio

log = logging.getLogger("bridge")

TAIL_BYTES = 131072          # basis: same tail size the bridge uses to find the last record (OPEN_TAIL); here the size of one chunk of the backward scan
STOP_MAX_BYTES = 8 * 1024 * 1024   # basis: cap of the backward scan when nothing is cached (bridge restart). A safety bound,
                             # far above the size of the last records of a journal, so a long run of unanswered messages is still scanned
CACHE_KEEP = 2000            # basis: a large list holds several hundred sessions; a smaller cache would re-read them all on every build
MAX_AGE_S = 8 * 86400        # basis: the longest limit window is the weekly one (7 days); +1 day of margin; older journals are not even opened
MAX_BATCH = 50               # basis: safety cap on one click (bounded); a normal day has far fewer stopped sessions
PAUSE_S = 1.5                # basis: pause between two sessions so that consoles start one by one (no burst of new processes)
MAX_FAILS = 3                # basis: retry rule: at most 3 failures, then stop and report
DEFAULT_TEXT = os.environ.get("BRIDGE_LIMIT_RETRY_TEXT", "").strip() or "continue"   # basis: a short neutral resume message; override with env BRIDGE_LIMIT_RETRY_TEXT
AUTO_POLL_S = 60             # basis: the page polls the same list every 60 s (limitretry.js); a stop is resumed at most one poll after reset+margin; the journal tails are cached by (size, mtime), so a poll is cheap
AUTO_MARGIN_S = 60           # basis: resetsAt is an integer second of the API's window boundary and the bridge clock may differ from the API's by the clock skew (NTP keeps it well under 1 s):
                             # one minute covers both and costs the user only one minute of waiting
AUTO_MAX_LATE_S = 24 * 3600  # basis: an adjustable choice: a stop whose reset passed more than a day ago is a session the user left alone (the list holds journals up to 8 days old);
                             # it is not resumed behind his back - the manual button still offers it
AUTO_RETRY_GAP_S = 300       # basis: after a failed send wait 5 minutes (a console start, memory or a locked session need time); with MAX_FAILS=3 the whole effort spans >= 10 minutes, not 3 seconds
AUTO_MAX_SENDS = 3          # basis: retry rule: at most 3, then stop and report, applied to automatic continues of ONE session within AUTO_SENDS_WINDOW_S
AUTO_SENDS_WINDOW_S = 86400  # basis: the shortest limit window is 5 hours, so >3 legitimate stops of one session within a day are not expected; more means a loop (a stale reset time)
AUTO_RECENT_KEEP = 20        # the page shows each "Continued after limit" toast once; 20 entries cover a long closed-tab gap
AUTO_STATE_KEEP = 500        # bound of the per-session bookkeeping (oldest dropped)
RESETS_RE = re.compile(r"resets\s+(.+)$", re.I)
_LIMIT_TEXT_RE = re.compile(r"hit your .{0,40}limit|usage limit|limit reached|rate.?limit", re.I)

_D = {}                      # injected helpers, see configure()
_cache = {}                  # path -> {"sig": (size, mtime), "end": offset after the last complete line, "val": dict | None}
_run_lock = threading.Lock()
_cache_lock = threading.Lock()   # the bridge handles each request in its own thread; the poller and a batch both read the cache
_tick_lock = threading.Lock()   # one automatic tick at a time (a tick may last minutes); the page's requests never take it
_auto_lock = threading.RLock()   # state of the automatic mode: the switch, per-session bookkeeping (one tick at a time, the page may flip the switch meanwhile)
_auto = {}                       # loaded state: {"enabled", "sessions": {local_id: {key, state, fails, t, sends[]}}, "recent": [{local_id, title, ts}]}


_paid_logged = set()             # stop-record keys already logged as "skipped: paid API account" (one log line per stop, not one per tick)


def _is_paid(account):
    """Fails closed: if the check itself breaks, the session counts as paid (an automatic send could cost money)."""
    fn = _D.get("is_paid")
    if fn is None:
        return False
    try:
        return bool(fn(account))
    except Exception as ex:
        log.error("limit_retry: paid-account check of %r failed (%s); auto-continue skips that session", account, type(ex).__name__)
        return True


def configure(**deps):
    """all_sessions() -> {local_id: session}; history_path(cli_id) -> Path | None; account_of(session) -> str; send(local_id, text, cid) -> (code, obj);
    valid_id(x) -> bool; now() -> float; sleep(s); auto_file (optional) -> path of the auto-continue state file (without it the switch stays in memory; the default comes from _auto_default());
    is_paid(account) -> bool (optional): True for a paid API-credits profile; auto_tick never continues such a session (the manual button still can);
    busy (optional): busy(local_id, session) -> True while a turn of the session is running (it is then neither listed nor sent to)."""
    _D.pop("busy", None)
    _D.update(deps)
    _cache.clear()
    with _auto_lock:
        _auto.clear()


def _text_of(msg):
    c = (msg or {}).get("content")
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        return " ".join(str(b.get("text") or "") for b in c if isinstance(b, dict) and b.get("type") == "text")
    return ""


def _resets_epoch(o):
    for blk in (o.get("quotaLimits"), ((o.get("apiErrorParams") or {}).get("rate_limit_info"))):
        if isinstance(blk, dict) and isinstance(blk.get("resetsAt"), (int, float)) and blk["resetsAt"] > 0:
            return int(blk["resetsAt"])
    return None


def _iso(s, fallback):
    import datetime
    try:
        return int(datetime.datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp())
    except (ValueError, TypeError):
        return int(fallback)


def _stop_of(o, fallback_ts):
    """One assistant record with isApiErrorMessage -> the stop dict, or None (another API error: overloaded, connection lost, ... - neither a stop nor an answer)."""
    err, txt = o.get("error"), _text_of(o.get("message")).strip()
    if o.get("apiError") == "model_requires_usage_credits" or o.get("apiErrorCode") == "credits_required" or err == "billing_error":
        stop = "credits"
    elif err == "authentication_failed":
        stop = "login"
    elif err == "oauth_org_not_allowed":
        stop = "payment"
    elif err == "rate_limit" or (not err and _LIMIT_TEXT_RE.search(txt)):
        stop = "limit"
    else:
        return None
    m = RESETS_RE.search(txt)
    kind = "weekly" if "weekly" in txt.lower() else ("session" if re.search(r"5-hour|session", txt, re.I) else "other")
    return {"stop": stop, "ts": _iso(o.get("timestamp"), fallback_ts), "text": txt[:200], "resets": (m.group(1).strip()[:60] if m else ""),
            "resets_at": _resets_epoch(o), "kind": kind}


def _decide(line, fallback_ts):
    """-> (True, stop dict | None) when this journal line settles the question (a stop record / a real answer of the model), else (False, None)."""
    if b'"assistant"' not in line:
        return False, None
    try:
        o = json.loads(line.decode("utf-8", "replace"))
    except ValueError:
        return False, None                                  # a half-written last line
    if not isinstance(o, dict) or o.get("type") != "assistant" or o.get("isSidechain") or o.get("isMeta"):
        return False, None
    if o.get("isApiErrorMessage"):
        v = _stop_of(o, fallback_ts)
        return v is not None, v
    if (o.get("message") or {}).get("model") == "<synthetic>":
        return False, None
    return True, None                                       # a real answer / thinking / tool call: not stopped


def _scan_back(f, low, size, fallback_ts):
    """Reads [low, size) from the end in chunks, newest line first, until a line settles it. `low` > 0 may cut a line: that one is ignored unless low is a line start.
    -> (found, value, end) ; end = offset just after the last complete line."""
    pos, end = size, None
    parts = []                                              # pieces of the line that is not complete yet, newest first
    while pos > low:
        step = min(TAIL_BYTES, pos - low)
        pos -= step
        f.seek(pos)
        block = f.read(step)
        if end is None and b"\n" in block:
            end = pos + block.rfind(b"\n") + 1
        if b"\n" not in block:
            parts.append(block)
            continue
        lines = block.split(b"\n")
        lines[-1] += b"".join(reversed(parts))
        parts = [lines[0]]
        for line in reversed(lines[1:]):
            found, val = _decide(line, fallback_ts)
            if found:
                return True, val, end
    whole = True
    if low > 0:
        f.seek(low - 1)
        whole = f.read(1) == b"\n"
    if whole and parts:
        found, val = _decide(b"".join(reversed(parts)), fallback_ts)
        if found:
            return True, val, (size if end is None else end)
    return False, None, (low if end is None else end)


def last_stop(path):
    """The ONE place that says whether a session is stopped, and why -> {"stop": "limit"|"credits"|"login"|"payment", "ts", "text", "resets", "resets_at", "kind"}
    or None (answered, never stopped, unreadable). Cached by (size, mtime); a grown file is read only from where the last read ended, so a stop stays known however
    many records follow it."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    sig = (st.st_size, st.st_mtime)
    with _cache_lock:
        ent = _cache.get(str(path))
    if ent and ent["sig"] == sig:
        return ent["val"]
    try:
        with open(path, "rb") as f:
            old_end = ent["end"] if ent and st.st_size > ent["sig"][0] else 0
            if old_end:                                     # appended to since the last read: still the same line boundary?
                f.seek(old_end - 1)
                if f.read(1) != b"\n":
                    old_end = 0
            low = old_end if old_end else max(0, st.st_size - STOP_MAX_BYTES)
            found, val, end = _scan_back(f, low, st.st_size, st.st_mtime)
            if not found and old_end:
                val = ent["val"]                            # nothing decisive was appended
    except OSError as e:
        log.warning("limit_retry: cannot read %s: %s", path, e)
        return None
    with _cache_lock:
        _cache[str(path)] = {"sig": sig, "end": end, "val": val}
        while len(_cache) > CACHE_KEEP:
            _cache.pop(next(iter(_cache)))
    return val


def stop_mark(path):
    """last_stop() for the mark of the session list: journals older than MAX_AGE_S are not opened (the same age as the retry list)."""
    try:
        if time.time() - os.stat(path).st_mtime > MAX_AGE_S:
            return None
    except OSError:
        return None
    return last_stop(path)


def parse_tail(path):
    """last_stop() narrowed to what the retry list and auto-continue may resume: a usage-limit stop (waiting helps), else None."""
    v = last_stop(path)
    return v if v and v["stop"] == "limit" else None


def _stopped():
    """Sessions stopped by the usage limit, newest stop first, each with "busy" = a turn is running right now."""
    now = _D["now"]()
    busy = _D.get("busy")
    items = []
    for lid, s in _D["all_sessions"]().items():
        if s.get("archived") or not s.get("cli_id"):
            continue
        p = _D["history_path"](s["cli_id"])
        if not p:
            continue
        try:
            if now - os.stat(p).st_mtime > MAX_AGE_S:
                continue
        except OSError:
            continue
        v = parse_tail(p)
        if not v:
            continue
        running = False
        if busy:
            try:
                running = bool(busy(lid, s))
            except Exception as e:                          # unknown = running: never send into a turn we cannot see
                log.warning("limit_retry: cannot tell whether %s is running (%s: %s)", lid, type(e).__name__, e)
                running = True
        items.append({"local_id": lid, "title": s.get("title") or lid, "account": _D["account_of"](s) or "", "cwd": s.get("cwd") or "", "ts": v["ts"],
                      "text": v["text"], "resets": v["resets"], "resets_at": v["resets_at"], "kind": v["kind"],
                      "reset_pending": bool(v["resets_at"] and v["resets_at"] > now), "busy": running})
    items.sort(key=lambda r: r["ts"], reverse=True)
    return items


def listing():
    """Sessions stopped by the usage limit and idle, newest stop first. -> {"now", "items": [{local_id, title, account, cwd, ts, text, resets, resets_at, kind, reset_pending}]}"""
    now = _D["now"]()
    items = []
    for r in _stopped():
        if not r.pop("busy"):
            items.append(r)
    return {"now": int(now), "items": items}


def _ram_refusal(code, obj):
    err = str((obj or {}).get("error") or "").lower()
    return code in (503, 507) and ("memory" in err or "ram" in err.split()) or "out of memory" in err


def send_batch(ids, text=None, tag=None):
    """POST /limit_retry/send. Sends `text` to each chosen session that is STILL stopped by the limit (checked again now), one after another, through the
    same send path as a page message (tag: id prefix of the batch, the automatic mode gives each session its own). Stops at the first memory refusal or after MAX_FAILS failures; the rest are reported "not_sent".
    -> (http_code, {"ok", "stopped", "results": [{local_id, title, status: sent|refused|failed|skipped|not_sent, reason}]})"""
    text = (text if text is not None else DEFAULT_TEXT)
    text = str(text).strip()
    if not isinstance(ids, list) or not ids:
        return 400, {"error": "ids must be a non-empty list"}
    if not text or len(text) > 8000:
        return 400, {"error": "text must be 1..8000 characters"}
    clean = []
    for x in ids:
        if not _D["valid_id"](x):
            return 400, {"error": "bad session id"}
        if x not in clean:
            clean.append(x)
    if len(clean) > MAX_BATCH:
        return 400, {"error": "at most %d sessions per click" % MAX_BATCH}
    if not _run_lock.acquire(blocking=False):
        return 409, {"error": "a retry batch is already running"}
    try:
        shown = {r["local_id"]: r for r in _stopped()}
        gone = "not stopped by the limit any more (the model has answered)"
        batch_id = tag or "lr%d" % int(_D["now"]())
        results, fails, stopped = [], 0, ""
        for n, lid in enumerate(clean):
            row = shown.get(lid)
            title = row["title"] if row else lid
            if stopped:
                results.append({"local_id": lid, "title": title, "status": "not_sent", "reason": stopped})
                continue
            if row and n:
                _D["sleep"](PAUSE_S)
                row = next((r for r in _stopped() if r["local_id"] == lid), None)      # re-check right before the send: the session may have resumed during the pauses
            if not row:
                results.append({"local_id": lid, "title": title, "status": "skipped", "reason": gone})
                continue
            if row["busy"]:
                results.append({"local_id": lid, "title": title, "status": "skipped", "reason": "a turn is running", "busy": True})
                continue
            try:
                code, obj = _D["send"](lid, text, "%s-%d" % (batch_id, n))
            except Exception as e:                           # the bridge's send catches its own errors; this is the last net so one session never kills the batch
                log.error("limit_retry: send to %s crashed: %s: %s", lid, type(e).__name__, e)
                code, obj = 500, {"error": "%s: %s" % (type(e).__name__, str(e)[:120])}
            if code == 200:
                results.append({"local_id": lid, "title": title, "status": "sent", "reason": str((obj or {}).get("route") or "")})
                continue
            why = str((obj or {}).get("error") or "HTTP %s" % code)[:300]
            if _ram_refusal(code, obj):
                results.append({"local_id": lid, "title": title, "status": "refused", "reason": why})
                stopped = "batch stopped: the computer is low on memory"
                continue
            fails += 1
            results.append({"local_id": lid, "title": title, "status": "refused" if 400 <= code < 500 else "failed", "reason": why})
            if fails >= MAX_FAILS:
                stopped = "batch stopped after %d failures" % MAX_FAILS
        log.info("limit_retry: batch %s: %s", batch_id, ", ".join("%s=%s" % (r["local_id"][-8:], r["status"]) for r in results))
        return 200, {"ok": all(r["status"] in ("sent", "skipped") for r in results), "stopped": stopped, "results": results}
    finally:
        _run_lock.release()


# ---------------------------------------------------------------- automatic continue after the reset
def _auto_default():
    """Default of the auto-continue switch: Off only when env BRIDGE_LIMIT_AUTO_CONTINUE is 0/false/no/off (case-insensitive), else On (unset,
    empty or any other value). Read at the moment it is needed."""
    return os.environ.get("BRIDGE_LIMIT_AUTO_CONTINUE", "").strip().lower() not in ("0", "false", "no", "off")


def _auto_state():
    """The state dict (loaded once from auto_file; a missing or broken file = defaults, a broken one is logged)."""
    with _auto_lock:
        if _auto:
            return _auto
        st = {"enabled": _auto_default(), "sessions": {}, "recent": []}     # default On unless the env var turns it Off
        path = _D.get("auto_file")
        if path:
            try:
                d = json.loads(atomicio.read_text(path))
                if isinstance(d, dict):
                    if isinstance(d.get("enabled"), bool):
                        st["enabled"] = d["enabled"]
                    if isinstance(d.get("sessions"), dict):
                        st["sessions"] = {k: v for k, v in d["sessions"].items() if isinstance(v, dict) and isinstance(v.get("key"), str)
                                          and isinstance(v.get("t", 0), (int, float)) and isinstance(v.get("fails", 0), int) and isinstance(v.get("sends", []), list)
                                          and all(isinstance(x, (int, float)) for x in v.get("sends", []))}
                    if isinstance(d.get("recent"), list):
                        st["recent"] = [x for x in d["recent"] if isinstance(x, dict) and isinstance(x.get("local_id"), str) and isinstance(x.get("title"), str)
                                        and isinstance(x.get("ts"), (int, float))][-AUTO_RECENT_KEEP:]
            except FileNotFoundError:
                pass
            except (OSError, ValueError) as e:
                log.warning("limit_retry: cannot read %s (%s: %s): auto-continue state reset to defaults", path, type(e).__name__, e)
        _auto.update(st)
        return _auto


def _auto_save():
    path = _D.get("auto_file")
    if not path:
        return
    with _auto_lock:
        st = _auto_state()
        if len(st["sessions"]) > AUTO_STATE_KEEP:
            for k in sorted(st["sessions"], key=lambda k: st["sessions"][k].get("t", 0))[:len(st["sessions"]) - AUTO_STATE_KEEP]:
                del st["sessions"][k]
        try:
            atomicio.write_json(path, st)
        except OSError as e:
            log.error("limit_retry: cannot save %s: %s (the switch and the sent marks may be lost at a restart)", path, e)


def auto_get():
    """-> {"enabled", "recent": [{local_id, title, ts}]} (for the page: the switch and the toasts)."""
    with _auto_lock:
        st = _auto_state()
        return {"enabled": st["enabled"], "recent": list(st["recent"])}


def auto_set(enabled):
    """POST /limit_retry/auto. -> (code, auto_get())"""
    if not isinstance(enabled, bool):
        return 400, {"error": "enabled must be true or false"}
    with _auto_lock:
        st = _auto_state()
        if st["enabled"] != enabled:
            st["enabled"] = enabled
            _auto_save()
            log.info("limit_retry: auto-continue after the limit switched %s", "ON" if enabled else "OFF")
        return 200, {"enabled": st["enabled"], "recent": list(st["recent"])}       # answered from the same locked state, not re-read


def page_listing():
    """GET /limit_retry: the list plus the automatic mode (switch + the latest automatic continues)."""
    out = listing()
    out["auto"] = auto_get()
    return out


def auto_tick():
    """One check (called every AUTO_POLL_S by the bridge). For each session stopped by the limit whose reset moment + AUTO_MARGIN_S has passed (and not longer ago
    than AUTO_MAX_LATE_S) sends DEFAULT_TEXT through send_batch (the button's code path: still-stopped re-check, memory refusal handling, same send), ONCE per stop record
    (key = time of the stop record + its reset moment). A failed send counts toward MAX_FAILS (spaced AUTO_RETRY_GAP_S), then the session is given up with a loud log line.
    Locks: _tick_lock = one tick at a time (a tick can last minutes: consoles start one by one); _auto_lock only around short state reads/writes, never around a send or a sleep,
    so the page (switch, list) is never blocked by a running tick. Never raises. -> list of the sessions continued in this call [{local_id, title, ts}]."""
    done = []
    if not _tick_lock.acquire(blocking=False):                       # the previous tick is still running
        return done
    try:
        with _auto_lock:
            st = _auto_state()
            if not st["enabled"]:
                return done
        now = _D["now"]()
        rows = listing()["items"]
        todo = []
        with _auto_lock:
            for r in rows:
                ra = r["resets_at"]
                if not ra or ra + AUTO_MARGIN_S > now or now - ra > AUTO_MAX_LATE_S:
                    continue
                key = "%s:%s" % (r["ts"], ra)
                if _is_paid(r.get("account")):                       # API credits are never spent without the owner: the manual button still offers it
                    if key not in _paid_logged:
                        if len(_paid_logged) > AUTO_STATE_KEEP:
                            _paid_logged.clear()
                        _paid_logged.add(key)
                        log.info("limit_retry: auto-continue skips %s (%s): it runs under the paid API account %s", r["local_id"], r["title"], r.get("account"))
                    continue
                e = st["sessions"].get(r["local_id"])
                if e and e.get("key") == key and (e.get("state") in ("sent", "gave_up") or now - e.get("t", 0) < AUTO_RETRY_GAP_S):
                    continue
                todo.append((r, key))
        for n, (r, key) in enumerate(todo[:MAX_BATCH]):
            lid, title = r["local_id"], r["title"]
            with _auto_lock:
                if not st["enabled"]:                                # switched Off while the tick was running: stop at once
                    break
                e = st["sessions"].get(lid)
                if not e or e.get("key") != key:
                    e = st["sessions"][lid] = {"key": key, "state": "retry", "fails": 0, "t": 0, "sends": (e or {}).get("sends", [])}
                e["sends"] = [t for t in e.get("sends", []) if now - t < AUTO_SENDS_WINDOW_S]
                if len(e["sends"]) >= AUTO_MAX_SENDS:
                    e.update(state="gave_up", t=now)
                    log.error("limit_retry: auto-continue GAVE UP on %s (%s): %d automatic continues within %d h and it is stopped by the limit again; use the button by hand",
                              lid, title, len(e["sends"]), AUTO_SENDS_WINDOW_S // 3600)
                    _auto_save()
                    continue
            if n:
                _D["sleep"](PAUSE_S)
            try:
                code, out = send_batch([lid], tag="la%d-%d" % (int(now), n))
            except Exception as ex:                                  # send_batch has its own nets; this keeps the loop alive whatever happens
                log.error("limit_retry: auto-continue of %s crashed: %s: %s", lid, type(ex).__name__, ex)
                code, out = 500, {"results": [{"status": "failed", "reason": "%s: %s" % (type(ex).__name__, str(ex)[:120])}]}
            if code == 409:                                          # the button's batch is running: leave everything for the next tick
                break
            res = ((out or {}).get("results") or [{}])[0]
            status, reason = res.get("status"), str(res.get("reason") or (out or {}).get("error") or "HTTP %s" % code)
            mem_blocked = False
            with _auto_lock:
                e["t"] = now
                if status == "sent":
                    e["state"] = "sent"
                    e["sends"].append(now)
                    ev = {"local_id": lid, "title": title, "ts": int(now)}
                    st["recent"] = (st["recent"] + [ev])[-AUTO_RECENT_KEEP:]
                    done.append(ev)
                    log.info("limit_retry: auto-continued after the limit: %s (%s), reset was %s", lid, title, r.get("resets") or r["resets_at"])
                elif res.get("busy"):
                    e["t"] = 0                                       # a turn started meanwhile: nothing sent, nothing counted; look again at the next tick
                elif status == "skipped":
                    e["state"] = "sent"                              # it is not stopped any more (someone resumed it): nothing to do for this stop record
                elif "memory" in str((out or {}).get("stopped") or "") or "memory" in reason.lower():
                    log.warning("limit_retry: auto-continue waits: the computer is low on memory (%s); will look again in %d s", reason, AUTO_POLL_S)
                    e["t"] = 0                                       # a gate, not a failure of this session: nothing counted, the next tick tries again
                    mem_blocked = True
                else:
                    e["fails"] = e.get("fails", 0) + 1
                    if e["fails"] >= MAX_FAILS:
                        e["state"] = "gave_up"
                        log.error("limit_retry: auto-continue GAVE UP on %s (%s) after %d failures: %s; use the button by hand", lid, title, e["fails"], reason)
                    else:
                        log.warning("limit_retry: auto-continue of %s (%s) failed (%d of %d): %s", lid, title, e["fails"], MAX_FAILS, reason)
                _auto_save()
            if mem_blocked:
                break
        return done
    except Exception as ex:
        log.error("limit_retry: auto_tick crashed: %s: %s", type(ex).__name__, ex)
        return done
    finally:
        _tick_lock.release()
