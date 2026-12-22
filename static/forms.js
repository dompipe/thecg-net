/* Grading form fill: add/remove card rows, switch PSA/BGS fields, live total. */
(function () {
  "use strict";

  var form = document.getElementById("grading-form");
  if (!form) return;

  var MAX_ROWS = 25;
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

  function updateTotal() {
    if (!body) return;
    var total = 0;
    var count = 0;
    body.querySelectorAll(".ff-card-row").forEach(function (row) {
      var valueInput = row.querySelector('input[name="value"]');
      var qtyInput = row.querySelector('input[name="qty"]');
      var valueText = valueInput ? valueInput.value.replace(/[^0-9.]/g, "") : "";
      var value = parseFloat(valueText);
      var qtyText = qtyInput ? qtyInput.value.trim() : "";
      var qty = qtyText ? parseInt(qtyText, 10) : 1;
      if (!isFinite(value) || value < 0) return;
      if (!isFinite(qty) || qty < 1) return;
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
    var qty = row.querySelector('input[name="qty"]');
    if (qty && !qty.value) qty.value = "1";
    applyGrader();
    renumber();
    var first = row.querySelector('input[name="year"]');
    if (first) first.focus();
  }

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
  }

  updateServices();
  applyGrader();
  renumber();
})();
