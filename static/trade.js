/* Shared controls for My list, Trade and Chat pages. */
(function () {
  "use strict";

  function $(sel) { return document.querySelector(sel); }
  function $all(sel) { return Array.prototype.slice.call(document.querySelectorAll(sel)); }

  // Saved card photos show the card from the original large photo. The photo
  // file stays whole: the view is cut to the four saved outline points in
  // photo pixels, moved 5 pixels outward from the card edge so the card's own
  // border is not clipped. object-view-box makes the view tight to the card;
  // without it, clip-path alone hides the background around the card.
  const CROP_OUTSIDE_PX = 5;

  function boxFromPoints(points) {
    let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    for (let i = 0; i < points.length; i++) {
      const x = points[i][0];
      const y = points[i][1];
      x0 = Math.min(x0, x); y0 = Math.min(y0, y);
      x1 = Math.max(x1, x); y1 = Math.max(y1, y);
    }
    if (x1 - x0 < 2 || y1 - y0 < 2) return null;
    return { points: points, x0: x0, y0: y0, x1: x1, y1: y1 };
  }

  function expandPoints(points, margin, width, height) {
    if (!(margin > 0) || points.length !== 4) return points;
    let cx = 0, cy = 0;
    points.forEach(function (p) { cx += p[0]; cy += p[1]; });
    cx /= 4; cy /= 4;
    const lines = [];
    for (let i = 0; i < 4; i++) {
      const p0 = points[i];
      const p1 = points[(i + 1) % 4];
      const dx = p1[0] - p0[0];
      const dy = p1[1] - p0[1];
      const len = Math.hypot(dx, dy);
      if (len < 1e-6) return points;
      let nx = dy / len;
      let ny = -dx / len;
      const mx = (p0[0] + p1[0]) / 2;
      const my = (p0[1] + p1[1]) / 2;
      if ((cx - mx) * nx + (cy - my) * ny > 0) { nx = -nx; ny = -ny; }
      lines.push({ x: p0[0] + margin * nx, y: p0[1] + margin * ny, dx: dx, dy: dy });
    }
    const out = [];
    for (let i = 0; i < 4; i++) {
      const a = lines[(i + 3) % 4];
      const b = lines[i];
      const det = a.dx * b.dy - a.dy * b.dx;
      if (Math.abs(det) < 1e-9) return points;
      const t = ((b.x - a.x) * b.dy - (b.y - a.y) * b.dx) / det;
      out.push([
        Math.max(0, Math.min(width, a.x + t * a.dx)),
        Math.max(0, Math.min(height, a.y + t * a.dy)),
      ]);
    }
    return out;
  }

  function cardQuad(raw, width, height) {
    let quad;
    try { quad = JSON.parse(raw); } catch (_) { return null; }
    if (!Array.isArray(quad) || quad.length !== 4) return null;
    const points = [];
    for (let i = 0; i < 4; i++) {
      const point = quad[i];
      if (!Array.isArray(point) || point.length < 2) return null;
      const x = Math.max(0, Math.min(width, Number(point[0])));
      const y = Math.max(0, Math.min(height, Number(point[1])));
      if (!Number.isFinite(x) || !Number.isFinite(y)) return null;
      points.push([x, y]);
    }
    return boxFromPoints(points);
  }

  function cropQuad(raw, width, height) {
    const base = cardQuad(raw, width, height);
    if (!base) return null;
    return boxFromPoints(expandPoints(base.points, CROP_OUTSIDE_PX, width, height));
  }

  function clipCardPhoto(img) {
    const raw = img.getAttribute("data-crop-quad");
    if (!raw) return;
    const width = Number(img.naturalWidth);
    const height = Number(img.naturalHeight);
    if (!width || !height) return;
    const box = cropQuad(raw, width, height);
    if (!box) return;
    const polygonFor = function (baseX, baseY, baseW, baseH) {
      return "polygon(" + box.points.map(function (p) {
        const x = Math.max(0, Math.min(100, ((p[0] - baseX) / baseW) * 100));
        const y = Math.max(0, Math.min(100, ((p[1] - baseY) / baseH) * 100));
        return x.toFixed(3) + "% " + y.toFixed(3) + "%";
      }).join(", ") + ")";
    };
    let polygon;
    if (window.CSS && CSS.supports && CSS.supports("object-view-box", "inset(0px)")) {
      const aspect = (box.x1 - box.x0) / (box.y1 - box.y0);
      const inset = [box.y0 / height * 100, (width - box.x1) / width * 100,
                     (height - box.y1) / height * 100, box.x0 / width * 100];
      img.style.objectViewBox = "inset(" + inset.map(function (value) {
        return value.toFixed(4) + "%";
      }).join(" ") + ")";
      img.style.aspectRatio = aspect.toFixed(4);
      img.style.setProperty("--card-crop-aspect", aspect.toFixed(4));
      img.classList.add("card-photo-crop");
      polygon = polygonFor(box.x0, box.y0, box.x1 - box.x0, box.y1 - box.y0);
    } else {
      polygon = polygonFor(0, 0, width, height);
    }
    img.style.clipPath = polygon;
    img.style.webkitClipPath = polygon;
  }

  // Inner guides: the amber centering frame lines from the grader, drawn over
  // the card. The saved frame is in the rectified card (1080 x 1512); the
  // saved outline maps it back onto the photo.
  const GUIDE_W = 1080;
  const GUIDE_H = 1512;

  function frameLines(quad, frame) {
    const lines = [];
    function project(u, v) {
      const topX = quad[0][0] + (quad[1][0] - quad[0][0]) * u;
      const topY = quad[0][1] + (quad[1][1] - quad[0][1]) * u;
      const botX = quad[3][0] + (quad[2][0] - quad[3][0]) * u;
      const botY = quad[3][1] + (quad[2][1] - quad[3][1]) * u;
      return [topX + (botX - topX) * v, topY + (botY - topY) * v];
    }
    function add(u0, v0, u1, v1) {
      if (![u0, v0, u1, v1].every(Number.isFinite)) return;
      if (u0 < 0 || u0 > 1 || u1 < 0 || u1 > 1 || v0 < 0 || v0 > 1 || v1 < 0 || v1 > 1) return;
      lines.push([project(u0, v0), project(u1, v1)]);
    }
    const left = Number(frame.left) / GUIDE_W;
    const right = Number(frame.right) / GUIDE_W;
    const top = Number(frame.top) / GUIDE_H;
    const bottom = Number(frame.bottom) / GUIDE_H;
    if (left > 0 && left < 1) add(left, 0, left, 1);
    if (right > 0 && right < 1) add(right, 0, right, 1);
    if (top > 0 && top < 1) add(0, top, 1, top);
    if (bottom > 0 && bottom < 1) add(0, bottom, 1, bottom);
    return lines;
  }

  function svgNode(name) {
    return document.createElementNS("http://www.w3.org/2000/svg", name);
  }

  function fillGuideSvg(svg, lines) {
    lines.forEach(function (line) {
      ["guide-under", "guide-line"].forEach(function (cls) {
        const el = svgNode("line");
        el.setAttribute("x1", line[0][0].toFixed(2));
        el.setAttribute("y1", line[0][1].toFixed(2));
        el.setAttribute("x2", line[1][0].toFixed(2));
        el.setAttribute("y2", line[1][1].toFixed(2));
        el.setAttribute("class", cls);
        svg.appendChild(el);
      });
    });
  }

  function addGuideOverlay(img) {
    if (img.dataset.guideAdded) return;
    const frameRaw = img.getAttribute("data-guide-frame");
    if (!frameRaw) return;
    const width = Number(img.naturalWidth);
    const height = Number(img.naturalHeight);
    if (!width || !height) return;
    let frame;
    try { frame = JSON.parse(frameRaw); } catch (_) { return; }
    if (!frame || typeof frame !== "object") return;
    const raw = img.getAttribute("data-crop-quad");
    const cardBox = cardQuad(raw, width, height);
    const box = cropQuad(raw, width, height);
    if (!cardBox || !box) return;
    const lines = frameLines(cardBox.points, frame);
    if (!lines.length) return;
    const cropped = !!img.style.objectViewBox;
    let wrap = img.parentNode;
    if (!(wrap && wrap.classList && wrap.classList.contains("card-crop-wrap"))) {
      wrap = document.createElement("span");
      wrap.className = "card-crop-wrap";
      img.parentNode.insertBefore(wrap, img);
      wrap.appendChild(img);
    }
    if (cropped) {
      wrap.style.aspectRatio = img.style.aspectRatio;
      wrap.style.setProperty("--card-crop-aspect", img.style.getPropertyValue("--card-crop-aspect"));
    }
    const svg = svgNode("svg");
    svg.setAttribute("class", "card-guide-overlay");
    svg.setAttribute("aria-hidden", "true");
    svg.setAttribute("preserveAspectRatio", "none");
    if (cropped) {
      svg.setAttribute("viewBox", [box.x0, box.y0, box.x1 - box.x0, box.y1 - box.y0]
        .map(function (value) { return value.toFixed(2); }).join(" "));
    } else {
      svg.setAttribute("viewBox", "0 0 " + width + " " + height);
    }
    fillGuideSvg(svg, lines);
    wrap.appendChild(svg);
    img.dataset.guideAdded = "1";
  }

  function setupCardPhotoCrop() {
    $all("img[data-crop-quad]").forEach(function (img) {
      if (img.dataset.cropBound) return;
      img.dataset.cropBound = "1";
      const run = function () { clipCardPhoto(img); addGuideOverlay(img); };
      if (img.complete && img.naturalWidth) run();
      img.addEventListener("load", run);
    });
  }
  setupCardPhotoCrop();

  // Card detail page: the inner guides sit on the full saved photo.
  function setupDetailGuides() {
    const stage = $("#detail-photo-stage");
    const img = $("#detail-photo-img");
    if (!stage || !img) return;
    const frameRaw = stage.getAttribute("data-guide-frame");
    const quadRaw = stage.getAttribute("data-guide-quad");
    if (!frameRaw || !quadRaw) return;
    const build = function () {
      if (stage.dataset.guideAdded) return;
      const width = Number(img.naturalWidth);
      const height = Number(img.naturalHeight);
      if (!width || !height) return;
      let frame;
      try { frame = JSON.parse(frameRaw); } catch (_) { return; }
      if (!frame || typeof frame !== "object") return;
      const box = cardQuad(quadRaw, width, height);
      if (!box) return;
      const lines = frameLines(box.points, frame);
      if (!lines.length) return;
      const svg = svgNode("svg");
      svg.setAttribute("class", "card-guide-overlay detail-guide-overlay");
      svg.setAttribute("aria-hidden", "true");
      svg.setAttribute("preserveAspectRatio", "none");
      svg.setAttribute("viewBox", "0 0 " + width + " " + height);
      fillGuideSvg(svg, lines);
      const flaws = $("#flaw-overlay");
      if (flaws && flaws.parentNode === stage) stage.insertBefore(svg, flaws);
      else stage.appendChild(svg);
      stage.dataset.guideAdded = "1";
    };
    if (img.complete && img.naturalWidth) build();
    img.addEventListener("load", build);
  }
  setupDetailGuides();

  // Preload both picture files of each shown card: the one with inner guides
  // and the one without. The guide switch then changes the picture at once.
  const preloadedPictures = new Set();
  function preloadPicture(url) {
    if (!url || preloadedPictures.has(url)) return;
    preloadedPictures.add(url);
    const img = new Image();
    img.decoding = "async";
    img.src = url;
  }
  function preloadGuidePair(img) {
    if (!img || (img.closest && img.closest("[hidden]"))) return;
    preloadPicture(img.getAttribute("data-crop-plain"));
    preloadPicture(img.getAttribute("data-crop-guides"));
  }
  function preloadVisibleGuides() {
    $all("img[data-crop-plain][data-crop-guides]").forEach(preloadGuidePair);
  }

  // One switch on the page turns the inner guides on or off. My list uses
  // small cropped picture files: one with guides and one without, for both
  // sides of the card. The switch swaps the picture files.
  (function setupInnerGuideToggle() {
    const buttons = $all(".inner-guides-toggle");
    function syncImages(on) {
      $all("img[data-crop-plain][data-crop-guides]").forEach(function (img) {
        const next = on ? img.getAttribute("data-crop-guides") : img.getAttribute("data-crop-plain");
        if (next && img.getAttribute("src") !== next) img.setAttribute("src", next);
      });
    }
    function sync() {
      const on = document.body.classList.contains("inner-guides-on");
      buttons.forEach(function (button) {
        button.setAttribute("aria-pressed", on ? "true" : "false");
        button.textContent = on ? "Hide inner guides" : "Show inner guides";
      });
      syncImages(on);
      preloadVisibleGuides();
    }
    if (!buttons.length) return;
    // Guides start on, so a listing shows its centering frame.
    document.body.classList.add("inner-guides-on");
    buttons.forEach(function (button) {
      button.addEventListener("click", function () {
        document.body.classList.toggle("inner-guides-on");
        sync();
      });
    });
    sync();
  })();

  function toast(text, kind) {
    const el = $("#toast");
    if (!el) { if (text) console.log(text); return; }
    el.textContent = text;
    el.className = "toast" + (kind === "info" ? " info" : "");
    el.hidden = false;
    clearTimeout(toast._t);
    toast._t = setTimeout(function () { el.hidden = true; }, 6500);
  }

  // My list paging and search: show 20 cards at a time. "Show next 20" adds
  // the next page below without moving the page; the number buttons skip to
  // one page.
  let refreshListPaging = function () {};
  (function setupListPaging() {
    const list = $("#list");
    if (!list) return;
    const PAGE_SIZE = 20;
    const search = $("#list-search");
    const searchStatus = $("#list-search-status");
    const loadMore = $("#list-load-more");
    const pager = $("#list-pager");
    const pageStatus = $("#list-page-status");
    let query = "";
    let firstPage = 1;
    let lastPage = 1;

    function allItems() {
      return $all("#list > .trade-card");
    }
    function filteredItems(all) {
      if (!query) return all;
      return all.filter(function (item) {
        const text = item.dataset.search || "";
        return String(text).toLowerCase().indexOf(query) !== -1;
      });
    }
    function pageCount(filtered) {
      return Math.max(1, Math.ceil(filtered.length / PAGE_SIZE));
    }
    function renderList(scrollToTop) {
      const all = allItems();
      const filtered = filteredItems(all);
      const pages = pageCount(filtered);
      if (firstPage > pages) firstPage = pages;
      if (lastPage > pages) lastPage = pages;
      if (lastPage < firstPage) lastPage = firstPage;
      const start = (firstPage - 1) * PAGE_SIZE;
      const end = Math.min(filtered.length, lastPage * PAGE_SIZE);
      all.forEach(function (item) {
        item.hidden = true;
      });
      filtered.forEach(function (item, index) {
        item.hidden = !(index >= start && index < end);
      });
      syncSelectAll($("#list-select-all"), ".card-select");
      preloadVisibleGuides();
      const count = $("#list-count");
      if (count) {
        count.textContent = query
          ? filtered.length + " of " + all.length + (all.length === 1 ? " card" : " cards")
          : all.length + (all.length === 1 ? " card" : " cards");
      }
      if (searchStatus) {
        searchStatus.textContent = query ? filtered.length + (filtered.length === 1 ? " match" : " matches") : "";
      }
      if (pageStatus) {
        if (!filtered.length) pageStatus.textContent = "No cards match your search.";
        else if (firstPage === lastPage) pageStatus.textContent = "Page " + firstPage + " of " + pages;
        else pageStatus.textContent = "Pages " + firstPage + " to " + lastPage + " of " + pages;
      }
      if (loadMore) {
        loadMore.hidden = lastPage >= pages;
        loadMore.textContent = "Show next 20";
      }
      if (pager) {
        pager.textContent = "";
        for (let page = 1; page <= pages; page += 1) {
          const button = document.createElement("button");
          button.type = "button";
          button.className = "btn btn-sm list-page-btn" + (page >= firstPage && page <= lastPage ? " primary" : "");
          button.textContent = String(page);
          button.dataset.page = String(page);
          button.setAttribute("aria-label", "Show page " + page);
          if (page === lastPage) button.setAttribute("aria-current", "page");
          pager.appendChild(button);
        }
      }
      if (scrollToTop && typeof list.scrollIntoView === "function") {
        list.scrollIntoView({ block: "start" });
      }
    }

    refreshListPaging = function () { renderList(false); };
    if (search) {
      search.addEventListener("input", function () {
        query = search.value.trim().toLowerCase();
        firstPage = 1;
        lastPage = 1;
        renderList(false);
      });
    }
    if (loadMore) {
      loadMore.addEventListener("click", function () {
        const pages = pageCount(filteredItems(allItems()));
        if (lastPage < pages) lastPage += 1;
        renderList(false);
      });
    }
    if (pager) {
      pager.addEventListener("click", function (ev) {
        const button = ev.target && ev.target.closest ? ev.target.closest(".list-page-btn") : null;
        if (!button) return;
        const page = Number(button.dataset.page) || 1;
        firstPage = page;
        lastPage = page;
        renderList(true);
      });
    }
    renderList(false);
  })();

  // Show More: reveal the full score breakdown of one card.
  $all(".card-more").forEach(function (button) {
    button.addEventListener("click", function () {
      const box = document.getElementById(button.dataset.target);
      if (!box) return;
      const open = box.hidden;
      box.hidden = !open;
      button.textContent = open ? "Show Less" : "Show More";
      button.setAttribute("aria-expanded", open ? "true" : "false");
    });
  });

  // Close the My list card Actions menu after a choice.
  $all(".card-actions-menu").forEach(function (menu) {
    menu.addEventListener("click", function (event) {
      const item = event.target.closest ? event.target.closest("a, button") : null;
      if (!item || item.disabled) return;
      menu.open = false;
    });
  });

  // Show graded version: the card photo in a slab with its grade.
  $all(".graded-toggle").forEach(function (button) {
    button.addEventListener("click", function () {
      const box = document.getElementById(button.dataset.target);
      if (!box) return;
      const open = box.hidden;
      box.hidden = !open;
      button.textContent = open ? "Hide graded version" : "Show graded version";
      button.setAttribute("aria-expanded", open ? "true" : "false");
    });
  });

  // Remove one card from My list.
  $all(".list-remove").forEach(function (button) {
    button.addEventListener("click", function () {
      const id = button.dataset.id;
      const item = document.querySelector('.trade-card[data-id="' + id + '"]');
      fetch("/api/list/" + encodeURIComponent(id), { method: "DELETE" })
        .then(function (r) { return r.json().then(function (body) { return { ok: r.ok, body: body }; }); })
        .then(function (out) {
          if (!out.ok) { button.textContent = out.body.error || "Could not remove"; return; }
          if (item) item.remove();
          const count = $("#list-count");
          if (count) count.textContent = out.body.cards.length + (out.body.cards.length === 1 ? " card" : " cards");
          refreshListPaging();
          syncSelectAll($("#list-select-all"), ".card-select");
          if (!out.body.cards.length) location.reload();
        })
        .catch(function () { button.textContent = "Could not remove"; });
    });
  });

  // Seller fee popup.
  const feeModal = $("#fee-modal");
  function openFeeModal(payUrl) {
    if (!feeModal) return;
    const pay = $("#fee-pay");
    if (pay && payUrl && payUrl.indexOf("http") === 0) {
      pay.href = payUrl;
      pay.target = "_blank";
    } else if (pay && payUrl) {
      pay.href = payUrl;
      pay.target = "";
    }
    feeModal.hidden = false;
    const close = $("#fee-close");
    if (close) close.focus();
  }
  let reloadAfterFee = false;
  function closeFeeModal() {
    if (feeModal) feeModal.hidden = true;
    if (reloadAfterFee) { reloadAfterFee = false; location.reload(); }
  }
  $all(".pay-seller-btn").forEach(function (button) {
    button.addEventListener("click", function () { openFeeModal(); });
  });
  if (feeModal) {
    const close = $("#fee-close");
    const cancel = $("#fee-cancel");
    if (close) close.addEventListener("click", closeFeeModal);
    if (cancel) cancel.addEventListener("click", closeFeeModal);
    feeModal.addEventListener("click", function (ev) { if (ev.target === feeModal) closeFeeModal(); });
    document.addEventListener("keydown", function (ev) {
      if (ev.key === "Escape" && !feeModal.hidden) closeFeeModal();
    });
  }

  // Sell a card. Other accounts can list before the fee is paid; an unpaid store seat gets the pass popup.
  const SELL_CONFIRM = "By marking this card for sale, you confirm that you took the photo or have the right to share it, and you give this site permission to show its photo on the Trade page, card search and the card's own full details page, and to use it to promote this site and its Trade page. You keep whatever ownership and copyright you have in the photo. Continue?";
  const BULK_SELL_CONFIRM = "By marking the selected cards for sale, you confirm that you took their photos or have the right to share them, and you give this site permission to show their photos on the Trade page, card search and each card's own full details page, and to use them to promote this site and its Trade page. You keep whatever ownership and copyright you have in the photos. Continue?";
  const DELETE_PICTURE_CONFIRM = "Delete the saved picture of this card? The card and its grade stay in your list. If the card is for sale, it and its saved other side are taken off sale. This cannot be undone.";
  const BULK_DELETE_PICTURE_CONFIRM = "Delete the saved pictures of the selected cards? The cards and grades stay in your list. Any for-sale cards and their saved other sides are taken off sale. This cannot be undone.";
  $all(".sell-btn").forEach(function (button) {
    button.addEventListener("click", function () {
      const id = button.dataset.id;
      const want = button.dataset.forSale === "1";
      if (want && !confirm(SELL_CONFIRM)) return;
      const oldText = button.textContent;
      button.disabled = true;
      fetch("/api/sell/" + encodeURIComponent(id), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ for_sale: want }),
      })
        .then(function (r) { return r.json().then(function (body) { return { status: r.status, body: body }; }); })
        .then(function (out) {
          button.disabled = false;
          if (out.status === 401) { location.assign("/login"); return; }
          if (out.status !== 200) {
            button.textContent = oldText;
            if (out.status === 402 && out.body && out.body.seat_blocked) {
              openFeeModal(out.body.pay_url || "");
            }
            toast((out.body && out.body.error) || "The card could not be changed.");
            return;
          }
          const body = out.body || {};
          if (body.for_sale) {
            button.dataset.forSale = "0";
            button.textContent = "Remove from sale";
          } else {
            button.dataset.forSale = "1";
            button.textContent = "Sell this card";
          }
          if (body.fee_due) {
            openFeeModal(body.pay_url || "/paypal/seller");
            return;
          }
          location.reload();
        })
        .catch(function () {
          button.disabled = false;
          button.textContent = oldText;
          toast("The card could not be changed.");
        });
    });
  });

  // Seller marks a card sold after a direct PayPal payment.
  $all(".mark-sold-btn").forEach(function (button) {
    button.addEventListener("click", function () {
      const id = button.dataset.id;
      if (!confirm("Mark this card as sold? It will be taken off the Trade page and search.")) return;
      const oldText = button.textContent;
      button.disabled = true;
      fetch("/api/card/sold/" + encodeURIComponent(id), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: "{}",
      })
        .then(function (r) { return r.json().then(function (body) { return { status: r.status, body: body }; }); })
        .then(function (out) {
          if (out.status === 401) { location.assign("/login"); return; }
          if (out.status !== 200) {
            button.disabled = false;
            button.textContent = oldText;
            toast((out.body && out.body.error) || "The card could not be marked sold.");
            return;
          }
          location.reload();
        })
        .catch(function () {
          button.disabled = false;
          button.textContent = oldText;
          toast("The card could not be marked sold.");
        });
    });
  });

  function requestJson(url, options) {
    return fetch(url, options).then(function (r) {
      return r.json().then(function (body) { return { status: r.status, body: body }; });
    });
  }

  // Run one task at a time. A task gives back false to stop the run.
  function runInOrder(items, task) {
    let index = 0;
    function next() {
      if (index >= items.length) return Promise.resolve();
      const item = items[index];
      index += 1;
      return Promise.resolve(task(item)).then(function (keepGoing) {
        if (keepGoing === false) return undefined;
        return next();
      });
    }
    return next();
  }

  // Delete one saved picture, then reload. Used by the card and orphan buttons.
  function deleteOnePhoto(url, button) {
    const oldText = button.textContent;
    button.disabled = true;
    requestJson(url, { method: "DELETE" })
      .then(function (out) {
        if (out.status === 401) { location.assign("/login"); return; }
        if (out.status !== 200) {
          button.disabled = false;
          button.textContent = oldText;
          toast((out.body && out.body.error) || "The picture could not be deleted.");
          return;
        }
        location.reload();
      })
      .catch(function () {
        button.disabled = false;
        button.textContent = oldText;
        toast("The picture could not be deleted.");
      });
  }

  // Delete the saved picture of one own card. The card and its grade stay.
  $all(".photo-delete-btn").forEach(function (button) {
    button.addEventListener("click", function () {
      const id = button.dataset.id || "";
      if (!id || !confirm(DELETE_PICTURE_CONFIRM)) return;
      deleteOnePhoto("/api/card/photo/" + encodeURIComponent(id), button);
    });
  });

  function checkedBoxes(selector) {
    return $all(selector).filter(function (box) { return box.checked; });
  }
  function visibleBoxes(selector) {
    return $all(selector).filter(function (box) {
      return !(box.closest && box.closest("[hidden]"));
    });
  }
  function syncSelectAll(selectAll, boxSelector) {
    if (!selectAll) return;
    const boxes = visibleBoxes(boxSelector);
    const on = boxes.filter(function (box) { return box.checked; }).length;
    selectAll.checked = boxes.length > 0 && on === boxes.length;
    selectAll.indeterminate = on > 0 && on < boxes.length;
  }
  function wireSelectAll(selectAllSelector, boxSelector) {
    const selectAll = $(selectAllSelector);
    $all(boxSelector).forEach(function (box) {
      box.addEventListener("change", function () { syncSelectAll(selectAll, boxSelector); });
    });
    if (selectAll) {
      selectAll.addEventListener("change", function () {
        visibleBoxes(boxSelector).forEach(function (box) { box.checked = selectAll.checked; });
        syncSelectAll(selectAll, boxSelector);
      });
    }
  }
  wireSelectAll("#list-select-all", ".card-select");

  // Put selected cards for sale, or take them off sale, one after another.
  function bulkSell(want, button) {
    const boxes = checkedBoxes(".card-select");
    const status = $("#bulk-status");
    function say(text) { if (status) status.textContent = text || ""; }
    if (!boxes.length) {
      toast("Select at least one card first.");
      say("Select at least one card first.");
      return;
    }
    const ids = boxes.map(function (box) { return box.value; }).filter(Boolean);
    if (!ids.length) { toast("Select at least one card first."); return; }
    if (want && !confirm(ids.length === 1 ? SELL_CONFIRM : BULK_SELL_CONFIRM)) return;
    const oldText = button.textContent;
    button.disabled = true;
    say("Updating...");
    let done = 0;
    let failed = 0;
    let feeDue = false;
    let feeUrl = "";
    let blocked = false;
    let lastError = "";
    runInOrder(ids, function (id) {
      return requestJson("/api/sell/" + encodeURIComponent(id), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ for_sale: want }),
      }).then(function (out) {
        if (out.status === 401) { location.assign("/login"); return false; }
        if (out.status === 402 && out.body && out.body.seat_blocked) {
          blocked = true;
          feeUrl = out.body.pay_url || "";
          return false;
        }
        if (out.status !== 200) {
          failed += 1;
          lastError = (out.body && out.body.error) || lastError;
        } else {
          done += 1;
          if (out.body && out.body.fee_due) {
            feeDue = true;
            feeUrl = out.body.pay_url || "/paypal/seller";
          }
        }
        return true;
      });
    }).then(function () {
      button.disabled = false;
      button.textContent = oldText;
      if (blocked) { say(""); openFeeModal(feeUrl); return; }
      if (!done) {
        say("");
        toast(lastError || "The cards could not be changed.");
        return;
      }
      let message = done + (done === 1 ? " card updated." : " cards updated.");
      if (failed) message += " " + failed + " could not be changed.";
      say(message);
      if (failed) {
        // Keep the message on the page instead of hiding it behind a reload.
        toast(lastError ? message + " " + lastError : message);
        if (feeDue) openFeeModal(feeUrl);
        return;
      }
      if (feeDue) {
        if (feeModal) { reloadAfterFee = true; openFeeModal(feeUrl); return; }
        location.reload();
        return;
      }
      location.reload();
    }).catch(function () {
      button.disabled = false;
      button.textContent = oldText;
      say("");
      toast("The cards could not be changed.");
    });
  }
  const bulkSellBtn = $("#bulk-sell-btn");
  const bulkUnsellBtn = $("#bulk-unsell-btn");
  if (bulkSellBtn) bulkSellBtn.addEventListener("click", function () { bulkSell(true, bulkSellBtn); });
  if (bulkUnsellBtn) bulkUnsellBtn.addEventListener("click", function () { bulkSell(false, bulkUnsellBtn); });

  // Delete the saved pictures of the selected cards. Cards and grades stay.
  const bulkPhotoBtn = $("#bulk-photo-delete-btn");
  if (bulkPhotoBtn) {
    bulkPhotoBtn.addEventListener("click", function () {
      const boxes = checkedBoxes(".card-select");
      const status = $("#bulk-status");
      function say(text) { if (status) status.textContent = text || ""; }
      if (!boxes.length) {
        toast("Select at least one card first.");
        say("Select at least one card first.");
        return;
      }
      const ids = [];
      boxes.filter(function (box) { return box.dataset.hasPhoto === "1"; }).forEach(function (box) {
        const sideIds = (box.dataset.photoIds || "").split(",").filter(Boolean);
        if (sideIds.length) ids.push.apply(ids, sideIds);
        else if (box.value) ids.push(box.value);
      });
      if (!ids.length) {
        toast("None of the selected cards has a saved picture.");
        say("None of the selected cards has a saved picture.");
        return;
      }
      if (!confirm(BULK_DELETE_PICTURE_CONFIRM)) return;
      const oldText = bulkPhotoBtn.textContent;
      bulkPhotoBtn.disabled = true;
      say("Deleting...");
      let done = 0;
      let failed = 0;
      let lastError = "";
      runInOrder(ids, function (id) {
        return requestJson("/api/card/photo/" + encodeURIComponent(id), { method: "DELETE" })
          .then(function (out) {
            if (out.status === 401) { location.assign("/login"); return false; }
            if (out.status !== 200) {
              failed += 1;
              lastError = (out.body && out.body.error) || lastError;
            } else {
              done += 1;
            }
            return true;
          });
      }).then(function () {
        bulkPhotoBtn.disabled = false;
        bulkPhotoBtn.textContent = oldText;
        if (!done) {
          say("");
          toast(lastError || "The pictures could not be deleted.");
          return;
        }
        if (failed) {
          const message = done + " deleted. " + failed + " could not be deleted.";
          say(message);
          toast(lastError ? message + " " + lastError : message);
          return;
        }
        location.reload();
      }).catch(function () {
        bulkPhotoBtn.disabled = false;
        bulkPhotoBtn.textContent = oldText;
        say("");
        toast("The pictures could not be deleted.");
      });
    });
  }

  // Contact info form on the Trade page.
  const contactForm = $("#contact-form");
  if (contactForm) {
    contactForm.addEventListener("submit", function (ev) {
      ev.preventDefault();
      const box = $("#contact-text");
      const status = $("#contact-status");
      if (status) status.textContent = "Saving...";
      fetch("/api/profile/contact", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ contact: box ? box.value : "" }),
      })
        .then(function (r) { return r.json().then(function (body) { return { status: r.status, body: body }; }); })
        .then(function (out) {
          if (out.status === 401) { location.assign("/login"); return; }
          if (out.status !== 200) {
            if (status) status.textContent = (out.body && out.body.error) || "Could not save.";
            return;
          }
          if (box) box.value = out.body.contact || "";
          if (status) status.textContent = "Saved.";
        })
        .catch(function () { if (status) status.textContent = "Could not save."; });
    });
  }

  // Save the PayPal email that receives money for this user's card sales.
  const paypalForm = $("#paypal-form");
  if (paypalForm) {
    paypalForm.addEventListener("submit", function (ev) {
      ev.preventDefault();
      const input = $("#paypal-email");
      const status = $("#paypal-status");
      if (status) status.textContent = "Saving...";
      fetch("/api/profile/paypal", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ paypal_email: input ? input.value : "" }),
      })
        .then(function (r) { return r.json().then(function (body) { return { status: r.status, body: body }; }); })
        .then(function (out) {
          if (out.status === 401) { location.assign("/login"); return; }
          if (out.status !== 200) {
            if (status) status.textContent = (out.body && out.body.error) || "Could not save.";
            return;
          }
          if (input) input.value = out.body.paypal_email || "";
          if (status) status.textContent = "Saved.";
        })
        .catch(function () { if (status) status.textContent = "Could not save."; });
    });
  }

  // Fill the card name from the card number: first read the saved photo
  // border on the server, then ask the server for the Sports Card Pro name.
  function setCardFormStatus(form, text) {
    const status = form.querySelector(".card-details-status");
    if (status) status.textContent = text || "";
  }

  function setCardFormValue(form, key, value) {
    if (value === undefined || value === null || String(value).trim() === "") return;
    const input = form.querySelector('[name="' + key + '"]');
    if (!input) return;
    if ((key === "year" || key === "maker" || key === "set")
        && String(input.value || "").trim()) return;
    input.value = value;
  }

  function jsonResponse(res) {
    return res.json().catch(function () { return {}; }).then(function (body) {
      return { status: res.status, body: body || {} };
    });
  }

  function checkCardBorder(form) {
    const id = form.dataset.id || "";
    if (!id) return Promise.resolve(null);
    if (form.dataset.borderChecked === "1") {
      return Promise.resolve({ ok: true, known: !!form.dataset.sport,
                               sport: form.dataset.sport || "" });
    }
    setCardFormStatus(form, "Checking the card border...");
    return fetch("/api/card/border/" + encodeURIComponent(id), {
      method: "POST",
      credentials: "same-origin",
    })
      .then(jsonResponse)
      .then(function (out) {
        if (out.status === 401) { location.assign("/login"); return null; }
        if (out.status !== 200) {
          return { ok: false, error: out.body.error || "The border check failed." };
        }
        const data = out.body;
        form.dataset.borderChecked = "1";
        if (data.known) {
          form.dataset.sport = data.sport || "";
          setCardFormValue(form, "year", data.year);
          setCardFormValue(form, "maker", data.maker);
        }
        return data;
      })
      .catch(function () { return { ok: false, error: "The border check failed." }; });
  }

  function fillCardName(form) {
    const numberEl = form.querySelector('[name="number"]');
    const number = numberEl ? String(numberEl.value || "").trim() : "";
    if (!number) return;
    const nameEl = form.querySelector('[name="name"]');
    const yearEl = form.querySelector('[name="year"]');
    const makerEl = form.querySelector('[name="maker"]');
    const setEl = form.querySelector('[name="set"]');
    const nameNow = nameEl ? String(nameEl.value || "").trim() : "";
    const yearNow = yearEl ? String(yearEl.value || "").trim() : "";
    const makerNow = makerEl ? String(makerEl.value || "").trim() : "";
    const needBorder = form.dataset.borderChecked !== "1" || !yearNow || !makerNow;
    const borderStep = needBorder ? checkCardBorder(form) : Promise.resolve(null);
    borderStep.then(function (border) {
      const year = yearEl ? String(yearEl.value || "").trim() : "";
      const maker = makerEl ? String(makerEl.value || "").trim() : "";
      const name = nameEl ? String(nameEl.value || "").trim() : "";
      if ((!year || !maker) && !name) {
        setCardFormStatus(form, (border && border.error)
          || "The border was not recognized. Enter the card name, year and maker, then press Check card.");
        return;
      }
      setCardFormStatus(form, "Looking up the card name...");
      const payload = {
        sport: form.dataset.sport || "",
        year: year,
        maker: maker,
        set: setEl ? String(setEl.value || "").trim() : "",
        number: number,
        name: name,
      };
      return fetch("/api/card/number", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "same-origin",
        body: JSON.stringify(payload),
      })
        .then(jsonResponse)
        .then(function (out) {
          if (out.status === 401) { location.assign("/login"); return; }
          if (out.status !== 200) {
            setCardFormStatus(form, (out.body.error || "No card name was found.")
              + " Fill in all the card details, then press Check card.");
            return;
          }
          const card = out.body.card || {};
          setCardFormValue(form, "name", card.name);
          setCardFormValue(form, "year", card.year);
          setCardFormValue(form, "maker", card.maker);
          setCardFormValue(form, "set", card.set);
          if (numberEl && card.number) numberEl.value = card.number;
          if (card.sport) form.dataset.sport = card.sport;
          setCardFormStatus(form, card.name
            ? "Card name filled from Sports Card Pro."
            : "No card name was found.");
        })
        .catch(function () { setCardFormStatus(form, "The card name lookup failed."); });
    }).catch(function () { setCardFormStatus(form, "The border check failed."); });
  }

  $all(".card-details-form").forEach(function (form) {
    const numberInput = form.querySelector('[name="number"]');
    if (numberInput) {
      numberInput.addEventListener("change", function () {
        if (String(numberInput.value || "").trim()) fillCardName(form);
      });
    }
    const fillButton = form.querySelector(".card-fill-name");
    if (fillButton) {
      fillButton.addEventListener("click", function (ev) {
        ev.preventDefault();
        fillCardName(form);
      });
    }
  });

  function cardDetailsBody(form) {
    const price = form.querySelector('[name="price"]');
    const company = form.querySelector('[name="slab_company"]');
    const cert = form.querySelector('[name="cert_number"]');
    const body = {
      price: price ? price.value : "",
      slab_company: company ? company.value : "",
      cert_number: cert ? cert.value : "",
    };
    ["name", "year", "maker", "set", "number"].forEach(function (key) {
      const input = form.querySelector('[name="' + key + '"]');
      if (input) body[key] = input.value;
    });
    return body;
  }

  function renderCardCheck(target, check) {
    if (!target) return;
    target.hidden = false;
    target.innerHTML = "";
    check = check || {};
    function line(text) {
      if (!text) return;
      const p = document.createElement("p");
      p.textContent = text;
      target.appendChild(p);
    }
    if (!check.matched) {
      line(check.note || "No value or Sports Card Pro card was found. Check the name, year, set and card number.");
      const missedInfo = (check.info && check.info.mismatches) || [];
      const missedLook = (check.look && check.look.mismatches) || [];
      missedInfo.concat(missedLook).forEach(line);
      return;
    }
    const sourceName = check.price_source || "Sports Card Pro";
    const sourceSite = (check.source_site && check.source_site !== sourceName)
      ? " (" + check.source_site + ")" : "";
    line(sourceName + " value" + sourceSite + ": " + (check.price_text
      ? check.price_text + (check.grade_label ? " (" + check.grade_label + ")" : "")
      : "no price for this grade"));
    if (check.product) {
      line("Sports Card Pro card: " + check.product + (check.set_name ? " — " + check.set_name : ""));
    } else if (check.scp_error) {
      line("Sports Card Pro: " + check.scp_error);
    }
    if (check.note) line(check.note);
    const info = check.info || {};
    if (info.checked) {
      line(info.ok ? "Details: match." : "Details differ: " + (info.mismatches || []).join("; "));
    } else if (info.note) {
      line("Details: " + info.note);
    }
    const look = check.look || {};
    if (look.checked) {
      line(look.ok ? "Picture: looks like the Sports Card Pro picture."
        : "Picture: " + ((look.mismatches || []).join("; ") || "does not match."));
    } else if (look.note) {
      line("Picture: " + look.note);
    }
    const url = safeUrl(check.url);
    if (url) {
      const p = document.createElement("p");
      const a = document.createElement("a");
      a.href = url;
      a.target = "_blank";
      a.rel = "noopener";
      a.textContent = "Open price source" + sourceSite;
      p.appendChild(a);
      target.appendChild(p);
    }
    const scpUrl = safeUrl(check.scp_url);
    if (scpUrl && scpUrl !== url) {
      const p = document.createElement("p");
      const a = document.createElement("a");
      a.href = scpUrl;
      a.target = "_blank";
      a.rel = "noopener";
      a.textContent = "Open on Sports Card Pro";
      p.appendChild(a);
      target.appendChild(p);
    }
  }

  // Save the price and slab details of one own card.
  $all(".card-details-form").forEach(function (form) {
    form.addEventListener("submit", function (ev) {
      ev.preventDefault();
      const id = form.dataset.id || "";
      const body = cardDetailsBody(form);
      const status = form.querySelector(".card-details-status");
      if (status) status.textContent = "Saving...";
      fetch("/api/card/details/" + encodeURIComponent(id), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      })
        .then(function (r) { return r.json().then(function (body) { return { status: r.status, body: body }; }); })
        .then(function (out) {
          if (out.status === 401) { location.assign("/login"); return; }
          if (out.status !== 200) {
            if (status) status.textContent = (out.body && out.body.error) || "Could not save.";
            return;
          }
          if (status) status.textContent = "Saved.";
          setTimeout(function () { location.reload(); }, 350);
        })
        .catch(function () { if (status) status.textContent = "Could not save."; });
    });
  });

  // Save the card details, then check value (Groq), description and picture (Sports Card Pro).
  $all(".card-check-card").forEach(function (button) {
    button.addEventListener("click", function (ev) {
      ev.preventDefault();
      const form = button.closest(".card-details-form");
      if (!form) return;
      const result = form.querySelector(".card-check-result");
      if (result) { result.hidden = true; result.innerHTML = ""; }
      const body = cardDetailsBody(form);
      body.check = true;
      setCardFormStatus(form, "Checking the card value, details and picture...");
      fetch("/api/card/details/" + encodeURIComponent(form.dataset.id || ""), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      })
        .then(jsonResponse)
        .then(function (out) {
          if (out.status === 401) { location.assign("/login"); return; }
          if (out.status !== 200) {
            setCardFormStatus(form, (out.body && out.body.error) || "Could not check the card.");
            return;
          }
          const card = (out.body && out.body.card) || {};
          if (card.id) form.dataset.id = card.id;
          if (card.name) setCardFormValue(form, "name", card.name);
          setCardFormStatus(form, "Saved and checked.");
          renderCardCheck(result, out.body && out.body.check);
        })
        .catch(function () { setCardFormStatus(form, "The card check failed."); });
    });
  });

  // Ask Groq to read the saved card picture: player or character, year,
  // maker, sport and card number. Fill empty fields and report differences.
  function pictureWords(text) {
    return String(text || "").toLowerCase().match(/[a-z0-9]+/g) || [];
  }

  function pictureWordsMatch(first, second) {
    const a = pictureWords(first).join(" ");
    const b = pictureWords(second).join(" ");
    if (!a || !b) return false;
    if (a === b) return true;
    return (" " + a + " ").indexOf(" " + b + " ") !== -1
      || (" " + b + " ").indexOf(" " + a + " ") !== -1;
  }

  function pictureYearMatch(first, second) {
    const a = String(first || "").match(/\d{4}/g) || [];
    const b = String(second || "").match(/\d{4}/g) || [];
    if (!a.length || !b.length) return pictureWordsMatch(first, second);
    return a.some(function (year) { return b.indexOf(year) !== -1; });
  }

  function pictureNumberMatch(first, second) {
    function clean(text) {
      return String(text || "").split("/")[0].toUpperCase()
        .replace(/[^A-Z0-9]/g, "").replace(/^0+(?=\d)/, "");
    }
    const a = clean(first);
    const b = clean(second);
    return !!a && a === b;
  }

  $all(".card-picture-check").forEach(function (button) {
    button.addEventListener("click", function (ev) {
      ev.preventDefault();
      const form = button.closest(".card-details-form");
      if (!form) return;
      const result = form.querySelector(".card-check-result");
      if (result) { result.hidden = true; result.innerHTML = ""; }
      setCardFormStatus(form, "Groq is looking at the card picture...");
      fetch("/api/card/picture-check/" + encodeURIComponent(form.dataset.id || ""), {
        method: "POST",
        credentials: "same-origin",
      })
        .then(jsonResponse)
        .then(function (out) {
          if (out.status === 401) { location.assign("/login"); return; }
          if (out.status !== 200) {
            const message = (out.body && out.body.error) || "The picture check failed.";
            setCardFormStatus(form, message);
            if (result) { result.hidden = false; result.textContent = message; }
            return;
          }
          const data = out.body || {};
          const lines = [];
          let differs = false;
          const kind = String(data.kind || "").toLowerCase();
          const labels = {
            name: kind === "character" ? "Character name"
              : (kind === "player" ? "Player name" : "Name"),
            year: "Year", maker: "Maker", set: "Set", number: "Card number",
          };
          const matchers = {
            name: pictureWordsMatch,
            year: pictureYearMatch,
            maker: pictureWordsMatch,
            set: pictureWordsMatch,
            number: pictureNumberMatch,
          };
          ["name", "year", "maker", "set", "number"].forEach(function (key) {
            const found = String(data[key] || "").trim();
            if (!found) return;
            const input = form.querySelector('[name="' + key + '"]');
            const now = input ? String(input.value || "").trim() : "";
            const more = key === "name" && data.confidence
              ? " (" + data.confidence + " confidence)" : "";
            if (!now && input) {
              input.value = found;
              lines.push(labels[key] + " filled from the picture: " + found + more
                + ". Press Save details to keep it.");
            } else if (now && matchers[key](now, found)) {
              lines.push(labels[key] + ": " + found + more + " (matches).");
            } else if (now) {
              differs = true;
              lines.push(labels[key] + ": the picture says " + found + more
                + ", the card says " + now + ".");
            }
          });
          const sport = String(data.sport || "").trim();
          if (sport) {
            const known = String(form.dataset.sport || "").trim();
            if (!known) {
              form.dataset.sport = sport;
              lines.push("Sport filled from the picture: " + sport + ".");
            } else if (pictureWordsMatch(known, sport)) {
              lines.push("Sport: " + sport + " (matches).");
            } else {
              differs = true;
              lines.push("Sport: the picture says " + sport
                + ", the card border says " + known + ".");
            }
          }
          const designation = String(data.designation || "").trim();
          if (designation) {
            const savedDesignation = String(((data.saved || {}).designation) || "").trim();
            if (!savedDesignation) {
              lines.push("Label: the picture shows " + designation
                + ". The card has no label mark saved.");
            } else if (pictureWordsMatch(savedDesignation, designation)) {
              lines.push("Label: " + designation + " (matches).");
            } else {
              differs = true;
              lines.push("Label: the picture shows " + designation
                + ", the card says " + savedDesignation + ".");
            }
          }
          if (data.note) lines.push(data.note);
          setCardFormStatus(form, differs
            ? "The picture details differ from the card details."
            : "Picture checked.");
          if (result) {
            result.hidden = false;
            result.innerHTML = "";
            lines.forEach(function (text) {
              const p = document.createElement("p");
              p.textContent = text;
              result.appendChild(p);
            });
          }
        })
        .catch(function () { setCardFormStatus(form, "The picture check failed."); });
    });
  });

  // Slab cert lookup: PSA only.
  function esc(value) {
    return String(value == null ? "" : value).replace(/[&<>"']/g, function (ch) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch];
    });
  }

  function safeUrl(url) {
    const text = String(url || "").trim();
    return /^https?:\/\//i.test(text) ? text : "";
  }

  function renderSlabResult(target, data) {
    if (!target) return;
    target.hidden = false;
    data = data || {};
    if (!data.ok) {
      target.innerHTML = '<p class="slab-message error">' + esc(data.error || "The slab lookup failed.") + '</p>';
      return;
    }
    let html = '<div class="slab-card-result">';
    const image = safeUrl(data.image_url);
    if (image) html += '<img class="slab-thumb" src="' + esc(image) + '" alt="Slab photo" loading="lazy">';
    html += '<div class="slab-fields">';
    html += '<p class="slab-head"><b>' + esc(data.grader || "") + ' #' + esc(data.cert || "") + '</b> ' +
      '<span class="pill green">Grade ' + esc(data.grade || "—") + '</span>' +
      (data.auto_grade ? ' <span class="pill">Auto ' + esc(data.auto_grade) + '</span>' : "") + '</p>';
    const rows = [
      ["Name", data.name], ["Year", data.year], ["Maker", data.maker], ["Set", data.set],
      ["Number", data.number], ["Category", data.category], ["Label", data.label_type],
      ["Population", data.population], ["Population higher", data.population_higher],
    ];
    rows.forEach(function (row) {
      if (row[1] !== null && row[1] !== undefined && row[1] !== "") {
        html += '<p><span class="tiny">' + esc(row[0]) + '</span> <b>' + esc(row[1]) + '</b></p>';
      }
    });
    if (Array.isArray(data.notes) && data.notes.length) {
      html += '<ul class="slab-notes">' + data.notes.map(function (note) {
        return '<li>' + esc(note) + '</li>';
      }).join("") + '</ul>';
    }
    if (data.source) html += '<p class="tiny">Source: ' + esc(data.source) + '</p>';
    const lookup = safeUrl(data.lookup_url);
    if (lookup) html += '<p class="tiny"><a href="' + esc(lookup) + '" target="_blank" rel="noopener">Open the grader\'s official lookup page</a></p>';
    html += '</div></div>';
    target.innerHTML = html;
  }

  $all(".slab-lookup-form").forEach(function (form) {
    form.addEventListener("submit", function (ev) {
      ev.preventDefault();
      const graderEl = form.querySelector('[name="grader"]');
      const certEl = form.querySelector('[name="cert"]');
      const grader = String((graderEl && graderEl.value) || form.dataset.grader || "").trim().toUpperCase();
      const cert = String((certEl && certEl.value) || form.dataset.cert || "").trim();
      const target = form.querySelector(".slab-result") || $("#slab-result");
      if (!target) return;
      if (!cert) {
        target.hidden = false;
        target.innerHTML = '<p class="slab-message error">Enter a cert number.</p>';
        return;
      }
      target.hidden = false;
      target.innerHTML = '<p class="slab-message">Looking up ' + esc(grader) + ' #' + esc(cert) + '...</p>';
      fetch("/api/slab-lookup?grader=" + encodeURIComponent(grader) + "&cert=" + encodeURIComponent(cert))
        .then(function (r) { return r.json().then(function (body) { return { status: r.status, body: body }; }); })
        .then(function (out) { renderSlabResult(target, out.body); })
        .catch(function () {
          target.innerHTML = '<p class="slab-message error">Could not look up that slab. Try again.</p>';
        });
    });
  });

  // Show More pictures: press a card picture and it opens full page. The arrows
  // turn the card over, front, back, front, back.
  (function setupPhotoViewer() {
    const viewer = document.createElement("div");
    viewer.className = "photo-viewer";
    viewer.id = "photo-viewer";
    viewer.hidden = true;
    viewer.setAttribute("role", "dialog");
    viewer.setAttribute("aria-modal", "true");
    viewer.setAttribute("aria-label", "Card pictures full page");
    viewer.innerHTML = '<button class="pv-close" type="button" aria-label="Close full page pictures">\u00d7</button>' +
      '<button class="pv-nav pv-prev" type="button" aria-label="Previous picture">\u2039</button>' +
      '<figure class="pv-figure"><img id="photo-viewer-img" src="" alt=""><figcaption class="pv-caption" id="photo-viewer-caption"></figcaption></figure>' +
      '<button class="pv-nav pv-next" type="button" aria-label="Next picture">\u203a</button>';
    document.body.appendChild(viewer);
    const img = viewer.querySelector("#photo-viewer-img");
    const caption = viewer.querySelector("#photo-viewer-caption");
    let items = [];
    let index = 0;
    let lastFocus = null;
    const prevBtn = viewer.querySelector(".pv-prev");
    const nextBtn = viewer.querySelector(".pv-next");
    const closeBtn = viewer.querySelector(".pv-close");

    function show(next) {
      if (!items.length) return;
      index = (next + items.length) % items.length;
      const item = items[index];
      img.style.clipPath = "";
      img.style.webkitClipPath = "";
      img.style.objectViewBox = "";
      img.style.aspectRatio = "";
      img.style.removeProperty("--card-crop-aspect");
      img.classList.remove("card-photo-crop");
      if (item.quad) img.setAttribute("data-crop-quad", item.quad);
      else img.removeAttribute("data-crop-quad");
      img.onload = function () { clipCardPhoto(img); };
      img.src = item.url;
      if (img.complete && img.naturalWidth) clipCardPhoto(img);
      img.alt = item.side + " side picture";
      caption.textContent = item.side.charAt(0).toUpperCase() + item.side.slice(1) + " side" +
        (items.length > 1 ? " \u00b7 " + (index + 1) + " of " + items.length : "");
      const single = items.length < 2;
      prevBtn.hidden = single;
      nextBtn.hidden = single;
    }
    function open(button) {
      const group = button.closest(".breakdown-pics") || document;
      const buttons = $all(".breakdown-pic[data-card-photo]").filter(function (el) {
        return group === document || group.contains(el);
      });
      const list = buttons.map(function (el) {
        return { url: el.dataset.cardPhoto || "", side: el.dataset.side || "front",
                 quad: el.dataset.cropQuad || "", el: el };
      }).filter(function (row) { return row.url; });
      if (!list.length) return;
      items = list;
      const start = Math.max(0, list.findIndex(function (row) { return row.el === button; }));
      lastFocus = document.activeElement;
      show(start);
      viewer.hidden = false;
      document.body.classList.add("photo-viewer-open");
      closeBtn.focus();
    }
    function close() {
      viewer.hidden = true;
      document.body.classList.remove("photo-viewer-open");
      img.removeAttribute("src");
      if (lastFocus && typeof lastFocus.focus === "function") lastFocus.focus();
      lastFocus = null;
    }
    document.addEventListener("click", function (ev) {
      const button = ev.target && ev.target.closest ? ev.target.closest(".breakdown-pic[data-card-photo]") : null;
      if (!button) return;
      ev.preventDefault();
      open(button);
    });
    viewer.addEventListener("click", function (ev) {
      if (ev.target === viewer) close();
    });
    closeBtn.addEventListener("click", close);
    prevBtn.addEventListener("click", function (ev) {
      ev.stopPropagation();
      show(index - 1);
    });
    nextBtn.addEventListener("click", function (ev) {
      ev.stopPropagation();
      show(index + 1);
    });
    document.addEventListener("keydown", function (ev) {
      if (viewer.hidden) return;
      if (ev.key === "Escape") close();
      else if (ev.key === "ArrowLeft") show(index - 1);
      else if (ev.key === "ArrowRight") show(index + 1);
      else if (ev.key === "Tab") {
        const stops = [closeBtn, prevBtn, nextBtn].filter(function (el) { return !el.hidden; });
        if (!stops.length) return;
        const first = stops[0];
        const last = stops[stops.length - 1];
        if (ev.shiftKey && document.activeElement === first) {
          ev.preventDefault();
          last.focus();
        } else if (!ev.shiftKey && document.activeElement === last) {
          ev.preventDefault();
          first.focus();
        }
      }
    });
  })();

  // Card detail page: photo zoom, drag to move the photo, and flaw outline toggle.
  const photoFrame = $("#detail-photo-frame");
  if (photoFrame) {
    const photoImg = $("#detail-photo-img");

    function updatePanState() {
      const canPan = photoFrame.scrollWidth > photoFrame.clientWidth + 1 ||
        photoFrame.scrollHeight > photoFrame.clientHeight + 1;
      photoFrame.classList.toggle("can-pan", canPan);
    }

    function setZoom(level) {
      const oldWidth = photoFrame.scrollWidth || 1;
      const oldHeight = photoFrame.scrollHeight || 1;
      const centerX = (photoFrame.scrollLeft + photoFrame.clientWidth / 2) / oldWidth;
      const centerY = (photoFrame.scrollTop + photoFrame.clientHeight / 2) / oldHeight;
      photoFrame.classList.remove("zoom-1", "zoom-2", "zoom-3");
      photoFrame.classList.add("zoom-" + level);
      updatePanState();
      const newWidth = photoFrame.scrollWidth || 1;
      const newHeight = photoFrame.scrollHeight || 1;
      photoFrame.scrollLeft = Math.max(0, Math.round(centerX * newWidth - photoFrame.clientWidth / 2));
      photoFrame.scrollTop = Math.max(0, Math.round(centerY * newHeight - photoFrame.clientHeight / 2));
    }

    $all("[data-detail-zoom]").forEach(function (button) {
      button.addEventListener("click", function () {
        setZoom(button.dataset.detailZoom || "1");
        $all("[data-detail-zoom]").forEach(function (other) {
          other.classList.toggle("active", other === button);
        });
      });
    });

    // Drag the photo to move around inside the frame. The frame keeps the
    // photo's scroll position, so the image and flaw outlines move together.
    let drag = null;
    function endDrag(ev) {
      if (!drag) return;
      if (ev && ev.pointerId !== undefined && ev.pointerId !== drag.id) return;
      if (photoFrame.hasPointerCapture && photoFrame.hasPointerCapture(drag.id)) {
        try { photoFrame.releasePointerCapture(drag.id); } catch (err) { /* already released */ }
      }
      drag = null;
      photoFrame.classList.remove("dragging");
    }
    photoFrame.addEventListener("dragstart", function (ev) { ev.preventDefault(); });
    photoFrame.addEventListener("pointerdown", function (ev) {
      if (ev.target === photoFrame) return;
      if (ev.pointerType === "mouse" && ev.button !== 0) return;
      if (drag || !photoFrame.classList.contains("can-pan")) return;
      drag = {
        id: ev.pointerId,
        x: ev.clientX,
        y: ev.clientY,
        left: photoFrame.scrollLeft,
        top: photoFrame.scrollTop,
      };
      photoFrame.classList.add("dragging");
      if (photoFrame.setPointerCapture) {
        try { photoFrame.setPointerCapture(ev.pointerId); } catch (err) { /* not captured */ }
      }
      ev.preventDefault();
    });
    photoFrame.addEventListener("lostpointercapture", endDrag);
    // Listen on the window so the drag also ends if the pointer leaves the frame
    // or the browser refuses pointer capture.
    window.addEventListener("pointermove", function (ev) {
      if (!drag || ev.pointerId !== drag.id) return;
      photoFrame.scrollLeft = drag.left - (ev.clientX - drag.x);
      photoFrame.scrollTop = drag.top - (ev.clientY - drag.y);
      ev.preventDefault();
    });
    window.addEventListener("pointerup", endDrag);
    window.addEventListener("pointercancel", endDrag);
    window.addEventListener("blur", endDrag);

    if (photoImg) {
      photoImg.addEventListener("dragstart", function (ev) { ev.preventDefault(); });
      if (photoImg.complete) updatePanState();
      else photoImg.addEventListener("load", updatePanState);
    }
    window.addEventListener("resize", updatePanState);
    updatePanState();

    // Phones: tap the picture to open it full screen, then pinch to zoom up to
    // 20x (or tap 2x / 3x) and drag the photo to move around.
    const viewer = $("#detail-fs");
    const viewerFrame = $("#detail-fs-frame");
    const viewerStage = viewerFrame ? viewerFrame.querySelector(".detail-fs-stage") : null;
    const viewerImg = $("#detail-fs-img");
    const viewerClose = $("#detail-fs-close");
    const viewerLevel = $("#detail-fs-level");
    const mobilePhoto = window.matchMedia("(max-width: 1024px), (hover: none) and (pointer: coarse)");
    const VIEWER_MAX_ZOOM = 20;
    let viewerZoom = 1;

    function viewerPanState() {
      if (!viewerFrame) return;
      const canPan = viewerFrame.scrollWidth > viewerFrame.clientWidth + 1 ||
        viewerFrame.scrollHeight > viewerFrame.clientHeight + 1;
      viewerFrame.classList.toggle("can-pan", canPan);
    }

    function viewerZoomText(z) {
      if (z <= 1.001) return "Fit";
      return (z >= 10 ? String(Math.round(z)) : String(Math.round(z * 10) / 10)) + "×";
    }

    // Set the zoom and keep a photo point under (clientX, clientY). The point
    // is given as a share of the photo (fracX, fracY); without one, the point
    // under the pinched screen point, or under the middle of the frame, is kept.
    function viewerApplyZoom(z, clientX, clientY, fracX, fracY) {
      if (!viewerFrame || !viewerStage || !viewerImg) return;
      z = Math.round(Math.min(VIEWER_MAX_ZOOM, Math.max(1, z)) * 100) / 100;
      const fr = viewerFrame.getBoundingClientRect();
      const ax = clientX == null ? fr.left + fr.width / 2 : clientX;
      const ay = clientY == null ? fr.top + fr.height / 2 : clientY;
      if (fracX == null || fracY == null) {
        const before = viewerImg.getBoundingClientRect();
        fracX = before.width > 0 ? Math.min(1, Math.max(0, (ax - before.left) / before.width)) : 0.5;
        fracY = before.height > 0 ? Math.min(1, Math.max(0, (ay - before.top) / before.height)) : 0.5;
      }
      viewerZoom = z;
      viewerStage.style.width = (z * 100) + "%";
      viewerPanState();
      const after = viewerImg.getBoundingClientRect();
      viewerFrame.scrollLeft += (after.left + fracX * after.width) - ax;
      viewerFrame.scrollTop += (after.top + fracY * after.height) - ay;
      if (viewerLevel) viewerLevel.textContent = viewerZoomText(z);
      $all("[data-detail-fs-zoom]").forEach(function (other) {
        other.classList.toggle("active", Math.abs(z - Number(other.dataset.detailFsZoom || "1")) < 0.05);
      });
    }

    let viewerDrag = null;
    function endViewerDrag(ev) {
      if (!viewerDrag) return;
      if (ev && ev.pointerId !== undefined && ev.pointerId !== viewerDrag.id) return;
      if (viewerFrame && viewerFrame.hasPointerCapture && viewerFrame.hasPointerCapture(viewerDrag.id)) {
        try { viewerFrame.releasePointerCapture(viewerDrag.id); } catch (err) { /* already released */ }
      }
      viewerDrag = null;
      if (viewerFrame) viewerFrame.classList.remove("dragging");
    }

    function openViewer() {
      if (!viewer || !viewerImg || !photoImg) return;
      const source = photoImg.currentSrc || photoImg.src || "";
      if (!source) return;
      viewerImg.src = source;
      viewerImg.alt = "Saved photo of " + (photoImg.alt || "the card") + " in full screen";
      viewer.hidden = false;
      document.body.classList.add("detail-fs-open");
      viewerApplyZoom(1);
      if (viewerClose) viewerClose.focus();
    }

    function closeViewer() {
      if (!viewer || viewer.hidden) return;
      viewer.hidden = true;
      document.body.classList.remove("detail-fs-open");
      endViewerDrag();
    }

    $all("[data-detail-fs-zoom]").forEach(function (button) {
      button.addEventListener("click", function () {
        viewerApplyZoom(Number(button.dataset.detailFsZoom || "1"));
      });
    });
    if (viewerClose) viewerClose.addEventListener("click", closeViewer);
    document.addEventListener("keydown", function (ev) {
      if (ev.key === "Escape") closeViewer();
    });

    const viewerPoints = new Map();
    let viewerPinch = null;

    function viewerPointList() {
      return Array.from(viewerPoints.values());
    }

    function endViewerPinch() {
      if (!viewerPinch) return;
      viewerPinch = null;
      if (viewerFrame) viewerFrame.classList.remove("pinching");
    }

    function viewerDropPointer(ev) {
      if (!ev || ev.pointerId === undefined) return;
      viewerPoints.delete(ev.pointerId);
      if (viewerPoints.size < 2) endViewerPinch();
      endViewerDrag(ev);
    }

    if (viewerFrame) {
      viewerFrame.addEventListener("dragstart", function (ev) { ev.preventDefault(); });
      viewerFrame.addEventListener("pointerdown", function (ev) {
        if (ev.pointerType === "mouse" && ev.button !== 0) return;
        viewerPoints.set(ev.pointerId, { x: ev.clientX, y: ev.clientY });
        if (viewerPoints.size === 2) {
          // Two fingers: the drag stops and the pinch starts between them.
          endViewerDrag();
          const pts = viewerPointList();
          const midX = (pts[0].x + pts[1].x) / 2;
          const midY = (pts[0].y + pts[1].y) / 2;
          const start = viewerImg ? viewerImg.getBoundingClientRect() : null;
          viewerPinch = {
            distance: Math.hypot(pts[0].x - pts[1].x, pts[0].y - pts[1].y) || 1,
            zoom: viewerZoom,
            // The photo point between the fingers stays under them for the
            // whole pinch, so the zoom does not creep as the fingers move.
            fracX: start && start.width > 0
              ? Math.min(1, Math.max(0, (midX - start.left) / start.width)) : 0.5,
            fracY: start && start.height > 0
              ? Math.min(1, Math.max(0, (midY - start.top) / start.height)) : 0.5,
          };
          viewerFrame.classList.add("pinching");
          ev.preventDefault();
          return;
        }
        if (viewerPinch || viewerPoints.size > 2) return;
        if (ev.target === viewerFrame) return;
        if (viewerDrag || !viewerFrame.classList.contains("can-pan")) return;
        viewerDrag = {
          id: ev.pointerId,
          x: ev.clientX,
          y: ev.clientY,
          left: viewerFrame.scrollLeft,
          top: viewerFrame.scrollTop,
        };
        viewerFrame.classList.add("dragging");
        if (viewerFrame.setPointerCapture) {
          try { viewerFrame.setPointerCapture(ev.pointerId); } catch (err) { /* not captured */ }
        }
        ev.preventDefault();
      });
      viewerFrame.addEventListener("lostpointercapture", function (ev) { endViewerDrag(ev); });
      // A trackpad pinch arrives as a wheel event with the control key down.
      viewerFrame.addEventListener("wheel", function (ev) {
        if (!ev.ctrlKey) return;
        ev.preventDefault();
        viewerApplyZoom(viewerZoom * Math.exp(-ev.deltaY * 0.01), ev.clientX, ev.clientY);
      }, { passive: false });
      window.addEventListener("pointermove", function (ev) {
        if (viewerPoints.has(ev.pointerId)) viewerPoints.set(ev.pointerId, { x: ev.clientX, y: ev.clientY });
        if (viewerPinch && viewerPoints.size >= 2) {
          const pts = viewerPointList();
          const distance = Math.hypot(pts[0].x - pts[1].x, pts[0].y - pts[1].y) || 1;
          viewerApplyZoom(
            viewerPinch.zoom * distance / viewerPinch.distance,
            (pts[0].x + pts[1].x) / 2,
            (pts[0].y + pts[1].y) / 2,
            viewerPinch.fracX,
            viewerPinch.fracY
          );
          ev.preventDefault();
          return;
        }
        if (!viewerDrag || ev.pointerId !== viewerDrag.id) return;
        viewerFrame.scrollLeft = viewerDrag.left - (ev.clientX - viewerDrag.x);
        viewerFrame.scrollTop = viewerDrag.top - (ev.clientY - viewerDrag.y);
        ev.preventDefault();
      });
      window.addEventListener("pointerup", viewerDropPointer);
      window.addEventListener("pointercancel", viewerDropPointer);
      window.addEventListener("blur", function () {
        viewerPoints.clear();
        endViewerPinch();
        endViewerDrag();
      });
      if (viewerImg) {
        viewerImg.addEventListener("dragstart", function (ev) { ev.preventDefault(); });
        if (viewerImg.complete) viewerPanState();
        else viewerImg.addEventListener("load", viewerPanState);
      }
      window.addEventListener("resize", viewerPanState);
    }

    // A tap (not a drag) on the picture opens the full-screen viewer.
    let photoTap = null;
    photoFrame.addEventListener("pointerdown", function (ev) {
      if (!viewer || !mobilePhoto.matches) return;
      if (ev.pointerType === "mouse" && ev.button !== 0) return;
      if (photoTap) {
        // A second finger is a pinch on the small picture, not a tap.
        photoTap.moved = true;
        return;
      }
      photoTap = { id: ev.pointerId, x: ev.clientX, y: ev.clientY, moved: false };
    });
    photoFrame.addEventListener("pointermove", function (ev) {
      if (!photoTap || ev.pointerId !== photoTap.id) return;
      if (Math.abs(ev.clientX - photoTap.x) > 10 || Math.abs(ev.clientY - photoTap.y) > 10) photoTap.moved = true;
    });
    photoFrame.addEventListener("pointerup", function (ev) {
      if (!photoTap || ev.pointerId !== photoTap.id) return;
      const wasTap = !photoTap.moved;
      photoTap = null;
      if (wasTap && viewer && viewer.hidden) openViewer();
    });
    photoFrame.addEventListener("pointercancel", function () { photoTap = null; });
  }
  const flawToggle = $("#flaw-toggle");
  if (flawToggle) {
    flawToggle.addEventListener("click", function () {
      const overlay = $("#flaw-overlay");
      if (!overlay) return;
      const hide = !overlay.hidden;
      overlay.hidden = hide;
      flawToggle.textContent = hide ? "Show flaw outlines" : "Hide flaw outlines";
      flawToggle.setAttribute("aria-expanded", hide ? "false" : "true");
    });
  }
})();
