/* Wanted list: load 40 more cards when the bottom Load more button is pressed. */
(function () {
  "use strict";

  var button = document.getElementById("wanted-load-more");
  var list = document.getElementById("wanted-list");
  if (!button || !list) return;
  var moreRow = document.getElementById("wanted-more-row");
  var shown = document.getElementById("wanted-shown");
  var loading = false;

  function nextUrl() {
    return button.getAttribute("data-next-url") || button.getAttribute("href") || "";
  }

  button.addEventListener("click", function (event) {
    event.preventDefault();
    if (loading) return;
    var url = nextUrl();
    if (!url) return;
    loading = true;
    button.disabled = true;
    button.textContent = "Loading...";
    fetch(url, { credentials: "same-origin" })
      .then(function (response) {
        if (!response.ok) throw new Error("HTTP " + response.status);
        return response.text();
      })
      .then(function (html) {
        var doc = new DOMParser().parseFromString(html, "text/html");
        var rows = doc.querySelectorAll("#wanted-list .wanted-row");
        for (var i = 0; i < rows.length; i += 1) {
          list.appendChild(rows[i]);
        }
        if (shown) {
          shown.textContent = String(list.querySelectorAll(".wanted-row").length);
        }
        var fetchedButton = doc.getElementById("wanted-load-more");
        var fetchedNext = "";
        if (fetchedButton) {
          fetchedNext = fetchedButton.getAttribute("data-next-url")
            || fetchedButton.getAttribute("href") || "";
        }
        if (rows.length && fetchedNext) {
          button.setAttribute("data-next-url", fetchedNext);
          button.setAttribute("href", fetchedNext);
          button.disabled = false;
          button.textContent = "Load more";
          loading = false;
        } else if (moreRow) {
          moreRow.remove();
        } else {
          button.remove();
        }
      })
      .catch(function () {
        window.location.href = url;
      });
  });
})();
