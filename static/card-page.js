/* The full page of one card: the grade chart.

The page is rendered by the server (/card), so the card, the prices and the
population are already in the page. This file draws the chart with the same code
the report panel and the card view use, so one card reads the same everywhere.
*/
(() => {
  "use strict";

  const box = document.querySelector("#market-chart");
  const data = window.CARD_DATA;
  if (!box || !data) return;

  const chart = window.CarderChart;
  if (!chart) {
    box.innerHTML = '<p class="cp-note">The grade chart did not load. Reload the page with Ctrl+F5.</p>';
    return;
  }

  // The grade the app gave this card marks its bar in the chart.
  const mine = window.CARD_GRADE ? String(window.CARD_GRADE) : null;
  chart.draw(box, data, "", mine);
})();
