/* Cloudflare Turnstile human check for payments.
   Adds a token to payment links and plays the warning when the check is not done. */
(function () {
  "use strict";

  var PURCHASE_RE = /^\/(?:paypal\/(?:pass|minutes|trial|seller|seat\/|store\/)|pay\/card\/|pay\/offer\/|cgstore\/store\/(?:buy\/|cart))/;
  var SUBMIT_RE = /^\/(?:forms\/?$|feature\/|paypal\/(?:pass|minutes|trial|seller|seat\/|store\/)|pay\/card\/|pay\/offer\/|cgstore\/store\/(?:buy\/|cart))/;
  var inlineToken = "";
  var gateToken = "";
  var inlineWidget = null;
  var gateWidget = null;

  function sitekey() {
    var el = document.querySelector("[data-turnstile-sitekey]");
    return el ? (el.getAttribute("data-turnstile-sitekey") || "") : "";
  }

  function gateBox() { return document.querySelector("[data-turnstile-gate]"); }
  function inlineBox() { return document.querySelector("[data-turnstile-inline]"); }

  function token() {
    if (inlineToken) return inlineToken;
    if (gateToken) return gateToken;
    var inputs = document.querySelectorAll('input[name="cf-turnstile-response"]');
    for (var i = 0; i < inputs.length; i += 1) {
      if (inputs[i].value && inputs[i].value.length > 20) return inputs[i].value;
    }
    return "";
  }

  function reset() {
    inlineToken = "";
    gateToken = "";
    try {
      if (window.turnstile && inlineWidget !== null) window.turnstile.reset(inlineWidget);
      if (window.turnstile && gateWidget !== null) window.turnstile.reset(gateWidget);
    } catch (err) {}
  }

  function isPurchaseUrl(url) {
    if (!url) return false;
    var a = document.createElement("a");
    a.href = url;
    if (a.host && a.host !== window.location.host) return false;
    return PURCHASE_RE.test(a.pathname);
  }

  function addToken(url, value) {
    var t = value || token();
    if (!t) return url;
    var hash = "";
    var idx = url.indexOf("#");
    if (idx >= 0) {
      hash = url.slice(idx);
      url = url.slice(0, idx);
    }
    if (/[?&]cf_turnstile=/.test(url)) return url + hash;
    return url + (url.indexOf("?") >= 0 ? "&" : "?") + "cf_turnstile=" + encodeURIComponent(t) + hash;
  }

  function renderInline() {
    var box = inlineBox();
    if (!box || inlineWidget !== null || !window.turnstile || !sitekey()) return;
    var slot = box.querySelector("[data-turnstile-inline-slot]");
    if (!slot) return;
    try {
      inlineWidget = window.turnstile.render(slot, {
        sitekey: sitekey(),
        theme: "light",
        callback: function (value) { inlineToken = value || ""; },
        "expired-callback": function () { inlineToken = ""; },
        "timeout-callback": function () { inlineToken = ""; },
        "error-callback": function () { inlineToken = ""; }
      });
    } catch (err) {
      inlineWidget = null;
    }
  }

  function renderGate() {
    var box = gateBox();
    if (!box) return false;
    box.hidden = false;
    var slot = box.querySelector("[data-turnstile-slot]");
    if (slot && gateWidget === null && window.turnstile && sitekey()) {
      try {
        gateWidget = window.turnstile.render(slot, {
          sitekey: sitekey(),
          theme: "light",
          callback: function (value) { gateToken = value || ""; },
          "expired-callback": function () { gateToken = ""; },
          "timeout-callback": function () { gateToken = ""; },
          "error-callback": function () { gateToken = ""; }
        });
      } catch (err) {
        gateWidget = null;
      }
    }
    return true;
  }

  function showGate(message) {
    if (inlineBox()) renderInline();
    else if (!renderGate()) return false;
    var box = inlineBox() || gateBox();
    if (!box) return false;
    var msg = box.querySelector("[data-turnstile-msg]");
    if (msg) msg.textContent = message || "Complete the human check, then press the button again.";
    try { box.scrollIntoView({ behavior: "smooth", block: "center" }); } catch (err) { box.scrollIntoView(); }
    return true;
  }

  function pageHasPurchase() {
    var links = document.querySelectorAll("a[href]");
    for (var i = 0; i < links.length; i += 1) {
      var href = links[i].getAttribute("href") || "";
      if (href.charAt(0) === "/" && isPurchaseUrl(href)) return true;
    }
    var forms = document.querySelectorAll("form[action]");
    for (var j = 0; j < forms.length; j += 1) {
      if (isPurchaseUrl(forms[j].getAttribute("action") || "")) return true;
    }
    if (document.querySelector(".paypal-bnpl [id$='-button'], .paypal-bnpl iframe, .paypal-bnpl .paypal-buttons")) return true;
    return false;
  }

  document.addEventListener("click", function (ev) {
    if (ev.defaultPrevented || ev.button !== 0 || ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey) return;
    var a = ev.target && ev.target.closest ? ev.target.closest("a[href]") : null;
    if (!a) return;
    var href = a.getAttribute("href") || "";
    if (!href || href.charAt(0) === "#") return;
    if (a.target && a.target !== "_self") return;
    if (!isPurchaseUrl(href)) return;
    var t = token();
    if (t) {
      ev.preventDefault();
      window.location.href = addToken(a.href, t);
      return;
    }
    if (showGate()) ev.preventDefault();
  }, true);

  document.addEventListener("submit", function (ev) {
    var form = ev.target;
    if (!form || !form.getAttribute) return;
    var action = form.getAttribute("action") || "";
    if (!isPurchaseUrl(action) && !SUBMIT_RE.test(action)) return;
    var t = token();
    if (!t) {
      if (showGate()) ev.preventDefault();
      return;
    }
    var input = form.querySelector('input[name="cf_turnstile"]');
    if (!input) {
      input = document.createElement("input");
      input.type = "hidden";
      input.name = "cf_turnstile";
      form.appendChild(input);
    }
    input.value = t;
  });

  function ready(fn) {
    if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", fn);
    else fn();
  }

  ready(function () {
    renderInline();
    if (!inlineBox() && pageHasPurchase()) renderGate();
  });

  window.CGTurnstile = {
    token: token,
    reset: reset,
    addToken: addToken,
    gate: function (message) { return showGate(message); },
    go: function (url) {
      var t = token();
      if (!t) {
        if (showGate("Complete the human check, then press the button again.")) return false;
        window.location.href = url;
        return false;
      }
      window.location.href = addToken(url, t);
      return true;
    }
  };
})();
