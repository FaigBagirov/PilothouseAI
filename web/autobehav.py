"""The list for the page notice "Automatic behaviours are on": every automatic behaviour that is switched ON right now, each with one plain
sentence of what happens by itself and how to switch it off. Pure functions (no I/O): the endpoint in claude_bridge.py passes the bridge's
GET /auto_behaviours answer and the web server's own settings. The page shows the notice again whenever digest() changes.
A part the bridge could not read (None or missing) is never taken as "off": unreadable() names it and the endpoint marks the list partial
(the page then shows what is known with a "could not read" note and does not store an acknowledgement).
"""
import hashlib
import json


def _num(v, default):
    """An int from the bridge answer; missing or not a number = default (an explicit 0 stays 0)."""
    try:
        return default if v is None else int(v)
    except (TypeError, ValueError):
        return default


# bridge answer keys whose state decides an item; None / missing = unknown. Human names for the page note.
STATE_KEYS = (("permission_default", "the permission mode"), ("perm_auto_sessions", "the per-session permission modes"),
              ("limit_auto_continue", "auto-continue after a usage limit"), ("spawn_mode", "auto-approve of new sessions"),
              ("console_auto", "the automatic take-over to the console"))


def unreadable(bridge):
    """-> human names of the parts whose state is unknown (all of them, as one entry, when the bridge did not answer)."""
    if not isinstance(bridge, dict):
        return ["the bridge (not reachable)"]
    return [name for key, name in STATE_KEYS if bridge.get(key) is None]


