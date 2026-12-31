/* Close cross of the /fs pages (error, folder list, .md viewer): on a desktop browser a page that is the first page of its own tab closes
   the tab; on a phone or in an installed app window it never calls window.close() (that would close the whole app) and goes back to the
   interface instead. The element is #fsClose (link) or #mdClose (button); its href, when present, is the fallback target. */
(function () {
  "use strict";
  var b = document.getElementById("fsClose") || document.getElementById("mdClose");
  if (!b) { return; }
  var OWN = history.length === 1, APP = false;   // an in-page variable: it cannot outlive its page
  try {
    APP = /Android/i.test(navigator.userAgent) || navigator.standalone === true;
    if (!APP && window.matchMedia) {
      var M = ["standalone", "minimal-ui", "fullscreen"];
      for (var i = 0; i < M.length; i++) { if (matchMedia("(display-mode: " + M[i] + ")").matches) { APP = true; } }
    }
  } catch (x) { /* keep the desktop behaviour */ }
  var own = function () { return OWN && !APP; };
  b.addEventListener("click", function (e) {
    e.preventDefault();
    var target = b.getAttribute("href") || "/claude/live";
    var k = function () { return location.pathname + location.search; };   // the page = path + query; a dropped #anchor is a same-document step
    var h = k(), left = false, n = 0;
    var go = function () { if (!left && k() === h) { location.replace(target); } };
    addEventListener("pagehide", function () { left = true; });
    addEventListener("popstate", function () { if (!left && k() === h && n < 50) { n++; history.back(); } });
    var back = function () {
      if (left || k() !== h) { return; }
      if (history.length > 1) { history.back(); setTimeout(go, 4000); } else { go(); }   // back did not leave the page within 4 s -> the interface
    };
    if (own()) { try { window.close(); } catch (x) { /* not allowed */ } setTimeout(back, 200); } else { back(); }
  });
})();
