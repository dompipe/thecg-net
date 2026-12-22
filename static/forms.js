/* Grading form fill wizard: steps, validation, review, card rows and live total. */
(function () {
  "use strict";

  var form = document.getElementById("grading-form");
  if (!form) return;

  var MAX_ROWS = 25;
  var MAX_QTY = 99;
  var MAX_ROW_VALUE = 1000000;
  var optionsEl = document.getElementById("ff-grader-options");
  var options = {};
  try {
    options = JSON.parse(optionsEl ? optionsEl.textContent : "{}") || {};
  } catch (err) {
    options = {};
  }
  var body = document.getElementById("ff-card-rows");
  var template = document.getElementById("ff-row-template");
  var service = document.getElementById("ff-service");
  var addBtn = document.getElementById("ff-add-row");
  var graderInputs = form.querySelectorAll('input[name="grader"]');
  var steps = Array.prototype.slice.call(form.querySelectorAll("[data-ff-step]"));
  var progressItems = Array.prototype.slice.call(form.querySelectorAll("[data-ff-progress]"));
  var review = document.getElementById("ff-review");
  var totalSteps = steps.length;
  var current = 1;
  var fallback = form.getAttribute("data-errors") === "1";

  function currentGrader() {
    var checked = form.querySelector('input[name="grader"]:checked');
    return checked ? checked.value : "PSA";
  }

  function updateServices() {
    if (!service) return;
    var grader = currentGrader();
    var list = (options.services && options.services[grader]) || [];
    if (!list.length) return;
    var keep = service.value;
    service.innerHTML = "";
    list.forEach(function (name) {
      var opt = document.createElement("option");
      opt.value = name;
      opt.textContent = name;
      service.appendChild(opt);
    });
    service.value = list.indexOf(keep) !== -1 ? keep : list[0];
  }

  function applyGrader() {
    var isBgs = currentGrader() === "BGS";
    form.querySelectorAll("[data-bgs-only]").forEach(function (el) {
      el.hidden = !isBgs;
    });
    form.querySelectorAll("[data-bgs-only] input, [data-bgs-only] select").forEach(function (el) {
      el.disabled = !isBgs;
    });
  }

  function rowData(row) {
    var data = {};
    ["year", "set_name", "number", "player", "qty", "min_grade", "value"].forEach(function (name) {
      var input = row.querySelector('input[name="' + name + '"]');
      data[name] = input && !input.disabled ? input.value.trim() : "";
    });
    return data;
  }

  function rowIsBlank(data) {
    return Object.keys(data).every(function (key) { return data[key] === ""; });
  }

  function parseAmount(text) {
    var raw = String(text || "").replace(/[$,\s]/g, "");
    if (!/^(?:\d+(?:\.\d*)?|\.\d+)$/.test(raw)) return null;
    var amount = Number(raw);
    if (!isFinite(amount) || amount < 0 || amount > MAX_ROW_VALUE) return null;
    return Math.round(amount * 100) / 100;
  }

  function parseQty(text) {
    var raw = String(text || "").trim();
    if (!raw) return 1;
    if (!/^\d+$/.test(raw)) return null;
    var qty = parseInt(raw, 10);
    return qty >= 1 && qty <= MAX_QTY ? qty : null;
  }

  function updateTotal() {
    if (!body) return;
    var total = 0;
    var count = 0;
    body.querySelectorAll(".ff-card-row").forEach(function (row) {
      var data = rowData(row);
      if (rowIsBlank(data)) return;
      var value = parseAmount(data.value);
      var qty = parseQty(data.qty);
      if (value === null || qty === null) return;
      total += value * qty;
      count += qty;
    });
    var totalEl = form.querySelector("[data-ff-total]");
    if (totalEl) {
      totalEl.textContent = "$" + total.toLocaleString("en-US", {
        minimumFractionDigits: 2,
        maximumFractionDigits: 2,
      });
    }
    var countEl = form.querySelector("[data-ff-count]");
    if (countEl) countEl.textContent = String(count);
  }

  function renumber() {
    if (!body) return;
    var rows = body.querySelectorAll(".ff-card-row");
    rows.forEach(function (row, index) {
      var cell = row.querySelector(".ff-row-num");
      if (cell) cell.textContent = String(index + 1);
    });
    if (addBtn) addBtn.disabled = rows.length >= MAX_ROWS;
    updateTotal();
  }

  function addRow() {
    if (!body || !template) return;
    if (body.querySelectorAll(".ff-card-row").length >= MAX_ROWS) return;
    var fragment = template.content.cloneNode(true);
    var row = fragment.querySelector(".ff-card-row");
    if (!row) return;
    body.appendChild(fragment);
    applyGrader();
    renumber();
    var first = row.querySelector('input[name="year"]');
    if (first) first.focus();
  }

  // ---- wizard steps ----

  function clearStepError(step) {
    if (!step) return;
    var el = step.querySelector("[data-ff-step-error]");
    if (el) {
      el.hidden = true;
      el.textContent = "";
    }
  }

  function showStepError(step, message) {
    if (!step) return;
    var el = step.querySelector("[data-ff-step-error]");
    if (el) {
      el.textContent = message;
      el.hidden = false;
    }
  }

  function activeFields(step) {
    return Array.prototype.slice.call(step.querySelectorAll("input, select")).filter(function (el) {
      if (el.disabled || el.type === "hidden") return false;
      if (el.closest("[hidden]")) return false;
      return true;
    });
  }

  function validateCards(step) {
    if (!body) return true;
    var problems = [];
    var filled = 0;
    body.querySelectorAll(".ff-card-row").forEach(function (row) {
      var data = rowData(row);
      if (rowIsBlank(data)) return;
      filled += 1;
      var label = "Card " + filled;
      if (!data.year) problems.push(label + ": enter the year.");
      else if (data.year.length > 12) problems.push(label + ": the year is too long.");
      if (!data.set_name) problems.push(label + ": enter the set or brand.");
      else if (data.set_name.length > 80) problems.push(label + ": the set name is too long (limit 80 characters).");
      if (!data.number) problems.push(label + ": enter the card number (use N/A if it has none).");
      else if (data.number.length > 30) problems.push(label + ": the card number is too long.");
      if (!data.player) problems.push(label + ": enter the player or character name.");
      else if (data.player.length > 80) problems.push(label + ": the player or character name is too long.");
      if (!data.value) problems.push(label + ": enter the declared value in dollars.");
      else if (parseAmount(data.value) === null) {
        problems.push(label + ": declared value must be a dollar amount from 0 to 1,000,000.");
      }
      if (parseQty(data.qty) === null) {
        problems.push(label + ": quantity must be a whole number from 1 to " + MAX_QTY + ".");
      }
      if (data.min_grade.length > 24) problems.push(label + ": the minimum grade is too long.");
    });
    if (!filled) problems.push("Add at least one card.");
    else if (filled > MAX_ROWS) problems.push("One form can hold up to " + MAX_ROWS + " card lines.");
    if (problems.length) {
      showStepError(step, problems[0]);
      return false;
    }
    clearStepError(step);
    return true;
  }

  function validateStep(number) {
    var step = steps[number - 1];
    if (!step) return false;
    clearStepError(step);
    if (number === 4) return validateCards(step);
    var fields = activeFields(step);
    for (var i = 0; i < fields.length; i++) {
      var field = fields[i];
      if (!field.checkValidity()) {
        if (typeof field.reportValidity === "function") field.reportValidity();
        field.focus();
        return false;
      }
    }
    return true;
  }

  function inputValue(name) {
    var el = form.querySelector('input[name="' + name + '"], select[name="' + name + '"]');
    return el ? el.value.trim() : "";
  }

  function reviewItem(label, value, full) {
    var item = document.createElement("div");
    item.className = "ff-review-item" + (full ? " ff-full" : "");
    var name = document.createElement("span");
    name.textContent = label;
    var val = document.createElement("b");
    val.textContent = value || "—";
    item.appendChild(name);
    item.appendChild(val);
    return item;
  }

  function buildReview() {
    if (!review) return;
    while (review.firstChild) review.removeChild(review.firstChild);
    var grader = currentGrader();
    var isBgs = grader === "BGS";
    review.appendChild(reviewItem("Grader", isBgs ? "BGS (Beckett Grading Services)"
      : "PSA (Professional Sports Authenticator)"));
    review.appendChild(reviewItem("Service level", service ? service.value : ""));
    if (isBgs) {
      review.appendChild(reviewItem("Submission type", inputValue("grading_type")));
      review.appendChild(reviewItem("Return shipping", inputValue("return_shipping")));
    }
    review.appendChild(reviewItem("Name", inputValue("name")));
    review.appendChild(reviewItem("Email", inputValue("email")));
    review.appendChild(reviewItem("Phone", inputValue("phone")));
    review.appendChild(reviewItem("Account #", inputValue("account") || "New account"));
    var address = [inputValue("address"), inputValue("city"),
      [inputValue("state"), inputValue("zip")].filter(Boolean).join(" "),
      inputValue("country")].filter(Boolean).join(", ");
    review.appendChild(reviewItem("Address", address, true));

    var list = document.createElement("ul");
    list.className = "ff-review-list ff-full";
    var total = 0;
    var qtyTotal = 0;
    var lines = 0;
    if (body) {
      body.querySelectorAll(".ff-card-row").forEach(function (row) {
        var data = rowData(row);
        if (rowIsBlank(data)) return;
        var value = parseAmount(data.value);
        var qty = parseQty(data.qty);
        if (value === null || qty === null) return;
        lines += 1;
        qtyTotal += qty;
        total += value * qty;
        var item = document.createElement("li");
        var head = document.createElement("b");
        head.textContent = lines + ". " + [data.year, data.set_name,
          data.number ? "#" + data.number : "", data.player].filter(Boolean).join(" · ");
        item.appendChild(head);
        var extra = "Qty " + qty + " · $" + value.toLocaleString("en-US", {
          minimumFractionDigits: 2, maximumFractionDigits: 2});
        if (isBgs && data.min_grade) extra += " · Min grade " + data.min_grade;
        var tail = document.createElement("span");
        tail.textContent = " — " + extra;
        item.appendChild(tail);
        list.appendChild(item);
      });
    }
    var listWrap = document.createElement("div");
    listWrap.className = "ff-review-item ff-full";
    var title = document.createElement("span");
    title.textContent = "Cards to grade (" + lines + " line" + (lines === 1 ? "" : "s") + ")";
    listWrap.appendChild(title);
    if (list.children.length) listWrap.appendChild(list);
    else {
      var none = document.createElement("b");
      none.textContent = "No cards yet. Use Back to add cards.";
      listWrap.appendChild(none);
    }
    review.appendChild(listWrap);
    review.appendChild(reviewItem("Cards (total quantity)", String(qtyTotal)));
    review.appendChild(reviewItem("Total declared value", "$" + total.toLocaleString("en-US", {
      minimumFractionDigits: 2, maximumFractionDigits: 2})));
  }

  function showStep(number) {
    if (fallback) return;
    current = Math.max(1, Math.min(totalSteps, number));
    steps.forEach(function (step) {
      step.hidden = step.getAttribute("data-ff-step") !== String(current);
    });
    progressItems.forEach(function (item) {
      var n = parseInt(item.getAttribute("data-ff-progress"), 10);
      item.classList.toggle("active", n === current);
      item.classList.toggle("done", n < current);
      if (n === current) item.setAttribute("aria-current", "step");
      else item.removeAttribute("aria-current");
    });
    if (current === totalSteps) buildReview();
    var panel = steps[current - 1];
    if (panel && typeof panel.scrollIntoView === "function") {
      panel.scrollIntoView({ block: "nearest" });
    }
  }

  // ---- events ----

  if (graderInputs && graderInputs.length) {
    graderInputs.forEach(function (input) {
      input.addEventListener("change", function () {
        updateServices();
        applyGrader();
      });
    });
  }

  if (addBtn) addBtn.addEventListener("click", addRow);

  if (body) {
    body.addEventListener("click", function (event) {
      var removeBtn = event.target.closest("[data-ff-remove]");
      if (!removeBtn || !body.contains(removeBtn)) return;
      var row = removeBtn.closest(".ff-card-row");
      if (!row) return;
      var rows = body.querySelectorAll(".ff-card-row");
      if (rows.length <= 1) {
        row.querySelectorAll("input").forEach(function (input) {
          input.value = "";
        });
      } else {
        row.remove();
      }
      renumber();
    });
    body.addEventListener("input", updateTotal);
    body.addEventListener("blur", function (event) {
      var input = event.target;
      if (input && input.name === "qty" && input.value.trim() === "") {
        var row = input.closest(".ff-card-row");
        if (row && !rowIsBlank(rowData(row))) input.value = "1";
        updateTotal();
      }
    }, true);
  }

  form.querySelectorAll("[data-ff-next]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      if (validateStep(current)) showStep(current + 1);
    });
  });
  form.querySelectorAll("[data-ff-back]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      clearStepError(steps[current - 1]);
      showStep(current - 1);
    });
  });

  form.addEventListener("submit", function (event) {
    if (fallback) return;
    if (current < totalSteps) {
      event.preventDefault();
      if (validateStep(current)) showStep(current + 1);
      return;
    }
    if (!validateStep(4)) {
      event.preventDefault();
      showStep(4);
      return;
    }
    var payBtn = document.getElementById("ff-pay");
    if (payBtn) {
      window.setTimeout(function () { payBtn.disabled = true; }, 0);
    }
  });

  form.addEventListener("keydown", function (event) {
    if (event.key !== "Enter" || !event.target || event.target.tagName !== "INPUT") return;
    if (fallback || current >= totalSteps) return;
    if (event.target.closest("#ff-add-row")) return;
    event.preventDefault();
    var next = steps[current - 1].querySelector("[data-ff-next]");
    if (next) next.click();
  });

  // ---- start ----
  if (fallback) {
    form.classList.add("ff-fallback");
  } else {
    form.noValidate = true;
    form.classList.add("ff-wizard-on");
    showStep(1);
  }
  updateServices();
  applyGrader();
  renumber();
})();
