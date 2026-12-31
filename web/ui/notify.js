/* Notifications for both pages (/claude/live and the free chat): browser Notification API while a page is open, Web Push (sw.js) when it is closed.
   window.Notify: init({api, onOpen}), render(box), show(type, title, body, tag, url). Types: approvals, spawn, turn, errors.
   WHAT ALERTS (sound + system notification + Web Push): a turn that ENDED with a final answer or an error ("turn" / "errors"), a NEW permission request
   ("approvals"), a new create-session request ("spawn"). Never thinking rows, tool calls / results, text in the middle of a turn, subagent / peer / queued records:
   the callers (claude_live.html notifyScan, index.html stream "done", server.py push loop) only call show() for those events, each with a stable event key. */
(function () {
  "use strict";
  var Notify = window.Notify = {};
  var KEY = "notify_prefs", api = null, regP = null;
  var DEF = { enabled: false, approvals: true, spawn: true, turn: false, errors: true, sound: true, apprSound: true };
  var TYPES = [["approvals", "Permission requests (tools waiting for your approval)"], ["spawn", "Create-session requests"], ["turn", "A session finished its answer while I am not looking at it"], ["errors", "Errors that need action"]];

  function prefs() { var o = {}; try { o = JSON.parse(localStorage.getItem(KEY) || "{}") || {}; } catch (e) { /* ignore */ } return Object.assign({}, DEF, o); }
  function save(p) { try { localStorage.setItem(KEY, JSON.stringify(p)); } catch (e) { /* ignore */ } }
  Notify.prefs = prefs;
  Notify.canNotify = function () { return typeof Notification !== "undefined" && window.isSecureContext; };
  Notify.canPush = function () { return Notify.canNotify() && "serviceWorker" in navigator && "PushManager" in window; };

  function register() {
    if (!("serviceWorker" in navigator) || !window.isSecureContext) { return Promise.resolve(null); }
    if (!regP) { regP = navigator.serviceWorker.register("/sw.js", { scope: "/" }).then(function () { return navigator.serviceWorker.ready; }).catch(function () { return null; }); }
    return regP;
  }
  // One soft, low note (sine 262 Hz + a quiet triangle an octave lower): 20 ms attack, exponential decay to silence over ~550 ms, no clicks.
  var actx = null;
  // An answer of a helper session (executor / helper / analyst) sounds an octave higher (kind "child") than one of any other session ("turn").
  // Told by the session title at its start. Default: the role word itself, after optional spaces, "_" or "-". To match your own title convention put a
  // regular expression (case-insensitive, matched at the start of the title) into localStorage key "notify_child_pattern"; an invalid one is ignored.
  // `text` = the alert title "Session finished: <title>".
  var CHILD_DEFAULT = /^[\s_\-]*(executor|helper|analyst)/i;
  function childPattern() {
    try {
      var src = localStorage.getItem("notify_child_pattern");
      if (src && src.length <= 200) { return new RegExp("^(?:" + src + ")", "i"); }
    } catch (e) {}
    return CHILD_DEFAULT;
  }
  Notify.soundKind = function (text) {
    var t = String(text || "").replace(/^Session (finished|error):\s*/, "");
    return childPattern().test(t) ? "child" : "turn";
  };
  // kind "apr" (permission request): two short higher notes (E5, A5), clearly different from the single low "turn finished" note.
  function beep(kind) {
    try {
      var A = window.AudioContext || window.webkitAudioContext;
      if (!A) { return; }
      if (!actx || actx.state === "closed") { actx = new A(); }
      if (kind === "apr") {
        var ca = actx, ta = ca.currentTime + 0.02;
        if (ca.state === "suspended" && ca.resume) { ca.resume(); }
        [[659.25, 0], [880, 0.2]].forEach(function (nt) {
          var o = ca.createOscillator(), g = ca.createGain(), s = ta + nt[1];
          o.type = "sine"; o.frequency.value = nt[0];
          g.gain.setValueAtTime(0.0001, s); g.gain.linearRampToValueAtTime(0.2, s + 0.015); g.gain.exponentialRampToValueAtTime(0.0001, s + 0.3); g.gain.setValueAtTime(0, s + 0.32);
          o.connect(g); g.connect(ca.destination); o.start(s); o.stop(s + 0.32);
        });
        Notify.lastBeep = "apr"; return;
      }
      var child = kind === "child", k = child ? 2 : 1;
      Notify.lastBeep = child ? "child" : "turn";
      var c = actx, t0 = c.currentTime + 0.02, master = c.createGain(), end = t0 + 0.75;
      if (c.state === "suspended" && c.resume) { c.resume(); }
      master.gain.setValueAtTime(0.0001, t0);
      master.gain.linearRampToValueAtTime(0.14, t0 + 0.02);
      master.gain.exponentialRampToValueAtTime(0.0001, t0 + 0.6);
      master.gain.setValueAtTime(0, end);
      master.connect(c.destination);
      [["sine", 261.63, 1], ["triangle", 130.81, 0.35]].forEach(function (v) {
        var o = c.createOscillator(), g = c.createGain();
        o.type = v[0]; o.frequency.value = v[1] * k; g.gain.value = v[2];
        o.connect(g); g.connect(master); o.start(t0); o.stop(end);
      });
    } catch (e) { /* no audio */ }
  }
  Notify.beep = beep;

  // Exactly one alert per event, even with several tabs and polls: an event key ("cturn:<session>:<n>", "capr:...", a push tag + time) is claimed in
  // localStorage ("nseen:<key>" = tab id + time). The first claim wins; two tabs that claim in the same instant are told apart by re-reading after 60 ms.
  // Old claims (> 3 days) are removed. -> Promise of true when THIS tab owns the event.
  var TAB = Math.random().toString(36).slice(2, 10), PFX = "nseen:";
  function prune() {
    try {
      var now = Date.now(), del = [];
      for (var i = 0; i < localStorage.length; i++) {
        var k = localStorage.key(i);
        if (k && k.indexOf(PFX) === 0) { var t = parseInt(String(localStorage.getItem(k)).split("@")[1], 10); if (!(now - t < 3 * 86400000)) { del.push(k); } }
      }
      del.forEach(function (k) { localStorage.removeItem(k); });
    } catch (e) { /* ignore */ }
  }
  Notify.once = function (key) {
    if (!key) { return Promise.resolve(true); }
    var k = PFX + key;
    function claim() {
      if (localStorage.getItem(k)) { return false; }
      localStorage.setItem(k, TAB + "@" + Date.now());
      if (Math.random() < 0.1) { prune(); }
      return true;
    }
    try {
      if (navigator.locks && navigator.locks.request) {              // an exclusive lock makes check-and-claim atomic across tabs
        return navigator.locks.request("notify-once", function () { return claim(); }).catch(function () { return true; });
      }
      if (localStorage.getItem(k)) { return Promise.resolve(false); }
      localStorage.setItem(k, TAB + "@" + Date.now());               // no Web Locks (plain http): claim, then check after 60 ms that nobody overwrote the claim
      if (Math.random() < 0.1) { prune(); }
      return new Promise(function (res) { setTimeout(function () { res(String(localStorage.getItem(k) || "").split("@")[0] === TAB); }, 60); });
    } catch (e) { return Promise.resolve(true); }
  };

  // Page-side notification (page open in any tab, even hidden). Shown only when the user is not looking at this page.
  // `tag` must identify the EVENT (session + turn number, request id ...): the same tag never alerts twice (renotify is off), a new event has a new tag.
  // The same key is the tag of the Web Push of that event (server.py), so page and push of one event are ONE alert.
  // Works once notifications are enabled on this device and the browser permission is granted.
  // A NEW permission request: always, on every page and in every session, even when the system notification is off or the page is in front:
  // a distinct sound (own setting "apprSound") and a toast "Session <name> asks for permission: <what>" with an Open button that opens the session. One cue per request key
  // (Notify.once: several tabs / the push of the same request give one). `info`: {name, what, quiet} (quiet = the request is already in front of the user: sound only).
  function cue(tag, url, info) {
    var p = prefs(); info = info || {};
    if (!p.approvals) { return; }                                          // the "Permission requests" switch silences the sound and the toast too
    Notify.once("aprs:" + tag).then(function (mine) {
      if (!mine) { return; }
      if (p.sound && p.apprSound) { beep("apr"); }
      if (info.quiet || !window.UX || !UX.toast) { return; }
      var t = UX.toast("Session «" + (info.name || "") + "» asks for permission" + (info.what ? ": " + info.what : "") + " ", 20000), b = document.createElement("button");
      t.className += " apr"; b.type = "button"; b.textContent = "Open"; b.style.cssText = "min-height:32px;padding:4px 14px;margin-left:4px";
      b.onclick = function () { t.remove(); Notify.open(url); };
      t.appendChild(b);
    });
  }
  Notify.show = function (type, title, body, tag, url, info) {
    var p = prefs();
    if (type === "approvals") { cue(tag, url, (info || {}).quiet === undefined && /^fa:/.test(String(tag)) ? Object.assign({ quiet: true }, info) : info); }
    if (!p.enabled || !p[type] || !Notify.canNotify() || Notification.permission !== "granted") { return; }
    if (!document.hidden && document.hasFocus()) { return; }
    Notify.once(tag).then(function (mine) {
      if (!mine) { return; }
      var opts = { body: body || "", tag: tag || undefined, renotify: false, data: { url: url || location.href } };
      if (type === "approvals") { opts.vibrate = [200, 100, 200, 100, 200]; }          // phone: a pattern that differs from a normal notification
      register().then(function (reg) {
        if (reg && reg.showNotification) { return reg.showNotification(title, opts); }
        var n = new Notification(title, opts); n.onclick = function () { window.focus(); Notify.open(url); n.close(); };
      }).catch(function () { /* ignore */ });
      if (p.sound && type !== "approvals") { beep(Notify.soundKind(title)); }          // a permission request already played its own sound in cue()
    });
  };
  Notify.open = function (url) {
    if (!url) { return; }
    try { window.focus(); } catch (e) { /* ignore */ }
    if (typeof Notify.onOpen === "function") { Notify.onOpen(url); } else { location.assign(url); }
  };

  function b64u(s) { s = s.replace(/-/g, "+").replace(/_/g, "/"); var r = atob(s + "===".slice((s.length + 3) % 4)), a = new Uint8Array(r.length); for (var i = 0; i < r.length; i++) { a[i] = r.charCodeAt(i); } return a; }
  function post(path, body) { return api(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }); }
  function subscription() { return register().then(function (reg) { return reg && reg.pushManager ? reg.pushManager.getSubscription() : null; }); }
  function serverPrefs(p) { return { approvals: p.approvals, spawn: p.spawn, turn: p.turn, errors: p.errors }; }

  Notify.init = function (o) {
    api = o.api; Notify.onOpen = o.onOpen;
    if ("serviceWorker" in navigator) {
      navigator.serviceWorker.addEventListener("message", function (e) {
        var d = e.data || {};
        if (d.type === "open") { Notify.open(d.url); }
        // the push of an event the page already announced (same tag = same event key) makes no second sound
        if (d.type === "pushed" && d.kind === "approvals" && d.tag && document.hidden) { cue(String(d.tag), "/", { quiet: true }); return; }     // push of a permission request: the same one-per-request cue
        if (d.type === "pushed" && prefs().sound && prefs().enabled && d.kind !== "test" && document.hidden) { Notify.once(d.tag ? String(d.tag) : "push::" + (d.ts || "")).then(function (mine) { if (mine) { beep(Notify.soundKind(d.title)); } }); }
      });
    }
    if (prefs().enabled && Notify.canNotify() && Notification.permission === "granted") {      // keep the subscription fresh after a server change
      register().then(function () { return subscription(); }).then(function (s) { if (s) { post("/api/push/subscribe", { subscription: s.toJSON(), prefs: serverPrefs(prefs()) }).catch(function () {}); } });
    }
  };

  function enable() {
    if (!Notify.canNotify()) { return Promise.reject(new Error("Notifications need https (or localhost).")); }
    return Notification.requestPermission().then(function (perm) {
      if (perm !== "granted") { throw new Error("Notifications are blocked for this site: allow them in the browser (lock icon next to the address)."); }
      var p = prefs(); p.enabled = true; save(p);
      if (!Notify.canPush()) { return null; }
      return register().then(function (reg) {
        if (!reg) { throw new Error("The service worker could not start."); }
        return reg.pushManager.getSubscription().then(function (s) {
          if (s) { return s; }
          return api("/api/push/key").then(function (k) { return reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: b64u(k.public_key) }); });
        });
      }).then(function (s) { return s ? post("/api/push/subscribe", { subscription: s.toJSON(), prefs: serverPrefs(prefs()) }) : null; });
    });
  }
  function disable() {
    var p = prefs(); p.enabled = false; save(p);
    return subscription().then(function (s) { if (!s) { return null; } var ep = s.endpoint; return s.unsubscribe().then(function () { return post("/api/push/unsubscribe", { endpoint: ep }); }); });
  }

  // Settings panel: builds the Notifications section inside `box`.
  Notify.render = function (box) {
    box.textContent = "";
    function el(t, c, x) { var e = document.createElement(t); if (c) { e.className = c; } if (x != null) { e.textContent = x; } return e; }
    var status = el("div", "nt-status"), msg = el("div", "nt-msg");
    status.style.cssText = "font-size:13px;margin:6px 0"; msg.style.cssText = "font-size:12px;margin:6px 0;min-height:16px";
    var intro = el("div", "", "Get a notification on this device when something needs you: permission cards, create-session requests, finished answers, errors. Works with the page open (any tab) and, over https, with the page closed or the phone locked (Web Push).");
    intro.style.cssText = "font-size:12px;opacity:.8"; box.appendChild(intro);
    box.appendChild(status);
    if (!window.isSecureContext) {
      var h = el("div", "", "This address is plain http: browsers allow notifications only on https. Open the interface over https (for example through a VPN with an HTTPS name or a reverse proxy), then come back here.");
      h.style.cssText = "background:#3a3320;color:#e8d9a0;border:1px solid #5a4e28;border-radius:6px;padding:8px;font-size:12px;margin:6px 0"; box.appendChild(h);
    }
    var row = el("div"); row.style.cssText = "display:flex;gap:8px;flex-wrap:wrap;margin:8px 0";
    var bOn = el("button", "", "Enable on this device"), bTest = el("button", "", "Send test notification"), bOff = el("button", "", "Disable on this device");
    bOn.id = "ntEnable"; bTest.id = "ntTest"; bOff.id = "ntDisable";
    row.appendChild(bOn); row.appendChild(bTest); row.appendChild(bOff); box.appendChild(row);
    var chk = el("div"); box.appendChild(chk);
    function cb(key, label) {      // a row of the Settings window with its on/off switch (ui/settings.js)
      var row = el("div", "set-row"), tx = el("div", "set-text"), c = el("div", "set-ctl"), i = el("button");
      i.type = "button"; i.id = "ntPref_" + key; i.setAttribute("role", "switch"); i.setAttribute("aria-label", label); SettingsUI.setSwitch(i, !!prefs()[key]);
      i.onclick = function () {
        var p = prefs(); p[key] = !SettingsUI.isOn(i); SettingsUI.setSwitch(i, p[key]); save(p);
        subscription().then(function (s) { if (s && key !== "sound" && key !== "apprSound") { return post("/api/push/prefs", { endpoint: s.endpoint, prefs: serverPrefs(p) }); } }).catch(function () {});
      };
      tx.appendChild(el("div", "set-name", label)); c.appendChild(i); row.appendChild(tx); row.appendChild(c); chk.appendChild(row);
    }
    TYPES.forEach(function (t) { cb(t[0], t[1]); }); cb("sound", "Play a sound when the page is open"); cb("apprSound", "Distinct two-note sound for permission requests (needs the sound above)");
    var tr = el("div", "", "Listen: "); tr.style.cssText = "display:flex;gap:8px;flex-wrap:wrap;align-items:center;font-size:13px;margin:8px 0";
    [["ntHearLead", "Lead / architect", "turn"], ["ntHearChild", "Executor / helper", "child"]].forEach(function (v) {
      var b = el("button", "", v[1]); b.type = "button"; b.id = v[0]; b.onclick = function () { beep(v[2]); }; tr.appendChild(b);
    });
    box.appendChild(tr);
    box.appendChild(msg);
    function say(t, bad) { msg.textContent = t || ""; msg.style.color = bad ? "#ff8a8a" : "#8fd19e"; }
    function paint() {
      var p = prefs(), perm = Notify.canNotify() ? Notification.permission : "unsupported";
      subscription().catch(function () { return null; }).then(function (s) {
        var on = p.enabled && perm === "granted";
        status.textContent = perm === "unsupported" ? "Notifications are not available here (needs https or localhost)."
          : perm === "denied" ? "Blocked in the browser settings for this site."
          : on ? ("Enabled on this device" + (s ? " (push: the page may be closed)" : Notify.canPush() ? " (page-open only)" : " (page-open only; push needs https)")) : "Not enabled on this device.";
        bOn.style.display = on ? "none" : ""; bOff.style.display = on ? "" : "none"; bTest.style.display = on ? "" : "none";
        bOn.disabled = perm === "unsupported" || perm === "denied";
      });
    }
    bOn.onclick = function () { bOn.disabled = true; say("Asking the browser…"); enable().then(function () { say("Enabled.", false); paint(); }).catch(function (e) { say(e.message, true); paint(); }); };
    bOff.onclick = function () { disable().then(function () { say("Disabled on this device."); paint(); }).catch(function (e) { say(e.message, true); }); };
    bTest.onclick = function () {
      subscription().then(function (s) {
        if (s) { return post("/api/push/test", { endpoint: s.endpoint }).then(function (r) { say(r.sent ? "Test push sent. It should arrive in a moment." : "The push service did not accept it" + (r.gone ? " (subscription expired: disable and enable again)" : "") + ".", !r.sent); }); }
        if (prefs().sound) { beep(); }
        return register().then(function (reg) { return reg.showNotification("Test notification", { body: "Notifications work on this page.", tag: "notify-test" }); }).then(function () { say("Shown by the page (no push subscription on this device)."); });
      }).catch(function (e) { say(e.message, true); });
    };
    paint();
  };
})();
