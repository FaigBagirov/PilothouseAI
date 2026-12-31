/* Search field of the session / chat list, shared by the Claude page (/claude/live) and the free-models chat (/).
   window.SearchUI:
     attach({input, page, labels})  -> { opts(), sync(), clear(), focus() }
        puts a clear "x" inside the field (shown only when there is text; Esc in the field clears too) and, under it, three check boxes:
        titles / texts / only-in-this-session. The state of each box is saved at once (localStorage "search_opts_<page>") and restored on load.
        Defaults: titles ON, texts ON, this-session OFF. Both titles and texts off (and this-session off) shows a hint.
        Changes of a box call cfg.onChange(opts); typing / clearing is the field's own "input" event (the page's handler already listens to it).
     findBar({before, box, msgSel, ...}) -> { update(q, active), next(), prev(), clear() }
        the "Only in this session" mode: hits in the open conversation, counter "n / total", up / down buttons (up = older, down = newer).
   Only createElement / textContent: nothing from messages is ever put into HTML. */
(function () {
  "use strict";
  var UXG = function (k) { try { return localStorage.getItem(k); } catch (e) { return null; } };
  var UXS = function (k, v) { try { localStorage.setItem(k, v); } catch (e) { /* ignore */ } };
  var css = document.createElement("style");
  css.textContent =
    ".pm-user { position: absolute; left: -9999px; top: auto; width: 1px; height: 1px; opacity: 0; padding: 0; border: 0; pointer-events: none; }" +      /* the user-name companion of a password field: the browser pairs the password with THIS input, not with the search box */
    ".sx-wrap > input[type=search] { -webkit-appearance: none; appearance: none; }" +
    ".sx-wrap > input[type=search]::-webkit-search-cancel-button, .sx-wrap > input[type=search]::-webkit-search-decoration { -webkit-appearance: none; display: none; }" +
    ".sx-wrap { position: relative; display: block; }" +
    ".sx-wrap > input { width: 100%; box-sizing: border-box; padding-right: 62px; }" +
    ".sx-clear { position: absolute; right: 33px; top: 50%; transform: translateY(-50%); width: 26px; height: 26px; min-width: 0; padding: 0; margin: 0; border: 0; border-radius: 50%; background: transparent; color: var(--muted, #9a9a9a); font-size: 17px; line-height: 1; cursor: pointer; display: none; align-items: center; justify-content: center; }" +
    ".sx-clear:hover, .sx-clear:focus-visible { background: rgba(255,255,255,.12); color: var(--text, #e6e6e6); }" +
    ".sx-wrap.has .sx-clear { display: flex; }" +
    ".sx-fn { position: absolute; right: 3px; top: 50%; transform: translateY(-50%); width: 28px; height: 26px; min-width: 0; padding: 0; margin: 0; border: 0; border-radius: 6px; background: transparent; color: var(--muted, #9a9a9a); cursor: pointer; display: flex; align-items: center; justify-content: center; }" +
    ".sx-fn:hover, .sx-fn:focus-visible, .sx-fn[aria-expanded=true] { background: rgba(255,255,255,.12); color: var(--text, #e6e6e6); }" +
    ".sx-fn .dot { position: absolute; top: 2px; right: 3px; width: 8px; height: 8px; border-radius: 50%; background: #4c8dff; display: none; }" +
    ".sx-fn.changed .dot { display: block; } .sx-fn.warn .dot { display: block; background: #e0b76a; }" +
    ".sx-pop { display: none; position: absolute; left: 0; right: 0; top: 100%; margin-top: 4px; z-index: 40; background: var(--bg-side, #1a1d24); border: 1px solid var(--line2, #3a4150); border-radius: 8px; padding: 6px 8px; box-shadow: 0 6px 18px rgba(0,0,0,.45); flex-direction: column; }" +
    ".sx-pop.open { display: flex; }" +
    ".sx-opts { display: flex; flex-wrap: wrap; gap: 0 12px; font-size: 12px; color: var(--muted, #9aa); padding: 0 2px; }" +
    ".sx-opts label { display: inline-flex; align-items: center; gap: 5px; cursor: pointer; min-height: 22px; white-space: nowrap; margin: 0; }" +
    ".sx-opts input[type=checkbox] { width: 14px; height: 14px; min-width: 0; padding: 0; margin: 0; accent-color: #4c8dff; background: transparent; }" +
    ".sx-opts.thread .sx-t, .sx-opts.thread .sx-x { opacity: .5; }" +
    ".sx-hint { flex-basis: 100%; color: #e0b76a; white-space: normal; line-height: 1.3; padding: 2px 0; }" +
    "@media (pointer: coarse) { .sx-clear { width: 36px; height: 36px; right: 38px; font-size: 20px; } .sx-fn { width: 36px; height: 36px; right: 1px; } .sx-wrap > input { padding-right: 78px; } .sx-opts label { min-height: 32px; } .sx-opts input[type=checkbox] { width: 20px; height: 20px; } .sx-opts { gap: 0 14px; font-size: 13px; } }" +
    ".panel.narrow .sx-wrap, .panel.narrow .sx-opts { display: none; }" +
    "#sidebar.narrow .sx-opts, #sidebar.narrow .sx-clear, #sidebar.narrow .sx-fn, #sidebar.narrow .sx-pop { display: none !important; }" +
    ".sx-find { display: none; align-items: center; gap: 6px; padding: 4px 10px; border-bottom: 1px solid var(--line, #2c2e33); background: var(--bg-bar, #1a1b1e); font-size: 13px; color: var(--text, #e6e6e6); flex: 0 0 auto; min-width: 0; }" +
    ".sx-find.show { display: flex; }" +
    ".sx-find .sx-fq { flex: 1 1 auto; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--muted, #9a9a9a); }" +
    ".sx-find .sx-cnt { flex: 0 0 auto; font-variant-numeric: tabular-nums; }" +
    ".sx-find .sx-cnt.none { color: #e0b76a; }" +
    ".sx-find button { flex: 0 0 auto; min-width: 32px; min-height: 30px; padding: 2px 8px; cursor: pointer; }" +
    ".sx-find button:disabled { opacity: .4; cursor: default; }" +
    "@media (pointer: coarse) { .sx-find button { min-width: 42px; min-height: 40px; } }" +
    "mark.sx { background: var(--hl-mark-bg, #f2cc60); color: var(--hl-mark-fg, #1e1f22); border-radius: 2px; padding: 0 1px; }" +
    ".sx-cur { outline: 2px solid var(--hl-ring, #d29922); outline-offset: 2px; background-image: linear-gradient(var(--hl-fill, rgba(187,128,9,.15)), var(--hl-fill, rgba(187,128,9,.15))); }" +
    ".sx-flash { animation: sxflash 2.5s ease-out; } @keyframes sxflash { 0%, 60% { box-shadow: 0 0 0 6px var(--hl-fill, rgba(187,128,9,.15)); } 100% { box-shadow: 0 0 0 0 transparent; } }";
  document.head.appendChild(css);

  var SearchUI = window.SearchUI = {};
  var DEFAULTS = { titles: true, texts: true, thread: false };

  function loadOpts(key) {
    var o = { titles: DEFAULTS.titles, texts: DEFAULTS.texts, thread: DEFAULTS.thread };
    try {
      var j = JSON.parse(UXG(key) || "null");
      if (j && typeof j === "object") { ["titles", "texts", "thread"].forEach(function (k) { if (typeof j[k] === "boolean") { o[k] = j[k]; } }); }
    } catch (e) { /* ignore */ }
    return o;
  }

  SearchUI.attach = function (cfg) {
    var input = cfg.input, key = "search_opts_" + cfg.page, opts = loadOpts(key), labels = cfg.labels || {};
    var wrap = document.createElement("div"); wrap.className = "sx-wrap";
    input.parentNode.insertBefore(wrap, input); wrap.appendChild(input);
    var clr = document.createElement("button"); clr.type = "button"; clr.className = "sx-clear"; clr.textContent = "×";
    clr.title = "Clear (Esc)"; clr.setAttribute("aria-label", "Clear the search");
    wrap.appendChild(clr);
    var row = document.createElement("div"); row.className = "sx-opts"; row.setAttribute("role", "group"); row.setAttribute("aria-label", "Search options");
    var fn = document.createElement("button"); fn.type = "button"; fn.className = "sx-fn"; fn.setAttribute("aria-haspopup", "dialog"); fn.setAttribute("aria-expanded", "false");
    fn.title = "Search options"; fn.setAttribute("aria-label", "Search options");
    fn.innerHTML = '<svg viewBox="0 0 16 16" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M2 3h12L9.5 8.5V13l-3-1.5V8.5z"/></svg><span class="dot"></span>';
    wrap.appendChild(fn);
    var pop = document.createElement("div"); pop.className = "sx-pop"; pop.setAttribute("role", "group"); pop.setAttribute("aria-label", "Search options"); wrap.appendChild(pop); pop.appendChild(row);        // the three boxes live in a small drop-down, not under the field
    function popOpen(v) { pop.classList.toggle("open", v); fn.setAttribute("aria-expanded", v ? "true" : "false"); }
    fn.onclick = function (e) { e.stopPropagation(); popOpen(!pop.classList.contains("open")); };
    fn.onmousedown = function (e) { e.preventDefault(); };
    document.addEventListener("click", function (e) { if (pop.classList.contains("open") && !wrap.contains(e.target)) { popOpen(false); } });
    document.addEventListener("keydown", function (e) { if (e.key === "Escape" && pop.classList.contains("open")) { popOpen(false); } }, true);
    var boxes = {};
    [["titles", labels.titles || "Search in titles", "sx-t", "Match the query in the titles"],
     ["texts", labels.texts || "Search in session texts", "sx-x", labels.textsTitle || "Search in the message texts of all sessions"],
     ["thread", labels.thread || "Only in this session", "sx-s", labels.threadTitle || "Search only inside the open session: ↑ / ↓ jump between the hits"]].forEach(function (d) {
      var lb = document.createElement("label"); lb.className = d[2]; lb.title = d[3];
      var cb = document.createElement("input"); cb.type = "checkbox"; cb.id = "sx-" + cfg.page + "-" + d[0]; cb.checked = !!opts[d[0]];
      cb.onchange = function () {
        opts[d[0]] = cb.checked; UXS(key, JSON.stringify(opts));        // saved at once, on every click
        paint(); if (cfg.onChange) { cfg.onChange(copy(), d[0]); }
      };
      lb.appendChild(cb); lb.appendChild(document.createTextNode(d[1])); row.appendChild(lb); boxes[d[0]] = cb;
    });
    var hint = document.createElement("div"); hint.className = "sx-hint"; hint.setAttribute("role", "status");
    hint.textContent = labels.hint || "Nothing to search in: tick “titles” or “texts”.";
    row.appendChild(hint);
    function copy() { return { titles: opts.titles, texts: opts.texts, thread: opts.thread }; }
    function paint() {
      Object.keys(boxes).forEach(function (k) { boxes[k].checked = !!opts[k]; });
      row.classList.toggle("thread", !!opts.thread);
      var none = !opts.titles && !opts.texts && !opts.thread;
      hint.style.display = none ? "" : "none";
      var changed = opts.titles !== DEFAULTS.titles || opts.texts !== DEFAULTS.texts || opts.thread !== DEFAULTS.thread;      // marker on the button when something is not at its default
      fn.classList.toggle("changed", changed && !none); fn.classList.toggle("warn", none);
      fn.title = none ? "Search options: nothing to search in" : changed ? "Search options (changed from the default)" : "Search options";
    }
    function sync() { wrap.classList.toggle("has", input.value.length > 0); }
    function clear() {
      if (!input.value) { input.focus(); return; }
      input.value = ""; sync();
      input.dispatchEvent(new Event("input", { bubbles: true }));
      input.focus();
    }
    clr.onclick = clear;
    clr.onmousedown = function (e) { e.preventDefault(); };        // the field keeps the focus
    input.addEventListener("input", sync);
    input.addEventListener("keydown", function (e) {
      if (e.key === "Escape" && input.value) { e.preventDefault(); e.stopPropagation(); clear(); }
    });
    paint(); sync();
    return { opts: copy, sync: sync, clear: clear, focus: function () { input.focus(); }, paint: paint };
  };

  // ---- "Only in this session": hits in the open conversation ----
  function plainText(n) { return (n.textContent || "").toLowerCase(); }
  function unmark(root) {
    Array.prototype.forEach.call(root.querySelectorAll("mark.sx"), function (m) {
      var p = m.parentNode; if (!p) { return; }
      p.replaceChild(document.createTextNode(m.textContent), m); p.normalize();
    });
    Array.prototype.forEach.call(root.querySelectorAll(".sx-cur"), function (n) { n.classList.remove("sx-cur"); });
  }
  function markIn(node, q) {
    var low = q.toLowerCase(), walker = document.createTreeWalker(node, NodeFilter.SHOW_TEXT, null), todo = [];
    while (walker.nextNode()) {
      var t = walker.currentNode;
      if (t.nodeValue.toLowerCase().indexOf(low) >= 0 && !(t.parentNode && t.parentNode.closest && t.parentNode.closest("button, textarea, script, style, mark.sx"))) { todo.push(t); }
    }
    todo.forEach(function (t) {
      var text = t.nodeValue, lt = text.toLowerCase(), frag = document.createDocumentFragment(), at = 0, i;
      while ((i = lt.indexOf(low, at)) >= 0) {
        if (i > at) { frag.appendChild(document.createTextNode(text.slice(at, i))); }
        var mk = document.createElement("mark"); mk.className = "sx"; mk.textContent = text.slice(i, i + q.length); frag.appendChild(mk); at = i + q.length;
      }
      if (at < text.length) { frag.appendChild(document.createTextNode(text.slice(at))); }
      t.parentNode.replaceChild(frag, t);
    });
  }

  /* cfg: before  - element the bar is inserted in front of
          box    - the container of the conversation (messages are found inside it)
          msgSel - selector of one message node
          idOf   - node -> stable id (Claude page: the uuid in data-id) or null
          nodeOf - id -> node in the DOM or null
          remote - optional (q) -> Promise of {ids:[...]} | null: hits in the WHOLE conversation (the page loads only its tail)
          reveal - optional (id) -> Promise of node | null: makes the page load older messages until that one is there
          jumping - optional (): called before every scroll (the page stops following new messages)
          done   - optional (): after a jump with the keyboard (a phone closes the list)
          partial - optional (): true when the page holds only a part of the conversation */
  SearchUI.findBar = function (cfg) {
    var bar = document.createElement("div"); bar.className = "sx-find"; bar.setAttribute("role", "region"); bar.setAttribute("aria-label", "Search in this session");
    var fq = document.createElement("span"); fq.className = "sx-fq";
    var cnt = document.createElement("span"); cnt.className = "sx-cnt"; cnt.setAttribute("aria-live", "polite");
    function mkBtn(txt, title) { var b = document.createElement("button"); b.type = "button"; b.textContent = txt; b.title = title; b.setAttribute("aria-label", title); return b; }
    var up = mkBtn("↑", "Previous match (older)"), down = mkBtn("↓", "Next match (newer)"), x = mkBtn("✕", "Close the search in this session");
    bar.appendChild(fq); bar.appendChild(cnt); bar.appendChild(up); bar.appendChild(down); bar.appendChild(x);
    cfg.before.parentNode.insertBefore(bar, cfg.before);
    var hits = [], idx = -1, query = "", seq = 0, jseq = 0, remoteOk = false, onClose = null;

    function paintCount() {
      cnt.classList.toggle("none", !hits.length);
      if (!query) { cnt.textContent = ""; return; }
      cnt.textContent = hits.length ? (idx + 1) + " / " + hits.length : (cfg.partial && cfg.partial() && !remoteOk ? "0 (loaded part only)" : "0");
      up.disabled = down.disabled = hits.length === 0;
    }
    function clearMarks() { unmark(cfg.box); }
    function show(node, id) {
      clearMarks();
      if (!node) { return; }
      node.classList.add("sx-cur"); markIn(node, query);
      node.classList.remove("sx-flash"); void node.offsetWidth; node.classList.add("sx-flash");        // a short glow so the eye finds the message
      clearTimeout(node._sxT); node._sxT = setTimeout(function () { node.classList.remove("sx-flash"); }, 2600);
      if (cfg.jumping) { cfg.jumping(); }
      node.scrollIntoView({ block: "center" });
    }
    function go(i) {
      if (!hits.length) { paintCount(); return; }
      idx = (i + hits.length) % hits.length; paintCount();
      var h = hits[idx], my = ++jseq;
      var node = h.node && cfg.box.contains(h.node) ? h.node : (h.id ? cfg.nodeOf(h.id) : null);
      if (node) { show(node, h.id); return; }
      if (cfg.reveal && h.id) {
        cnt.textContent = (idx + 1) + " / " + hits.length + " …";
        cfg.reveal(h.id).then(function (n) { if (my === jseq && n) { paintCount(); show(n, h.id); } else if (my === jseq) { paintCount(); } });
      }
    }
    function localHits(q) {
      var low = q.toLowerCase(), out = [];
      Array.prototype.forEach.call(cfg.box.querySelectorAll(cfg.msgSel), function (n) {
        if (plainText(n).indexOf(low) >= 0) { out.push({ node: n, id: cfg.idOf ? cfg.idOf(n) : null }); }
      });
      return out;
    }
    function startIdx(start) {
      if (start === "first") { return 0; }
      for (var i = 0; start && i < hits.length; i++) { if (hits[i].id === start) { return i; } }
      return hits.length - 1;
    }
    var api = {
      // q: the text in the field; active: the "Only in this session" box is on
      // start: which hit to show first - undefined = the newest, "first" = the oldest, anything else = the id (uuid) of the hit (a card of the results list was clicked)
      update: function (q, active, keepPos, start) {
        q = (q || "").trim(); var my = ++seq;
        if (!active || !q) { query = ""; hits = []; idx = -1; remoteOk = false; clearMarks(); bar.classList.remove("show"); return; }
        query = q; bar.classList.add("show"); fq.textContent = "“" + q + "” in this session";
        hits = localHits(q); idx = -1; remoteOk = false; paintCount();
        if (!keepPos && hits.length) { go(startIdx(start)); }
        if (!cfg.remote) { return; }
        cfg.remote(q).then(function (r) {
          if (my !== seq || !r || !r.ids) { return; }
          remoteOk = true;
          var byId = {}; hits.forEach(function (h) { if (h.id) { byId[h.id] = h.node; } });
          hits = r.ids.map(function (id) { return { id: id, node: byId[id] || null }; });
          idx = -1; paintCount();
          if (hits.length) { go(startIdx(start)); } else { clearMarks(); }
        }).catch(function () { /* the loaded part stays the answer */ });
      },
      next: function () { if (hits.length) { go(idx < 0 ? hits.length - 1 : idx + 1); } },
      prev: function () { if (hits.length) { go(idx < 0 ? hits.length - 1 : idx - 1); } },
      reset: function () { api.update("", false); },
      onClose: function (fn) { onClose = fn; },
      isOn: function () { return bar.classList.contains("show"); }
    };
    up.onclick = api.prev; down.onclick = api.next; x.onclick = function () { if (onClose) { onClose(); } };
    return api;
  };
})();