def items(bridge, data_saver="auto", stt_local=False, models_docs=False):
    """bridge: dict from the bridge's GET /auto_behaviours (or None when the bridge is not reachable); data_saver: [web] data_saver; stt_local: a local speech engine (TinyASR) is set up; models_docs: [claude] models_from_docs is on.
    -> list of {"id", "text", "off"} in a fixed order (only behaviours that are ON)."""
    out = []
    b = bridge if isinstance(bridge, dict) else {}
    if b.get("permission_default") == "auto":
        out.append({"id": "permission_auto",
                    "text": "Console sessions run in Claude Code auto mode: most tool calls (commands, file edits) run without asking you. "
                            "A session switched to Manual on the page asks before every tool call.",
                    "off": '[console] permission_default = "manual" in config.toml (sessions that already have a choice keep it)'})
    elif b.get("permission_default") == "manual":      # unknown default: neither item (unreadable() names it)
        n = _num(b.get("perm_auto_sessions"), 0)
        if n > 0:          # the count is in the text, so the notice shows again when it changes (a session switched to auto is disclosed)
            out.append({"id": "permission_auto_sessions",
                        "text": "%d session%s switched to Claude Code auto mode on the page: most of %s tool calls run without asking you "
                                "(the other sessions ask before every tool call)." % (n, " is" if n == 1 else "s are", "its" if n == 1 else "their"),
                        "off": "switch the session to Manual on the page (its permission button)"})
    if b.get("limit_auto_continue") is True:
        out.append({"id": "limit_auto_continue",
                    "text": "A session stopped by the usage limit is sent the retry message by itself once the limit resets "
                            "(at most 3 times per session per day; sessions on a paid API key are never continued).",
                    "off": 'Settings -> Sessions -> "Continue after the usage limit" (kept by the bridge); '
                           "default for a new install: [bridge] limit_auto_continue = false in config.toml"})
    if b.get("spawn_auto_allowed") is True and b.get("spawn_mode") == "auto":
        out.append({"id": "spawn_auto",
                    "text": "Sessions may create new sessions without your Create click (at most %d per hour, existing folders only)."
                            % _num(b.get("spawn_cap"), 5),
                    "off": 'Settings -> Sessions -> "New sessions requested by sessions" set to Manual; [bridge] spawn_auto_allowed = false in config.toml removes the switch'})
    if b.get("session_account_tool") is True:
        out.append({"id": "session_account_tool",
                    "text": "A Claude session can move another session, or a whole group, to another account profile with the interface tool "
                            "set_session_account: the affected consoles restart (an idle one at once, a busy one after its current work). "
                            "Paid API accounts are always refused there.",
                    "off": "remove the interface MCP server from the sessions' Claude settings, or keep a single account profile"})
    if b.get("duplicate_login_guard") is True:
        out.append({"id": "duplicate_login_guard",
                    "text": "When a sign-in of an account profile lands on an e-mail that another profile already uses, the bridge signs that profile "
                            "out again (claude auth logout) when its earlier state is known (never the default profile; otherwise it only warns), so that each profile is the account its name "
                            "says, and the page says why.",
                    "off": "no switch: use one account profile, or sign every profile in with its own e-mail"})
    if b.get("session_account_tool") is True:
        out.append({"id": "child_account_inherit",
                    "text": "A session that another session creates (create_session, fork) starts on the same account profile as its parent, without a question "
                            "(a paid API profile of the parent is inherited too and logged; the child works on it without a separate confirmation).",
                    "off": "ask for account \"active\" when creating a session, or keep a single account profile"})
    if b.get("login_watch") is True:
        out.append({"id": "login_watch",
                    "text": "The server watches the logins of the account profiles: a banner appears above the session list and a push notification is sent "
                            "(once per login) when the login of the active account has ended or any login ends within 3 days.",
                    "off": "Settings -> Notifications -> switch off \"Permission requests\" to stop the push; the banner has no switch (keep one account profile to see less)"})
    n_move = _num(b.get("account_move_pending"), 0)
    if n_move > 0:
        out.append({"id": "account_move_pending",
                    "text": "%d running session%s still wait%s on the old account after 'Move ALL sessions to the active account': %s closed by itself "
                            "as soon as %s work has ended (it starts again under the active account with its next message)."
                            % (n_move, "" if n_move == 1 else "s", "s" if n_move == 1 else "", "it is" if n_move == 1 else "they are", "its" if n_move == 1 else "their"),
                    "off": "nothing to switch off: the list empties itself when the sessions have moved"})
    if b.get("console_auto") is True:
        idle = _num(b.get("auto_idle_s"), 60)
        out.append({"id": "console_auto",
                    "text": "Sessions marked for it are moved to the console by themselves after %d seconds of quiet "
                            "(the desktop app's process for them is stopped)." % idle,
                    "off": '[console] auto = "" in config.toml (and no "auto": true in the bridge\'s console_policy.json)'})
    if str(data_saver or "auto").strip().lower() == "auto":
        out.append({"id": "data_saver_auto",
                    "text": "Data saver (slower refresh, images on tap) switches on by itself when the browser asks to save data "
                            "or the connection is 2g / 3g.",
                    "off": 'Settings -> Chat and data -> "Data saver (slower refresh)" (this device), or [web] data_saver = "off" in config.toml'})
    if stt_local:
        out.append({"id": "stt_local_fallback",
                    "text": "When the cloud speech recognition fails (or the gateway is not reachable), the recording is recognised by the local TinyASR "
                            "program on this computer instead, without a click. Nothing is sent anywhere new.",
                    "off": "leave the [stt] keys of config.toml empty (the engine is then not used and not offered)"})
    if models_docs:
        out.append({"id": "models_from_docs",
                    "text": "The model list of the Claude page is read from the public Anthropic documentation page: one outgoing request about every 24 hours, "
                            "with no data from you in it.",
                    "off": "[claude] models_from_docs = false in config.toml (or name the models yourself in [claude] models)"})
    return out


def digest(lst):
    """Stable short hash of the list (ids, texts and switch-off hints): the page's acknowledgement key."""
    raw = json.dumps([[x.get("id"), x.get("text"), x.get("off")] for x in lst], ensure_ascii=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("ascii")).hexdigest()[:16]
