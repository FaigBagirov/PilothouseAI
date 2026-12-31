/* One Settings window for both pages. Served at /ui/settings.js, styles in /ui/settings.css.
   The page keeps its own panes and handlers; this component only arranges them: categories, search, phone / wide layout, Back and Esc.
   Markup in the page:  <div id="setDialog" role="dialog"><div id="setBox">
                          <div class="sw-head"><button id="setBack"></button><h3 id="setTitleH">Settings</h3><button id="setClose"></button></div>
                          <div class="sw-body"><div class="sw-nav"><input id="setSearch"><div id="setTabs"></div><div id="setHits"></div></div>
                                               <div class="sw-content"> <div class="setpane" data-cat="voice">...</div> ... </div></div>
                          <div id="setStatus"></div></div></div>
   Search finds the elements with the class "set-row" or "set-find" (name = .set-name or their own text, explanation = .set-sub, synonyms = data-words).

   SettingsUI.setSwitch(button, on) / isOn(button): the one on/off control of the window (role="switch", aria-checked, On / Off).
   SettingsUI.focus(element, frame): script focus; after a tap or click the frame (tabindex=-1, no outline) gets it instead of the element.

   SettingsUI.init({ dialog, opener: element that gets the focus back, cats: [{ id, name, words, alias: [old ids], summary: fn -> string,
                     show: fn (the category became visible),
                     fill: true (the rows are built by show: the search calls it once when the category was never shown) }], onOpen, onClose }) ->
     { open(catId?, rowElementOrId?), close(), isOpen(), current(), refresh() (repaint the second lines) } */
