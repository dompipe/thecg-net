/* Site assistant: answers questions on the /assistant page and in the right-hand help drawer. */
(function () {
  "use strict";

  function initAssistant(root) {
    var form = root.querySelector(".assistant-form");
    if (!form) return;
    var input = root.querySelector(".assistant-input");
    var sendBtn = root.querySelector(".assistant-send");
    var resetBtn = root.querySelector(".assistant-reset");
    var statusEl = root.querySelector(".assistant-status");
    var log = root.querySelector(".assistant-log");
    var suggestionsEl = root.querySelector(".assistant-suggestions");
    var closeBtn = root.querySelector(".assistant-close");
    var feedbackPanel = root.querySelector(".assistant-feedback");
    var reopenBtn = root.querySelector(".assistant-reopen");
    var asides = root.querySelectorAll(".assistant-examples-panel, .assistant-examples-inline");
    var busy = false;

    function addMessage(role, text, links) {
      var wrap = document.createElement("div");
      wrap.className = "assistant-msg assistant-msg-" + role;
      var p = document.createElement("p");
      p.className = "assistant-text";
      p.textContent = text || "";
      wrap.appendChild(p);
      if (links && links.length) {
        var row = document.createElement("div");
        row.className = "assistant-link-row";
        links.forEach(function (link) {
          var href = String(link.href || "");
          if (href.charAt(0) !== "/" || href.indexOf("<") !== -1) return;
          var blocked = ["/paypal/", "/auth/", "/id-check", "/logout", "/api/",
            "/cgstore/store/", "/chat?with=", "/report?user=",
            "/report-transaction?order=", "/login?next="];
          for (var b = 0; b < blocked.length; b += 1) {
            if (href.indexOf(blocked[b]) === 0) return;
          }
          var a = document.createElement("a");
          a.className = "assistant-link";
          a.href = href;
          a.textContent = link.text || href;
          a.title = link.why || link.goes_to || "";
          row.appendChild(a);
        });
        if (row.children.length) wrap.appendChild(row);
      }
      log.appendChild(wrap);
      log.scrollTop = log.scrollHeight;
      if (root.id === "help-drawer") {
        var body = root.querySelector(".assistant-drawer-body");
        if (body) body.scrollTop = body.scrollHeight;
      }
    }

    function setSuggestions(list) {
      if (!suggestionsEl) return;
      suggestionsEl.innerHTML = "";
      if (!list || !list.length) {
        suggestionsEl.hidden = true;
        return;
      }
      suggestionsEl.hidden = false;
      var title = document.createElement("span");
      title.className = "tiny";
      title.textContent = "Next question ideas:";
      suggestionsEl.appendChild(title);
      list.forEach(function (question) {
        var btn = document.createElement("button");
        btn.type = "button";
        btn.className = "assistant-example";
        btn.textContent = question;
        btn.addEventListener("click", function () { ask(question); });
        suggestionsEl.appendChild(btn);
      });
    }

    function ask(message) {
      message = String(message || "").trim();
      if (!message || busy) return;
      busy = true;
      if (sendBtn) sendBtn.disabled = true;
      if (statusEl) statusEl.textContent = "Thinking...";
      addMessage("user", message);
      input.value = "";
      fetch("/api/assistant", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "same-origin",
        body: JSON.stringify({ message: message })
      }).then(function (res) {
        return res.json().catch(function () { return {}; }).then(function (body) {
          return { ok: res.ok, body: body };
        });
      }).then(function (result) {
        busy = false;
        if (sendBtn) sendBtn.disabled = false;
        if (statusEl) statusEl.textContent = "";
        if (!result.ok || !result.body.ok) {
          addMessage("bot", (result.body && result.body.error) || "The assistant could not answer. Try again.");
          return;
        }
        addMessage("bot", result.body.reply || "", result.body.links || []);
        setSuggestions(result.body.suggestions || []);
      }).catch(function () {
        busy = false;
        if (sendBtn) sendBtn.disabled = false;
        if (statusEl) statusEl.textContent = "";
        addMessage("bot", "Cannot reach the server. Check your connection and try again.");
      });
    }

    form.addEventListener("submit", function (event) {
      event.preventDefault();
      ask(input.value);
    });
    input.addEventListener("keydown", function (event) {
      if (event.key === "Enter" && !event.shiftKey) {
        event.preventDefault();
        ask(input.value);
      }
    });
    if (resetBtn) {
      resetBtn.addEventListener("click", function () {
        if (busy) return;
        ask("reset");
      });
    }
    function closeChat() {
      if (busy || !feedbackPanel) return;
      fetch("/api/assistant", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "same-origin",
        body: JSON.stringify({ message: "reset" })
      }).catch(function () {});
      if (statusEl) statusEl.textContent = "";
      log.hidden = true;
      form.hidden = true;
      if (suggestionsEl) suggestionsEl.hidden = true;
      for (var a = 0; a < asides.length; a += 1) asides[a].hidden = true;
      feedbackPanel.hidden = false;
      feedbackPanel.scrollIntoView({ block: "nearest" });
      var focusEl = feedbackPanel.querySelector("input, a.btn, button");
      if (focusEl) focusEl.focus();
    }
    function reopenChat() {
      if (feedbackPanel) feedbackPanel.hidden = true;
      log.hidden = false;
      form.hidden = false;
      for (var a = 0; a < asides.length; a += 1) asides[a].hidden = false;
      input.focus();
    }
    if (closeBtn) closeBtn.addEventListener("click", closeChat);
    if (reopenBtn) reopenBtn.addEventListener("click", reopenChat);
    var examples = root.querySelectorAll("[data-question]");
    for (var i = 0; i < examples.length; i += 1) {
      examples[i].addEventListener("click", function (event) {
        ask(event.currentTarget.getAttribute("data-question") || "");
      });
    }
  }

  var roots = document.querySelectorAll(".assistant-root");
  for (var r = 0; r < roots.length; r += 1) initAssistant(roots[r]);

  var drawer = document.getElementById("help-drawer");
  if (!drawer) return;
  var openBtn = document.getElementById("help-drawer-open");
  var closeX = document.getElementById("help-drawer-x");
  var backdrop = document.getElementById("help-drawer-backdrop");

  function openDrawer(event) {
    if (event) event.preventDefault();
    drawer.classList.add("open");
    drawer.setAttribute("aria-hidden", "false");
    if (openBtn) openBtn.setAttribute("aria-expanded", "true");
    if (backdrop) backdrop.hidden = false;
    document.body.classList.add("help-drawer-open");
    var field = drawer.querySelector(".assistant-input");
    if (field) setTimeout(function () { field.focus(); }, 40);
  }
  function closeDrawer() {
    drawer.classList.remove("open");
    drawer.setAttribute("aria-hidden", "true");
    if (openBtn) openBtn.setAttribute("aria-expanded", "false");
    if (backdrop) backdrop.hidden = true;
    document.body.classList.remove("help-drawer-open");
  }
  if (openBtn) openBtn.addEventListener("click", openDrawer);
  if (closeX) closeX.addEventListener("click", closeDrawer);
  if (backdrop) backdrop.addEventListener("click", closeDrawer);
  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape" && drawer.classList.contains("open")) closeDrawer();
  });
  var triggers = document.querySelectorAll("[data-help-open]");
  for (var t = 0; t < triggers.length; t += 1) {
    triggers[t].addEventListener("click", openDrawer);
  }
})();
