/* Drag and drop for the group lists (served at /ui/dnd.js; used by /claude/live and the free chat): UX.dragSort(opts).
 *
 * The list is FLAT: group headers (opts.groupSel, each carries data-gid) followed by their rows (opts.itemSel, each carries data-sid).
 * A "block" = a header and the rows after it, up to the next header (or an element with data-dnd-stop, e.g. the archive heading).
 *   - drag a group header up / down -> opts.onGroupDrop(gid, { before: gid of the block after the slot | null, after: gid of the block before the slot | null })
 *   - drag a row onto a block (header or rows) -> opts.onItemDrop(sid, gid);  for a row drag the groups that have no rows on the list now
 *     appear as temporary drop headers (opts.allTargets()).
 * Mouse: press, move > 5 px, drop.  Touch: long-press 400 ms (light vibration), then move and release; a normal tap, a vertical scroll and the edge swipes
 * are untouched (the long press is cancelled by any move > 10 px before it fires).  Esc cancels.  A drop outside the list cancels.
 * While a drag is active UX.dragActive is true: the page must not re-render the list (opts.onActive(false) tells it to catch up).
 * opts: { list, groupSel, itemSel, ignoreSel, movableGroup(gid), disabled(), nameOf(kind, id), allTargets(), onGroupDrop, onItemDrop, onActive(bool), onKeyMove(gid, delta) }
 */
