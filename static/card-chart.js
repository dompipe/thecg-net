/* The grade chart: the graded population and the price of each grade.

The numbers come from /api/market, which reads them from CardSight. The chart
is shown in the report panel and in the card modal, so both read the same card
and show the same numbers.

Two bars stand on every grade: the median price of that grade, and how many
examples of that grade CardSight has counted. Half grades are kept, and every
grade of the grading company is drawn in order, from raw up to 10.
*/
(() => {
  "use strict";

  const ESC = document.createElement("div");
  function esc(value) {
    ESC.textContent = String(value == null ? "" : value);
    return ESC.innerHTML;
  }

  function money(v) {
    if (v == null || v === "" || isNaN(Number(v))) return "–";
    return "$" + Number(v).toLocaleString(undefined,
      { maximumFractionDigits: 2, minimumFractionDigits: 0 });
  }

  // The two companies collectors meet most lead the picker, BGS first.
  const LEAD = ["BGS", "PSA"];

  function order(list) {
    const lead = LEAD.filter((c) => list.includes(c));
    const rest = list.filter((c) => !LEAD.includes(c)).sort((a, b) => a.localeCompare(b));
    return lead.concat(rest);
  }

  function companies(data) {
    return order([...new Set(((data && data.grades) || []).map((r) => r.company))]);
  }

  function pick(data, company) {
    const list = companies(data);
    if (company && list.includes(company)) return company;
    return list[0] || "";
  }

  // The bars of one company. `mine` is the grade the app gave the card; its
  // bar is marked, so the report and the market read together.
  function bars(data, company, mine) {
    const rows = ((data && data.grades) || [])
      .filter((r) => r.company === company)
      .sort((a, b) => a.value - b.value);
    if (!rows.length) return `<p class="muted">CardSight lists this card but has no grades for it.</p>`;
    if (!rows.some((r) => Number(r.price) > 0)) {
      // A chart of dashes says nothing. Say in words that there is no data.
      return `<p class="muted">CardSight lists this card, but it has no recorded sale at any grade, so there is no price to show.</p>`;
    }
    const top = Math.max(1, ...rows.map((r) => (Number(r.price) > 0 ? Number(r.price) : 0)));
    const popGrades = (((data.population || {}).companies) || {})[company] || {};
    const popTop = Math.max(1, ...Object.values(popGrades).map(Number));
    const want = mine == null || mine === "" ? null : Number(mine);
    return `<div class="mchart">${rows.map((r) => {
      const price = Number(r.price) || 0;
      const count = popGrades[r.grade];
      const n = Number(count == null ? 0 : count);
      const ph = price > 0 ? Math.max(6, (price / top) * 150) : 3;
      const pp = n > 0 ? Math.max(4, (n / popTop) * 60) : 2;
      const onMine = want != null && !isNaN(want) && Number(r.value) === want;
      const tip = `${company} ${r.grade}: ${money(r.price)}`
        + `${r.basis === "asked" ? " (asking price, not a sale)" : ""}`
        + ` · ${r.sales || 0} sold · ${n.toLocaleString()} graded`
        + (onMine ? " · your app estimate" : "");
      return `<div class="mbar${onMine ? " mine" : ""}" title="${esc(tip)}">
        <span class="mprice">${money(r.price)}${r.basis === "asked" ? "<i>ask</i>" : ""}</span>
        <span class="mcol" style="height:${ph.toFixed(1)}px"></span>
        <span class="mcol pop" style="height:${pp.toFixed(0)}px"></span>
        <span class="mpop">${n.toLocaleString()}</span>
        <span class="mgrade">${esc(r.grade)}</span>
      </div>`;
    }).join("")}</div>`;
  }

  // The whole chart: the company picker, the bars, the legend and the note
  // that says whether the population is for this card or its set.
  function chart(data, company, mine) {
    if (!data) return "";
    const list = companies(data);
    if (!list.length) return `<p class="muted">CardSight lists this card but has no grades for it.</p>`;
    const chosen = pick(data, company);
    const pop = data.population || {};
    if (!((data.grades || []).some((r) => Number(r.price) > 0))) {
      // No sale at any grade. Three dashes over nothing says nothing, so say
      // in words that CardSight has no price for this card.
      const counted = pop.scope === "set"
        ? ` Its set, ${esc(pop.set_name || "")}, has a population of ${(pop.total || 0).toLocaleString()} graded cards.`
        : (pop.total ? ` Population: ${(pop.total).toLocaleString()} graded.` : " It has no graded population for it either.");
      return `<p class="muted">CardSight lists this card, but it has no recorded sale at any grade, so there is no price to show.${counted}</p>`;
    }
    const scope = pop.scope === "set"
      ? `CardSight has no count for this one card. Population: the whole set <b>${esc(pop.set_name || "")}</b>.`
      : `Graded population: <b>${(pop.total || 0).toLocaleString()}</b>, all companies.`;
    return `<div class="mhead">
        <label class="select modal-pick"><span>Grades</span>
          <select data-market-company>
            ${list.map((c) => `<option value="${esc(c)}"${c === chosen ? " selected" : ""}>${esc(c)}</option>`).join("")}
          </select>
        </label>
        <span class="muted">Last ${esc(String(data.period || "").replace("d", ""))} days</span>
      </div>
      <div data-market-bars>${bars(data, chosen, mine)}</div>
      <div class="mlegend">
        <span><i class="sw price"></i>Price</span>
        <span><i class="sw pop"></i>Population</span>
        <span class="muted">ask = asking price, not a sale</span>
      </div>
      <p class="muted mscope">${scope}</p>${data.note ? `<p class="muted mscope">${esc(data.note)}</p>` : ""}`;
  }

  // Draw the chart into `box` and keep the company picker working.
  function draw(box, data, company, mine) {
    if (!box) return;
    let chosen = pick(data, company);
    box.innerHTML = chart(data, chosen, mine);
    const sel = box.querySelector("[data-market-company]");
    const holder = box.querySelector("[data-market-bars]");
    if (sel && holder) {
      sel.addEventListener("change", () => {
        chosen = sel.value;
        holder.innerHTML = bars(data, chosen, mine);
      });
    }
  }

  window.CarderChart = { draw, chart, money, esc, companies };
})();
