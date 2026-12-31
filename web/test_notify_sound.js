/* node web/test_notify_sound.js - equivalence classes of session titles (invented titles) + the notes really started (fake AudioContext). */
var fs = require("fs"), path = require("path"), vm = require("vm"), assert = require("assert");
var freqs = [], par = { setValueAtTime: function () {}, linearRampToValueAtTime: function () {}, exponentialRampToValueAtTime: function () {} };
function AC() { this.state = "running"; this.currentTime = 0; this.destination = {}; }
AC.prototype.createGain = function () { return { gain: Object.assign({}, par), connect: function () {} }; };
AC.prototype.createOscillator = function () { var o = { frequency: {}, connect: function () {}, start: function () { freqs.push(o.frequency.value); }, stop: function () {} }; return o; };
var store = {}, swCb = null, reg = { showNotification: function () { return Promise.resolve(); } };
var w = { AudioContext: AC, isSecureContext: true, focus: function () {} };
function N() {} N.permission = "granted"; w.Notification = N;
var ls = { getItem: function (k) { return k in store ? store[k] : null; }, setItem: function (k, v) { store[k] = String(v); }, removeItem: function (k) { delete store[k]; }, key: function (i) { return Object.keys(store)[i]; } };
Object.defineProperty(ls, "length", { get: function () { return Object.keys(store).length; } });
var nav = { serviceWorker: { register: function () { return Promise.resolve(reg); }, ready: Promise.resolve(reg), addEventListener: function (t, f) { swCb = f; } } };
var ctx = { window: w, navigator: nav, localStorage: ls, document: { hidden: true, hasFocus: function () { return false; } }, Notification: N, location: { href: "/" }, setTimeout: setTimeout, Promise: Promise, console: console, JSON: JSON };
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(path.join(__dirname, "ui", "notify.js"), "utf8"), ctx);
var n = w.Notify, bad = 0;
function ok(c, m) { console.log((c ? "PASS " : "FAIL ") + m); if (!c) { bad++; } }
[["___Executor - Project Alpha 29 - lead 263", "child"], ["___Helper - Robot arm", "child"], ["___Analyst - Orchestrator: why", "child"], ["Executor 5", "child"], ["- Helper - x", "child"], ["___Executor - first tests (16)", "child"],
 ["Architect of first tests (16)", "turn"], ["- Web interface 16", "turn"], ["Project Alpha 29 - lead", "turn"], ["Lead of a sci-fi mod (6)", "turn"], ["Manager of technicians (3)", "turn"], ["_draft", "turn"], ["Review: executors and helpers", "turn"], ["", "turn"]
].forEach(function (c) { ["Session finished: ", "Session error: "].forEach(function (p) { ok(n.soundKind(p + c[0]) === c[1], p + c[0] + " -> " + c[1]); }); });
ok(n.soundKind(undefined) === "turn", "no title -> turn");
/* review L9: no built-in naming convention of one owner; a title that only starts with underscores is an ordinary title; the pattern is configurable */
ok(n.soundKind("Session finished: ___Plan - X") === "turn" && n.soundKind("___Plan - X") === "turn", "underscore prefix alone -> turn (no built-in convention)");
store["notify_child_pattern"] = "[\\s_]*plan\\b";
ok(n.soundKind("Session finished: ___Plan - X") === "child" && n.soundKind("Plan B") === "child" && n.soundKind("Replan") === "turn", "own pattern from localStorage: matches at the start only");
store["notify_child_pattern"] = "(";
ok(n.soundKind("___Executor - X") === "child" && n.soundKind("Lead") === "turn", "invalid pattern -> the default role words are used");
delete store["notify_child_pattern"];
function notes(k) { freqs = []; n.beep(k); return freqs.join(","); }
ok(notes("turn") === "261.63,130.81", "lead: old low note"); ok(notes() === "261.63,130.81", "no kind: old low note");
ok(notes("child") === "523.26,261.62", "child: an octave higher"); ok(notes("apr") === "659.25,880", "permission sound unchanged");
store["notify_prefs"] = JSON.stringify({ enabled: true, approvals: true, spawn: true, turn: true, errors: true, sound: true, apprSound: true });
n.init({ api: function () { return Promise.resolve({}); } });
function wait() { return new Promise(function (r) { setTimeout(r, 150); }); }
(async function () {
  n.lastBeep = null; n.show("turn", "Session finished: ___Executor - X", "", "t1", "/"); await wait(); ok(n.lastBeep === "child", "page alert, executor -> " + n.lastBeep);
  n.lastBeep = null; n.show("turn", "Session finished: architect", "", "t2", "/"); await wait(); ok(n.lastBeep === "turn", "page alert, architect -> " + n.lastBeep);
  n.lastBeep = null; swCb({ data: { type: "pushed", kind: "turn", tag: "t3", title: "Session finished: ___Helper - X" } }); await wait(); ok(n.lastBeep === "child", "push, helper -> " + n.lastBeep);
  n.lastBeep = null; swCb({ data: { type: "pushed", kind: "turn", tag: "t4" } }); await wait(); ok(n.lastBeep === "turn", "push without title (old service worker) -> " + n.lastBeep);
  console.log("failures: " + bad); process.exit(bad ? 1 : 0);
})();
