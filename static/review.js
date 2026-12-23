/* Site review prompt after 3 graded cards, and the review page star buttons. */
(function () {
  "use strict";

  var GROUPS_KEY = "cg_review_graded_groups_v1";
  var ANSWERED_KEY = "cg_review_answered_v1";

  function $(sel, root) { return (root || document).querySelector(sel); }
  function $all(sel, root) {
    return Array.prototype.slice.call((root || document).querySelectorAll(sel));
  }

  function readGroups() {
    try {
      var raw = window.localStorage.getItem(GROUPS_KEY);
      var list = raw ? JSON.parse(raw) : [];
      return Array.isArray(list) ? list : [];
    } catch (err) {
      return [];
    }
  }

  function writeGroups(list) {
    try { window.localStorage.setItem(GROUPS_KEY, JSON.stringify(list.slice(-50))); } catch (err) {}
  }

  function answered() {
    try { return window.localStorage.getItem(ANSWERED_KEY) === "1"; } catch (err) { return false; }
  }

  function markAnswered() {
    try { window.localStorage.setItem(ANSWERED_KEY, "1"); } catch (err) {}
  }

  function postReview(stars) {
    return fetch("/api/review", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      credentials: "same-origin",
      body: JSON.stringify({ stars: stars || 0 })
    }).then(function (res) {
      return res.json().catch(function () { return {}; });
    }).catch(function () { return {}; });
  }

  function openPrompt() {
    var box = $("#review-prompt");
    if (!box || answered()) return;
    box.hidden = false;
    var first = box.querySelector("[data-review-star]");
    if (first && typeof first.focus === "function") first.focus();
  }

  function closePrompt() {
    var box = $("#review-prompt");
    if (box) box.hidden = true;
  }

  function showThanks() {
    var form = $("#review-form");
    var thanks = $("#review-thanks");
    if (form) form.hidden = true;
    if (thanks) thanks.hidden = false;
  }

  window.cgNoteGradedCard = function (group) {
    if (!group || answered()) return;
    var list = readGroups();
    if (list.indexOf(group) === -1) {
      list.push(group);
      writeGroups(list);
    }
    if (list.length >= 3) window.setTimeout(openPrompt, 400);
  };

  document.addEventListener("click", function (ev) {
    var target = ev.target;
    if (!target || !target.closest) return;

    var star = target.closest("[data-review-star]");
    if (star) {
      ev.preventDefault();
      markAnswered();
      var value = Number(star.getAttribute("data-review-star")) || 0;
      postReview(value).then(function () {
        if ($("#review-thanks")) {
          showThanks();
        } else {
          closePrompt();
        }
      });
      return;
    }

    var skip = target.closest("[data-review-skip]");
    if (skip) {
      ev.preventDefault();
      markAnswered();
      postReview(0).then(function () {
        if ($("#review-thanks")) {
          showThanks();
        } else {
          closePrompt();
        }
      });
    }
  });

  $all("[data-review-star]").forEach(function (star) {
    star.addEventListener("mouseenter", function () {
      var value = Number(star.getAttribute("data-review-star")) || 0;
      $all("[data-review-star]").forEach(function (other) {
        var active = (Number(other.getAttribute("data-review-star")) || 0) <= value;
        other.classList.toggle("hot", active);
      });
    });
  });
})();
