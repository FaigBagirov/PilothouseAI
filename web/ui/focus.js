/* Focus mode and PWA helper of the Claude page (/claude/live; served at /ui/focus.js, loaded in the page head).
   Focus mode: a button at the right end of the top bar hides the bars (top bar, banners, side lists; on the Claude page the session header with the model selector stays) so that mostly the thread and the composer stay,
   and asks the browser for full screen (hides Android Chrome's address bar). A small semi-transparent button at the top right and Esc bring everything back;
   leaving full screen with a system gesture also restores the bars. The state is remembered per page and per device.
   Peek: in focus mode a clear two-finger swipe DOWN (common translation, the finger distance hardly changes) shows only the top bar as an overlay; it hides again by a two-finger swipe up, a tap outside it, Esc or after 8 s without use.
   Phone (Claude page, viewport <= 700 px, the same breakpoint as the compact phone layout of claude_live.html; PC and tablets unchanged): in focus mode the session header is hidden too (more room for the thread).
   The two-finger swipe down shows ONE overlay panel: the top bar with a small arrow tab (down arrow) at its bottom edge; a tap on the arrow extends the same panel downwards with the session header (name, context bar, state, model / effort / permission selects),
   the arrow turns up; another tap gives the bar alone again. Swipe up, a tap outside and Esc close the whole panel; the 8 s auto-hide does not run while the panel is extended.
   While the two-finger swipe is a vertical swipe the thread does not scroll (touchmove is cancelled; the scroll position is restored as a fallback); pinch and one-finger scroll are untouched.
   Claude page: while focus mode is on, the title of the top bar ("Claude sessions") shows the open session's name (and its context size when the page has a context indicator), so the peek overlay says which session it is; no session open = the original title.
   PWA: registers the service worker (/sw.js, same one as Web Push) so the page can be added to the Home screen next to /manifest.webmanifest. */
