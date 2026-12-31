/* Side panel pieces of the Claude page: lists for the Images / Files / Links / Terminal tabs. The page owns the layout and the data URLs;
   this file only draws rows, always with createElement / textContent (transcript text is never parsed as HTML).
   Files are listed as plain text (name, folder, a "Copy path" button): this page has no file-serving route, so nothing is opened or downloaded here.
   window.PanelUI: images(box, rows), files(box, rows), links(box, rows), term(box, rows), rel(ts) */
(function () {
  "use strict";
  var css = document.createElement("style");
  css.textContent =
    ".pn-note { font-size: 12px; color: var(--muted, #8a8f98); padding: 2px 2px 6px; line-height: 1.4; }" +
    ".pn-empty { color: var(--muted, #8a8f98); text-align: center; padding: 22px 8px; font-size: 13px; }" +
    ".pn-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(104px, 1fr)); gap: 6px; }" +
    ".pn-grid .imgthumb { width: 100%; height: 84px; }" +
    ".pn-row { display: flex; align-items: center; gap: 8px; padding: 7px 8px; border: 1px solid var(--line, #2c2e33); border-radius: 8px; background: var(--bg-card, #222428); margin-bottom: 6px; min-width: 0; }" +
    ".pn-row.bad { opacity: .55; }" +
    ".pn-ico { flex: 0 0 auto; font-size: 18px; width: 22px; text-align: center; }" +
    ".pn-main { flex: 1 1 auto; min-width: 0; }" +
    ".pn-name { font-weight: 600; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }" +
    ".pn-sub { font-size: 11px; color: var(--muted, #8a8f98); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }" +
    ".pn-acts { flex: 0 0 auto; display: flex; gap: 4px; }" +
    ".pn-acts button, .pn-acts a { font-size: 12px; padding: 3px 9px; min-height: 28px; border-radius: 6px; cursor: pointer; display: inline-flex; align-items: center; color: var(--text, #e6e6e6); background: var(--bg-field, #26282c); border: 1px solid var(--line2, #3a3d42); text-decoration: none; }" +
    "@media (max-width: 700px) { .pn-acts button, .pn-acts a { min-height: 40px; padding: 6px 12px; } .pn-row { padding: 9px 10px; } }" +
    ".pn-term { border: 1px solid var(--line, #2c2e33); border-radius: 8px; margin-bottom: 6px; background: #15171c; }" +
    ".pn-term .th { display: flex; align-items: center; gap: 8px; padding: 6px 8px; cursor: pointer; font-family: Consolas, monospace; font-size: 12px; min-height: 30px; min-width: 0; }" +
    ".pn-term .th .d { flex: 1 1 auto; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }" +
    ".pn-term .th .t { flex: 0 0 auto; color: var(--muted, #8a8f98); font-size: 11px; }" +
    ".pn-term .st { flex: 0 0 auto; } .pn-term .st.ok { color: #5fd08a; } .pn-term .st.err { color: #ff8787; } .pn-term .st.run { color: #f3d37a; }" +
    ".pn-term pre { margin: 0; padding: 6px 8px; border-top: 1px solid var(--line, #2c2e33); font-family: Consolas, monospace; font-size: 11.5px; white-space: pre-wrap; word-break: break-all; max-height: 260px; overflow: auto; }" +
    ".pn-term pre.cmd { color: #9fc1ff; } .pn-term pre.err { color: #ff9b97; }";
  document.head.appendChild(css);

  function el(tag, cls, text) { var e = document.createElement(tag); if (cls) { e.className = cls; } if (text != null) { e.textContent = text; } return e; }
  function rel(ts) {
    var t = typeof ts === "number" ? ts * 1000 : Date.parse(ts);
    if (isNaN(t)) { return ""; }
    var d = (Date.now() - t) / 1000;
    if (d < 60) { return "just now"; } if (d < 3600) { return Math.floor(d / 60) + " min ago"; } if (d < 86400) { return Math.floor(d / 3600) + " h ago"; } return Math.floor(d / 86400) + " d ago";
  }
  function baseName(p) { return String(p).split(/[\\/]/).pop(); }
  function dirName(p) { var s = String(p).replace(/^file:\/\/\//, ""); var i = Math.max(s.lastIndexOf("\\"), s.lastIndexOf("/")); return i > 0 ? s.slice(0, i) : ""; }
  var ICON = { md: "📝", txt: "📄", log: "📄", json: "🧾", csv: "📊", pdf: "📕", html: "🌐", py: "🐍", js: "📜", ps1: "⚙", bat: "⚙", cmd: "⚙", zip: "📦", docx: "📘", xlsx: "📗", mp3: "🎵", wav: "🎵", mp4: "🎞" };
  function icon(p) { var m = /\.([A-Za-z0-9]+)$/.exec(p); return (m && ICON[m[1].toLowerCase()]) || "📄"; }

  // Images: rows = [{path, ok, reason, ts}] -> thumbnails (ImgUI draws them and the viewer). opts.note = text above.
  function images(box, rows) {
    box.textContent = "";
    var good = rows.filter(function (r) { return r.ok; }), bad = rows.length - good.length;
    box.appendChild(el("div", "pn-note", good.length + " picture(s) of this conversation: attachments, pictures the session showed or saved, files it read." + (bad ? " " + bad + " more are missing or outside the allowed folders." : "")));
    if (!good.length) { box.appendChild(el("div", "pn-empty", "No pictures.")); return; }
    var grid = el("div", "pn-grid"), paths = good.map(function (r) { return r.path; });
    good.forEach(function (r, i) { grid.appendChild(window.ImgUI.thumb(r.path, 240, function () { window.ImgUI.openViewer(paths, i); })); });
    box.appendChild(grid);
  }

  // Files: rows = [{path, ts, src, written}] -> rows with the folder and a "Copy path" button. The name opens the read-only file viewer only
  // when the path lies inside one of the [fs] roots (UX.fsPathEl; the server checks again); otherwise it stays plain text.
  function copyPath(p, btn) {
    if (window.UX && UX.copyText) { UX.copyText(p, btn); return; }
    if (navigator.clipboard && navigator.clipboard.writeText) { navigator.clipboard.writeText(p); }
  }
  function files(box, rows) {
    box.textContent = "";
    box.appendChild(el("div", "pn-note", "Files the session named in its messages or that you attached. Names inside the allowed folders ([fs] roots) open in the read-only viewer."));
    if (!rows.length) { box.appendChild(el("div", "pn-empty", "No files.")); return; }
    rows.forEach(function (r) {
      var row = el("div", "pn-row"), main = el("div", "pn-main");
      row.appendChild(el("span", "pn-ico", icon(r.path)));
      var nm = el("div", "pn-name"); nm.title = r.path;
      nm.appendChild(window.UX && UX.fsPathEl ? UX.fsPathEl(baseName(r.path), String(r.path)) : document.createTextNode(baseName(r.path)));
      main.appendChild(nm);
      var meta = [r.ts ? rel(r.ts) : "", r.src === "attachment" ? "attached" : (r.written ? "written by the session" : "")].filter(Boolean).join(" · ");
      if (meta) { var sub = el("div", "pn-sub", meta); sub.title = r.path; main.appendChild(sub); }
      var dr = el("div", "pn-sub", dirName(r.path)); dr.title = r.path; main.appendChild(dr);
      row.appendChild(main);
      var acts = el("div", "pn-acts"), c = el("button", "", "Copy path"); c.type = "button";
      c.onclick = function () { copyPath(String(r.path).replace(/^file:\/\/\//, ""), c); }; acts.appendChild(c); row.appendChild(acts);
      box.appendChild(row);
    });
  }

  function links(box, rows) {
    box.textContent = "";
    box.appendChild(el("div", "pn-note", "Links from your messages and the session's answers."));
    if (!rows.length) { box.appendChild(el("div", "pn-empty", "No links.")); return; }
    rows.forEach(function (r) {
      if (!/^https?:\/\//i.test(String(r.url || ""))) { return; }          // only http(s) links become anchors
      var row = el("div", "pn-row"), main = el("div", "pn-main"), host = "";
      try { host = new URL(r.url).host; } catch (e) { host = ""; }
      row.appendChild(el("span", "pn-ico", "🔗"));
      var nm = el("div", "pn-name", host || r.url); nm.title = r.url; main.appendChild(nm);
      var sb = el("div", "pn-sub", r.url); sb.title = r.url; main.appendChild(sb);
      main.appendChild(el("div", "pn-sub", [r.ts ? rel(r.ts) : "", r.src === "user" ? "from you" : r.src === "assistant" ? "from the session" : ""].filter(Boolean).join(" · ")));
      row.appendChild(main);
      var acts = el("div", "pn-acts"), a = el("a", "", "Open"); a.href = r.url; a.target = "_blank"; a.rel = "noopener noreferrer"; acts.appendChild(a); row.appendChild(acts);
      box.appendChild(row);
    });
  }

  // Terminal: read-only list of command runs (Bash / PowerShell), newest first. rows = [{id, tool, description, command, out, error, ts, end, bg}]
  var termOpen = {};
  function term(box, rows) {
    box.textContent = "";
    box.appendChild(el("div", "pn-note", "Read-only view of the commands this session ran (Bash / PowerShell) with their output, newest first. This is not an interactive shell: nothing typed here is executed."));
    if (!rows.length) { box.appendChild(el("div", "pn-empty", "No commands yet.")); return; }
    rows.forEach(function (r) {
      var k = r.id || r.ts, card = el("div", "pn-term"), head = el("div", "th");
      head.setAttribute("role", "button"); head.tabIndex = 0;
      var running = r.out == null, st = el("span", "st " + (running ? "run" : r.error ? "err" : "ok"), running ? "●" : r.error ? "✗" : "✓");
      st.title = running ? "running or no result stored" : r.error ? "failed" : "finished";
      var first = (r.description || String(r.command || "").split("\n")[0] || r.tool).slice(0, 160);
      var d = el("span", "d", (r.tool === "PowerShell" ? "PS " : "$ ") + first); d.title = r.command || "";
      head.appendChild(st); head.appendChild(d); head.appendChild(el("span", "t", rel(r.ts)));
      card.appendChild(head);
      var body = null;
      function paint() {
        var open = !!termOpen[k];
        if (open && !body) {
          body = el("div", "");
          body.appendChild(el("pre", "cmd", r.command || ""));
          body.appendChild(el("pre", r.error ? "err" : "", running ? "(no output yet)" : (r.out || "(empty)")));
          if (r.error) { body.lastChild.className = "err"; }
          card.appendChild(body);
        }
        if (body) { body.style.display = open ? "" : "none"; }
        head.setAttribute("aria-expanded", open ? "true" : "false");
      }
      head.onclick = function () { termOpen[k] = !termOpen[k]; paint(); };
      head.onkeydown = function (e) { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); head.click(); } };
      paint(); box.appendChild(card);
    });
  }

  window.PanelUI = { images: images, files: files, links: links, term: term, rel: rel };
})();
