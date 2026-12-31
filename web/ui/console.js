/* ConsoleUI: console mode of a Claude Code session on the live page (take over / give back, Stop, permission cards, live output).
   First draft written by a free model (gemini-3.5-flash-lite), reviewed and corrected by the executor session. */
window.ConsoleUI = (function () {
  "use strict";
  var instance = null;
  var STYLE_ID = "conStyle";
  var PREFIX = "/api/claude/bridge/console/";
  var CSS = [
    ".con-bar { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; padding: 6px 12px; font-size: 13px; color: var(--text, #e6e6e6); box-sizing: border-box; }",
    ".con-bar:empty, .con-cards:empty, .con-live:empty { display: none; }",
    ".con-badge { display: inline-flex; align-items: center; padding: 2px 8px; border-radius: 4px; font-weight: 600; font-size: 12px; }",
    ".con-badge-green { background: #1b4332; color: #52b788; }",
    ".con-badge-grey { background: #343a40; color: #adb5bd; }",
    ".con-badge-red { background: #5c1d1d; color: #ff8787; }",
    ".con-badge-orange { background: #5a3b0a; color: #f2b24c; }",
    ".con-btn { display: inline-flex; align-items: center; justify-content: center; min-height: 32px; padding: 0 12px; border-radius: 6px; border: 1px solid var(--line, #2a2f3a); background: var(--bg-field, #1b1f27); color: var(--text, #e6e6e6); cursor: pointer; font-size: 13px; font-family: inherit; }",
    ".con-btn:hover { background: #262c38; }",
    ".con-btn-green { background: #1b4332; border-color: #2d6a4f; color: #8fe0b3; }",
    ".con-btn-red { background: #5c1d1d; border-color: #842029; color: #ffb3b3; }",
    ".con-btn:disabled { opacity: .5; cursor: default; }",
    ".con-checkbox { display: inline-flex; align-items: center; gap: 4px; cursor: pointer; }",
    ".con-hint { width: 100%; font-size: 11px; color: var(--muted, #8a8f98); }",
    ".con-cards { display: flex; flex-direction: column; gap: 8px; padding: 8px 12px; box-sizing: border-box; }",
    ".con-card { background: var(--bg-field, #1b1f27); border: 1px solid var(--accent, #4c8dff); border-radius: 8px; padding: 10px 12px; box-sizing: border-box; width: 100%; }",
    ".con-card-title { font-weight: 700; margin-bottom: 8px; font-size: 13px; }",
    ".con-card-pre { background: #14171e; border: 1px solid var(--line, #2a2f3a); border-radius: 4px; padding: 8px; max-height: 220px; overflow: auto; font-family: Consolas, monospace; font-size: 12px; white-space: pre-wrap; word-break: break-all; margin: 0 0 10px; color: var(--text, #e6e6e6); }",
    ".con-card-md { font-family: inherit; font-size: 13px; white-space: normal; word-break: normal; overflow-wrap: anywhere; }",
    ".con-card-md .con-card-file { font-family: Consolas, monospace; font-size: 12px; opacity: .85; margin: 0 0 6px; overflow-wrap: anywhere; }",
    ".con-card-md .con-card-sec { font-weight: 700; font-size: 12px; opacity: .8; margin: 8px 0 2px; }",
    ".con-card-actions { display: flex; gap: 8px; flex-wrap: wrap; }",
    ".con-live { padding: 6px 12px; font-size: 13px; color: var(--text, #e6e6e6); max-height: 38vh; overflow-y: auto; box-sizing: border-box; border-top: 1px solid var(--line, #2a2f3a); }",
    ".con-live-bubble { margin: 6px 0; padding: 8px 12px; border-radius: 12px; background: var(--box, #23272f); white-space: pre-wrap; word-break: break-word; }",
    ".con-tool-line { color: var(--muted, #8a8f98); font-size: 12px; font-family: Consolas, monospace; margin: 2px 0; }",
    ".con-act-head { display: flex; align-items: center; gap: 6px; padding: 4px 2px; cursor: pointer; font-size: 12px; color: var(--muted, #8a8f98); font-family: Consolas, monospace; user-select: none; min-height: 24px; box-sizing: border-box; }",
    ".con-act-head .t { flex: 0 0 auto; font-weight: 600; } .con-act-head .last { flex: 1 1 auto; min-width: 0; overflow: hidden; white-space: nowrap; text-overflow: ellipsis; opacity: .8; }",
    ".con-live.act-collapsed .con-step { display: none; }",
    ".con-master { display: flex; align-items: center; gap: 6px; padding: 4px 2px; cursor: pointer; font-size: 12px; color: var(--text, #e6e6e6); user-select: none; min-height: 26px; box-sizing: border-box; position: sticky; top: -6px; background: var(--bg, #14171e); z-index: 1; }",
    ".con-master .t { font-weight: 600; } .con-master .n { color: var(--muted, #8a8f98); }",
    "/* an assistant text is never folded: only the thinking and the tool steps go into the collapsed \"Working\" block */",
    ".con-live.live-collapsed > :not(.con-master):not(.con-live-bubble) { display: none !important; }",
    ".con-think { font-style: italic; } .con-think.has, .con-step.has { cursor: pointer; user-select: none; }",
    ".con-think.has::before { content: '\\25B8  '; opacity: .7; } .con-think.has.open::before { content: '\\25BE  '; }",
    ".con-live.act-collapsed .con-sbody { display: none; }",
    ".con-think-body { margin: 2px 0 4px 14px; padding: 3px 8px; border-left: 2px solid var(--line2, #3a4150); white-space: pre-wrap; word-break: break-word; font-size: 12px; color: var(--muted, #8a8f98); max-height: 200px; overflow: auto; }",
    ".con-error-text { color: #ff8787; }",
    ".con-muted { color: var(--muted, #8a8f98); }",
    ".con-modal-back { position: fixed; inset: 0; background: rgba(0,0,0,.6); z-index: 80; display: flex; align-items: center; justify-content: center; padding: 16px; }",
    ".con-modal { width: min(520px, 100%); max-height: 100%; overflow-y: auto; background: var(--bg-side, #1b1f27); border: 1px solid var(--line2, #3a4150); border-radius: 10px; padding: 16px; }",
    ".con-modal-title { font-weight: 700; font-size: 16px; margin-bottom: 8px; }",
    ".con-modal p { margin: 0 0 10px; line-height: 1.4; font-size: 14px; }"
  ].join("\n");

  function injectStyle() {
    if (document.getElementById(STYLE_ID)) { return; }
    var st = document.createElement("style");
    st.id = STYLE_ID;
    st.textContent = CSS;
    document.head.appendChild(st);
  }

  function oneLine(s, max) {
    s = String(s == null ? "" : s).replace(/\s+/g, " ").trim();
    return s.length > max ? s.slice(0, max) + "…" : s;
  }

  function toolDetail(input) {
    input = input || {};
    var v = input.command || input.file_path || input.pattern || input.path || input.description || input.url || "";
    return oneLine(v, 160);
  }

  function cardText(tool, input) {
    input = input || {};
    var t = String(tool || "");
    if (t === "Bash" || t === "PowerShell") { return String(input.command || ""); }
    if (t === "Write") { return "File: " + (input.file_path || "") + "\n\n" + (input.content || ""); }
    if (t === "Edit") { return "File: " + (input.file_path || "") + "\n\n--- was:\n" + (input.old_string || "") + "\n\n+++ now:\n" + (input.new_string || ""); }
    if ((t === "Read" || t === "Glob" || t === "Grep") && (input.file_path || input.path || input.pattern)) {
      return [input.file_path, input.path, input.pattern].filter(Boolean).join("\n");
    }
    if (t === "AskUserQuestion" && Array.isArray(input.questions)) {
      return input.questions.map(function (q) {
        var o = Array.isArray(q.options) ? q.options.map(function (x) { return "  • " + (x.label || ""); }).join("\n") : "";
        return (q.question || "") + (o ? "\n" + o : "");
      }).join("\n\n");
    }
    try { return JSON.stringify(input, null, 2); } catch (e) { return String(input); }
  }

  // Write / Edit of a prose file (.md, .markdown, .mdx, .txt, .rst, README / LICENSE-like names) is shown as formatted text, like a chat message; code files stay monospace.
  // Rendering goes through UX.renderRich (ui/common.js): it builds DOM with textContent, so the file's text can never inject HTML.
  var PROSE_EXT = /\.(md|markdown|mdx|txt|rst)$/i;
  function isProseFile(p) { p = String(p || ""); var base = p.split(/[\\/]/).pop(); return PROSE_EXT.test(base) || /^(readme|license|licence|changelog|notes?|todo|authors|contributing)$/i.test(base); }
  function richCard(a) {
    var inp = a.input || {}, tool = a.tool;
    if (!(tool === "Write" || tool === "Edit") || !isProseFile(inp.file_path) || !window.UX || typeof UX.renderRich !== "function") { return null; }
    var box = document.createElement("div"); box.className = "con-card-pre con-card-md";
    function add(cls, text) { var d = document.createElement("div"); d.className = cls; d.textContent = text; box.appendChild(d); }
    function body(text) { var d = document.createElement("div"); UX.renderRich(d, String(text || "")); box.appendChild(d); }
    add("con-card-file", "File: " + (inp.file_path || ""));
    if (tool === "Write") { body(inp.content); }
    else { add("con-card-sec", "was:"); body(inp.old_string); add("con-card-sec", "now:"); body(inp.new_string); }
    return box;
  }

  function Inst(cfg) {
    this.cfg = cfg;
    this.id = null;
    this.status = null;
    this.seq = 0;
    this.tStatus = null;
    this.tEvents = null;
    this.busyStatus = false;
    this.busyEvents = false;
    this.lastErrToast = 0;
    this.shownHandover = null;
    this.handoverText = "";
    this.firstBatch = true;
    this.barHash = "";
    this.steps = {};            // tool_use id -> the open-able body of its live row
    this.cur = null;            // the "current text" element of the live bubble
    this.liveOpen = false;      // the "Working" block is open only after a click, until the turn ends
    this.handed = [];           // normalised texts the thread already shows (handOver): their live bubbles are gone and are not drawn again
    this.skipDelta = false;
    this.onVis = this.onVis.bind(this);
    document.addEventListener("visibilitychange", this.onVis);
    [["bar", "con-bar"], ["cards", "con-cards"], ["live", "con-live"]].forEach(function (p) {
      if (cfg[p[0]]) { cfg[p[0]].classList.add(p[1]); }
    });
    injectStyle();
  }

  Inst.prototype.destroy = function () {
    this.stop();
    document.removeEventListener("visibilitychange", this.onVis);
    this.clearDom();
  };

  Inst.prototype.clearDom = function () {
    var c = this.cfg;
    ["bar", "cards", "live"].forEach(function (k) { if (c[k]) { c[k].textContent = ""; } });
  };

  Inst.prototype.onVis = function () {
    if (document.hidden) { this.stop(); } else if (this.id) { this.start(); }
  };

  Inst.prototype.start = function () {
    var self = this;
    this.stop();
    if (!this.id || document.hidden) { return; }
    var saver = !!(this.cfg.saver && this.cfg.saver());          // Data saver: status every 10 s instead of 2 s, live events every 1.5 s instead of 0.6 s
    this.tStatus = setInterval(function () { self.pollStatus(); }, saver ? 10000 : 2000);
    this.tEvents = setInterval(function () { self.pollEvents(); }, saver ? 1500 : 600);
    this.pollStatus();
  };

  Inst.prototype.stop = function () {
    clearInterval(this.tStatus); clearInterval(this.tEvents);
    this.tStatus = this.tEvents = null;
  };

  Inst.prototype.setSession = function (id) {
    this.stop();
    this.id = id || null;
    this.status = null; this.seq = 0; this.firstBatch = true; this.barHash = ""; this.paintTakeMenu(null);
    this.shownHandover = null; this.handoverText = ""; this.cur = null; this.liveOpen = false; this.handed = []; this.skipDelta = false;
    this.busyStatus = this.busyEvents = false;
    this.clearDom();
    if (this.id) { this.start(); }
  };

  Inst.prototype.err = function (e) {
    var now = Date.now();
    if (now - this.lastErrToast > 30000) {
      this.lastErrToast = now;
      try { this.cfg.toast("Console: " + (e && e.message ? e.message : String(e))); } catch (x) { /* ignore */ }
    }
  };

  Inst.prototype.pollStatus = function () {
    var self = this, id = this.id;
    if (!id || this.busyStatus || document.hidden) { return; }
    this.busyStatus = true;
    this.cfg.api(PREFIX + "status/" + id, { method: "GET" }).then(function (st) {
      self.busyStatus = false;
      if (self.id === id) { self.applyStatus(st); }
    }).catch(function (e) { self.busyStatus = false; self.err(e); });
  };

  Inst.prototype.pollEvents = function () {
    var self = this, id = this.id;
    if (!id || this.busyEvents || document.hidden || !this.status || !this.status.locked) { return; }
    this.busyEvents = true;
    this.cfg.api(PREFIX + "events/" + id + "?since=" + this.seq, { method: "GET" }).then(function (d) {
      self.busyEvents = false;
      if (self.id === id) { self.applyEvents(d); }
    }).catch(function (e) { self.busyEvents = false; self.err(e); });
  };

  Inst.prototype.post = function (action, extra) {
    var self = this, body = { session_id: this.id };
    Object.keys(extra || {}).forEach(function (k) { body[k] = extra[k]; });
    return this.cfg.api(PREFIX + action, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) })
      .then(function (r) { self.pollStatus(); return r; })
      .catch(function (e) {
        if (e && e.message === "login required") { throw e; }
        try { self.cfg.toast("Not done: " + (e && e.message ? e.message : String(e))); } catch (x) { /* ignore */ }   // a failed action is always visible (the err() toast is rate-limited)
        self.barHash = ""; self.renderBar(); throw e;
      });
  };

  Inst.prototype.applyStatus = function (st) {
    this.status = st;
    var h = st.handover;
    if (h && h.ts !== this.shownHandover) {
      this.shownHandover = h.ts;
      this.handoverText = h.text || "";
      try { this.cfg.toast(this.handoverText); } catch (e) { /* ignore */ }
    }
    if (!h && st.state === "starting_console") { this.handoverText = ""; }
    this.renderBar();
    this.renderCards();
  };

  Inst.prototype.renderBar = function () {
    var st = this.status, bar = this.cfg.bar, self = this;
    if (!st || !bar) { this.paintTakeMenu(null); return; }
    var hash = JSON.stringify([st.state, st.detail, st.locked, st.busy, st.allowed, st.auto, st.pending_move, this.handoverText, st.relay, st.account, st.stale_account, st.terminal, st.daemon, st.terminal_candidates, st.terminal_takeover]);
    if (hash === this.barHash) { return; }
    this.barHash = hash;
    bar.textContent = "";
    this.paintTakeMenu(st);
    function el(tag, cls, text) { var e = document.createElement(tag); if (cls) { e.className = cls; } if (text != null) { e.textContent = text; } return e; }
    if (!st.allowed) { bar.appendChild(el("span", "con-badge con-badge-grey", "console mode is not allowed for this session")); return; }
    var changing = ["pausing", "waiting_idle", "stopping_app", "starting_console"].indexOf(st.state) >= 0;
    // With the relay off (the default) every session runs through its own console process: it is started by the first message.
    var direct = st.relay === false;
    var badge = el("span", "con-badge " + (st.locked ? "con-badge-green" : "con-badge-grey"),
                   st.locked ? (direct ? "● running" + (st.account ? " (" + st.account + ")" : "") : "● on console") : (direct ? "○ not running: starts with your next message" : "● in app"));
    var dm = !st.locked ? st.daemon : null, term = !st.locked ? (dm ? Object.assign({}, dm, { kind: "exact", daemon: true }) : st.terminal) : null, tk = st.terminal_takeover;
    if (term && term.daemon) {
      badge.className = "con-badge con-badge-orange";
      badge.textContent = "● running as a background session (claude daemon)";
      badge.title = "The real session process is pid " + term.pid + (term.attach && term.attach.length ? "; terminals attached to it (clients, not writers): " + term.attach.join(", ") : "; no terminal is attached") +
                    ". The page cannot write to it until you take it over: it is stopped with `claude stop` (the conversation is kept) and continues here.";
    } else if (term) {
      badge.className = "con-badge con-badge-orange";
      badge.textContent = "● open in a terminal (pid " + term.pid + ")";
      badge.title = "An interactive claude in a console window runs this session" + (term.kind === "exact" ? "" : " (matched by folder and file time: " + term.kind + ")") +
                    (term.cwd ? "; folder " + term.cwd : "") + ". The page cannot write to it until you take it over.";
    }
    if (st.state === "error") { badge.className = "con-badge con-badge-red"; }
    bar.appendChild(badge);
    var text = "";
    if (changing) { text = "moving to the console… " + (st.detail || ""); }
    else if (st.state === "returning") { text = "returning to the app…"; }
    else if (st.state === "handing_over") { text = st.detail ? st.detail : "the app took the session, the console is closing…"; }
    else if (st.state === "error") { text = "error: " + (st.detail || ""); }
    if (text) { bar.appendChild(el("span", st.state === "error" ? "con-error-text" : "con-muted", text)); }
    if (term || (st.terminal_candidates && st.terminal_candidates.length && !st.locked)) { this.terminalBar(bar, st, term, tk, el); }
    if (st.pending_move && !st.locked) {
      bar.appendChild(el("span", "con-muted", "will move to the console when the session is idle…"));
      var cw = el("button", "con-btn", "Cancel waiting");
      cw.onclick = function () { cw.disabled = true; self.post("cancel_pending").catch(function () { cw.disabled = false; }); };
      bar.appendChild(cw);
    } else if (!direct && !st.locked && (st.state === "app" || st.state === "error")) {
      var b = el("button", "con-btn con-btn-green", "Move to console");
      b.title = "Take the session over from the app: messages then go straight to a console process";
      b.onclick = function () { b.disabled = true; self.moveFlow(function () { b.disabled = false; }); };
      bar.appendChild(b);
    }
    if (st.locked && st.state === "running") {
      var r = el("button", "con-btn", direct ? "Stop process" : "Return to app");
      r.title = direct ? "Close this session's process (it starts again with the next message; the app can use the session meanwhile)" : "";
      r.onclick = function () {
        if (window.confirm(direct ? "Stop the session's process? The running turn will finish first; the next message starts it again." : "Return the session to the app? The running turn will finish first.")) { r.disabled = true; self.post("stop").catch(function () { r.disabled = false; }); }
      };
      bar.appendChild(r);
    }
    if (st.locked && st.busy) {
      var s = el("button", "con-btn con-btn-red", "Stop");
      s.onclick = function () { s.disabled = true; self.post("interrupt").catch(function () { s.disabled = false; }); };
      bar.appendChild(s);
    }
    // No "auto" checkbox: a session goes to the console only when the user presses "Move to console" himself.
    if (this.handoverText) { bar.appendChild(el("div", "con-hint con-error-text", this.handoverText)); }
    if (st.locked && st.stale_account) {
      bar.appendChild(el("div", "con-hint con-error-text", "This process runs under account «" + st.account + "», not the active one. Stop it (it restarts under the active account with the next message), or use Settings → Accounts and limits → \"Move ALL sessions to the active account\"."));
    }
    if (st.locked) { var note = el("div", "con-hint con-note", "The app screen will show console messages only after the app is restarted."); note.title = note.textContent; bar.appendChild(note); }
  };

  // A session that runs in a manual terminal: "Take over when idle" (default) / "Take over now" (confirm). Ambiguous guesses ask first.
  // Take-over actions of a terminal / background session. Shown in the session menu (the page's ⋯ menu) only while such a session is open.
  Inst.prototype.takeover = function (mode, t, confirm) {
    var self = this;
    return this.post("takeover", { mode: mode, pid: t.pid, confirm: !!confirm }).then(function () {
      try { self.cfg.toast(mode === "idle" ? "Will take the session over when its terminal turn ends." : "Taking the session over from the terminal…"); } catch (e) { /* ignore */ }
    }).catch(function () {});
  };
  Inst.prototype.nowDialog = function (t, confirm) {
    var self = this;
    this.modal("Take over now?", ["" + (t.daemon ? "The background session (pid " : "The terminal process (pid ") + t.pid + ") will be stopped immediately: the step it is working on and its background tasks are cut.",
                                  "Anything typed in that window but not sent is lost. The session continues here, on the page."],
               { items: [{ text: "Take over now", cls: "con-btn-red", run: function () { self.takeover("now", t, confirm); } }, { text: "Cancel" }] });
  };
  Inst.prototype.paintTakeMenu = function (st) {
    var m = this.cfg.menu; if (!m) { return; }
    var self = this, dm = st && !st.locked ? st.daemon : null, term = dm ? Object.assign({}, dm, { kind: "exact", daemon: true }) : (st && !st.locked ? st.terminal : null);
    var waiting = !!(st && st.state === "waiting_terminal" && st.terminal_takeover), t = term || (waiting ? { pid: st.terminal_takeover.pid } : null);
    function close(b) { if (b.parentNode) { b.parentNode.classList.remove("open"); } }
    if (m.idle) {
      m.idle.style.display = t && !waiting ? "" : "none";
      m.idle.onclick = function () { close(m.idle); if (t) { self.takeover("idle", t, false); } };
    }
    if (m.now) {
      m.now.style.display = t ? "" : "none";
      m.now.onclick = function () { close(m.now); if (t) { self.nowDialog(t, false); } };
    }
  };

  Inst.prototype.terminalBar = function (bar, st, term, tk, el) {
    var self = this;
    if (st.state === "waiting_terminal" && tk) {
      bar.appendChild(el("span", "con-muted", "waiting for the terminal to finish its turn" + (tk.why ? " (" + tk.why + ")" : "") + (tk.queued ? "; " + tk.queued + " message(s) queued" : "") + "…"));
      var cw = el("button", "con-btn", "Cancel waiting");
      cw.onclick = function () { cw.disabled = true; self.post("cancel_pending").catch(function () { cw.disabled = false; }); };
      bar.appendChild(cw);
      return;
    }
    if (st.state === "stopping_terminal") { bar.appendChild(el("span", "con-muted", "stopping the terminal process… " + (st.detail || ""))); return; }
    if (term) { return; }   // the take-over actions live in the session menu (paintTakeMenu)
    (st.terminal_candidates || []).forEach(function (t) {
      bar.appendChild(el("span", "con-muted", "A terminal (pid " + t.pid + (t.cwd ? ", " + t.cwd : "") + ") may be this session (" + t.candidates.length + " fit)."));
      var q = el("button", "con-btn", "It is this one…");
      q.onclick = function () {
        self.modal("Is that terminal this session?", ["The terminal pid " + t.pid + " was started in " + (t.cwd || "an unknown folder") + " and has not told its session id; this session's transcript was changed after it started.",
                                                       "Only say yes if you are sure: the process will be stopped."],
                   { items: [{ text: "Yes, take it over when idle", cls: "con-btn-green", run: function () { self.takeover("idle", t, true); } },
                             { text: "Yes, take it over now", cls: "con-btn-red", run: function () { self.nowDialog(t, true); } }, { text: "No" }] });
      };
      bar.appendChild(q);
    });
  };

  // A small modal dialog: title, lines of text, buttons [{text, cls, run}]. Closed by any button, by Esc and by the dimmed area.
  Inst.prototype.modal = function (title, lines, buttons) {
    var back = document.createElement("div"); back.className = "con-modal-back";
    var box = document.createElement("div"); box.className = "con-modal"; box.setAttribute("role", "dialog"); box.setAttribute("aria-modal", "true");
    var h = document.createElement("div"); h.className = "con-modal-title"; h.textContent = title; box.appendChild(h);
    lines.forEach(function (t) { var p = document.createElement("p"); p.textContent = t; box.appendChild(p); });
    var row = document.createElement("div"); row.className = "con-card-actions"; box.appendChild(row);
    function close() { document.removeEventListener("keydown", onKey); if (back.parentNode) { back.parentNode.removeChild(back); } }
    function onKey(e) { if (e.key === "Escape") { close(); if (buttons.cancel) { buttons.cancel(); } } }
    buttons.items.forEach(function (b) {
      var bt = document.createElement("button"); bt.className = "con-btn " + (b.cls || ""); bt.textContent = b.text;
      bt.onclick = function () { close(); if (b.run) { b.run(); } };
      row.appendChild(bt);
    });
    back.onclick = function (e) { if (e.target === back) { close(); if (buttons.cancel) { buttons.cancel(); } } };
    document.addEventListener("keydown", onKey);
    back.appendChild(box); document.body.appendChild(back);
    var first = row.querySelector("button"); if (first) { first.focus(); }
  };

  // "Move to console": ask the service what it means right now, then confirm with the price (or offer to wait until idle).
  Inst.prototype.moveFlow = function (done) {
    var self = this, id = this.id;
    this.cfg.api(PREFIX + "precheck/" + id, { method: "GET" }).then(function (pc) {
      if (!pc.idle) {
        var why = (pc.reasons && pc.reasons.length) ? pc.reasons.join("; ") : "it is working";
        self.modal("The session is busy", ["Reason: " + why + ".", "It was not moved: a running turn, background task or shell would be cut off.",
                                             "It can be moved as soon as it is idle."],
                   { items: [{ text: "Move when idle", cls: "con-btn-green", run: function () {
                       self.post("start", { when_idle: true }).then(function () { try { self.cfg.toast("It will move to the console when the session is idle."); } catch (e) { /* ignore */ } }).catch(function () {});
                       done(); } }, { text: "Cancel", run: done }], cancel: done });
        return;
      }
      var tokens = (pc.est_tokens || [0, 0]).map(function (n) { return Math.round(n / 1000) + "k"; });
      var cost = (pc.est_cost_usd || [0, 0]).map(function (c) { return "$" + c.toFixed(2); });
      self.modal("Move this session to the console?", [
        "The session is idle. It will be taken over from the Claude app by a console process that this page talks to directly.",
        "Cost: the first message re-reads the whole history (cold start): about " + tokens[0] + "–" + tokens[1] + " tokens, roughly " + cost[0] + "–" + cost[1] +
          " on this model (" + (pc.family || "?") + ", a rough estimate). Later messages are much cheaper while the process lives.",
        "While the session is on the console the Claude app on the PC will not show new messages until the app is restarted.",
        "You can return it to the app at any time."],
        { items: [{ text: "Move to console", cls: "con-btn-green", run: function () { self.handoverText = ""; self.post("start").catch(function () {}); done(); } },
                  { text: "Cancel", run: done }], cancel: done });
    }).catch(function (e) { self.err(e); done(); });
  };

  Inst.prototype.renderCards = function () {
    var box = this.cfg.cards, st = this.status, self = this;
    if (!box || !st) { return; }
    var want = {};
    (st.approvals || []).forEach(function (a) { if (a.status === "pending" || !a.status) { want[a.request_id] = a; } });
    Array.prototype.slice.call(box.children).forEach(function (c) {
      var rid = c.getAttribute("data-rid");
      if (!want[rid]) { box.removeChild(c); } else { delete want[rid]; }
    });
    Object.keys(want).forEach(function (rid) {
      box.appendChild(self.makeCard(want[rid]));
      try { if (self.cfg.notify) { self.cfg.notify("Permission required", want[rid].tool || "", "apr:" + rid, "approvals"); } } catch (e) { /* ignore */ }
    });
  };

  Inst.prototype.makeCard = function (a) {
    var self = this, card = document.createElement("div");
    card.className = "con-card";
    card.setAttribute("data-rid", a.request_id);
    var t = document.createElement("div");
    t.className = "con-card-title";
    t.textContent = a.tool === "AskUserQuestion" ? "The session asks a question" : ("Allow the tool: " + (a.tool || "") + "?");
    card.appendChild(t);
    var pre = richCard(a);
    if (!pre) { pre = document.createElement("pre"); pre.className = "con-card-pre"; pre.textContent = cardText(a.tool, a.input); }
    card.appendChild(pre);
    if (a.tool === "AskUserQuestion") {
      var m = document.createElement("div");
      m.className = "con-hint"; m.style.marginBottom = "8px";
      m.textContent = "answer the questions via “Deny” and a message in the chat";
      card.appendChild(m);
    }
    var row = document.createElement("div");
    row.className = "con-card-actions";
    var ok = document.createElement("button"), no = document.createElement("button");
    ok.className = "con-btn con-btn-green"; ok.textContent = "Allow";
    no.className = "con-btn con-btn-red"; no.textContent = "Deny";
    function decide(allow) {
      ok.disabled = no.disabled = true;
      (allow ? ok : no).textContent = "sent…";
      self.post("approve", { request_id: a.request_id, allow: allow }).catch(function () {
        ok.disabled = no.disabled = false; ok.textContent = "Allow"; no.textContent = "Deny";
      });
    }
    ok.onclick = function () { decide(true); };
    no.onclick = function () { decide(false); };
    row.appendChild(ok); row.appendChild(no);
    card.appendChild(row);
    return card;
  };

  Inst.prototype.applyEvents = function (d) {
    if (!d || !Array.isArray(d.events)) { return; }
    if (typeof d.seq === "number") { this.seq = d.seq; }
    var evs = d.events;
    if (this.firstBatch && evs.length) {
      this.firstBatch = false;
      if (evs[evs.length - 1].kind === "result") { return; }      // an old, finished turn: the history already shows it
    }
    for (var i = 0; i < evs.length; i++) { this.renderEvent(evs[i]); }
    var live = this.cfg.live;
    if (live) {
      while (live.children.length > 60) { var self2 = this, victim = Array.prototype.filter.call(live.children, function (c) { return c !== self2.head && c !== self2.master; })[0]; if (!victim) { break; } live.removeChild(victim); }
      live.scrollTop = live.scrollHeight;
    }
  };

  var ACT_KEY = "claude_live.act.live";
  function actOpen() { try { return localStorage.getItem(ACT_KEY) === "1"; } catch (e) { return false; } }
  // header row of the command block: collapsed by default, shows the newest step; the state is remembered
  Inst.prototype.updateHead = function () {
    var live = this.cfg.live, steps = live.querySelectorAll(".con-step"), self = this;
    if (!steps.length) { if (this.head && this.head.parentNode) { this.head.remove(); } live.classList.remove("act-collapsed"); return; }
    if (!this.head) {
      var h = document.createElement("div"); h.className = "con-act-head"; h.setAttribute("role", "button"); h.tabIndex = 0;
      h.innerHTML = '<span class="t"></span><span class="last"></span>';
      var tg = function () { try { localStorage.setItem(ACT_KEY, actOpen() ? "0" : "1"); } catch (e) { /* ignore */ } self.updateHead(); };
      h.onclick = tg; h.onkeydown = function (e) { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); tg(); } };
      this.head = h;
    }
    var anchor = (this.master && this.master.parentNode === live) ? this.master.nextSibling : live.firstChild;
    if (anchor !== this.head) { live.insertBefore(this.head, anchor); }
    var open = actOpen();
    live.classList.toggle("act-collapsed", !open);
    this.head.setAttribute("aria-expanded", open ? "true" : "false");
    this.head.firstChild.textContent = (open ? "▾ " : "▸ ") + "Commands · " + steps.length;
    this.head.lastChild.textContent = open ? "" : steps[steps.length - 1].textContent.replace(/^▸\s*/, "");
  };

  // the thinking rows and steps fold into one "Working" header row, collapsed by default for every turn; a click opens it for the rest of that turn only
  // (this.liveOpen, reset when the turn ends). Text written by the model mid-turn is never folded: it stays a visible bubble.
  Inst.prototype.updateMaster = function () {
    var live = this.cfg.live, self = this;
    if (!live) { return; }
    var kids = Array.prototype.filter.call(live.children, function (c) { return c !== self.master && !c.classList.contains("con-live-bubble"); });      // text bubbles do not count: they are never folded
    if (!kids.length) { if (this.master && this.master.parentNode) { this.master.remove(); } live.classList.remove("live-collapsed"); return; }
    if (!this.master) {
      var m = document.createElement("div"); m.className = "con-master"; m.setAttribute("role", "button"); m.tabIndex = 0;
      m.innerHTML = '<span class="t"></span><span class="n"></span>';
      var tg = function () { self.liveOpen = !self.liveOpen; self.updateMaster(); };
      m.onclick = tg; m.onkeydown = function (e) { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); tg(); } };
      this.master = m;
    }
    if (live.firstChild !== this.master) { live.insertBefore(this.master, live.firstChild); }
    var col = !this.liveOpen, steps = live.querySelectorAll(".con-step").length;
    live.classList.toggle("live-collapsed", col);
    this.master.setAttribute("aria-expanded", col ? "false" : "true");
    this.master.firstChild.textContent = (col ? "▸ " : "▾ ") + (this.thinking ? "Thinking…" : "Working");
    this.master.lastChild.textContent = steps ? "· " + steps + " step" + (steps === 1 ? "" : "s") : "";
  };

  Inst.prototype.line = function (cls, text) {
    var e = document.createElement("div");
    e.className = "con-tool-line" + (cls ? " " + cls : "");
    e.textContent = text;
    this.cfg.live.appendChild(e);
    if (cls === "con-step") { this.updateHead(); }
    this.updateMaster();
    return e;
  };

  // a live row that opens a body under it (the full command and its output / the thinking text); the body text can be replaced later
  Inst.prototype.expandable = function (row, text, cls) {
    var body = document.createElement("div"); body.className = "con-think-body " + (cls || "con-sbody"); body.textContent = text; body.style.display = "none";
    row.after(body); row.classList.add("has");
    row.setAttribute("role", "button"); row.tabIndex = 0;
    var tg = function () { var o = body.style.display === "none"; body.style.display = o ? "" : "none"; row.classList.toggle("open", o); var t0 = row.firstChild; if (t0 && t0.nodeType === 3 && /^[▸▾] /.test(t0.nodeValue)) { t0.nodeValue = (o ? "▾ " : "▸ ") + t0.nodeValue.slice(2); } row.setAttribute("aria-expanded", String(o)); };
    row.onclick = tg; row.onkeydown = function (e) { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); tg(); } };
    return body;
  };

  function normText(t) { return String(t || "").replace(/\s+/g, " ").trim(); }

  // The thread poll drew assistant texts from the transcript: their live bubbles go (the thread copy is the only one), and the same text is never drawn live again.
  // A bubble that is still streaming and is not yet equal to a thread text stays. No scroll jump: only the live block shrinks, the thread box is not touched here.
  Inst.prototype.handOver = function (texts) {
    var live = this.cfg.live, self = this;
    if (!live || !texts || !texts.length) { return; }
    var norm = texts.map(normText).filter(Boolean);
    norm.forEach(function (n) { self.handed.push(n); });          // one entry per drawn text: two identical answers ("Done.") are matched one by one
    if (self.handed.length > 200) { self.handed = self.handed.slice(-200); }
    Array.prototype.slice.call(live.querySelectorAll(".con-live-bubble")).forEach(function (b) {
      if (norm.indexOf(normText(b.textContent)) < 0) { return; }
      if (b === self.cur) { self.cur = null; self.skipDelta = true; }
      b.remove();
    });
    this.updateMaster();
  };

  Inst.prototype.renderEvent = function (ev) {
    var live = this.cfg.live, self = this;
    if (!live) { return; }
    var k = ev.kind;
    if (k !== "delta" && k !== "text") { this.skipDelta = false; }               // a new step: the deltas after it belong to a new text
    if (k === "delta" || k === "text") {
      var hi = k === "text" ? this.handed.indexOf(normText(ev.text)) : -1;
      if (hi >= 0) {                                                             // the thread poll already drew this text: no second copy
        this.handed.splice(hi, 1);                                               // used up: a later identical text ("Done.") is a new message
        if (this.cur) { this.cur.remove(); }
        this.cur = null; this.skipDelta = false; return;
      }
      if (k === "delta" && this.skipDelta) { return; }                           // the rest of a text whose bubble was handed over to the thread
      if (k === "text") { this.skipDelta = false; }
      if (!this.cur) {
        this.cur = document.createElement("div");
        this.cur.className = "con-live-bubble";
        live.appendChild(this.cur); this.updateMaster();
      }
      if (k === "delta") { this.cur.textContent += ev.text || ""; }
      else { this.cur.textContent = ev.text || ""; this.cur = null; }
    } else if (k === "think") {
      this.cur = null;
      if (ev.state === "start") {
        this.thinking = true; this.thinkEl = this.line("con-think", "💭 thinking…");
        this.thinkBody = this.expandable(this.thinkEl, "Still thinking…", "con-think-live");
      } else if (ev.state === "end") {
        this.thinking = false;
        var te = this.thinkEl || this.line("con-think", "");
        te.textContent = "💭 thinking" + (typeof ev.dur === "number" ? " · " + (ev.dur < 60 ? Math.round(ev.dur) + " s" : Math.floor(ev.dur / 60) + " min " + Math.round(ev.dur % 60) + " s") : "") + (ev.text ? "" : " (not provided by the model)");
        if (ev.text) {
          if (this.thinkBody) { this.thinkBody.textContent = ev.text; } else { this.expandable(te, ev.text, "con-think-live"); }
        } else {                                       // redacted: nothing to open, so the row must not look clickable
          if (this.thinkBody) { this.thinkBody.remove(); }
          te.classList.remove("has", "open"); te.onclick = null; te.onkeydown = null; te.removeAttribute("role"); te.removeAttribute("tabindex");
        }
        this.thinkBody = null;
        this.thinkEl = null; this.updateMaster();
      }
    } else if (k === "tool") {
      this.cur = null;
      var d = toolDetail(ev.input);
      var row = this.line("con-step", "▸ " + (ev.name || "") + (d ? ": " + d : ""));
      var inp = ev.input || {}, full = typeof inp.command === "string" ? ((inp.description && inp.description !== inp.command ? inp.description + "\n\n" : "") + inp.command)
        : Object.keys(inp).map(function (k2) { return k2 + ": " + (typeof inp[k2] === "string" ? inp[k2] : JSON.stringify(inp[k2])); }).join("\n");
      var sb = this.expandable(row, (full || row.textContent) + "\n\n— running… —");
      sb.dataset.base = full || row.textContent;
      if (ev.id) { this.steps[ev.id] = sb; }
    } else if (k === "toolres") {
      var tb = this.steps[ev.id];
      if (tb) { tb.textContent = tb.dataset.base + "\n\n" + (ev.error ? "— error output —" : "— output —") + "\n" + (ev.text || "(empty)"); }
    } else if (k === "approval") {
      this.cur = null;
      this.line("con-error-text", "⏸ waiting for permission: " + (ev.tool || ""));
    } else if (k === "interrupt") {
      this.cur = null;
      this.line("con-muted", "⏹ stopped");
    } else if (k === "result") {
      this.cur = null;
      if (ev.is_error) { this.line("con-error-text", ev.stop_reason == null ? "turn interrupted" : "turn error"); }
      if (typeof ev.cost === "number") { this.line("con-muted", "$" + ev.cost.toFixed(4)); }
      var clear = function () { if (self.cfg.live) { self.cfg.live.textContent = ""; self.master = null; self.head = null; self.liveOpen = false; self.thinking = false; self.thinkEl = null; self.thinkBody = null; self.steps = {}; self.handed = []; self.skipDelta = false; } };
      setTimeout(function () {
        // the finished turn (thinking rows, steps with results, the answer) is drawn into the thread from the transcript first; only then the live block goes
        var p; try { p = self.cfg.onTurnEnd ? self.cfg.onTurnEnd() : null; } catch (e) { p = null; }
        Promise.resolve(p).then(function () { setTimeout(clear, 400); }, clear);
      }, 1500);
    }
  };

  return {
    init: function (cfg) {
      if (instance) { instance.destroy(); }
      instance = new Inst(cfg);
    },
    setSession: function (id) { if (instance) { instance.setSession(id); } },
    interrupt: function () { return instance && instance.id ? instance.post("interrupt") : Promise.reject(new Error("no session")); },      // /stop in the message field
    handOver: function (texts) { if (instance) { instance.handOver(texts); } },
    isLocked: function () { return !!(instance && instance.status && instance.status.locked); },
    repace: function () { if (instance && instance.id && !document.hidden) { instance.start(); } }      // Data saver switched: the poll periods change
  };
})();
