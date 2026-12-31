/* A minimal DOM for running the page scripts under node in tests (no browser, no npm packages).
   Elements are built only through createElement / createTextNode, as the page code does. innerHTML builds elements only for
   empty-tag skeletons like '<span class="t"></span>' (used by a few widgets); any other markup (icons) is kept as an opaque string.
   Every innerHTML assignment is counted in DOM.innerHTMLSets, so a test can assert that message text never went through HTML parsing. */
"use strict";

function Node(type) { this.nodeType = type; this.childNodes = []; this.parentNode = null; }
Object.defineProperty(Node.prototype, "firstChild", { get: function () { return this.childNodes[0] || null; } });
Object.defineProperty(Node.prototype, "lastChild", { get: function () { return this.childNodes[this.childNodes.length - 1] || null; } });
Object.defineProperty(Node.prototype, "nextSibling", { get: function () { var p = this.parentNode; if (!p) { return null; } return p.childNodes[p.childNodes.indexOf(this) + 1] || null; } });
Object.defineProperty(Node.prototype, "previousSibling", { get: function () { var p = this.parentNode; if (!p) { return null; } return p.childNodes[p.childNodes.indexOf(this) - 1] || null; } });
Node.prototype._detach = function (n) { if (n.parentNode) { var a = n.parentNode.childNodes; a.splice(a.indexOf(n), 1); n.parentNode = null; } };
Node.prototype.appendChild = function (n) { return this.insertBefore(n, null); };
Node.prototype.insertBefore = function (n, ref) {
  if (n.nodeType === 11) { var kids = n.childNodes.slice(); var self = this; kids.forEach(function (k) { self.insertBefore(k, ref); }); return n; }
  this._detach(n);
  var i = ref ? this.childNodes.indexOf(ref) : -1;
  if (i < 0) { this.childNodes.push(n); } else { this.childNodes.splice(i, 0, n); }
  n.parentNode = this; return n;
};
Node.prototype.removeChild = function (n) { this._detach(n); return n; };
Node.prototype.replaceChild = function (n, old) { this.insertBefore(n, old); this._detach(old); return old; };
Node.prototype.remove = function () { this._detach(this); };
Node.prototype.after = function (n) { if (this.parentNode) { this.parentNode.insertBefore(n, this.nextSibling); } };
Object.defineProperty(Node.prototype, "textContent", {
  get: function () { return this.nodeType === 3 ? this.nodeValue : this.childNodes.map(function (c) { return c.textContent; }).join(""); },
  set: function (v) { if (this.nodeType === 3) { this.nodeValue = String(v); return; } this.childNodes.forEach(function (c) { c.parentNode = null; }); this.childNodes = []; if (v !== "" && v != null) { this.appendChild(new Text(String(v))); } }
});

function Text(v) { Node.call(this, 3); this.nodeValue = v; }
Text.prototype = Object.create(Node.prototype);

function Frag() { Node.call(this, 11); }
Frag.prototype = Object.create(Node.prototype);

function ClassList(el) { this.el = el; }
ClassList.prototype._get = function () { return String(this.el.className || "").split(/\s+/).filter(Boolean); };
ClassList.prototype.contains = function (c) { return this._get().indexOf(c) >= 0; };
ClassList.prototype.add = function () { var a = this._get(); Array.prototype.forEach.call(arguments, function (c) { if (a.indexOf(c) < 0) { a.push(c); } }); this.el.className = a.join(" "); };
ClassList.prototype.remove = function () { var r = Array.prototype.slice.call(arguments); this.el.className = this._get().filter(function (c) { return r.indexOf(c) < 0; }).join(" "); };
ClassList.prototype.toggle = function (c, on) { var has = this.contains(c); if (on === undefined) { on = !has; } if (on) { this.add(c); } else { this.remove(c); } return on; };

var DOM = { innerHTMLSets: 0 };