(function () {
  "use strict";
  var isClaude = !!document.querySelector(".topbar") || /^\/claude\//.test(location.pathname);
  var PAGE = isClaude ? "claude" : "chat", KEY = "ux_focus_" + PAGE;
  // what is hidden: the bars; the thread, the composer, approval cards and the send error stay
  var HIDE = isClaude
    ? ".topbar, #forkBanner, #branchBanner, #bgTasks, #conBar, #panel, #subPanel"
    : "#topbar, #settingsPanel, #sidebar, #rightPanel, #navBackdrop";
  var fsEntered = false, on = false, peeking = false, ext = false, peekT = 0;
  // "Phone" = narrow window (the 700 px breakpoint of claude_live.html) OR a touch-only device: no hover and a coarse primary pointer (CSS Media Queries 4, "hover: none" + "pointer: coarse").
  // Basis: a phone in landscape is wider than 700 px but has no hover; a PC with a mouse, or a touchscreen PC with a mouse, reports hover: hover and keeps the desktop layout.
  var PHONE_MQ = "(max-width: 700px), (hover: none) and (pointer: coarse)";
  function isPhone() { return isClaude && !!window.matchMedia && window.matchMedia(PHONE_MQ).matches; }
  var FB_TITLE = "Focus mode: hide the bars, keep the thread and the composer (Esc brings them back)";
  var BAR = isClaude ? ".topbar" : "#topbar";

  var css = document.createElement("style");
  css.textContent =
    HIDE.split(",").map(function (s) { return "html.focus-on " + s.trim(); }).join(", ") + " { display: none !important; }" +
    "html.focus-on #app { height: 100vh; height: 100dvh; }" +
    (isClaude ? "html.focus-on .head { padding-right: max(56px, calc(env(safe-area-inset-right) + 52px)); }" : "") +     // the session header stays (with the model selector); room for the round button at the top right
    "html.focus-on.focus-peek " + BAR + " { display: flex !important; position: fixed; top: 0; left: 0; right: 0; z-index: 92; padding-top: max(8px, env(safe-area-inset-top)); box-shadow: 0 4px 14px rgba(0,0,0,.5); }" +
    "html.focus-on.focus-peek #focusRestore { display: none; }" +
    (isClaude ? "#focusMenuTab { display: none; position: fixed; z-index: 93; left: 50%; transform: translateX(-50%); top: 40px; width: 64px; height: 24px; padding: 0; align-items: center; justify-content: center;" +
      " background: #1a1b1e; color: #e6e6e6; border: 1px solid #3a3d42; border-top: 0; border-radius: 0 0 12px 12px; font-size: 13px; line-height: 1; cursor: pointer; }" +
      "@media " + PHONE_MQ + " { html.focus-on .head { display: none !important; }" +
      " html.focus-on.focus-peek.focus-ext .head { display: flex !important; position: fixed; top: var(--fm-top, 40px); left: 0; right: 0; z-index: 91; padding-right: 8px; box-shadow: 0 4px 14px rgba(0,0,0,.5); }" +
      " html.focus-on.focus-peek #focusMenuTab { display: flex; } }" : "") +
    "#focusBtn { padding: 6px 10px; line-height: 1; display: inline-flex; align-items: center; }" +
    "#focusBtn svg, #focusRestore svg { display: block; }" +
    "#focusRestore { display: none; position: fixed; z-index: 90; top: max(8px, env(safe-area-inset-top)); right: max(8px, env(safe-area-inset-right)); width: 38px; height: 38px;" +
    " padding: 0; align-items: center; justify-content: center; border-radius: 50%; opacity: .38; background: #1a1b1e; color: #e6e6e6; border: 1px solid #3a3d42; }" +
    "#focusRestore:hover, #focusRestore:focus-visible { opacity: .95; }" +
    "html.focus-on #focusRestore { display: inline-flex; }" +
    "@media (pointer: coarse) { #focusBtn { min-height: 44px; min-width: 44px; } #focusRestore { width: 44px; height: 44px; } }";
  document.head.appendChild(css);

  var IN = '<svg viewBox="0 0 16 16" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M2.5 6V2.5H6M10 2.5h3.5V6M13.5 10v3.5H10M6 13.5H2.5V10"/></svg>';
  var OUT = '<svg viewBox="0 0 16 16" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 2.5V6H2.5M13.5 6H10V2.5M10 13.5V10h3.5M2.5 10H6v3.5"/></svg>';

  function get() { try { return localStorage.getItem(KEY) === "1"; } catch (e) { return false; } }
  function put(v) { try { localStorage.setItem(KEY, v ? "1" : "0"); } catch (e) { /* ignore */ } }
  function inFs() { return !!(document.fullscreenElement || document.webkitFullscreenElement); }

  function apply(v) {
    on = v;
    document.documentElement.classList.toggle("focus-on", v);
    if (!v) { peek(false); }
    syncTitle();
    var b = document.getElementById("focusBtn");
    if (b) { b.setAttribute("aria-pressed", v ? "true" : "false"); }
    try { window.dispatchEvent(new Event("resize")); } catch (e) { /* ignore */ }
  }
  function peek(v) {                                  // show / hide the top bar as an overlay without leaving focus mode
    v = !!v && on;
    clearTimeout(peekT);
    if (v === peeking) { if (v) { peekT = setTimeout(autoHide, 8000); } return; }
    peeking = v;
    if (!v) { ext = false; }
    document.documentElement.classList.toggle("focus-peek", v);
    document.documentElement.classList.toggle("focus-ext", ext);
    layoutMenu();
    var b = document.getElementById("focusBtn");
    if (b) { b.title = v ? "Leave focus mode (Esc hides the bar only)" : FB_TITLE; b.setAttribute("aria-pressed", v ? "true" : "false"); b.innerHTML = v ? OUT : IN; }
    if (v) { peekT = setTimeout(autoHide, 8000); }
    try { window.dispatchEvent(new Event("resize")); } catch (e) { /* ignore */ }
  }
  function layoutMenu() {                             // phone: put the arrow tab at the bottom edge of the panel (the bar, or the bar plus the header)
    var tab = document.getElementById("focusMenuTab"), bar = document.querySelector(BAR), head = document.querySelector(".head");
    if (!tab || !bar) { return; }
    var barB = Math.round(bar.getBoundingClientRect().bottom);
    document.documentElement.style.setProperty("--fm-top", barB + "px");
    var bottom = barB;
    if (ext && head) { var hb = head.getBoundingClientRect().bottom; if (hb > bottom) { bottom = Math.round(hb); } }
    tab.style.top = bottom + "px";
    tab.textContent = ext ? "▲" : "▼";
    tab.setAttribute("aria-expanded", ext ? "true" : "false");
    tab.setAttribute("aria-label", ext ? "Hide the session header" : "Show the session header");
  }
  function setExt(v) {
    v = !!v && peeking && isPhone();
    ext = v;
    document.documentElement.classList.toggle("focus-ext", v);
    clearTimeout(peekT); if (peeking && !v) { peekT = setTimeout(autoHide, 8000); }       // no timer while extended (autoHide still refuses to hide if a stray one fires)
    layoutMenu();
    setTimeout(layoutMenu, 60);
    try { window.dispatchEvent(new Event("resize")); } catch (e) { /* ignore */ }
  }
  function autoHide() {                               // not while a menu of the bar is open or the focus is inside the bar
    var bar = document.querySelector(BAR);
    if (ext) { peekT = setTimeout(autoHide, 4000); return; }                // the extended phone panel (session header, selects) stays until closed
    if (bar && (bar.contains(document.activeElement) && document.activeElement !== document.body || bar.querySelector(".open"))) { peekT = setTimeout(autoHide, 4000); return; }
    peek(false);
  }
  (function () {                                      // orientation / window change: the device may stop being a "phone" while the panel is extended
    if (!isClaude || !window.matchMedia) { return; }
    var mq = window.matchMedia(PHONE_MQ), h = function () { if (!isPhone()) { setExt(false); } else { layoutMenu(); } };
    if (mq.addEventListener) { mq.addEventListener("change", h); } else if (mq.addListener) { mq.addListener(h); }
  })();
  function enterFs() {
    var el = document.documentElement, f = el.requestFullscreen || el.webkitRequestFullscreen;
    if (!f) { return; }
    try {
      var p = f.call(el);
      if (p && p.then) { p.then(function () { fsEntered = true; }, function () { /* refused (iOS, no gesture, embedded): the bars are hidden anyway */ }); }
      else { fsEntered = true; }
    } catch (e) { /* ignore */ }
  }
  function leaveFs() {
    fsEntered = false;
    if (!inFs()) { return; }
    var f = document.exitFullscreen || document.webkitExitFullscreen;
    try { var p = f && f.call(document); if (p && p.catch) { p.catch(function () { /* ignore */ }); } } catch (e) { /* ignore */ }
  }
  function set(v, gesture) {
    put(v); apply(v); if (!v) { pz = null; }
    if (v) { if (gesture) { enterFs(); } } else { leaveFs(); }
  }

  function build() {
    var bar = document.querySelector(BAR);
    if (bar && !document.getElementById("focusBtn")) {
      var b = document.createElement("button");
      b.id = "focusBtn"; b.type = "button"; b.className = isClaude ? "iconbtn" : "";
      b.title = FB_TITLE;
      b.setAttribute("aria-label", "Focus mode"); b.setAttribute("aria-pressed", "false"); b.innerHTML = IN;
      b.onclick = function () { set(!on, true); };         // while peeking (focus mode on) the button leaves focus mode
      var anchor = bar.querySelector(isClaude ? ".morewrap" : "#moreWrap");
      if (anchor) { bar.insertBefore(b, anchor); } else { bar.appendChild(b); }
    }
    if (!document.getElementById("focusRestore")) {
      var r = document.createElement("button");
      r.id = "focusRestore"; r.type = "button"; r.title = "Show the bars again (Esc)"; r.setAttribute("aria-label", "Leave focus mode"); r.innerHTML = OUT;
      r.onclick = function () { set(false, true); };
      document.body.appendChild(r);
    }
    if (isClaude && !document.getElementById("focusMenuTab")) {
      var t = document.createElement("button");
      t.id = "focusMenuTab"; t.type = "button"; t.textContent = "▼";
      t.onclick = function () { setExt(!ext); };
      document.body.appendChild(t);
      window.addEventListener("resize", function () { if (peeking) { layoutMenu(); } });
      if (window.ResizeObserver) { var ro = new ResizeObserver(function () { if (peeking) { layoutMenu(); } }); var hd = document.querySelector(".head"); if (hd) { ro.observe(hd); } if (bar) { ro.observe(bar); } }
    }
    apply(get());
    watchTitle();
  }

  document.addEventListener("fullscreenchange", function () {
    if (inFs()) { fsEntered = true; }
    else if (fsEntered && on) { fsEntered = false; put(false); apply(false); }       // left by a system gesture / the browser's own Esc: bars come back
  });
  document.addEventListener("webkitfullscreenchange", function () { document.dispatchEvent(new Event("fullscreenchange")); });
  document.addEventListener("keydown", function (e) {
    if (e.key !== "Escape" || !on || e.defaultPrevented) { return; }
    var t = e.target;
    if (t && t.closest && t.closest('[role="dialog"], [role="menu"]')) { return; }
    if (document.querySelector('[role="dialog"].open, #moreMenu.open, #modelPopover.open')) { return; }
    if (peeking) { peek(false); return; }
    set(false, true);
  });
  document.addEventListener("click", function (e) {            // a tap outside the peeking bar hides it
    if (!peeking) { return; }
    var bar = document.querySelector(BAR), head = ext ? document.querySelector(".head") : null, tab = document.getElementById("focusMenuTab");
    var inside = (bar && bar.contains(e.target)) || (head && head.contains(e.target)) || (tab && tab.contains(e.target));
    if (!inside && e.target.id !== "focusRestore") { peek(false); } else { peek(true); }
  }, true);
  // after a reload the bars stay hidden, but full screen needs a gesture: the first touch asks for it again (phones only)
  document.addEventListener("pointerdown", function once(e) {
    if (!on || inFs()) { document.removeEventListener("pointerdown", once); return; }
    if (e.pointerType === "touch") { enterFs(); }
    document.removeEventListener("pointerdown", once);
  });

  // Peek title (Claude page): the top bar's title shows "<session name> \u00b7 <context>" taken from the session header (#curName, #ctxInd), updated by a MutationObserver on the header (no extra polling).
  var titleEl = null, titleOrig = null, nameSp = null, ctxSp = null;
  function syncTitle() {
    if (!isClaude) { return; }
    if (!titleEl) { titleEl = document.querySelector(".topbar .title"); if (!titleEl) { return; } titleOrig = titleEl.textContent; }
    var nm = document.getElementById("curName"), name = nm ? nm.textContent.trim() : "", has = on && name && !nm.classList.contains("empty") && name !== "Select a session";
    if (!has) { if (nameSp) { titleEl.textContent = titleOrig; nameSp = ctxSp = null; titleEl.removeAttribute("title"); titleEl.style.display = titleEl.style.gap = titleEl.style.alignItems = ""; } return; }
    var ci = document.getElementById("ctxInd"), cf = ci && ci.classList.contains("on") ? ci.querySelector(".ctxfull") : null, ctx = cf ? cf.textContent.trim() : "";
    if (!nameSp) {
      titleEl.textContent = "";
      titleEl.style.display = "flex"; titleEl.style.gap = "6px"; titleEl.style.alignItems = "baseline";
      nameSp = document.createElement("span"); nameSp.style.cssText = "min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap";
      ctxSp = document.createElement("span"); ctxSp.style.cssText = "flex:0 0 auto;white-space:nowrap;font-size:.8em;opacity:.8";
      titleEl.appendChild(nameSp); titleEl.appendChild(ctxSp);
    }
    if (nameSp.textContent !== name) { nameSp.textContent = name; }
    if (ctxSp.textContent !== ctx) { ctxSp.textContent = ctx ? "\u00b7 " + ctx : ""; }
    titleEl.title = ctx ? name + " \u00b7 " + ctx : name;
  }
  function watchTitle() {
    if (!isClaude || !window.MutationObserver) { return; }
    var h = document.querySelector(".head");
    if (!h) { return; }
    new MutationObserver(syncTitle).observe(h, { subtree: true, childList: true, characterData: true, attributes: true, attributeFilter: ["class"] });
    syncTitle();
  }

  // Pinch zoom in focus mode (with or without the browser's full screen: after a reload full screen is refused until a tap, the bars are hidden anyway). The page never blocks it (viewport meta has no user-scalable=no; touch-action is "pan-y pinch-zoom"), but a browser may lock the page scale
  // while a page is in full screen (seen on Chrome Android). So, only in focus mode and only when the browser itself did NOT zoom
  // (visualViewport.scale unchanged), a two-finger pinch scales the thread (CSS zoom of the message blocks, 70%..300%, remembered per device).
  // One-finger touches and the edge swipes are untouched (the touchmove listener is non-passive only to cancel a vertical two-finger swipe; it ignores anything but exactly two touches).
  var ZKEY = "ux_focus_zoom", zoomCss = document.createElement("style"), pz = null;
  zoomCss.textContent = "html.focus-on #messages > *, html.focus-on #chat > * { zoom: var(--focus-zoom, 1); }";
  document.head.appendChild(zoomCss);
  function zget() { try { var v = parseFloat(localStorage.getItem(ZKEY)); return v >= 0.7 && v <= 3 ? v : 1; } catch (e) { return 1; } }
  var zlab = null, zlabT = 0;
  function zshow(v) {                                  // a short "150%" label: shows that the page zoom took the gesture
    if (!zlab) { zlab = document.createElement("div"); zlab.id = "focusZoomLabel"; zlab.style.cssText = "position:fixed;z-index:95;left:50%;top:14px;transform:translateX(-50%);padding:4px 12px;border-radius:14px;background:#1a1b1e;color:#e6e6e6;border:1px solid #3a3d42;font-size:13px;pointer-events:none;display:none"; document.body.appendChild(zlab); }
    zlab.textContent = Math.round(v * 100) + "%"; zlab.style.display = "block"; clearTimeout(zlabT); zlabT = setTimeout(function () { zlab.style.display = "none"; }, 1200);
  }
  function zset(v, save) {
    document.documentElement.style.setProperty("--focus-zoom", String(v));
    if (document.body && pz) { zshow(v); }
    if (save) { try { localStorage.setItem(ZKEY, String(v)); } catch (e) { /* ignore */ } }
  }
  function vvScale() { return window.visualViewport ? window.visualViewport.scale : 1; }
  function d2(t) { return Math.hypot(t[0].clientX - t[1].clientX, t[0].clientY - t[1].clientY); }
  function cy(t) { return (t[0].clientY + t[1].clientY) / 2; }
  var SWIPE = 56;                                       // px of common vertical travel of both fingers that makes a swipe
  document.addEventListener("touchstart", function (e) {
    if (e.touches.length === 2 && on) { var th = document.getElementById("messages") || document.getElementById("chat"); pz = { d0: d2(e.touches), y0: cy(e.touches), z0: zget(), v0: vvScale(), t0: Date.now(), th: th, st: th ? th.scrollTop : 0 }; } else if (e.touches.length !== 2) { pz = null; }
  }, { passive: true });
  document.addEventListener("touchmove", function (e) {
    if (!pz || e.touches.length !== 2) { return; }
    if (Math.abs(vvScale() - pz.v0) > 0.02) { zset(pz.z0, false); pz.native = true; return; }      // the browser zooms by itself: leave it
    var dy = cy(e.touches) - pz.y0, dd = Math.abs(d2(e.touches) - pz.d0);
    if (dd >= 40 && dd > Math.abs(dy)) { pz.pinch = true; }                                  // fingers clearly move apart / together: it is a pinch for good
    if (!pz.pinch && !pz.swipe && Math.abs(dy) >= SWIPE && dd <= Math.max(24, Math.abs(dy) * 0.4)) {       // both fingers travel together: a swipe, not a pinch
      pz.swipe = true; pz.z = 0; document.documentElement.style.setProperty("--focus-zoom", String(pz.z0)); if (zlab) { zlab.style.display = "none"; } peek(dy > 0);
    }
    if (pz.swipe || (!pz.pinch && Math.abs(dy) >= 10 && dd <= Math.max(12, Math.abs(dy) * 0.4))) {       // a vertical two-finger swipe (also the first part of it): the thread must not scroll
      if (e.cancelable) { e.preventDefault(); }
      if (pz.th && pz.th.scrollTop !== pz.st) { pz.th.scrollTop = pz.st; }                      // fallback if the browser had already started to scroll
      pz.vert = true;
    }
    if (pz.swipe) { return; }
    pz.moved = true; pz.z = Math.max(0.7, Math.min(3, Math.round(pz.z0 * d2(e.touches) / pz.d0 * 100) / 100)); zset(pz.z, false);
  }, { passive: false });
  function pzEnd(e) {
    if (pz && e.touches.length < 2) {
      if (pz.swipe) { if (pz.th && pz.th.scrollTop !== pz.st) { pz.th.scrollTop = pz.st; } }       // peek already handled; the zoom stays as it was; the thread stays where it was
      else if (!pz.native && pz.z) { zset(pz.z, true); }
      else if (!pz.native && !pz.moved && Date.now() - pz.t0 < 300 && pz.z0 !== 1) { pz.z = 1; zset(1, true); }       // a two-finger tap = back to 100%
      pz = null;
    }
  }
  document.addEventListener("touchend", pzEnd, { passive: true }); document.addEventListener("touchcancel", pzEnd, { passive: true });
  zset(zget(), false);
  window.Focus = window.Focus || {};

  if (document.readyState === "loading") { document.addEventListener("DOMContentLoaded", build); } else { build(); }
  if (get()) { document.documentElement.classList.add("focus-on"); on = true; }       // no flash of the bars while the page builds

  // PWA: the service worker makes the page installable (the same /sw.js that shows Web Push messages); failures are silent
  if ("serviceWorker" in navigator && window.isSecureContext) { try { navigator.serviceWorker.register("/sw.js", { scope: "/" }).catch(function () { /* ignore */ }); } catch (e) { /* ignore */ } }

  window.Focus = Object.assign(window.Focus || {}, { set: function (v) { set(!!v, true); }, isOn: function () { return on; }, peek: function (v) { peek(v); return peeking; }, isPeek: function () { return peeking; }, isExt: function () { return ext; }, ext: function (v) { setExt(v); return ext; }, zoom: function (v) { if (v) { zset(v, true); } return zget(); } });
})();
