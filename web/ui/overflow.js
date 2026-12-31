/* Top bar overflow for both pages (/claude/live and the free-models chat). Served at /ui/overflow.js.
   The top bar is ONE row that never wraps. Items that do not fit (measured with the real widths) are hidden in a fixed priority order and
   listed at the top of the page's "..." menu, followed by a separator; the buttons that must always be there (sidebar toggle, "+", panel button, the menu button)
   are never hidden. The menu entries keep the function and the state of the hidden element: a click goes to the real element, toggles show a check box,
   a disabled element gives a disabled entry, information-only items (dots, chips) give a text line.

   TopbarOverflow.init({
     bar:     the flex row,
     menu:    the dropdown that is opened by menuBtn (its first child group is managed here),
     menuBtn: the button that opens the menu,
     items:   [{ id: element id,            // looked up every time (the focus button is added later by focus.js)
                 prio: number,              // SMALLER = hidden EARLIER
                 label: string | function(el) -> string,   // default: aria-label, title, then the text
                 toggle: function(el) -> bool,             // shows a check box; default: aria-pressed when the element has it
                 info: true,                               // not clickable (a status dot / chip)
                 unlisted: true,                           // hidden when there is no room, but not repeated in the menu (shown elsewhere)
                 action: function(el),                     // default: el.click()
                 extra: [{ label, action }] }]             // more entries shown while the item is hidden
   }) -> { layout(), hidden(): [ids], listed(): [ids] }
   Keyboard: ArrowDown on the menu button opens the menu and focuses the first entry; Arrow keys / Home / End move between entries; Esc (closed by the
   page) puts the focus back on the menu button. */
