/* Site review prompt: once on the 3rd graded card, then once every 50 graded
   cards (50, 100, 150...). Each user has their own count in this browser.
   Plus the review page star buttons. */
(function () {
  "use strict";

  var OWNER = String(window.USER_KEY || "guest");
  var COUNT_KEY = "cg_review_v2:" + OWNER + ":count";
  var SHOWN_KEY = "cg_review_v2:" + OWNER + ":shown";
  var SEEN_KEY = "cg_review_v2:" + OWNER + ":seen";
  var SEEN_MAX = 5000;

  function $(sel, root) { return (root || document).querySelector(sel); }
  function $all(sel, root) {
    return Array.prototype.slice.call((root || document).querySelectorAll(sel));
  }

  function readInt(key) {
    try {
      var value = parseInt(window.localStorage.getItem(key) || "0", 10);
      return value > 0 ? value : 0;
    } catch (err) {
      return 0;
    }
  }

  function writeInt(key, value) {
    try { window.localStorage.setItem(key, String(value)); } catch (err) {}
  }

  function readSeen() {
    try {
      var raw = window.localStorage.getItem(SEEN_KEY);
      var list = raw ? JSON.parse(raw) : [];
      return Array.isArray(list) ? list : [];
    } catch (err) {
      return [];
    }
  }

  function writeSeen(list) {
    try {
      window.localStorage.setItem(SEEN_KEY, JSON.stringify(list.slice(-SEEN_MAX)));
    } catch (err) {}
  }

  function promptDue(count) {
    return count === 3 || (count >= 50 && count % 50 === 0);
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

  function openPrompt(count) {
    var box = $("#review-prompt");
    if (!box) return;
    var line = box.querySelector("[data-review-count]");
    if (line) line.textContent = "You graded " + count + " cards. Give the site 1 to 5 stars, or nothing. The review is anonymous.";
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
    // The same card is graded again on every edit. Count it only once.
    var tag = String(group || "");
    if (!tag) return;
    var seen = readSeen();
    if (seen.indexOf(tag) !== -1) return;
    seen.push(tag);
    writeSeen(seen);

    var count = readInt(COUNT_KEY) + 1;
    writeInt(COUNT_KEY, count);
    if (!promptDue(count)) return;
    if (readInt(SHOWN_KEY) === count) return;
    writeInt(SHOWN_KEY, count);
    window.setTimeout(function () { openPrompt(count); }, 400);
  };

  document.addEventListener("click", function (ev) {
    var target = ev.target;
    if (!target || !target.closest) return;

    var star = target.closest("[data-review-star]");
    if (star) {
      ev.preventDefault();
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
