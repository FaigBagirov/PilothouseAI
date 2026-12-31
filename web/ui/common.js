/* Shared helpers for the PilothouseAI pages (served at /ui/common.js): safe answer formatting, toasts, resizable panel, storage. */
(function () {
  "use strict";
  var UX = window.UX = {};

  // ---- Optional text-to-speech: every read-aloud control carries the class "tts-ctl". Hidden until /api/features says TTS is configured. ----
  (function () {
    var st = document.createElement("style");
    st.textContent = "html.no-tts .tts-ctl{display:none!important}";
    (document.head || document.documentElement).appendChild(st);
    document.documentElement.classList.add("no-tts");
    UX.ttsOn = false;
    try {
      fetch("/api/features").then(function (r) { return r.json(); }).then(function (f) {
        if (f && f.tts) { UX.ttsOn = true; document.documentElement.classList.remove("no-tts"); }
      }).catch(function () { /* stays hidden */ });
    } catch (e) { /* stays hidden */ }
  })();

  UX.get = function (k) { try { return localStorage.getItem(k); } catch (e) { return null; } };
  UX.set = function (k, v) { try { localStorage.setItem(k, v); } catch (e) {} };

  // ---- Safe formatting: only createElement/textContent, so answer text can never inject HTML ----
  // Extended Markdown: callouts, ==mark==, ~~strike~~, :color[x], :big[x], :small[x], --- rule, nested lists. Still only createElement/textContent: no raw HTML.
  var MD_COLORS = { green: 1, red: 1, orange: 1, blue: 1, gray: 1, purple: 1 };
  var MD_CALLOUTS = { NOTE: ["Note", "\u2139\ufe0f"], TIP: ["Tip", "\ud83d\udca1"], IMPORTANT: ["Important", "\u2757"], WARNING: ["Warning", "\u26a0\ufe0f"], CAUTION: ["Caution", "\u26d4"] };
  var MD_DEPTH = 8;
  var LIST_NUM_MAX = 999999;            // list numbers are clamped for display only (HTML allows any integer; a 20-digit "start" is just noise)
  var RICH_CSS = [
    "/* extended markdown (UX.renderRich): the palette is checked for contrast on the dark bubbles (>= 4.5:1) */",
    ".md-c-green { color: #5ed08a; } .md-c-red { color: #ff7b7b; } .md-c-orange { color: #f2b24c; } .md-c-blue { color: #7fb2ff; } .md-c-gray { color: #a9aeb8; } .md-c-purple { color: #c39bff; }",
    ".md-big { font-size: 1.35em; font-weight: 600; } .md-small { font-size: .78em; opacity: .75; }",
    ".md-hl, .md-hl[class*=\"md-c-\"] { background: #f2d04c; color: #1a1a1a; padding: 0 3px; border-radius: 3px; }",
    ".md-hr { border: 0; border-top: 1px solid #3a3d42; margin: 8px 0; }",
    ".md-list .md-list { margin: 2px 0; }",
    ".md-callout { border-left: 4px solid var(--cl); border-radius: 6px; padding: 6px 10px; margin: 6px 0 8px; background: var(--cb); color: var(--cx); }",
    ".md-callout .md-ct { font-weight: 700; margin-bottom: 2px; color: var(--ct); } .md-callout .md-cb > :last-child { margin-bottom: 0; }",
    ".md-co-note { --cb: #172a44; --cl: #4a8fe0; --cx: #d6e6fb; --ct: #7fb2ff; } .md-co-tip { --cb: #16352a; --cl: #3fb37f; --cx: #d3f2e3; --ct: #5ed08a; }",
    ".md-co-important { --cb: #2c2140; --cl: #a371f7; --cx: #e6dcfa; --ct: #c39bff; } .md-co-warning { --cb: #3a2c14; --cl: #f2992e; --cx: #ffe2b8; --ct: #f2b24c; }",
    ".md-co-caution { --cb: #3b1b1e; --cl: #e5534b; --cx: #ffd6d4; --ct: #ff7b7b; }"
  ].join("\n");
  function richStyle() {
    if (document.getElementById("richmd-css")) { return; }
    var st = document.createElement("style"); st.id = "richmd-css"; st.textContent = RICH_CSS; document.head.appendChild(st);
  }
  // For every "[" of the text: the index of the "]" that closes it (nested pairs counted), or -1 when it is never closed. One pass with a
  // stack, so a text with thousands of unclosed ":red[" costs O(length), not O(tokens x length) (that took seconds and froze the page).
  function bracketPairs(text) {
    var close = {}, stack = [];
    for (var k = 0; k < text.length; k++) {
      var c = text.charCodeAt(k);
      if (c === 91) { stack.push(k); } else if (c === 93 && stack.length) { close[stack.pop()] = k; }
    }
    return close;
  }
  function mdInline(parent, text, depth) {
    depth = depth || 0;
    if (depth > MD_DEPTH) { parent.appendChild(document.createTextNode(text)); return; }
    var re = /(`[^`\n]+`)|(\*\*[^*\n]+?\*\*)|(\*[^*\s][^*\n]*?\*)|(\[[^\]\n]+\]\(https?:\/\/[^\s)]+\))|(https?:\/\/[^\s<>()]+[^\s<>().,;:!?])|(:(?:green|red|orange|blue|gray|purple|big|small)\[)|(==[^=\s](?:[^=\n]*?[^=\s])?==)|(~~[^~\s](?:[^~\n]*?[^~\s])?~~)|(\[[^\]\n]+\]\((?:file:\/\/\/[^\s)]+|[A-Za-z]:[\\\/][^\s)]*)\))|((?:file:\/\/\/|[A-Za-z]:[\\\/])[^\s<>"'`|*?]*)/g;
    var last = 0, m, pairs = null;
    while ((m = re.exec(text)) !== null) {
      var tok = m[0], el;
      if (m[6]) {
        pairs = pairs || bracketPairs(text);                       // computed once per call, only when a colour token is present
        var close = pairs[m.index + tok.length - 1];
        if (close === undefined) { continue; }                     // unclosed: stays literal text
        if (m.index > last) { parent.appendChild(document.createTextNode(text.slice(last, m.index))); }
        var nm = tok.slice(1, -1);
        el = document.createElement("span"); el.className = MD_COLORS[nm] ? "md-c-" + nm : "md-" + nm;
        mdInline(el, text.slice(m.index + tok.length, close), depth + 1);
        parent.appendChild(el); last = re.lastIndex = close + 1; continue;
      }
      if (m[10]) {                                                 // a bare file path: D:\x\y.md, D:/x, file:///...
        if (m.index > 0 && /[\w\/\\.:-]/.test(text.charAt(m.index - 1))) { continue; }      // inside a word or a URL ("ftp://", "a:b/c")
        var core = tok.replace(/[.,;:!?'")\]}]+$/, "");
        if (/\)$/.test(core) && core.indexOf("(") < 0) { core = core.slice(0, -1); }
        if (core.length <= 3) { continue; }
        if (m.index > last) { parent.appendChild(document.createTextNode(text.slice(last, m.index))); }
        parent.appendChild(fsPathEl(core, core)); last = re.lastIndex = m.index + core.length; continue;
      }
      if (m[9]) {                                                  // [label](D:\x) / [label](file:///...)
        if (m.index > last) { parent.appendChild(document.createTextNode(text.slice(last, m.index))); }
        var fm = /^\[([^\]]+)\]\(([^\s)]+)\)$/.exec(tok);
        parent.appendChild(fsPathEl(fm[1], fm[2])); last = m.index + tok.length; continue;
      }
      if ((m[7] || m[8]) && m.index > 0 && /[\w=~]/.test(text.charAt(m.index - 1))) { continue; }     // a==b==c, code-like text: not a marker
      if (m.index > last) { parent.appendChild(document.createTextNode(text.slice(last, m.index))); }
      if (m[1]) { el = document.createElement("code"); el.textContent = tok.slice(1, -1); }
      else if (m[2]) { el = document.createElement("strong"); mdInline(el, tok.slice(2, -2), depth + 1); }
      else if (m[3]) { el = document.createElement("em"); mdInline(el, tok.slice(1, -1), depth + 1); }
      else if (m[7]) { el = document.createElement("span"); el.className = "md-hl"; mdInline(el, tok.slice(2, -2), depth + 1); }     // not <mark>: the search highlight owns <mark>
      else if (m[8]) { el = document.createElement("s"); mdInline(el, tok.slice(2, -2), depth + 1); }
      else if (m[4]) {
        var mm = /^\[([^\]]+)\]\(([^\s)]+)\)$/.exec(tok);
        el = document.createElement("a"); el.href = mm[2]; el.textContent = mm[1];
      } else { el = document.createElement("a"); el.href = tok; el.textContent = tok; }
      if (el.tagName === "A") { el.target = "_blank"; el.rel = "noopener noreferrer"; }
      parent.appendChild(el);
      last = m.index + tok.length;
    }
    if (last < text.length) { parent.appendChild(document.createTextNode(text.slice(last))); }
  }
  // ---- File paths in messages -> links to the read-only viewer (/fs, see web/fs_view.py), ONLY when the path lies inside one of the
  // [fs] roots; otherwise (and until the roots are known) the path stays plain text. The server checks every request again (real path,
  // secrets, login), so this list only decides what looks clickable. Roots come from /fs/_roots.json (the login cookie).
  var FS = { roots: null, ci: false, busy: false, next: 0 };
  function fsNorm(p) {
    p = String(p || "");
    if (/^file:\/\/\//i.test(p)) {
      try { p = decodeURIComponent(p.slice(8)); } catch (e) { return null; }
      if (!/^[A-Za-z]:/.test(p)) { p = "/" + p; }
    }
    if (!/^(?:[A-Za-z]:[\\\/]|\/(?!\/))/.test(p)) { return null; }        // absolute local paths only (no UNC, no relative)
    p = p.replace(/\\/g, "/").replace(/\/+$/, "");
    if (p.split("/").some(function (s) { return s === ".." || s === "."; })) { return null; }
    return FS.ci ? p.toLowerCase() : p;
  }
  function fsInRoots(p) {
    var n = fsNorm(p);
    return !!(n && FS.roots && FS.roots.some(function (r) { return r && (n === r || n.indexOf(r + "/") === 0); }));
  }
  function fsUpgrade(s) {
    if (FS.roots === null) { fsLoad(); return s; }
    var p = s.getAttribute("data-fs");
    if (!fsInRoots(p)) { return s; }
    var a = document.createElement("a"); a.className = "filelink"; a.href = "/fs/_open?p=" + encodeURIComponent(p);
    a.target = "_blank"; a.rel = "noopener noreferrer"; a.textContent = s.textContent; a.title = p;
    if (s.parentNode) { s.parentNode.replaceChild(a, s); }
    return a;
  }
  function fsPathEl(label, path) {
    var s = document.createElement("span"); s.className = "fs-path"; s.textContent = label; s.setAttribute("data-fs", path);
    return fsUpgrade(s);
  }
  function fsSetRoots(d) {
    FS.ci = !!(d && d.case_insensitive);
    FS.roots = (d && Array.isArray(d.roots) ? d.roots : []).map(function (r) { return fsNorm(r); }).filter(Boolean);
    Array.prototype.forEach.call(document.querySelectorAll("span.fs-path"), fsUpgrade);
  }
  function fsLoad() {                                              // at most one request per 30 s (a failed load is retried on the next path)
    var now = Date.now();
    if (FS.busy || now < FS.next) { return; }
    FS.busy = true; FS.next = now + 30000;
    try {
      fetch("/fs/_roots.json", { credentials: "same-origin" }).then(function (r) { return r.ok ? r.json() : null; })
        .then(function (d) { FS.busy = false; if (d && Array.isArray(d.roots)) { fsSetRoots(d); } })
        .catch(function () { FS.busy = false; });
    } catch (e) { FS.busy = false; }
  }
  UX.fsPathEl = fsPathEl;          // (label, path) -> a viewer link when the path is inside a root, else a plain span (upgraded once the roots load)
  UX.fsInRoots = fsInRoots;
  UX.fsSetRoots = fsSetRoots;
  function splitRow(line) { return line.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map(function (c) { return c.trim(); }); }
  var itemRe = /^(\s*)([-*•]|\d+[.)])\s+(.*)$/, hrRe = /^\s*(?:-{3,}|\*{3,}|_{3,})\s*$/;
  // base (optional, top level only): source line number of the first line; every top-level block then carries data-ln = its first line
  // (the .md viewer draws them as line numbers). Without base the output is unchanged.
  function renderMarkdown(container, text, depth, base) {
    richStyle(); depth = depth || 0;
    var lines = String(text).replace(/\r\n/g, "\n").split("\n"), i = 0, para = [], paraAt = 0;
    function put(node, at) { if (base) { node.setAttribute("data-ln", String(base + at)); } container.appendChild(node); }
    var sepRe = /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/, rowRe = /^\s*\|.*\|\s*$/;
    function flush() {
      if (!para.length) { return; }
      var p = document.createElement("div"); p.className = "md-p";
      para.forEach(function (l, k) { if (k) { p.appendChild(document.createElement("br")); } mdInline(p, l); });
      put(p, paraAt); para = [];
    }
    function indentOf(m) { return m[1].replace(/\t/g, "    ").length; }
    function buildList(start, indent, lvl) {       // a list at `indent`; deeper items become a nested list inside the previous item
      var first = itemRe.exec(lines[start]), ordered = /\d/.test(first[2].charAt(0)), j = start, lastLi = null;
      var list = document.createElement(ordered ? "ol" : "ul"); list.className = "md-list";
      var n1 = Math.min(+first[2].replace(/\D/g, ""), LIST_NUM_MAX);
      var nextNum = n1;
      if (ordered && n1 !== 1) { list.setAttribute("start", String(n1)); }   // CommonMark: a list starting at N keeps N
      while (j < lines.length) {
        var im = itemRe.exec(lines[j]);
        if (!im || hrRe.test(lines[j])) { break; }
        var ind = indentOf(im);
        if (ind < indent) { break; }
        if (ind > indent && lastLi && lvl < 6) { var sub = buildList(j, ind, lvl + 1); lastLi.appendChild(sub.el); j = sub.i; continue; }
        if (/\d/.test(im[2].charAt(0)) !== ordered) { break; }
        lastLi = document.createElement("li"); mdInline(lastLi, im[3]); list.appendChild(lastLi); j++;
        if (ordered) { var num = Math.min(+im[2].replace(/\D/g, ""), LIST_NUM_MAX); if (num !== nextNum) { lastLi.value = num; } nextNum = num + 1; }     // a number that differs from the expected one is kept (94, 5, 6, 44)
      }
      return { el: list, i: j };
    }
    while (i < lines.length) {
      var line = lines[i], m;
      if (/^\s*$/.test(line)) { flush(); i++; continue; }
      if (hrRe.test(line)) { flush(); var hr = document.createElement("hr"); hr.className = "md-hr"; put(hr, i); i++; continue; }
      if ((m = /^(#{1,4})\s+(.*)$/.exec(line))) { flush(); var h = document.createElement("div"); h.className = "md-h md-h" + m[1].length; mdInline(h, m[2]); put(h, i); i++; continue; }
      if ((m = itemRe.exec(line))) {
        flush();
        var res = buildList(i, indentOf(m), 0); put(res.el, i); i = res.i; continue;
      }
      if (rowRe.test(line) && i + 1 < lines.length && sepRe.test(lines[i + 1])) {
        flush(); var tAt = i;
        var wrap = document.createElement("div"); wrap.className = "md-tablewrap";
        var table = document.createElement("table"), thead = document.createElement("thead"), tr = document.createElement("tr");
        splitRow(line).forEach(function (c) { var th = document.createElement("th"); mdInline(th, c); tr.appendChild(th); });
        thead.appendChild(tr); table.appendChild(thead);
        var tbody = document.createElement("tbody"); i += 2;
        while (i < lines.length && rowRe.test(lines[i])) {
          var r = document.createElement("tr");
          splitRow(lines[i]).forEach(function (c) { var td = document.createElement("td"); mdInline(td, c); r.appendChild(td); });
          tbody.appendChild(r); i++;
        }
        table.appendChild(tbody); wrap.appendChild(table); put(wrap, tAt); continue;
      }
      if (/^>\s?/.test(line)) {
        flush(); var ql = [], qAt = i;
        while (i < lines.length && /^>\s?/.test(lines[i])) { ql.push(lines[i].replace(/^>\s?/, "")); i++; }
        var cm = /^\s*\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\]\s*(.*)$/i.exec(ql[0]);
        if (cm) {                                                  // GitHub callout: "> [!WARNING]" and the lines below it
          var kind = cm[1].toUpperCase(), box = document.createElement("div"); box.className = "md-callout md-co-" + kind.toLowerCase();
          var ct = document.createElement("div"); ct.className = "md-ct"; ct.appendChild(document.createTextNode(MD_CALLOUTS[kind][1] + " "));
          if (cm[2]) { mdInline(ct, cm[2]); } else { ct.appendChild(document.createTextNode(MD_CALLOUTS[kind][0])); }     // "> [!TIP] Next steps": the text on the marker line is the title
          box.appendChild(ct);
          var cb = document.createElement("div"); cb.className = "md-cb"; box.appendChild(cb);
          var body = ql.slice(1).join("\n");
          if (body.trim()) { if (depth < 2) { renderMarkdown(cb, body, depth + 1); } else { cb.textContent = body; } }
          put(box, qAt); continue;
        }
        var q = document.createElement("div"); q.className = "md-quote";
        ql.forEach(function (l, k) { if (k) { q.appendChild(document.createElement("br")); } mdInline(q, l); });
        put(q, qAt); continue;
      }
      if (!para.length) { paraAt = i; } para.push(line); i++;
    }
    flush();
  }
  UX.mdInline = function (parent, text) { richStyle(); mdInline(parent, text); };
  UX.renderMarkdown = function (container, text) { renderMarkdown(container, text); };
  function renderCodeBlock(container, raw, ln) {
    var code = raw.replace(/^\n/, ""), lang = "";
    var lm = /^([A-Za-z0-9_+#.-]{1,20})\n/.exec(code);
    if (lm) { lang = lm[1]; code = code.slice(lm[0].length); }
    var box = document.createElement("div"); box.className = "codeblock";
    var head = document.createElement("div"); head.className = "codehead";
    var label = document.createElement("span"); label.textContent = lang;
    var btn = document.createElement("button"); btn.textContent = "Copy"; btn.setAttribute("aria-label", "Copy code");
    btn.onclick = function () { try { navigator.clipboard.writeText(code); btn.textContent = "Copied"; setTimeout(function () { btn.textContent = "Copy"; }, 1500); } catch (e) {} };
    var pre = document.createElement("pre"), c = document.createElement("code");
    c.textContent = code; pre.appendChild(c);
    if (ln) { box.setAttribute("data-ln", String(ln)); }
    if (lang.toLowerCase() === "mermaid" && code.trim() && window.MermaidBlocks) { window.MermaidBlocks.build(box, head, label, btn, pre, code); container.appendChild(box); return; }
    head.appendChild(label); head.appendChild(btn);
    box.appendChild(head); box.appendChild(pre);
    container.appendChild(box);
  }
  UX.renderCodeBlock = renderCodeBlock;
  /** Fills `container` with formatted text (code blocks with Copy, markdown). */
  // opts.lines: top-level blocks get data-ln = their first source line (1-based), see renderMarkdown.
  UX.renderRich = function (container, text, opts) {
    var line = 1, lines = !!(opts && opts.lines);
    String(text).split("```").forEach(function (part, i) {
      if (i % 2 === 1) { renderCodeBlock(container, part, lines ? line : 0); } else if (part) { renderMarkdown(container, part, 0, lines ? line : 0); }
      line += part.split("\n").length - 1;
    });
  };
  /** Plain text with line breaks preserved (your own messages). */
  UX.renderPlain = function (container, text) { var s = document.createElement("div"); s.className = "md-p"; s.textContent = text; container.appendChild(s); };

  // ---- Toasts: a short error that never moves the page layout ----
  // The toast styles live here (not in common.css): the free chat page loads only this script.
  var TOAST_CSS = [
    "/* toast (replaces full-width banners, never moves the layout) */",
    "#toasts { position: fixed; top: 52px; right: 10px; display: flex; flex-direction: column; gap: 6px; z-index: 100; max-width: min(360px, calc(100vw - 20px)); }",
    "/* see-through: background 65 % opaque, no backdrop blur, the text itself fully opaque. Swipe left / right (touch or mouse drag, >= 80 px) hides a toast, see UX.toast */",
    ".toast { background: rgba(58,31,34,.65); border: 1px solid rgba(122,52,56,.8); color: #ffd6d6; text-shadow: 0 1px 2px rgba(0,0,0,.7); padding: 8px 12px; border-radius: 8px; box-shadow: 0 4px 16px rgba(0,0,0,.4); font-size: 13px; touch-action: pan-y; user-select: none; -webkit-user-select: none; transition: transform .18s ease, opacity .18s ease; }",
    ".toast.dragging { transition: none; cursor: grabbing; }",
    ".toast.ok { background: rgba(31,58,42,.65); border-color: rgba(58,122,76,.8); color: #d6ffe0; }",
    "/* permission request: orange (#f2992e) with dark text for contrast, still translucent */",
    ".toast.apr { background: rgba(242,153,46,.65); border-color: #f2992e; color: #0d0700; font-weight: 600; text-shadow: none; }",
    ".toast.apr button { background: rgba(35,21,3,.88); color: #ffe2b8; border: 1px solid rgba(35,21,3,.9); border-radius: 6px; }"
  ].join("\n");
  function toastStyle() {
    if (document.getElementById("toast-css")) { return; }
    var st = document.createElement("style"); st.id = "toast-css"; st.textContent = TOAST_CSS; document.head.appendChild(st);
  }
  // The toast stack never covers an element marked data-toast-avoid (e.g. the session-request card with its Create / Decline buttons): it starts below it.
  function toastPlace(box) {
    var top = 52;
    Array.prototype.forEach.call(document.querySelectorAll("[data-toast-avoid]"), function (e) {
      if (e.offsetHeight > 0) { top = Math.max(top, e.getBoundingClientRect().bottom + 8); }
    });
    box.style.top = Math.min(top, Math.max(52, window.innerHeight - 60)) + "px";
  }
  UX.toastPlace = function () { var b = document.getElementById("toasts"); if (b) { toastPlace(b); } };
  UX.toast = function (msg, ms) {
    toastStyle();
    var box = document.getElementById("toasts");
    if (!box) { box = document.createElement("div"); box.id = "toasts"; document.body.appendChild(box); }
    toastPlace(box);
    var same = Array.prototype.filter.call(box.children, function (x) { return x._msg === String(msg) && !x.children.length && x.parentNode; })[0];
    if (same) {                                       // the same plain notice is already on screen: count it instead of stacking a copy
      same._n = (same._n || 1) + 1; same.textContent = msg + " (×" + same._n + ")"; clearTimeout(same._tm);
      same._tm = setTimeout(function () { same.remove(); }, ms || 6000); return same;
    }
    var t = document.createElement("div"); t.className = "toast"; t.textContent = msg; t._msg = String(msg); box.appendChild(t);
    t._tm = setTimeout(function () { t.remove(); }, ms || 6000);
    swipeAway(t, ms || 6000);
    return t;
  };
  // A toast is only a notice: swiping it left or right (finger or mouse drag, >= 80 px) just hides it, nothing is declined or cancelled. Clicks on buttons / links inside are not a swipe.
  function swipeAway(t, ms) {
    var x0 = null, y0 = 0, dx = 0, drag = false, pid = null;
    function end(hide) {
      var was = drag; x0 = null; drag = false; t.classList.remove("dragging");
      if (pid !== null) { try { t.releasePointerCapture(pid); } catch (e) { /* already released */ } pid = null; }
      if (!was) { return; }
      if (hide) {
        t.style.transform = "translateX(" + (dx < 0 ? -1 : 1) * Math.max(window.innerWidth, 400) + "px)"; t.style.opacity = "0";
        setTimeout(function () { t.remove(); }, 200);
      } else {
        t.style.transform = ""; t.style.opacity = ""; t._tm = setTimeout(function () { t.remove(); }, Math.min(ms, 4000));
      }
    }
    t.addEventListener("pointerdown", function (e) {
      dx = 0;
      if (e.button > 0 || (e.target.closest && e.target.closest("button, a, input, select, textarea"))) { return; }
      x0 = e.clientX; y0 = e.clientY; dx = 0; drag = false; pid = e.pointerId;
    });
    t.addEventListener("pointermove", function (e) {
      if (x0 === null) { return; }
      var mx = e.clientX - x0, my = e.clientY - y0;
      if (!drag) {
        if (Math.abs(my) > 10 && Math.abs(my) > Math.abs(mx)) { x0 = null; return; }
        if (Math.abs(mx) < 6) { return; }
        drag = true; clearTimeout(t._tm); t.classList.add("dragging");
        try { t.setPointerCapture(pid); } catch (er) { /* synthetic pointer */ }
      }
      dx = mx; t.style.transform = "translateX(" + dx + "px)"; t.style.opacity = String(Math.max(0.25, 1 - Math.abs(dx) / 240));
    });
    t.addEventListener("pointerup", function () { end(Math.abs(dx) >= 80); });
    t.addEventListener("pointercancel", function () { end(false); });
    t.addEventListener("click", function (e) { if (drag || Math.abs(dx) >= 6) { e.stopPropagation(); e.preventDefault(); dx = 0; } }, true);
  }
  // One toast per cause: a repeat of the same key while the toast is still on screen only raises its counter "(×N)" and keeps it a little longer.
  var onceToasts = {};
  UX.toastOnce = function (key, msg, ms) {
    var o = onceToasts[key];
    if (o && o.el.isConnected) {
      o.n++; o.el.textContent = msg + " (×" + o.n + ")"; clearTimeout(o.el._tm);
      o.el._tm = setTimeout(function () { o.el.remove(); }, ms || 8000); return;
    }
    Object.keys(onceToasts).forEach(function (k) { if (!onceToasts[k].el.isConnected) { delete onceToasts[k]; } });      // gone toasts are forgotten
    onceToasts[key] = { el: UX.toast(msg, ms || 8000), n: 1 };
  };

  // ---- Icons (same style as the panel icons: 16 px, 1.4 stroke) ----
  var HEAD = '<svg viewBox="0 0 16 16" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">';
  UX.ICON = {
    mic: HEAD + '<rect x="5.5" y="1.5" width="5" height="8" rx="2.5"/><path d="M3 7.5a5 5 0 0 0 10 0"/><line x1="8" y1="12.5" x2="8" y2="14.5"/><line x1="5.5" y1="14.5" x2="10.5" y2="14.5"/></svg>',
    clip: HEAD + '<path d="M12.6 7.4 7.5 12.5a3 3 0 0 1-4.2-4.2l5.6-5.6a2 2 0 0 1 2.8 2.8L6.1 11.1a1 1 0 0 1-1.4-1.4l4.9-4.9"/></svg>',
    speakerOn: HEAD + '<path d="M2.5 6v4h2.6L9 13V3L5.1 6z"/><path d="M11.2 5.6a3.4 3.4 0 0 1 0 4.8"/><path d="M12.9 3.8a6 6 0 0 1 0 8.4"/></svg>',
    copy: HEAD + '<rect x="5.5" y="5.5" width="8" height="8" rx="1.5"/><path d="M10.5 5.5V3.5a1.5 1.5 0 0 0-1.5-1.5H3.5A1.5 1.5 0 0 0 2 3.5V9a1.5 1.5 0 0 0 1.5 1.5h2"/></svg>',
    fork: HEAD + '<circle cx="4.5" cy="3.5" r="1.5"/><circle cx="11.5" cy="3.5" r="1.5"/><circle cx="8" cy="12.5" r="1.5"/><path d="M4.5 5v1.5a2 2 0 0 0 2 2h3a2 2 0 0 0 2-2V5M8 8.5V11"/></svg>',
    quote: HEAD + '<path d="M3 6.5h3v3.5H3zM3 10c0 2 1 2.5 2 2.5M9.5 6.5h3v3.5h-3zM9.5 10c0 2 1 2.5 2 2.5"/></svg>',
    speakerOff: HEAD + '<path d="M2.5 6v4h2.6L9 13V3L5.1 6z"/><path d="M11.5 6l3.5 4M15 6l-3.5 4"/></svg>',
    panelRight: HEAD + '<rect class="fill" x="10.2" y="3.2" width="3.6" height="9.6" fill="currentColor" stroke="none" opacity=".45"/><rect x="1.5" y="2.5" width="13" height="11" rx="1.6"/><line x1="10" y1="2.5" x2="10" y2="13.5"/></svg>'
  };

  // ---- Voice input: click = record, click again or Esc = stop and send for recognition, x = cancel. Text goes into the field. ----
  // A long press on the button opens a list: the recognition language (sent with the recording) and the input device. Both are kept per browser.
  // A recording is sent once: when the request fails, the page says so and never sends it again by itself.
  UX.MIC_LANGS = [["", "Default (server setting)"], ["auto", "Auto-detect"], ["en", "English"], ["ru", "Russian"], ["de", "German"], ["fr", "French"],
    ["es", "Spanish"], ["it", "Italian"], ["pt", "Portuguese"], ["uk", "Ukrainian"], ["tr", "Turkish"], ["az", "Azerbaijani"], ["zh", "Chinese"], ["ja", "Japanese"]];
  UX.micLang = function () { var v = UX.get("ux_mic_lang") || ""; return UX.MIC_LANGS.some(function (l) { return l[0] === v; }) ? v : ""; };
  UX.micLangName = function () { var v = UX.micLang(), r = UX.MIC_LANGS[0][1]; UX.MIC_LANGS.forEach(function (l) { if (l[0] === v) { r = l[1]; } }); return r; };
  UX.micIdleTitle = function () { return "Record voice (hold for the language and the microphone; language: " + UX.micLangName() + ")"; };
  // Input device: "" = the system default. A device that is gone (unplugged, another browser profile) falls back to the default, resets the setting and says so.
  // ---- Speech recognition engine: GET /api/stt/engines lists what this server has; the choice is kept on the device (ux_stt_engine).
  // Nothing chosen (or the saved engine is gone) = nothing is sent and the server uses its default chain. ----
  UX.sttEngines = null;                                                          // last answer of the server
  UX.sttEngine = function () { return UX.get("ux_stt_engine") || ""; };
  UX.sttEngineSend = function () {
    var id = UX.sttEngine(), d = UX.sttEngines;
    if (!id || !d) { return id; }
    return (d.engines || []).some(function (x) { return x.id === id && x.available !== false; }) ? id : "";
  };
  UX.sttName = function (id) { var n = id; ((UX.sttEngines && UX.sttEngines.engines) || []).forEach(function (x) { if (x.id === id) { n = x.name || id; } }); return n; };
  UX.sttLoad = function (api) { return api("/api/stt/engines").then(function (d) { if (!d || !d.engines) { throw new Error((d && d.error) || "no list of engines"); } UX.sttEngines = d; return d; }); };
  UX.micDevice = function () { return UX.get("ux_mic_device") || ""; };
  UX.micGetStream = function () {
    var id = UX.micDevice(), md = navigator.mediaDevices;
    if (!id) { return md.getUserMedia({ audio: true }); }
    return md.getUserMedia({ audio: { deviceId: { exact: id } } }).catch(function (e) {
      if (!e || (e.name !== "OverconstrainedError" && e.name !== "NotFoundError")) { throw e; }
      UX.set("ux_mic_device", ""); if (UX.toast) { UX.toast("The chosen microphone was not found - using the system default", 6000); }
      return md.getUserMedia({ audio: true });
    });
  };
  // Long press (500 ms, touch and mouse) opens the list; a short click still records. The chosen language shows as a tiny badge on the button.
  UX.micLangPress = function (btn, api) {
    UX.apiForEngines = api || UX.apiForEngines;
    if (!document.getElementById("micLangCss")) {
      var st = document.createElement("style"); st.id = "micLangCss";
      st.textContent = "#micBtn { position: relative; -webkit-touch-callout: none; -webkit-user-select: none; user-select: none; touch-action: manipulation; }" +
        "#micBtn::after { content: attr(data-lang); position: absolute; right: 1px; bottom: 0; font-size: 8px; line-height: 9px; opacity: .65; pointer-events: none; text-transform: uppercase; }" +
        "#micBtn.rec::after { content: none; }" +
        ".micLangPop { position: fixed; z-index: 400; background: #1f2125; border: 1px solid #3a3d42; border-radius: 8px; padding: 4px; box-shadow: 0 6px 20px rgba(0,0,0,.45); display: flex; flex-direction: column; min-width: 170px; max-height: calc(100vh - 16px); overflow-y: auto; max-width: calc(100vw - 8px); }" +
        ".micLangPop > * { flex-shrink: 0; }" +
        ".micLangPop button { text-align: left; min-height: 34px; padding: 0 12px; border: 0; background: none; color: #e6e6e6; border-radius: 6px; cursor: pointer; font: inherit; white-space: normal; overflow-wrap: anywhere; }" +
        ".micLangPop button:hover, .micLangPop button:focus-visible { background: #2c3040; }" +
        ".micLangPop button[aria-checked=true] { color: #8fb0ff; font-weight: 600; }" +
        ".micLangPop button:disabled { opacity: .5; cursor: default; }" +
        ".micLangPop .micSep { height: 1px; background: #3a3d42; margin: 4px 0; }" +
        ".micLangPop .micHead { font-size: 11px; opacity: .6; padding: 4px 12px 2px; text-transform: uppercase; }" +
        ".micLangPop .micHint { font-size: 12px; opacity: .7; padding: 2px 12px 6px; max-width: 240px; }" +
        "@media (pointer: coarse), (max-width: 700px) { .micLangPop button { min-height: 44px; font-size: 16px; } .micLangPop { max-height: 70vh; } }";
      document.head.appendChild(st);
    }
    var pop = null, timer = null, fired = false, x0 = 0, y0 = 0;
    function badge() { btn.setAttribute("data-lang", UX.micLang() === "auto" ? "A" : UX.micLang()); if (!btn.classList.contains("rec")) { btn.title = UX.micIdleTitle(); } }
    function close() {
      if (pop) { pop.remove(); pop = null; }
      document.removeEventListener("pointerdown", outside, true); document.removeEventListener("keydown", esc, true);
      if (navigator.mediaDevices && navigator.mediaDevices.removeEventListener) { navigator.mediaDevices.removeEventListener("devicechange", fillMics); }
    }
    function place() {
      if (!pop) { return; }
      var r = btn.getBoundingClientRect(), w = pop.offsetWidth, h = pop.offsetHeight;
      pop.style.left = Math.max(4, Math.min(window.innerWidth - w - 4, r.left)) + "px";
      pop.style.top = Math.max(4, r.top - h - 6) + "px";
    }
    function hint(box, text) { var h = document.createElement("div"); h.className = "micHint"; h.textContent = text; box.appendChild(h); }
    // Audio inputs from enumerateDevices(): labels (and often ids) stay empty until the microphone permission was granted once.
    function fillMics() {
      if (!pop) { return; }
      var md = navigator.mediaDevices, box = pop.querySelector(".micBox");
      if (!box) { return; }
      var p = (md && md.enumerateDevices) ? md.enumerateDevices() : Promise.reject(new Error("this browser cannot list devices"));
      p.then(function (list) {
        if (!pop) { return; }
        var cur = UX.micDevice(), devs = list.filter(function (d) { return d.kind === "audioinput" && d.deviceId !== "default" && d.deviceId !== "communications"; });
        box.textContent = "";
        function item(id, text, enabled) {
          var it = document.createElement("button"); it.type = "button"; it.setAttribute("role", "menuitemradio"); it.disabled = !enabled;
          var on = id === cur; it.setAttribute("aria-checked", on ? "true" : "false"); it.textContent = (on ? "✓ " : "") + text;
          it.onclick = function () { UX.set("ux_mic_device", id); close(); };
          box.appendChild(it);
        }
        item("", "Default (system)", true);
        var noLabel = false;
        devs.forEach(function (d, i) { if (!d.label) { noLabel = true; } item(d.deviceId, d.label || ("Microphone " + (i + 1)), !!d.deviceId); });
        if (cur && !devs.some(function (d) { return d.deviceId === cur; }) && devs.some(function (d) { return d.deviceId; })) { hint(box, "The chosen microphone is not connected now"); }
        if (noLabel) { hint(box, "Allow the microphone for this site to see the device names"); }
        place();
      }).catch(function (e) {
        if (!pop) { return; }
        box.textContent = ""; hint(box, "Cannot list the microphones: " + ((e && e.message) || e)); place();
      });
    }
    // "Speech engine" section: only when the server offers more than one engine
    function fillEngines(box) {
      if (!UX.apiForEngines) { return; }
      UX.sttLoad(UX.apiForEngines).then(function (d) {
        if (!pop || !d.engines || d.engines.length < 2) { return; }
        var cur = UX.sttEngineSend() || d["default"];
        var hd = document.createElement("div"); hd.className = "micHead"; hd.textContent = "Speech engine"; box.appendChild(hd);
        d.engines.forEach(function (x) {
          var it = document.createElement("button"); it.type = "button"; it.setAttribute("role", "menuitemradio"); it.disabled = x.available === false;
          var on = x.id === cur; it.setAttribute("aria-checked", on ? "true" : "false");
          it.textContent = (on ? "\u2713 " : "") + (x.name || x.id) + (x.available === false ? " (not available" + (x.why ? ": " + x.why : "") + ")" : "");
          it.title = [x.where, x.note].filter(Boolean).join(" \u00b7 ");
          it.onclick = function () { UX.set("ux_stt_engine", x.id === d["default"] ? "" : x.id); close(); };
          box.appendChild(it);
        });
        var sp = document.createElement("div"); sp.className = "micSep"; sp.setAttribute("role", "separator"); box.appendChild(sp);
        box.style.display = "flex"; place();
      }).catch(function () { /* the server has no list: the default chain is used */ });
    }
    function outside(e) { if (pop && !pop.contains(e.target)) { close(); } }
    function esc(e) { if (e.key === "Escape") { e.stopPropagation(); close(); btn.focus(); } }
    function open() {
      close(); pop = document.createElement("div"); pop.className = "micLangPop"; pop.setAttribute("role", "menu"); pop.setAttribute("aria-label", "Speech recognition language and microphone");
      var hd0 = document.createElement("div"); hd0.className = "micHead"; hd0.textContent = "Language"; pop.appendChild(hd0);
      UX.MIC_LANGS.forEach(function (l) {
        var it = document.createElement("button"); it.type = "button"; it.setAttribute("role", "menuitemradio");
        var on = l[0] === UX.micLang(); it.setAttribute("aria-checked", on ? "true" : "false"); it.textContent = (on ? "✓ " : "") + l[1];
        it.onclick = function () { UX.set("ux_mic_lang", l[0]); badge(); close(); };
        pop.appendChild(it);
      });
      var sep = document.createElement("div"); sep.className = "micSep"; sep.setAttribute("role", "separator"); pop.appendChild(sep);
      var engBox = document.createElement("div"); engBox.className = "engBox"; engBox.style.cssText = "display:none;flex-direction:column"; pop.appendChild(engBox);
      var hd = document.createElement("div"); hd.className = "micHead"; hd.textContent = "Microphone"; pop.appendChild(hd);
      var box = document.createElement("div"); box.className = "micBox"; box.style.display = "flex"; box.style.flexDirection = "column"; pop.appendChild(box);
      if (UX.openSettings) {
        var more = document.createElement("button"); more.type = "button"; more.className = "micMore"; more.setAttribute("role", "menuitem"); more.textContent = "Voice settings…";
        more.onclick = function () { close(); UX.openSettings("voice"); };
        var sp2 = document.createElement("div"); sp2.className = "micSep"; sp2.setAttribute("role", "separator"); pop.appendChild(sp2); pop.appendChild(more);
      }
      document.body.appendChild(pop);
      place(); fillMics(); fillEngines(engBox);
      if (navigator.mediaDevices && navigator.mediaDevices.addEventListener) { navigator.mediaDevices.addEventListener("devicechange", fillMics); }
      document.addEventListener("pointerdown", outside, true); document.addEventListener("keydown", esc, true);
    }
    btn.addEventListener("pointerdown", function (e) {
      if (e.button !== 0 || btn.classList.contains("rec") || btn.disabled) { return; }
      fired = false; x0 = e.clientX; y0 = e.clientY; clearTimeout(timer);
      timer = setTimeout(function () { timer = null; fired = true; open(); }, 500);
    });
    function cancel() { clearTimeout(timer); timer = null; }
    btn.addEventListener("pointerup", cancel); btn.addEventListener("pointerleave", cancel); btn.addEventListener("pointercancel", cancel);
    btn.addEventListener("pointermove", function (e) { if (timer && Math.abs(e.clientX - x0) + Math.abs(e.clientY - y0) > 12) { cancel(); } });
    btn.addEventListener("contextmenu", function (e) { e.preventDefault(); });                // no native menu / selection on a long press
    btn.addEventListener("click", function (e) { if (fired) { fired = false; e.stopImmediatePropagation(); e.preventDefault(); } }, true);   // the release after a long press is not a click
    badge();
    return { refresh: badge, close: close };
  };
  // IndexedDB keeps the one failed recording per page (a Blob is too big for localStorage). Every call resolves, never rejects: no IndexedDB = no persistence, the in-memory copy still works.
  // The audio stays in the browser (IndexedDB database "ux_mic") until a resend succeeds or the x button is pressed.
  UX.micStore = (function () {
    var key = "pending:" + location.pathname;
    function db() {
      return new Promise(function (res, rej) {
        try {
          var r = indexedDB.open("ux_mic", 1);
          r.onupgradeneeded = function () { r.result.createObjectStore("rec"); };
          r.onsuccess = function () { res(r.result); }; r.onerror = function () { rej(r.error); };
        } catch (e) { rej(e); }
      });
    }
    function tx(mode, fn) {
      return db().then(function (d) {
        return new Promise(function (res) {
          try {
            var t = d.transaction("rec", mode), rq = fn(t.objectStore("rec"));
            t.oncomplete = function () { d.close(); res(rq && rq.result); }; t.onerror = t.onabort = function () { d.close(); res(null); };
          } catch (e) { try { d.close(); } catch (x) { /* ignore */ } res(null); }
        });
      }).catch(function () { return null; });
    }
    return {
      get: function () { return tx("readonly", function (st) { return st.get(key); }); },
      put: function (p) { return tx("readwrite", function (st) { return st.put({ blob: p.blob, mime: p.mime, lang: p.lang, ts: Date.now() }, key); }); },
      del: function () { return tx("readwrite", function (st) { return st.delete(key); }); }
    };
  })();
  UX.bindMic = function (o) {
    UX.micLangPress(o.btn, o.api);
    var s = { rec: null, stream: null, chunks: [], timer: null, t0: 0, cancel: false, busy: false, starting: false, ac: null, an: null, lvT: null, peak: 0, lvl: 0, acState: "" };
    function reset() {
      clearInterval(s.timer); s.timer = null; clearInterval(s.lvT); s.lvT = null;
      if (s.ac) { try { s.ac.close(); } catch (e) { /* ignore */ } s.ac = null; s.an = null; }
      if (s.stream) { s.stream.getTracks().forEach(function (tr) { tr.stop(); }); s.stream = null; }
      s.rec = null;
      if (s.busy) { o.btn.textContent = "…"; } else { o.btn.innerHTML = UX.ICON.mic; }
      o.btn.disabled = s.busy; o.btn.classList.remove("rec"); if (!s.starting) { o.btn.title = UX.micIdleTitle(); }
      o.cancel.style.display = "none";
      pendUi();
    }
    // Kept recording: after a FAILED /api/transcribe the audio stays in s.pend and in IndexedDB (per page), with a resend button and an x next to the mic.
    // Only ONE recording is kept: a new recording does not touch the pending one while it is being recorded / recognised; if the new one also fails it
    // replaces the pending one. Success of the pending one (resend) or the x removes it. Silent / too short / cancelled recordings never get here.
    var rsBtn = document.createElement("button"), dsBtn = document.createElement("button");
    rsBtn.type = "button"; rsBtn.id = "micResend"; rsBtn.className = "micResend"; rsBtn.textContent = "\u21bb"; rsBtn.style.display = "none";
    rsBtn.title = "Send the saved recording again"; rsBtn.setAttribute("aria-label", "Send the saved recording again");
    dsBtn.type = "button"; dsBtn.id = "micDiscard"; dsBtn.className = "micDiscard"; dsBtn.textContent = "\u2715"; dsBtn.style.display = "none";
    dsBtn.title = "Delete the saved recording"; dsBtn.setAttribute("aria-label", "Delete the saved recording");
    if (o.btn.parentNode) { o.btn.parentNode.insertBefore(rsBtn, o.btn.nextSibling); o.btn.parentNode.insertBefore(dsBtn, rsBtn.nextSibling); }
    function pendUi() {
      var on = !!s.pend && !s.busy;
      rsBtn.style.display = on ? "" : "none"; dsBtn.style.display = on ? "" : "none";
    }
    function keep(p) { s.pend = p; UX.micStore.put(p); }
    function drop(p) { if (s.pend === p) { s.pend = null; UX.micStore.del(); } pendUi(); }
    function transcribe(p) {
      s.busy = true; reset();
      var reader = new FileReader();
      reader.onload = function () {
        var b64 = String(reader.result).split(",")[1] || "", body = { audio_base64: b64, format: fmt(p.mime) };
        if (p.lang) { body.language = p.lang; }
        var eng = UX.sttEngineSend(); if (eng) { body.engine = eng; }
        o.api("/api/transcribe", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) })
          .then(function (d) {
            if (d && d.ok && d.fallback && d.engine_error && !d.fallback_model && UX.toast) { UX.toast("The chosen engine did not respond (" + d.engine_error + "). Used instead: " + UX.sttName(d.engine_used || ""), 8000); }
            else if (d && d.ok && d.fallback && UX.toast) { UX.toast("Recognised by the fallback model " + (d.fallback_model || "") + " (the main model failed: " + (d.stt_error || "error") + ")", 8000); }
            if (d && d.ok && !String(d.text || "").trim()) { drop(p); fail("Nothing recognised - no speech in the recording (check the microphone and speak closer)"); }
            else if (d && d.ok) { drop(p); var cur = o.input.value; o.input.value = cur ? (cur + " " + d.text) : d.text; if (o.grow) { o.grow(); } }
            else { keep(p); fail("Recognition failed: " + ((d && d.error) ? d.error : "unknown error") + " - the recording is saved, tap \u21bb to send it again"); }
          })
          .catch(function (e) {
            var m = (e && e.message) || String(e);
            keep(p);
            fail(/^(unauthorized|login required|HTTP 401)$/.test(m) ? "Session expired - sign in again, then tap \u21bb to send the saved recording again" : "Recognition request failed: " + m + " - the recording is saved, tap \u21bb to send it again");
          })
          .then(function () { s.busy = false; reset(); });
      };
      reader.onerror = function () { s.busy = false; keep(p); reset(); fail("Cannot read the recording"); };
      reader.readAsDataURL(p.blob);
    }
    rsBtn.onclick = function () { if (s.pend && !s.busy && !s.starting && !(s.rec && s.rec.state === "recording")) { transcribe(s.pend); } };
    dsBtn.onclick = function () { if (s.pend && !s.busy) { drop(s.pend); } };
    UX.micStore.get().then(function (p) { if (p && p.blob && !s.pend) { s.pend = p; pendUi(); } });       // after a reload / app restart
    function stop(send) { s.cancel = !send; if (s.rec && s.rec.state === "recording") { s.rec.stop(); } else { reset(); } }
    function fmt(m) { m = String(m || "").toLowerCase(); return m.indexOf("mp4") !== -1 ? "mp4" : m.indexOf("ogg") !== -1 ? "ogg" : "webm"; }
    // Every failure gets a reason the user can read (the page's error line / a toast), so the mic never "does nothing" silently.
    function fail(m) { o.btn.title = m; o.onError(m); }
    function why(e) {
      var n = e && e.name, m = (e && e.message) || String(e);
      if (n === "NotAllowedError" || n === "SecurityError") { return "Microphone permission denied - allow the microphone for this site in the browser's site settings, then try again"; }
      if (n === "NotFoundError" || n === "OverconstrainedError") { return "No microphone found on this device"; }
      if (n === "NotReadableError" || n === "AbortError") { return "The microphone is busy (another app uses it) or cannot be opened: " + m; }
      return "No access to the microphone: " + m;
    }
    function pickMime() {
      var c = ["audio/webm;codecs=opus", "audio/webm", "audio/mp4", "audio/ogg;codecs=opus"];
      for (var i = 0; i < c.length; i++) { try { if (MediaRecorder.isTypeSupported(c[i])) { return c[i]; } } catch (e) { /* try the next */ } }
      return "";                                         // let the browser choose
    }
    function start() {
      if (s.starting) { return; }
      if (!window.isSecureContext) { fail("The microphone works only on a secure page: open the site through https (or http://127.0.0.1 on this computer)"); return; }
      if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia || typeof MediaRecorder === "undefined") { fail("Microphone recording is not supported by this browser"); return; }
      s.starting = true; o.btn.title = "Waiting for microphone permission...";
      UX.micGetStream().then(function (stream) {
        s.starting = false;
        s.stream = stream; s.chunks = []; s.cancel = false;
        var rec;
        try { var mt = pickMime(); rec = mt ? new MediaRecorder(stream, { mimeType: mt }) : new MediaRecorder(stream); }
        catch (e) { reset(); fail("Cannot record audio in this browser: " + (e.message || e)); return; }
        s.rec = rec;
        rec.onerror = function (e) { s.cancel = true; fail("Recording failed: " + ((e && e.error && e.error.message) || "unknown error")); };
        rec.ondataavailable = function (e) { if (e.data && e.data.size) { s.chunks.push(e.data); } };
        rec.onstop = function () {
          var chunks = s.chunks, mime = rec.mimeType, cancelled = s.cancel, peak = s.peak, metered = !!s.an;
          var tooShort = !cancelled && Date.now() - s.t0 < 600;                  // a tap, not a recording: nothing to recognise
          var silent = metered && peak < 0.012 && s.acState === "running";       // below about -38 dB the whole time: nothing to recognise, not sent
          s.busy = !cancelled && !tooShort && !silent && chunks.length > 0;
          reset();
          if (cancelled) { return; }
          if (tooShort) { fail("Recording too short - hold the microphone a little longer"); return; }
          if (silent) { fail("The microphone is silent (peak level " + Math.round(peak * 100) + "%) - it is muted, too quiet, or the wrong input device is selected (long press on the microphone)"); return; }
          if (!chunks.length) { fail("The microphone gave no audio (muted or blocked by the system) - check the microphone and try again"); return; }
          transcribe({ blob: new Blob(chunks, { type: mime || "audio/webm" }), mime: mime, lang: UX.micLang() });
        };
        rec.start(); s.t0 = Date.now(); s.peak = 0;
        try {                                              // input level meter: a silent microphone (muted / wrong device) is the usual reason for "nothing recognised"
          var AC = window.AudioContext || window.webkitAudioContext;
          if (AC) {
            s.ac = new AC(); if (s.ac.resume) { s.ac.resume().catch(function () { /* the meter then stays off (see the acState check) */ }); }
            s.an = s.ac.createAnalyser(); s.an.fftSize = 1024; s.ac.createMediaStreamSource(stream).connect(s.an);
            var buf = new Uint8Array(s.an.fftSize);
            s.lvT = setInterval(function () {
              if (!s.an) { return; }
              s.an.getByteTimeDomainData(buf);
              var m = 0; for (var i = 0; i < buf.length; i++) { m = Math.max(m, Math.abs(buf[i] - 128) / 128); }
              s.peak = Math.max(s.peak, m); s.lvl = m; s.acState = s.ac ? s.ac.state : "";
            }, 80);
          }
        } catch (e) { s.an = null; }
        o.btn.classList.add("rec"); o.btn.title = "Stop and send (Esc)"; o.cancel.style.display = "inline-block";
        o.btn.textContent = "⏺ 0:00";
        s.timer = setInterval(function () {
          var sec = Math.floor((Date.now() - s.t0) / 1000);
          o.btn.textContent = "⏺ " + Math.floor(sec / 60) + ":" + ("0" + (sec % 60)).slice(-2) + (s.an ? " " + "▁▂▃▄▅▆▇█".charAt(Math.min(7, Math.floor((s.lvl || 0) * 24))) : "");
          if (sec >= 300) { stop(true); }
        }, 250);
      }).catch(function (e) { s.starting = false; reset(); fail(why(e)); });
    }
    o.btn.innerHTML = UX.ICON.mic;
    o.btn.title = UX.micIdleTitle();
    o.btn.onclick = function () { if (s.rec && s.rec.state === "recording") { stop(true); } else { start(); } };
    o.cancel.onclick = function () { stop(false); };
    document.addEventListener("keydown", function (e) { if (e.key === "Escape" && s.rec && s.rec.state === "recording") { stop(true); } });
    return { stop: stop };
  };

  // ---- Read aloud by sentences: one player at a time; the same button pauses / resumes; previous / next sentence, "3 / 12" ----
  // Every sentence is its own /api/tts request (the server caches them by text), so the first sentence starts fast, the next two are
  // generated ahead, and a replay of a sentence already heard never asks the server again.
  var urlCache = {};                 // "voice|speed|sentence" -> audio url (or "" when the sentence cannot be voiced)
  var inflight = {};                 // "voice|speed|sentence" -> promise
  var player = null;                 // { text, sents[], idx, audio, btn, bar, token, api, state, voice, vspeed }
  var TTS_AHEAD = 2;
  // The voice and its speed (made by the voice service) are chosen in "Read-aloud voice" and kept per browser; separate from the playback rate of the bar.
  // The voice names are the speakers of the bundled Silero model (Russian); an external speech service gets the same names.
  UX.TTS_VOICES = [["aidar", "Aidar (male)"], ["eugene", "Eugene (male)"], ["baya", "Baya (female)"], ["kseniya", "Kseniya (female)"], ["xenia", "Xenia (female)"]];
  UX.ttsVoice = function () { var v = UX.get("ux_tts_voice"); return UX.TTS_VOICES.some(function (x) { return x[0] === v; }) ? v : "baya"; };
  UX.ttsSpeed = function () { var r = Math.round(parseFloat(UX.get("ux_tts_speed")) * 10) / 10; return r >= 0.8 && r <= 1.5 ? r : 1; };      // same range as web/tts_voice.py
  // Wake the voice service when a message is sent with auto-play on (a model unloaded after idle minutes makes the first sentence slow).
  var warmAt = 0;
  UX.ttsWarm = function (api) {
    if (!UX.ttsOn || Date.now() - warmAt < 90000) { return; }
    warmAt = Date.now();
    try { api("/api/tts/warm", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ voice: UX.ttsVoice(), speed: UX.ttsSpeed() }) }).then(function () {}, function () {}); } catch (e) { /* ignore */ }
  };
  // One message for a failed reading, not one per sentence (the next sentences are fetched ahead and all fail together).
  var TTS_DOWN = /connection attempts failed|did not answer|connection (?:error|refused|reset|closed)|connect timeout|refused|timed out|timeout|unavailable|502|503|504|reset by peer|failed to fetch|networkerror/i;
  function ttsFail(err) {
    if (!UX.toastOnce) { return; }
    err = String(err || "");
    if (TTS_DOWN.test(err)) { UX.toastOnce("tts-down", "The voice service is not answering - try again in a minute"); } else { UX.toastOnce("tts:" + err, "Cannot read aloud: " + err); }
  }
  function sentKey(p, s) { return p.voice + "|" + p.vspeed + "|" + s; }     // the voice and the speed of a reading are fixed when it starts

  UX.splitSentences = function (text) {
    var t = String(text || "").replace(/\r/g, "");
    var parts = t.replace(/([.!?…])\s+/g, "$1\n").split(/\n+/).map(function (x) { return x.trim(); }).filter(Boolean);
    var out = [];
    parts.forEach(function (p) {                       // very short pieces ("1.", "Да.") are merged with the next one
      if (out.length && out[out.length - 1].length < 25) { out[out.length - 1] += " " + p; } else { out.push(p); }
    });
    if (out.length > 1 && out[out.length - 1].length < 25) { out[out.length - 2] += " " + out.pop(); }
    return out;
  };

  function ttsCss() {
    if (document.getElementById("ttsBarCss")) { return; }
    var st = document.createElement("style"); st.id = "ttsBarCss";
    st.textContent = ".tts-bar{display:inline-flex;align-items:center;gap:2px;margin-left:6px;padding:0 4px;border:1px solid #3a3d42;border-radius:18px;background:#202226;color:#ddd;font-size:12px;vertical-align:middle}" +
      ".tts-bar button{min-width:36px;min-height:36px;padding:0;border:0;background:transparent;color:inherit;font-size:16px;cursor:pointer;border-radius:18px}" +
      ".tts-bar button:hover{background:#34373d}.tts-bar .cnt{min-width:44px;text-align:center;font-variant-numeric:tabular-nums}.tts-bar .spd{min-width:44px;font-size:13px;font-variant-numeric:tabular-nums}" +
      ".tts-bar{touch-action:none}.tts-bar .grip{min-width:26px;min-height:36px;display:inline-flex;align-items:center;justify-content:center;cursor:grab;color:#7c828c;font-size:16px;letter-spacing:-3px;user-select:none;-webkit-user-select:none;touch-action:none}.tts-bar.drag,.tts-bar.drag .grip{cursor:grabbing}" +
      ".tts-bar .src{max-width:140px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;padding:0 6px;color:#9aa0aa}" +
      ".tts-bar{position:fixed;left:50%;transform:translateX(-50%);bottom:84px;z-index:90;margin:0;box-shadow:0 4px 16px rgba(0,0,0,.5);max-width:calc(100vw - 12px);box-sizing:border-box}" +
      ".tts-bar .src{max-width:110px}@media (max-width:560px){.tts-bar .src{display:none!important}.tts-bar button{min-width:34px}.tts-bar .cnt,.tts-bar .spd{min-width:38px}}";
    document.head.appendChild(st);
  }

  var TTS_RATES = [0.75, 0.9, 1, 1.25, 1.5, 1.75, 2], RATE_MIN = 0.5, RATE_MAX = 2;
  function clampRate(x) { x = parseFloat(String(x).replace(",", ".")); if (!isFinite(x)) { return null; } return Math.round(Math.min(RATE_MAX, Math.max(RATE_MIN, x)) * 20) / 20; }
  function ttsRate() { var r = clampRate(UX.get("ux_tts_rate")); return r === null ? 1 : r; }       // free value 0.5-2, step 0.05 (old saved presets stay valid)
  function setTtsRate(x) { var r = clampRate(x); if (r === null) { return null; } UX.set("ux_tts_rate", String(r)); if (player) { applyRate(player.audio); updateBar(player); } return r; }
  function rateText(r) { return String(r).replace(/^0\./, ".") + "×"; }
  function nextPreset(r) { for (var i = 0; i < TTS_RATES.length; i++) { if (TTS_RATES[i] > r + 1e-9) { return TTS_RATES[i]; } } return TTS_RATES[0]; }
  function applyRate(a) { if (!a) { return; } var r = ttsRate(); try { a.preservesPitch = true; a.mozPreservesPitch = true; a.webkitPreservesPitch = true; a.defaultPlaybackRate = r; a.playbackRate = r; } catch (e) { /* ignore */ } }

  function setMark(b, on) { if (b) { b.style.backgroundColor = on === "play" ? "#2e7d32" : on === "pause" ? "#b26a00" : ""; } }

  function sentenceUrl(p, i) {
    var s = p.sents[i];
    if (s === undefined) { return Promise.resolve(""); }
    s = sentKey(p, s);
    if (urlCache[s] !== undefined) { return Promise.resolve(urlCache[s]); }
    if (!inflight[s]) {
      inflight[s] = p.api("/api/tts", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text: p.sents[i], voice: p.voice, speed: p.vspeed }) }).then(function (r) {
        var u = (r && r.ok && r.relative_path) ? "/tts/" + r.relative_path.split("/").pop() : "";
        if (!u && r && r.error && !/nothing to speak/.test(r.error)) { ttsFail(r.error); }
        urlCache[s] = u; delete inflight[s]; return u;
      }, function (e) {
        delete inflight[s];
        if (e && e.status === 400) { ttsFail(e.message); return ""; }     // a refused voice / speed is not an outage
        return null;                                                      // null = the voice service did not answer (not "cannot be voiced")
      });
    }
    return inflight[s];
  }
  function setNote(p, txt) { var n = p.bar && p.bar.querySelector(".note"); if (n) { n.textContent = txt || ""; n.style.display = txt ? "" : "none"; } p.note = txt || ""; }
  function stopWait(p) { if (p.waitT) { clearInterval(p.waitT); p.waitT = null; } }

  function prefetch(p, from) {
    var chain = Promise.resolve();
    for (var k = 1; k <= TTS_AHEAD; k++) {
      (function (j) { chain = chain.then(function () { if (player === p) { return sentenceUrl(p, j); } }); })(from + k);
    }
  }

  function updateBar(p) {
    if (!p.bar) { return; }
    var sp = p.bar.querySelector(".spd"); if (sp) { sp.textContent = rateText(ttsRate()); sp.setAttribute("aria-label", "Playback speed " + rateText(ttsRate())); }
    p.bar.querySelector(".cnt").textContent = (p.idx + 1) + " / " + p.sents.length;
    p.bar.querySelector(".pp").textContent = p.state === "play" ? "⏸" : "▶";
    p.bar.querySelector(".pp").setAttribute("aria-label", p.state === "play" ? "Pause" : "Resume");
  }

  function setState(p, st) { p.state = st; setMark(p.btn, st === "play" ? "play" : st === "pause" ? "pause" : ""); updateBar(p); }

  function removeBar(p) { if (p.bar && p.bar.parentNode) { p.bar.parentNode.removeChild(p.bar); } p.bar = null; }

  function makeBar(p) {
    ttsCss();
    var bar = document.createElement("span"); bar.className = "tts-bar"; bar.setAttribute("role", "group"); bar.setAttribute("aria-label", "Read aloud controls");
    function b(cls, label, txt, fn) { var x = document.createElement("button"); x.type = "button"; x.className = cls; x.textContent = txt; x.title = label; x.setAttribute("aria-label", label); x.onclick = function (e) { e.stopPropagation(); fn(); }; bar.appendChild(x); return x; }
    b("pv", "Previous sentence", "⏮", function () { goTo(p, Math.max(0, p.idx - 1)); });
    b("pp", "Pause / resume", "⏸", function () { toggle(p); });
    b("nx", "Next sentence", "⏭", function () { goTo(p, Math.min(p.sents.length - 1, p.idx + 1)); });
    var c = document.createElement("span"); c.className = "cnt"; bar.appendChild(c);
    var nt = document.createElement("span"); nt.className = "note"; nt.style.cssText = "display:none;padding:0 6px;font-size:12px;color:#e8d9a0;max-width:190px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap"; nt.setAttribute("role", "status"); bar.appendChild(nt);
    var spd = b("spd", "Playback speed (tap: next preset, hold: exact value and voice)", rateText(ttsRate()), function () {
      if (spd._held) { spd._held = false; return; }
      setTtsRate(nextPreset(ttsRate()));
    });
    var holdT = null;          // a long press opens the dialog (a phone has no room for a number field in the bar)
    spd.addEventListener("pointerdown", function () { spd._held = false; clearTimeout(holdT); holdT = setTimeout(function () { spd._held = true; UX.voiceDialog(p.api); }, 550); });
    ["pointerup", "pointerleave", "pointercancel"].forEach(function (ev) { spd.addEventListener(ev, function () { clearTimeout(holdT); }); });
    spd.addEventListener("contextmenu", function (e) { e.preventDefault(); });
    b("cl", "Stop and close the player", "×", function () { UX.stopSpeak(); });
    var src = document.createElement("span"); src.className = "src"; src.style.display = "none"; bar.insertBefore(src, bar.firstChild);
    var grip = document.createElement("span"); grip.className = "grip"; grip.textContent = "⋮⋮"; grip.title = "Drag to move; double-click / double-tap: back to the default place"; grip.setAttribute("aria-label", "Move the player"); bar.insertBefore(grip, bar.firstChild);
    wireDrag(bar);
    bar.classList.add("float"); document.body.appendChild(bar);          // always floating (position: fixed above the composer): stays visible while scrolling
    p.bar = bar; updateBar(p); labelBar(p); placeBar(); watchBar();
  }
  // The bar sits just above the message composer (never over its Send button); follows the composer's growth, the window and the phone keyboard.
  function placeBar() {
    var bars = document.querySelectorAll(".tts-bar"); if (!bars.length) { return; }
    var c = document.querySelector(".composer"), vv = window.visualViewport, vh = vv ? vv.height + vv.offsetTop : window.innerHeight, bottom = 84;
    if (c) { var r = c.getBoundingClientRect(); if (r.height > 0) { bottom = Math.max(8, Math.round(vh - r.top + 8)); } }
    var pos = barPos();
    Array.prototype.forEach.call(bars, function (b) {
      if (b.classList.contains("drag")) { return; }                       // the finger / mouse owns the position while dragging
      if (!pos) { b.style.left = ""; b.style.top = ""; b.style.transform = ""; b.style.bottom = bottom + "px"; return; }
      var a = barArea(), x = a.l + pos.fx * Math.max(0, a.w - b.offsetWidth), y = a.t + pos.fy * Math.max(0, a.h - b.offsetHeight);
      b.style.left = Math.round(x) + "px"; b.style.top = Math.round(y) + "px"; b.style.transform = "none"; b.style.bottom = "auto";
    });
  }
  // ---- Draggable player: the position is kept per page as fractions of the free area (so it stays inside after a resize / rotation / keyboard) ----
  var BAR_POS_KEY = "ux_tts_pos:" + location.pathname;
  function barPos() {
    try { var o = JSON.parse(UX.get(BAR_POS_KEY) || "null"); if (o && isFinite(o.fx) && isFinite(o.fy)) { return { fx: Math.min(1, Math.max(0, o.fx)), fy: Math.min(1, Math.max(0, o.fy)) }; } } catch (e) { /* bad value: default place */ }
    return null;
  }
  function barArea() {                                                   // the visible part of the page (shrinks with the phone keyboard); the layout viewport while pinch-zoomed
    var vv = window.visualViewport;
    if (vv && vv.scale <= 1.01) { return { l: vv.offsetLeft, t: vv.offsetTop, w: vv.width, h: vv.height }; }
    return { l: 0, t: 0, w: window.innerWidth, h: window.innerHeight };
  }
  function wireDrag(bar) {
    var st = null, lastTap = 0;
    bar.addEventListener("pointerdown", function (e) {
      if (e.button !== undefined && e.button > 0) { return; }
      if (st || e.isPrimary === false) { return; }                       // one pointer drives the drag; a second finger (pinch / two-finger swipe) is not ours
      if (e.target.closest && e.target.closest("button")) { return; }    // buttons keep working: a press on them never starts a drag
      var r = bar.getBoundingClientRect();
      st = { id: e.pointerId, x: e.clientX, y: e.clientY, dx: e.clientX - r.left, dy: e.clientY - r.top, moved: false, grip: !!(e.target.closest && e.target.closest(".grip")) };
      try { bar.setPointerCapture(e.pointerId); } catch (x) { /* the pointer is gone */ }
    });
    bar.addEventListener("pointermove", function (e) {
      if (!st || e.pointerId !== st.id) { return; }
      if (!st.moved) {
        if (Math.abs(e.clientX - st.x) < 5 && Math.abs(e.clientY - st.y) < 5) { return; }    // a click / tap is not a drag
        st.moved = true; bar.classList.add("drag");
      }
      var a = barArea(), w = bar.offsetWidth, h = bar.offsetHeight;
      var x = Math.min(a.l + Math.max(0, a.w - w), Math.max(a.l, e.clientX - st.dx)), y = Math.min(a.t + Math.max(0, a.h - h), Math.max(a.t, e.clientY - st.dy));
      bar.style.left = Math.round(x) + "px"; bar.style.top = Math.round(y) + "px"; bar.style.transform = "none"; bar.style.bottom = "auto";
      e.preventDefault();
    });
    function end(e) {
      if (!st || e.pointerId !== st.id) { return; }
      var s = st; st = null;
      try { bar.releasePointerCapture(e.pointerId); } catch (x) { /* already released */ }
      if (s.moved) {
        bar.classList.remove("drag");
        var a = barArea(), fx = a.w > bar.offsetWidth ? (parseFloat(bar.style.left) - a.l) / (a.w - bar.offsetWidth) : 0, fy = a.h > bar.offsetHeight ? (parseFloat(bar.style.top) - a.t) / (a.h - bar.offsetHeight) : 0;
        UX.set(BAR_POS_KEY, JSON.stringify({ fx: Math.min(1, Math.max(0, fx)), fy: Math.min(1, Math.max(0, fy)) }));
        lastTap = 0; return;
      }
      if (e.type === "pointerup" && s.grip) {                            // a double click / double tap on the handle: back to the default place
        var now = Date.now();
        if (now - lastTap < 400) { lastTap = 0; try { localStorage.removeItem(BAR_POS_KEY); } catch (x) { /* private mode */ } placeBar(); } else { lastTap = now; }
      }
    }
    bar.addEventListener("pointerup", end); bar.addEventListener("pointercancel", end);
  }
  var barWatch = false;
  function watchBar() {
    if (barWatch) { return; } barWatch = true;
    window.addEventListener("resize", placeBar);
    if (window.visualViewport) { window.visualViewport.addEventListener("resize", placeBar); window.visualViewport.addEventListener("scroll", placeBar); }
    var c = document.querySelector(".composer");
    if (c && window.ResizeObserver) { new ResizeObserver(placeBar).observe(c); }
    setInterval(placeBar, 1500);
  }

  function toggle(p) {
    if (!p.audio) { goTo(p, p.idx); return; }
    if (p.audio.paused) { setNote(p, ""); p.audio.play().catch(function () {}); setState(p, "play"); } else { p.audio.pause(); setState(p, "pause"); }
  }

  function goTo(p, i) {
    if (player !== p) { return; }
    var token = ++p.token;
    p.idx = i;
    if (p.audio) { try { p.audio.pause(); } catch (e) { /* ignore */ } p.audio = null; }
    if (!p.bar) { makeBar(p); }
    stopWait(p); setNote(p, "");
    setState(p, "play");
    var pending = urlCache[sentKey(p, p.sents[i])] === undefined, tw = Date.now();
    if (pending) {                                     // the voice is being made: say so, with the seconds (a slow service must not look like a dead page)
      p.waitT = setInterval(function () { if (player !== p || token !== p.token) { stopWait(p); return; } var sec = Math.round((Date.now() - tw) / 1000); setNote(p, sec >= 2 ? "Preparing the voice... " + sec + " s" : ""); }, 500);
    }
    sentenceUrl(p, i).then(function (u) {
      stopWait(p);
      if (player !== p || token !== p.token) { return; }
      setNote(p, "");
      if (u === null) {                                // the voice service did not answer: one message, and the play button retries
        setState(p, "pause"); setNote(p, "Voice service not answering - press play to retry");
        ttsFail("the voice service did not answer");
        return;
      }
      if (!u) {                                        // this sentence cannot be voiced: go on with the next one
        if (i + 1 < p.sents.length) { goTo(p, i + 1); } else { finish(p); }
        return;
      }
      var a = new Audio(u); p.audio = a; applyRate(a);
      a.onended = function () { if (player === p && token === p.token) { if (i + 1 < p.sents.length) { goTo(p, i + 1); } else { finish(p); } } };
      a.onerror = function () { if (player === p && token === p.token) { delete urlCache[sentKey(p, p.sents[i])]; if (i + 1 < p.sents.length) { goTo(p, i + 1); } else { finish(p); } } };
      var pr = a.play();
      if (pr && pr.catch) { pr.catch(function () {     // autoplay refused: the bar's play button starts it (a tap is a user gesture), and the bar says why
        if (player === p && token === p.token) { setState(p, "pause"); setNote(p, "Blocked by the browser - press play"); }
      }); }
      prefetch(p, i);
    });
  }

  function finish(p) {                                // the end: the bar goes away, the player stays so the same button replays from the start
    setState(p, "");
    removeBar(p);
    stopWait(p); p.audio = null; p.idx = 0; p.done = true;
  }

  UX.stopSpeak = function () {                       // close button of the bar: stop, hide the bar, forget the player
    if (!player) { return; }
    var old = player; player = null; stopPlayer(old);
  };

  // The playing item is identified by (session id + hash of its text), NOT by the button (re-rendering replaces buttons) and not by the text alone:
  // the same item toggles pause / resume, any other item stops the old playback completely (audio, prefetch chain, bar) and starts anew.
  function itemKey(text, o) {
    var h = 5381, t = String(text || "");
    for (var i = 0; i < t.length; i++) { h = ((h << 5) + h + t.charCodeAt(i)) | 0; }
    return ((o && o.session) || "") + "|" + h + "|" + t.length;
  }
  function stopPlayer(old) {
    old.token++; old.done = true; stopWait(old);
    if (old.audio) { try { old.audio.pause(); } catch (e) { /* ignore */ } old.audio.onended = old.audio.onerror = null; old.audio = null; }
    setMark(old.btn, ""); removeBar(old);
  }
  // A bar that lives next to a message disappears with that message when the page switches to another session: keep it, floating, with the source's name.
  UX.speakDetached = function () {
    var p = player;
    if (!p || !p.bar) { return; }
    if (p.btn && p.btn.isConnected) { return; }
    p.btn = null;
    if (!p.bar.classList.contains("float") || !p.bar.isConnected) { p.bar.classList.add("float"); document.body.appendChild(p.bar); }
    labelBar(p);
  };
  function labelBar(p) {
    var l = p.bar && p.bar.querySelector(".src");
    if (!l) { return; }
    l.style.display = p.label ? "" : "none"; l.textContent = p.label || ""; l.title = "Playing from: " + (p.label || "");
  }

  UX.speak = function (text, btn, api, opts) {
    if (document.documentElement.classList.contains("no-tts")) { return Promise.resolve(); }
    var key = itemKey(text, opts);
    if (player && player.key === key) {
      if (player.done) { player.done = false; player.btn = btn || player.btn; goTo(player, 0); } else { if (btn) { player.btn = btn; } toggle(player); }
      return Promise.resolve();
    }
    if (player) { stopPlayer(player); player = null; }
    var sents = UX.splitSentences(text);
    if (!sents.length) { return Promise.resolve(); }
    var p = player = { text: text, key: key, label: (opts && opts.label) || "", sents: sents, idx: 0, audio: null, btn: btn || null, bar: null, token: 0, api: api, state: "", done: false,
      voice: UX.ttsVoice(), vspeed: UX.ttsSpeed() };
    goTo(p, 0);
    return Promise.resolve();
  };

  // ---- Read-aloud voice: rows of the Voice category of the Settings window (both pages): voice, voice speed 0.8-1.5, playback speed 0.5-2, a sample button. Saved per browser at once. ----
  function setRow(box, name, sub, words, ctl, col) {
    var row = document.createElement("div"); row.className = "set-row" + (col ? " set-col" : ""); if (words) { row.setAttribute("data-words", words); }
    var tx = document.createElement("div"); tx.className = "set-text";
    var n = document.createElement("div"); n.className = "set-name"; n.textContent = name; tx.appendChild(n);
    var s = document.createElement("div"); s.className = "set-sub"; s.textContent = sub || ""; tx.appendChild(s);
    var c = document.createElement("div"); c.className = "set-ctl"; if (ctl) { c.appendChild(ctl); }
    row.appendChild(tx); row.appendChild(c); box.appendChild(row);
    return { row: row, name: n, sub: s, ctl: c };
  }
  UX.setRow = setRow;
  var voiceSample = null;
  UX.voiceStop = function () { if (voiceSample) { try { voiceSample.pause(); } catch (e) { /* ignore */ } voiceSample = null; } };
  UX.voicePane = function (box, api) {
    UX.voiceStop();
    box.textContent = ""; box.classList.add("ttsvd");
    if (!document.getElementById("ttsVdCss")) {
      var st = document.createElement("style"); st.id = "ttsVdCss";
      st.textContent = ".ttsvd input[type=range]{width:100%;min-height:36px;box-sizing:border-box}.ttsvd .rate{display:flex;gap:8px;align-items:center;width:100%}.ttsvd .rate input[type=range]{flex:1}" +
        ".ttsvd .rate input[type=text]{width:64px;min-height:36px;box-sizing:border-box;text-align:center}.ttsvd .note{min-height:18px;font-size:12px;color:#9aa0aa}";
      document.head.appendChild(st);
    }
    function sel(id, list, value, fn) {
      var s = document.createElement("select"); s.id = id;
      list.forEach(function (v) { var o = document.createElement("option"); o.value = v[0]; o.textContent = v[1]; s.appendChild(o); });
      s.value = value; s.onchange = function () { fn(s.value); };
      return s;
    }
    var note = document.createElement("div"); note.className = "note"; note.id = "ttsvdNote"; note.setAttribute("role", "status");
    setRow(box, "Voice", "", "voice tts read aloud", sel("ttsvdVoice", UX.TTS_VOICES, UX.ttsVoice(), function (v) { UX.set("ux_tts_voice", v); }));
    var rng = document.createElement("input"); rng.type = "range"; rng.id = "ttsvdSpeed"; rng.min = "0.8"; rng.max = "1.5"; rng.step = "0.1"; rng.value = String(UX.ttsSpeed()); rng.setAttribute("aria-label", "Voice speed");
    var sp = setRow(box, "Voice speed", "", "speed", rng, true);
    var val = document.createElement("b"); val.id = "ttsvdSpeedVal"; val.textContent = UX.ttsSpeed().toFixed(1) + "×"; sp.name.appendChild(document.createTextNode(": ")); sp.name.appendChild(val);
    rng.oninput = function () { var r = Math.round(parseFloat(rng.value) * 10) / 10; UX.set("ux_tts_speed", String(r)); val.textContent = r.toFixed(1) + "×"; };
    var rate = document.createElement("div"); rate.className = "rate";
    var rrng = document.createElement("input"); rrng.type = "range"; rrng.id = "ttsvdRate"; rrng.min = "0.5"; rrng.max = "2"; rrng.step = "0.05"; rrng.setAttribute("aria-label", "Playback speed");
    var rnum = document.createElement("input"); rnum.type = "text"; rnum.inputMode = "decimal"; rnum.id = "ttsvdRateNum"; rnum.setAttribute("aria-label", "Playback speed, a number from 0.5 to 2");
    rate.appendChild(rrng); rate.appendChild(rnum);
    var pr = setRow(box, "Playback speed", "", "speed playback player", rate, true); pr.row.id = "setRateRow";
    var rval = document.createElement("b"); rval.id = "ttsvdRateVal"; pr.name.appendChild(document.createTextNode(": ")); pr.name.appendChild(rval);
    function showRate() { var r = ttsRate(); rrng.value = String(r); rnum.value = String(r); rval.textContent = r + "×"; }
    showRate();
    rrng.oninput = function () { setTtsRate(rrng.value); note.textContent = ""; showRate(); };
    function applyNum() { note.textContent = setTtsRate(rnum.value) === null ? "Enter a number from 0.5 to 2" : ""; showRate(); }
    rnum.onchange = applyNum; rnum.onkeydown = function (e) { if (e.key === "Enter") { e.preventDefault(); applyNum(); } };
    var tryB = document.createElement("button"); tryB.type = "button"; tryB.id = "ttsvdTry"; tryB.textContent = "Play a sample";
    setRow(box, "Voice test", "", "test sample", tryB);
    box.appendChild(note);
    tryB.onclick = function () {
      UX.voiceStop();
      if (player && player.state === "play") { toggle(player); }
      if (!UX.ttsOn) { note.textContent = "Text to speech is off on this server ([tts] in the config)"; return; }
      note.textContent = "Generating...";
      // The sample sentence is Russian on purpose: the bundled voices speak Russian only.
      api("/api/tts", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text: "Привет! Так звучит выбранный голос.", voice: UX.ttsVoice(), speed: UX.ttsSpeed() }) }).then(function (r) {
        if (!r || !r.ok || !r.relative_path) { note.textContent = "Failed: " + ((r && r.error) || "no answer"); return; }
        note.textContent = "";
        voiceSample = new Audio("/tts/" + r.relative_path.split("/").pop()); applyRate(voiceSample);
        voiceSample.play().catch(function () { note.textContent = "The browser blocked the sound: press the button again."; });
      }, function (e) { note.textContent = "Failed: " + ((e && e.message) || "the voice service is not answering"); });
    };
  };
  // The page says how its Settings window opens (ui/settings.js); used by the long press on the speed button and by the microphone list.
  UX.openSettings = null;
  UX.voiceDialog = function () { if (UX.openSettings) { UX.openSettings("voice", "setRateRow"); } };

  // ---- Auto-resize of the message field, both directions (shared by both pages). A manual height (drag handle) is only a
  // minimum while there is text; an empty field (cleared or just sent) drops it and returns to the initial one-line size. ----
  UX.autoGrow = function (el, heightKey) {
    if (!el) { return; }
    if (!el.value && el.dataset.manual && !el.dataset.drag) {
      delete el.dataset.manual; el.style.minHeight = ""; el.style.maxHeight = "";
      if (heightKey) { UX.set(heightKey, ""); }
    }
    var man = parseInt(el.dataset.manual, 10) || 0;
    if (man && el.value) {                                       // manual height = the field's actual height; longer text scrolls
      var mh = Math.min(man, Math.round(window.innerHeight * 0.7));
      el.style.height = mh + "px"; el.style.overflowY = el.scrollHeight > mh + 1 ? "auto" : "hidden"; return;
    }
    el.style.height = "auto";
    if (!el.value) { el.style.overflowY = "hidden"; return; }   // empty: the initial one-line size (a wrapped placeholder must not enlarge it)
    var line = parseFloat(getComputedStyle(el).lineHeight) || 20;
    var cap = Math.max(Math.round(line * 8 + 16), Math.round(window.innerHeight * 0.5));
    var sh = el.scrollHeight;
    el.style.height = Math.min(sh, cap) + "px";
    el.style.overflowY = sh > cap ? "auto" : "hidden";
  };

  // ---- Collapsible rows above the thread. o = { root, btn, key, mq }: root gets class "rows-collapsed"; the choice is kept in
  // localStorage (key); without a stored choice short viewports (mq, default max-height 600px) start collapsed. ----
  UX.bindCollapse = function (o) {
    var mq = window.matchMedia ? window.matchMedia(o.mq || "(max-height: 600px)") : null;
    function stored() { var v = UX.get(o.key); return v === "1" ? true : (v === "0" ? false : null); }
    function state() { var v = stored(); return v === null ? !!(mq && mq.matches) : v; }
    function paint() {
      var c = state(); o.root.classList.toggle("rows-collapsed", c);
      if (o.btn) { o.btn.textContent = c ? "\u25BE" : "\u25B4"; o.btn.setAttribute("aria-expanded", c ? "false" : "true");
        o.btn.title = c ? "Show the hidden rows" : "Hide the rows above the conversation (more room for it)"; }
    }
    if (o.btn) { o.btn.addEventListener("click", function () { UX.set(o.key, state() ? "0" : "1"); paint(); }); }
    if (mq) { var h = function () { if (stored() === null) { paint(); } }; if (mq.addEventListener) { mq.addEventListener("change", h); } else if (mq.addListener) { mq.addListener(h); } }
    paint();
    return { paint: paint, collapsed: state };
  };

  // ---- Message field helpers shared by both pages: a drag handle on the top edge (manual height) and ArrowUp / ArrowDown history ----
  // o = { el: textarea, grow: function, hist: function () -> storage key of the history ("" = no history), heightKey: string }
  // Manual height = the field's actual height (one line .. 70% of the window; longer text scrolls). An empty field drops it.
  // Returns { push(text): remember a sent text, manual(): true when a manual height is set }.
  UX.bindComposer = function (o) {
    var el = o.el, box = el.parentNode, hk = o.heightKey || "ux_composer_h";
    if (!el || !box) { return { push: function () {}, manual: function () { return false; } }; }
    if (!document.getElementById("cmpGripCss")) {
      var st = document.createElement("style"); st.id = "cmpGripCss";
      st.textContent = ".composer{position:relative}.cmp-grip{position:absolute;left:0;right:0;top:-8px;height:16px;cursor:ns-resize;touch-action:none;z-index:5;display:flex;align-items:center;justify-content:center}" +
        ".cmp-grip i{display:block;width:44px;height:4px;border-radius:2px;background:#4a4d54;opacity:.7}.cmp-grip:hover i,.cmp-grip.drag i{background:#7a8cff;opacity:1}" +
        "@media (pointer:coarse){.cmp-grip{top:-14px;height:28px}}";
      document.head.appendChild(st);
    }
    function baseMin() { el.style.minHeight = ""; var m = parseFloat(getComputedStyle(el).minHeight) || 40; return m; }
    var base = baseMin();
    function maxH() { return Math.round(window.innerHeight * 0.7); }
    function apply(h) {                                  // h = manual height in px, or 0 for none
      if (!h) { delete el.dataset.manual; el.style.minHeight = ""; el.style.maxHeight = ""; }
      else { h = Math.max(base, Math.min(h, maxH())); el.dataset.manual = String(Math.round(h)); el.style.minHeight = ""; el.style.maxHeight = maxH() + "px"; }
      if (o.grow) { o.grow(); }
    }
    var saved = parseInt(UX.get(hk), 10); if (saved > 0) { apply(saved); }
    window.addEventListener("resize", function () { var m = parseInt(el.dataset.manual, 10); if (m) { apply(m); } });
    var grip = document.createElement("div"); grip.className = "cmp-grip"; grip.setAttribute("role", "separator"); grip.setAttribute("aria-orientation", "horizontal");
    grip.title = "Drag to resize the message field; double-click resets it"; grip.appendChild(document.createElement("i"));
    box.insertBefore(grip, box.firstChild);
    var drag = null;
    grip.addEventListener("pointerdown", function (e) {
      e.preventDefault(); drag = { y: e.clientY, h: el.offsetHeight }; el.dataset.drag = "1"; grip.classList.add("drag");
      try { grip.setPointerCapture(e.pointerId); } catch (x) { /* ignore */ }
    });
    grip.addEventListener("pointermove", function (e) {
      if (!drag) { return; }
      var h = Math.max(base, Math.min(maxH(), drag.h + (drag.y - e.clientY)));
      apply(h);
    });
    function end() { if (!drag) { return; } drag = null; delete el.dataset.drag; grip.classList.remove("drag"); var m = parseInt(el.dataset.manual, 10) || 0; if (m) { UX.set(hk, String(m)); } else { UX.set(hk, ""); } }
    grip.addEventListener("pointerup", end); grip.addEventListener("pointercancel", end);
    grip.addEventListener("dblclick", function () { apply(0); UX.set(hk, ""); });

    // history of sent texts: the last 5 per key
    var idx = -1, draft = "";
    function load() { var k = o.hist ? o.hist() : ""; if (!k) { return []; } try { var a = JSON.parse(UX.get("ux_hist_" + k) || "[]"); return Array.isArray(a) ? a.filter(function (x) { return typeof x === "string"; }) : []; } catch (e) { return []; } }
    function show(v) { el.value = v; try { el.setSelectionRange(v.length, v.length); } catch (e) { /* ignore */ } if (o.grow) { o.grow(); } }
    el.addEventListener("input", function (e) { if (e.isTrusted !== false) { idx = -1; } });
    el.addEventListener("keydown", function (e) {
      if (e.isComposing || e.shiftKey || e.ctrlKey || e.altKey || e.metaKey || (e.key !== "ArrowUp" && e.key !== "ArrowDown")) { return; }
      var v = el.value, a = el.selectionStart, b = el.selectionEnd;
      if (a !== b) { return; }
      var h = load();
      if (e.key === "ArrowUp") {
        if (v && v.slice(0, a).indexOf("\n") !== -1) { return; }             // not on the first line: normal caret movement
        if (!h.length || idx + 1 >= h.length) { return; }
        e.preventDefault(); if (idx === -1) { draft = v; } idx++; show(h[idx]);
      } else {
        if (idx === -1) { return; }
        if (v && v.slice(a).indexOf("\n") !== -1) { return; }                // not on the last line
        e.preventDefault(); idx--; show(idx === -1 ? draft : h[idx]);
      }
    });
    return {
      push: function (text) {
        var k = o.hist ? o.hist() : ""; idx = -1; text = (text || "").replace(/\s+$/, ""); if (!k || !text.trim()) { return; }
        var h = load(); if (h[0] === text) { return; }
        h.unshift(text); UX.set("ux_hist_" + k, JSON.stringify(h.slice(0, 5)));
      },
      manual: function () { return !!el.dataset.manual; }
    };
  };

  // Copy text to the clipboard; the button shows a check mark for a moment. onFail(): called when copying is impossible.
  UX.copyText = function (text, btn, onFail) {
    function ok() { if (!btn) { return; } var old = btn.innerHTML; btn.textContent = "✓"; setTimeout(function () { btn.innerHTML = old; }, 1200); }
    function fail() { if (onFail) { onFail(); } }
    if (navigator.clipboard && navigator.clipboard.writeText) { navigator.clipboard.writeText(text).then(ok, fail); return; }
    var ta = document.createElement("textarea"); ta.value = text; ta.style.position = "fixed"; ta.style.opacity = "0"; document.body.appendChild(ta); ta.select();
    try { document.execCommand("copy"); ok(); } catch (e) { fail(); }
    ta.remove();
  };

  function selectionInside(card) {
    var sel = window.getSelection && window.getSelection();
    if (!sel || !sel.rangeCount || sel.isCollapsed) { return ""; }
    var r = sel.getRangeAt(0);
    if (!card.contains(r.commonAncestorContainer)) { return ""; }
    return sel.toString().trim();
  }
  UX.quoteSource = function (btn, card, full) {
    var held = "", heldAt = 0;
    // one tap fires pointerdown, touchstart and then (after the browser cleared the selection) an emulated mousedown: an empty later capture must not erase the first one
    function grab() { var s = selectionInside(card); if (s) { held = s; heldAt = Date.now(); } }
    ["pointerdown", "touchstart", "mousedown"].forEach(function (ev) { btn.addEventListener(ev, grab, { passive: true, capture: true }); });
    return function () { var s = (held && Date.now() - heldAt < 3000) ? held : selectionInside(card); held = ""; return s || full; };
  };

  // Put a quotation of a message into the message field. grow(): optional, resizes the field.
  UX.quoteInto = function (el, text, grow) {
    var q = String(text || "").split("\n").slice(0, 12).map(function (l) { return "> " + l; }).join("\n");
    el.value = q + "\n\n" + el.value;
    if (grow) { grow(); }
    el.focus();
    try { el.setSelectionRange(el.value.length, el.value.length); } catch (e) { /* ignore */ }
  };

  // Browser notification, only while the tab is hidden and the permission was granted.
  // key = the event (the same key never alerts twice, see Notify.once); type = the Notify switch it belongs to ("turn", "approvals", ...)
  UX.notify = function (title, body, key, type) {
    try { if (window.Notify && Notify.show) { Notify.show(type || "turn", title, body, key, location.pathname + location.search); } } catch (e) { /* ignore */ }
  };
  UX.askNotifyPermission = function () {
    try { if ("Notification" in window && Notification.permission === "default") { Notification.requestPermission(); } } catch (e) { /* ignore */ }
  };

  // Files pasted into a field or dropped on an element. o: {paste: element, drop: element, onFiles(arrayOfFiles)}
  UX.bindFileDrop = function (o) {
    if (o.paste) {
      o.paste.addEventListener("paste", function (e) {
        var fs = e.clipboardData && e.clipboardData.files;
        if (fs && fs.length) { e.preventDefault(); o.onFiles(Array.prototype.slice.call(fs)); }
      });
    }
    if (o.drop) {
      o.drop.addEventListener("dragover", function (e) {
        if (e.dataTransfer && Array.prototype.indexOf.call(e.dataTransfer.types || [], "Files") >= 0) { e.preventDefault(); e.dataTransfer.dropEffect = "copy"; }
      });
      o.drop.addEventListener("drop", function (e) {
        var fs = e.dataTransfer && e.dataTransfer.files;
        if (fs && fs.length) { e.preventDefault(); o.onFiles(Array.prototype.slice.call(fs)); }
      });
    }
  };

  // Attachment previews of the message field (shared by the main chat and the Claude page): an image gets a thumbnail with an x in the corner,
  // any other file a name chip with an x. files: array of File; box: container element; onRemove(index). Object URLs are freed on every redraw.
  UX.renderAttachPreview = function (box, files, onRemove) {
    (box._urls || []).forEach(function (u) { try { URL.revokeObjectURL(u); } catch (e) { /* ignore */ } });
    box._urls = []; box.textContent = "";
    files.forEach(function (f, i) {
      var isImg = f.type && f.type.indexOf("image/") === 0, c = document.createElement("div");
      var x = document.createElement("button"); x.type = "button"; x.className = "rm"; x.textContent = "✕"; x.title = "Remove"; x.setAttribute("aria-label", "Remove " + f.name);
      x.onclick = function (e) { e.stopPropagation(); onRemove(i); };
      if (isImg) {
        c.className = "pending-thumb";
        var url = URL.createObjectURL(f); box._urls.push(url);
        var im = document.createElement("img"); im.src = url; im.alt = f.name; im.title = f.name + " (" + Math.ceil(f.size / 1024) + " KB)";
        c.appendChild(im);
      } else {
        c.className = "pending-file";
        var n = document.createElement("span"); n.textContent = f.name; n.title = f.name + " (" + Math.ceil(f.size / 1024) + " KB)"; c.appendChild(n);
      }
      c.appendChild(x); box.appendChild(c);
    });
  };

  // The "show the microphone button" switch of the system settings (key shared by all pages).
  UX.micVisible = function () { return UX.get("ux_mic_visible") !== "0"; };

  // ---- Side panels by touch: a swipe from the left screen edge opens the left list, a swipe from the right edge opens the right panel, the reverse swipe closes an open one. ----
  // Works on every width and in focus mode; the page decides HOW a panel opens (overlay on a phone / in focus mode, docked column on a wide screen).
  // o: { left: P, right: P } with P = { el, isOpen(): bool, overlay(): bool (it covers the thread: a swipe anywhere closes it; else the swipe must start inside el), open(), close() }
  //    closeAll()  - closes every overlay (Esc and the backdrop use it);  overlayOpen(): bool - some overlay is open (Esc closes it first, ahead of focus mode's Esc)
  // Rules: starts within 24 px of the edge; mostly horizontal (|dx| > 2|dy|); 50 px, or 24 px at a flick (>= 0.6 px/ms). Not on a touch that starts in a dialog / the image viewer,
  // in an input, or (outside the edge zone) in a horizontally scrollable block (code, table, tab strip). Nothing is cancelled: all listeners are passive, vertical scrolling is untouched.
  // If Android's system back gesture takes the very edge, start the swipe a finger-width further in (the browser never sees that touch).
  UX.bindNavGestures = function (o) {
    var EDGE = 24, MIN = 50, FLICK_MIN = 24, FLICK_V = 0.6, g = null;
    // The page itself never pans sideways (a block that scrolls sideways does, it is its own scroll container) and a sideways overscroll does not go back / forward in the browser history
    // (touch screens on Windows / ChromeOS / iPad do that): otherwise an edge swipe would also drag or leave the page.
    var css = document.createElement("style"); css.textContent = "html { touch-action: pan-y pinch-zoom; } html, body { overscroll-behavior-x: none; }"; document.head.appendChild(css);
    function hscroll(el) {
      for (; el && el.nodeType === 1 && el !== document.body && el !== document.documentElement; el = el.parentElement) {
        if (el.scrollWidth > el.clientWidth + 2) { var ox = getComputedStyle(el).overflowX; if (ox === "auto" || ox === "scroll") { return true; } }
      }
      return false;
    }
    document.addEventListener("keydown", function (e) {
      if (e.key === "Escape" && !e.defaultPrevented && o.overlayOpen && o.overlayOpen()) { e.preventDefault(); o.closeAll(); }
    }, true);
    document.addEventListener("touchstart", function (e) {
      g = null;
      if (e.touches.length !== 1) { return; }
      if (window.visualViewport && window.visualViewport.scale > 1.05) { return; }                // pinch-zoomed page: the finger pans it
      var t = e.touches[0], el = e.target, vv = window.visualViewport, sx = t.clientX - (vv ? vv.offsetLeft : 0), W = vv ? vv.width : window.innerWidth;    // x on the screen, not in the (maybe wider) page
      if (el && el.closest && el.closest('[role="dialog"], #imgViewer, .con-modal-back, .slash-menu')) { return; }
      // a finger on a panel's width handle (.resizer, UX.bindResizer) is a resize, not a swipe: otherwise a leftward drag of the list's handle would be read as
      // "swipe left = close the list" and the whole panel would vanish instead of stopping at the minimal strip (32 px, UX.bindResizer opts.min).
      if (el && el.closest && el.closest(".resizer")) { return; }
      var edge = sx <= EDGE ? "l" : (sx >= W - EDGE ? "r" : "");
      if (!edge && el && el.closest && el.closest("input, textarea, select, [contenteditable]")) { return; }
      g = { x: sx, y: t.clientY, t: Date.now(), edge: edge, target: el, hs: edge ? false : hscroll(el), done: false };
    }, { passive: true });
    document.addEventListener("touchmove", function (e) {
      if (!g || g.done || g.hs || e.touches.length !== 1 || UX.dragActive) { return; }       // UX.dragActive: a long-press drag in the group list (ui/dnd.js) is not a swipe
      var t = e.touches[0], vv = window.visualViewport, dx = t.clientX - (vv ? vv.offsetLeft : 0) - g.x, dy = t.clientY - g.y, adx = Math.abs(dx), ady = Math.abs(dy);
      if (ady > 20 && adx <= 2 * ady) { g.done = true; return; }                                 // a vertical scroll: never turns into a swipe
      if (adx <= 2 * ady) { return; }
      var dt = Math.max(1, Date.now() - g.t);
      if (!(adx >= MIN || (adx >= FLICK_MIN && adx / dt >= FLICK_V))) { return; }
      g.done = true;
      var L = o.left, R = o.right, inside = function (P) { return P.overlay() || (P.el && P.el.contains(g.target)); };
      if (dx > 0) {
        if (R && R.isOpen() && inside(R)) { R.close(); }
        else if (L && g.edge === "l" && !L.isOpen()) { L.open(); }
      } else {
        if (L && L.isOpen() && inside(L)) { L.close(); }
        else if (R && g.edge === "r" && !R.isOpen()) { R.open(); }
      }
    }, { passive: true });
    document.addEventListener("touchend", function () { g = null; }, { passive: true });
    document.addEventListener("touchcancel", function () { g = null; }, { passive: true });
  };

  // ---- Resizable side panel (width remembered, double click = default). opts: {min, max, def, key, side: "left"|"right", cssVar} ----
  // side "left" = the panel is on the left edge of the window (handle on its right edge); "right" = the handle is on its left edge.
  UX.bindResizer = function (handle, panel, opts) {
    var cssVar = opts.cssVar || "--sidebar-w", fromRight = opts.side === "right";
    function clamp(px) { var max = typeof opts.max === "function" ? opts.max() : opts.max; return Math.max(opts.min, Math.min(max, Math.round(px))); }
    function apply(px) { document.documentElement.style.setProperty(cssVar, clamp(px) + "px"); if (opts.onwidth) { opts.onwidth(clamp(px)); } }
    function fromPointer(e) { var r = panel.getBoundingClientRect(); return fromRight ? r.right - e.clientX : e.clientX - r.left; }
    var saved = parseInt(UX.get(opts.key), 10); if (saved) { apply(saved); }
    handle.addEventListener("pointerdown", function (e) { e.preventDefault(); handle.setPointerCapture(e.pointerId); handle.classList.add("drag"); document.body.style.userSelect = "none"; });
    handle.addEventListener("pointermove", function (e) { if (handle.hasPointerCapture(e.pointerId)) { apply(fromPointer(e)); } });
    function done(e) {
      if (handle.hasPointerCapture(e.pointerId)) { handle.releasePointerCapture(e.pointerId); }
      handle.classList.remove("drag"); document.body.style.userSelect = "";
      UX.set(opts.key, String(Math.round(panel.getBoundingClientRect().width)));
    }
    handle.addEventListener("pointerup", done); handle.addEventListener("pointercancel", done);
    handle.addEventListener("dblclick", function () { apply(opts.def); UX.set(opts.key, String(opts.def)); });
    window.addEventListener("resize", function () { var w = panel.getBoundingClientRect().width; if (w > 0) { apply(w); } });   // a hidden panel keeps its width
  };
})();