(function () {
  "use strict";
  var UX = window.UX = window.UX || {};
  UX.dragActive = false;

  var css = document.createElement("style");
  css.textContent = [
    ".dnd-list [data-sid], .dnd-list [data-gid] { -webkit-user-select: none; user-select: none; -webkit-touch-callout: none; }",
    "body.dnd-on, body.dnd-on * { cursor: grabbing !important; -webkit-user-select: none; user-select: none; }",
    ".dnd-src { opacity: .35; }",
    ".dnd-ghost { position: fixed; z-index: 400; pointer-events: none; opacity: .92; box-shadow: 0 6px 18px rgba(0,0,0,.55); border-radius: 6px; background: #2a3140; color: #e6e6e6; overflow: hidden; margin: 0 !important; }",
    ".dnd-line { position: fixed; z-index: 399; height: 3px; margin-top: -2px; border-radius: 2px; background: var(--accent, #4c8dff); box-shadow: 0 0 6px var(--accent, #4c8dff); pointer-events: none; display: none; }",
    ".dnd-over { outline: 2px solid var(--accent, #4c8dff); outline-offset: -2px; background: rgba(76,141,255,.20) !important; }",
    ".dnd-over-m { background: rgba(76,141,255,.10); }",
    ".dnd-temp { opacity: .85; border: 1px dashed var(--line2, #3a4150); font-weight: 400; }",
    ".dnd-live { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); white-space: nowrap; }"
  ].join("\n");
  document.head.appendChild(css);

  var live = null;
  UX.announce = function (text) {            // polite live-region message for screen readers
    if (!live) { live = document.createElement("div"); live.className = "dnd-live"; live.setAttribute("role", "status"); live.setAttribute("aria-live", "polite"); document.body.appendChild(live); }
    live.textContent = ""; setTimeout(function () { live.textContent = text; }, 30);
  };

  UX.dragSort = function (o) {
    var list = o.list, st = null, ghost = null, line = null, lastX = 0, lastY = 0, raf = 0, swallow = null;
    var EDGE_ZONE = 48, MAX_STEP = 18, MOUSE_SLOP = 5, TOUCH_SLOP = 10, HOLD_MS = 400;
    list.classList.add("dnd-list");

    // A drag clone (.dnd-ghost) or drop line (.dnd-line) left behind (a lost touchend, a re-render that removed the touched row, an exception) hung on the screen and could be
    // dragged by a finger. Every end path below calls finish(); this sweep is the safety net: with no drag running, anything of ours still in the document is stale and is removed.
    function sweepStale() {
      if (st && st.active) { return; }
      Array.prototype.forEach.call(document.querySelectorAll(".dnd-ghost, .dnd-line, .dnd-temp"), function (e) { e.remove(); });
      Array.prototype.forEach.call(document.querySelectorAll(".dnd-src"), function (e) { e.classList.remove("dnd-src"); e.removeAttribute("aria-grabbed"); });
      Array.prototype.forEach.call(list.querySelectorAll(".dnd-over, .dnd-over-m"), function (e) { e.classList.remove("dnd-over", "dnd-over-m"); });
      ghost = null; line = null; document.body.classList.remove("dnd-on");
      if (UX.dragActive) { UX.dragActive = false; if (o.onActive) { o.onActive(false); } }
    }
    function abortActive() { if (st) { if (st.active) { finish(false); } else { clearTimeout(st.timer); st = null; } } }

    function off() { return o.disabled && o.disabled(); }
    function candidate(t) {
      if (!t || !t.closest || off()) { return null; }
      if (o.ignoreSel && t.closest(o.ignoreSel)) { return null; }
      var it = t.closest(o.itemSel);
      if (it && list.contains(it) && it.dataset.sid) { return inBlock(it) ? { kind: "item", el: it, id: it.dataset.sid } : null; }
      var hd = t.closest(o.groupSel);
      if (hd && list.contains(hd) && hd.dataset.gid && (!o.movableGroup || o.movableGroup(hd.dataset.gid))) { return { kind: "group", el: hd, id: hd.dataset.gid }; }
      return null;
    }

    function inBlock(el) {        // a row after a data-dnd-stop element (archive) or before the first group header belongs to no group
      for (var p = el.previousElementSibling; p; p = p.previousElementSibling) {
        if (p.hasAttribute("data-dnd-stop")) { return false; }
        if (p.matches(o.groupSel) && p.dataset.gid) { return true; }
      }
      return false;
    }
    // ---- geometry: blocks of the flat list ----
    function blocks() {
      var out = [], cur = null;
      Array.prototype.forEach.call(list.children, function (el) {
        if (el.matches(o.groupSel) && el.dataset.gid) { cur = { gid: el.dataset.gid, head: el, els: [el] }; out.push(cur); }
        else if (el.hasAttribute("data-dnd-stop")) { cur = null; }
        else if (cur) { cur.els.push(el); }
      });
      out.forEach(function (b) {
        var first = b.head.getBoundingClientRect(), last = b.els[b.els.length - 1].getBoundingClientRect();
        b.top = first.top; b.bottom = last.bottom; b.left = first.left; b.right = first.right;
      });
      return out;
    }
    function ensureLine() { if (!line) { line = document.createElement("div"); line.className = "dnd-line"; document.body.appendChild(line); } return line; }
    function clearMarks() {
      Array.prototype.forEach.call(list.querySelectorAll(".dnd-over, .dnd-over-m"), function (e) { e.classList.remove("dnd-over", "dnd-over-m"); });
      if (line) { line.style.display = "none"; }
    }
    function srcBlockGid(bl) {
      for (var i = 0; i < bl.length; i++) { if (bl[i].els.indexOf(st.el) >= 0) { return bl[i].gid; } }
      return null;
    }

    // ---- target under the pointer ----
    function aim() {
      var lr = list.getBoundingClientRect(), bl = blocks();
      st.target = null; clearMarks();
      if (!bl.length || lastX < lr.left || lastX > lr.right || lastY < lr.top || lastY > lr.bottom) { return; }
      if (st.kind === "group") {
        var src = -1, i;
        for (i = 0; i < bl.length; i++) { if (bl[i].gid === st.id) { src = i; } }
        var best = -1, bd = 1e9, ys = [];
        for (i = 0; i <= bl.length; i++) {
          ys[i] = i === 0 ? bl[0].top : (i === bl.length ? bl[bl.length - 1].bottom : (bl[i - 1].bottom + bl[i].top) / 2);
          var d = Math.abs(lastY - ys[i]); if (d < bd) { bd = d; best = i; }
        }
        var noop = best === src || best === src + 1;
        st.target = { slot: best, noop: noop, before: best < bl.length ? bl[best].gid : null, after: best > 0 ? bl[best - 1].gid : null };
        if (!noop) {
          var ln = ensureLine(), y = Math.max(lr.top + 1, Math.min(lr.bottom - 1, ys[best]));
          ln.style.left = (lr.left + 4) + "px"; ln.style.width = Math.max(10, lr.width - 8) + "px"; ln.style.top = y + "px"; ln.style.display = "block";
        }
        st.pos = (src >= 0 && best > src) ? best : best + 1;      // 1-based position of the group after the move
        st.total = bl.length;
      } else {
        var hit = bl[0], j;
        for (j = 0; j < bl.length; j++) { if (lastY >= bl[j].top - 3) { hit = bl[j]; } }
        var same = srcBlockGid(bl) === hit.gid;
        st.target = { gid: hit.gid, noop: same };
        if (!same) { hit.head.classList.add("dnd-over"); hit.els.forEach(function (e) { if (e !== hit.head) { e.classList.add("dnd-over-m"); } }); }
      }
    }

    // ---- start / move / finish ----
    function begin(mode) {
      st.active = true; st.mode = mode; UX.dragActive = true;
      if (o.onActive) { o.onActive(true); }
      document.body.classList.add("dnd-on");
      try { window.getSelection().removeAllRanges(); } catch (e) {}
      var r = st.el.getBoundingClientRect();
      ghost = st.el.cloneNode(true); ghost.removeAttribute("id"); ghost.classList.add("dnd-ghost"); ghost.classList.remove("active", "dnd-src");
      ghost.style.width = r.width + "px"; ghost.style.left = r.left + "px"; ghost.style.top = r.top + "px";
      st.dx = st.x0 - r.left; st.dy = st.y0 - r.top;
      document.body.appendChild(ghost);
      st.el.classList.add("dnd-src"); st.el.setAttribute("aria-grabbed", "true");
      if (st.kind === "item" && o.allTargets) { addTemps(); }
      if (mode === "touch" && navigator.vibrate) { try { navigator.vibrate(15); } catch (e) {} }
      UX.announce((o.nameOf ? o.nameOf(st.kind, st.id) : "") + " picked up. Move to a place and release; Escape cancels.");
      lastX = st.x0; lastY = st.y0; aim(); loop();
    }
    function addTemps() {          // groups without rows on the list: drop targets too (in the page's group order)
      var all = o.allTargets() || [], present = {};
      Array.prototype.forEach.call(list.querySelectorAll(o.groupSel), function (h) { if (h.dataset.gid) { present[h.dataset.gid] = h; } });
      st.temps = [];
      all.forEach(function (g, i) {
        if (present[g.gid]) { return; }
        var h = document.createElement("div"); h.className = "ghead s-group s-ghead dnd-temp"; h.dataset.gid = g.gid; h.textContent = g.name + " (empty)";
        var next = null;
        for (var k = i + 1; k < all.length && !next; k++) { next = present[all[k].gid] || null; }
        if (next) { list.insertBefore(h, next); } else { var stop = list.querySelector("[data-dnd-stop]"); list.insertBefore(h, stop || null); }
        present[g.gid] = h; st.temps.push(h);
      });
    }
    function loop() {
      cancelAnimationFrame(raf);
      if (!st || !st.active) { return; }
      if (!st.el.isConnected) { finish(false); return; }          // the touched row was re-rendered away: its touchend would never reach the list
      var lr = list.getBoundingClientRect(), step = 0;
      if (lastX >= lr.left && lastX <= lr.right) {
        if (lastY < lr.top + EDGE_ZONE) { step = -Math.ceil(MAX_STEP * Math.min(1, (lr.top + EDGE_ZONE - lastY) / EDGE_ZONE)); }
        else if (lastY > lr.bottom - EDGE_ZONE) { step = Math.ceil(MAX_STEP * Math.min(1, (lastY - (lr.bottom - EDGE_ZONE)) / EDGE_ZONE)); }
      }
      if (step) { var before = list.scrollTop; list.scrollTop += step; if (list.scrollTop !== before) { aim(); } }
      raf = requestAnimationFrame(loop);
    }
    function move(x, y) {
      lastX = x; lastY = y;
      ghost.style.left = (x - st.dx) + "px"; ghost.style.top = (y - st.dy) + "px";
      aim();
    }
    function cleanup() {
      cancelAnimationFrame(raf); clearTimeout(st && st.timer);
      if (ghost) { ghost.remove(); ghost = null; }
      if (line) { line.remove(); line = null; }
      clearMarks();
      document.body.classList.remove("dnd-on");
      if (st) {
        st.el.classList.remove("dnd-src"); st.el.removeAttribute("aria-grabbed");
        (st.temps || []).forEach(function (h) { h.remove(); });
      }
      document.removeEventListener("mousemove", onMouseMove, true);
      document.removeEventListener("mouseup", onMouseUp, true);
      document.removeEventListener("selectstart", noSel, true);
      if (st && st.tgt) { st.tgt.removeEventListener("touchend", onTgtEnd); st.tgt.removeEventListener("touchcancel", onTgtCancel); }
    }
    function noSel(e) { e.preventDefault(); }
    function finish(commit) {
      var s = st; if (!s) { return; }
      var tg = s.target, was = s.active;
      cleanup(); st = null; UX.dragActive = false;
      if (was && commit && tg && !tg.noop) {
        if (s.kind === "group") {
          if (o.onGroupDrop) { o.onGroupDrop(s.id, { before: tg.before, after: tg.after }); }
          UX.announce((o.nameOf ? o.nameOf("group", s.id) : "Group") + " moved to position " + s.pos + " of " + s.total + ".");
        } else {
          if (o.onItemDrop) { o.onItemDrop(s.id, tg.gid); }
          UX.announce((o.nameOf ? o.nameOf("item", s.id) : "Item") + " moved to the group " + (o.nameOf ? o.nameOf("group", tg.gid) : "") + ".");
        }
      } else if (was) { UX.announce("Move cancelled."); }
      if (was && o.onActive) { o.onActive(false); }
    }

    // ---- mouse ----
    function onMouseMove(e) {
      if (!st || st.mode === "touch") { return; }
      if (!st.active) {
        if (!(e.buttons & 1)) { finish(false); return; }
        if (Math.abs(e.clientX - st.x0) + Math.abs(e.clientY - st.y0) < MOUSE_SLOP) { return; }
        document.addEventListener("selectstart", noSel, true);
        begin("mouse");
      }
      e.preventDefault(); move(e.clientX, e.clientY);
    }
    function onMouseUp(e) {
      if (!st || st.mode === "touch") { return; }
      var act = st.active;
      if (act) { move(e.clientX, e.clientY); swallowClick(); }
      finish(act);
    }
    function swallowClick() {          // the click that follows a drag must not open the session / toggle the group
      if (swallow) { return; }
      swallow = function (ev) { ev.stopPropagation(); ev.preventDefault(); };
      document.addEventListener("click", swallow, true);
      setTimeout(function () { document.removeEventListener("click", swallow, true); swallow = null; }, 60);
    }
    list.addEventListener("mousedown", function (e) {
      if (e.button !== 0 || st) { return; }
      sweepStale();
      if (e.sourceCapabilities && e.sourceCapabilities.firesTouchEvents) { return; }
      var c = candidate(e.target); if (!c) { return; }
      st = { kind: c.kind, id: c.id, el: c.el, x0: e.clientX, y0: e.clientY, active: false, mode: "mouse" };
      document.addEventListener("mousemove", onMouseMove, true);
      document.addEventListener("mouseup", onMouseUp, true);
    });

    // ---- touch: long press ----
    list.addEventListener("touchstart", function (e) {
      if (st) { abortActive(); }          // a new touch while a drag is still 'running' = its touchend was lost: end it (a 2nd finger also cancels), never keep a stale clone
      sweepStale();
      if (e.touches.length !== 1) { return; }
      var c = candidate(e.target); if (!c) { return; }
      var t = e.touches[0];
      st = { kind: c.kind, id: c.id, el: c.el, x0: t.clientX, y0: t.clientY, active: false, mode: "touch", tgt: e.target };
      e.target.addEventListener("touchend", onTgtEnd); e.target.addEventListener("touchcancel", onTgtCancel);      // the touch's own target gets the end even if the row left the list
      st.timer = setTimeout(function () { if (st && !st.active) { begin("touch"); } }, HOLD_MS);
    }, { passive: true });
    list.addEventListener("touchmove", function (e) {
      if (!st || st.mode !== "touch") { return; }
      if (e.touches.length !== 1) { if (st.active) { finish(false); } else { clearTimeout(st.timer); st = null; } return; }
      var t = e.touches[0];
      if (st.active) { if (e.cancelable) { e.preventDefault(); } move(t.clientX, t.clientY); return; }
      if (Math.abs(t.clientX - st.x0) + Math.abs(t.clientY - st.y0) > TOUCH_SLOP) { clearTimeout(st.timer); st = null; }     // it is a scroll / swipe, not a long press
    }, { passive: false });
    function touchEnd(e, commit) {
      if (!st || st.mode !== "touch") { return; }
      if (!st.active) { clearTimeout(st.timer); st = null; return; }
      try {
        if (commit) { var t = e.changedTouches && e.changedTouches[0]; if (t) { move(t.clientX, t.clientY); } if (e.cancelable) { e.preventDefault(); } swallowClick(); }
      } catch (err) { commit = false; throw err; }          // aim() / move() failed: the target is unknown, so cancel instead of dropping
      finally { finish(commit); }          // cleanup even if aim() / move() threw
    }
    function untgt(e) { var t = e.currentTarget; if (t) { t.removeEventListener("touchend", onTgtEnd); t.removeEventListener("touchcancel", onTgtCancel); } }     // a touch ends once: no listener outlives it (also when the drag never became active)
    function onTgtEnd(e) { untgt(e); touchEnd(e, true); }
    function onTgtCancel(e) { untgt(e); touchEnd(e, false); }
    ["pagehide", "blur"].forEach(function (n) { window.addEventListener(n, abortActive); });
    document.addEventListener("visibilitychange", function () { if (document.hidden) { abortActive(); } });
    list.addEventListener("touchend", function (e) { touchEnd(e, true); }, { passive: false });
    list.addEventListener("touchcancel", function (e) { touchEnd(e, false); }, { passive: false });
    list.addEventListener("contextmenu", function (e) { if (st) { e.preventDefault(); } });      // the long press must not open the browser's context menu

    // ---- keyboard: Esc cancels; Alt+Up / Alt+Down on a focused group header moves the group (same as the arrow buttons) ----
    window.addEventListener("keydown", function (e) {
      if (e.key === "Escape" && st && st.active) { e.preventDefault(); e.stopImmediatePropagation(); finish(false); }
    }, true);
    list.addEventListener("keydown", function (e) {
      if (!o.onKeyMove || !e.altKey || (e.key !== "ArrowUp" && e.key !== "ArrowDown")) { return; }
      var hd = e.target.closest && e.target.closest(o.groupSel);
      if (hd && hd === e.target && hd.dataset.gid && (!o.movableGroup || o.movableGroup(hd.dataset.gid))) { e.preventDefault(); o.onKeyMove(hd.dataset.gid, e.key === "ArrowUp" ? -1 : 1); }
    });
  };
})();
