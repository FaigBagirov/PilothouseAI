/* Read-only "Checklist" tab of the Claude page's side panel: the session's todos (TodoWrite) + the plan from a STATUS*.md file
   (bridge/checklist.py finds and parses it). window.ChecklistUI = { render(box, data, opts) }. The page owns loading, the saved opts.state and
   the scroll position. opts = { state: {onlyOpen, lineNo, collapsed, query/cur/sHidden (search, not saved)}, onState() }.
   Only createElement / textContent: item texts use the chat's inline markup (UX.mdInline), never HTML. */
(function () {
  "use strict";
  var css = document.createElement("style");
  css.textContent =
    ".ck-wrap { font-size: 13px; line-height: 1.4; min-width: 0; overflow-wrap: anywhere; }" +
    ".ck-block { border: 1px solid var(--line, #2c2e33); border-radius: 8px; background: var(--bg-card, #222428); padding: 8px; margin-bottom: 10px; min-width: 0; }" +
    ".ck-h { font-weight: 600; margin-bottom: 6px; }" +
    ".ck-muted { color: var(--muted, #8a8f98); font-size: 12px; }" +
    ".ck-err { color: #ff8787; border: 1px solid #ff8787; border-radius: 6px; padding: 6px 8px; margin: 4px 0; }" +
    ".ck-todo { display: flex; gap: 8px; padding: 4px 2px; min-width: 0; }" +
    ".ck-mark { flex: 0 0 auto; width: 20px; text-align: center; }" +
    ".ck-txt { flex: 1 1 auto; min-width: 0; overflow-wrap: anywhere; }" +
    ".ck-todo.ck-completed .ck-txt { text-decoration: line-through; color: var(--muted, #8a8f98); }" +
    ".ck-todo.ck-in_progress .ck-mark { color: #7fb2ff; }" +
    ".ck-sum { margin-top: 6px; }" +
    ".ck-file { display: flex; flex-wrap: wrap; gap: 4px 8px; align-items: baseline; margin-bottom: 6px; }" +
    ".ck-fname { font-weight: 600; }" +
    ".ck-chips { display: flex; flex-wrap: wrap; gap: 6px; margin: 6px 0; align-items: center; }" +
    ".ck-chip { border: 1px solid var(--line, #2c2e33); border-radius: 12px; padding: 2px 8px; font-size: 12px; white-space: nowrap; }" +
    ".ck-chip.ck-zero { opacity: .4; }" +
    ".ck-toggle { cursor: pointer; font-size: 12px; padding: 3px 10px; min-height: 28px; border-radius: 6px; color: var(--text, #e6e6e6); background: var(--bg-field, #26282c); border: 1px solid var(--line2, #3a3d42); }" +
    ".ck-toggle.ck-on { border-color: #7fb2ff; color: #7fb2ff; }" +
    ".ck-sec { margin-top: 8px; }" +
    ".ck-sech { display: flex; gap: 8px; align-items: center; cursor: pointer; font-weight: 600; padding: 6px 4px; min-height: 36px; border-bottom: 1px solid var(--line, #2c2e33); min-width: 0; }" +
    ".ck-sech .ck-st { flex: 1 1 auto; min-width: 0; overflow-wrap: anywhere; }" +
    ".ck-sech .ck-n { flex: 0 0 auto; color: var(--muted, #8a8f98); font-size: 12px; font-weight: 400; }" +
    ".ck-item { display: flex; gap: 8px; padding: 6px 6px; min-height: 36px; border-left: 3px solid var(--line, #2c2e33); margin: 4px 0; min-width: 0; }" +
    ".ck-item.ck-s-done { border-left-color: #5fd08a; } .ck-item.ck-s-waiting { border-left-color: #f3d37a; }" +
    ".ck-item.ck-s-in_work { border-left-color: #7fb2ff; } .ck-item.ck-s-postponed { border-left-color: #a0a4ad; }" +
    ".ck-item.ck-s-todo { border-left-color: #8a8f98; }" +
    ".ck-item.ck-s-blocked { border-left-color: #ff5a5a; }" +
    ".ck-item.ck-s-needs_owner { border-left-color: #ffb020; background: rgba(255,176,32,.14); }" +
    ".ck-item.ck-s-done .ck-txt { color: var(--muted, #8a8f98); }" +
    ".ck-m-done { color: #5fd08a; font-weight: 700; } .ck-m-in_work { color: #7fb2ff; font-weight: 700; } .ck-m-todo { color: #8a8f98; font-weight: 700; }" +
    ".ck-m-needs_owner { color: #1b1b1b; background: #ffb020; border-radius: 50%; width: 18px; height: 18px; line-height: 18px; font-weight: 800; align-self: flex-start; }" +
    ".ck-chip .ck-m-needs_owner { display: inline-block; width: 16px; height: 16px; line-height: 16px; text-align: center; }" +
    ".ck-chip.ck-c-needs_owner:not(.ck-zero) { border-color: #ffb020; } .ck-chip.ck-c-blocked:not(.ck-zero) { border-color: #ff5a5a; }" +
    ".ck-txt code, .ck-st code { font-size: .92em; padding: 0 3px; border-radius: 3px; background: rgba(127,127,127,.22); }" +
    ".ck-txt a, .ck-st a { color: #7fb2ff; }" +
    ".ck-ln { flex: 0 0 auto; align-self: flex-start; min-width: 2.4em; text-align: right; color: var(--muted, #8a8f98); font-size: 11px; line-height: 1.9; font-variant-numeric: tabular-nums; opacity: .85; user-select: none; }" +
    ".ck-sech .ck-ln { align-self: center; font-weight: 400; line-height: inherit; }" +
    ".ck-callout-ln { color: var(--muted, #8a8f98); font-size: 11px; text-align: right; font-variant-numeric: tabular-nums; }" +
    ".ck-callout { margin: 4px 0; font-size: 12.5px; } .ck-callout .md-callout { margin: 2px 0 4px; } .ck-callout .md-p { margin: 0 0 4px; }" +
    ".ck-id { font-weight: 700; margin-right: 6px; font-variant-numeric: tabular-nums; }" +
    ".ck-detail { color: var(--muted, #8a8f98); font-size: 12px; margin-top: 2px; }" +
    ".ck-search { position: relative; margin: 6px 0 2px; }" +
    ".ck-q { width: 100%; box-sizing: border-box; padding: 5px 30px 5px 8px; border-radius: 6px; font-size: 13px; color: var(--text, #e6e6e6); background: var(--bg-field, #26282c); border: 1px solid var(--line2, #3a3d42); }" +
    ".ck-qx { position: absolute; right: 2px; top: 50%; transform: translateY(-50%); width: 28px; height: 28px; padding: 0; border: 0; border-radius: 6px; cursor: pointer; color: var(--muted, #8a8f98); background: transparent; }" +
    ".ck-found { margin: 2px 0 4px; }" +
    ".ck-item.ck-cur { outline: 2px solid var(--hl-ring, #bbaa83); outline-offset: 1px; }" +
    "@media (max-width: 700px) { .ck-toggle { min-height: 40px; } .ck-q { min-height: 40px; font-size: 16px; } .ck-qx { width: 36px; height: 36px; } }";
  document.head.appendChild(css);

  function el(tag, cls, text) { var e = document.createElement(tag); if (cls) { e.className = cls; } if (text != null) { e.textContent = text; } return e; }
  function age(ts) {
    var t = typeof ts === "number" ? ts * 1000 : Date.parse(ts);
    if (isNaN(t)) { return ""; }
    var d = (Date.now() - t) / 1000;
    if (d < 60) { return "just now"; }
    if (d < 3600) { return Math.floor(d / 60) + " min ago"; }
    if (d < 86400) { return Math.floor(d / 3600) + " h ago"; }
    return Math.floor(d / 86400) + " d ago";
  }
  var MARKS = { done: "✓", waiting: "🟡", in_work: "◐", postponed: "⏸", todo: "○", blocked: "⛔", needs_owner: "!", other: "·" };
  var LABELS = { done: "done", waiting: "waiting for deploy", in_work: "in progress", postponed: "postponed", todo: "not started", blocked: "blocked", needs_owner: "needs the owner", other: "other" };

  function markEl(state) {
    var m = el("span", "ck-mark ck-m-" + state, MARKS[state] || MARKS.other);
    m.title = LABELS[state] || LABELS.other;
    return m;
  }

  // ---- word search over the plan. One <input> lives across re-renders (focus, caret and text survive a refresh).
  var QI = { inp: null, x: null, timer: 0, cur: null };
  function norm(s) { return String(s == null ? "" : s).toLowerCase(); }
  function parseQuery(q) {
    var out = [], parts = norm(q).split(/\s+/), i, t;
    for (i = 0; i < parts.length; i++) {
      t = parts[i].replace(/^(no\.|#)(?=\d)/, "");                     // "#57", "no.57" -> "57"
      if (!t || /^(no\.?|#)$/.test(t)) { continue; }
      out.push(t);
    }
    return out;
  }
  var plainCache = {};
  function plain(text) {                                               // what the inline markup renders to (search runs on the visible text)
    text = String(text == null ? "" : text);
    if (!window.UX || !UX.mdInline) { return text; }
    if (plainCache[text] != null) { return plainCache[text]; }
    var d = document.createElement("span"); UX.mdInline(d, text);
    if (Object.keys(plainCache).length > 3000) { plainCache = {}; }
    return (plainCache[text] = d.textContent);
  }
  function itemMatches(it, toks) {
    var idn = norm(it.id).replace(/\.$/, ""), hay = norm(plain(it.text) + " " + plain(it.detail)), i, t;
    for (i = 0; i < toks.length; i++) {
      t = toks[i];
      if (idn === t || hay.indexOf(t) >= 0) { continue; }
      if (!/^\d+$/.test(t) && idn.indexOf(t) >= 0) { continue; }
      return false;
    }
    return true;
  }
  function hlDom(root, toks) {                                         // wrap the typed words of the visible text in <mark class="ck-hit">
    var nodes = [], full = "", w = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, null), n, k, i, at;
    while ((n = w.nextNode())) { nodes.push({ node: n, start: full.length }); full += n.nodeValue; }
    var low = norm(full), ranges = [];
    if (low.length !== full.length) { return; }
    for (k = 0; k < toks.length; k++) { at = 0; while ((i = low.indexOf(toks[k], at)) >= 0) { ranges.push([i, i + toks[k].length]); at = i + toks[k].length; } }
    if (!ranges.length) { return; }
    ranges.sort(function (a, b) { return a[0] - b[0]; });
    var merged = [ranges[0].slice()], r;
    for (k = 1; k < ranges.length; k++) {
      r = ranges[k];
      if (r[0] <= merged[merged.length - 1][1]) { merged[merged.length - 1][1] = Math.max(merged[merged.length - 1][1], r[1]); } else { merged.push(r.slice()); }
    }
    nodes.forEach(function (e) {
      var s0 = e.start, s1 = e.start + e.node.nodeValue.length, cuts = [];
      merged.forEach(function (m) { var a = Math.max(m[0], s0), b = Math.min(m[1], s1); if (a < b) { cuts.push([a - s0, b - s0]); } });
      if (!cuts.length) { return; }
      var text = e.node.nodeValue, frag = document.createDocumentFragment(), pos = 0;
      cuts.forEach(function (c) {
        if (c[0] > pos) { frag.appendChild(document.createTextNode(text.slice(pos, c[0]))); }
        var m = document.createElement("mark"); m.className = "ck-hit"; m.textContent = text.slice(c[0], c[1]); frag.appendChild(m);
        pos = c[1];
      });
      if (pos < text.length) { frag.appendChild(document.createTextNode(text.slice(pos))); }
      e.node.parentNode.replaceChild(frag, e.node);
    });
  }
  function rich(parent, text, toks) {
    text = String(text == null ? "" : text);
    if (window.UX && UX.mdInline) { UX.mdInline(parent, text); } else { parent.appendChild(document.createTextNode(text)); }
    if (toks && toks.length) { hlDom(parent, toks); }
  }
  function hlText(parent, text, toks) { parent.appendChild(document.createTextNode(String(text == null ? "" : text))); if (toks && toks.length) { hlDom(parent, toks); } }
  function applyQuery() {
    var c = QI.cur; if (!c) { return; }
    QI.timer = 0;
    if (!QI.inp.isConnected) { return; }
    if (c.st.query === QI.inp.value) { return; }
    c.st.query = QI.inp.value; c.st.cur = -1; c.st.sHidden = {};
    c.changed();
  }
  function ensureSearchInput() {
    if (QI.inp) { return; }
    var inp = el("input", "ck-q");
    inp.type = "text"; inp.placeholder = "Search the plan (words, #number, line 14)"; inp.setAttribute("aria-label", "Search the plan");
    inp.autocomplete = "off"; inp.spellcheck = false; inp.setAttribute("enterkeyhint", "search");
    var x = el("button", "ck-qx", "✕"); x.type = "button"; x.title = "Clear the search"; x.setAttribute("aria-label", "Clear the search");
    inp.addEventListener("input", function () {
      x.style.display = inp.value ? "" : "none";
      if (QI.timer) { clearTimeout(QI.timer); }
      QI.timer = setTimeout(applyQuery, 150);
    });
    inp.addEventListener("keydown", function (ev) {
      var c = QI.cur, dir = 0;
      if (ev.key === "Escape" && inp.value) { ev.preventDefault(); x.onclick(); return; }
      if (ev.key === "Enter") { dir = ev.shiftKey ? -1 : 1; } else if (ev.key === "ArrowDown") { dir = 1; } else if (ev.key === "ArrowUp") { dir = -1; }
      if (!dir || !c) { return; }
      ev.preventDefault();
      if (QI.timer) { clearTimeout(QI.timer); applyQuery(); }
      var wrap = inp.closest(".ck-wrap"), rows = wrap ? wrap.querySelectorAll(".ck-item") : [], n = rows.length, cur = c.st.cur == null ? -1 : c.st.cur;
      if (!n) { return; }
      cur = cur < 0 ? (dir > 0 ? 0 : n - 1) : (cur + dir + n) % n;
      c.st.cur = cur;
      Array.prototype.forEach.call(rows, function (r, i) { r.classList.toggle("ck-cur", i === cur); });
      rows[cur].scrollIntoView({ block: "center" });
    });
    x.onclick = function () {
      if (QI.timer) { clearTimeout(QI.timer); QI.timer = 0; }
      inp.value = ""; x.style.display = "none"; applyQuery(); inp.focus();
    };
    QI.inp = inp; QI.x = x;
  }

  function todosBlock(data) {
    var b = el("div", "ck-block");
    b.appendChild(el("div", "ck-h", "Current tasks of the session"));
    var todos = data.todos || [];
    if (data.todos_error) { b.appendChild(el("div", "ck-err", data.todos_error)); }
    if (!todos.length) {
      if (!data.todos_error) { b.appendChild(el("div", "ck-muted", "The session has not written a todo list yet.")); }
      return b;
    }
    var done = 0, i;
    for (i = 0; i < todos.length; i++) {
      var t = todos[i], st = t.status || "pending";
      if (st === "completed") { done++; }
      var row = el("div", "ck-todo ck-" + st);
      row.appendChild(el("span", "ck-mark", st === "completed" ? "✓" : st === "in_progress" ? "▶" : "○"));
      row.appendChild(el("span", "ck-txt", st === "in_progress" && t.activeForm ? t.activeForm : (t.content || "")));
      b.appendChild(row);
    }
    b.appendChild(el("div", "ck-muted ck-sum", done + " of " + todos.length + " done"));
    return b;
  }

  // "line 14" / "L14" (the WHOLE query): jump to the item on that source line (or the nearest one above it); not a word search.
  function lineQuery(q) { var m = /^\s*(?:l|line)\s*(\d+)\s*$/i.exec(String(q || "")); return m ? parseInt(m[1], 10) : 0; }
  function jumpTarget(secs, n, onlyOpen) {
    var best = null, i, j, it;
    for (i = 0; i < secs.length; i++) {
      for (j = 0; j < (secs[i].items || []).length; j++) {
        it = secs[i].items[j];
        if (onlyOpen && it.state === "done") { continue; }
        if (it.line && it.line <= n && (!best || it.line >= best.line)) { best = it; }
      }
    }
    return best;
  }
  function lnEl(n, cls) { var e = el("span", cls || "ck-ln", String(n)); e.title = "line " + n + " of the file"; return e; }

  function planBlock(data, opts) {
    var st = opts.state || (opts.state = {});
    if (!st.collapsed) { st.collapsed = {}; }
    var changed = function () { if (opts.onState) { opts.onState(); } };
    var b = el("div", "ck-block");
    b.appendChild(el("div", "ck-h", "Plan from the file"));
    var f = data.file;
    if (f) {
      var fl = el("div", "ck-file");
      var nm = el("span", "ck-fname", f.name || ""); nm.title = f.path || "";
      fl.appendChild(nm);
      fl.appendChild(el("span", "ck-muted", "updated " + age(f.mtime)));
      b.appendChild(fl);
      if (f.path) {                                                    // the full path (the plan may live in a parent folder); a viewer link when inside an [fs] root
        var fp = el("div", "ck-muted ck-fpath"); fp.style.wordBreak = "break-all";
        fp.appendChild(window.UX && UX.fsPathEl ? UX.fsPathEl(f.path, f.path) : document.createTextNode(f.path));
        b.appendChild(fp);
      }
    }
    if (data.file_error) { b.appendChild(el("div", "ck-err", data.file_error)); }
    else if (!f) { b.appendChild(el("div", "ck-muted", "No STATUS*.md in the session folder or its .claude folder (parent folders are searched only inside the [fs] roots).")); }

    if (f && !data.file_error) {
      var counts = data.counts || {}, chips = el("div", "ck-chips");
      var keys = ["done", "in_work", "todo", "blocked", "needs_owner", "waiting", "postponed"];
      if (counts.other > 0) { keys.push("other"); }
      var k;
      for (k = 0; k < keys.length; k++) {
        var n = counts[keys[k]] || 0;
        if (!n && (keys[k] === "waiting" || keys[k] === "postponed")) { continue; }
        var chip = el("span", "ck-chip ck-c-" + keys[k] + (n ? "" : " ck-zero"));
        chip.appendChild(markEl(keys[k]));
        chip.appendChild(document.createTextNode(" " + n));
        chip.title = LABELS[keys[k]];
        chips.appendChild(chip);
      }
      var tg = el("button", "ck-toggle" + (st.onlyOpen ? " ck-on" : ""), (st.onlyOpen ? "☑" : "☐") + " Open only");
      tg.type = "button"; tg.setAttribute("aria-pressed", st.onlyOpen ? "true" : "false");
      tg.onclick = function () { st.onlyOpen = !st.onlyOpen; changed(); };
      chips.appendChild(tg);
      var tl = el("button", "ck-toggle ck-lnbtn" + (st.lineNo ? " ck-on" : ""), (st.lineNo ? "☑" : "☐") + " Line no.");
      tl.type = "button"; tl.title = "Show the file line of every item";
      tl.setAttribute("aria-pressed", st.lineNo ? "true" : "false");
      tl.onclick = function () { st.lineNo = !st.lineNo; changed(); };
      chips.appendChild(tl);
      b.appendChild(chips);

      ensureSearchInput();
      QI.cur = { st: st, changed: changed };
      if (QI.inp.value !== (st.query || "") && !QI.timer) { QI.inp.value = st.query || ""; }
      QI.x.style.display = QI.inp.value ? "" : "none";
      var sw = el("div", "ck-search"); sw.appendChild(QI.inp); sw.appendChild(QI.x); b.appendChild(sw);
      var jumpN = lineQuery(st.query), jumpIt = jumpN ? jumpTarget(data.sections || [], jumpN, st.onlyOpen) : null, jumpRow = null;
      var toks = jumpN ? [] : parseQuery(st.query || ""), searching = toks.length > 0, found = 0;
      var foundEl = el("div", "ck-muted ck-found"); foundEl.style.display = "none"; b.appendChild(foundEl);
      if (!st.sHidden) { st.sHidden = {}; }

      var secs = data.sections || [], i, j;
      for (i = 0; i < secs.length; i++) {
        (function (sec) {
          var items = sec.items || [], total = items.length, done = 0, shown = [], x;
          for (x = 0; x < items.length; x++) {
            if (items[x].state === "done") { done++; }
            if (!(st.onlyOpen && items[x].state === "done") && (!searching || itemMatches(items[x], toks))) { shown.push(items[x]); }
          }
          if ((st.onlyOpen || searching) && !shown.length) { return; }
          found += searching ? shown.length : 0;
          var s = el("div", "ck-sec");
          var collapsed = searching ? !!st.sHidden[sec.title] : !!st.collapsed[sec.title] && !(jumpIt && items.indexOf(jumpIt) >= 0);
          var h = el("div", "ck-sech");
          h.setAttribute("role", "button"); h.tabIndex = 0;
          h.setAttribute("aria-expanded", collapsed ? "false" : "true");
          h.appendChild(el("span", "ck-mark", collapsed ? "▸" : "▾"));
          if (st.lineNo && sec.line) { h.appendChild(lnEl(sec.line)); }
          var stt = el("span", "ck-st"); rich(stt, sec.title || "", null); h.appendChild(stt);
          h.appendChild(el("span", "ck-n", searching ? shown.length + " found" : done + "/" + total));
          var toggle = function () {
            if (searching) { if (st.sHidden[sec.title]) { delete st.sHidden[sec.title]; } else { st.sHidden[sec.title] = true; } changed(); return; }
            if (st.collapsed[sec.title]) { delete st.collapsed[sec.title]; } else { st.collapsed[sec.title] = true; }
            changed();
          };
          h.onclick = function (ev) { if (ev && ev.target && ev.target.closest && ev.target.closest("a")) { return; } toggle(); };
          h.onkeydown = function (ev) {
            if (ev.target !== h) { return; }
            if (ev.key === "Enter" || ev.key === " " || ev.key === "Spacebar") { ev.preventDefault(); toggle(); }
          };
          s.appendChild(h);
          if (!collapsed) {
            if (!searching && window.UX && UX.renderMarkdown) {            // callouts ("> [!WARNING] ...") of the section: the chat's coloured box
              (sec.callouts || []).forEach(function (co) {
                var cw = el("div", "ck-callout");
                if (st.lineNo && co.line) { var cl = el("div", "ck-callout-ln", "line " + co.line); cw.appendChild(cl); }
                UX.renderMarkdown(cw, co.md || ""); s.appendChild(cw);
              });
            }
            for (j = 0; j < shown.length; j++) {
              var it = shown[j], istate = it.state || "other";
              var row = el("div", "ck-item ck-s-" + istate);
              if (st.lineNo && it.line) { row.appendChild(lnEl(it.line)); }
              row.appendChild(markEl(istate));
              if (it === jumpIt) { jumpRow = row; }
              row.setAttribute("data-state", istate);
              var main = el("div", "ck-txt"), line = el("div");
              if (it.id) { var idel = el("span", "ck-id"); hlText(idel, /^\d+$/.test(it.id) ? it.id + "." : it.id, toks); line.appendChild(idel); }
              var tx = el("span"); rich(tx, it.text || "", toks); line.appendChild(tx);
              main.appendChild(line);
              if (it.detail) { var dt = el("div", "ck-detail"); rich(dt, it.detail, toks); main.appendChild(dt); }
              row.appendChild(main);
              s.appendChild(row);
            }
          }
          b.appendChild(s);
        })(secs[i]);
      }
      if (jumpN) { foundEl.style.display = ""; foundEl.textContent = jumpIt ? "Line " + jumpN + ": item " + (jumpIt.id ? jumpIt.id + " (line " + jumpIt.line + ")" : "on line " + jumpIt.line) : "No item on line " + jumpN + " or above"; }
      if (searching) { foundEl.style.display = ""; foundEl.textContent = found ? "Found: " + found : "Nothing found"; }
      var rowsNow = b.querySelectorAll(".ck-item");
      if (jumpRow) {
        st.cur = Array.prototype.indexOf.call(rowsNow, jumpRow); jumpRow.classList.add("ck-cur");
        if (st.jumped !== st.query) { st.jumped = st.query; jumpRow.scrollIntoView({ block: "center" }); }
      } else if (st.cur != null && st.cur >= 0 && st.cur < rowsNow.length && !jumpN) { rowsNow[st.cur].classList.add("ck-cur"); } else { st.cur = -1; }
    }
    return b;
  }

  function render(box, data, opts) {
    var hadFocus = QI.inp && document.activeElement === QI.inp, s0 = hadFocus ? QI.inp.selectionStart : 0, s1 = hadFocus ? QI.inp.selectionEnd : 0;
    box.textContent = "";
    data = data || {};
    opts = opts || {};
    var w = el("div", "ck-wrap");
    try {
      w.appendChild(todosBlock(data));
      w.appendChild(planBlock(data, opts));
    } catch (e) {
      w.appendChild(el("div", "ck-err", "Could not draw the checklist: " + e));
    }
    box.appendChild(w);
    if (hadFocus && QI.inp.parentNode) { QI.inp.focus(); try { QI.inp.setSelectionRange(s0, s1); } catch (e) { /* caret not restored */ } }
  }

  window.ChecklistUI = { render: render };
})();
