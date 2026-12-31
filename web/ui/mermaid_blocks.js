/* Mermaid diagrams for the web pages (served at /ui/mermaid_blocks.js): window.MermaidBlocks.build(...) turns a ```mermaid code block into a Code/Diagram block;
   window.MermaidBlocks.enhance(root) does the same for the server-rendered blocks of the Markdown file viewer. Needs /ui/mermaid.min.js (loaded on demand). */
(function () {
  "use strict";
  // ---- Mermaid diagrams: a ```mermaid block is drawn as an SVG. The library is served locally (/ui/mermaid.min.js, pinned release) and loaded
  // only when such a block is shown. The SVG is cached by source, so a repaint (polling, thread deltas) draws it at once without rendering again; the Code/Diagram
  // choice is kept per source. A syntax error leaves the plain code block and one muted line under the header. securityLevel "strict": the SVG comes out sanitized.
  var MM = { svg: {}, err: {}, view: {}, pend: {}, lib: null, libFails: 0, q: Promise.resolve(), n: 0 };
  // Keys a diagram's own %%{init}%% directive must not change (the library default list plus everything that carries CSS, fonts, icon sources or the sanitiser settings).
  var MM_SECURE = ["secure", "securityLevel", "startOnLoad", "maxTextSize", "suppressErrorRendering", "maxEdges", "themeCSS", "fontFamily", "altFontFamily", "themeVariables",
    "fontSize", "theme", "look", "layout", "dompurifyConfig", "iconPacks", "iconPackNames", "loadExternalDiagramsAtStartup", "lazyLoadedDiagrams", "htmlLabels", "logLevel"];
  // ---- SECURITY NOTE. The protection that must stay is the page's Content-Security-Policy (img-src / connect-src / default-src closed to other hosts, form-action 'self'):
  // it is what really stops a request to an outside address. The source refusal (mmSourceProblem) and the SVG filter (mmCleanSvg) below are an EXTRA layer. They are strict
  // and simple on purpose, but they were bypassed in review (quoted keys, braces inside strings, CSS / JS escapes, unclosed url(), table background, input type=image), so
  // never rely on them alone and never remove or loosen the CSP because they exist.
  // ---- SVG filter: the drawn SVG must not make the browser fetch anything. A diagram text can put an external picture (an image-shaped node), a style with url(...) or @import,
  // or a link into the SVG, and the browser would request it at once (a way to send data out in the URL). Everything that can load a resource is removed here, before the SVG is
  // inserted. Plain string work, so it runs without a DOM.
  var MM_DROP_TAGS = /^(image|img|video|audio|source|track|iframe|frame|frameset|object|embed|applet|link|script|meta|base|picture|input|form|animate|set|animatemotion|animatetransform|feimage|portal|svg:image)$/i;
  var MM_DROP_ATTRS = /^(src|srcset|data|poster|action|formaction|background|ping|longdesc|manifest|codebase|archive|usemap|dynsrc|lowsrc|itemtype|profile|xml:base)$/i;
  function mmDecode(s) {
    return String(s).replace(/&#x([0-9a-f]+);?/gi, function (m, h) { return String.fromCharCode(parseInt(h, 16) || 32); }).replace(/&#(\d+);?/g, function (m, d) { return String.fromCharCode(parseInt(d, 10) || 32); })
      .replace(/&quot;/gi, '"').replace(/&apos;/gi, "'").replace(/&lt;/gi, "<").replace(/&gt;/gi, ">").replace(/&amp;/gi, "&");
  }
  function mmChar(h) { var n = parseInt(h, 16); return (n > 0 && n <= 0x10ffff) ? String.fromCodePoint(n) : " "; }
  function mmUnescape(s) {                           // for matching only: HTML entities (also doubled), JS escapes (\u0075, \u{75}, \x75), CSS escapes (\75, \75 ), any other \c -> c, comments and control characters gone
    var t = String(s), i;
    for (i = 0; i < 3; i++) { t = mmDecode(t); }
    t = t.replace(/\\u\{([0-9a-f]{1,6})\}|\\u([0-9a-f]{4})|\\x([0-9a-f]{2})/gi, function (m, a, b, c) { return mmChar(a || b || c); });
    t = t.replace(/\\([0-9a-f]{1,6})[ \t\n\r\f]?/gi, function (m, h) { return mmChar(h); }).replace(/\\([\s\S])/g, "$1");
    return t.replace(/\/\*[\s\S]*?\*\//g, "").replace(/[\u0000-\u0008\u000b\u000e-\u001f\u007f]/g, "");
  }
  function mmBadCss(c) {                             // one piece of CSS (a selector or one declaration): true when it could load a resource or hides what it does
    if (/\\/.test(c)) { return true; }                                                      // any backslash (CSS escape): dropped, never decoded and trusted
    var d = mmDecode(c).replace(/\/\*[\s\S]*?\*\//g, "");
    if (/@import|@namespace|image-set|cross-fade|expression\s*\(|javascript:/i.test(d)) { return true; }
    if (/(?:^|[^\w-])(?:-webkit-)?(?:image|element|src)\s*\(/i.test(d)) { return true; }
    if (/\(\s*["']?\s*(?:[a-z][a-z0-9+.-]*:)?\/\//i.test(d)) { return true; }                // a function whose argument is an absolute address
    return /url\s*\(/i.test(d.replace(/url\s*\(\s*(["']?)#[^)"'\s]+\1\s*\)/gi, ""));          // url() is allowed only as url(#id) with its closing bracket (an unclosed one is dropped)
  }
  function mmCss(css) {                              // CSS text: every piece (split at { } ;) that could load something is dropped; the rest stays
    return mmDecode(css).replace(/\/\*[\s\S]*?\*\//g, "").split(/([{};])/).map(function (c, i) { return (i % 2 === 0 && mmBadCss(c)) ? "" : c; }).join("");
  }
  function mmAttrs(tag) {                            // the attribute part of one start tag -> the same tag with unsafe attributes removed
    return tag.replace(/\s+([^\s"'<>\/=]+)(?:\s*=\s*("[^"]*"|'[^']*'|[^\s"'>]+))?/g, function (m, name, raw) {
      var low = name.toLowerCase(), v = raw === undefined ? "" : raw.replace(/^["']|["']$/g, "");
      if (low.indexOf("on") === 0 || MM_DROP_ATTRS.test(low)) { return ""; }
      var dv = mmDecode(v).replace(/[\u0000-\u0020\u007f]+/g, "");
      if (/(^|:)href$/.test(low) || low === "to" || low === "from" || low === "values" || low === "by") { return dv.charAt(0) === "#" ? m : ""; }
      if (low === "style") { return " style=\"" + mmCss(v).replace(/&/g, "&amp;").replace(/"/g, "&quot;").replace(/</g, "&lt;") + "\""; }
      if (/url\s*\(\s*["']?\s*[^#"'\s]|image-set|@import|expression\s*\(|javascript:/i.test(mmUnescape(v))) { return ""; }
      return m;
    });
  }
  function mmCleanSvg(svg) {
    var s = String(svg), out = "", pos = 0, re = /<(\/?)([A-Za-z][^\s>\/]*)((?:"[^"]*"|'[^']*'|[^'">])*)>|<!--[\s\S]*?-->|<!\[CDATA\[|\]\]>/g, m, style = false, skip = false;
    while ((m = re.exec(s)) !== null) {
      var txt = s.slice(pos, m.index); pos = re.lastIndex;
      if (skip) { txt = ""; }                                                                  // the body of <script> is dropped with its tag
      if (style) { txt = mmCss(txt).replace(/&/g, "&amp;").replace(/</g, "&lt;"); }            // text inside <style> (also between CDATA marks) is CSS
      out += txt;
      if (m[2] === undefined) { if (m[0].indexOf("<!--") !== 0) { out += m[0]; } continue; }          // comments dropped (conditional-comment tricks), CDATA marks kept
      style = false; skip = false;
      var name = m[2].replace(/^.*:/, ""), close = m[1] === "/";
      if (/^script$/i.test(name) && !close && !/\/\s*$/.test(m[3])) { skip = true; }
      if (MM_DROP_TAGS.test(name)) { out += close ? "</g>" : "<g" + (/\/\s*$/.test(m[3]) ? "/" : "") + ">"; continue; }      // a picture / loader becomes an empty group
      if (close) { out += m[0]; continue; }
      if (/^style$/i.test(name)) { style = !/\/\s*$/.test(m[3]); }
      out += "<" + m[2] + mmAttrs(m[3]) + ">";
    }
    var tail = s.slice(pos);
    return out + (style ? mmCss(tail) : tail);
  }
  // Source refusal (an extra layer, see the security note): the library itself loads a picture while it measures an image-shaped node, and a label may carry HTML, so a source
  // that could name a resource to load is refused before the library sees it ("" = fine). The source is unescaped first (entities, \u0075, \75, \r), then:
  //  - an @{...} shape block may not hold an img / image key, quoted or not, whatever the braces and strings around it (everything after the first "@{" is searched);
  //  - HTML tags: only a short allow-list without attributes; any other tag, comment or declaration refuses the source (<<interface>> style marks are not tags);
  //  - url( / @import / image-set( anywhere.
  var MM_TAGS_OK = /^(br|b|i|em|strong|sub|sup|u|s|code|span)$/;
  function mmSourceProblem(code) {
    var msg = "pictures and other external resources are not allowed in diagrams", s = mmUnescape(code).toLowerCase(), at = s.search(/@\s*\{/), re = /<\s*(\/?)\s*([a-z!?][^\s>\/]*)/g, m, rest;
    if (at >= 0 && /(?:^|[^a-z0-9_])(?:img|image)["']?\s*:/.test(s.slice(at))) { return msg; }
    if (/url\s*\(|@import|image-set\s*\(/.test(s)) { return msg; }
    s = s.replace(/<<[^<>\n]*>>/g, " ");
    while ((m = re.exec(s)) !== null) {
      rest = s.slice(re.lastIndex).split(">")[0];
      if (!MM_TAGS_OK.test(m[2]) || rest.replace(/[\s\/]/g, "") !== "") { return msg; }
    }
    return "";
  }
  function mmHash(s) { var h = 5381, i; for (i = 0; i < s.length; i++) { h = ((h * 33) ^ s.charCodeAt(i)) >>> 0; } return h + ":" + s.length; }
  function mmShort(e) { var m = String((e && e.message) || e || "unknown error").split("\n")[0].replace(/\s+/g, " ").trim(); return m.length > 140 ? m.slice(0, 137) + "..." : m; }
  function mmLoad() {
    if (window.mermaid) { return Promise.resolve(); }
    if (MM.libFails >= 3) { return Promise.reject(new Error("the diagram library did not load")); }
    if (!MM.lib) {
      MM.lib = new Promise(function (res, rej) {
        var sc = document.createElement("script"); sc.src = "/ui/mermaid.min.js";
        sc.onload = function () { try { window.mermaid.initialize({ startOnLoad: false, securityLevel: "strict", theme: "dark", suppressErrorRendering: true, secure: MM_SECURE }); res(); } catch (e) { MM.libFails++; MM.lib = null; rej(e); } };
        sc.onerror = function () { MM.libFails++; MM.lib = null; sc.remove(); rej(new Error("the diagram library did not load")); };
        document.head.appendChild(sc);
      });
    }
    return MM.lib;
  }
  function mmTrim() {                                // the cache is bounded (a tab may stay open for days): past 200 diagrams it starts over; shown blocks keep their SVG in the DOM
    if (Object.keys(MM.svg).length + Object.keys(MM.err).length >= 200) { MM.svg = {}; MM.err = {}; }
  }
  function mmDraw(code, h) {                         // one render per source; renders run one after another (mermaid is not re-entrant)
    if (MM.pend[h]) { return MM.pend[h]; }
    var id = "mmd" + (++MM.n);
    MM.pend[h] = MM.q = MM.q.then(function () { return mmLoad(); }).then(function () { var bad = mmSourceProblem(code); if (bad) { throw new Error(bad); } return window.mermaid.render(id, code); })
      .then(function (r) { mmTrim(); MM.svg[h] = mmCleanSvg(r.svg); }, function (e) { mmTrim(); MM.err[h] = mmShort(e); })
      .then(function () { delete MM.pend[h]; [id, "d" + id].forEach(function (x) { var n = document.getElementById(x); if (n) { n.remove(); } }); });
    return MM.pend[h];
  }
  function mermaidBlock(box, head, label, copyBtn, pre, code) {
    var h = mmHash(code), body = document.createElement("div"), tog = document.createElement("span"), bd = document.createElement("button"), bc = document.createElement("button");
    box.className = "codeblock mmblock"; body.className = "mmd"; tog.className = "mmtog";
    bd.type = bc.type = "button"; bd.textContent = "Diagram"; bc.textContent = "Code"; bd.setAttribute("aria-label", "Show the diagram"); bc.setAttribute("aria-label", "Show the source");
    tog.appendChild(bd); tog.appendChild(bc);
    var right = document.createElement("span"); right.className = "mmright"; right.appendChild(tog); right.appendChild(copyBtn);
    head.appendChild(label); head.appendChild(right);
    var note = document.createElement("div"); note.className = "mmerr"; note.hidden = true;
    box.appendChild(head); box.appendChild(note); box.appendChild(body); box.appendChild(pre);
    function show() {
      var failed = MM.err[h] !== undefined, v = failed ? "code" : (MM.view[h] || "diagram");
      box.setAttribute("data-view", v); tog.hidden = failed;
      bd.className = v === "diagram" ? "on" : ""; bc.className = v === "code" ? "on" : "";
      if (failed) { note.textContent = "Diagram error: " + MM.err[h]; note.hidden = false; return; }
      if (MM.svg[h] === undefined) {
        if (body.className === "mmd" && body.firstChild) { return; }          // already drawn here; the cache was trimmed meanwhile
        body.textContent = "Drawing the diagram..."; body.className = "mmd mmwait"; return;
      }
      if (!body.firstChild || body.className !== "mmd") { body.className = "mmd"; body.innerHTML = MM.svg[h]; var sv = body.querySelector("svg"), vb = sv && sv.viewBox && sv.viewBox.baseVal; if (vb && vb.width) { sv.style.maxWidth = "none"; sv.style.width = vb.width + "px"; sv.style.height = "auto"; } }
    }
    bd.onclick = function () { MM.view[h] = "diagram"; show(); };
    bc.onclick = function () { MM.view[h] = "code"; show(); };
    show();
    if (MM.svg[h] === undefined && MM.err[h] === undefined) { mmDraw(code, h).then(show); }
  }
  function enhance(root) {      // the file viewer: <div class="codeblock" data-mmsrc="1"><div class="codehead"><span>mermaid</span></div><pre><code>...</code></pre></div>
    Array.prototype.forEach.call((root || document).querySelectorAll(".codeblock[data-mmsrc]"), function (box) {
      var head = box.querySelector(".codehead"), label = head.querySelector("span"), pre = box.querySelector("pre"), code = pre.textContent;
      var btn = document.createElement("button"); btn.type = "button"; btn.textContent = "Copy"; btn.setAttribute("aria-label", "Copy code");
      btn.onclick = function () { try { navigator.clipboard.writeText(code); btn.textContent = "Copied"; setTimeout(function () { btn.textContent = "Copy"; }, 1500); } catch (e) {} };
      box.removeAttribute("data-mmsrc"); head.textContent = ""; box.removeChild(pre);
      mermaidBlock(box, head, label, btn, pre, code);
    });
  }
  window.MermaidBlocks = { build: mermaidBlock, enhance: enhance, cleanSvg: mmCleanSvg, sourceProblem: mmSourceProblem, secureKeys: MM_SECURE };
  if (document.querySelector(".codeblock[data-mmsrc]")) { enhance(document); }
})();