(function () {
  "use strict";
  var CSS = ".ovf-hide{display:none !important}" +
    ".ovf-group{display:flex;flex-direction:column;gap:2px}" +
    ".ovf-sep{height:1px;background:var(--line2,#3a3d42);margin:4px 2px;flex:0 0 auto}" +
    ".ovf-group .ovf-info{opacity:.75;cursor:default}" +
    ".ovf-group button:disabled{opacity:.45}";
  var st = document.createElement("style");
  st.id = "ovfCss";
  st.textContent = CSS;
  document.head.appendChild(st);

  function visible(el) { return !!(el && el.getClientRects().length); }

  function init(o) {
    var bar = o.bar, menu = o.menu, btn = o.menuBtn, items = o.items || [];
    var hiddenIds = [], timer = 0, busy = false;

    function elOf(it) { return document.getElementById(it.id); }
    function labelOf(it, el) {
      var l = it.label;
      if (typeof l === "function") { l = l(el); }
      return String(l || el.getAttribute("aria-label") || el.title || el.textContent || it.id).replace(/\s+/g, " ").trim();
    }
    function isOn(it, el) {
      if (typeof it.toggle === "function") { return !!it.toggle(el); }
      if (el.hasAttribute("aria-pressed")) { return el.getAttribute("aria-pressed") === "true"; }
      return null;
    }

    // does anything in the row stick out to the right of the content box?
    function overflowing() {
      var br = bar.getBoundingClientRect(), cs = getComputedStyle(bar);
      var limit = br.right - (parseFloat(cs.paddingRight) || 0) + 0.5, right = 0;
      for (var i = 0; i < bar.children.length; i++) {
        var c = bar.children[i];
        if (!visible(c) || getComputedStyle(c).position === "absolute" || getComputedStyle(c).position === "fixed") { continue; }
        var r = c.getBoundingClientRect();
        if (r.right > right) { right = r.right; }
      }
      return right > limit;
    }

    function layout() {
      timer = 0;
      if (busy) { return; }
      busy = true;
      try {
        items.forEach(function (it) { var el = elOf(it); if (el) { el.classList.remove("ovf-hide"); } });
        hiddenIds = [];
        if (bar.getBoundingClientRect().width > 0) {
          var cands = items.filter(function (it) { return visible(elOf(it)); }).sort(function (a, b) { return a.prio - b.prio; });
          for (var i = 0; i < cands.length && overflowing(); i++) {
            elOf(cands[i]).classList.add("ovf-hide");
            hiddenIds.push(cands[i].id);
          }
        }
        paintMenu();
      } finally {
        busy = false;
        if (mo) { mo.takeRecords(); }        // our own class changes are not news
      }
    }
    function later() { if (timer) { return; } timer = 1; var run = function () { if (timer) { timer = 0; layout(); } }; requestAnimationFrame(run); setTimeout(run, 60); }     // (a hidden tab gets no animation frames: the timeout covers it)

    function entryOf(it, el) {
      var b = document.createElement("button");
      b.type = "button"; b.setAttribute("role", "menuitem"); b.setAttribute("data-ovf-for", it.id);
      var on = isOn(it, el), t = labelOf(it, el);
      b.textContent = (on === null ? "" : (on ? "☑ " : "☐ ")) + t;
      if (it.info) { b.className = "ovf-info"; b.setAttribute("aria-disabled", "true"); b.tabIndex = -1; return b; }
      if (el.disabled || el.getAttribute("aria-disabled") === "true") { b.disabled = true; return b; }
      b.onclick = function () {
        closeMenu();
        setTimeout(function () { if (it.action) { it.action(el); } else { el.click(); } }, 0);
      };
      return b;
    }
    function paintMenu() {
      var old = menu.querySelector(":scope > .ovf-group");
      var n = 0, g = document.createElement("div");
      g.className = "ovf-group"; g.setAttribute("role", "group"); g.setAttribute("aria-label", "More buttons");
      hiddenIds.forEach(function (id) {
        var it = items.filter(function (x) { return x.id === id; })[0], el = elOf(it);
        if (it.unlisted) { return; }
        g.appendChild(entryOf(it, el)); n++;
        (it.extra || []).forEach(function (x) {
          var b = document.createElement("button");
          b.type = "button"; b.setAttribute("role", "menuitem"); b.setAttribute("data-ovf-for", id + ":extra"); b.textContent = x.label;
          b.onclick = function () { closeMenu(); setTimeout(function () { x.action(); }, 0); };
          g.appendChild(b);
        });
      });
      var sig = Array.prototype.map.call(g.children, function (b) { return b.getAttribute("data-ovf-for") + "|" + b.textContent + "|" + b.disabled; }).join("\n");
      if (old && old.__sig === sig) { return; }      // nothing changed: keep the entries (and the keyboard focus that may sit on one)
      if (old) { old.remove(); }
      g.__sig = sig;
      if (n) {
        var sep = document.createElement("div");
        sep.className = "ovf-sep"; sep.setAttribute("role", "separator");
        g.appendChild(sep);
        menu.insertBefore(g, menu.firstChild);
      }
      btn.setAttribute("data-ovf-count", String(n));
    }
    function closeMenu() { menu.classList.remove("open"); btn.setAttribute("aria-expanded", "false"); }

    // ---- keyboard in the menu
    function entries() {
      return Array.prototype.filter.call(menu.querySelectorAll("button"), function (b) { return !b.disabled && b.tabIndex !== -1 && visible(b); });
    }
    function focusEntry(k) {
      var list = entries();
      if (!list.length) { return; }
      var i = list.indexOf(document.activeElement);
      list[k === "first" ? 0 : k === "last" ? list.length - 1 : (i + k + list.length) % list.length].focus();
    }
    menu.addEventListener("keydown", function (e) {
      if (e.key === "ArrowDown") { e.preventDefault(); focusEntry(document.activeElement && menu.contains(document.activeElement) ? 1 : "first"); }
      else if (e.key === "ArrowUp") { e.preventDefault(); focusEntry(-1); }
      else if (e.key === "Home") { e.preventDefault(); focusEntry("first"); }
      else if (e.key === "End") { e.preventDefault(); focusEntry("last"); }
      else if (e.key === "Escape") { closeMenu(); btn.focus(); }
    });
    btn.addEventListener("keydown", function (e) {
      if (e.key !== "ArrowDown") { return; }
      e.preventDefault();
      if (!menu.classList.contains("open")) { btn.click(); }
      setTimeout(function () { focusEntry("first"); }, 0);
    });

    // ---- triggers
    var mo = null;
    if (window.ResizeObserver) {
      var ro = new ResizeObserver(later);
      ro.observe(bar);
      items.forEach(function (it) { var el = elOf(it); if (el) { ro.observe(el); } });
    }
    window.addEventListener("resize", later);
    window.addEventListener("load", later);
    if (document.fonts && document.fonts.ready) { document.fonts.ready.then(later); }
    if (window.MutationObserver) {
      mo = new MutationObserver(function (recs) {
        if (!recs.some(function (r) { return !menu.contains(r.target); })) { return; }     // the menu opening / closing is not news
        items.forEach(function (it) { var el = elOf(it); if (el && !el.__ovfSeen && window.ResizeObserver) { el.__ovfSeen = true; ro.observe(el); } });
        later();
      });
      mo.observe(bar, { childList: true, subtree: true, characterData: true, attributes: true, attributeFilter: ["class", "style", "hidden", "disabled"] });
      // the entries show the state of the hidden element at the moment the menu opens
      new MutationObserver(function () { if (menu.classList.contains("open")) { paintMenu(); } }).observe(menu, { attributes: true, attributeFilter: ["class"] });
    }
    items.forEach(function (it) { var el = elOf(it); if (el) { el.__ovfSeen = true; } });
    layout();
    return {
      layout: layout,
      hidden: function () { return hiddenIds.slice(); },
      listed: function () { return Array.prototype.map.call(menu.querySelectorAll(":scope > .ovf-group > [data-ovf-for]"), function (b) { return b.getAttribute("data-ovf-for"); }); }
    };
  }
  window.TopbarOverflow = { init: init };
})();

/* Header text that stays selectable (both pages). The page re-writes its header on every poll; assigning textContent replaces the text node even when the text is the
   same, and that drops the user's selection (the session title could not be copied). Rules:
     - unchanged text is never written again;
     - while the user's selection starts inside `root`, or a pointer is down on it, a CHANGED text waits for the next poll.
   HeaderHold.setText(el, text, root) -> true when the element now shows `text`; HeaderHold.held(root) -> bool. */
(function () {
  "use strict";
  var down = null, downAt = 0;
  document.addEventListener("pointerdown", function (e) { down = e.target; downAt = Date.now(); }, true);
  ["pointerup", "pointercancel", "dragend"].forEach(function (t) { document.addEventListener(t, function () { down = null; }, true); });
  window.addEventListener("blur", function () { down = null; });
  function held(root) {
    if (!root) { return false; }
    if (down && Date.now() - downAt < 20000 && root.contains(down)) { return true; }
    var s = document.getSelection ? document.getSelection() : null;
    return !!(s && !s.isCollapsed && s.anchorNode && root.contains(s.anchorNode));
  }
  function setText(el, text, root) {
    if (!el || el.textContent === text) { return true; }
    if (held(root || el)) { return false; }
    el.textContent = text;
    return true;
  }
  window.HeaderHold = { held: held, setText: setText };
})();
