(function () {
  function showError(targetId, err) {
    var el = document.getElementById(targetId);
    if (!el) { return; }
    el.hidden = false;
    el.textContent = (err && err.message) ? err.message : "PayPal could not start the payment.";
  }

  function createOrder(payload) {
    return fetch("/api/paypal/order", {
      method: "POST",
      credentials: "same-origin",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify(payload)
    }).then(function (res) {
      return res.json().catch(function () { return {}; }).then(function (body) {
        if (!res.ok || !body.id) {
          throw new Error(body.error || "PayPal could not start the payment.");
        }
        return body.id;
      });
    });
  }

  function mountCardButton(targetId, errorId, payload, cancelUrl) {
    var target = document.getElementById(targetId);
    if (!target || !window.paypal || !paypal.FUNDING || !paypal.FUNDING.PAYLATER) { return; }
    var button = paypal.Buttons({
      fundingSource: paypal.FUNDING.PAYLATER,
      createOrder: function () {
        return createOrder({purpose: "card", owner_key: payload.owner_key, card_id: payload.card_id});
      },
      onApprove: function (data) {
        window.location.href = "/paypal/return?token=" + encodeURIComponent(data.orderID || data.orderId || "");
      },
      onCancel: function () {
        window.location.href = cancelUrl || "/search";
      },
      onError: function (err) { showError(errorId, err); }
    });
    if (button.isEligible && !button.isEligible()) {
      var wrap = target.closest(".paypal-bnpl");
      if (wrap) { wrap.hidden = true; }
      return;
    }
    button.render(target);
  }

  function renderCardMessage(selector, amount) {
    if (!window.paypal || !paypal.Messages) { return; }
    paypal.Messages({
      amount: amount,
      pageType: "checkout",
      style: {layout: "text", logo: {type: "inline"}, text: {color: "white"}}
    }).render(selector);
  }

  window.CGPayPalBnpl = {
    mountCardButton: mountCardButton,
    renderCardMessage: renderCardMessage
  };
})();
