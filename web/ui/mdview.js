/* The .md viewer page of /fs (fs_view.md_page): Formatted / Source / Raw, line numbers, close cross.
   The page holds no file text: this script fetches "?raw=1" (same origin, the login cookie) and renders it with the shared renderer of
   ui/common.js (UX.renderRich: createElement / textContent only), so raw HTML or <script> in the file is shown as text, never run.
   Line numbers: a per-browser choice (localStorage "mdview_ln"); drawn by CSS from data-ln / data-n, so they are not copied with the text. */
(function () {
  "use strict";
  var body = document.getElementById("mdBody");
  if (!body) { return; }
  var q = new URLSearchParams(location.search), mode = q.get("src") === "1" ? "src" : "fmt";
  var size = +body.getAttribute("data-size") || 0, max = +body.getAttribute("data-max") || 0;
  var lnBtn = document.getElementById("mdLn");
  function lnOn() { try { return localStorage.getItem("mdview_ln") === "1"; } catch (e) { return false; } }
  function el(tag, cls, text) { var x = document.createElement(tag); if (cls) { x.className = cls; } if (text != null) { x.textContent = text; } return x; }
  function note(text, link) {
    body.textContent = "";
    var n = el("div", "note", text);
    if (link) { n.appendChild(document.createTextNode(" ")); var a = el("a", "", "Open as text"); a.href = "?raw=1"; n.appendChild(a); }
    body.appendChild(n);
  }
  document.getElementById(mode === "src" ? "mdSrc" : "mdFmt").classList.add("on");

  var text = null;
  function paint() {
    if (text == null) { return; }
    var ln = lnOn();
    lnBtn.textContent = (ln ? "☑" : "☐") + " Line numbers";
    lnBtn.classList.toggle("on", ln);
    body.textContent = "";
    if (mode === "src") {
      var pre = el("pre", "src" + (ln ? " srcn" : ""));
      if (ln) {
        text.replace(/\r\n?/g, "\n").split("\n").forEach(function (l, k) { var s = el("span", "sl", l); s.setAttribute("data-n", String(k + 1)); s.id = "L" + (k + 1); pre.appendChild(s); });
      } else { pre.textContent = text; }
      body.appendChild(pre);
    } else {
      var doc = el("div", "doc" + (ln ? " wl" : ""));
      UX.renderRich(doc, text, { lines: ln });
      body.appendChild(doc);
    }
  }
  lnBtn.addEventListener("click", function () { try { localStorage.setItem("mdview_ln", lnOn() ? "0" : "1"); } catch (e) { /* not saved */ } paint(); });

  // The close cross (#mdClose) is handled by ui/fsclose.js, shared with the other /fs pages.

  if (mode === "fmt" && max && size > max) { note("This file is larger than " + Math.round(max / 1048576) + " MB and is not formatted.", true); return; }
  fetch("?raw=1", { credentials: "same-origin", cache: "no-cache" }).then(function (r) {
    if (!r.ok) { throw new Error("HTTP " + r.status); }
    return r.text();
  }).then(function (t) { text = t; paint(); }).catch(function (e) { note("Could not load the file: " + (e.message || e), true); });
})();
