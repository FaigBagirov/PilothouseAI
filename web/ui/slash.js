/* Slash-command menu of the message field (served at /ui/slash.js): used by /claude/live and the main chat.
   UX.bindSlash({ el, key(), load(), ui(cmd, args) }) -> { handle(text), reload() }
     el      the textarea; the menu opens while the text is "/" + letters (no space yet)
     key()   string that changes with the session/chat: the list is cached per key (30 s)
     load()  Promise of [{name, desc, kind: "send"|"ui"|"na", ui, hint, source}]
     ui()    runs a command that the page maps to an interface action; returns true when it was done (the field is then cleared)
   Keys: Up/Down move, Enter or Tab choose (Enter sends when the text already is exactly the highlighted command), Esc closes.
   Touch/mouse: tap an entry. Greyed entries (kind "na") cannot be chosen; their hint says why.
   handle(text) is called by the page's send(): true = the text was a command that was handled here (mapped, or not available) and must not be sent. */
(function () {
  "use strict";
  var UX = window.UX = window.UX || {};
  var CSS = ".slash-menu{position:absolute;left:8px;right:8px;bottom:calc(100% + 4px);max-height:min(42vh,340px);overflow-y:auto;z-index:30;background:#202226;border:1px solid #3a3d42;border-radius:8px;box-shadow:0 -4px 18px rgba(0,0,0,.45);padding:4px;display:none}" +
    ".slash-menu.open{display:block}" +
    ".slash-menu .sl-head{padding:3px 8px 5px;font-size:11px;color:#8b8f98}" +
    ".slash-menu .sl-item{display:flex;align-items:baseline;gap:8px;padding:7px 8px;border-radius:6px;cursor:pointer;min-height:20px}" +
    ".slash-menu .sl-item.sel{background:#2f3a66}" +
    ".slash-menu .sl-item.na{opacity:.45;cursor:not-allowed}" +
    ".slash-menu .sl-n{font-weight:600;color:#e6e6e6;flex:0 0 auto;white-space:nowrap}" +
    ".slash-menu .sl-d{color:#9aa0aa;font-size:12.5px;flex:1 1 auto;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}" +
    ".slash-menu .sl-t{flex:0 0 auto;font-size:10.5px;color:#8b93b8;border:1px solid #3a3d52;border-radius:9px;padding:0 6px;white-space:nowrap}" +
    "@media (max-width:700px){.slash-menu{left:4px;right:4px;max-height:46vh}.slash-menu .sl-item{padding:11px 8px}.slash-menu .sl-d{font-size:12px}}";

  UX.bindSlash = function (o) {
    var el = o.el;
    if (!el || !el.parentNode) { return { handle: function () { return false; }, reload: function () {} }; }
    if (!document.getElementById("slashCss")) { var st = document.createElement("style"); st.id = "slashCss"; st.textContent = CSS; document.head.appendChild(st); }
    var box = el.parentNode;
    if (getComputedStyle(box).position === "static") { box.style.position = "relative"; }
    var menu = document.createElement("div");
    menu.className = "slash-menu"; menu.id = "slashMenu" + Math.random().toString(36).slice(2, 7); menu.setAttribute("role", "listbox"); menu.setAttribute("aria-label", "Slash commands");
    box.appendChild(menu);
    el.setAttribute("aria-controls", menu.id); el.setAttribute("aria-expanded", "false"); el.setAttribute("aria-autocomplete", "list");
    var cache = { key: null, at: 0, list: [], busy: false }, shown = [], sel = 0, closedFor = null;

    function ensure() {
      var k = o.key ? o.key() : "";
      if (cache.key === k && Date.now() - cache.at < 30000) { return Promise.resolve(cache.list); }
      if (cache.busy) { return Promise.resolve(cache.list); }
      cache.busy = true;
      return Promise.resolve(o.load()).then(function (l) { cache = { key: k, at: Date.now(), list: Array.isArray(l) ? l : [], busy: false }; return cache.list; },
        function () { cache.busy = false; cache.key = k; cache.at = Date.now() - 20000; return cache.list; });
    }
    function find(name) {
      name = name.toLowerCase();
      for (var i = 0; i < cache.list.length; i++) { if (cache.list[i].name.toLowerCase() === name) { return cache.list[i]; } }
      return null;
    }
    function filter(q) {
      q = q.toLowerCase();
      var a = [], b = [], c = [];
      cache.list.forEach(function (x) {
        var n = x.name.toLowerCase();
        if (!q || n.indexOf(q) === 0) { a.push(x); } else if (n.indexOf(q) > 0) { b.push(x); } else if ((x.desc || "").toLowerCase().indexOf(q) !== -1) { c.push(x); }
      });
      if (q) { a.sort(function (x, y) { return (x.name.toLowerCase() === q ? 0 : 1) - (y.name.toLowerCase() === q ? 0 : 1); }); }
      return a.concat(b, c);
    }
    function close() { menu.classList.remove("open"); menu.textContent = ""; shown = []; el.setAttribute("aria-expanded", "false"); el.removeAttribute("aria-activedescendant"); }
    function isOpen() { return menu.classList.contains("open"); }
    function mark() {
      Array.prototype.forEach.call(menu.querySelectorAll(".sl-item"), function (n, i) {
        var on = i === sel; n.classList.toggle("sel", on); n.setAttribute("aria-selected", on ? "true" : "false");
        if (on) { el.setAttribute("aria-activedescendant", n.id); var t = n.offsetTop, h = n.offsetHeight; if (t < menu.scrollTop + 22) { menu.scrollTop = Math.max(0, t - 22); } else if (t + h > menu.scrollTop + menu.clientHeight) { menu.scrollTop = t + h - menu.clientHeight; } }
      });
    }
    function pick(c) {
      if (!c) { return; }
      if (c.kind === "na") { if (UX.toast) { UX.toast("/" + c.name + ": " + (c.hint || "not available in the web interface")); } return; }
      el.value = "/" + c.name + " "; closedFor = el.value;
      try { el.setSelectionRange(el.value.length, el.value.length); } catch (e) { /* ignore */ }
      close(); el.dispatchEvent(new Event("input", { bubbles: true })); el.focus();
    }
    function render() {
      menu.textContent = "";
      if (!shown.length) { var e = document.createElement("div"); e.className = "sl-head"; e.textContent = cache.list.length ? "No such command. It will be sent as plain text." : "No commands known for this session yet."; menu.appendChild(e); return; }
      var h = document.createElement("div"); h.className = "sl-head"; h.textContent = "Commands — ↑↓ choose, Enter / Tab insert, Esc close"; menu.appendChild(h);
      shown.slice(0, 80).forEach(function (c, i) {
        var n = document.createElement("div"); n.className = "sl-item" + (c.kind === "na" ? " na" : ""); n.id = menu.id + "_" + i; n.setAttribute("role", "option");
        if (c.kind === "na") { n.setAttribute("aria-disabled", "true"); n.title = c.hint || "not available in the web interface"; }
        var a = document.createElement("span"); a.className = "sl-n"; a.textContent = "/" + c.name; n.appendChild(a);
        var d = document.createElement("span"); d.className = "sl-d"; d.textContent = c.kind === "na" ? (c.hint || "not available in the web interface") : (c.desc || ""); if (d.textContent) { d.title = d.textContent; } n.appendChild(d);
        var tag = c.kind === "ui" ? "interface" : (c.source && c.source !== "built-in" ? c.source : "");
        if (tag) { var t = document.createElement("span"); t.className = "sl-t"; t.textContent = tag; n.appendChild(t); }
        n.addEventListener("pointerdown", function (ev) { ev.preventDefault(); });          // keep the focus (and the phone keyboard) in the field
        n.addEventListener("click", function (ev) { ev.preventDefault(); pick(c); });
        n.addEventListener("pointermove", function () { if (sel !== i) { sel = i; mark(); } });
        menu.appendChild(n);
      });
      sel = Math.min(sel, shown.length - 1); mark();
    }
    function update() {
      var v = el.value, m = /^\/([^\s/]*)$/.exec(v);
      if (!m || v === closedFor) { if (!m) { closedFor = null; } close(); return; }
      var q = m[1], stamp = v;
      ensure().then(function () {
        if (el.value !== stamp) { return; }
        shown = filter(q); sel = 0; for (var k = 0; k < shown.length; k++) { if (shown[k].kind !== "na") { sel = k; break; } } menu.classList.add("open"); el.setAttribute("aria-expanded", "true"); render();
      });
    }
    el.addEventListener("input", function () { if (el.value !== closedFor) { closedFor = null; } update(); });
    el.addEventListener("blur", function () { setTimeout(function () { if (document.activeElement !== el) { close(); } }, 150); });
    el.addEventListener("keydown", function (e) {
      if (!isOpen() || e.isComposing) { return; }
      var k = e.key, cur = shown[sel];
      if (k === "ArrowDown" || k === "ArrowUp") {
        if (!shown.length) { return; }
        e.preventDefault(); e.stopImmediatePropagation();
        sel = (sel + (k === "ArrowDown" ? 1 : -1) + Math.min(shown.length, 80)) % Math.min(shown.length, 80); mark();
      } else if (k === "Escape") {
        e.preventDefault(); e.stopImmediatePropagation(); closedFor = el.value; close();
      } else if (k === "Tab" && !e.shiftKey && cur) {
        e.preventDefault(); e.stopImmediatePropagation(); pick(cur);
      } else if (k === "Enter" && !e.shiftKey && cur) {
        if (el.value.toLowerCase() === "/" + cur.name.toLowerCase()) { closedFor = el.value; close(); return; }     // already typed in full: let the page send it
        e.preventDefault(); e.stopImmediatePropagation(); pick(cur);
      }
    }, true);
    document.addEventListener("pointerdown", function (e) { if (isOpen() && !menu.contains(e.target) && e.target !== el) { close(); } });

    return {
      reload: function () { cache.at = 0; },
      handle: function (text) {
        var m = /^\/([^\s/]+)(?:\s+([\s\S]*))?$/.exec((text || "").trim());
        if (!m) { return false; }
        var c = find(m[1]);
        if (!c) { if (cache.list.length && UX.toast) { UX.toast("/" + m[1] + " is not a known command here: sent as plain text."); } return false; }
        if (c.kind === "na") { if (UX.toast) { UX.toast("/" + c.name + ": " + (c.hint || "not available in the web interface")); } return true; }
        if (c.kind === "ui") { var done = o.ui ? o.ui(c, (m[2] || "").trim()) : false; if (done) { el.value = ""; el.dispatchEvent(new Event("input", { bubbles: true })); close(); } return true; }
        return false;
      },
      ensure: ensure
    };
  };
})();
