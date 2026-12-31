/* Service worker of the web interface (scope /): shows Web Push messages and opens the right page on a click.
   Served at /sw.js without login; it holds no secret. */
self.addEventListener("install", function () { self.skipWaiting(); });
self.addEventListener("activate", function (e) { e.waitUntil(self.clients.claim()); });

self.addEventListener("push", function (e) {
  var d = {};
  try { d = e.data ? e.data.json() : {}; } catch (x) { d = { title: "Notification", body: e.data ? e.data.text() : "" }; }
  e.waitUntil((async function () {
    var cs = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
    cs.forEach(function (c) { c.postMessage({ type: "pushed", kind: d.type || "", tag: d.tag || "", title: d.title || "" }); });   // an open (maybe hidden) page may play its sound
    if (d.type !== "test" && cs.some(function (c) { return c.visibilityState === "visible" && c.focused; })) { return; }     // he is looking at the page
    await self.registration.showNotification(d.title || "Notification", {
      body: d.body || "", tag: d.tag || undefined, renotify: !!d.tag, data: { url: d.url || "/" }
    });
  })());
});

self.addEventListener("notificationclick", function (e) {
  e.notification.close();
  var url = new URL((e.notification.data && e.notification.data.url) || "/", self.location.origin).href;
  e.waitUntil(self.clients.matchAll({ type: "window", includeUncontrolled: true }).then(function (cs) {
    for (var i = 0; i < cs.length; i++) {
      if (new URL(cs[i].url).origin === self.location.origin) {
        cs[i].postMessage({ type: "open", url: url });
        return cs[i].focus();
      }
    }
    return self.clients.openWindow(url);
  }));
});