function Element(tag) {
  Node.call(this, 1); this.tagName = String(tag).toUpperCase(); this.className = ""; this.attrs = {}; this.style = {}; this.dataset = {};
  this.classList = new ClassList(this); this.listeners = {}; this.scrollTop = 0; this.scrollHeight = 0; this.clientHeight = 0;
}
Element.prototype = Object.create(Node.prototype);
Object.defineProperty(Element.prototype, "children", { get: function () { return this.childNodes.filter(function (c) { return c.nodeType === 1; }); } });
Object.defineProperty(Element.prototype, "id", { get: function () { return this.attrs.id || ""; }, set: function (v) { this.attrs.id = String(v); } });
Object.defineProperty(Element.prototype, "previousElementSibling", { get: function () { var p = this.parentNode; if (!p) { return null; } var k = p.children; return k[k.indexOf(this) - 1] || null; } });
Element.prototype.setAttribute = function (k, v) { if (k === "class") { this.className = String(v); } else { this.attrs[k] = String(v); } };
Element.prototype.getAttribute = function (k) { if (k === "class") { return this.className; } return k in this.attrs ? this.attrs[k] : null; };
Element.prototype.removeAttribute = function (k) { delete this.attrs[k]; };
Element.prototype.hasAttribute = function (k) { return k in this.attrs; };
Element.prototype.addEventListener = function (t, f) { (this.listeners[t] = this.listeners[t] || []).push(f); };
Element.prototype.removeEventListener = function (t, f) { var a = this.listeners[t] || []; var i = a.indexOf(f); if (i >= 0) { a.splice(i, 1); } };
Element.prototype.focus = function () {};
Element.prototype.dispatchEvent = function (ev) { var self = this; (this.listeners[ev.type] || []).slice().forEach(function (f) { f.call(self, ev); }); if (this["on" + ev.type]) { this["on" + ev.type](ev); } return true; };
Element.prototype.click = function () { if (this.onclick) { this.onclick({ preventDefault: function () {}, stopPropagation: function () {}, currentTarget: this }); } };
Element.prototype.scrollIntoView = function () { DOM.scrolledTo = this; };
Element.prototype.normalize = function () {
  var out = [];
  this.childNodes.forEach(function (c) { var last = out[out.length - 1]; if (c.nodeType === 3 && last && last.nodeType === 3) { last.nodeValue += c.nodeValue; c.parentNode = null; } else if (!(c.nodeType === 3 && c.nodeValue === "")) { out.push(c); } });
  this.childNodes = out;
};
Element.prototype.contains = function (n) { for (; n; n = n.parentNode) { if (n === this) { return true; } } return false; };
Object.defineProperty(Element.prototype, "offsetWidth", { get: function () { return 0; } });
Object.defineProperty(Element.prototype, "offsetHeight", { get: function () { return 0; } });
Element.prototype.getBoundingClientRect = function () { return { left: 0, top: 0, right: 0, bottom: 0, width: 0, height: 0 }; };
Object.defineProperty(Element.prototype, "innerHTML", {
  get: function () { return serialize(this, true); },
  set: function (v) {
    DOM.innerHTMLSets++;
    this.textContent = "";
    var s = String(v), re = /<(\w+)(?:\s+class="([^"<>]*)")?\s*><\/\1>/g, m, pos = 0;
    while ((m = re.exec(s)) !== null) {
      if (m.index !== pos) { break; }
      var e = new Element(m[1]); if (m[2]) { e.className = m[2]; } this.appendChild(e); pos = re.lastIndex;
    }
    if (pos !== s.length) { this.textContent = ""; this._raw = s; }          // anything else (icon svg markup): kept as an opaque string, never parsed into elements
  }
});
Object.defineProperty(Element.prototype, "outerHTML", { get: function () { return serialize(this, false); } });
Element.prototype.closest = function (sel) { for (var e = this; e && e.nodeType === 1; e = e.parentNode) { if (matches(e, sel)) { return e; } } return null; };
Element.prototype.matches = function (sel) { return matches(this, sel); };
Element.prototype.querySelectorAll = function (sel) {
  var out = [];
  (function walk(n) { n.children.forEach(function (c) { if (matches(c, sel)) { out.push(c); } walk(c); }); })(this);
  return out;
};
Element.prototype.querySelector = function (sel) { return this.querySelectorAll(sel)[0] || null; };

// simple selectors only: tag, .class, #id, [attr] / [attr="v"], compounds of them, and comma lists
function matches(el, sel) {
  return String(sel).split(",").some(function (one) {
    one = one.trim();
    var re = /([a-zA-Z][\w-]*)|\.([\w-]+)|#([\w-]+)|\[([\w-]+)(?:="([^"]*)")?\]/g, m, pos = 0;
    while ((m = re.exec(one)) !== null) {
      if (m.index !== pos) { throw new Error("domstub: unsupported selector " + one); }
      pos = re.lastIndex;
      if (m[1] && el.tagName !== m[1].toUpperCase()) { return false; }
      if (m[2] && !el.classList.contains(m[2])) { return false; }
      if (m[3] && el.id !== m[3]) { return false; }
      if (m[4]) { var key = m[4].indexOf("data-") === 0 ? null : m[4]; var v = key ? el.getAttribute(key) : el.dataset[m[4].slice(5).replace(/-(\w)/g, function (x, c) { return c.toUpperCase(); })]; if (v == null) { return false; } if (m[5] !== undefined && String(v) !== m[5]) { return false; } }
    }
    if (pos !== one.length) { throw new Error("domstub: unsupported selector " + one); }
    return true;
  });
}

