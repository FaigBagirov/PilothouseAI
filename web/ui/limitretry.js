/* "Retry after the limit": one button in the session list header that sends a message to every session the usage limit stopped.
   The list comes from GET /api/claude/bridge/limit-retry (the bridge reads the journals); the send is POST /api/claude/bridge/limit-retry/send.
   Claude page only. Usage: LimitRetry.init({ api: fn(path, opts) -> Promise<json>, title: fn(local_id) -> string|"", toast: fn(text) (optional), closeMenu: fn() (optional) }).
   Page elements used: #limitRetryBtn (required), #limitAutoBtn and #mmAutoCont (optional). */
(function () {
  "use strict";
  var POLL_MS = 60000;                 // basis: the bridge-side auto-continue polls every 60 s (AUTO_POLL_S); the page polls at the same rate
  var DEFAULT_TEXT = "continue";       // prefilled message; the bridge default text is configurable (BRIDGE_LIMIT_RETRY_TEXT)
  var cfg = null, btn = null, autoBtn = null, menuBtn = null, timer = null, items = [], inflight = false;
  var auto = { enabled: false, known: false, recent: [] }, seenTs = null, autoBusy = false;       // "Auto-continue after the limit" (the bridge keeps the switch; default On unless the bridge env turns it Off)

  function css() {
    if (document.getElementById("lrStyle")) { return; }
    var st = document.createElement("style"); st.id = "lrStyle";
    st.textContent =
      "#limitRetryBtn { border-color: #b8791f; color: #ffd08a; } #limitRetryBtn[hidden] { display: none; }" +
      "#lrBack { position: fixed; inset: 0; z-index: 9000; background: rgba(0,0,0,.55); display: flex; align-items: center; justify-content: center; padding: 8px; }" +
      "#lrDlg { background: var(--bg-panel, #1b1f27); color: var(--text, #e6e8ee); border: 1px solid var(--line2, #3a4150); border-radius: 10px; width: min(640px, 100%); max-height: calc(100vh - 16px); display: flex; flex-direction: column; box-sizing: border-box; }" +
      "#lrDlg h3 { margin: 0; padding: 12px 14px 6px; font-size: 16px; }" +
      "#lrDlg .lr-sub { padding: 0 14px 6px; font-size: 12px; color: var(--muted, #9aa0aa); }" +
      "#lrDlg .lr-list { overflow: auto; padding: 2px 8px; flex: 1 1 auto; min-height: 0; }" +
      ".lr-row { display: flex; gap: 8px; align-items: flex-start; padding: 7px 6px; border-top: 1px solid var(--line, #2a2f3a); }" +
      ".lr-row input { flex: 0 0 auto; width: 20px; height: 20px; margin-top: 2px; }" +
      ".lr-row .lr-body { flex: 1 1 auto; min-width: 0; font-size: 13px; line-height: 1.35; }" +
      ".lr-row .lr-t { font-weight: 600; overflow-wrap: anywhere; } .lr-row .lr-m { color: var(--muted, #9aa0aa); font-size: 12px; overflow-wrap: anywhere; }" +
      ".lr-row .lr-warn { color: #ffb86b; font-size: 12px; } .lr-row .lr-res { font-size: 12px; margin-top: 2px; } .lr-res.ok { color: #8fd7a3; } .lr-res.bad { color: #ff9b97; }" +
      "#lrDlg .lr-msg { padding: 8px 14px 0; font-size: 12px; } #lrDlg textarea { width: 100%; box-sizing: border-box; min-height: 40px; max-height: 120px; resize: vertical; margin-top: 4px; font: inherit; font-size: 14px; }" +
      "#lrDlg .lr-btns { display: flex; gap: 8px; justify-content: flex-end; padding: 10px 14px 12px; }" +
      "#lrDlg .lr-btns button { min-height: 36px; padding: 4px 16px; border-radius: 8px; cursor: pointer; }" +
      "#lrDlg .lr-err { padding: 6px 14px 0; color: #ff9b97; font-size: 12px; }";
    document.head.appendChild(st);
  }

  function el(tag, cls, text) { var e = document.createElement(tag); if (cls) { e.className = cls; } if (text != null) { e.textContent = text; } return e; }

  function fmtTime(sec) {
    if (!sec) { return ""; }
    var d = new Date(sec * 1000), p = function (n) { return (n < 10 ? "0" : "") + n; };
    return p(d.getDate()) + "." + p(d.getMonth() + 1) + " " + p(d.getHours()) + ":" + p(d.getMinutes());
  }

  function autoLabel() { return "Auto-continue after limit: " + (auto.enabled ? "On" : "Off"); }
  function paintAuto() {
    if (autoBtn) {
      autoBtn.hidden = items.length === 0;
      autoBtn.textContent = "Auto-continue: " + (auto.enabled ? "On" : "Off");
      autoBtn.setAttribute("aria-pressed", auto.enabled ? "true" : "false");
    }
    if (menuBtn) { menuBtn.textContent = auto.enabled ? "On" : "Off"; menuBtn.setAttribute("aria-checked", auto.enabled ? "true" : "false"); }      // the switch in Settings -> Sessions
  }

  function toggleAuto() {
    if (autoBusy) { return Promise.resolve(); }                  // a double click must not send two opposite switches
    autoBusy = true;
    var want = !auto.enabled;
    return cfg.api("/api/claude/bridge/limit-retry/auto", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ enabled: want }) })
      .then(function (j) { auto.enabled = j && typeof j.enabled === "boolean" ? j.enabled : want; paintAuto(); if (cfg.toast) { cfg.toast(autoLabel() + (auto.enabled ? " (sessions stopped by the limit continue by themselves after the reset)." : ".")); } })
      .catch(function (e) { if (cfg.toast) { cfg.toast("Could not switch: " + ((e && e.message) || "error")); } })
      .then(function () { autoBusy = false; });
  }

  function paint() {
    paintAuto();
    if (!btn) { return; }
    btn.hidden = items.length === 0;
    btn.textContent = "Retry after limit (" + items.length + ")";
    btn.title = "Send a message to every session stopped by the usage limit";
  }

  function poll() {
    if (inflight || (typeof document !== "undefined" && document.hidden)) { return Promise.resolve(); }
    inflight = true;
    return cfg.api("/api/claude/bridge/limit-retry").then(function (j) {
      items = (j && Array.isArray(j.items)) ? j.items : [];
      if (j && j.auto && typeof j.auto.enabled === "boolean") {
        auto.enabled = j.auto.enabled; auto.known = true;
        var rec = Array.isArray(j.auto.recent) ? j.auto.recent : [];
        if (seenTs === null) { seenTs = rec.reduce(function (m, r) { return Math.max(m, r.ts || 0); }, 0); }      // what happened before this page opened is not toasted
        var fresh = [];
        rec.filter(function (r) { return (r.ts || 0) > seenTs; }).forEach(function (r) {
          seenTs = Math.max(seenTs, r.ts);
          fresh.push((cfg.title && cfg.title(r.local_id)) || r.title || r.local_id);
        });
        if (fresh.length && cfg.toast) { cfg.toast("Continued after limit: " + fresh.slice(0, 5).join(", ") + (fresh.length > 5 ? " (+" + (fresh.length - 5) + ")" : "")); }      // one toast per poll, not a stack
      }
      paint();
    }).catch(function (e) {
      console.warn("limit-retry list failed:", e && e.message);        // background poll: the list keeps its last state; the session list poll shows a lost bridge itself
    }).then(function () { inflight = false; });
  }

  function open() {
    close();
    var rows = items.slice(), nowS = Date.now() / 1000;
    var back = el("div"); back.id = "lrBack";
    var dlg = el("div"); dlg.id = "lrDlg"; dlg.setAttribute("role", "dialog"); dlg.setAttribute("aria-modal", "true"); dlg.setAttribute("aria-label", "Retry after limit");
    dlg.appendChild(el("h3", "", "Retry after limit"));
    dlg.appendChild(el("div", "lr-sub", rows.length + " session(s) stopped by the usage limit. Tick the ones to send the message to."));
    var list = el("div", "lr-list"), boxes = [];
    rows.forEach(function (r) {
      var row = el("label", "lr-row"), cb = document.createElement("input"); cb.type = "checkbox";
      var future = !!(r.resets_at && r.resets_at > nowS);
      cb.checked = !future; boxes.push(cb);
      var body = el("div", "lr-body");
      body.appendChild(el("div", "lr-t", (cfg.title && cfg.title(r.local_id)) || r.title || r.local_id));
      body.appendChild(el("div", "lr-m", "account: " + (r.account || "-") + " · stopped " + fmtTime(r.ts) + (r.resets ? " · resets: " + r.resets : "") + (r.resets_at ? " (" + fmtTime(r.resets_at) + ")" : "")));
      if (future) { body.appendChild(el("div", "lr-warn", "the limit has not reset yet - unticked by default")); }
      row.appendChild(cb); row.appendChild(body); list.appendChild(row); r._row = row; r._body = body;
    });
    dlg.appendChild(list);
    var msg = el("div", "lr-msg", "Message:"), ta = document.createElement("textarea"); ta.value = DEFAULT_TEXT; ta.setAttribute("aria-label", "Message text");
    msg.appendChild(ta); dlg.appendChild(msg);
    var err = el("div", "lr-err"); err.style.display = "none"; dlg.appendChild(err);
    var btns = el("div", "lr-btns"), cancel = el("button", "", "Cancel"), send = el("button", "", "Send");
    cancel.type = send.type = "button"; cancel.id = "lrCancel"; send.id = "lrSend";
    btns.appendChild(cancel); btns.appendChild(send); dlg.appendChild(btns);
    back.appendChild(dlg); document.body.appendChild(back);
    function keydown(ev) { if (ev.key === "Escape") { close(); } }
    document.addEventListener("keydown", keydown); back._kd = keydown;
    back.addEventListener("click", function (ev) { if (ev.target === back) { close(); } });
    cancel.onclick = close;
    function countChecked() { return boxes.filter(function (b) { return b.checked; }).length; }
    function upd() { send.disabled = countChecked() === 0 || !ta.value.trim(); send.textContent = "Send (" + countChecked() + ")"; }
    boxes.forEach(function (b) { b.onchange = upd; }); ta.oninput = upd; upd();
    send.onclick = function () {
      var ids = rows.filter(function (r, i) { return boxes[i].checked; }).map(function (r) { return r.local_id; });
      if (!ids.length) { return; }
      send.disabled = true; cancel.disabled = true; send.textContent = "Sending…"; err.style.display = "none";
      cfg.api("/api/claude/bridge/limit-retry/send", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ ids: ids, text: ta.value.trim() }) }).then(function (j) {
        var by = {}; (j.results || []).forEach(function (x) { by[x.local_id] = x; });
        rows.forEach(function (r, i) {
          boxes[i].disabled = true;
          var x = by[r.local_id]; if (!x) { return; }
          var ok = x.status === "sent", d = el("div", "lr-res " + (ok ? "ok" : "bad"),
            ok ? "sent" : (x.status === "skipped" ? "skipped: " : x.status === "not_sent" ? "not sent: " : "refused: ") + (x.reason || ""));
          r._body.appendChild(d);
        });
        if (j.stopped) { err.textContent = "Batch stopped: " + j.stopped; err.style.display = "block"; }
        ta.disabled = true; cancel.disabled = false; cancel.textContent = "Close"; send.style.display = "none";
        poll();
      }).catch(function (e) {
        console.error("limit-retry send failed:", e);
        err.textContent = "Not sent: " + ((e && e.message) || "network error") + ". The list did not change - you can retry."; err.style.display = "block";
        cancel.disabled = false; upd();
      });
    };
    send.focus();
  }

  function close() {
    var b = document.getElementById("lrBack");
    if (b) { if (b._kd) { document.removeEventListener("keydown", b._kd); } b.remove(); }
  }

  window.LimitRetry = {
    init: function (c) {
      cfg = c; css(); btn = document.getElementById("limitRetryBtn");
      if (!btn) { console.error("limit-retry: button #limitRetryBtn missing"); return; }
      btn.onclick = open;
      autoBtn = document.getElementById("limitAutoBtn"); menuBtn = document.getElementById("mmAutoCont");
      if (autoBtn) { autoBtn.onclick = toggleAuto; }
      if (menuBtn) { menuBtn.onclick = toggleAuto; }
      paint();
      setTimeout(poll, 1500);
      timer = setInterval(poll, POLL_MS);
      document.addEventListener("visibilitychange", function () { if (!document.hidden) { poll(); } });
    },
    refresh: poll,
    toggleAuto: toggleAuto,
    _state: function () { return { n: items.length, timer: !!timer, auto: auto.enabled }; }
  };
})();
