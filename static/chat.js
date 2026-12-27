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
      row.appendChild(meta);
      if (message.card) {
        const card = message.card;
        const wrap = document.createElement("div");
        wrap.className = "chat-card-message";
        const photo = document.createElement("img");
        photo.className = "chat-card-photo";
        photo.loading = "lazy";
        photo.src = card.photo_url || "";
        photo.alt = card.name || "Card photo";
        const bits = [card.name || "Card"];
        if (card.grade !== null && card.grade !== undefined) {
          bits.push(String(card.grade) + (card.scale ? " " + card.scale : ""));
        }
        const captionText = bits.join(" · ");
        const caption = document.createElement("div");
        caption.className = "chat-card-caption";
        if (card.detail_url) {
          const photoLink = document.createElement("a");
          photoLink.href = card.detail_url;
          photoLink.target = "_blank";
          photoLink.rel = "noopener";
          photoLink.appendChild(photo);
          wrap.appendChild(photoLink);
          const captionLink = document.createElement("a");
          captionLink.href = card.detail_url;
          captionLink.target = "_blank";
          captionLink.rel = "noopener";
          captionLink.textContent = captionText;
          caption.appendChild(captionLink);
        } else {
          wrap.appendChild(photo);
          caption.textContent = captionText;
        }
        wrap.appendChild(caption);
        row.appendChild(wrap);
      }
      if (message.photos && message.photos.length) {
        const strip = document.createElement("div");
        strip.className = "chat-photos";
        message.photos.forEach(function (photo) {
          const wrap = document.createElement("div");
          wrap.className = "chat-photo" + (photo.flagged ? " flagged" : "");
          const link = document.createElement("a");
          link.href = photo.url || "";
          link.target = "_blank";
          link.rel = "noopener";
          const image = document.createElement("img");
          image.loading = "lazy";
          image.src = photo.url || "";
          image.alt = "Chat picture";
          link.appendChild(image);
          wrap.appendChild(link);
          if (photo.flagged) {
            const badge = document.createElement("span");
            badge.className = "chat-photo-flag";
            badge.textContent = "Flagged for review";
            wrap.appendChild(badge);
          }
          if (!message.mine && !photo.flagged) {
            const report = document.createElement("button");
            report.type = "button";
            report.className = "chat-photo-report";
            report.textContent = "Report picture";
            report.addEventListener("click", function () {
              if (!window.confirm("Report this picture to the moderation team?")) return;
              report.disabled = true;
              showError("");
              fetch("/api/chat/" + encodeURIComponent(info.with) + "/photos/"
                    + encodeURIComponent(photo.id) + "/report", {
                method: "POST",
                headers: { "Accept": "application/json" },
              })
                .then(function (r) { return r.json().then(function (body) { return { status: r.status, body: body }; }); })
                .then(function (out) {
                  if (out.status === 401) { location.assign("/login"); return; }
                  if (out.status !== 200) {
                    showError((out.body && out.body.error) || "The picture was not reported.");
                    report.disabled = false;
                    return;
                  }
                  lastRaw = "";
                  load();
                })
                .catch(function () {
                  showError("The picture was not reported. Try again.");
                  report.disabled = false;
                });
            });
            wrap.appendChild(report);
          }
          strip.appendChild(wrap);
        });
        row.appendChild(strip);
      }
      if (message.text) {
        const text = document.createElement("div");
        text.className = "chat-text";
        text.textContent = message.text;
        row.appendChild(text);
      }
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

  const fileInput = document.querySelector("#chat-files");
  const fileNote = document.querySelector("#chat-files-note");
  const maxPhotos = (info && info.maxPhotos) || 4;

  function selectedFiles() {
    if (!fileInput || !fileInput.files) return [];
    return Array.prototype.slice.call(fileInput.files).filter(function (file) {
      return file && file.name;
    });
  }

  function showPicked() {
    const files = selectedFiles();
    if (!fileNote) return;
    if (!files.length) {
      fileNote.textContent = "";
    } else if (files.length > maxPhotos) {
      fileNote.textContent = "Choose up to " + maxPhotos + " pictures.";
    } else {
      fileNote.textContent = files.length === 1
        ? files[0].name
        : files.length + " pictures selected";
    }
  }

  if (fileInput) fileInput.addEventListener("change", showPicked);

  form.addEventListener("submit", function (ev) {
    ev.preventDefault();
    const text = (input.value || "").trim();
    const files = selectedFiles();
    if (!text && !files.length) return;
    if (files.length > maxPhotos) {
      showError("Choose up to " + maxPhotos + " pictures.");
      return;
    }
    showError("");
    const sending = files.length
      ? (function () {
          const data = new FormData();
          if (text) data.append("text", text);
          files.forEach(function (file) { data.append("photos", file); });
          return fetch("/api/chat/" + encodeURIComponent(info.with), {
            method: "POST",
            body: data,
          });
        })()
      : fetch("/api/chat/" + encodeURIComponent(info.with), {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ text: text }),
        });
    sending
      .then(function (r) { return r.json().then(function (body) { return { status: r.status, body: body }; }); })
      .then(function (out) {
        if (out.status === 401) { location.assign("/login"); return; }
        if (out.status !== 200) {
          showError((out.body && out.body.error) || "The message was not sent.");
          return;
        }
        input.value = "";
        if (fileInput) fileInput.value = "";
        showPicked();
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

  // A tap on a card at hand sends its photo to the chat, with the typed text
  // as an optional caption.
  document.querySelectorAll(".chat-card-pick").forEach(function (button) {
    button.addEventListener("click", function () {
      if (button.disabled) return;
      const text = (input.value || "").trim();
      showError("");
      button.disabled = true;
      fetch("/api/chat/" + encodeURIComponent(info.with), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          text: text,
          card: { owner: button.dataset.cardOwner || "", id: button.dataset.cardId || "" },
        }),
      })
        .then(function (r) { return r.json().then(function (body) { return { status: r.status, body: body }; }); })
        .then(function (out) {
          if (out.status === 401) { location.assign("/login"); return; }
          if (out.status !== 200) {
            showError((out.body && out.body.error) || "The card photo was not sent.");
            return;
          }
          input.value = "";
          lastRaw = "";
          load();
        })
        .catch(function () { showError("The card photo was not sent. Try again."); })
        .finally(function () { button.disabled = false; });
    });
  });

  draw([]);
  load();
  setInterval(load, 4000);
})();