function esc(s) { return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;"); }
function serialize(n, inner) {
  if (n.nodeType === 3) { return esc(n.nodeValue); }
  var body = n._raw !== undefined && !n.childNodes.length ? "[raw]" : n.childNodes.map(function (c) { return serialize(c, false); }).join("");
  if (inner || n.nodeType === 11) { return body; }
  var t = n.tagName.toLowerCase(), a = "";
  if (n.className) { a += ' class="' + esc(n.className) + '"'; }
  Object.keys(n.attrs).sort().forEach(function (k) { a += " " + k + '="' + esc(n.attrs[k]) + '"'; });
  if (n.href !== undefined) { a += ' href="' + esc(n.href) + '"'; }
  if (n.value !== undefined && t === "li") { a += ' value="' + esc(n.value) + '"'; }
  return "<" + t + a + ">" + body + "</" + t + ">";
}

function makeDocument() {
  var doc = { nodeType: 9, hidden: false, listeners: {} };
  doc.createElement = function (t) { if (!/^[A-Za-z][A-Za-z0-9-]*$/.test(String(t))) { var er = new Error("InvalidCharacterError: \"" + t + "\" is not a valid tag name"); er.name = "InvalidCharacterError"; throw er; } return new Element(t); };      // a browser throws for such names too
  doc.createTextNode = function (v) { return new Text(String(v)); };
  doc.createDocumentFragment = function () { return new Frag(); };
  doc.documentElement = new Element("html"); doc.head = new Element("head"); doc.body = new Element("body");
  doc.documentElement.appendChild(doc.head); doc.documentElement.appendChild(doc.body);
  doc.getElementById = function (id) { return doc.documentElement.querySelector("#" + id); };
  doc.querySelector = function (s) { return doc.documentElement.querySelector(s); };
  doc.querySelectorAll = function (s) { return doc.documentElement.querySelectorAll(s); };
  doc.createTreeWalker = function (root) {          // text nodes only (NodeFilter.SHOW_TEXT), document order
    var list = []; (function walk(n) { n.childNodes.forEach(function (c) { if (c.nodeType === 3) { list.push(c); } else { walk(c); } }); })(root);
    var i = -1; return { currentNode: null, nextNode: function () { i++; this.currentNode = list[i] || null; return this.currentNode; } };
  };
  doc.addEventListener = function (t, f) { (doc.listeners[t] = doc.listeners[t] || []).push(f); };
  doc.removeEventListener = function () {};
  return doc;
}

/** Installs window / document / localStorage / fetch stubs as globals (the page scripts read them as globals). */
function install() {
  var store = {};
  var doc = makeDocument();
  var win = global;
  win.window = win; win.document = doc; win.self = win;
  win.localStorage = { getItem: function (k) { return k in store ? store[k] : null; }, setItem: function (k, v) { store[k] = String(v); }, removeItem: function (k) { delete store[k]; },
                       key: function (i) { return Object.keys(store)[i] || null; }, get length() { return Object.keys(store).length; } };
  win.sessionStorage = { getItem: function () { return null; }, setItem: function () {}, removeItem: function () {} };
  win.fetch = function () { return new Promise(function () {}); };          // never answers: tests do not talk to a server
  win.location = { pathname: "/claude/live", search: "", href: "http://127.0.0.1/claude/live" };
  win.navigator = { userAgent: "node", clipboard: { writeText: function () {} } };
  win.addEventListener = function () {}; win.removeEventListener = function () {};
  win.matchMedia = function () { return { matches: false, addListener: function () {}, addEventListener: function () {} }; };
  win.requestAnimationFrame = function (f) { return setTimeout(f, 0); };
  win.getComputedStyle = function () { return {}; };
  win.NodeFilter = { SHOW_TEXT: 4 };
  win.Event = function (t) { this.type = t; };
  win.CSS = { escape: function (s) { return String(s).replace(/["\\]/g, "\\$&"); } };
  return { document: doc, store: store };
}

module.exports = { install: install, DOM: DOM, serialize: serialize, Element: Element };