(function () {
  "use strict";

  // Every text this file shows: change the language here. (Search synonyms, data-words, are not shown and stay in the code.)
  var T = {
    title: "Settings",
    nothing: "Nothing found",
    on: "On",
    off: "Off",
    secMic: "Microphone",
    secRead: "Read aloud",
    engine: "Speech recognition engine",
    engineLoading: "Loading the list…",
    engineNoList: "The list of engines is not available: the server's default is used.",
    engineDefault: "Default",
    engineDefaultIs: function (name) { return "Default (" + name + ")"; },
    engineNa: " — not available",
    engineSavedGone: function (name) { return "The saved engine «" + name + "» is not available now: the default is used. "; },
    engineNoLang: function (lang) { return " · does not list the chosen language (" + lang + ")"; },
    lang: "Recognition language",
    mic: "Microphone",
    micSystem: "Default (system)",
    micNumber: function (n) { return "Microphone " + n; },
    micGone: "The chosen microphone is not connected now",
    micAllow: "Allow access to the microphone to see the names",
    micListFail: "Cannot get the list of microphones: ",
    micNoList: "This browser gives no list of microphones",
    micButton: "Show the microphone button",
    autoPlay: "Auto-play answers",
    autoPlaySub: "Read every new answer aloud"
  };

  function el(tag, cls, text) { var e = document.createElement(tag); if (cls) { e.className = cls; } if (text != null) { e.textContent = text; } return e; }

  // the last input: a key (show the focus frame) or a tap / click (do not)
  var keys = false;
  document.addEventListener("keydown", function () { keys = true; }, true);
  document.addEventListener("pointerdown", function () { keys = false; }, true);
  function focus(target, frame, opts) { var f = keys ? target : frame; if (f && f.focus) { f.focus(opts); } }

  function setSwitch(b, on) { b.setAttribute("aria-checked", on ? "true" : "false"); b.textContent = on ? T.on : T.off; }
  function isOn(b) { return b.getAttribute("aria-checked") === "true"; }

  function init(o) {
    var dlg = o.dialog, cats = o.cats, q = function (s) { return dlg.querySelector(s); };
    var nav = q("#setTabs"), hits = q("#setHits"), search = q("#setSearch"), back = q("#setBack"), closeBtn = q("#setClose"), title = q("#setTitleH");
    var cur = "", list = true, depth = 0, skip = 0, opener = null, markT = 0;

    var box = q("#setBox"); box.setAttribute("tabindex", "-1");

    function phone() { return window.innerWidth <= 700; }
    function isOpen() { return dlg.classList.contains("open"); }
    function catOf(id) {
      for (var i = 0; i < cats.length; i++) { if (cats[i].id === id || (cats[i].alias || []).indexOf(id) >= 0) { return cats[i]; } }
      return null;
    }
    function panes(id) { return Array.prototype.filter.call(dlg.querySelectorAll(".setpane"), function (p) { return p.getAttribute("data-cat") === id; }); }

    cats.forEach(function (c) {
      var b = el("button"); b.type = "button"; b.setAttribute("data-tab", c.id); b.setAttribute("role", "tab");
      b.appendChild(el("span", "sw-name", c.name)); b.appendChild(el("span", "sw-sum", ""));
      b.onclick = function () { select(c.id, true); };
      nav.appendChild(b);
    });

    function refresh() {
      cats.forEach(function (c) {
        var b = nav.querySelector("[data-tab='" + c.id + "'] .sw-sum");
        var s = ""; try { s = c.summary ? c.summary() || "" : ""; } catch (e) { s = ""; }
        if (b && b.textContent !== s) { b.textContent = s; }
      });
    }

    function layout() {
      var narrow = phone(), c = catOf(cur);
      dlg.classList.toggle("sw-list", narrow && list);
      dlg.classList.toggle("sw-detail", narrow && !list);
      back.style.display = narrow && !list ? "" : "none";
      title.textContent = narrow && !list && c ? c.name : T.title;
    }

    // one history entry for the window, one more for a category on a phone: the phone's Back goes category -> list -> closed
    function push() { try { history.pushState({ setw: depth + 1 }, "", location.href); depth++; } catch (e) { /* ignore */ } }

    function paintCat(id) {
      cur = id;
      Array.prototype.forEach.call(nav.children, function (b) {
        var on = b.getAttribute("data-tab") === id; b.classList.toggle("on", on); b.setAttribute("aria-selected", on ? "true" : "false");
      });
      Array.prototype.forEach.call(dlg.querySelectorAll(".setpane"), function (p) { p.classList.toggle("on", p.getAttribute("data-cat") === id); });
    }

    function select(id, byUser) {
      var c = catOf(id); if (!c) { return; }
      var wasList = list;
      paintCat(c.id); list = false;
      if (phone() && wasList) { push(); }
      layout();
      q(".sw-content").scrollTop = 0;
      if (c.show) { c.built = true; c.show(); }
      refresh();
      if (byUser && phone()) { focus(back, box); }
    }

    function toList() { list = true; layout(); refresh(); var b = nav.querySelector("[data-tab='" + cur + "']"); if (b) { focus(b, box); } }

    function open(id, row) {
      var was = isOpen();
      if (!was) {
        opener = document.activeElement;
        dlg.classList.add("open");
        search.value = ""; paintHits();
        list = true; push();
        if (o.onOpen) { o.onOpen(); }
      }
      var c = id ? catOf(id) : null;
      if (c) { select(c.id); }
      else if (!phone()) { select(cur || cats[0].id); list = false; layout(); }
      else { list = true; layout(); }
      refresh();
      if (row) { mark(typeof row === "string" ? document.getElementById(row) : row); }
      else if (!was) { focus(c ? closeBtn : nav.querySelector("button"), box); }
    }

    function hide() {
      dlg.classList.remove("open", "sw-list", "sw-detail"); list = true;
      if (o.onClose) { o.onClose(); }
      var f = opener && document.contains(opener) && opener.getClientRects().length ? opener : o.opener;
      if (f && f.focus) { f.focus(); }
    }

    function close() {
      if (!isOpen()) { return; }
      var n = depth; depth = 0;
      hide();
      if (n) { skip++; history.go(-n); }
    }

    window.addEventListener("popstate", function (e) {
      if (skip) { skip--; e.stopImmediatePropagation(); return; }
      if (!isOpen()) { return; }                    // (a Forward onto an old entry of the window: the page's own handler sees it)
      e.stopImmediatePropagation();
      depth = Math.max(0, depth - 1);
      if (depth > 0 && phone() && !list) { toList(); return; }
      close();                                      // (also steps over a category entry left by a turn of the phone)
    });

    // ---- search: names, explanations and synonyms
    function rows() {
      var out = [];
      cats.forEach(function (c) {
        panes(c.id).forEach(function (p) {
          Array.prototype.forEach.call(p.querySelectorAll(".set-row, .set-find"), function (r) {
            if (r.style.display === "none") { return; }
            if (r.closest(".tts-ctl") && document.documentElement.classList.contains("no-tts")) { return; }      // read-aloud rows of a server without a voice
            var n = r.querySelector(".set-name"), s = r.querySelector(".set-sub");
            var name = (n ? n.textContent : r.textContent).trim();
            out.push({ el: r, cat: c, name: name, text: (name + " " + (s ? s.textContent : "") + " " + (r.getAttribute("data-words") || "")).toLowerCase() });
          });
        });
      });
      return out;
    }
    function paintHits() {
      var t = search.value.trim().toLowerCase();
      hits.textContent = "";
      nav.style.display = t ? "none" : "";
      hits.style.display = t ? "" : "none";
      if (!t) { return; }
      cats.forEach(function (c) { if (c.fill && !c.built) { c.built = true; c.show(); } });
      var found = rows().filter(function (r) { return r.text.indexOf(t) >= 0; });
      // a word of the category itself ("voice") finds its first row
      cats.forEach(function (c) {
        if ((c.name + " " + (c.words || "")).toLowerCase().indexOf(t) < 0 || found.some(function (r) { return r.cat === c; })) { return; }
        found.push({ el: null, cat: c, name: c.name });
      });
      if (!found.length) { hits.appendChild(el("div", "sw-none", T.nothing)); return; }
      found.forEach(function (r) {
        var b = el("button"); b.type = "button";
        b.appendChild(el("span", "sw-name", r.name)); b.appendChild(el("span", "sw-sum", r.cat.name));
        b.onclick = function () {
          select(r.cat.id, true);
          if (!r.el) { return; }
          var row = r.el;
          if (!dlg.contains(row)) { rows().some(function (x) { if (x.cat !== r.cat || x.name !== r.name) { return false; } row = x.el; return true; }); }      // show() rebuilt the pane
          mark(row);
        };
        hits.appendChild(b);
      });
    }
    function mark(r) {
      if (!r) { return; }
      var p = r.closest(".setpane"); if (p && !p.classList.contains("on")) { select(p.getAttribute("data-cat")); }
      clearTimeout(markT);
      Array.prototype.forEach.call(dlg.querySelectorAll(".set-mark"), function (x) { x.classList.remove("set-mark"); });
      r.classList.add("set-mark");
      r.scrollIntoView({ block: "center" });
      var f = r.querySelector("button, select, input, textarea"); focus(f, box, { preventScroll: true });
      markT = setTimeout(function () { r.classList.remove("set-mark"); }, 4000);
    }
    search.oninput = paintHits;
    back.onclick = function () { if (depth > 1) { history.back(); } else { toList(); } };
    closeBtn.onclick = close;
    dlg.addEventListener("keydown", function (e) { if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); close(); } });
    document.addEventListener("keydown", function (e) { if (e.key === "Escape" && isOpen() && !dlg.contains(document.activeElement) && !document.querySelector(".con-modal-back, .micLangPop")) { close(); } });
    dlg.addEventListener("click", function (e) { if (e.target === dlg) { close(); } });
    window.addEventListener("resize", function () {
      if (!isOpen()) { return; }
      if (!phone() && !cur) { select(cats[0].id); list = true; }      // turned from the phone list to a wide window: the right pane must not stay empty
      layout();
    });
    dlg.addEventListener("change", function () { setTimeout(refresh, 0); });
    dlg.addEventListener("click", function () { setTimeout(refresh, 300); });

    return { open: open, close: close, isOpen: isOpen, current: function () { return cur; }, refresh: refresh };
  }

  // A refused change: the reason under the row (the caller returns the control to the old value first).
  function rowError(control, text) {
    var row = control && control.closest(".set-row"); if (!row) { return; }
    var e = row.querySelector(".set-err");
    if (!e) { e = el("div", "set-err"); e.setAttribute("role", "alert"); (row.querySelector(".set-text") || row).appendChild(e); }
    e.textContent = text || ""; e.style.display = text ? "" : "none";
  }

  /* The Voice category, the same on both pages: recognition engine, language, microphone, the microphone button, then the read-aloud rows.
     voice(pane, { api, micToggle: the page's own control for "show the microphone button", autoPlay: { get: fn -> bool, toggle: fn } }) */
  function voice(pane, o) {
    pane.textContent = "";
    function section(text) { var h = el("h4", "sw-sect", text); pane.appendChild(h); return h; }
    function select(id, list, value) {
      var s = el("select"); s.id = id;
      list.forEach(function (v) { var op = el("option", "", v[1]); op.value = v[0]; if (v[2]) { op.disabled = true; } s.appendChild(op); });
      s.value = value;
      return s;
    }
    // recognition engine
    section(T.secMic);
    var eng = select("sttEngine", [["", T.engineDefault]], "");
    var er = UX.setRow(pane, T.engine, T.engineLoading, "voice recognition speech whisper stt engine", eng);
    function engNote() {
      var d = UX.sttEngines, saved = UX.sttEngine(), t = "", x = null;
      (d.engines || []).forEach(function (y) { if (y.id === (eng.value || d["default"])) { x = y; } });
      if (saved && saved !== eng.value) { t = T.engineSavedGone(UX.sttName(saved)); }
      if (x) {
        t += [x.where, x.note].filter(Boolean).join(" · ");
        var l = UX.micLang();
        if (x.languages && x.languages.length && l && l !== "auto" && x.languages.indexOf(l) < 0) { t += T.engineNoLang(UX.micLangName()); }
      }
      er.sub.textContent = t;
    }
    UX.sttLoad(o.api).then(function (d) {
      eng.textContent = "";
      var def = UX.sttName(d["default"]);
      var op = el("option", "", T.engineDefaultIs(def)); op.value = ""; eng.appendChild(op);
      d.engines.forEach(function (x) {
        var y = el("option", "", (x.name || x.id) + (x.available === false ? T.engineNa + (x.why ? ": " + x.why : "") : "")); y.value = x.id; y.disabled = x.available === false; eng.appendChild(y);
      });
      eng.value = UX.sttEngineSend() || "";
      engNote();
    }).catch(function () { er.sub.textContent = T.engineNoList; });
    eng.onchange = function () { UX.set("ux_stt_engine", eng.value); if (UX.sttEngines) { engNote(); } };
    // recognition language and microphone (the same keys as the list under a long press on the microphone)
    var lang = select("micLangSel", UX.MIC_LANGS, UX.micLang());
    UX.setRow(pane, T.lang, "", "language voice english", lang);
    lang.onchange = function () {
      UX.set("ux_mic_lang", lang.value); if (UX.sttEngines) { engNote(); }
      var mb = document.getElementById("micBtn"); if (mb) { mb.setAttribute("data-lang", lang.value === "auto" ? "A" : lang.value); mb.title = UX.micIdleTitle(); }      // the small badge on the button
    };
    var dev = select("micDevSel", [["", T.micSystem]], "");
    var dr = UX.setRow(pane, T.mic, "", "microphone device voice", dev);
    var md = navigator.mediaDevices;
    if (md && md.enumerateDevices) {
      md.enumerateDevices().then(function (list) {
        var cur = UX.micDevice(), noLabel = false, n = 0;
        list.forEach(function (d) {
          if (d.kind !== "audioinput" || !d.deviceId || d.deviceId === "default" || d.deviceId === "communications") { if (d.kind === "audioinput" && !d.label) { noLabel = true; } return; }
          n++; if (!d.label) { noLabel = true; }
          var op = el("option", "", d.label || T.micNumber(n)); op.value = d.deviceId; dev.appendChild(op);
        });
        dev.value = cur;
        if (cur && dev.value !== cur) { dev.value = ""; dr.sub.textContent = T.micGone; }
        else if (noLabel) { dr.sub.textContent = T.micAllow; }
      }).catch(function (e) { dr.sub.textContent = T.micListFail + ((e && e.message) || e); });
    } else { dr.sub.textContent = T.micNoList; }
    dev.onchange = function () { UX.set("ux_mic_device", dev.value); };
    if (o.micToggle) { UX.setRow(pane, T.micButton, "", "microphone button voice", o.micToggle); }
    section(T.secRead).classList.add("tts-ctl");      // the whole read-aloud part is hidden while the server has no voice (class no-tts, ui/common.js)
    if (o.autoPlay) {
      var ap = el("button"); ap.type = "button"; ap.id = "setAutoPlay"; ap.setAttribute("role", "switch");
      var paint = function () { setSwitch(ap, o.autoPlay.get()); };
      paint(); ap.onclick = function () { o.autoPlay.toggle(); paint(); };
      UX.setRow(pane, T.autoPlay, T.autoPlaySub, "auto play read aloud voice", ap).row.classList.add("tts-ctl");
    }
    var box = el("div", "tts-ctl"); pane.appendChild(box);
    UX.voicePane(box, o.api);
  }

  window.SettingsUI = { init: init, rowError: rowError, voice: voice, setSwitch: setSwitch, isOn: isOn, focus: focus };
})();
