/* Pure-Gesture & Behavioral Ergonomics Engine for The Card Game.
 *
 * Designed around Gibsonian affordances, Fitts's Law motor efficiency,
 * Hick's Law progressive disclosure, and <16ms kinesthetic feedback:
 *  - Physical 3D card tilt + dynamic holographic foil reflection
 *  - Swipe / flick / double-tap to flip physical cards (front <-> back)
 *  - Grader studio drop-anywhere magnetic portal & edge-swipe side switch
 *  - Zero-travel Command Palette (Cmd/Ctrl+K or /) for instant navigation
 *  - Scroll-linked progress rail & Gesture HUD feedback pill
 */
(function () {
  "use strict";

  const REDUCE_MOTION = !!(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
  const CARD_SELECTOR = ".landing-card, .ebay-card.trade-card, .landing-feature";

  let hudEl = null;
  let hudTextEl = null;
  let hudTimer = 0;

  function showHud(text) {
    if (!hudEl) {
      hudEl = document.createElement("div");
      hudEl.className = "cg-gesture-hud";
      hudEl.setAttribute("role", "status");
      hudEl.setAttribute("aria-live", "polite");
      const dot = document.createElement("span");
      dot.className = "cg-gesture-hud-dot";
      hudTextEl = document.createElement("span");
      hudEl.append(dot, hudTextEl);
      document.body.appendChild(hudEl);
    }
    hudTextEl.textContent = text;
    hudEl.classList.add("is-visible");
    clearTimeout(hudTimer);
    hudTimer = setTimeout(() => hudEl.classList.remove("is-visible"), 1500);
  }

  /* -------------------------------------------------- Scroll Progress Rail */

  function initScrollRail() {
    if (document.body.classList.contains("grader-page")) return;
    const rail = document.createElement("div");
    rail.className = "cg-scroll-rail";
    rail.setAttribute("aria-hidden", "true");
    const fill = document.createElement("div");
    fill.className = "cg-scroll-rail-fill";
    rail.appendChild(fill);
    document.body.appendChild(rail);

    let raf = 0;
    const update = () => {
      raf = 0;
      const doc = document.documentElement;
      const max = Math.max(1, doc.scrollHeight - window.innerHeight);
      const p = Math.max(0, Math.min(1, window.scrollY / max));
      fill.style.transform = `scaleX(${p.toFixed(4)})`;
    };
    window.addEventListener("scroll", () => {
      if (!raf) raf = requestAnimationFrame(update);
    }, { passive: true });
    update();
  }

  /* -------------------------------------------------- Hero Ambient Light */

  function initHeroLight() {
    const hero = document.querySelector(".landing-hero");
    if (!hero || REDUCE_MOTION) return;
    hero.addEventListener("pointermove", (ev) => {
      const r = hero.getBoundingClientRect();
      if (!r.width || !r.height) return;
      hero.style.setProperty("--mx", `${((ev.clientX - r.left) / r.width) * 100}%`);
      hero.style.setProperty("--my", `${((ev.clientY - r.top) / r.height) * 100}%`);
    }, { passive: true });
  }

  /* -------------------------------------------------- Hero Interactive 3D Card */

  function initHeroCard() {
    const card = document.querySelector(".landing-mark-card");
    if (!card) return;
    let flipped = false;
    let dragging = false;
    let startX = 0;
    let startT = 0;
    let dx = 0;

    if (!card.querySelector(".cg-gesture-foil")) {
      const foil = document.createElement("span");
      foil.className = "cg-gesture-foil";
      card.appendChild(foil);
    }
    card.dataset.canFlip = "1";
    card.classList.add("cg-gesture-surface");

    const applyTransform = (rx, ry, extraY = 0) => {
      if (REDUCE_MOTION) return;
      const baseFlip = flipped ? 180 : 0;
      card.style.transform = `perspective(900px) rotateX(${rx.toFixed(2)}deg) rotateY(${(baseFlip + ry).toFixed(2)}deg) translateY(${extraY}px)`;
    };

    card.addEventListener("pointerdown", (ev) => {
      dragging = true;
      startX = ev.clientX;
      startT = performance.now();
      dx = 0;
      card.classList.add("is-dragging");
      try { card.setPointerCapture(ev.pointerId); } catch (_) {}
    });

    card.addEventListener("pointermove", (ev) => {
      const r = card.getBoundingClientRect();
      if (r.width && r.height) {
        card.style.setProperty("--gx", `${((ev.clientX - r.left) / r.width) * 100}%`);
        card.style.setProperty("--gy", `${((ev.clientY - r.top) / r.height) * 100}%`);
      }
      if (dragging) {
        dx = ev.clientX - startX;
        const ry = Math.max(-75, Math.min(75, dx * 0.45));
        applyTransform(0, ry, -4);
      } else if (!REDUCE_MOTION && r.width && r.height) {
        const nx = ((ev.clientX - r.left) / r.width) * 2 - 1;
        const ny = ((ev.clientY - r.top) / r.height) * 2 - 1;
        applyTransform(-ny * 9, nx * 12, -4);
      }
    });

    const endDrag = () => {
      if (!dragging) return;
      dragging = false;
      card.classList.remove("is-dragging");
      const dt = Math.max(16, performance.now() - startT);
      const velocity = Math.abs(dx) / dt;
      if (Math.abs(dx) > 48 || velocity > 0.45 || Math.abs(dx) < 5) {
        flipped = !flipped;
        showHud(flipped ? "Card back · Gesture Ready" : "Card front · The Card Game");
      }
      applyTransform(0, flipped ? 0 : 2, 0);
    };

    card.addEventListener("pointerup", endDrag);
    card.addEventListener("pointercancel", endDrag);
    card.addEventListener("pointerleave", () => {
      if (!dragging && !REDUCE_MOTION) {
        card.style.transform = flipped
          ? "perspective(900px) rotateY(180deg)"
          : "rotate(2deg)";
      }
    });
  }

  /* -------------------------------------------------- Physical Card Surfaces */

  function findFlipControl(cardEl) {
    return cardEl.querySelector(
      ".thumb-flip, .tc-flip, [data-flip-side], button[aria-label*='turn' i], button[title*='turn' i], button[title*='flip' i]"
    );
  }

  function enhanceCard(cardEl) {
    if (cardEl.dataset.gestureBound === "1") return;
    cardEl.dataset.gestureBound = "1";
    cardEl.classList.add("cg-gesture-surface");

    const foil = document.createElement("span");
    foil.className = "cg-gesture-foil";
    cardEl.appendChild(foil);

    const flipBtn = findFlipControl(cardEl);
    if (flipBtn) cardEl.dataset.canFlip = "1";

    let dragging = false;
    let startX = 0;
    let startY = 0;
    let startT = 0;
    let dx = 0;

    cardEl.addEventListener("pointermove", (ev) => {
      if (REDUCE_MOTION || ev.pointerType === "touch") return;
      const r = cardEl.getBoundingClientRect();
      if (!r.width || !r.height) return;
      const px = ((ev.clientX - r.left) / r.width) * 100;
      const py = ((ev.clientY - r.top) / r.height) * 100;
      cardEl.style.setProperty("--gx", `${px}%`);
      cardEl.style.setProperty("--gy", `${py}%`);
      if (!dragging) {
        const nx = (px / 100) * 2 - 1;
        const ny = (py / 100) * 2 - 1;
        cardEl.style.transform = `perspective(1000px) rotateX(${(-ny * 3.2).toFixed(2)}deg) rotateY(${(nx * 4.2).toFixed(2)}deg) translateY(-3px)`;
      }
    }, { passive: true });

    cardEl.addEventListener("pointerleave", () => {
      if (!dragging) cardEl.style.transform = "";
    });

    if (flipBtn) {
      cardEl.addEventListener("pointerdown", (ev) => {
        if (ev.target.closest("a, button, input, select, label")) return;
        dragging = true;
        startX = ev.clientX;
        startY = ev.clientY;
        startT = performance.now();
        dx = 0;
      });

      cardEl.addEventListener("pointermove", (ev) => {
        if (!dragging) return;
        dx = ev.clientX - startX;
        const dy = ev.clientY - startY;
        if (Math.abs(dx) > 14 && Math.abs(dx) > Math.abs(dy) * 1.25) {
          cardEl.classList.add("is-dragging");
          if (!REDUCE_MOTION) {
            cardEl.style.transform = `perspective(1000px) translateX(${(dx * 0.25).toFixed(1)}px) rotateY(${Math.max(-18, Math.min(18, dx * 0.14)).toFixed(2)}deg)`;
          }
        }
      });

      const finishSwipe = () => {
        if (!dragging) return;
        dragging = false;
        cardEl.classList.remove("is-dragging");
        cardEl.style.transform = "";
        const dt = Math.max(16, performance.now() - startT);
        const vel = Math.abs(dx) / dt;
        if (Math.abs(dx) > 64 || (Math.abs(dx) > 28 && vel > 0.5)) {
          const btn = findFlipControl(cardEl);
          if (btn) {
            btn.click();
            showHud("Flipped card side");
          }
        }
      };

      cardEl.addEventListener("pointerup", finishSwipe);
      cardEl.addEventListener("pointercancel", finishSwipe);
    }
  }

  function initCards() {
    document.querySelectorAll(CARD_SELECTOR).forEach(enhanceCard);
    const obs = new MutationObserver((records) => {
      for (const rec of records) {
        for (const node of rec.addedNodes) {
          if (node.nodeType !== 1) continue;
          if (node.matches && node.matches(CARD_SELECTOR)) enhanceCard(node);
          if (node.querySelectorAll) node.querySelectorAll(CARD_SELECTOR).forEach(enhanceCard);
        }
      }
    });
    obs.observe(document.body, { childList: true, subtree: true });
  }

  /* -------------------------------------------------- Grader Drop-Anywhere & Swipe */

  function initGraderGestures() {
    const fileInput = document.getElementById("file");
    const stage = document.getElementById("stage");
    if (!fileInput || !stage) return;

    // Drop-anywhere magnetic portal
    const portal = document.createElement("div");
    portal.className = "cg-drop-portal";
    portal.setAttribute("aria-hidden", "true");
    portal.innerHTML = "<b>Drop card photo anywhere</b><span>Auto-aligns edges, centering, corners, and surface</span>";
    document.body.appendChild(portal);

    let dragDepth = 0;
    window.addEventListener("dragenter", (ev) => {
      if (!ev.dataTransfer || !Array.from(ev.dataTransfer.types || []).includes("Files")) return;
      dragDepth++;
      portal.classList.add("is-active");
    });
    window.addEventListener("dragleave", () => {
      dragDepth = Math.max(0, dragDepth - 1);
      if (dragDepth === 0) portal.classList.remove("is-active");
    });
    window.addEventListener("dragover", (ev) => {
      if (ev.dataTransfer && Array.from(ev.dataTransfer.types || []).includes("Files")) {
        ev.preventDefault();
      }
    });
    window.addEventListener("drop", (ev) => {
      dragDepth = 0;
      portal.classList.remove("is-active");
      const files = ev.dataTransfer && ev.dataTransfer.files;
      if (!files || !files.length) return;
      const img = Array.from(files).find((f) => f.type && f.type.startsWith("image/"));
      if (!img) return;
      ev.preventDefault();
      try {
        const dt = new DataTransfer();
        dt.items.add(img);
        fileInput.files = dt.files;
        fileInput.dispatchEvent(new Event("change", { bubbles: true }));
        showHud("Loaded card photo");
      } catch (_) {}
    });

    // Edge-swipe on stage to flip Front <-> Back
    let sx = 0;
    let sy = 0;
    let st = 0;
    let tracking = false;
    stage.addEventListener("pointerdown", (ev) => {
      if (ev.pointerType !== "touch") return;
      const r = stage.getBoundingClientRect();
      const edge = ev.clientX - r.left < 44 || r.right - ev.clientX < 44;
      if (!edge) return;
      tracking = true;
      sx = ev.clientX;
      sy = ev.clientY;
      st = performance.now();
    }, { passive: true });
    stage.addEventListener("pointerup", (ev) => {
      if (!tracking) return;
      tracking = false;
      const dx = ev.clientX - sx;
      const dy = ev.clientY - sy;
      const dt = Math.max(16, performance.now() - st);
      if (Math.abs(dx) > 56 && Math.abs(dx) > Math.abs(dy) * 1.5 && Math.abs(dx) / dt > 0.35) {
        const front = document.getElementById("tab-front");
        const back = document.getElementById("tab-back");
        if (front && back) {
          const next = front.classList.contains("active") ? back : front;
          next.click();
          showHud(`Switched to ${next.textContent.trim()}`);
        }
      }
    }, { passive: true });
  }

  /* -------------------------------------------------- Gesture Command Palette (Cmd/Ctrl+K) */

  function initCommandPalette() {
    const actions = [
      { label: "Open Card Grader", hint: "Studio", run: () => { window.location.href = (window.APP_BASE || "") + "/grader"; } },
      { label: "Search Cards for Sale", hint: "Market", run: () => { window.location.href = (window.APP_BASE || "") + "/search"; } },
      { label: "Trade & Chat", hint: "Market", run: () => { window.location.href = (window.APP_BASE || "") + "/trade"; } },
      { label: "The CG Store", hint: "Shop", run: () => { window.location.href = (window.APP_BASE || "") + "/cgstore"; } },
      { label: "Slab Lookup", hint: "Verify", run: () => { window.location.href = (window.APP_BASE || "") + "/slab-lookup"; } },
      { label: "My Saved List", hint: "Account", run: () => { window.location.href = (window.APP_BASE || "") + "/list"; } },
      { label: "Dashboard & Analytics", hint: "Account", run: () => { window.location.href = (window.APP_BASE || "") + "/dashboard"; } },
      { label: "Cards People Want", hint: "Demand", run: () => { window.location.href = (window.APP_BASE || "") + "/wanted"; } },
      { label: "Submission Worksheet ($2)", hint: "PDF", run: () => { window.location.href = (window.APP_BASE || "") + "/forms"; } },
    ];

    if (document.getElementById("stage")) {
      actions.unshift(
        { label: "Switch Side: Front / Back", hint: "Gesture · F / B", run: () => {
          const f = document.getElementById("tab-front");
          const b = document.getElementById("tab-back");
          if (f && b) (f.classList.contains("active") ? b : f).click();
        }},
        { label: "Toggle Magnifier Loupe", hint: "Shortcut · L", run: () => document.getElementById("btn-loupe")?.click() },
        { label: "Toggle Alignment Grid", hint: "Shortcut · P", run: () => document.getElementById("btn-grid")?.click() },
        { label: "Fit Whole Card", hint: "Shortcut · 0", run: () => document.getElementById("btn-fit")?.click() }
      );
    }

    const backdrop = document.createElement("div");
    backdrop.className = "cg-palette-backdrop";
    backdrop.setAttribute("role", "dialog");
    backdrop.setAttribute("aria-modal", "true");
    backdrop.setAttribute("aria-label", "Quick navigation and gestures");
    backdrop.innerHTML = `
      <div class="cg-palette">
        <div class="cg-palette-input-wrap">
          <input class="cg-palette-input" type="text" placeholder="Jump to page or gesture action..." aria-label="Filter actions">
          <kbd>Esc</kbd>
        </div>
        <div class="cg-palette-list" role="listbox"></div>
        <div class="cg-palette-foot">
          <span>↑↓ Navigate · Enter to run</span>
          <span>Pure Gesture · ⌘K</span>
        </div>
      </div>
    `;
    document.body.appendChild(backdrop);

    const input = backdrop.querySelector(".cg-palette-input");
    const list = backdrop.querySelector(".cg-palette-list");
    let filtered = actions.slice();
    let idx = 0;

    function renderList() {
      list.textContent = "";
      filtered.forEach((act, i) => {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "cg-palette-item" + (i === idx ? " is-selected" : "");
        btn.innerHTML = `<span>${act.label}</span><small>${act.hint}</small>`;
        btn.addEventListener("click", () => { close(); act.run(); });
        list.appendChild(btn);
      });
    }

    function open() {
      input.value = "";
      filtered = actions.slice();
      idx = 0;
      renderList();
      backdrop.classList.add("is-open");
      setTimeout(() => input.focus(), 20);
    }

    function close() {
      backdrop.classList.remove("is-open");
    }

    input.addEventListener("input", () => {
      const q = input.value.trim().toLowerCase();
      filtered = q ? actions.filter((a) => a.label.toLowerCase().includes(q) || a.hint.toLowerCase().includes(q)) : actions.slice();
      idx = 0;
      renderList();
    });

    input.addEventListener("keydown", (ev) => {
      if (ev.key === "ArrowDown") {
        ev.preventDefault();
        idx = Math.min(filtered.length - 1, idx + 1);
        renderList();
      } else if (ev.key === "ArrowUp") {
        ev.preventDefault();
        idx = Math.max(0, idx - 1);
        renderList();
      } else if (ev.key === "Enter" && filtered[idx]) {
        ev.preventDefault();
        const act = filtered[idx];
        close();
        act.run();
      } else if (ev.key === "Escape") {
        close();
      }
    });

    backdrop.addEventListener("click", (ev) => {
      if (ev.target === backdrop) close();
    });

    document.addEventListener("keydown", (ev) => {
      if ((ev.metaKey || ev.ctrlKey) && ev.key.toLowerCase() === "k") {
        ev.preventDefault();
        backdrop.classList.contains("is-open") ? close() : open();
      } else if (ev.key === "/" && !ev.metaKey && !ev.ctrlKey && !ev.altKey) {
        const tag = (document.activeElement && document.activeElement.tagName) || "";
        if (!/^(INPUT|TEXTAREA|SELECT)$/.test(tag) && !document.activeElement?.isContentEditable) {
          ev.preventDefault();
          open();
        }
      }
    });

    document.querySelectorAll("[data-cmd-open]").forEach((el) => {
      el.addEventListener("click", open);
    });
  }

  function boot() {
    initScrollRail();
    initHeroLight();
    initHeroCard();
    initCards();
    initGraderGestures();
    initCommandPalette();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot, { once: true });
  } else {
    boot();
  }
})();
