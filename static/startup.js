/* Site startup: get the newest build into the app, and ask for notification
   permission at once when the phone can show alerts. */
(function () {
  var meta = document.querySelector('meta[name="app-build"]');
  var pageBuild = meta ? meta.getAttribute("content") : "";
  var reloading = false;

  function toBytes(value) {
    var pad = "=".repeat((4 - (value.length % 4)) % 4);
    var base64 = (value + pad).replace(/-/g, "+").replace(/_/g, "/");
    var raw = atob(base64);
    var out = new Uint8Array(raw.length);
    for (var i = 0; i < raw.length; i++) out[i] = raw.charCodeAt(i);
    return out;
  }

  /* The page may hold photos or a camera shot on its way; a reload for a new
     build would throw that work away, so the update waits for a clean page. */
  function pageHasWork() {
    return typeof window.cgPageHasWork === "function" && !!window.cgPageHasWork();
  }

  function refreshBuild() {
    if (!pageBuild || !window.fetch) return;
    fetch("/api/health", { cache: "no-store" }).then(function (res) {
      return res.json();
    }).then(function (data) {
      if (!data || !data.build || data.build === pageBuild) return;
      if (pageHasWork()) return;
      var guard = "cg-build-" + data.build;
      try {
        if (sessionStorage.getItem(guard) === "1") return;
        sessionStorage.setItem(guard, "1");
      } catch (err) { /* private mode */ }
      if (reloading) return;
      reloading = true;
      window.location.reload();
    }).catch(function () {});
  }

  /* The grader calls this after a save: the grading is safe in My list, so a
     new build may reload the page then. */
  window.cgCheckBuild = refreshBuild;

  function registerWorker() {
    if (!("serviceWorker" in navigator)) return;
    var hadController = !!navigator.serviceWorker.controller;
    navigator.serviceWorker.addEventListener("controllerchange", function () {
      if (!hadController || reloading) {
        hadController = true;
        return;
      }
      if (pageHasWork()) return;
      reloading = true;
      window.location.reload();
    });
    navigator.serviceWorker.register("/sw.js", {
      scope: "/",
      updateViaCache: "none"
    }).then(function (reg) {
      try { reg.update(); } catch (err) { /* old browser */ }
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

  window.addEventListener("pageshow", refreshBuild);
  document.addEventListener("visibilitychange", function () {
    if (document.hidden) return;
    refreshBuild();
    if ("serviceWorker" in navigator && navigator.serviceWorker.getRegistration) {
      navigator.serviceWorker.getRegistration().then(function (reg) {
        if (reg) reg.update();
      }).catch(function () {});
    }
    if (Notification.permission === "default") askNotifications();
  });
})();
