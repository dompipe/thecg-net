/* Owner phone alerts page: asks the phone for notification permission,
   saves the push subscription on the site and sends a test alert. */
(function () {
  var root = document.getElementById("push-app");
  if (!root) return;
  var statusEl = document.getElementById("push-status");
  var btnOn = document.getElementById("push-on");
  var btnOff = document.getElementById("push-off");
  var btnTest = document.getElementById("push-test");
  var vapid = root.getAttribute("data-vapid-public") || "";

  function say(text, good) {
    if (!statusEl) return;
    statusEl.textContent = text;
    statusEl.className = "tiny " + (good ? "push-ok" : "push-warn");
  }

  function toBytes(value) {
    var pad = "=".repeat((4 - (value.length % 4)) % 4);
    var base64 = (value + pad).replace(/-/g, "+").replace(/_/g, "/");
    var raw = atob(base64);
    var out = new Uint8Array(raw.length);
    for (var i = 0; i < raw.length; i++) out[i] = raw.charCodeAt(i);
    return out;
  }

  function supported() {
    return "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;
  }

  function swReady() {
    return navigator.serviceWorker.register("/sw.js", { scope: "/" }).then(function () {
      return navigator.serviceWorker.ready;
    });
  }

  function currentSub() {
    return swReady().then(function (reg) {
      return reg.pushManager.getSubscription();
    });
  }

  function showOn() {
    if (btnOn) btnOn.hidden = true;
    if (btnTest) btnTest.hidden = false;
    if (btnOff) btnOff.hidden = false;
  }

  function showOff() {
    if (btnOn) btnOn.hidden = false;
    if (btnTest) btnTest.hidden = true;
    if (btnOff) btnOff.hidden = true;
  }

  function refresh() {
    if (!supported()) {
      say("This browser cannot show phone alerts. Use Chrome on Android.", false);
      if (btnOn) btnOn.disabled = true;
      return;
    }
    if (Notification.permission === "denied") {
      say("Notifications are blocked for this site. Allow them in the browser site settings, then reload this page.", false);
      showOff();
      return;
    }
    if (!vapid) {
      say("Phone alerts are not set up on the server yet.", false);
      return;
    }
    currentSub().then(function (sub) {
      if (sub) {
        showOn();
        if (Notification.permission === "granted") say("Phone alerts are on for this phone.", true);
      } else {
        showOff();
        say("Phone alerts are off for this phone.", false);
      }
    }).catch(function () {
      say("Could not check the alert setup. Reload the page.", false);
    });
  }

  function post(path, body) {
    return fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      credentials: "same-origin",
      body: JSON.stringify(body || {})
    }).then(function (res) {
      return res.json().catch(function () { return {}; }).then(function (data) {
        return { ok: res.ok, data: data || {} };
      });
    });
  }

  if (btnOn) btnOn.addEventListener("click", function () {
    if (!supported()) return;
    say("Asking for notification permission...", true);
    Notification.requestPermission().then(function (perm) {
      if (perm !== "granted") {
        say("Notifications were not allowed. Allow them and try again.", false);
        return null;
      }
      return swReady().then(function (reg) {
        return reg.pushManager.getSubscription().then(function (old) {
          return old || reg.pushManager.subscribe({
            userVisibleOnly: true,
            applicationServerKey: toBytes(vapid)
          });
        });
      }).then(function (sub) {
        return post("/api/push/subscribe", sub.toJSON());
      }).then(function (res) {
        if (!res) return;
        if (res.ok) {
          showOn();
          say("Phone alerts are on for this phone.", true);
        } else {
          say(res.data.error || "Could not save this phone. Try again.", false);
        }
      });
    }).catch(function () {
      say("Could not turn on alerts. Try again.", false);
    });
  });

  if (btnOff) btnOff.addEventListener("click", function () {
    currentSub().then(function (sub) {
      if (!sub) {
        showOff();
        say("Phone alerts are off for this phone.", false);
        return null;
      }
      var endpoint = sub.endpoint;
      return sub.unsubscribe().then(function () {
        return post("/api/push/remove", { endpoint: endpoint });
      });
    }).then(function () {
      showOff();
      say("Phone alerts are off for this phone.", false);
    }).catch(function () {
      say("Could not turn off alerts. Try again.", false);
    });
  });

  if (btnTest) btnTest.addEventListener("click", function () {
    say("Sending a test notification...", true);
    post("/api/push/test", {}).then(function (res) {
      var sent = res.data ? res.data.sent : 0;
      if (res.ok && sent) say("Test sent. It should show at the top of the screen.", true);
      else if (res.ok && res.data && res.data.configured === false) say("Phone alerts are not set up on the server yet.", false);
      else say("No phone took the test. Turn alerts on again on this phone.", false);
    }).catch(function () {
      say("Could not send the test. Try again.", false);
    });
  });

  refresh();
})();
