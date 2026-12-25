/* Make Offer forms and seller Accept/Decline buttons on card pages. */
(function () {
  "use strict";

  function $(sel) { return document.querySelector(sel); }
  function $all(sel) { return Array.prototype.slice.call(document.querySelectorAll(sel)); }

  function toast(text) {
    const el = $("#toast");
    if (!el) { if (text) console.log(text); return; }
    el.textContent = text;
    el.className = "toast";
    el.hidden = false;
    clearTimeout(toast._t);
    toast._t = setTimeout(function () { el.hidden = true; }, 6500);
  }

  function readJson(response) {
    return response.json().then(function (body) {
      return { ok: response.ok, status: response.status, body: body || {} };
    });
  }

  // One signed-in member sends an offer on a card for sale.
  $all(".make-offer-form").forEach(function (form) {
    form.addEventListener("submit", function (ev) {
      ev.preventDefault();
      const owner = form.dataset.owner || "";
      const card = form.dataset.card || "";
      const input = form.querySelector('[name="amount"]');
      const button = form.querySelector('button[type="submit"]');
      const status = form.querySelector(".offer-status");
      const amount = input ? String(input.value || "").trim() : "";
      if (!owner || !card) return;
      if (!amount) {
        if (status) status.textContent = "Enter an offer amount.";
        return;
      }
      if (button) button.disabled = true;
      if (status) status.textContent = "Sending...";
      fetch("/api/card/offer", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ owner_key: owner, card_id: card, amount: amount }),
      })
        .then(readJson)
        .then(function (out) {
          if (out.status === 401) { location.assign("/login"); return; }
          if (!out.ok) {
            if (button) button.disabled = false;
            if (status) status.textContent = out.body.error || "The offer could not be sent.";
            return;
          }
          location.reload();
        })
        .catch(function () {
          if (button) button.disabled = false;
          if (status) status.textContent = "The offer could not be sent.";
        });
    });
  });

  // The seller accepts or declines one open offer.
  $all(".offer-action").forEach(function (button) {
    button.addEventListener("click", function () {
      const id = button.dataset.offer || "";
      const action = button.dataset.action || "";
      if (!id || (action !== "accept" && action !== "decline")) return;
      if (action === "accept" && !confirm("Accept this offer? The buyer can then pay the offer amount with PayPal.")) return;
      if (action === "decline" && !confirm("Decline this offer?")) return;
      const row = button.closest(".offer-row");
      const status = row ? row.querySelector(".offer-status") : null;
      const oldText = button.textContent;
      button.disabled = true;
      if (status) status.textContent = "Saving...";
      fetch("/api/offer/" + encodeURIComponent(id) + "/" + action, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: "{}",
      })
        .then(readJson)
        .then(function (out) {
          if (out.status === 401) { location.assign("/login"); return; }
          if (!out.ok) {
            button.disabled = false;
            button.textContent = oldText;
            if (status) status.textContent = out.body.error || "The offer could not be changed.";
            toast(out.body.error || "The offer could not be changed.");
            return;
          }
          location.reload();
        })
        .catch(function () {
          button.disabled = false;
          button.textContent = oldText;
          if (status) status.textContent = "The offer could not be changed.";
        });
    });
  });
})();
