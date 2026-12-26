/* Private chat page: poll the thread, send clean messages, show the filter error. */
(function () {
  "use strict";
  const info = window.CHAT;
  if (!info || !info.with) return;

  const box = document.querySelector("#chat-messages");
  const form = document.querySelector("#chat-form");
  const input = document.querySelector("#chat-text");
  const errorBox = document.querySelector("#chat-error");
  if (!box || !form || !input) return;

  function showError(text) {
    if (!errorBox) return;
    errorBox.textContent = text || "";
    errorBox.hidden = !text;
  }

  function detroitTime(ts) {
    const text = String(ts || "");
    if (!text) return "";
    const stamp = /Z$|[+-]\d\d:?\d\d$/.test(text) ? text : text + "Z";
    const when = new Date(stamp);
    if (isNaN(when.getTime())) return text.replace("T", " ");
    try {
      const parts = new Intl.DateTimeFormat("en-US", {
        timeZone: "America/Detroit", year: "numeric", month: "2-digit", day: "2-digit",
        hour: "2-digit", minute: "2-digit", hourCycle: "h23"
      }).formatToParts(when);
      const get = (kind) => {
        const part = parts.find((p) => p.type === kind);
        return part ? part.value : "";
      };
      return `${get("year")}-${get("month")}-${get("day")} ${get("hour")}:${get("minute")}`;
    } catch (_) {
      return text.replace("T", " ");
    }
  }

  function draw(messages) {
    const atBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 80;
    box.innerHTML = "";
    if (!messages.length) {
      const empty = document.createElement("p");
      empty.className = "daily-empty";
      empty.textContent = "No messages yet. Say hello and talk about a card.";
      box.appendChild(empty);
      return;
    }
    messages.forEach(function (message) {
      const row = document.createElement("div");
      row.className = "chat-msg" + (message.mine ? " mine" : "");
      const meta = document.createElement("div");
      meta.className = "chat-meta";
      meta.textContent = (message.mine ? "You" : (message.name || "User")) + " · " + detroitTime(message.ts);
      const text = document.createElement("div");
      text.className = "chat-text";
      text.textContent = message.text || "";
      row.appendChild(meta);
      row.appendChild(text);
      box.appendChild(row);
    });
    if (atBottom) box.scrollTop = box.scrollHeight;
  }

  let lastRaw = "";
  function load() {
    fetch("/api/chat/" + encodeURIComponent(info.with), { headers: { "Accept": "application/json" } })
      .then(function (r) {
        if (r.status === 401) { location.assign("/login"); return null; }
        return r.json();
      })
      .then(function (data) {
        if (!data || !data.ok) return;
        const raw = JSON.stringify(data.messages || []);
        if (raw === lastRaw) return;
        lastRaw = raw;
        draw(data.messages || []);
      })
      .catch(function () { /* polling can try again */ });
  }

  form.addEventListener("submit", function (ev) {
    ev.preventDefault();
    const text = (input.value || "").trim();
    if (!text) return;
    showError("");
    fetch("/api/chat/" + encodeURIComponent(info.with), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text: text }),
    })
      .then(function (r) { return r.json().then(function (body) { return { status: r.status, body: body }; }); })
      .then(function (out) {
        if (out.status === 401) { location.assign("/login"); return; }
        if (out.status !== 200) {
          showError((out.body && out.body.error) || "The message was not sent.");
          return;
        }
        input.value = "";
        lastRaw = "";
        load();
      })
      .catch(function () { showError("The message was not sent. Try again."); });
  });

  input.addEventListener("keydown", function (ev) {
    if (ev.key === "Enter" && !ev.shiftKey) {
      ev.preventDefault();
      form.requestSubmit();
    }
  });

  draw([]);
  load();
  setInterval(load, 4000);
})();
