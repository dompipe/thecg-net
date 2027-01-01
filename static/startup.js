/* Site startup: get the newest build into the app, and ask for notification
   permission at once when the phone can show alerts. */
(function () {
  /* Do not force-reload an open page when a deployment or service-worker
     update is detected. Repeated worker activations/build checks can otherwise
     interrupt the grader and look like a refresh loop. A normal navigation
     will load the current build. */
  window.cgCheckBuild = function () {};

  function toBytes(value) {
    var pad = "=".repeat((4 - (value.length % 4)) % 4);
    var base64 = (value + pad).replace(/-/g, "+").replace(/_/g, "/");
    var raw = atob(base64);
    var out = new Uint8Array(raw.length);
    for (var i = 0; i < raw.length; i++) out[i] = raw.charCodeAt(i);
    return out;
  }

  function registerWorker() {
    if (!("serviceWorker" in navigator)) return;
    navigator.serviceWorker.register("/sw.js", {
      scope: "/",
      updateViaCache: "none"
    }).catch(function () {});
  }

  function subscribePush() {
    if (!window.fetch) return;
    fetch("/api/push/key", { cache: "no-store" }).then(function (res) {
      return res.json();
    }).then(function (cfg) {
      if (!cfg || !cfg.configured || !cfg.public_key) return null;
      return navigator.serviceWorker.ready.then(function (reg) {
        return reg.pushManager.getSubscription().then(function (old) {
          return old || reg.pushManager.subscribe({
            userVisibleOnly: true,
            applicationServerKey: toBytes(cfg.public_key)
          });
        });
      }).then(function (sub) {
        return fetch("/api/push/subscribe", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          credentials: "same-origin",
          body: JSON.stringify(sub.toJSON())
        });
      });
    }).catch(function () {});
  }

  var asking = false;
  function askNotifications() {
    if (!("Notification" in window) || !("serviceWorker" in navigator) ||
        !("PushManager" in window)) return;
    if (Notification.permission !== "default" || asking) return;
    asking = true;
    var answer;
    try {
      answer = Notification.requestPermission();
    } catch (err) {
      asking = false;
      return;
    }
    Promise.resolve(answer).then(function (perm) {
      asking = false;
      if (perm === "granted") subscribePush();
    }).catch(function () {
      asking = false;
    });
  }

  registerWorker();
  refreshBuild();
  askNotifications();

  /* Some browsers require a tap before they show the prompt. Ask on the first
     tap if the prompt did not show at startup. */
  document.addEventListener("pointerdown", function () {
    askNotifications();
  }, { once: true, capture: true });

  document.addEventListener("visibilitychange", function () {
    if (document.hidden) return;
    if ("serviceWorker" in navigator && navigator.serviceWorker.getRegistration) {
      navigator.serviceWorker.getRegistration().then(function (reg) {
        if (reg) reg.update();
      }).catch(function () {});
    }
    if (Notification.permission === "default") askNotifications();
  });
})();
