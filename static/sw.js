/* Phone alert service worker: shows owner alerts as Android notifications. */
self.addEventListener("install", function () {
  self.skipWaiting();
});

self.addEventListener("activate", function (event) {
  event.waitUntil(self.clients.claim());
});

/* A fetch listener lets Chrome offer the app install prompt. We do not cache
   or change any response; the browser loads every request from the network. */
self.addEventListener("fetch", function () {});

self.addEventListener("push", function (event) {
  var data = {};
  try {
    data = event.data ? event.data.json() : {};
  } catch (err) {
    data = { title: "The Card Game", body: event.data ? event.data.text() : "" };
  }
  var title = data.title || "The Card Game";
  var options = {
    body: data.body || "",
    icon: "/static/icons/icon-192.png",
    badge: "/static/icons/icon-192.png",
    tag: data.tag || "cg-owner-alert",
    renotify: true,
    data: { url: data.url || "/alerts" }
  };
  if (data.image) {
    options.image = data.image;
  }
  event.waitUntil(self.registration.showNotification(title, options));
});

self.addEventListener("notificationclick", function (event) {
  event.notification.close();
  var url = (event.notification.data && event.notification.data.url) || "/id-checks";
  event.waitUntil((function () {
    return self.clients.matchAll({ type: "window", includeUncontrolled: true }).then(function (all) {
      for (var i = 0; i < all.length; i++) {
        var client = all[i];
        try {
          if (new URL(client.url).origin === self.location.origin) {
            return client.focus().then(function (focused) {
              if (focused && focused.navigate) {
                return focused.navigate(url).catch(function () {});
              }
            });
          }
        } catch (err) { /* try the next window */ }
      }
      return self.clients.openWindow(url);
    });
  })());
});
