/* A file link of ours (/fs/...) on a phone or in the installed app opens the file INSIDE the page, over the chat. No second window is opened,
 * so nothing can replace or end the app window. The Back gesture closes
 * the viewer (one history entry of its own). A PC browser tab is not touched: the link keeps target=_blank. Must be loaded before the page's own
 * script: its popstate listener has to run first. ES5. */
(function () {
  "use strict";
  var box = null, frame = null, nameEl = null, swallow = false, pushed = false;      // pushed: our history entry is on top

  function isApp() {                                       // the same rule as the close cross of a file page (ui/fsclose.js), plus iPhone
    try {
      if (/Android|iPhone|iPad|iPod/i.test(navigator.userAgent) || navigator.standalone === true) { return true; }
      var M = ["standalone", "minimal-ui", "fullscreen"], i;
      for (i = 0; window.matchMedia && i < M.length; i++) { if (window.matchMedia("(display-mode: " + M[i] + ")").matches) { return true; } }
    } catch (e) { /* an old browser: behaves like a PC tab */ }
    return false;
  }

  // the anchor's address when it is one of our file pages, else null (other sites, downloads, the allow-list and sandbox routes stay as they are)
  function fsUrl(a) {
    if (!a || !a.getAttribute("href") || a.hasAttribute("download")) { return null; }
    if (a.protocol + "//" + a.host !== location.protocol + "//" + location.host) { return null; }
    var p = a.pathname.charAt(0) === "/" ? a.pathname : "/" + a.pathname;
    return p === "/fs" || p.indexOf("/fs/") === 0 ? p + a.search + a.hash : null;
  }

  // view=1: the server answers as for a tab (bar, Raw, Run scripts), although the request comes from a frame
  function viewUrl(u) {
    var h = u.indexOf("#"), hash = h < 0 ? "" : u.slice(h), s = h < 0 ? u : u.slice(0, h);
    return /[?&](raw|run|view)=/.test(s) ? u : s + (s.indexOf("?") < 0 ? "?" : "&") + "view=1" + hash;
  }

  function label(u) {
    var p = u.split("#")[0].split("?")[0].replace(/\/+$/, "").split("/").pop() || "Files";
    try { return decodeURIComponent(p); } catch (e) { return p; }
  }

  function link(e) {
    if (e.defaultPrevented || e.button > 0 || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) { return null; }
    var t = e.target;
    while (t && t.nodeName !== "A") { t = t.parentNode; }
    return t || null;
  }

  // inside the viewer: the file page's own cross is hidden (ours is above it), its links to our files stay in the viewer
  function adopt() {
    var doc;
    try { doc = frame.contentDocument; } catch (e) { return; }           // another site was opened in the frame: nothing to adopt
    if (!doc || !doc.documentElement) { return; }
    var st = doc.createElement("style");
    st.textContent = ".fsclose{display:none !important}.bar{padding-right:16px !important}h1{margin-right:0 !important}";
    (doc.head || doc.documentElement).appendChild(st);
    doc.addEventListener("click", function (e) {
      var a = link(e), u = a && fsUrl(a);
      if (!u) { return; }                                                // other sites: as before; "#line" of the same page: the browser's own step
      if (a.getAttribute("href").charAt(0) === "#") { return; }
      e.preventDefault();
      nameEl.textContent = label(u);
      frame.contentWindow.location.replace(viewUrl(u));                  // replace: one Back closes the viewer, however many files were read in it
    }, true);
  }

  function drop() {
    if (!box) { return; }
    box.parentNode.removeChild(box);                                     // removing the frame also drops the history steps made inside it
    box = frame = nameEl = null;
  }

  function close() {
    drop();
    if (pushed) { pushed = false; swallow = true; history.back(); }
  }

  function open(u) {
    if (box) { return; }                                                 // a double tap: one viewer
    box = document.createElement("div"); box.id = "fsView"; box.setAttribute("role", "dialog"); box.setAttribute("aria-label", "File " + label(u));
    box.style.cssText = "position:fixed;left:0;top:0;right:0;bottom:0;z-index:2147483600;display:flex;flex-direction:column;background:#14161a";
    var bar = document.createElement("div");
    bar.style.cssText = "display:flex;align-items:center;gap:8px;padding:2px 6px 2px 12px;border-bottom:1px solid #2a2e35;color:#8a919c;font:13px system-ui,sans-serif;flex:0 0 auto";
    nameEl = document.createElement("span"); nameEl.textContent = label(u);
    nameEl.style.cssText = "flex:1 1 auto;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap";
    var x = document.createElement("button"); x.type = "button"; x.id = "fsViewClose"; x.title = "Close"; x.setAttribute("aria-label", "Close the file"); x.textContent = "✕";
    x.style.cssText = "flex:0 0 auto;width:44px;height:44px;border:0;border-radius:8px;background:rgba(255,255,255,.12);color:#fff;font-size:18px;line-height:1;cursor:pointer";
    x.onclick = close;
    bar.appendChild(nameEl); bar.appendChild(x);
    frame = document.createElement("iframe"); frame.title = "File";
    frame.style.cssText = "flex:1 1 auto;width:100%;min-height:0;border:0;background:#14161a";
    frame.onload = adopt;
    frame.src = viewUrl(u);
    box.appendChild(bar); box.appendChild(frame);
    history.pushState({ fsView: 1 }, "", location.href); pushed = true;
    document.body.appendChild(box);
    x.focus({ preventScroll: true });
  }

  document.addEventListener("click", function (e) {
    var a = link(e), u = a && fsUrl(a);
    if (!u || !isApp()) { return; }
    e.preventDefault(); e.stopPropagation();
    open(u);
  }, true);

  // the pages have their own popstate (Back / Forward between chats): a step that only opens or closes the viewer must not reach it
  window.addEventListener("popstate", function (e) {
    if (swallow) { swallow = false; e.stopImmediatePropagation(); return; }
    if (box) { pushed = false; drop(); e.stopImmediatePropagation(); }
  });
})();
