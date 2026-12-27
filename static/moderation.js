/* Moderation page: user-selection modal and account search. */
(function () {
  "use strict";

  var dataEl = document.getElementById("moderation-data");
  if (!dataEl) return;
  var DATA = {};
  try { DATA = JSON.parse(dataEl.textContent || "{}"); } catch (err) { DATA = {}; }

  var modal = document.getElementById("mod-action-modal");
  if (!modal) return;
  var complaintSelect = document.getElementById("mod-complaint-select");
  var complaintBox = document.getElementById("mod-complaint-box");
  var complaintUsers = document.getElementById("mod-complaint-users");
  var complaintUsersList = document.getElementById("mod-complaint-users-list");
  var userSearch = document.getElementById("mod-user-search");
  var userSelect = document.getElementById("mod-user-select");
  var actionSelect = document.getElementById("mod-action");
  var decisionInput = document.getElementById("mod-decision");
  var outcomeInput = document.getElementById("mod-outcome");
  var summary = document.getElementById("mod-selected-summary");
  var errorBox = document.getElementById("mod-modal-error");
  var submitBtn = document.getElementById("mod-submit");
  var closeBtn = document.getElementById("mod-modal-close");
  var cancelBtn = document.getElementById("mod-cancel");
  var selectedKey = "";
  var accounts = DATA.accounts || [];
  var complaints = DATA.complaints || [];

  function accountByKey(key) {
    for (var i = 0; i < accounts.length; i += 1) {
      if (accounts[i].key === key) return accounts[i];
    }
    return null;
  }

  function complaintById(id) {
    for (var i = 0; i < complaints.length; i += 1) {
      if (complaints[i].id === id) return complaints[i];
    }
    return null;
  }

  function showError(message) {
    errorBox.textContent = message || "";
    errorBox.hidden = !message;
  }

  function updateSummary() {
    if (!selectedKey) {
      summary.textContent = "No user selected yet.";
      return;
    }
    var account = accountByKey(selectedKey);
    var label = account ? (account.name + (account.email ? " · " + account.email : "")) : selectedKey;
    var text = "Selected user: " + label;
    if (account && account.moderator) text += " (moderator: only the admin can act on this account)";
    summary.textContent = text;
  }

  function clearSelection() {
    selectedKey = "";
    var radios = complaintUsersList.querySelectorAll("input[type=radio]");
    for (var i = 0; i < radios.length; i += 1) radios[i].checked = false;
    userSelect.selectedIndex = -1;
    updateSummary();
  }

  function pickKey(key) {
    selectedKey = key;
    var radios = complaintUsersList.querySelectorAll("input[type=radio]");
    for (var i = 0; i < radios.length; i += 1) {
      radios[i].checked = radios[i].value === key;
    }
    if (accountByKey(key)) {
      userSelect.value = key;
      if (userSelect.value !== key) userSelect.selectedIndex = -1;
    } else {
      userSelect.selectedIndex = -1;
    }
    updateSummary();
  }

  function addRadio(key, name, roleLabel) {
    var label = document.createElement("label");
    label.className = "mod-radio";
    var input = document.createElement("input");
    input.type = "radio";
    input.name = "mod-complaint-user";
    input.value = key;
    input.addEventListener("change", function () {
      if (input.checked) pickKey(key);
    });
    var text = document.createElement("span");
    var account = accountByKey(key);
    var suffix = account && account.email ? " · " + account.email : "";
    text.textContent = name + suffix + " (" + roleLabel + ")";
    label.appendChild(input);
    label.appendChild(text);
    complaintUsersList.appendChild(label);
  }

  function syncComplaint(preferKey) {
    var complaint = complaintById(complaintSelect.value);
    complaintUsersList.innerHTML = "";
    clearSelection();
    if (!complaint) {
      complaintBox.hidden = true;
      complaintBox.innerHTML = "";
      complaintUsers.hidden = true;
      if (preferKey) pickKey(preferKey);
      return;
    }
    complaintBox.hidden = false;
    complaintBox.innerHTML = "";
    var title = document.createElement("p");
    var strong = document.createElement("b");
    var kindLabel = complaint.kind === "transaction" ? "Transaction report #"
      : (complaint.kind === "image" ? "Picture report #" : "Complaint #");
    strong.textContent = kindLabel + complaint.id
      + (complaint.kind === "transaction" ? " against " : " about ")
      + complaint.target_name;
    title.appendChild(strong);
    if (complaint.kind === "transaction") {
      var tx = document.createElement("p");
      tx.className = "tiny";
      tx.textContent = "Transaction " + (complaint.order_id || "")
        + " · " + (complaint.transaction_title || "Card")
        + " · " + (complaint.transaction_amount || "")
        + " · reporter was the " + (complaint.reporter_role || "party");
      complaintBox.appendChild(tx);
    }
    if (complaint.kind === "image") {
      var photoWrap = document.createElement("div");
      photoWrap.className = "mod-chat-photo-wrap";
      var photoLink = document.createElement("a");
      photoLink.href = "/moderation/chat-photo/" + encodeURIComponent(complaint.id);
      photoLink.target = "_blank";
      photoLink.rel = "noopener";
      var photo = document.createElement("img");
      photo.className = "mod-chat-photo";
      photo.src = photoLink.href;
      photo.alt = "Flagged chat picture";
      photoLink.appendChild(photo);
      photoWrap.appendChild(photoLink);
      var photoNote = document.createElement("span");
      photoNote.className = "tiny";
      photoNote.textContent = "Flagged chat picture · message " + (complaint.message_id || "unknown");
      photoWrap.appendChild(photoNote);
      complaintBox.appendChild(photoWrap);
    }
    var text = document.createElement("p");
    text.className = "mod-complaint-box-text";
    text.textContent = complaint.text || "";
    var by = document.createElement("p");
    by.className = "tiny";
    by.textContent = "Filed by " + complaint.reporter_name;
    complaintBox.appendChild(title);
    complaintBox.appendChild(text);
    complaintBox.appendChild(by);

    addRadio(complaint.target_key, complaint.target_name, "complaint at hand · target");
    if (complaint.reporter_key && complaint.reporter_key !== complaint.target_key) {
      addRadio(complaint.reporter_key, complaint.reporter_name, "reporter");
    }
    var others = complaint.other_users || [];
    for (var i = 0; i < others.length; i += 1) {
      if (!others[i] || !others[i].key) continue;
      if (others[i].key === complaint.target_key || others[i].key === complaint.reporter_key) continue;
      addRadio(others[i].key, others[i].name || "User", "other user named");
    }
    complaintUsers.hidden = false;
    pickKey(preferKey || complaint.target_key);
  }

  function fillUsers(query) {
    var q = String(query || "").trim().toLowerCase();
    var current = selectedKey;
    userSelect.innerHTML = "";
    var placeholder = document.createElement("option");
    placeholder.value = "";
    placeholder.disabled = true;
    placeholder.textContent = accounts.length ? "Select an account" : "No other accounts";
    userSelect.appendChild(placeholder);
    for (var i = 0; i < accounts.length; i += 1) {
      var account = accounts[i];
      var hay = (account.name + " " + account.email + " " + account.key).toLowerCase();
      if (q && hay.indexOf(q) === -1) continue;
      var option = document.createElement("option");
      option.value = account.key;
      var label = account.name + (account.email ? " · " + account.email : "");
      if (account.moderator) label += " · moderator";
      if (account.status === "suspended") label += " · suspended";
      if (account.status === "banned") label += " · banned";
      option.textContent = label;
      userSelect.appendChild(option);
    }
    if (current && accountByKey(current)) {
      userSelect.value = current;
      if (userSelect.value !== current) userSelect.selectedIndex = -1;
    }
  }

  function openModal(options) {
    options = options || {};
    showError("");
    decisionInput.value = "";
    outcomeInput.value = "";
    actionSelect.value = "suspend";
    userSearch.value = "";
    fillUsers("");
    if (options.complaintId) {
      complaintSelect.value = options.complaintId;
      syncComplaint("");
      if (!selectedKey) pickKey(options.userKey || "");
    } else {
      complaintSelect.value = "";
      syncComplaint(options.userKey || "");
    }
    updateSummary();
    modal.hidden = false;
    document.body.classList.add("mod-modal-open");
    if (!selectedKey && userSearch) userSearch.focus();
  }

  function closeModal() {
    modal.hidden = true;
    document.body.classList.remove("mod-modal-open");
  }

  var openers = document.querySelectorAll("[data-open-complaint]");
  for (var i = 0; i < openers.length; i += 1) {
    openers[i].addEventListener("click", function (event) {
      openModal({ complaintId: event.currentTarget.getAttribute("data-open-complaint") || "" });
    });
  }
  var userOpeners = document.querySelectorAll("[data-open-user]");
  for (var j = 0; j < userOpeners.length; j += 1) {
    userOpeners[j].addEventListener("click", function (event) {
      openModal({ userKey: event.currentTarget.getAttribute("data-open-user") || "" });
    });
  }

  complaintSelect.addEventListener("change", function () {
    showError("");
    syncComplaint("");
  });
  userSelect.addEventListener("change", function () {
    if (!userSelect.value) return;
    selectedKey = userSelect.value;
    var radios = complaintUsersList.querySelectorAll("input[type=radio]");
    for (var i = 0; i < radios.length; i += 1) radios[i].checked = radios[i].value === selectedKey;
    showError("");
    updateSummary();
  });
  userSearch.addEventListener("input", function () {
    fillUsers(userSearch.value);
  });
  closeBtn.addEventListener("click", closeModal);
  cancelBtn.addEventListener("click", closeModal);
  modal.addEventListener("click", function (event) {
    if (event.target === modal) closeModal();
  });
  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape" && !modal.hidden) closeModal();
  });

  submitBtn.addEventListener("click", function () {
    showError("");
    if (!selectedKey) {
      showError("Select the user first: use a user on the complaint or pick any other user.");
      return;
    }
    var action = actionSelect.value;
    var complaintId = complaintSelect.value || "";
    submitBtn.disabled = true;
    fetch("/api/moderation/action", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      credentials: "same-origin",
      body: JSON.stringify({
        user_key: selectedKey,
        action: action,
        complaint_id: complaintId,
        decision: decisionInput.value || "",
        outcome: outcomeInput.value || ""
      })
    }).then(function (res) {
      return res.json().catch(function () { return {}; }).then(function (body) {
        return { ok: res.ok, body: body };
      });
    }).then(function (result) {
      submitBtn.disabled = false;
      if (!result.ok || !result.body.ok) {
        showError((result.body && result.body.error) || "The action could not be saved.");
        return;
      }
      closeModal();
      window.location = "/moderation?notice=action-saved#mod-history";
    }).catch(function () {
      submitBtn.disabled = false;
      showError("Cannot reach the server. Try again.");
    });
  });

  var accountSearch = document.getElementById("mod-account-search");
  if (accountSearch) {
    accountSearch.addEventListener("input", function () {
      var q = accountSearch.value.trim().toLowerCase();
      var rows = document.querySelectorAll("[data-account-row]");
      for (var k = 0; k < rows.length; k += 1) {
        var hay = rows[k].getAttribute("data-search") || "";
        rows[k].hidden = Boolean(q) && hay.indexOf(q) === -1;
      }
    });
  }
})();
