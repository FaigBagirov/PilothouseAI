/* "Limits" block of the menu: how much of the Claude usage limit each account has used.
   Data: GET /api/claude/bridge/limits (the bridge keeps the latest rate_limit_event of the consoles per account, bridge/limits.py).
   Plain numbers as the API reports them; red text only when the API's own `status` is not "allowed". Times in the browser's local time (the rest of the page does the same).
   Usage: Limits.init({ api: fn(path) -> Promise<json>, box: element, menuBtn: element }). Limits.format(snapshot, nowMs) is pure (used by the tests). */
(function () {
  "use strict";
  var cfg = null, last = null, inflight = false;

  function p2(n) { return (n < 10 ? "0" : "") + n; }
  function when(sec, nowMs) {                                  // today: 15:30; another day: DD.MM hh:mm
    var d = new Date(sec * 1000), n = new Date(nowMs);
    var hm = p2(d.getHours()) + ":" + p2(d.getMinutes());
    return (d.getFullYear() === n.getFullYear() && d.getMonth() === n.getMonth() && d.getDate() === n.getDate()) ? hm : p2(d.getDate()) + "." + p2(d.getMonth() + 1) + " " + hm;
  }
  var LABEL = { five_hour: "5 h", seven_day: "week" };

  /* snapshot -> [{account, active, lines: [{text, bad}], none}] */
  function format(snap, nowMs) {
    var out = [];
    ((snap && snap.accounts) || []).forEach(function (a) {
      var row = { account: a.account, active: !!a.active, lines: [], none: !a.has_data, email: a.email || "", dup_of: (a.dup_of || []).slice() };
      if (row.dup_of.length) { row.dup_note = "same login as «" + row.dup_of[0] + "» — these numbers are " + row.dup_of[0] + "'s"; }
      if (a.has_data) {
        ["five_hour", "seven_day"].forEach(function (k) {
          var w = a.windows && a.windows[k]; if (!w) { return; }
          if (w.expired) { row.lines.push({ text: LABEL[k] + ": reset — 0% (until the next answer updates it)", bad: false }); return; }
          row.lines.push({ text: LABEL[k] + ": " + Math.round(w.utilization * 100) + "%" + (w.resets_at ? " · reset " + when(w.resets_at, nowMs) : ""), bad: !!w.status && w.status !== "allowed" });
        });
        if (a.as_of) { row.lines.push({ text: "as of " + when(a.as_of, nowMs), bad: false, small: true }); }
      }
      out.push(row);
    });
    return out;
  }

  /* the active account in one line: "5 h 41% · week 46%" (reset times are in the full block) */
  function summary(snap, nowMs) {
    var r = format(snap, nowMs).filter(function (x) { return x.active; })[0];
    if (!r) { return { account: "", text: "no data yet", bad: false }; }
    var parts = r.lines.filter(function (l) { return !l.small; });
    return { account: r.account, text: r.none || !parts.length ? "no data yet" : parts.map(function (l) { return l.text.split(" · ")[0].replace(/^(5 h|week): /, "$1 ").replace(/ \(until.*\)$/, ""); }).join(" · "), bad: parts.some(function (l) { return l.bad; }) };
  }
  function paintLine() {
    if (!cfg || !cfg.line) { return; }
    var s = last ? summary(last, Date.now()) : { account: "", text: "loading…", bad: false };
    cfg.line.textContent = "Limits" + (s.account ? " " + s.account : "") + ": " + s.text;
    cfg.line.classList.toggle("mm-lim-bad", s.bad);
    if (cfg.onData) { cfg.onData(); }
  }

  function paint() {
    paintLine();
    if (!cfg || !cfg.box) { return; }
    var box = cfg.box; box.textContent = "";
    var h = document.createElement("div"); h.className = "mm-lim-h"; h.textContent = "Limits"; box.appendChild(h);
    if (!last) { var w = document.createElement("div"); w.className = "mm-lim-l"; w.textContent = "loading…"; box.appendChild(w); return; }
    format(last, Date.now()).forEach(function (r) {
      var a = document.createElement("div"); a.className = "mm-lim-a"; a.textContent = r.account + (r.active ? " (active)" : "") + (r.email ? " · " + r.email : ""); box.appendChild(a);
      if (r.dup_note) { var dn = document.createElement("div"); dn.className = "mm-lim-l mm-lim-bad mm-lim-dup"; dn.textContent = r.dup_note; box.appendChild(dn); }
      if (r.none) { var n = document.createElement("div"); n.className = "mm-lim-l mm-lim-none"; n.textContent = "no data yet"; box.appendChild(n); return; }
      r.lines.forEach(function (l) { var d = document.createElement("div"); d.className = "mm-lim-l" + (l.bad ? " mm-lim-bad" : "") + (l.small ? " mm-lim-small" : ""); d.textContent = l.text; box.appendChild(d); });
    });
  }

  function refresh() {
    if (inflight || !cfg) { return Promise.resolve(); }
    inflight = true;
    return cfg.api("/api/claude/bridge/limits").then(function (j) { last = j; paint(); })
      .catch(function (e) { console.warn("limits failed:", e && e.message); })       // the menu keeps the last numbers; the bridge-down line of the page reports a lost bridge
      .then(function () { inflight = false; });
  }

  window.Limits = {
    format: format,
    summary: function () { return last ? summary(last, Date.now()) : null; },
    init: function (c) {
      cfg = c;
      if (!document.getElementById("limStyle")) {
        var st = document.createElement("style"); st.id = "limStyle";
        st.textContent = ".mm-limits { padding: 6px 10px 8px; border-bottom: 1px solid var(--line2, #3a4150); margin-bottom: 4px; font-size: 12px; line-height: 1.4; }" +
          ".mm-lim-h { font-weight: 600; color: var(--muted, #9aa0aa); margin-bottom: 2px; } .mm-lim-a { font-weight: 600; margin-top: 4px; }" +
          ".mm-lim-l { padding-left: 8px; } .mm-lim-small, .mm-lim-none { color: var(--muted, #9aa0aa); } .mm-lim-bad { color: #ff8a8a; }";
        document.head.appendChild(st);
      }
      paint();
      if (cfg.menuBtn) { cfg.menuBtn.addEventListener("click", function () { refresh(); }); }
      setTimeout(refresh, 2000);
    },
    refresh: refresh
  };
})();
