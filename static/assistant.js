/* Tiny site assistant chat: asks /api/assistant and keeps the reply in view. */
(function () {
  "use strict";

  var form = document.getElementById("assistant-form");
  if (!form) return;
  var input = document.getElementById("assistant-input");
  var sendBtn = document.getElementById("assistant-send");
  var resetBtn = document.getElementById("assistant-reset");
  var statusEl = document.getElementById("assistant-status");
  var log = document.getElementById("assistant-log");
  var suggestionsEl = document.getElementById("assistant-suggestions");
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
  }

  function setSuggestions(list) {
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
    sendBtn.disabled = true;
    statusEl.textContent = "Thinking...";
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
      sendBtn.disabled = false;
      statusEl.textContent = "";
      if (!result.ok || !result.body.ok) {
        addMessage("bot", (result.body && result.body.error) || "The assistant could not answer. Try again.");
        return;
      }
      addMessage("bot", result.body.reply || "", result.body.links || []);
      setSuggestions(result.body.suggestions || []);
    }).catch(function () {
      busy = false;
      sendBtn.disabled = false;
      statusEl.textContent = "";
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
  var examples = document.querySelectorAll("[data-question]");
  for (var i = 0; i < examples.length; i += 1) {
    examples[i].addEventListener("click", function (event) {
      ask(event.currentTarget.getAttribute("data-question") || "");
    });
  }
})();
