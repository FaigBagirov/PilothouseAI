/* Images of a Claude session: inline thumbnails, fullscreen viewer (pinch zoom, swipe, close) and the gallery.
   The files come from GET /api/claude/bridge/image?session=..&path=..[&w=..], which needs the login token, so every image is fetched
   with the Authorization header and shown through an object URL. */
(function () {
  "use strict";
  var cfg = { sid: function () { return null; }, toast: function () {}, onLogin: function () {}, url: null, galleryUrl: null };   // url(path, w) / galleryUrl(sid): other pages (the free chat) serve their images from their own routes
  var cache = {}, order = [];

  var css = document.createElement("style");
  css.textContent =
    ".imgstrip { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 6px; }" +
    ".imgthumb { padding: 0; border: 1px solid var(--line2, #3a4150); border-radius: 6px; background: #14171e; cursor: pointer; overflow: hidden; width: 112px; height: 84px; display: inline-flex; align-items: center; justify-content: center; color: var(--muted, #8a8f98); font-size: 11px; }" +
    ".imgthumb img { width: 100%; height: 100%; object-fit: cover; display: block; }" +
    ".imgthumb.missing { cursor: default; border-style: dashed; padding: 4px; text-align: center; }" +
    ".imgthumb.pending { flex-direction: column; gap: 2px; padding: 4px; text-align: center; border-style: dashed; } .imgthumb .imgnm { max-width: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--text, #d7dae0); font-size: 10px; }" +
    ".msg.tool .imgstrip { margin: 2px 0 0; } .msg.tool .imgthumb { width: 56px; height: 42px; }" +
    "#imgViewer { position: fixed; inset: 0; z-index: 120; background: rgba(0,0,0,.94); display: none; flex-direction: column; touch-action: none; user-select: none; }" +
    "#imgViewer.open { display: flex; }" +
    "#imgBar { display: flex; align-items: center; gap: 10px; padding: 8px 12px; color: #ddd; font-size: 13px; background: rgba(0,0,0,.5); z-index: 2; }" +
    "#imgBar .nm { flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }" +
    "#imgBar button, #imgViewer .nav { background: rgba(255,255,255,.12); color: #fff; border: 0; border-radius: 8px; min-width: 44px; min-height: 44px; font-size: 18px; cursor: pointer; }" +
    "#imgStage { flex: 1; position: relative; overflow: hidden; touch-action: none; }" +
    "#imgStage img { position: absolute; left: 0; top: 0; max-width: 100%; max-height: 100%; transform-origin: 0 0; will-change: transform; -webkit-user-drag: none; }" +
    "#imgViewer .nav { position: absolute; top: 50%; margin-top: -22px; z-index: 2; } #imgPrev { left: 8px; } #imgNext { right: 8px; }" +
    "#imgViewer.hidebars #imgBar, #imgViewer.hidebars .nav { display: none; }" +
    "#imgMsg { position: absolute; inset: 0; display: none; align-items: center; justify-content: center; color: #bbb; }" +
    "#galDialog { position: fixed; inset: 0; background: rgba(0,0,0,.6); display: none; align-items: center; justify-content: center; z-index: 60; padding: 16px; }" +
    "#galDialog.open { display: flex; }" +
    "#galBox { width: min(900px, 100%); max-height: 100%; overflow-y: auto; background: var(--bg-side, #1a1d24); border: 1px solid var(--line2, #3a4150); border-radius: 10px; padding: 14px; display: flex; flex-direction: column; gap: 8px; }" +
    "#galGrid { display: grid; grid-template-columns: repeat(auto-fill, minmax(120px, 1fr)); gap: 8px; }" +
    "#galGrid .imgthumb { width: 100%; height: 96px; }" +
    ".msg.tool.readimg { white-space: normal; overflow: visible; } .msg.tool.readimg .imgthumb { width: 168px; height: 126px; max-width: 100%; position: relative; } .msg.tool.readimg .imgthumb img { object-position: top; }" +
    ".imgthumb .imgcopy { position: absolute; left: 0; bottom: 0; right: 0; padding: 1px 4px; font-size: 10px; line-height: 14px; background: rgba(0,0,0,.72); color: #f1c27d; text-align: left; }" +
    ".imgnote { margin: 3px 0 0; font-size: 11px; color: var(--muted, #8a8f98); } .imgnote summary { cursor: pointer; list-style: none; padding: 2px 0; } .imgnote summary::-webkit-details-marker { display: none; }" +
    ".imgnote > div { margin: 2px 0 2px 12px; padding: 2px 8px; border-left: 2px solid #3a4150; white-space: pre-wrap; word-break: break-word; }";
  document.head.appendChild(css);

  function token() { try { return localStorage.getItem("ws_token"); } catch (e) { return null; } }
  function url(path, w) {
    if (path.indexOf("toolimg:") === 0) { return "/api/claude/bridge/toolimage?session=" + encodeURIComponent(cfg.sid()) + "&use=" + encodeURIComponent(path.slice(8)); }       // the picture a Read call returned, from the transcript
    if (cfg.url) { return cfg.url(path, w); } return "/api/claude/bridge/image?session=" + encodeURIComponent(cfg.sid()) + "&path=" + encodeURIComponent(path) + (w ? "&w=" + w : ""); }

  // -> Promise of an object URL; rejects with an Error carrying .status
  function load(path, w) {
    var key = cfg.sid() + "|" + path + "|" + (w || 0);
    if (cache[key]) { return cache[key]; }
    var tk = token();
    cache[key] = fetch(url(path, w), { headers: tk ? { Authorization: "Bearer " + tk } : {} }).then(function (r) {
      if (r.status === 401) { cfg.onLogin(); }
      if (!r.ok) { return r.json().catch(function () { return {}; }).then(function (d) { var e = new Error(d.detail || ("Error " + r.status)); e.status = r.status; throw e; }); }
      return r.blob().then(function (b) { return URL.createObjectURL(b); });
    });
    cache[key].catch(function () { delete cache[key]; });
    order.push(key);
    if (order.length > 150) { var old = order.shift(), p = cache[old]; delete cache[old]; if (p) { p.then(function (u) { URL.revokeObjectURL(u); }, function () {}); } }
    return cache[key];
  }

  // Why an image did not load, for the card (the server sends its reason as the error text).
  function reasonOf(e) {
    var m = String((e && e.message) || "");
    if (e && e.status === 404) { return "file not found"; }
    if (e && e.status === 403) { return /outside/i.test(m) ? "outside allowed folders" : "not allowed"; }
    if (e && e.status === 413) { return "too large"; }
    if (e && e.status === 415) { return "not an image"; }
    if (e && e.status === 401) { return "sign in again"; }
    if (e && e.status === 429) { return "busy"; }
    if (e && e.status) { return "server error " + e.status; }
    return "network error";
  }
  // A file that is gone / not allowed / too large can still have a copy in the transcript (the picture the model was shown): that copy replaces it, labelled.
  function copyable(e) { return !!e && (e.status === 403 || e.status === 404 || e.status === 413 || e.status === 415); }
  // Data saver: with cfg.onTap() true a thumbnail is NOT fetched by itself; it shows the file name and "tap to load", and one tap loads that picture.
  // A picture already fetched in this page's life is shown without a request.
  function baseName(p) { var t = String(p).replace(/^toolimg:/, "image "); return t.split(/[\\/]/).pop() || t; }
  function thumbButton(path, w, onOpen, alt) {
    var b = document.createElement("button"); b.className = "imgthumb"; b.type = "button"; b.title = path; b.setAttribute("aria-label", "Open image " + path);
    var img = document.createElement("img"); img.alt = path; img.loading = "lazy"; img.draggable = false;
    function fail(e) { b.classList.add("missing"); b.textContent = e && e.status === 404 ? "image not found" : "image unavailable"; b.title = path + " — " + reasonOf(e); b.onclick = null; }
    function shown(u, why) {
      img.src = u; b.appendChild(img);
      if (why) { var tag = document.createElement("span"); tag.className = "imgcopy"; tag.textContent = "copy from the transcript · file: " + why; b.title = path + " — file not shown (" + why + "); this is the copy the model saw"; b.appendChild(tag); }
    }
    function go() {
      load(path, w).then(function (u) { shown(u, ""); }).catch(function (e) {
        if (alt && copyable(e)) { load(alt, w).then(function (u) { shown(u, reasonOf(e)); }).catch(fail); return; }
        fail(e);
      });
    }
    function open(e) { e.stopPropagation(); if (!b.classList.contains("missing")) { onOpen(); } }
    if (cfg.onTap && cfg.onTap() && !cache[cfg.sid() + "|" + path + "|" + (w || 0)]) {
      b.classList.add("pending"); b.setAttribute("aria-label", "Load image " + path);
      var nm = document.createElement("span"); nm.className = "imgnm"; nm.textContent = baseName(path);
      var tp = document.createElement("span"); tp.textContent = "tap to load"; b.appendChild(nm); b.appendChild(tp);
      b.onclick = function (ev) {
        ev.stopPropagation(); b.classList.remove("pending"); b.textContent = ""; b.setAttribute("aria-label", "Open image " + path); b.onclick = open; go();
      };
      return b;
    }
    if ("IntersectionObserver" in window) {
      var io = new IntersectionObserver(function (es) { if (es[0].isIntersecting) { io.disconnect(); go(); } }, { rootMargin: "200px" }); io.observe(b);
    } else { go(); }
    b.onclick = open;
    return b;
  }

  // Thumbnails of the images a message mentions, under its text.
  function thumbs(node, paths) {
    if (!paths || !paths.length) { return; }
    var strip = document.createElement("div"); strip.className = "imgstrip";
    paths.slice(0, 12).forEach(function (p, i) { strip.appendChild(thumbButton(p, 240, function () { openViewer(paths, i); })); });
    node.appendChild(strip);
  }

  // A Read of an image file: a bounded thumbnail (the file, else the transcript's copy) and the harness note about the image folded into one small line.
  function readThumbs(node, it) {
    var path = it.read_image, alt = it.use_id && it.result_image ? "toolimg:" + it.use_id : null;
    var strip = document.createElement("div"); strip.className = "imgstrip";
    strip.appendChild(thumbButton(path, 480, function () { openViewer([{ path: path, alt: alt }], 0); }, alt));
    node.appendChild(strip);
    if (it.image_note) {
      var det = document.createElement("details"); det.className = "imgnote";
      var sm = document.createElement("summary"); sm.textContent = "ⓘ image note (for the model)"; sm.title = it.image_note;
      var body = document.createElement("div"); body.textContent = it.image_note; det.appendChild(sm); det.appendChild(body); node.appendChild(det);
    }
  }

  // ---------------- fullscreen viewer ----------------
  var V = null, list = [], idx = 0, st = { s: 1, x: 0, y: 0 }, pts = {}, g = null, lastTap = 0, ver = 0;
  function build() {
    if (V) { return; }
    V = document.createElement("div"); V.id = "imgViewer"; V.setAttribute("role", "dialog"); V.setAttribute("aria-modal", "true"); V.setAttribute("aria-label", "Image viewer");
    V.innerHTML = '<div id="imgBar"><span class="nm" id="imgName"></span><span id="imgCount"></span><button id="imgClose" aria-label="Close">✕</button></div>' +
      '<div id="imgStage"><div id="imgMsg"></div><img id="imgBig" alt="" draggable="false"></div>' +
      '<button class="nav" id="imgPrev" aria-label="Previous image">‹</button><button class="nav" id="imgNext" aria-label="Next image">›</button>';
    document.body.appendChild(V);
    var stage = V.querySelector("#imgStage");
    V.querySelector("#imgClose").onclick = close;
    V.querySelector("#imgPrev").onclick = function (e) { e.stopPropagation(); step(-1); };
    V.querySelector("#imgNext").onclick = function (e) { e.stopPropagation(); step(1); };
    stage.addEventListener("pointerdown", down); stage.addEventListener("pointermove", move);
    stage.addEventListener("pointerup", up); stage.addEventListener("pointercancel", up);
    stage.addEventListener("wheel", function (e) { e.preventDefault(); zoomAt(e.clientX, e.clientY, e.deltaY < 0 ? 1.15 : 1 / 1.15); }, { passive: false });
    document.addEventListener("keydown", function (e) {
      if (!V.classList.contains("open")) { return; }
      if (e.key === "Escape") { close(); } else if (e.key === "ArrowLeft") { step(-1); } else if (e.key === "ArrowRight") { step(1); }
      else if (e.key === "+" || e.key === "=") { zoomAt(innerWidth / 2, innerHeight / 2, 1.3); } else if (e.key === "-") { zoomAt(innerWidth / 2, innerHeight / 2, 1 / 1.3); }
    });
  }
  function img() { return V.querySelector("#imgBig"); }
  function apply() { img().style.transform = "translate(" + (st.x) + "px," + (st.y) + "px) scale(" + st.s + ") translate(-50%,-50%)"; }
  function show(i) {
    idx = (i + list.length) % list.length; var my = ++ver, p0 = list[idx], p = typeof p0 === "string" ? p0 : p0.path;
    V.querySelector("#imgName").textContent = p.split(/[\\/]/).pop(); V.querySelector("#imgName").title = p;
    V.querySelector("#imgCount").textContent = list.length > 1 ? (idx + 1) + " / " + list.length : "";
    V.querySelector("#imgPrev").style.display = V.querySelector("#imgNext").style.display = list.length > 1 ? "" : "none";
    var m = V.querySelector("#imgMsg"); m.style.display = "flex"; m.textContent = "Loading…"; img().style.visibility = "hidden";
    var viaCopy = "";
    (typeof p0 === "string" ? load(p, 0) : load(p0.path, 0).catch(function (e) {       // {path, alt}: a Read image with a transcript copy
      if (p0.alt && copyable(e)) { viaCopy = reasonOf(e); return load(p0.alt, 0); }
      throw e;
    })).then(function (u) {
      if (my !== ver) { return; }
      if (viaCopy) { V.querySelector("#imgName").textContent = p.split(/[\\/]/).pop() + " — copy from the transcript (file: " + viaCopy + ")"; }
      var im = img(); im.onload = function () { if (my !== ver) { return; } m.style.display = "none"; im.style.visibility = ""; fit(); };
      im.src = u;
    }).catch(function (e) { if (my === ver) { m.textContent = e.status === 404 ? "Image not found" : "Image unavailable: " + e.message; m.title = e.message; } });
  }
  // the image box sits at 0,0 and is moved by the transform so that its centre is at (x, y); scale 1 = fitted into the stage
  function fit() { var stg = V.querySelector("#imgStage"); st = { s: 1, x: stg.clientWidth / 2, y: stg.clientHeight / 2 }; apply(); }
  function step(d) { if (list.length > 1) { show(idx + d); } }
  function close() { if (!V) { return; } V.classList.remove("open"); ver++; img().removeAttribute("src"); document.body.style.overflow = ""; }
  function openViewer(paths, i) { build(); list = paths.slice(); V.classList.remove("hidebars"); V.classList.add("open"); document.body.style.overflow = "hidden"; show(i || 0); }
  function clamp() {
    var stg = V.querySelector("#imgStage"), im = img(), w = im.clientWidth * st.s, h = im.clientHeight * st.s, cx = stg.clientWidth / 2, cy = stg.clientHeight / 2;
    var mx = Math.max(0, (w - stg.clientWidth) / 2), my = Math.max(0, (h - stg.clientHeight) / 2);
    st.x = Math.min(cx + mx, Math.max(cx - mx, st.x)); st.y = Math.min(cy + my, Math.max(cy - my, st.y));
  }
  function zoomAt(px, py, f) {
    var stg = V.querySelector("#imgStage"), r = stg.getBoundingClientRect(), ns = Math.min(8, Math.max(1, st.s * f)); f = ns / st.s;
    var ox = px - r.left, oy = py - r.top; st.x = ox - (ox - st.x) * f; st.y = oy - (oy - st.y) * f; st.s = ns; if (ns === 1) { fit(); return; } clamp(); apply();
  }
  function dist(a, b) { return Math.hypot(a.x - b.x, a.y - b.y); }
  function down(e) {
    e.currentTarget.setPointerCapture(e.pointerId); pts[e.pointerId] = { x: e.clientX, y: e.clientY };
    var ids = Object.keys(pts);
    g = ids.length === 2 ? { mode: "pinch", d0: dist(pts[ids[0]], pts[ids[1]]), s0: st.s, mx: (pts[ids[0]].x + pts[ids[1]].x) / 2, my: (pts[ids[0]].y + pts[ids[1]].y) / 2 }
      : { mode: "one", x0: e.clientX, y0: e.clientY, sx: st.x, sy: st.y, t0: Date.now(), moved: 0 };
  }
  function move(e) {
    if (!pts[e.pointerId]) { return; }
    var prev = pts[e.pointerId]; pts[e.pointerId] = { x: e.clientX, y: e.clientY };
    var ids = Object.keys(pts);
    if (ids.length >= 2 && g && g.mode === "pinch") {
      var d = dist(pts[ids[0]], pts[ids[1]]), mx = (pts[ids[0]].x + pts[ids[1]].x) / 2, my = (pts[ids[0]].y + pts[ids[1]].y) / 2;
      var target = Math.min(8, Math.max(1, g.s0 * d / g.d0)); zoomAt(mx, my, target / st.s); st.x += mx - g.mx; st.y += my - g.my; g.mx = mx; g.my = my; clamp(); apply(); return;
    }
    if (g && g.mode === "one") {
      var dx = e.clientX - g.x0, dy = e.clientY - g.y0; g.moved = Math.max(g.moved, Math.hypot(dx, dy));
      if (st.s > 1) { st.x = g.sx + dx; st.y = g.sy + dy; clamp(); apply(); }
      else { img().style.transform = "translate(" + (st.x + dx) + "px," + (st.y + dy) + "px) scale(1) translate(-50%,-50%)"; }
    }
  }
  function up(e) {
    var had = pts[e.pointerId]; delete pts[e.pointerId];
    if (!had || !g) { return; }
    if (g.mode === "pinch") { if (Object.keys(pts).length < 2) { g = null; } return; }
    var dx = e.clientX - g.x0, dy = e.clientY - g.y0, quick = Date.now() - g.t0 < 400; g = null;
    if (st.s === 1) {
      if (Math.abs(dx) > 60 && Math.abs(dx) > Math.abs(dy) && list.length > 1) { step(dx < 0 ? 1 : -1); return; }
      if (dy > 90 && dy > Math.abs(dx)) { close(); return; }
      fit();
    }
    if (Math.hypot(dx, dy) < 8 && quick) {                       // a tap: double tap zooms, a single one toggles the bars
      var now = Date.now();
      if (now - lastTap < 320) { lastTap = 0; if (st.s > 1) { fit(); } else { zoomAt(e.clientX, e.clientY, 2.5); } }
      else { lastTap = now; setTimeout(function () { if (lastTap && Date.now() - lastTap >= 300) { lastTap = 0; V.classList.toggle("hidebars"); } }, 330); }
    }
  }

  // ---------------- gallery of every image of the session ----------------
  var gal = null, galShowMissing = false, galData = null;
  function galBuild() {
    if (gal) { return; }
    gal = document.createElement("div"); gal.id = "galDialog"; gal.setAttribute("role", "dialog"); gal.setAttribute("aria-modal", "true"); gal.setAttribute("aria-label", "Images of this session");
    gal.innerHTML = '<div id="galBox"><h3 style="margin:0;font-size:16px">Images of this session</h3><label style="font-size:12px;color:var(--muted,#8a8f98)"><input type="checkbox" id="galMissing"> show files that are missing or not allowed</label>' +
      '<div id="galInfo" style="font-size:12px;color:var(--muted,#8a8f98)"></div><div id="galGrid"></div><div style="text-align:right"><button id="galClose">Close</button></div></div>';
    document.body.appendChild(gal);
    gal.querySelector("#galClose").onclick = function () { gal.classList.remove("open"); };
    gal.addEventListener("click", function (e) { if (e.target === gal) { gal.classList.remove("open"); } });
    gal.addEventListener("keydown", function (e) { if (e.key === "Escape") { gal.classList.remove("open"); } });
    gal.querySelector("#galMissing").onchange = function () { galShowMissing = this.checked; galPaint(); };
  }
  function galPaint() {
    var grid = gal.querySelector("#galGrid"); grid.textContent = "";
    var rows = galData.images.filter(function (r) { return r.ok || galShowMissing; }), okPaths = galData.images.filter(function (r) { return r.ok; }).map(function (r) { return r.path; });
    gal.querySelector("#galInfo").textContent = okPaths.length + " image(s) can be shown" + (galData.images.length > okPaths.length ? ", " + (galData.images.length - okPaths.length) + " missing or outside the allowed folders" : "") + ". Newest first.";
    rows.forEach(function (r) {
      if (r.ok) { grid.appendChild(thumbButton(r.path, 240, function () { openViewer(okPaths, okPaths.indexOf(r.path)); })); }
      else { var b = document.createElement("div"); b.className = "imgthumb missing"; b.textContent = r.reason || "unavailable"; b.title = r.path; grid.appendChild(b); }
    });
  }
  function openGallery() {
    galBuild(); gal.classList.add("open"); gal.querySelector("#galInfo").textContent = "Looking for images in the conversation…"; gal.querySelector("#galGrid").textContent = "";
    var tk = token(), sid = cfg.sid();
    fetch(cfg.galleryUrl ? cfg.galleryUrl(sid) : "/api/claude/bridge/images/" + encodeURIComponent(sid), { headers: tk ? { Authorization: "Bearer " + tk } : {} }).then(function (r) {
      if (r.status === 401) { cfg.onLogin(); }
      if (!r.ok) { throw new Error("Error " + r.status); } return r.json();
    }).then(function (d) { if (sid !== cfg.sid()) { return; } galData = d; galPaint(); })
      .catch(function (e) { gal.querySelector("#galInfo").textContent = "Could not load the list: " + e.message; });
  }

  // the switch "Load images on tap" turned off: the placeholders already on the screen load too
  function loadPending() { Array.prototype.forEach.call(document.querySelectorAll(".imgthumb.pending"), function (b) { b.click(); }); }
  window.ImgUI = { init: function (c) { Object.assign(cfg, c); }, thumb: thumbButton, thumbs: thumbs, readThumbs: readThumbs, openViewer: openViewer, openGallery: openGallery, close: close, loadPending: loadPending };
})();
