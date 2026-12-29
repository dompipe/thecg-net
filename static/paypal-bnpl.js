(function () {
  function showError(targetId, err) {
    var el = document.getElementById(targetId);
    if (!el) { return; }
    el.hidden = false;
    el.textContent = (err && err.message) ? err.message : "PayPal could not start the payment.";
  }

  function createOrder(payload) {
    var gate = window.CGTurnstile;
    var token = gate ? gate.token() : "";
    if (gate && !token) {
      gate.gate("Complete the human check above, then try again.");
      return Promise.reject(new Error("Complete the human check above, then try again."));
    }
    var body = {};
    for (var name in payload) {
      if (Object.prototype.hasOwnProperty.call(payload, name)) { body[name] = payload[name]; }
    }
    if (token) { body.turnstile_token = token; }
    return fetch("/api/paypal/order", {
      method: "POST",
      credentials: "same-origin",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify(body)
    }).then(function (res) {
      if (gate) { gate.reset(); }
      return res.json().catch(function () { return {}; }).then(function (data) {
        if (!res.ok || !data.id) {
          throw new Error(data.error || "PayPal could not start the payment.");
        }
        return data.id;
      });
    }, function (err) {
      if (gate) { gate.reset(); }
      throw err;
    });
  }

  function mountFundingButton(targetId, errorId, payload, cancelUrl, fundingName) {
    var target = document.getElementById(targetId);
    var funding = window.paypal && paypal.FUNDING && paypal.FUNDING[fundingName];
    if (!target || !funding) { return; }
    var button = paypal.Buttons({
      fundingSource: funding,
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
      return;
    }
    button.render(target);
  }

  function mountPayLaterButton(targetId, errorId, payload, cancelUrl) {
    mountFundingButton(targetId, errorId, payload, cancelUrl, "PAYLATER");
  }

  function mountCreditCardButton(targetId, errorId, payload, cancelUrl) {
    mountFundingButton(targetId, errorId, payload, cancelUrl, "CARD");
  }

  function renderCardMessage(selector, amount) {
    if (!window.paypal || !paypal.Messages) { return; }
    paypal.Messages({
      amount: amount,
      pageType: "checkout",
      style: {layout: "text", logo: {type: "inline"}, text: {color: "white"}}
    }).render(selector);
  }

  function mountCardFields(options) {
    var root = document.getElementById(options.rootId);
    if (!root) { return; }
    if (!window.paypal || !paypal.CardFields) { root.hidden = true; return; }
    var prefix = options.prefix;
    var fields = paypal.CardFields({
      createOrder: options.createOrder,
      onApprove: function (data) {
        window.location.href = "/paypal/return?token=" + encodeURIComponent(data.orderID || data.orderId || "");
      },
      onError: function (err) {
        showError(options.errorId || (prefix + "-error"), err);
      }
    });
    if (!fields || (fields.isEligible && !fields.isEligible())) {
      root.hidden = true;
      return;
    }
    root.hidden = false;
    fields.NameField({ placeholder: "Name on card" }).render("#" + prefix + "-card-name-field-container");
    fields.NumberField({ placeholder: "Card number" }).render("#" + prefix + "-card-number-field-container");
    fields.ExpiryField({ placeholder: "MM / YY" }).render("#" + prefix + "-card-expiry-field-container");
    fields.CVVField({ placeholder: "CVV" }).render("#" + prefix + "-card-cvv-field-container");
    var form = document.getElementById(prefix + "-form");
    if (!form) { return; }
    form.addEventListener("submit", function (event) {
      event.preventDefault();
      var value = function (name) {
        var input = document.getElementById(prefix + "-" + name);
        return input ? input.value.trim() : "";
      };
      var submit = form.querySelector(".pp-card-submit");
      var done = function () { if (submit) { submit.disabled = false; } };
      if (submit) { submit.disabled = true; }
      var fail = function (err) {
        done();
        showError(options.errorId || (prefix + "-error"), err);
      };
      try {
        var result = fields.submit({
          billingAddress: {
            addressLine1: value("billing-line1"),
            addressLine2: value("billing-line2"),
            adminArea1: value("billing-state"),
            adminArea2: value("billing-city"),
            countryCode: value("billing-country").toUpperCase(),
            postalCode: value("billing-postal")
          }
        });
        if (result && typeof result.catch === "function") {
          result.catch(fail);
        } else {
          done();
        }
      } catch (err) {
        fail(err);
      }
    });
  }

  window.CGPayPalBnpl = {
    createOrder: createOrder,
    mountPayLaterButton: mountPayLaterButton,
    mountCreditCardButton: mountCreditCardButton,
    mountCardFields: mountCardFields,
    renderCardMessage: renderCardMessage
  };
})();
