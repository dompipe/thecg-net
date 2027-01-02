/* Card grader client. */
(() => {
  "use strict";

  const API = (window.APP_BASE || "").replace(/\/$/, "");
  // Short phone vibration. It runs only when a guide handle is grabbed or a
  // button is pressed, never for pan, pinch or other movement.
  function haptic(ms) {
    if (typeof navigator.vibrate !== "function") return;
    try { navigator.vibrate(ms || 8); } catch (e) {}
  }
  // The server decodes a photo at its own resolution up to MAX_SOURCE_SIDE
  // (6000 px in grader/imaging.py); a capture is only redrawn when it goes past
  // that, so a phone's full-resolution JPEG is never resized or re-encoded.
  const MAX_SEND_SIDE = 6000;
  // Base64 adds a third to the bytes and the JSON body is capped at 48 MB in
  // app.py, so a capture is measured against this before it is sent.
  const MAX_SEND_CHARS = 44 * 1000 * 1000;
  const SEND_AS_IS = /^data:image\/(?:jpeg|png|webp);base64,/;
  // iPhone Safari caps a canvas at about 4096 x 4096 pixels (16.7 MP). A frame
  // copied from the camera stream is kept under this area, and sent as JPEG:
  // a PNG of a phone frame takes many seconds to make and is far too big to send.
  const MAX_CANVAS_PIXELS = 16 * 1000 * 1000;
  // A PNG of a big canvas is slow to make and fills the upload cap, so only a
  // small redrawn photo starts as PNG. Larger ones start as high-quality JPEG.
  const MAX_PNG_PIXELS = 4 * 1000 * 1000;
  const MIN_GAP = 36;
  // Longest an upload may wait for an answer before it is given up.
  const POST_TIMEOUT_MS = 240000;
  const PERIMETER_MAX = 30;
  // Outside border (the strip from the perimeter guide to the card edge).
  // Edge points are the weighted centre of brightness/colour change across a
  // 3 px band; a least-squares parabola per side gives the smooth edge. A line
  // is counted only in a run of OUTSIDE_MIN_RUN off lines, or alone when at
  // least OUTSIDE_SINGLE_PX off. Grade drops by OUTSIDE_PX_WEIGHT per whole
  // pixel off the curve, scaled by the guide distance. A line over
  // OUTSIDE_JUMP_PCT from the curve turns red but keeps its weighted grade.
  // Keep the outside-border reference line 5 source-image pixels beyond
  // the physical card guide. This is photo-space, not screen-space, so the
  // gap stays constant at every zoom level (including the 10x loupe).
  const OUTSIDE_GUIDE_PX = 5;
  // Least depth of the painted band along the edges in the grade view (screen
  // px), and the run-up to it before each corner so the corners stay as they
  // are.
  const OUTSIDE_BAND_PX = 12;
  const OUTSIDE_BAND_TAPER_PX = 16;
  const OUTSIDE_SEARCH_OUT = 30;  // photo px outside the edge line where the edge search starts
  const OUTSIDE_SEARCH_IN = 8;    // photo px inside the edge line where it ends
  const OUTSIDE_COLOUR_W = 2.5;   // weight of the colour-spread change beside the brightness change
  const OUTSIDE_MIN_GRAD = 18;    // lowest edge strength that starts an edge (3-px smoothed)
  const OUTSIDE_NOISE_K = 1.5;    // edge strength follows the photo's median change strength by this factor
  const OUTSIDE_KEEP_PX = 3;      // a line further than this from the side's edge is read again
  const OUTSIDE_EDGE_PX = 3;      // half-width of the edge band the edge point is the centre of
  const OUTSIDE_MID_K = 0.5;      // a midline edge must reach this share of the side's middle change strength
  const OUTSIDE_JUMP_PCT = 50;    // share of the guide distance that marks a counted line red
  const OUTSIDE_PX_WEIGHT = 1;    // grade points lost per whole pixel off on the 10 px guide
  const OUTSIDE_MIN_RUN = 3;      // off lines in a row on a side before they count
  const OUTSIDE_SINGLE_PX = 2.5;  // one line this far off the smooth line counts alone
  // (The border wear grader has its own run rule with a 2.5x threshold test in
  // grader/defects.py; these two rules are separate measures.)
  const OUTSIDE_WORK_SIDE = 2400;
  const OUTSIDE_COLOURS = {
    smooth: "#22c55e", // edge on the smooth line, or a skipped line: no deviation
    near: "#38bdf8",   // too little: edge nearer the guide than the smooth line
    far: "#f59e0b",    // too far: edge farther from the guide than the smooth line
    over: "#ef4444",   // deviation over 50% away from the smooth line
    none: "#a78bfa",   // no card edge found on this line
  };
  // How far a side's middle may be dragged off its chord, as a fraction of the
  // card's short side. The server clamps to the same figure.
  const BOW_MAX_FRAC = 0.2;
  // Measured size bars on the bottom and right of the card. A card is
  // 2.5 x 3.5 in (63.5 x 88.9 mm), height / width = 1.4. Width sets the scale
  // because a photo has no ruler; the height is measured against it.
  const CARD_WIDTH_IN = 2.5;
  const CARD_HEIGHT_IN = 3.5;
  const CARD_WIDTH_MM = 63.5;
  const CARD_HEIGHT_MM = 88.9;
  const CARD_ASPECT = CARD_HEIGHT_IN / CARD_WIDTH_IN;
  const CARD_ASPECT_TOL = 0.03;
  const METRIC_ROOM_PX = 44;
  const METRIC_OUTLINE_ROOM_PX = 84;
  const FILTER_ORDER = ["true", "colour", "limbo", "surface", "edges"];
  // Colour view: the card is dimmed under the contour map, on the stage and in
  // the loupe composite, so the band colours read clearly.
  const COLOUR_DIM = "rgba(5, 8, 13, 0.55)";
  const LOUPE_MAGS = [3, 5, 8, 12, 18];
  // Deepest the stage zooms. At fit a card pixel is under one screen pixel, so
  // this is roughly 9 screen pixels per card pixel - enough to read a single
  // flagged pixel with the Pixels grid on.
  const MAX_ZOOM = 20;
  // Surface is graded at 10x, the power card graders judge surface at (CGC's
  // top grade is flawless under 10x). Findings open at no more than that; the
  // stage itself can still be magnified further for inspection.
  const GRADE_ZOOM = 10;

  const $ = (sel) => document.querySelector(sel);
  const canvas = $("#stage");
  const ctx = canvas.getContext("2d");
  const stageWrap = $("#canvas-wrap");
  const panel = $("#panel");

  const state = {
    side: "front",
    photos: { front: null, back: null },
    results: { front: null, back: null },
    frames: { front: null, back: null },
    frameDirty: { front: false, back: false },
    analyzeSeq: { front: 0, back: 0 },   // the latest analysis asked for on a side
    lastCameraHash: "",                    // bytes of the last phone camera capture
    grades: null,
    identify: null,   // the saved card fields this page was opened with
    game: "",          // the type of card, filled in on My list
    group: newCardGroup(),  // keeps cards apart while they have no name, set or number
    sets: [],
    scale: "bgs",
    cornerShape: "round",   // "square" draws no corner shape on the stage
    outline: false,
    outlineGrasped: false,
    rawPeek: false,
    splitAt: 0.5,
    showDefects: true,
    pixels: false,
    excludePick: false,
    ignored: { front: [], back: [] },
    growth: { front: 0, back: 0 },
    // The outline request that made the result on each side, so a saved card
    // can ask for the same outline again and get the guide back in place.
    guideReq: { front: null, back: null },
    // The outline the four card edges were last detected on, and how far each
    // side has been moved from it by hand: [lateral, longitudinal] photo px.
    edgeBase: { front: null, back: null },
    // Perimeter scaling: how far each side of the guide outline is pushed out,
    // in photo pixels, on the card's width and on its length.
    scaleShift: { front: null, back: null },
    pixMap: null,
    colourComp: null,  // {src, canvas}: dimmed card + colour map, for the loupe
    filter: "true",
    pixel: false,
    loupe: false,
    loupeZoom: 8,
    view: { z: 1, x: 0.5, y: 0.5 },
    drag: null,
    selected: { kind: "line", id: "left" },
    selectedOutlineCorner: 0,
    // The card edge picked with its blue bar, so the arrow keys can move it.
    selectedOutlineEdge: null,
    draftQuad: null,
    bowDraft: null,
    focusTarget: null,
    focusRaf: 0,
    imgs: new Map(),
    filterCache: new Map(),
    lumaCache: new Map(),   // photo brightness planes for the outside-border strip
    gradeTimer: null,
    busy: 0,
    saveBusy: false,
    savedGrades: null,   // the grades object last saved to My list
    pointer: null,
    hover: null,
    drawToken: 0,
  };

  const hitList = [];

  /* ------------------------------------------------------------- utilities */

  const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));

  // A tag for one card in the grader, sent with its saved sides. Cards saved
  // before they have a name, set or number are kept apart by this tag.
  function newCardGroup() {
    try {
      if (window.crypto && typeof window.crypto.randomUUID === "function") {
        return window.crypto.randomUUID().replace(/-/g, "").slice(0, 24);
      }
    } catch (_) { /* a browser without randomUUID */ }
    return "g" + Date.now().toString(36) + Math.random().toString(36).slice(2, 12);
  }

  function fmtGrade(g) {
    if (g == null || Number.isNaN(g)) return "–";
    return Number.isInteger(g) ? String(g) : g.toFixed(1);
  }

  function gradeClass(g) {
    if (g == null) return "";
    if (g >= 9.5) return "grade-good";
    if (g >= 8) return "grade-mid";
    return "grade-low";
  }

  function slabTierClass(g) {
    if (g == null) return "";
    if (g >= 9.5) return "gem";
    if (g >= 8) return "mid";
    return "low";
  }

  function validDesignation(value) {
    if (value === "Black Label" || value === "Pristine") return value;
    const key = String(value || "").trim().toLowerCase().replace(/[_-]+/g, " ");
    if (key === "black" || key === "black label") return "Black Label";
    if (key === "gold" || key === "gold label" || key === "pristine") return "Pristine";
    return "";
  }

  // The pill a card shows: only BGS has these tiers, set by the subgrades.
  function shownDesignation(hero, grades) {
    const scale = (grades && grades.scale) || state.scale;
    if (scale !== "bgs") return "";
    return validDesignation(hero && hero.designation);
  }

  function gradeBarClass(g) {
    if (g == null) return "mid";
    if (g >= 9.5) return "good";
    if (g >= 8) return "mid";
    return "low";
  }

  function esc(s) {
    return String(s).replace(/[&<>"']/g, (c) => ({
      "&": "&amp;",
      "<": "&lt;",
      ">": "&gt;",
      '"': "&quot;",
      "'": "&#39;",
    }[c]));
  }

  function toast(msg, kind = "error") {
    const el = $("#toast");
    el.textContent = msg;
    el.className = "toast" + (kind === "info" ? " info" : "");
    el.hidden = false;
    clearTimeout(toast._t);
    toast._t = setTimeout(() => { el.hidden = true; }, 6500);
  }

  const QUOTA_FLUSH_SECONDS = 5;
  const QUOTA_TICK_MS = 200;
  const QUOTA_TICK_CAP_SECONDS = 5;
  const CENTERING_IDLE_MS = 5000;
  // After the phone camera app returns, its photo can arrive a moment later.
  // A page reload in that gap would throw the photo away, so a new build waits.
  const NATIVE_CAMERA_RETURN_MS = 60000;
  const ALARM_RING_MS = 6000;
  const ALARM_ICON_SVG = '<svg class="alarm-icon" viewBox="0 0 24 24" aria-hidden="true" focusable="false">'
    + '<path d="M5.1 6.4 2.8 4.1M18.9 6.4l2.3-2.3" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"/>'
    + '<path d="M4.3 7.6a8 8 0 0 1 3.7-3.1M19.7 7.6a8 8 0 0 0-3.7-3.1" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"/>'
    + '<circle cx="12" cy="13" r="7.3" fill="none" stroke="currentColor" stroke-width="1.8"/>'
    + '<path d="M12 9.2v3.8l2.4 1.5" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>'
    + '<path d="M7.5 19.4 6.2 21.2M16.5 19.4l1.3 1.8" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/>'
    + '</svg>';
  const alarm = { ringUntil: 0, audio: null, oscs: [], visualTimer: null };
  const GRADING_PATHS = new Set(["/api/analyze", "/api/grade"]);
  const quotaClock = {
    quota: null,
    remaining: 0,
    owed: 0,
    source: "camera",
    flushBusy: false,
    retryAt: 0,
    cameraActive: false,
    centeringUntil: 0,
    gradingInflight: 0,
    loadStart: 0,
    loadCharged: 0,
    lastTickAt: 0,
    renderKey: "",
    wasPositive: false,
    emptyAnnounced: false,
    lastSync: 0,
    midnightTimer: null,
    nativeStop: null,
    nativeReturnAt: 0,      // time the phone camera app last came back to the page
  };

  function quotaClockText(seconds) {
    const total = Math.max(0, Math.ceil((Number(seconds) || 0) - 1e-6));
    const mins = Math.floor(total / 60);
    const secs = total % 60;
    return `${mins}:${String(secs).padStart(2, "0")}`;
  }

  function quotaRinging() {
    return alarm.ringUntil > 0 && performance.now() < alarm.ringUntil;
  }

  function stopAlarmSound() {
    for (const osc of alarm.oscs) {
      try { osc.stop(); } catch (_) { /* already stopped */ }
    }
    alarm.oscs = [];
  }

  function silenceAlarm() {
    clearTimeout(alarm.visualTimer);
    alarm.ringUntil = 0;
    stopAlarmSound();
  }

  function stopAlarmRing() {
    if (!alarm.ringUntil) return;
    silenceAlarm();
    renderQuota(true);
  }

  function unlockAlarmAudio() {
    try {
      const Ctx = window.AudioContext || window.webkitAudioContext;
      if (!Ctx) return;
      if (!alarm.audio) alarm.audio = new Ctx();
      if (alarm.audio.state === "suspended") {
        const resumed = alarm.audio.resume();
        if (resumed && resumed.catch) resumed.catch(() => {});
      }
    } catch (_) { /* sound is optional; the visual ring still works */ }
  }

  function ringAlarmSound() {
    try {
      unlockAlarmAudio();
      const ctx = alarm.audio;
      if (!ctx) return;
      stopAlarmSound();
      const t0 = ctx.currentTime + 0.04;
      for (let i = 0; i < 8; i++) {
        const t = t0 + i * 0.23;
        const osc = ctx.createOscillator();
        const gain = ctx.createGain();
        osc.type = "square";
        osc.frequency.setValueAtTime(i % 2 ? 988 : 1319, t);
        gain.gain.setValueAtTime(0.0001, t);
        gain.gain.exponentialRampToValueAtTime(0.045, t + 0.012);
        gain.gain.exponentialRampToValueAtTime(0.0001, t + 0.15);
        osc.connect(gain);
        gain.connect(ctx.destination);
        osc.start(t);
        osc.stop(t + 0.17);
        alarm.oscs.push(osc);
      }
    } catch (_) { /* the visual ring still works */ }
  }

  function startAlarmRing() {
    alarm.ringUntil = performance.now() + ALARM_RING_MS;
    clearTimeout(alarm.visualTimer);
    ringAlarmSound();
    alarm.visualTimer = setTimeout(() => {
      alarm.ringUntil = 0;
      stopAlarmSound();
      renderQuota(true);
    }, ALARM_RING_MS);
    renderQuota(true);
  }

  function alarmFace(clockText, label, stoppable = false) {
    const face = document.createElement("span");
    face.className = "alarm-face";
    if (stoppable) {
      const stop = document.createElement("button");
      stop.type = "button";
      stop.className = "alarm-bell-btn";
      stop.setAttribute("aria-label", "Stop alarm");
      stop.title = "Stop alarm";
      stop.innerHTML = ALARM_ICON_SVG;
      face.appendChild(stop);
    } else {
      face.innerHTML = ALARM_ICON_SVG;
    }
    const digits = document.createElement("span");
    digits.className = "alarm-digits";
    const parts = String(clockText).split(":");
    const mm = document.createElement("span");
    mm.textContent = parts[0] || "0";
    const colon = document.createElement("span");
    colon.className = "alarm-colon";
    colon.textContent = ":";
    const ss = document.createElement("span");
    ss.textContent = parts[1] || "00";
    digits.append(mm, colon, ss);
    const labelEl = document.createElement("span");
    labelEl.className = "alarm-label";
    labelEl.textContent = label;
    face.append(digits, document.createTextNode(" "), labelEl);
    return face;
  }

  function quotaTickActive() {
    return quotaClock.cameraActive
      || performance.now() < quotaClock.centeringUntil
      || quotaClock.gradingInflight > 0
      || state.busy > 0;
  }

  function quotaPassTerms(q) {
    const price = q.pass_price != null ? q.pass_price : 10;
    const days = Math.round(Number(q.pass_days) || 30);
    return { price, days };
  }

  function renderSeatQuota(q, el, camEl, force) {
    const { price, days: passDays } = quotaPassTerms(q);
    const pay = q.seat_pay_url || "";
    const key = `s|${pay}|${price}|${passDays}`;
    if (!force && key === quotaClock.renderKey) return;
    quotaClock.renderKey = key;
    silenceAlarm();
    el.classList.remove("quota-empty", "running", "low", "ringing");
    el.classList.add("quota-empty");
    const tip = `This store seat has no paid month. Pay $${price} for ${passDays} days to grade and sell again.`;
    el.textContent = "Store seat: not paid";
    if (pay) {
      el.appendChild(document.createTextNode(" \u00b7 "));
      const a = document.createElement("a");
      a.href = pay;
      a.textContent = `Pay $${price} for ${passDays} days`;
      el.appendChild(a);
    }
    el.title = tip;
    if (camEl) {
      camEl.textContent = "Store seat: not paid";
      camEl.title = tip;
      camEl.classList.remove("quota-empty", "running", "low", "ringing");
      camEl.classList.add("quota-empty");
    }
  }

  function renderUnlimitedQuota(q, el, camEl, force) {
    const { price, days: passDays } = quotaPassTerms(q);
    const key = `u|${q.unlimited_reason || ""}|${q.pass_days_left || 0}|${price}|${passDays}`;
    if (!force && key === quotaClock.renderKey) return;
    quotaClock.renderKey = key;
    silenceAlarm();
    el.classList.remove("quota-empty", "running", "low", "ringing");
    const reason = q.unlimited_reason;
    if (reason === "seller") {
      el.textContent = "Unlimited grading (month paid)";
      el.title = "Your seller month is paid, so grading is included for the rest of the month.";
    } else if (reason === "pass") {
      const days = Math.max(0, Math.round(Number(q.pass_days_left) || 0));
      el.textContent = days
        ? `Unlimited grading (${days} day${days === 1 ? "" : "s"} left)`
        : "Unlimited grading";
      el.title = `Your $${price} month pass gives ${passDays} days of grading and selling. ${days ? days + " days left." : "Pass active."}`;
    } else {
      el.textContent = "Unlimited grading";
      el.title = "Grading has no limit for this account.";
    }
    if (camEl) {
      camEl.textContent = "Unlimited grading";
      camEl.title = el.title;
      camEl.classList.remove("quota-empty", "running", "low", "ringing");
    }
  }

  function paintTimedCam(camEl, left, tip, running, low) {
    if (!camEl) return;
    camEl.textContent = "";
    camEl.appendChild(alarmFace(quotaClockText(left), "left today"));
    camEl.title = tip;
    camEl.classList.remove("quota-empty", "running", "low", "ringing");
    if (left <= 0) camEl.classList.add("quota-empty");
    else {
      if (running) camEl.classList.add("running");
      if (low) camEl.classList.add("low");
    }
  }

  function outOfTimeTitle(q, paypal, price, days, freeMins) {
    return paypal
      ? (q.guest
          ? `Sign in and pay $${price} for ${days} days. Your cards and photos are kept for you. `
          : `$${price} gives you ${days} days of grading and selling. `)
        + `PayPal adds the days when the payment is complete. ${freeMins} free minutes start again tomorrow at midnight Detroit time.`
      : window.CONTACT
        ? `$${price} gives you ${days} days of grading and selling. After you pay, send the receipt to ${window.CONTACT} to add the days to your account.`
        : `$${price} gives you ${days} days of grading and selling.`;
  }

  function renderOutOfTime(el, q, ringing, price, days, freeMins, tip) {
    el.classList.add("quota-empty");
    if (ringing) el.classList.add("ringing");
    const paypal = !!window.PAYPAL_READY;
    const pay = paypal ? "/paypal/pass" : (q.pay_url || window.PAY_URL || "");
    el.textContent = "";
    el.appendChild(alarmFace("0:00", "left today", ringing));
    const stopHint = ringing ? " Click the alarm clock to stop the ring." : "";
    if (!pay) {
      el.appendChild(document.createTextNode(` \u00b7 ${freeMins} free minutes start again tomorrow at midnight Detroit time`));
      el.title = tip + stopHint;
      return;
    }
    el.appendChild(document.createTextNode(" \u00b7 "));
    const a = document.createElement("a");
    a.href = pay;
    if (!paypal) {
      a.target = "_blank";
      a.rel = "noopener";
    }
    a.textContent = (q.guest && paypal)
      ? `Sign in and pay $${price} for ${days} days`
      : `Get ${days} days for $${price}`;
    el.appendChild(a);
    el.title = outOfTimeTitle(q, paypal, price, days, freeMins) + stopHint;
  }

  function renderTimedQuota(q, el, camEl, force) {
    const free = Number(q.free_cards) || 4;
    const left = q.cards_left != null ? Math.max(0, Number(q.cards_left) || 0)
      : Math.max(0, Number(q.remaining_cards) || 0);
    const { price, days } = quotaPassTerms(q);
    const guest = !!q.guest;
    const key = `c|${left}|${free}|${price}|${days}|${guest ? "g" : "a"}`;
    if (!force && key === quotaClock.renderKey) return;
    quotaClock.renderKey = key;
    el.classList.remove("quota-empty", "running", "low", "ringing");
    const tip = guest
      ? `You have ${left} free grading${left === 1 ? "" : "s"} left today (Detroit time). `
        + `Join free to get ${free} free gradings each day, or join and pay $${price} for ${days} days `
        + "of unlimited grading and selling. The same photo sent again does not use another free grading."
      : `${left} of ${free} free gradings left today (Detroit time). `
        + `Join Gold and pay $${price} for ${days} days of unlimited grading and selling. `
        + "The same photo sent again does not use another free grading.";
    const label = guest
      ? `${left} free grading${left === 1 ? "" : "s"} left today`
      : `${left} of ${free} gradings left today`;
    el.textContent = "";
    el.appendChild(document.createTextNode(label));
    if (left <= 0) {
      el.classList.add("quota-empty");
      const paypal = !!window.PAYPAL_READY;
      const pay = paypal ? "/paypal/pass" : (q.pay_url || window.PAY_URL || "");
      if (pay) {
        el.appendChild(document.createTextNode(" · "));
        const a = document.createElement("a");
        a.href = pay;
        if (!paypal) { a.target = "_blank"; a.rel = "noopener"; }
        a.textContent = `Join and pay $${price} for ${days} days`;
        el.appendChild(a);
      }
    }
    el.title = tip;
    if (camEl) {
      camEl.textContent = label;
      camEl.title = tip;
      camEl.classList.remove("quota-empty", "running", "low", "ringing");
      if (left <= 0) camEl.classList.add("quota-empty");
    }
  }

  function renderQuota(force = false) {
    const q = window.QUOTA;
    const el = $("#quota-chip");
    if (!q || !el) return;
    const camEl = $("#cam-quota");
    if (q.seat_blocked) renderSeatQuota(q, el, camEl, force);
    else if (q.unlimited) renderUnlimitedQuota(q, el, camEl, force);
    else renderTimedQuota(q, el, camEl, force);
  }

  function announceQuotaOut() {
    const q = window.QUOTA;
    if (!q || q.unlimited) return;
    if (q.seat_blocked) {
      const price = q.pass_price != null ? q.pass_price : 10;
      const days = Math.round(Number(q.pass_days) || 30);
      toast(`Your store seat has no paid month. Pay $${price} for ${days} days to grade and sell again.`);
      return;
    }
    const free = Number(q.free_cards) || 4;
    const price = q.pass_price != null ? q.pass_price : 10;
    const days = Math.round(Number(q.pass_days) || 30);
    if (q.guest) {
      toast(`You used your free grading today. Join free and pay $${price} for ${days} days of grading and selling. `
        + "Free gradings start again tomorrow at midnight Detroit time. Your card and photo are kept for you.");
      return;
    }
    toast(`You used your ${free} free gradings today. Join Gold and pay $${price} for ${days} days of grading and selling. `
      + "Free gradings start again tomorrow at midnight Detroit time.");
  }

  function handleQuotaEmpty() {
    const q = window.QUOTA;
    if (!q || q.unlimited || q.seat_blocked) { renderQuota(true); return; }
    if ((Number(q.cards_left != null ? q.cards_left : q.remaining_cards) || 0) > 0) return;
    const first = !quotaClock.emptyAnnounced;
    quotaClock.emptyAnnounced = true;
    if (quotaClock.nativeStop) quotaClock.nativeStop();
    if (quotaClock.cameraActive) closeCamera();
    quotaClock.centeringUntil = 0;
    renderQuota(true);
    if (first) announceQuotaOut();
  }

  function syncQuota(q) {
    if (!q) return;
    quotaClock.quota = q;
    window.QUOTA = q;
    quotaClock.lastSync = Date.now();
    if (q.seat_blocked) {
      if (quotaClock.cameraActive) closeCamera();
      quotaClock.wasPositive = false;
      quotaClock.emptyAnnounced = true;
      renderQuota(true);
      return;
    }
    if (q.unlimited) {
      quotaClock.wasPositive = true;
      quotaClock.emptyAnnounced = false;
      renderQuota(true);
      return;
    }
    const left = Number(q.cards_left != null ? q.cards_left : q.remaining_cards) || 0;
    const positive = left > 0;
    const wasPositive = quotaClock.wasPositive;
    quotaClock.wasPositive = positive;
    if (positive) quotaClock.emptyAnnounced = false;
    renderQuota(true);
    if (!positive && wasPositive) handleQuotaEmpty();
  }

  async function refreshQuota() {
    if (!window.QUOTA) return false;
    try {
      const res = await fetch(API + "/api/quota", { credentials: "same-origin" });
      const data = await res.json();
      if (res.ok && data.quota) {
        syncQuota(data.quota);
        return true;
      }
    } catch (_) { /* try again soon */ }
    return false;
  }

  function nextDetroitMidnight() {
    const now = new Date();
    try {
      const parts = new Intl.DateTimeFormat("en-US", {
        timeZone: "America/Detroit", year: "numeric", month: "2-digit", day: "2-digit",
        hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23"
      }).formatToParts(now);
      const get = (kind) => {
        const part = parts.find((p) => p.type === kind);
        return Number(part ? part.value : 0) || 0;
      };
      const localAsUtc = Date.UTC(get("year"), get("month") - 1, get("day"),
        get("hour"), get("minute"), get("second"));
      const offset = Math.round((localAsUtc - now.getTime()) / 1000) * 1000;
      const nextLocal = Date.UTC(get("year"), get("month") - 1, get("day") + 1, 0, 0, 2);
      return nextLocal - offset;
    } catch (_) {
      const shifted = new Date(now.getTime() - 5 * 60 * 60 * 1000);
      return Date.UTC(shifted.getUTCFullYear(), shifted.getUTCMonth(), shifted.getUTCDate() + 1, 5, 0, 2);
    }
  }

  function scheduleMidnightRefresh() {
    clearTimeout(quotaClock.midnightTimer);
    if (!window.QUOTA) return;
    const next = nextDetroitMidnight();
    const refreshAtMidnight = () => {
      refreshQuota().then((ok) => {
        if (ok) scheduleMidnightRefresh();
        else quotaClock.midnightTimer = setTimeout(refreshAtMidnight, 60000);
      });
    };
    quotaClock.midnightTimer = setTimeout(refreshAtMidnight, Math.max(1000, next - Date.now()));
  }

  function beaconUsage(seconds, source) {
    if (typeof navigator === "undefined" || typeof navigator.sendBeacon !== "function"
        || typeof Blob !== "function") return false;
    try {
      const blob = new Blob([JSON.stringify({
        seconds: Math.round(seconds * 100) / 100,
        source,
      })], { type: "application/json" });
      return navigator.sendBeacon(API + "/api/usage/time", blob);
    } catch (_) {
      return false;
    }
  }

  function flushUsage(force = false, useBeacon = false) {
    quotaClock.owed = 0;
    return;
    if (quotaClock.owed < 0.05) return;
    if (!window.QUOTA || window.QUOTA.unlimited || window.QUOTA.seat_blocked) {
      quotaClock.owed = 0;
      return;
    }
    if (useBeacon) {
      const sentNow = quotaClock.owed;
      if (beaconUsage(sentNow, quotaClock.source)) {
        quotaClock.owed = Math.max(0, quotaClock.owed - sentNow);
        return;
      }
      quotaClock.retryAt = 0;
      if (quotaClock.flushBusy) return;
    }
    if (quotaClock.flushBusy) {
      if (force) {
        const sentNow = quotaClock.owed;
        if (beaconUsage(sentNow, quotaClock.source)) {
          quotaClock.owed = Math.max(0, quotaClock.owed - sentNow);
        }
      }
      return;
    }
    if (!force && performance.now() < quotaClock.retryAt) return;
    if (force) quotaClock.retryAt = 0;
    const sent = Math.min(30, quotaClock.owed);
    const source = quotaClock.source;
    quotaClock.owed = Math.max(0, quotaClock.owed - sent);
    quotaClock.flushBusy = true;
    fetch(API + "/api/usage/time", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      credentials: "same-origin",
      keepalive: true,
      body: JSON.stringify({ seconds: Math.round(sent * 100) / 100, source }),
    }).then(async (res) => {
      let data = {};
      try { data = await res.json(); } catch (_) { /* non-JSON answer */ }
      quotaClock.flushBusy = false;
      quotaClock.retryAt = 0;
      if (res.status === 402) {
        quotaClock.owed = 0;
        if (data.quota) syncQuota(data.quota);
        if (data.seat_blocked || (data.quota && data.quota.seat_blocked)) {
          renderQuota(true);
          return;
        }
        quotaClock.remaining = 0;
        renderQuota(true);
        handleQuotaEmpty();
        return;
      }
      if (res.ok && data.quota) {
        syncQuota(data.quota);
      } else {
        quotaClock.owed += sent;
        quotaClock.retryAt = performance.now() + 5000;
        return;
      }
      if (quotaClock.owed >= 0.1 && (force || quotaClock.owed >= QUOTA_FLUSH_SECONDS)) {
        flushUsage(false);
      }
    }).catch(() => {
      quotaClock.flushBusy = false;
      quotaClock.owed += sent;
      quotaClock.retryAt = performance.now() + 5000;
    });
  }

  function quotaTick() {
    renderQuota(false);
  }

  function quotaAllowsUse() {
    const q = window.QUOTA;
    if (!q || q.unlimited) return true;
    if (q.seat_blocked) {
      announceQuotaOut();
      return false;
    }
    const left = Number(q.cards_left != null ? q.cards_left : q.remaining_cards) || 0;
    if (left > 0) return true;
    announceQuotaOut();
    return false;
  }

  function touchCentering() {
    if (!quotaAllowsUse()) return false;
    unlockAlarmAudio();
    quotaClock.centeringUntil = performance.now() + CENTERING_IDLE_MS;
    return true;
  }

  function beginCameraUse() {
    const q = window.QUOTA;
    if (q && q.guest && !q.unlimited) {
      const left = Number(q.cards_left != null ? q.cards_left : q.remaining_cards) || 0;
      if (left <= 0) {
        window.location.assign("/login?next=/grader");
        return false;
      }
    }
    if (!quotaAllowsUse()) return false;
    quotaClock.cameraActive = true;
    renderQuota(false);
    return true;
  }

  function endCameraUse() {
    if (!quotaClock.cameraActive) return;
    quotaClock.cameraActive = false;
    renderQuota(false);
    if (quotaClock.owed >= 0.1) flushUsage(false);
  }

  function setBusy(delta, label) {
    state.busy = Math.max(0, state.busy + delta);
    if (label) $("#busy-text").textContent = label;
    else if (state.busy === 0) $("#busy-text").textContent = "Analysing…";
    $("#busy").hidden = state.busy === 0;
  }

  async function postJSON(path, body) {
    const target = API + path;
    const grading = GRADING_PATHS.has(path);
    const loadStart = performance.now();
    let loadChargedHere = 0;
    if (grading) {
      if (quotaClock.gradingInflight === 0) {
        quotaClock.loadStart = loadStart;
        quotaClock.loadCharged = 0;
      }
      quotaClock.gradingInflight += 1;
    }
    try {
      // A phone on a slow link can stall an upload with no answer at all, which
      // would leave the busy overlay up for good; the wait is given a limit.
      const stop = new AbortController();
      const timer = setTimeout(() => stop.abort(), POST_TIMEOUT_MS);
      let res;
      try {
        res = await fetch(target, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
          signal: stop.signal,
        });
      } catch (e) {
        clearTimeout(timer);
        if (e && e.name === "AbortError") {
          throw new Error(`The request took too long. Try again, or use a smaller photo.`);
        }
        throw new Error("Cannot reach the card grader. Check your connection and try again.");
      }
      clearTimeout(timer);
      let data = {};
      try { data = await res.json(); } catch (_) { /* non-JSON error page */ }
      loadChargedHere = Number(data.charged_seconds) || 0;
      if (!res.ok || data.error) {
        const why = data.error || (res.status >= 500
          ? "Something went wrong. Try again. (code " + res.status + ")"
          : "Could not finish that. Try again. (code " + res.status + ")");
        const err = new Error(why);
        err.status = res.status;
        err.quota = data.quota || null;
        err.missingPhoto = !!data.missing_photo;
        if (res.status === 401 && data.signed_in === false) {
          window.location.assign(data.login || "/login");
        }
        throw err;
      }
      return data;
    } finally {
      if (grading) {
        quotaClock.loadCharged += loadChargedHere;
        quotaClock.gradingInflight = Math.max(0, quotaClock.gradingInflight - 1);
        if (quotaClock.gradingInflight === 0) {
          const wall = Math.max(0, (performance.now() - quotaClock.loadStart) / 1000);
          const extra = Math.max(0, wall - quotaClock.loadCharged);
          if (extra >= 0.05) {
            quotaClock.owed += extra;
            quotaClock.source = "load";
          }
          quotaClock.loadStart = 0;
          quotaClock.loadCharged = 0;
        }
      }
    }
  }

  // Send a grading request that names the kept photo when the picture has one.
  // A kept photo can be missing from the server that answers: each of the two
  // servers keeps its own copy, and a sync can take one away. Then the picture
  // goes up as bytes again, and the kept name the answer gives back is used.
  async function postPhotoJSON(path, photo, payload) {
    if (photo.savedName) {
      try {
        return await postJSON(path, Object.assign({}, payload, { photo: photo.savedName }));
      } catch (err) {
        if (!err.missingPhoto || !photo.url) throw err;
        photo.savedName = "";
      }
    }
    return await postJSON(path, Object.assign({}, payload, { image: photo.url }));
  }

  function getImg(url) {
    if (state.imgs.has(url)) return Promise.resolve(state.imgs.get(url));
    return new Promise((resolve, reject) => {
      const img = new Image();
      img.onload = () => { state.imgs.set(url, img); resolve(img); };
      img.onerror = () => reject(new Error("image failed to load"));
      img.src = url;
    });
  }

  /* ---------------------------------------------- client-side optical views */

  function lumaPlane(data, n) {
    const lum = new Float32Array(n);
    for (let p = 0, i = 0; p < n; p++, i += 4) {
      lum[p] = 0.299 * data[i] + 0.587 * data[i + 1] + 0.114 * data[i + 2];
    }
    return lum;
  }

  function boxBlur5(plane, w, h) {
    const tmp = new Float32Array(w * h);
    const blur = new Float32Array(w * h);
    for (let y = 0; y < h; y++) {
      const row = y * w;
      for (let x = 0; x < w; x++) {
        let sum = 0;
        let cnt = 0;
        const x0 = Math.max(0, x - 2);
        const x1 = Math.min(w - 1, x + 2);
        for (let k = x0; k <= x1; k++) { sum += plane[row + k]; cnt++; }
        tmp[row + x] = sum / cnt;
      }
    }
    for (let y = 0; y < h; y++) {
      const y0 = Math.max(0, y - 2);
      const y1 = Math.min(h - 1, y + 2);
      for (let x = 0; x < w; x++) {
        let sum = 0;
        let cnt = 0;
        for (let k = y0; k <= y1; k++) { sum += tmp[k * w + x]; cnt++; }
        blur[y * w + x] = sum / cnt;
      }
    }
    return blur;
  }

  function paintSurfaceRelief(data, w, h, n) {
    // Fast separable 5x5 box-blur high-pass monochrome surface relief
    const lum = lumaPlane(data, n);
    const blur = boxBlur5(lum, w, h);
    for (let p = 0, i = 0; p < n; p++, i += 4) {
      const hp = lum[p] - blur[p];
      const v = clamp(Math.round(128 + hp * 5.2 + (lum[p] - 128) * 0.22), 0, 255);
      data[i] = v;
      data[i + 1] = v;
      data[i + 2] = clamp(v + 4, 0, 255);
    }
  }

  function paintEdgeOverlay(data, w, h, n) {
    // Sobel edge-magnitude overlay for border nicks, chips & frame transitions
    const lum = lumaPlane(data, n);
    for (let y = 1; y < h - 1; y++) {
      const r0 = (y - 1) * w;
      const r1 = y * w;
      const r2 = (y + 1) * w;
      for (let x = 1; x < w - 1; x++) {
        const p = r1 + x;
        const gx =
          -lum[r0 + x - 1] + lum[r0 + x + 1] +
          -2 * lum[r1 + x - 1] + 2 * lum[r1 + x + 1] +
          -lum[r2 + x - 1] + lum[r2 + x + 1];
        const gy =
          -lum[r0 + x - 1] - 2 * lum[r0 + x] - lum[r0 + x + 1] +
          lum[r2 + x - 1] + 2 * lum[r2 + x] + lum[r2 + x + 1];
        const mag = Math.min(255, Math.hypot(gx, gy) * 0.65);
        const base = lum[p] * 0.22;
        const i = p * 4;
        data[i] = clamp(Math.round(base + mag * 0.95), 0, 255);
        data[i + 1] = clamp(Math.round(base + mag * 0.85), 0, 255);
        data[i + 2] = clamp(Math.round(base + mag * 0.55), 0, 255);
      }
    }
  }

  function cacheFilteredCanvas(key, canvas) {
    if (state.filterCache.size >= 16) {
      const oldest = state.filterCache.keys().next().value;
      state.filterCache.delete(oldest);
    }
    state.filterCache.set(key, canvas);
    return canvas;
  }

  function getFilteredSource(url, img, mode) {
    // The edge band is drawn over the photo itself, and the colour map is its
    // own overlay image from the server, so neither has a pixel pass here.
    if (!mode || mode === "true" || mode === "limbo" || mode === "colour") return img;
    const key = `${url}::${mode}`;
    if (state.filterCache.has(key)) return state.filterCache.get(key);

    const w = img.naturalWidth || img.width;
    const h = img.naturalHeight || img.height;
    const off = document.createElement("canvas");
    off.width = w;
    off.height = h;
    const octx = off.getContext("2d", { willReadFrequently: true });
    octx.drawImage(img, 0, 0, w, h);
    const imgData = octx.getImageData(0, 0, w, h);
    if (mode === "surface") paintSurfaceRelief(imgData.data, w, h, w * h);
    else if (mode === "edges") paintEdgeOverlay(imgData.data, w, h, w * h);
    octx.putImageData(imgData, 0, 0);
    return cacheFilteredCanvas(key, off);
  }

  function fitDims(w, h, maxSide, maxPixels = Infinity) {
    let k = Math.min(1, maxSide / Math.max(w, h));
    if (Number.isFinite(maxPixels) && w * h * k * k > maxPixels) {
      k *= Math.sqrt(maxPixels / (w * h * k * k));
    }
    return { w: Math.max(1, Math.round(w * k)), h: Math.max(1, Math.round(h * k)) };
  }

  function dataURLFromBlob(blob) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result || ""));
      reader.onerror = () => reject(new Error("that image could not be read"));
      reader.readAsDataURL(blob);
    });
  }

  function photoFromURL(url) {
    return new Promise((resolve, reject) => {
      const img = new Image();
      img.onload = () => resolve({
        url,
        w: img.naturalWidth || img.width,
        h: img.naturalHeight || img.height,
      });
      img.onerror = () => reject(new Error("that image could not be decoded"));
      img.src = url;
    });
  }

  // Only used when a photo cannot go up as-is: a small redraw starts as PNG,
  // a larger redraw or a frame copied from a camera starts as high-quality
  // JPEG, then the lower JPEG steps at full resolution. Every candidate is
  // checked against the payload cap.
  function encodeCanvas(c, pngFirst = true) {
    const steps = [];
    if (pngFirst && c.width * c.height <= MAX_PNG_PIXELS) {
      steps.push(() => c.toDataURL("image/png"));
    }
    if (pngFirst) steps.push(() => c.toDataURL("image/jpeg", 0.98));
    steps.push(() => c.toDataURL("image/jpeg", 0.95));
    steps.push(() => c.toDataURL("image/jpeg", 0.9));
    steps.push(() => c.toDataURL("image/jpeg", 0.8));
    let smallest = "";
    for (const step of steps) {
      const url = step();
      if (!SEND_AS_IS.test(url)) continue;
      if (url.length <= MAX_SEND_CHARS) return url;
      smallest = url;
    }
    if (smallest) return smallest;
    throw new Error("this photo could not be prepared for upload");
  }

  function redrawPhoto(img, srcW, srcH, maxPixels = Infinity, pngFirst = true) {
    const d = fitDims(srcW, srcH, MAX_SEND_SIDE, maxPixels);
    const c = document.createElement("canvas");
    c.width = d.w;
    c.height = d.h;
    const g = c.getContext("2d");
    if (!g) throw new Error("could not prepare that image");
    g.imageSmoothingEnabled = true;
    g.imageSmoothingQuality = "high";
    g.drawImage(img, 0, 0, d.w, d.h);
    let url = "";
    try {
      url = encodeCanvas(c, pngFirst);
    } finally {
      // Safari keeps canvas memory until the canvas is cleared.
      c.width = 0;
      c.height = 0;
    }
    return { url, w: d.w, h: d.h };
  }

  function photoFromFile(file) {
    return new Promise((resolve, reject) => {
      const url = URL.createObjectURL(file);
      const img = new Image();
      img.onload = async () => {
        const srcW = img.naturalWidth || img.width;
        const srcH = img.naturalHeight || img.height;
        URL.revokeObjectURL(url);
        try {
          // The file's own bytes go up untouched: a phone's camera JPEG arrives
          // at full resolution with no second round of compression.
          if (Math.max(srcW, srcH) <= MAX_SEND_SIDE) {
            const raw = await dataURLFromBlob(file).catch(() => "");
            if (SEND_AS_IS.test(raw) && raw.length <= MAX_SEND_CHARS) {
              resolve({ url: raw, w: srcW, h: srcH });
              return;
            }
          }
          resolve(redrawPhoto(img, srcW, srcH, MAX_CANVAS_PIXELS));
        } catch (err) {
          reject(err);
        }
      };
      img.onerror = () => { URL.revokeObjectURL(url); reject(new Error("that file is not an image")); };
      img.src = url;
    });
  }

  // Photos already kept in the signed-in account are used first: a picture
  // with the same SHA-256 bytes hash as a kept photo is not uploaded again.
  // The server's kept file name ends with the first 16 hex digits of that hash.
  function dataURLBytes(url) {
    const text = String(url || "");
    const comma = text.indexOf(",");
    if (comma < 0 || !/;base64/i.test(text.slice(0, comma))) return null;
    try {
      const bin = atob(text.slice(comma + 1));
      const bytes = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
      return bytes;
    } catch (_) {
      return null;
    }
  }

  async function photoHash(url) {
    try {
      if (!window.crypto || !crypto.subtle || typeof crypto.subtle.digest !== "function") return "";
      const bytes = dataURLBytes(url);
      if (!bytes) return "";
      const sum = await crypto.subtle.digest("SHA-256", bytes);
      return Array.from(new Uint8Array(sum), (b) => b.toString(16).padStart(2, "0"))
        .join("").slice(0, 16);
    } catch (_) {
      return "";
    }
  }

  async function accountPhotoHashes() {
    try {
      const res = await fetch(API + "/api/photos", {
        cache: "no-store",
        credentials: "same-origin",
      });
      if (!res.ok) return {};
      const data = await res.json();
      const map = {};
      for (const row of (data && Array.isArray(data.photos) ? data.photos : [])) {
        if (row && row.hash && row.name) map[String(row.hash)] = String(row.name);
      }
      return map;
    } catch (_) {
      return {};
    }
  }

  // Mark a local picture with the kept file name when its hash matches one
  // already in the account; otherwise it goes up as a new picture.
  async function useExistingPhoto(photo) {
    if (!photo || photo.savedName) return photo;
    const hash = await photoHash(photo.url);
    if (!hash) return photo;
    const known = await accountPhotoHashes();
    if (known[hash]) photo.savedName = known[hash];
    return photo;
  }

  /* ---------------------------------------------------------------- photos */

  // A new photo of a different card means the old card's answer goes: the name,
  // the year, the maker, the set and the number it filled in, and the prices and
  // population read for it. Without this, a photo of another card would show the
  // first card's information. The back of the same card keeps the front's answer,
  // so the answer is only dropped when a side that already holds a photo is
  // replaced.
  function forgetCard() {
    state.identify = null;
    state.group = newCardGroup();
    for (const sel of ["#card-number", "#card-year"]) {
      const el = $(sel);
      if (el) el.value = "";
    }
    for (const sel of ["#card-maker", "#card-set"]) {
      const el = $(sel);
      if (el) el.value = "";
    }
  }

  // No card is kept anywhere: a photo lives only on this page, and a reload
  // starts empty. Two places where an earlier build saved the card are cleared
  // here, so no photo of a card is left on the computer.
  try {
    sessionStorage.removeItem("grader.card.v1");
    sessionStorage.removeItem("grader.session.v1");
  } catch (_) { /* a browser without storage has nothing stored */ }
  try {
    if (window.indexedDB) indexedDB.deleteDatabase("carder.grader");
  } catch (_) { /* nothing to remove */ }

  async function loadFile(file, saved = null, savedPhoto = "", fromCamera = false, sample = false) {
    if (!file) return;
    if (window.QUOTA && window.QUOTA.seat_blocked) {
      announceQuotaOut();
      return;
    }
    if (window.QUOTA && window.QUOTA.guest && !window.QUOTA.unlimited
        && !saved && !sample) {
      const left = Number(window.QUOTA.cards_left != null
        ? window.QUOTA.cards_left : window.QUOTA.remaining_cards) || 0;
      if (left <= 0) {
        window.location.assign("/login?next=/grader");
        return;
      }
    }
    if (!file.type || !file.type.startsWith("image/")) {
      toast("That file is not an image.");
      return;
    }
    try {
      setBusy(1, "Preparing image…");
      const photo = await photoFromFile(file);
      if (sample) photo.sample = true;
      if (savedPhoto) photo.savedName = savedPhoto;
      else if (fromCamera) {
        // The same bytes as the last camera capture means the phone handed
        // back the photo it took before, not a new one.
        const hash = await photoHash(photo.url);
        if (hash && hash === state.lastCameraHash) {
          toast("The camera gave back the same photo from before. Take the photo again.");
          return;
        }
        if (hash) state.lastCameraHash = hash;
      } else if (!sample) {
        await useExistingPhoto(photo);
      }
      if (state.photos[state.side]) forgetCard();
      state.photos[state.side] = photo;
      state.results[state.side] = null;
      state.savedGrades = null;
      state.guideReq[state.side] = null;
      state.frames[state.side] = saved && saved.frame ? { ...saved.frame } : null;
      state.frameDirty[state.side] = !!(saved && saved.frame);
      state.growth[state.side] = 0;
      state.rawPeek = false;
      if (saved) {
        // A saved card asks for the outline request that placed its guide, so
        // the outline and the centering frame come back in the same place.
        state.edgeBase[state.side] = null;
        state.scaleShift[state.side] = zeroScale();
        const keepFrame = !!saved.frame;
        if (saved.quad) {
          const bow = Array.isArray(saved.bow) && saved.bow.length === 4 ? saved.bow : [0, 0, 0, 0];
          await analyze(state.side, saved.quad, keepFrame, saved.detect || null,
                        !!saved.exact, Number(saved.margin) || 0, false, false, bow);
        } else {
          await analyze(state.side, null, keepFrame);
        }
      } else if (!sample) {
        // Capture the four user-selected corners before any card measurement.
        // Applying the four points runs the first analysis.
        openCornerPicker();
      } else {
        await analyze(state.side);
      }
      if (sample) {
        beginOutlineMode();
        toast("Sample card in Adjust outline mode. It does not use your free card.");
      }
    } catch (err) {
      toast(err.message);
    } finally {
      setBusy(-1);
      syncEmpty();
    }
  }

  function quadMargin(edge, boundary) {
    if (!edge || !boundary || edge.length !== 4 || boundary.length !== 4) return 0;
    let total = 0;
    for (let i = 0; i < 4; i++) {
      const a = boundary[i];
      const b = boundary[(i + 1) % 4];
      const dx = b[0] - a[0];
      const dy = b[1] - a[1];
      const length = Math.hypot(dx, dy) || 1;
      const p = edge[i];
      total += Math.abs((p[0] - a[0]) * dy - (p[1] - a[1]) * dx) / length;
    }
    return Math.round((total / 4) * 10) / 10;
  }

  // How far the perimeter may be scaled by hand, in photo pixels.
  const SCALE_MAX = 60;

  // The perimeter scaled by width and length, like the bow marks: the card is
  // stretched about its own centre along its own two axes. A value of 5 pushes
  // each side out by 5 photo pixels on that axis, so the card grows by 10.
  function scaledQuad(quad, width, length) {
    if (!quad || quad.length !== 4) return quad;
    const w = Number(width) || 0;
    const l = Number(length) || 0;
    if (!w && !l) return quad;
    const p = quad.map((pt) => [Number(pt[0]), Number(pt[1])]);
    const cx = p.reduce((sum, pt) => sum + pt[0], 0) / 4;
    const cy = p.reduce((sum, pt) => sum + pt[1], 0) / 4;
    const across = [p[1][0] - p[0][0], p[1][1] - p[0][1]];
    const down = [p[2][0] - p[1][0], p[2][1] - p[1][1]];
    const spanX = Math.hypot(across[0], across[1]) || 1;
    const spanY = Math.hypot(down[0], down[1]) || 1;
    const ux = across[0] / spanX;
    const uy = across[1] / spanX;
    const vx = down[0] / spanY;
    const vy = down[1] / spanY;
    const growX = 1 + w / (spanX / 2);
    const growY = 1 + l / (spanY / 2);
    return p.map(([x, y]) => {
      const dx = x - cx;
      const dy = y - cy;
      const a = dx * ux + dy * uy;
      const b = dx * vx + dy * vy;
      const ax = a * growX;
      const by = b * growY;
      return [cx + ax * ux + by * vx, cy + ax * uy + by * vy];
    });
  }

  function zeroScale() {
    return { width: 0, length: 0 };
  }

  // The guide outline in hand: the detected edge, scaled on width and length.
  function guideQuad(base, side) {
    const scale = state.scaleShift[side] || zeroScale();
    return scaledQuad(base, scale.width, scale.length);
  }

  /* ------------------------------------------------- year, maker and set */

  // A collector knows the year printed on the card, its maker and its set. The
  // page asks for those three and looks nothing up: what is typed is what is
  // used, for the printed border and for the centering frame.

  function fillSelect(el, rows, placeholder) {
    if (!el) return;
    const keep = el.value;
    el.textContent = "";
    const first = document.createElement("option");
    first.value = "";
    first.textContent = placeholder;
    el.appendChild(first);
    for (const row of rows) {
      const opt = document.createElement("option");
      opt.value = row.value;
      opt.textContent = row.label;
      if (row.game) opt.dataset.game = row.game;
      if (row.name) opt.dataset.name = row.name;
      el.appendChild(opt);
    }
    el.value = rows.some((r) => r.value === keep) ? keep : "";
  }

  // Makers a collector can meet, so the maker is one pick and not a typing test.
  const MAKERS = [
    "Bowman", "Donruss", "Fleer", "Konami", "Leaf", "Panini", "Pokémon",
    "Score", "Skybox", "Topps", "Upper Deck", "Wizards of the Coast",
  ];

  // Every year a card can carry, and the sports season that is printed across
  // two years ("1986-87"). A sports season starts on any year, so both spellings
  // are offered for every year
  // from the start of the catalog to this one, and either is accepted.
  const FIRST_YEAR = 1900;

  function fillYearOptions() {
    const list = $("#year-list");
    if (!list) return;
    const now = new Date().getFullYear();
    list.textContent = "";
    for (let year = now; year >= FIRST_YEAR; year--) {
      for (const value of [String(year), `${year}-${String((year + 1) % 100).padStart(2, "0")}`]) {
        const opt = document.createElement("option");
        opt.value = value;
        list.appendChild(opt);
      }
    }
  }

  function fillMakerOptions() {
    const makers = [...MAKERS].sort((a, b) => a.localeCompare(b));
    fillSelect($("#card-maker"), makers.map((m) => ({ value: m, label: m })), "Any");
  }

  function syncSportField() {
    const field = $("#sport-field");
    if (!field) return;
    const on = state.game === "sports";
    field.hidden = !on;
    const sport = $("#card-sport");
    if (!on && sport) sport.value = "";
  }

  function syncCategoryField() {
    const field = $("#card-category");
    if (!field) return;
    let category = "";
    if (state.game === "sports") category = "sports";
    else if (["tcg", "pokemon", "magic", "onepiece"].indexOf(state.game) !== -1) category = "tcg";
    else if (state.game === "other") category = "other";
    field.value = category;
  }

  // The set and number name the card for the border catalog: the listed printed
  // border then places the centering frame, and a disagreement is reported.
  function cardRef() {
    const setField = $("#card-set");
    const numberField = $("#card-number");
    const set = String((setField && setField.value) || "").trim();
    const number = String((numberField && numberField.value) || "").trim();
    if (!set && !number) return null;
    return { set, number };
  }

  // A card info box on the page, when this page has it.
  function inputText(selector) {
    const el = $(selector);
    return el ? String(el.value || "").trim() : "";
  }

  function analyzePayload(side, quad, exactQuad, outlineMarginPx, bow, detectMode) {
    const payload = { side, game: state.game, corner_shape: state.cornerShape === "square" ? "square" : "rounded" };
    const listed = cardRef();
    if (listed) payload.card = listed;
    if (quad) payload.quad = quad;
    if (quad && exactQuad) payload.exact_quad = true;
    if (quad && outlineMarginPx > 0) payload.outline_margin_px = outlineMarginPx;
    if (quad) {
      // The bow in hand while editing, else the one the outline was applied with.
      const sentBow = bow !== undefined
        ? bow
        : state.outline && state.bowDraft
          ? state.bowDraft
          : (state.results[side] && state.results[side].outline_bow) || null;
      if (sentBow && sentBow.some((value) => Math.abs(value) >= 0.05)) {
        payload.bow = sentBow.map((value) => Math.round(value * 10) / 10);
      }
    }
    const ign = state.ignored[side] || [];
    if (ign.length) payload.ignore = ign.map((p) => [p.x, p.y, p.r]);
    if (detectMode) payload.detect = detectMode;
    return payload;
  }

  function applyEdgeBase(side, res, quad) {
    // A fresh automatic outline starts the four sides at zero.
    state.growth[side] = quadMargin(res.edge_quad, res.quad);
    if (!quad) {
      state.edgeBase[side] = (res.edge_quad || res.quad || []).map((p) => [Number(p[0]), Number(p[1])]);
      state.scaleShift[side] = zeroScale();
    } else if (!state.edgeBase[side]) {
      state.edgeBase[side] = (res.edge_quad || res.quad || []).map((p) => [Number(p[0]), Number(p[1])]);
      state.scaleShift[side] = state.scaleShift[side] || zeroScale();
    }
  }

  function applyAnalyzeFrame(side, res, quad, prevFrame) {
    applyEdgeBase(side, res, quad);
    if (prevFrame) {
      state.frames[side] = prevFrame;
      return;
    }
    state.frames[side] = {
      left: Number(res.frame.left),
      right: Number(res.frame.right),
      top: Number(res.frame.top),
      bottom: Number(res.frame.bottom),
    };
    state.frameDirty[side] = false;
  }

  function applyOutlineMode(res, keepOutline) {
    if (keepOutline) {
      state.outline = true;
      state.selectedOutlineEdge = null;
      enterOutline(res, res.quad);
      return;
    }
    state.outline = false;
    state.outlineGrasped = false;
    state.selectedOutlineEdge = null;
    state.draftQuad = null;
    state.bowDraft = null;
  }

  async function analyze(side, quad, preserveFrame = false, detectMode = null, exactQuad = false,
                         outlineMarginPx = 0, preserveView = false, preserveOutlineMode = false,
                         bow = undefined) {
    const photo = state.photos[side];
    if (!photo) return false;
    const keepOutline = preserveOutlineMode && state.outline;
    const prevFrame = preserveFrame && state.frameDirty[side] && state.frames[side]
      ? { ...state.frames[side] }
      : null;

    let ok = false;
    const seq = (state.analyzeSeq[side] = (state.analyzeSeq[side] || 0) + 1);
    setBusy(1, "Measuring the card…");
    try {
      const placed = Array.isArray(quad) && quad.length === 4;
      const payload = analyzePayload(side, quad, exactQuad, outlineMarginPx, bow, detectMode);
      const res = await postPhotoJSON("/api/analyze", photo, payload);
      // A newer photo or analysis on this side makes this answer old.
      if (state.analyzeSeq[side] !== seq || state.photos[side] !== photo) return false;
      if (res.quota) syncQuota(res.quota);
      if (res.photo && photo) photo.savedName = res.photo;
      state.results[side] = res;
      state.guideReq[side] = {
        quad: placed ? quad.map((p) => [Number(p[0]), Number(p[1])]) : null,
        exact: placed && !!exactQuad,
        detect: placed && detectMode === "surface" ? "surface" : null,
        margin: placed && outlineMarginPx > 0 ? outlineMarginPx : 0,
        bow: payload.bow ? payload.bow.slice() : null,
      };
      // The card and its set decide the game without a selector first.
      if (res.game && res.game !== state.game) {
        state.game = res.game;
        syncSportField();
        syncCategoryField();
      }
      // The photo decides the corner shape: round corners show measured arcs,
      // square corners have none, whatever game the card belongs to.
      if (res.corner_shape === "square" || res.corner_shape === "rounded") {
        state.cornerShape = res.corner_shape === "square" ? "square" : "round";
        const shapeSel = $("#corner-shape");
        if (shapeSel) shapeSel.value = state.cornerShape;
      }
      applyAnalyzeFrame(side, res, quad, prevFrame);
      applyOutlineMode(res, keepOutline);
      state.focusTarget = null;
      if (!state.selected) state.selected = { kind: "line", id: "left" };
      if (state.side === side && !preserveView) {
        state.view = { z: 1, x: 0.5, y: 0.5 };
        $("#zlabel").textContent = "1×";
      }
      updateTabs();
      syncEmpty();
      syncChrome();
      draw();
      renderPanel();
      scheduleGrade(0);
      ok = true;
    } catch (err) {
      if (err.quota) syncQuota(err.quota);
      if (state.analyzeSeq[side] === seq && state.photos[side] === photo) toast(err.message);
    } finally {
      setBusy(-1);
      syncEmpty();
    }
    return ok;
  }

  /* --------------------------------------------------------------- grading */

  function scheduleGrade(delay = 180) {
    clearTimeout(state.gradeTimer);
    state.gradeTimer = setTimeout(requestGrade, delay);
  }

  async function requestGrade() {
    const sides = {};
    for (const side of ["front", "back"]) {
      const res = state.results[side];
      if (!res || !state.frames[side]) continue;
      sides[side] = {
        rect: res.rect,
        frame: state.frames[side],
        metrics: res.metrics,
        source_scale: res.source_scale,
        measurable: res.measurable !== false,
        centering_measured: res.centering_measured !== false,
        outline_reliable: res.outline_reliable !== false,
        border_tilt: res.border_tilt || null,
        provisional: res.provisional || null,
      };
    }
    if (!Object.keys(sides).length) return;
    try {
      const g = await postJSON("/api/grade", {
        game: state.game,
        card: cardRef(),
        scale: state.scale,
        sides,
      });
      if (g.quota) syncQuota(g.quota);
      state.grades = g;
      syncMobileBar();
      renderPanel();
      if (typeof window.cgNoteGradedCard === "function") window.cgNoteGradedCard(state.group);
    } catch (err) {
      if (err.quota) syncQuota(err.quota);
      toast(err.message);
    }
  }

  /* ------------------------------------------------------------------ view */

  function currentSize() {
    const res = state.results[state.side];
    if (!res) return null;
    return (state.outline || state.rawPeek || state.filter === "limbo")
      ? { w: res.source.w, h: res.source.h }
      : { w: res.rect.w, h: res.rect.h };
  }

  function layout() {
    const size = currentSize();
    if (!size) return null;
    const cw = canvas.clientWidth || 1;
    const ch = canvas.clientHeight || 1;
    // The outline tool leaves room round the card for the tilt and grow
    // handles and the edge bars, so they stay inside the stage. The bottom and
    // right also keep room for the measured size bars.
    const room = Math.min(state.outline ? METRIC_OUTLINE_ROOM_PX : METRIC_ROOM_PX,
      Math.min(cw, ch) * 0.18);
    const usableW = Math.max(1, cw - room * 2);
    const usableH = Math.max(1, ch - room * 2);
    const pad = state.outline ? 0.84 : (state.rawPeek || state.filter === "limbo") ? 0.96 : 0.99;
    const fit = Math.min(usableW / size.w, usableH / size.h) * pad;
    const s = fit * state.view.z;
    const tx = cw / 2 - state.view.x * size.w * s;
    const ty = ch / 2 - state.view.y * size.h * s;
    return { w: size.w, h: size.h, cw, ch, s, tx, ty, fit };
  }

  function screenToImage(px, py, L) {
    return { x: (px - L.tx) / L.s, y: (py - L.ty) / L.s };
  }

  // A flagged pixel is a third of a screen pixel wide at fit zoom, so an
  // exclude click snaps to the nearest one inside the reach instead of
  // relying on the pointer landing on it.
  async function pixelHit(res, x, y, reach) {
    if (!res.pixels) return null;
    let img;
    try { img = await getImg(res.pixels); } catch (_) { return null; }
    if (!state.pixMap || state.pixMap.src !== res.pixels) {
      const c = document.createElement("canvas");
      c.width = img.naturalWidth || img.width;
      c.height = img.naturalHeight || img.height;
      const g = c.getContext("2d", { willReadFrequently: true });
      g.drawImage(img, 0, 0);
      state.pixMap = {
        src: res.pixels,
        w: c.width,
        h: c.height,
        data: g.getImageData(0, 0, c.width, c.height).data,
      };
    }
    const pm = state.pixMap;
    const r = Math.max(1, Math.ceil(reach));
    let best = null;
    let bestD = Infinity;
    const y0 = Math.max(0, Math.round(y) - r);
    const y1 = Math.min(pm.h - 1, Math.round(y) + r);
    const x0 = Math.max(0, Math.round(x) - r);
    const x1 = Math.min(pm.w - 1, Math.round(x) + r);
    for (let yy = y0; yy <= y1; yy++) {
      for (let xx = x0; xx <= x1; xx++) {
        if (pm.data[(yy * pm.w + xx) * 4 + 3] > 0) {
          const d2 = (xx - x) * (xx - x) + (yy - y) * (yy - y);
          if (d2 < bestD) { bestD = d2; best = { x: xx, y: yy }; }
        }
      }
    }
    return best;
  }

  function updateZLabel() {
    $("#zlabel").textContent = (state.view.z < 10 ? state.view.z.toFixed(1) : state.view.z.toFixed(0)) + "×";
    syncCanvasTouch();
    syncFitButton();
  }

  // True when the page itself scrolls: on a phone or a narrow window the grader
  // is one tall column, so the wheel and a one-finger drag must scroll the page
  // instead of being caught by the canvas.
  function pageScrolls() {
    if (getComputedStyle(document.body).overflowY === "hidden") return false;
    const de = document.documentElement;
    return de.scrollHeight > de.clientHeight + 1;
  }

  // True while a guide line, corner or the centre handle is in hand.
  function guideDragActive() {
    const drag = state.drag;
    return !!drag && (drag.kind === "line" || drag.kind === "center" || drag.kind === "corner");
  }

  // At the fit view the card is fully shown and there is nothing to pan, so a
  // finger drag across the canvas scrolls the page. When the stage is zoomed
  // in or a handle is being dragged, the canvas keeps the gesture.
  function syncCanvasTouch() {
    const held = state.view.z > 1.001 || state.outline || state.rawPeek || state.excludePick
      || guideDragActive();
    canvas.style.touchAction = held ? "none" : "pan-y";
  }

  // The control that stays on the canvas while the view is zoomed in, so the
  // whole card is one press away even when the toolbar is off screen.
  function syncFitButton() {
    const btn = $("#btn-canvas-fit");
    if (!btn) return;
    btn.hidden = !(state.view.z > 1.001);
  }

  function fitView() {
    state.view = { z: 1, x: 0.5, y: 0.5 };
    updateZLabel();
    draw();
  }

  function setZoom(z) {
    state.view.z = clamp(z, 1, MAX_ZOOM);
    updateZLabel();
    draw();
  }

  function zoomAt(factor, px, py) {
    const L = layout();
    if (!L) return;
    const u = screenToImage(px, py, L);
    const z = clamp(state.view.z * factor, 1, MAX_ZOOM);
    if (z === state.view.z) return;
    const s = (L.s / state.view.z) * z;
    state.view.z = z;
    state.view.x = clamp((L.cw / 2 + u.x * s - px) / (L.w * s), 0, 1);
    state.view.y = clamp((L.ch / 2 + u.y * s - py) / (L.h * s), 0, 1);
    updateZLabel();
    draw();
  }

  function jumpTo(fx, fy, z) {
    if (state.rawPeek) {
      state.rawPeek = false;
      syncChrome();
    }
    state.view = { z: z || 4, x: clamp(fx, 0, 1), y: clamp(fy, 0, 1) };
    updateZLabel();
    draw();
  }

  function triggerFocusTarget(box, labelText, color = "#38bdf8") {
    if (!box || box.length < 4) return;
    state.focusTarget = {
      box,
      label: labelText || "",
      color,
      start: performance.now(),
      until: performance.now() + 2600,
    };
    cancelAnimationFrame(state.focusRaf);
    const tick = () => {
      if (!state.focusTarget || performance.now() >= state.focusTarget.until) {
        state.focusTarget = null;
        draw();
        return;
      }
      draw();
      state.focusRaf = requestAnimationFrame(tick);
    };
    state.focusRaf = requestAnimationFrame(tick);
  }

  function findingColor(f) {
    if (!f) return "#38bdf8";
    if (f.kind === "corner" || f.kind === "crease") return "#fb7185";
    if (f.kind === "edge") return "#f59e0b";
    if (f.kind === "fish_eye") return "#2dd4bf";
    if (f.kind === "spot" || f.kind === "scuff" || f.kind === "fade") return "#a78bfa";
    return "#38bdf8";
  }

  function focusFinding(index) {
    const res = state.results[state.side];
    if (!res || !Array.isArray(res.findings)) return;
    const f = res.findings[index];
    if (!f || !Array.isArray(f.box) || f.box.length !== 4) return;
    if (state.outline) return;
    state.rawPeek = false;
    syncChrome();
    const [bx, by, bw, bh] = f.box;
    const W = res.rect.w;
    const H = res.rect.h;
    const fx = clamp((bx + bw / 2) / W, 0, 1);
    const fy = clamp((by + bh / 2) / H, 0, 1);
    const cw = canvas.clientWidth || 800;
    const ch = canvas.clientHeight || 600;
    const fit = Math.min(cw / W, ch / H) * 0.975;
    const span = Math.max(bw, bh, 70);
    const z = clamp(Math.min(cw, ch) / (span * 3.4 * fit), 2.2, GRADE_ZOOM);
    jumpTo(fx, fy, z);
    triggerFocusTarget(f.box, `${f.label}${f.detail ? " · " + f.detail : ""}`, findingColor(f));
  }

  // The stage holds the unwarped photo in the outline, raw and edge band views.
  function photoSpace() {
    return !!(state.outline || state.rawPeek || state.filter === "limbo");
  }

  function jumpToCorner(id) {
    const res = state.results[state.side];
    if (!res) return;
    let fx = id === "tl" || id === "bl" ? 0.09 : 0.91;
    let fy = id === "tl" || id === "tr" ? 0.07 : 0.93;
    const photo = photoSpace();
    if (photo && res.edge_quad && res.edge_quad.length === 4) {
      // The corner sits where the card quad puts it, not at a fixed fraction of
      // the photo, and the aim moves a little inside so the band shows with it.
      const i = { tl: 0, tr: 1, br: 2, bl: 3 }[id];
      const cx = res.edge_quad.reduce((sum, p) => sum + p[0], 0) / 4;
      const cy = res.edge_quad.reduce((sum, p) => sum + p[1], 0) / 4;
      const p = res.edge_quad[i];
      fx = (p[0] + (cx - p[0]) * 0.1) / res.source.w;
      fy = (p[1] + (cy - p[1]) * 0.1) / res.source.h;
    }
    jumpTo(fx, fy, 4.5);
    const zbox = res.zones && res.zones.corners && res.zones.corners[id];
    if (zbox && !photo) triggerFocusTarget(zbox, `${id.toUpperCase()} corner zone`, "#38bdf8");
  }

  function jumpToEdge(id) {
    const res = state.results[state.side];
    if (!res) return;
    const map = { top: [0.5, 0.06], bottom: [0.5, 0.94], left: [0.07, 0.5], right: [0.93, 0.5] };
    let [fx, fy] = map[id] || [0.5, 0.5];
    const photo = photoSpace();
    if (photo && res.edge_quad && res.edge_quad.length === 4) {
      const ends = { top: [0, 1], right: [1, 2], bottom: [2, 3], left: [3, 0] }[id];
      if (ends) {
        const a = res.edge_quad[ends[0]];
        const b = res.edge_quad[ends[1]];
        const cx = res.edge_quad.reduce((sum, p) => sum + p[0], 0) / 4;
        const cy = res.edge_quad.reduce((sum, p) => sum + p[1], 0) / 4;
        const mx = (a[0] + b[0]) / 2;
        const my = (a[1] + b[1]) / 2;
        fx = (mx + (cx - mx) * 0.18) / res.source.w;
        fy = (my + (cy - my) * 0.18) / res.source.h;
      }
    }
    jumpTo(fx, fy, 4);
    const zbox = res.zones && res.zones.edges && res.zones.edges[id];
    if (zbox && !photo) triggerFocusTarget(zbox, `${id} edge band`, "#f59e0b");
  }

  /* ------------------------------------------------------------------ draw */

  function label(text, x, y, color, align) {
    ctx.save();
    ctx.font = "600 10.5px 'JetBrains Mono', ui-monospace, SFMono-Regular, Menlo, monospace";
    ctx.textAlign = align || "left";
    ctx.textBaseline = "middle";
    const w = ctx.measureText(text).width;
    let bx = x;
    if (align === "right") bx = x - w - 8;
    else if (align === "center") bx = x - w / 2 - 4;
    ctx.fillStyle = "rgba(8, 9, 12, 0.86)";
    roundRect(bx - 5, y - 9, w + 10, 18, 4);
    ctx.fill();
    ctx.strokeStyle = "rgba(255, 255, 255, 0.12)";
    ctx.lineWidth = 1;
    ctx.stroke();
    ctx.fillStyle = color;
    ctx.fillText(text, bx, y + 0.5);
    ctx.restore();
  }

  function outlineDimensions(quad) {
    const distance = (a, b) => Math.hypot(b[0] - a[0], b[1] - a[1]);
    return {
      width: (distance(quad[0], quad[1]) + distance(quad[3], quad[2])) / 2,
      height: (distance(quad[1], quad[2]) + distance(quad[3], quad[0])) / 2,
    };
  }

  // The card's own corners: the refined card edge, else the outline in hand.
  function cardCorners(res) {
    return (res && res.edge_quad && res.edge_quad.length === 4) ? res.edge_quad : (res && res.quad);
  }

  function quadCentre(q) {
    return [
      (q[0][0] + q[1][0] + q[2][0] + q[3][0]) / 4,
      (q[0][1] + q[1][1] + q[2][1] + q[3][1]) / 4,
    ];
  }

  // The measured card outline for the size bars: the guide in hand while the
  // outline is adjusted, else the card edge found in the photo. The normal
  // grade view shows the rectified card, so its measured ratio still comes from
  // the photo outline, not from the fixed 1080 x 1512 rectified image.
  function metricQuad(res) {
    if (state.outline && state.draftQuad && state.draftQuad.length === 4) return state.draftQuad;
    if (state.rawPeek) return res.quad || cardCorners(res);
    return cardCorners(res) || res.quad;
  }

  function metricScreenQuad(res, L) {
    if (state.outline || state.rawPeek || state.filter === "limbo") {
      const q = state.outline
        ? (state.draftQuad || res.quad)
        : (state.rawPeek ? res.quad : (res.edge_quad || res.quad));
      if (!q || q.length !== 4) return null;
      return q.map(([x, y]) => ({ x: L.tx + x * L.s, y: L.ty + y * L.s }));
    }
    return [
      { x: L.tx, y: L.ty },
      { x: L.tx + L.w * L.s, y: L.ty },
      { x: L.tx + L.w * L.s, y: L.ty + L.h * L.s },
      { x: L.tx, y: L.ty + L.h * L.s },
    ];
  }

  function metricNormal(a, b, cx, cy) {
    const dx = b.x - a.x;
    const dy = b.y - a.y;
    const len = Math.hypot(dx, dy) || 1;
    let nx = dy / len;
    let ny = -dx / len;
    if (((a.x + b.x) / 2 - cx) * nx + ((a.y + b.y) / 2 - cy) * ny < 0) {
      nx = -nx;
      ny = -ny;
    }
    return { x: nx, y: ny };
  }

  function metricLabelRotated(text, x, y, color) {
    ctx.save();
    ctx.translate(x, y);
    ctx.rotate(-Math.PI / 2);
    ctx.font = "600 10.5px 'JetBrains Mono', ui-monospace, SFMono-Regular, Menlo, monospace";
    ctx.textAlign = "left";
    ctx.textBaseline = "middle";
    const w = ctx.measureText(text).width;
    const bx = -w / 2 - 4;
    const by = -9;
    ctx.fillStyle = "rgba(8, 9, 12, 0.86)";
    roundRect(bx - 5, by, w + 10, 18, 4);
    ctx.fill();
    ctx.strokeStyle = "rgba(255, 255, 255, 0.12)";
    ctx.lineWidth = 1;
    ctx.stroke();
    ctx.fillStyle = color;
    ctx.fillText(text, -w / 2, 0.5);
    ctx.restore();
  }

  function paintMetricBar(a, b, n, gap, text, color, totalIn, rotated) {
    const ax = a.x + n.x * gap;
    const ay = a.y + n.y * gap;
    const bx = b.x + n.x * gap;
    const by = b.y + n.y * gap;
    const dx = bx - ax;
    const dy = by - ay;
    ctx.save();
    // Extension lines from the card corners to the measured bar.
    ctx.strokeStyle = color;
    ctx.globalAlpha = 0.5;
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(a.x + n.x * 4, a.y + n.y * 4);
    ctx.lineTo(ax + n.x * 4, ay + n.y * 4);
    ctx.moveTo(b.x + n.x * 4, b.y + n.y * 4);
    ctx.lineTo(bx + n.x * 4, by + n.y * 4);
    ctx.stroke();
    // Main measured bar with a dark backing so it reads on any photo.
    ctx.globalAlpha = 1;
    ctx.lineCap = "round";
    ctx.beginPath();
    ctx.moveTo(ax, ay);
    ctx.lineTo(bx, by);
    ctx.strokeStyle = "rgba(8, 9, 12, 0.82)";
    ctx.lineWidth = 5;
    ctx.stroke();
    ctx.strokeStyle = color;
    ctx.lineWidth = 2;
    ctx.stroke();
    // Half-inch ticks, whole-inch ticks longer, and end caps.
    const steps = Math.max(1, Math.round(totalIn * 2));
    for (let i = 0; i <= steps; i++) {
      const inch = i / 2;
      const t = clamp(inch / totalIn, 0, 1);
      const px = ax + dx * t;
      const py = ay + dy * t;
      const whole = Math.abs(inch - Math.round(inch)) < 1e-6;
      const half = i === 0 || i === steps ? 7 : (whole ? 5.5 : 3.5);
      ctx.beginPath();
      ctx.moveTo(px - n.x * half, py - n.y * half);
      ctx.lineTo(px + n.x * half, py + n.y * half);
      ctx.strokeStyle = "rgba(8, 9, 12, 0.82)";
      ctx.lineWidth = 4;
      ctx.stroke();
      ctx.strokeStyle = color;
      ctx.lineWidth = whole || i === 0 || i === steps ? 1.8 : 1.2;
      ctx.stroke();
    }
    ctx.restore();
    const mx = (ax + bx) / 2;
    const my = (ay + by) / 2;
    if (rotated) {
      metricLabelRotated(text, mx + n.x * 12, my + n.y * 12, color);
    } else {
      const lx = clamp(mx, 96, Math.max(96, (canvas.clientWidth || 0) - 96));
      label(text, lx, my + n.y * 14, color, "center");
    }
  }

  // Two measured bars: width under the card and height on its right. The width
  // sets the scale to 2.5 in; the height shows whether the outline is the
  // proper 3.5 in. Green means proper, amber means check the outline.
  function paintCardMetrics(res, L) {
    const pts = metricScreenQuad(res, L);
    const q = metricQuad(res);
    if (!pts || pts.length !== 4 || !q || q.length !== 4) return;
    const dim = outlineDimensions(q);
    if (!(dim.width > 0 && dim.height > 0)) return;
    const aspect = dim.height / dim.width;
    const error = Math.abs(aspect / CARD_ASPECT - 1);
    const proper = error <= CARD_ASPECT_TOL;
    const heightIn = CARD_WIDTH_IN * aspect;
    const heightMm = heightIn * (CARD_HEIGHT_MM / CARD_HEIGHT_IN);
    const color = proper ? "#4ade80" : "#fbbf24";
    const widthText = proper
      ? "W 2.50 in · 63.5 mm · proper"
      : "W 2.50 in · 63.5 mm";
    const heightText = proper
      ? "H 3.50 in · 88.9 mm · proper"
      : `H ${heightIn.toFixed(2)} in · ${heightMm.toFixed(1)} mm · check`;
    const cx = (pts[0].x + pts[1].x + pts[2].x + pts[3].x) / 4;
    const cy = (pts[0].y + pts[1].y + pts[2].y + pts[3].y) / 4;
    const gap = state.outline ? 56 : 18;
    // Bottom edge: BL -> BR, with the bar outside the bottom.
    const bottomA = pts[3];
    const bottomB = pts[2];
    paintMetricBar(bottomA, bottomB, metricNormal(bottomA, bottomB, cx, cy),
      gap, widthText, color, CARD_WIDTH_IN, false);
    // Right edge: TR -> BR, with the bar outside the right side.
    const rightA = pts[1];
    const rightB = pts[2];
    paintMetricBar(rightA, rightB, metricNormal(rightA, rightB, cx, cy),
      gap, heightText, color, CARD_HEIGHT_IN, true);
  }

  function rotateQuad(start, centre, delta) {
    const cos = Math.cos(delta);
    const sin = Math.sin(delta);
    return start.map(([x, y]) => {
      const dx = x - centre[0];
      const dy = y - centre[1];
      return [centre[0] + dx * cos - dy * sin, centre[1] + dx * sin + dy * cos];
    });
  }

  // The outline is the same as the card edge when every corner sits on its
  // card corner and no side is bowed. "The same" is the server's own rounding
  // (0.01 photo px), so the green state always means the outline really is the
  // outline found on the card corners, at any zoom.
  function outlineOnCard(res) {
    const target = cardCorners(res);
    const q = state.draftQuad;
    if (!target || !q || q.length !== 4) return false;
    const straight = (state.bowDraft || [0, 0, 0, 0]).every((b) => Math.abs(b) <= 0.5);
    return straight && q.every((p, i) => Math.hypot(p[0] - target[i][0], p[1] - target[i][1]) <= 0.05);
  }

  // The outline turns green (grasped) only when it is the same as the card
  // edge: see outlineOnCard. Nothing snaps and nothing is pulled in when the
  // arrows, a button or the pointer bring a corner near a card corner.
  function updateGrasp(res) {
    const was = state.outlineGrasped;
    state.outlineGrasped = outlineOnCard(res);
    if (state.outlineGrasped !== was) syncChrome();
  }

  // Start adjusting the outline from `start` (the edge line in the edge band
  // view, else the perimeter outline) and the bow the tool found.
  function enterOutline(res, start) {
    state.draftQuad = start.map((p) => [p[0], p[1]]);
    state.bowDraft = (res.outline_bow || [0, 0, 0, 0]).slice();
    state.outlineGrasped = outlineOnCard(res);
  }

  // The four perimeter sides as they are drawn and dragged: each is the arc
  // through its corners whose middle sits `bow` photo pixels off the chord,
  // positive away from the card. Returned in screen space for the canvas.
  function outlineSides(quad, L, bowOverride = null) {
    const bow = bowOverride || state.bowDraft || [0, 0, 0, 0];
    const cx = (quad[0][0] + quad[1][0] + quad[2][0] + quad[3][0]) / 4;
    const cy = (quad[0][1] + quad[1][1] + quad[2][1] + quad[3][1]) / 4;
    return quad.map((a, i) => {
      const b = quad[(i + 1) % 4];
      const dx = b[0] - a[0];
      const dy = b[1] - a[1];
      const length = Math.hypot(dx, dy) || 1;
      let nx = dy / length;
      let ny = -dx / length;
      const mx = (a[0] + b[0]) / 2;
      const my = (a[1] + b[1]) / 2;
      if ((mx - cx) * nx + (my - cy) * ny < 0) { nx = -nx; ny = -ny; }
      const midX = L.tx + mx * L.s;
      const midY = L.ty + my * L.s;
      const sag = (bow[i] || 0) * L.s;
      return {
        mx: midX,
        my: midY,
        nx,
        ny,
        sag,
        px: midX + nx * sag,
        py: midY + ny * sag,
        qx: midX + nx * sag * 2,
        qy: midY + ny * sag * 2,
      };
    });
  }

  function traceSides(pts, sides) {
    ctx.moveTo(pts[0].x, pts[0].y);
    for (let i = 0; i < 4; i++) {
      const side = sides[i];
      ctx.quadraticCurveTo(side.qx, side.qy, pts[(i + 1) % 4].x, pts[(i + 1) % 4].y);
    }
    ctx.closePath();
  }

  function roundRect(x, y, w, h, r) {
    ctx.beginPath();
    ctx.moveTo(x + r, y);
    ctx.arcTo(x + w, y, x + w, y + h, r);
    ctx.arcTo(x + w, y + h, x, y + h, r);
    ctx.arcTo(x, y + h, x, y, r);
    ctx.arcTo(x, y, x + w, y, r);
    ctx.closePath();
  }

  async function draw() {
    syncOutlineDpad();
    const token = ++state.drawToken;
    const dpr = Math.min(window.devicePixelRatio || 1, 2.5);
    const cw = canvas.clientWidth || 1;
    const ch = canvas.clientHeight || 1;
    if (canvas.width !== Math.round(cw * dpr) || canvas.height !== Math.round(ch * dpr)) {
      canvas.width = Math.round(cw * dpr);
      canvas.height = Math.round(ch * dpr);
    }
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, cw, ch);
    hitList.length = 0;

    const res = state.results[state.side];
    const L = layout();
    if (!res || !L) return;

    const bandView = state.filter === "limbo";
    const colourView = state.filter === "colour" && !state.outline && !state.rawPeek;
    const useSourcePhoto = state.outline || state.rawPeek || bandView;
    const sourcePhoto = state.photos[state.side] || {};
    const url = useSourcePhoto ? sourcePhoto.url : res.rectified;
    if (!url) return;

    let rawImg;
    try {
      rawImg = await getImg(url);
    } catch (_) { return; }
    if (token !== state.drawToken) return;

    const displayImg = getFilteredSource(url, rawImg, state.filter);

    ctx.imageSmoothingEnabled = !state.pixel;
    ctx.imageSmoothingQuality = "high";
    ctx.drawImage(displayImg, L.tx, L.ty, L.w * L.s, L.h * L.s);

    let loupeImg = displayImg;
    if (colourView) {
      // Colour map: dim the card so the contour bands read like a topographic
      // sheet, then lay the transparent map from the server over it. The same
      // composite feeds the loupe, so it magnifies the map and not the card.
      const cmap = res.colour_map && res.colour_map.overlay;
      if (cmap) {
        try {
          const mapImg = await getImg(cmap);
          if (token !== state.drawToken) return;
          ctx.save();
          ctx.fillStyle = COLOUR_DIM;
          ctx.fillRect(L.tx, L.ty, L.w * L.s, L.h * L.s);
          ctx.restore();
          ctx.imageSmoothingEnabled = !state.pixel;
          ctx.imageSmoothingQuality = "high";
          ctx.drawImage(mapImg, L.tx, L.ty, L.w * L.s, L.h * L.s);
          if (!state.colourComp || state.colourComp.src !== cmap) {
            const iw = displayImg.naturalWidth || displayImg.width;
            const ih = displayImg.naturalHeight || displayImg.height;
            const comp = document.createElement("canvas");
            comp.width = iw;
            comp.height = ih;
            const g = comp.getContext("2d");
            g.drawImage(displayImg, 0, 0, iw, ih);
            g.fillStyle = COLOUR_DIM;
            g.fillRect(0, 0, iw, ih);
            g.drawImage(mapImg, 0, 0, iw, ih);
            state.colourComp = { src: cmap, canvas: comp };
          }
          loupeImg = state.colourComp.canvas;
        } catch (_) { /* a missing map leaves the card as it is */ }
      }
    }

    if (bandView) {
      // While the outline is being adjusted the band follows the guide, so its
      // centre line is the line to line up with the card edge.
      paintEdgeBand(res, L, state.outline ? 0.3 : 0.6,
                    state.outline ? (state.draftQuad || res.quad) : null, url, rawImg);
      if (state.outline) paintOutline(res, L, true);
    } else if (state.outline) paintOutline(res, L);
    else if (state.rawPeek) paintRawPeek(res, L);
    else paintGrade(res, L);

    paintCardMetrics(res, L);
    if (state.loupe && state.pointer) paintLoupe(L, loupeImg, state.pointer);
  }

  // A quad with every edge pushed out by `dist` photo pixels; a negative value
  // pulls it in. The card quad runs clockwise on screen, so the outward normal
  // of an edge from a to b is (dy, -dx).
  function offsetPolygon(q, dist) {
    const n = q.length;
    const normals = [];
    for (let i = 0; i < n; i++) {
      const a = q[i];
      const b = q[(i + 1) % n];
      const dx = b[0] - a[0];
      const dy = b[1] - a[1];
      const len = Math.hypot(dx, dy) || 1;
      normals.push([dy / len, -dx / len]);
    }
    const out = [];
    for (let i = 0; i < n; i++) {
      const prev = q[(i + n - 1) % n];
      const cur = q[i];
      const np = normals[(i + n - 1) % n];
      const nc = normals[i];
      // where the offset of edge prev->cur meets the offset of edge cur->next
      const p1 = [prev[0] + np[0] * dist, prev[1] + np[1] * dist];
      const p2 = [cur[0] + nc[0] * dist, cur[1] + nc[1] * dist];
      const d1 = [cur[0] - prev[0], cur[1] - prev[1]];
      const d2 = [q[(i + 1) % n][0] - cur[0], q[(i + 1) % n][1] - cur[1]];
      const den = d1[0] * d2[1] - d1[1] * d2[0];
      if (Math.abs(den) < 1e-6) {
        out.push(p2);
        continue;
      }
      const t = ((p2[0] - p1[0]) * d2[1] - (p2[1] - p1[1]) * d2[0]) / den;
      out.push([p1[0] + d1[0] * t, p1[1] + d1[1] * t]);
    }
    return out;
  }

  // Photo planes for the outside-border strip, one pair per photo: brightness
  // and colour spread (the highest channel minus the lowest). The card edge is
  // read from both, because a white border on a pale mat shows in colour more
  // than in brightness. A full-size phone photo is copied down to
  // OUTSIDE_WORK_SIDE on its long side so the scan stays light; the scale back
  // to photo pixels is kept with it.
  function photoLuma(url, img) {
    if (state.lumaCache.has(url)) return state.lumaCache.get(url);
    const w0 = img.naturalWidth || img.width;
    const h0 = img.naturalHeight || img.height;
    const k = Math.min(1, OUTSIDE_WORK_SIDE / Math.max(w0, h0));
    const w = Math.max(1, Math.round(w0 * k));
    const h = Math.max(1, Math.round(h0 * k));
    const off = document.createElement("canvas");
    off.width = w;
    off.height = h;
    const octx = off.getContext("2d", { willReadFrequently: true });
    octx.drawImage(img, 0, 0, w, h);
    const data = octx.getImageData(0, 0, w, h).data;
    const lum = new Float32Array(w * h);
    const sat = new Float32Array(w * h);
    for (let p = 0, i = 0; p < w * h; p++, i += 4) {
      const r = data[i], g = data[i + 1], b = data[i + 2];
      lum[p] = 0.299 * r + 0.587 * g + 0.114 * b;
      sat[p] = Math.max(r, g, b) - Math.min(r, g, b);
    }
    const entry = { w, h, kx: w / w0, ky: h / h0, lum, sat };
    if (state.lumaCache.size >= 3) {
      state.lumaCache.delete(state.lumaCache.keys().next().value);
    }
    state.lumaCache.set(url, entry);
    return entry;
  }

  // The edge threshold follows the photo's grain (its median change strength),
  // but never drops below OUTSIDE_MIN_GRAD.
  function outsideMinGrad(w, h, lum, sat) {
    const noiseVals = [];
    const stride = Math.max(2, Math.round(Math.sqrt((w * h) / 30000)));
    for (let y = 1; y < h - 1; y += stride) {
      for (let x = 1; x < w - 1; x += stride) {
        const i = y * w + x;
        noiseVals.push(Math.hypot(lum[i + 1] - lum[i - 1], lum[i + w] - lum[i - w])
          + OUTSIDE_COLOUR_W * Math.hypot(sat[i + 1] - sat[i - 1], sat[i + w] - sat[i - w]));
      }
    }
    noiseVals.sort((a, b) => a - b);
    const noiseLevel = noiseVals.length ? noiseVals[noiseVals.length >> 1] : 0;
    return Math.max(OUTSIDE_MIN_GRAD, OUTSIDE_NOISE_K * noiseLevel);
  }

  // Least-squares parabola through one side's edge offsets. Returns the
  // offset at position c along the side, or null when fewer than 12 lines
  // were kept or the fit is singular.
  function outsideFitParabola(kept, side) {
    if (kept.length < 12) return null;
    const c0 = kept[0].c;
    const c1 = kept[kept.length - 1].c;
    const span = Math.max(1e-9, c1 - c0);
    const m = [[0, 0, 0], [0, 0, 0], [0, 0, 0]];
    const v = [0, 0, 0];
    for (const l of kept) {
      const t = (l.c - c0) / span;
      const y = (l.ridge - l.r) * side.out;
      const p = [1, t, t * t];
      for (let i = 0; i < 3; i++) {
        v[i] += p[i] * y;
        for (let j = 0; j < 3; j++) m[i][j] += p[i] * p[j];
      }
    }
    for (let col = 0; col < 3; col++) {
      let piv = col;
      for (let r = col + 1; r < 3; r++) if (Math.abs(m[r][col]) > Math.abs(m[piv][col])) piv = r;
      if (Math.abs(m[piv][col]) < 1e-12) return null;
      if (piv !== col) {
        const tm = m[piv]; m[piv] = m[col]; m[col] = tm;
        const tv = v[piv]; v[piv] = v[col]; v[col] = tv;
      }
      for (let r = col + 1; r < 3; r++) {
        const f = m[r][col] / m[col][col];
        for (let k = col; k < 3; k++) m[r][k] -= f * m[col][k];
        v[r] -= f * v[col];
      }
    }
    const coef = [0, 0, 0];
    for (let i = 2; i >= 0; i--) {
      let s = v[i];
      for (let j = i + 1; j < 3; j++) s -= m[i][j] * coef[j];
      coef[i] = s / m[i][i];
      if (!Number.isFinite(coef[i])) return null;
    }
    return (c) => {
      const t = (c - c0) / span;
      return coef[0] + coef[1] * t + coef[2] * t * t;
    };
  }

  // Grade one side's lines against its smooth edge: whole pixels off the curve
  // cost grade; short runs of 1-2 off lines are skipped unless one line is at
  // least OUTSIDE_SINGLE_PX off.
  function outsideCountSide(list) {
    const out = { counts: { smooth: 0, near: 0, far: 0, over: 0 },
                  over: 0, offLine: 0, worst: 10, worstLine: null };
    const measured = list.map((s) => {
      const diff = s.d - s.smoothD;
      const pxs = Math.round(Math.abs(diff));
      const span = Math.max(s.smoothD, OUTSIDE_GUIDE_PX);
      const over = Math.abs(diff) > OUTSIDE_JUMP_PCT / 100 * span;
      const type = over ? "over" : pxs === 0 ? "smooth" : (diff < 0 ? "near" : "far");
      const grade = pxs === 0
        ? 10
        : Math.max(1, 10 - (pxs * OUTSIDE_PX_WEIGHT * OUTSIDE_GUIDE_PX) / span);
      return { s, diff, pxs, type, grade, off: type !== "smooth" };
    });
    const uniformWeak = measured.length > 0
      && measured.every((m) => m.off && Math.abs(m.diff) < OUTSIDE_SINGLE_PX);
    for (let i = 0; i < measured.length;) {
      if (!measured[i].off) { i++; continue; }
      let j = i;
      while (j < measured.length && measured[j].off) j++;
      const longRun = j - i >= OUTSIDE_MIN_RUN;
      for (let k = i; k < j; k++) {
        measured[k].counted = !uniformWeak
          && (longRun || Math.abs(measured[k].diff) >= OUTSIDE_SINGLE_PX);
      }
      i = j;
    }
    for (const m of measured) {
      const s = m.s;
      if (!m.counted) {
        s.type = "smooth";
        s.px = 0;
        s.grade = 10;
        out.counts.smooth++;
        continue;
      }
      s.type = m.type;
      s.px = m.pxs;
      s.grade = m.grade;
      out.counts[s.type]++;
      if (m.type === "over") out.over++;
      out.offLine++;
      if (s.grade < out.worst) out.worst = s.grade;
      if (!out.worstLine || s.grade < out.worstLine.grade
          || (s.grade === out.worstLine.grade && s.px > out.worstLine.px)) {
        out.worstLine = { px: s.px, type: s.type, far: m.diff > 0, grade: s.grade };
      }
    }
    return out;
  }

  // The outside border, read from the photo: scan each side, fit its smooth
  // edge, then grade each line against that curve.
  function outsideBorder(q, url, img, bow) {
    let px;
    try { px = photoLuma(url, img); } catch (_) { return null; }
    const { w, h, kx, ky, lum, sat } = px;
    const guide = offsetPolygon(q, OUTSIDE_GUIDE_PX);
    if (!guide || guide.length !== 4) return null;
    const bowPx = (bow && bow.length === 4) ? bow.map((value) => Number(value) || 0) : [0, 0, 0, 0];
    const minGrad = outsideMinGrad(w, h, lum, sat);

    // Value on a segment at walk coordinate `c`: x at a row (axis "x"), y at a
    // column (axis "y").
    const at = (seg, c, axis) => {
      if (axis === "x") {
        const dy = seg[1][1] - seg[0][1];
        const t = Math.abs(dy) < 1e-9 ? 0.5 : (c - seg[0][1]) / dy;
        return seg[0][0] + t * (seg[1][0] - seg[0][0]);
      }
      const dx = seg[1][0] - seg[0][0];
      const t = Math.abs(dx) < 1e-9 ? 0.5 : (c - seg[0][0]) / dx;
      return seg[0][1] + t * (seg[1][1] - seg[0][1]);
    };
    const median = (list) => {
      const s = list.slice().sort((a, b) => a - b);
      return s[s.length >> 1];
    };

    // axis "x": rows down the left and right sides; out -1 = left, +1 = right.
    // axis "y": columns across the top and bottom; out -1 = top, +1 = bottom.
    // i0 is the side's bow index and the corner it starts from (top, right,
    // bottom, left in the quad's clockwise order).
    const normalOut = (p0, p1, cx, cy) => {
      const dx = p1[0] - p0[0];
      const dy = p1[1] - p0[1];
      const len = Math.hypot(dx, dy) || 1;
      let nx = dy / len;
      let ny = -dx / len;
      if (((p0[0] + p1[0]) / 2 - cx) * nx + ((p0[1] + p1[1]) / 2 - cy) * ny < 0) {
        nx = -nx;
        ny = -ny;
      }
      return [nx, ny];
    };
    const qcx = (q[0][0] + q[1][0] + q[2][0] + q[3][0]) / 4;
    const qcy = (q[0][1] + q[1][1] + q[2][1] + q[3][1]) / 4;
    const gcx = (guide[0][0] + guide[1][0] + guide[2][0] + guide[3][0]) / 4;
    const gcy = (guide[0][1] + guide[1][1] + guide[2][1] + guide[3][1]) / 4;
    const sides = [
      { key: "left", axis: "x", out: -1, i0: 3, a: [guide[3], guide[0]], b: [q[3], q[0]] },
      { key: "right", axis: "x", out: 1, i0: 1, a: [guide[1], guide[2]], b: [q[1], q[2]] },
      { key: "top", axis: "y", out: -1, i0: 0, a: [guide[0], guide[1]], b: [q[0], q[1]] },
      { key: "bottom", axis: "y", out: 1, i0: 2, a: [guide[2], guide[3]], b: [q[2], q[3]] },
    ].map((side) => {
      const i1 = (side.i0 + 1) % 4;
      return {
        ...side,
        sag: bowPx[side.i0],
        nq: normalOut(q[side.i0], q[i1], qcx, qcy),
        ng: normalOut(guide[side.i0], guide[i1], gcx, gcy),
      };
    });

    const samples = [];
    for (const side of sides) {
      const wi = side.axis === "x" ? 1 : 0;
      const lo = Math.max(Math.min(side.a[0][wi], side.a[1][wi]), Math.min(side.b[0][wi], side.b[1][wi]));
      const hi = Math.min(Math.max(side.a[0][wi], side.a[1][wi]), Math.max(side.b[0][wi], side.b[1][wi]));
      if (hi - lo < 16) continue;
      const step = Math.max(1, (hi - lo) / 1200);
      const kw = side.axis === "x" ? ky : kx;
      const ks = side.axis === "x" ? kx : ky;
      const walkMax = (side.axis === "x" ? h : w) - 2;
      const scanMax = (side.axis === "x" ? w : h) - 2;

      // Strength along one scan line over working positions a..b, smoothed by
      // a 3-tap average so a single noisy pixel does not start an edge.
      const profile = (cw, a, b) => {
        const n = b - a + 1;
        const raw = new Float32Array(n);
        for (let p = a; p <= b; p++) {
          const i = side.axis === "x" ? cw * w + p : p * w + cw;
          raw[p - a] = Math.hypot(lum[i + 1] - lum[i - 1], lum[i + w] - lum[i - w])
            + OUTSIDE_COLOUR_W * Math.hypot(sat[i + 1] - sat[i - 1], sat[i + w] - sat[i - w]);
        }
        const sm = new Float32Array(n);
        for (let k = 0; k < n; k++) {
          sm[k] = (raw[Math.max(0, k - 1)] + 2 * raw[k] + raw[Math.min(n - 1, k + 1)]) / 4;
        }
        return sm;
      };
      const bounds = (x0, x1) => {
        const a = Math.max(1, Math.min(scanMax, Math.round(Math.min(x0, x1) * ks)));
        const b = Math.max(1, Math.min(scanMax, Math.round(Math.max(x0, x1) * ks)));
        return [a, b];
      };
      // The card edge on one scan line is the first place met from the outside
      // end of the window where the change reaches minGrad. The place
      // is the start of the edge, so it does not flip between the two flanks of
      // a thin dark edge line.
      const firstEdge = (cw, x0, x1) => {
        const [a, b] = bounds(x0, x1);
        if (b - a < 1) return null;
        const sm = profile(cw, a, b);
        const dir = side.out < 0 ? 1 : -1;
        for (let k = side.out < 0 ? 0 : sm.length - 1; k >= 0 && k < sm.length; k += dir) {
          if (sm[k] >= minGrad) return (a + k) / ks;
        }
        return null;
      };
      // The first edge met from the outside end of a small window near a given
      // position: used to read a line again on the continuous edge line of its
      // side.
      const nearEdge = (cw, x0, x1) => {
        const [a, b] = bounds(x0, x1);
        if (b - a < 1) return null;
        const sm = profile(cw, a, b);
        const dir = side.out < 0 ? 1 : -1;
        for (let k = side.out < 0 ? 0 : sm.length - 1; k >= 0 && k < sm.length; k += dir) {
          if (sm[k] >= minGrad) return (a + k) / ks;
        }
        return null;
      };

      const lines = [];
      // Position across the side on the bowed arc: the chord value plus the
      // bow sag times 4 t (1 - t), t running from 0 at the side's first corner
      // to 1 at its next corner.
      const bowedAt = (pts, n, sag, c) => {
        const base = at(pts, c, side.axis);
        if (!sag) return base;
        const c0 = pts[0][wi];
        const c1 = pts[1][wi];
        const t = Math.abs(c1 - c0) < 1e-9 ? 0 : (c - c0) / (c1 - c0);
        const d = 4 * sag * t * (1 - t);
        return base + (side.axis === "x" ? n[0] : n[1]) * d;
      };
      for (let c = lo + 3; c <= hi - 3; c += step) {
        const cw = Math.round(c * kw);
        if (cw < 1 || cw >= walkMax) continue;
        lines.push({
          c,
          cw,
          g: bowedAt(side.a, side.ng, side.sag, c),
          r: bowedAt(side.b, side.nq, side.sag, c),
          ridge: null,
        });
      }

      // Edge point of one line in a band of half-width OUTSIDE_EDGE_PX round
      // `pos`: the weighted centre (centroid) of the change in the band and the
      // strongest change in it. The change at a soft, low-resolution card edge
      // is a band a few pixels wide: its first crossing moves by a pixel or more
      // from line to line and flips between the two flanks of a thin dark edge
      // line, while its centre follows the card edge smoothly.
      const bandEdge = (l, pos) => {
        const a0 = Math.max(1, Math.min(scanMax, Math.round(pos - OUTSIDE_EDGE_PX)));
        const b0 = Math.max(1, Math.min(scanMax, Math.round(pos + OUTSIDE_EDGE_PX)));
        const [pa, pb] = bounds(a0 - 1, b0 + 1);
        if (b0 <= a0 || pb - pa < 2) return { e: null, best: 0 };
        const sm = profile(l.cw, pa, pb);
        let wsum = 0;
        let psum = 0;
        let best = 0;
        for (let p = a0; p <= b0; p++) {
          const wgt = sm[p - pa];
          if (wgt > best) best = wgt;
          wsum += wgt;
          psum += wgt * p;
        }
        return { e: wsum > 0 ? (psum / wsum) / ks : null, best };
      };

      // First read the change right under the midline on every line. Where the
      // midline sits on the card edge, the edge point is the change under it.
      const midEdges = lines.map((l) => bandEdge(l, l.r));
      const midThresh = Math.max(minGrad, OUTSIDE_MID_K * median(midEdges.map((m) => m.best)));
      const midKept = midEdges.filter((m) => m.best >= midThresh).length;
      if (midKept >= 24 && midKept >= 0.5 * lines.length) {
        lines.forEach((l, i) => {
          const m = midEdges[i];
          l.ridge = m.e == null || m.best < midThresh ? null : m.e;
        });
      } else {
        // The midline is not on the card edge on this side (a misplaced
        // outline), so walk from outside the card inwards. On each line the
        // card's edge is the FIRST strong change, so print lines and shadows
        // inside the card are not picked: the edge is where the card meets what
        // it lies on.
        for (const l of lines) {
          l.ridge = firstEdge(l.cw, l.r + side.out * OUTSIDE_SEARCH_OUT, l.r - side.out * OUTSIDE_SEARCH_IN);
        }
        // Continuity: the edge of a side is one line. Take the middle offset of
        // the side's edge from the edge line q, keep only the lines whose edge is
        // within OUTSIDE_KEEP_PX of it, and read the rest again near that line;
        // a line with no edge there has no edge.
        const offsetsOf = () => lines
          .filter((l) => l.ridge != null)
          .map((l) => (l.ridge - l.r) * side.out);
        let found = offsetsOf();
        let mid = null;
        if (found.length >= 24) {
          mid = median(found);
          for (let pass = 0; pass < 2; pass++) {
            for (const l of lines) {
              if (l.ridge != null && Math.abs((l.ridge - l.r) * side.out - mid) <= OUTSIDE_KEEP_PX) continue;
              const pos = l.r + side.out * mid;
              l.ridge = nearEdge(l.cw, pos - OUTSIDE_KEEP_PX, pos + OUTSIDE_KEEP_PX);
            }
            found = offsetsOf();
            if (found.length < 8) break;
            mid = median(found);
          }
          if (found.length < 8) {
            for (const l of lines) l.ridge = null;
            mid = null;
          }
        } else {
          for (const l of lines) l.ridge = null;
        }
        // Edge point of each kept line: the centre of the change in the band
        // round the side's edge line, which needs a real edge in that band.
        if (mid != null) {
          for (const l of lines) {
            if (l.ridge == null) continue;
            const m = bandEdge(l, l.r + side.out * mid);
            l.ridge = m.e == null || m.best < minGrad ? null : m.e;
          }
        }
      }

      const kept = lines.filter((l) => l.ridge != null);
      const fitAt = outsideFitParabola(kept, side);
      if (!fitAt) for (const l of kept) l.ridge = null;

      for (const l of lines) {
        const e = l.ridge == null ? l.r : l.ridge;
        const fitE = l.ridge == null ? null : l.r + side.out * fitAt(l.c);
        samples.push({
          side: side.key,
          axis: side.axis,
          c: l.c,
          g: l.g,
          e,
          d: l.ridge == null ? null : Math.abs(l.ridge - l.g),
          smoothD: fitE == null ? null : Math.abs(fitE - l.g),
          type: "none",
          grade: null,
          out: side.out,
          c0: lo + 3,
          c1: hi - 3,
        });
      }
    }

    const counts = { smooth: 0, near: 0, far: 0, over: 0, none: 0 };
    const bySide = new Map();
    for (const s of samples) {
      if (s.d == null) continue;
      if (!bySide.has(s.side)) bySide.set(s.side, []);
      bySide.get(s.side).push(s);
    }
    let avg = null;
    let grade = null;
    let over = 0;
    let offLine = 0;
    let worstLine = null;
    let worst = 10;
    let gradedN = 0;
    let gradedSum = 0;
    for (const list of bySide.values()) {
      if (list.length < 12) {
        for (const s of list) s.d = null;   // too few lines to set a smooth edge
        continue;
      }
      const sideSum = list.reduce((acc, s) => acc + s.smoothD, 0);
      gradedSum += sideSum;
      gradedN += list.length;
      const side = outsideCountSide(list);
      for (const key of Object.keys(side.counts)) counts[key] += side.counts[key];
      over += side.over;
      offLine += side.offLine;
      if (side.worst < worst) worst = side.worst;
      if (side.worstLine && (!worstLine || side.worstLine.grade < worstLine.grade
          || (side.worstLine.grade === worstLine.grade && side.worstLine.px > worstLine.px))) {
        worstLine = side.worstLine;
      }
    }
    if (gradedN && !worstLine) worstLine = { px: 0, type: "smooth", far: false, grade: 10 };
    for (const s of samples) {
      if (s.d == null) {
        s.type = "none";
        counts.none++;
      }
    }
    if (gradedN) {
      avg = gradedSum / gradedN;
      grade = worst;
    }
    return { samples, avg, grade, counts, over, offLine, worstLine, total: samples.length };
  }

  // Paint the outside border from the guide to the measured ridge, one cell per
  // line, in the colour of its kind of difference. In the grade view (minScreen
  // > 0) a cell is at least minScreen screen pixels deep: when the strip from
  // the guide to the ridge is thinner, the cell starts at the outer of the two
  // and grows inward over the card edge, so the pale edge line runs inside the
  // band. The growth fades out over OUTSIDE_BAND_TAPER_PX before each side end,
  // so the corners stay as they are. With minScreen 0 (the outline is being
  // adjusted) the band stays on the outside only and the card edge under the
  // thin border stays clear.
  function paintOutsideStrip(outside, L, minScreen) {
    if (!outside || !outside.samples || !outside.samples.length) return;
    const scale = Math.max(L.s, 1e-6);
    const t = Math.max(1, 1 / scale);   // one screen px along the side
    const minPhoto = minScreen > 0 ? minScreen / scale : 0;
    const taperPhoto = OUTSIDE_BAND_TAPER_PX / scale;
    ctx.save();
    ctx.globalAlpha = 0.62;
    for (const type of ["smooth", "near", "far", "over", "none"]) {
      if (!outside.counts[type]) continue;
      ctx.beginPath();
      for (const s of outside.samples) {
        if (s.type !== type) continue;
        // Positions across the side, measured inward from the guide: the ridge
        // can lie outside the guide on a misplaced outline, so the outer end is
        // the guide or the ridge, whichever is further out.
        const inward = -s.out;
        const ridge = (s.e - s.g) * inward;
        const outer = Math.min(0, ridge);
        const ramp = minPhoto > 0
          ? clamp(Math.min(s.c - s.c0, s.c1 - s.c), 0, taperPhoto) / taperPhoto
          : 0;
        const inner = Math.max(ridge, outer + minPhoto * ramp);
        const e0 = s.g + outer * inward;
        const e1 = s.g + inner * inward;
        const a = s.axis === "x"
          ? [[e0, s.c], [e1, s.c], [e1, s.c + t], [e0, s.c + t]]
          : [[s.c, e0], [s.c, e1], [s.c + t, e1], [s.c + t, e0]];
        ctx.moveTo(L.tx + a[0][0] * L.s, L.ty + a[0][1] * L.s);
        for (let i = 1; i < 4; i++) ctx.lineTo(L.tx + a[i][0] * L.s, L.ty + a[i][1] * L.s);
        ctx.closePath();
      }
      ctx.fillStyle = OUTSIDE_COLOURS[type];
      ctx.fill();
    }
    ctx.restore();
  }

  function edgeBandQuad(res, quad) {
    return (quad && quad.length === 4)
      ? quad
      : (res.edge_quad && res.edge_quad.length === 4) ? res.edge_quad : res.quad;
  }

  function edgeBandBow(res, quad) {
    const noBow = [0, 0, 0, 0];
    return (quad && quad.length === 4)
      ? (state.outline ? (state.bowDraft || res.outline_bow || noBow) : (res.outline_bow || noBow))
      : (res.outline_bow || noBow);
  }

  function paintEdgeLines(q, guideQ, L, bow) {
    const map = (pts) => pts.map(([x, y]) => ({ x: L.tx + x * L.s, y: L.ty + y * L.s }));
    const midPts = map(q);
    const guidePts = map(guideQ);
    const midSides = outlineSides(q, L, bow);
    const guideSides = outlineSides(guideQ, L, bow);
    // the edge itself, a thin pale line down the middle of the band
    ctx.beginPath();
    traceSides(midPts, midSides);
    ctx.strokeStyle = "#fff7ed";
    ctx.lineWidth = 1.6;
    ctx.stroke();

    // The tool's outline. While adjusting, the thin border is the line to watch,
    // so the 10 px guide is only a faint dashed edge of the outside strip.
    ctx.beginPath();
    traceSides(guidePts, guideSides);
    if (state.outline) {
      ctx.setLineDash([5, 4]);
      ctx.strokeStyle = "rgba(253, 230, 138, 0.55)";
      ctx.lineWidth = 1.2;
      ctx.stroke();
      ctx.setLineDash([]);
    } else {
      ctx.strokeStyle = "#fde68a";
      ctx.lineWidth = 2.6;
      ctx.stroke();
      ctx.strokeStyle = "#fb923c";
      ctx.lineWidth = 1.3;
      ctx.stroke();
    }
  }

  function paintOutsideGrade(outside, L) {
    const bx = clamp(L.tx + 12, 12, Math.max(12, L.cw - 380));
    const by = clamp(L.ty + 18 + (state.outline ? 24 : 0), 18, Math.max(18, L.ch - 44));
    const gradeText = outside.grade == null ? "–" : fmtGrade(outside.grade);
    const avgText = outside.avg == null ? "–" : outside.avg.toFixed(1);
    let worstText = "–";
    if (outside.worstLine) {
      const w = outside.worstLine;
      if (w.px === 0) worstText = "on the smooth line";
      else if (w.type === "over") worstText = `+${w.px} px, over 50% away`;
      else worstText = `+${w.px} px too ${w.far ? "far" : "little"}`;
    }
    label(
      `outside border grade ${gradeText} · smooth line ${avgText} px · worst line ${worstText} · ${outside.offLine}/${outside.total} lines off`,
      bx,
      by,
      "#bfdbfe"
    );
    if (by + 22 < L.ch - 8) {
      label(
        "green = smooth or skipped · cyan = too little · amber = too far · red = over 50% away · violet = no edge",
        bx,
        by + 22,
        "#cbd5e1"
      );
    }
  }

  function paintEdgeBand(res, L, dim = 0.6, quad = null, url = "", img = null) {
    // The band follows the guide while it is adjusted, else the detected edge.
    // A bowed side bends the centre line, guide and strip along the bow marks.
    const q = edgeBandQuad(res, quad);
    if (!q || q.length !== 4) return;
    const bow = edgeBandBow(res, quad);
    // Keep the visible outside guide separated from the physical edge by 5 CSS px.
    // Convert screen pixels back to photo coordinates so the gap remains visible
    // on small mobile previews as well as at desktop and loupe zoom levels.
    const visibleGuideOffset = 5 / Math.max(0.01, Number(L.s) || 1);
    const guideQ = offsetPolygon(q, visibleGuideOffset);
    ctx.save();
    // the whole photo is dimmed, so the band and the edge stand out
    ctx.fillStyle = `rgba(5, 7, 11, ${dim})`;
    ctx.fillRect(L.tx, L.ty, L.w * L.s, L.h * L.s);
    // the outside border: the strip from the perimeter guide to the card edge
    const outside = img ? outsideBorder(q, url, img, bow) : null;
    if (outside) paintOutsideStrip(outside, L, state.outline ? 0 : OUTSIDE_BAND_PX);
    paintEdgeLines(q, guideQ, L, bow);
    ctx.restore();

    // One bubble only: the instruction for this step.
    if (state.outline && !state.outlineGrasped) {
      const badgeX = clamp(L.tx + 12, 12, Math.max(12, L.cw - 380));
      const badgeY = clamp(L.ty + 18, 18, Math.max(18, L.ch - 44));
      label(
        "drag the thin border over the card corners · tilt and grow handles fit it",
        badgeX,
        badgeY,
        "#fdba74"
      );
    }
    // The outside-border grade, worst line and smooth-line distance.
    if (outside) paintOutsideGrade(outside, L);
  }

  function paintRawPeek(res, L) {
    const q = res.quad;
    if (!q || q.length !== 4) return;
    const pts = q.map(([x, y]) => ({ x: L.tx + x * L.s, y: L.ty + y * L.s }));
    ctx.save();
    ctx.strokeStyle = "#38bdf8";
    ctx.lineWidth = 2;
    ctx.setLineDash([6, 4]);
    ctx.beginPath();
    ctx.moveTo(pts[0].x, pts[0].y);
    for (let i = 1; i < 4; i++) ctx.lineTo(pts[i].x, pts[i].y);
    ctx.closePath();
    ctx.stroke();
    ctx.restore();

    const badgeX = clamp(L.tx + 12, 12, Math.max(12, L.cw - 240));
    const badgeY = clamp(L.ty + 18, 18, Math.max(18, L.ch - 18));
    label("original photo", badgeX, badgeY, "#38bdf8");
  }

  // Outline guide handles ("buttons"): all drawn in fixed screen pixels, so
  // the stage zoom scales the photo only and never shrinks a button or its
  // press area. A handle is the same size to see and to press at 1x and at 20x.
  const OUTLINE_CORNER_ARM = 20;    // arm length of a pink corner bracket, px
  const OUTLINE_CORNER_R = 8;       // radius of the round pink corner button, px
  const OUTLINE_BOW_SIZE = 20;      // side of the violet bow diamond, px
  const OUTLINE_EDGE_LONG = 34;     // length of a blue edge bar, px
  const OUTLINE_EDGE_SHORT = 14;    // thickness of a blue edge bar, px
  const OUTLINE_EDGE_REACH = 36;    // gap from the side to the middle of its blue edge bar, px
  const OUTLINE_ROUND_R = 15;       // radius of the round tilt and grow buttons, px
  const OUTLINE_ROUND_REACH = 42;   // distance of a round button from its corner, px
  const OUTLINE_HANDLE_HIT = 22;    // press radius round every guide handle, px (44 px across)
  const OUTLINE_KEEP_IN = 22;       // buttons stay at least this far inside the stage, px

  function outlineUnit(a, b) {
    const dx = b[0] - a[0];
    const dy = b[1] - a[1];
    const len = Math.hypot(dx, dy) || 1;
    return [dx / len, dy / len];
  }

  function outlineMask(L, pts, sides) {
    // Dim everything outside the guide; the edge band view keeps its own dim.
    ctx.save();
    ctx.beginPath();
    ctx.rect(L.tx, L.ty, L.w * L.s, L.h * L.s);
    traceSides(pts, sides);
    ctx.fillStyle = "rgba(8, 9, 12, 0.56)";
    ctx.fill("evenodd");
    ctx.restore();
  }

  function outlineBorder(pts, sides, borderColor) {
    // Highlight the guide with a dotted line only; keep the card image clear.
    ctx.save();
    ctx.lineJoin = "round";
    ctx.lineCap = "round";
    ctx.beginPath();
    traceSides(pts, sides);
    ctx.setLineDash([2, 5]);
    ctx.strokeStyle = borderColor;
    ctx.lineWidth = 2.2;
    ctx.stroke();
    ctx.setLineDash([]);
    ctx.restore();
  }

  function outlineBrackets(L, target, grasped) {
    const targets = target.map(([x, y]) => ({ x: L.tx + x * L.s, y: L.ty + y * L.s }));
    ctx.save();
    ctx.lineCap = "butt";
    for (let i = 0; i < 4; i++) {
      const p = targets[i];
      const hot = (state.drag && state.drag.kind === "quad" && state.drag.index === i) || state.selectedOutlineCorner === i;
      const a = target[i];
      const t1 = outlineUnit(a, target[(i + 1) % 4]);
      const t2 = outlineUnit(a, target[(i + 3) % 4]);
      ctx.beginPath();
      ctx.moveTo(p.x, p.y);
      ctx.lineTo(p.x + t1[0] * OUTLINE_CORNER_ARM, p.y + t1[1] * OUTLINE_CORNER_ARM);
      ctx.moveTo(p.x, p.y);
      ctx.lineTo(p.x + t2[0] * OUTLINE_CORNER_ARM, p.y + t2[1] * OUTLINE_CORNER_ARM);
      ctx.strokeStyle = "rgba(8, 9, 12, 0.82)";
      ctx.lineWidth = 5.6;
      ctx.stroke();
      ctx.strokeStyle = grasped ? "#86efac" : hot ? "#ffe4fb" : "#ff4fd8";
      ctx.lineWidth = hot ? 3.2 : 2.6;
      ctx.stroke();
    }
    ctx.restore();
  }

  function outlineButtons(pts, grasped) {
    pts.forEach((p, i) => {
      const hot = (state.drag && state.drag.kind === "quad" && state.drag.index === i) || state.selectedOutlineCorner === i;
      ctx.save();
      ctx.beginPath();
      ctx.arc(p.x, p.y, OUTLINE_CORNER_R, 0, Math.PI * 2);
      ctx.fillStyle = grasped ? "#86efac" : hot ? "#ffe4fb" : "#ff4fd8";
      ctx.fill();
      ctx.strokeStyle = "rgba(8, 9, 12, 0.92)";
      ctx.lineWidth = 3;
      ctx.stroke();
      ctx.beginPath();
      ctx.arc(p.x, p.y, 2.4, 0, Math.PI * 2);
      ctx.fillStyle = "rgba(8, 9, 12, 0.72)";
      ctx.fill();
      ctx.restore();
      hitList.push({ kind: "quad", index: i, x: p.x, y: p.y, r: OUTLINE_HANDLE_HIT, offsetX: 0, offsetY: 0 });
    });
  }

  function outlineBowMarks(sides) {
    sides.forEach((side, i) => {
      const hot = (state.drag && state.drag.kind === "bow" && state.drag.index === i) ||
        (state.hover && state.hover.kind === "bow" && state.hover.index === i);
      const shown = Math.round(((state.bowDraft || [])[i] || 0) * 10) / 10;
      const bowSize = OUTLINE_BOW_SIZE;
      if (Math.abs(side.sag) > 0.5 || hot) {
        ctx.save();
        ctx.setLineDash([5, 4]);
        ctx.strokeStyle = hot ? "rgba(233, 213, 255, 0.95)" : "rgba(192, 132, 252, 0.7)";
        ctx.lineWidth = 1.8;
        ctx.beginPath();
        ctx.moveTo(side.mx, side.my);
        ctx.lineTo(side.px, side.py);
        ctx.stroke();
        ctx.restore();
      }
      ctx.save();
      ctx.translate(side.px, side.py);
      ctx.rotate(Math.PI / 4);
      ctx.fillStyle = hot ? "#f5f3ff" : "#c084fc";
      ctx.strokeStyle = "#08090c";
      ctx.lineWidth = 3;
      ctx.beginPath();
      ctx.rect(-bowSize / 2, -bowSize / 2, bowSize, bowSize);
      ctx.fill();
      ctx.stroke();
      ctx.beginPath();
      ctx.arc(0, 0, 3, 0, Math.PI * 2);
      ctx.fillStyle = "rgba(8, 9, 12, 0.6)";
      ctx.fill();
      ctx.restore();
      if (hot || Math.abs(shown) >= 0.5) {
        label(`${shown > 0 ? "+" : ""}${shown.toFixed(1)} px`,
          side.px + bowSize * 0.72 + 6, side.py - bowSize * 0.72 - 4, "#e9d5ff");
      }
      hitList.push({ kind: "bow", index: i, x: side.px, y: side.py, r: OUTLINE_HANDLE_HIT });
    });
  }

  function outlineEdgeBars(q, sides, L) {
    const edgeSpots = {};
    const reach = OUTLINE_EDGE_REACH;
    const barLong = OUTLINE_EDGE_LONG;
    const barShort = OUTLINE_EDGE_SHORT;
    sides.forEach((side, i) => {
      const a = q[i];
      const b = q[(i + 1) % 4];
      const angle = Math.atan2((b[1] - a[1]) * L.s, (b[0] - a[0]) * L.s);
      const co = Math.abs(Math.cos(angle));
      const si = Math.abs(Math.sin(angle));
      const edgeX = co * barLong / 2 + si * barShort / 2 + 3;
      const edgeY = si * barLong / 2 + co * barShort / 2 + 3;
      const hx = clamp(side.mx + side.nx * (side.sag + reach),
        edgeX + 3, Math.max(edgeX + 3, L.cw - edgeX - 3));
      const hy = clamp(side.my + side.ny * (side.sag + reach),
        edgeY + 3, Math.max(edgeY + 3, L.ch - edgeY - 3));
      const bx = side.px - hx;
      const by = side.py - hy;
      const lx = bx * Math.cos(angle) + by * Math.sin(angle);
      const ly = -bx * Math.sin(angle) + by * Math.cos(angle);
      const gap = Math.hypot(
        Math.max(Math.abs(lx) - barLong / 2, 0),
        Math.max(Math.abs(ly) - barShort / 2, 0)
      );
      if (gap < OUTLINE_BOW_SIZE * Math.SQRT1_2 + 5) return;
      const hot = (state.drag && state.drag.kind === "edge" && state.drag.index === i) ||
        (state.hover && state.hover.kind === "edge" && state.hover.index === i) ||
        state.selectedOutlineEdge === i;
      if (hot) {
        ctx.save();
        ctx.setLineDash([5, 4]);
        ctx.strokeStyle = "rgba(125, 211, 252, 0.9)";
        ctx.lineWidth = 1.8;
        ctx.beginPath();
        ctx.moveTo(side.mx, side.my);
        ctx.lineTo(hx, hy);
        ctx.stroke();
        ctx.restore();
      }
      ctx.save();
      ctx.translate(hx, hy);
      ctx.rotate(angle);
      ctx.fillStyle = hot ? "#e0f2fe" : "#38bdf8";
      roundRect(-barLong / 2, -barShort / 2, barLong, barShort, barShort / 2);
      ctx.fill();
      ctx.strokeStyle = "rgba(8, 9, 12, 0.92)";
      ctx.lineWidth = 3;
      ctx.stroke();
      ctx.strokeStyle = "rgba(8, 9, 12, 0.6)";
      ctx.lineWidth = 2.4;
      ctx.lineCap = "round";
      ctx.beginPath();
      ctx.moveTo(-barLong / 7, -barShort / 4);
      ctx.lineTo(-barLong / 7, barShort / 4);
      ctx.moveTo(barLong / 7, -barShort / 4);
      ctx.lineTo(barLong / 7, barShort / 4);
      ctx.stroke();
      ctx.restore();
      const dragging = state.drag && state.drag.kind === "edge" && state.drag.index === i;
      const hovering = state.hover && state.hover.kind === "edge" && state.hover.index === i;
      if (dragging || (hovering && state.selectedOutlineEdge !== i)) {
        label("move this edge", hx + barLong / 2 + 12, hy - 16, "#bae6fd");
      }
      edgeSpots[i] = { x: hx, y: hy, angle };
      hitList.push({ kind: "edge", index: i, x: hx, y: hy, r: OUTLINE_HANDLE_HIT });
    });
    return edgeSpots;
  }

  function outlineTiltGrow(L, pts, cxs, cys, borderColor) {
    const handleAt = (idx, dist) => {
      const dx = pts[idx].x - cxs;
      const dy = pts[idx].y - cys;
      const len = Math.hypot(dx, dy) || 1;
      return { x: pts[idx].x + (dx / len) * dist, y: pts[idx].y + (dy / len) * dist };
    };
    const keepIn = (h) => ({
      x: clamp(h.x, OUTLINE_KEEP_IN, Math.max(OUTLINE_KEEP_IN, L.cw - OUTLINE_KEEP_IN)),
      y: clamp(h.y, OUTLINE_KEEP_IN, Math.max(OUTLINE_KEEP_IN, L.ch - OUTLINE_KEEP_IN)),
    });
    const roundR = OUTLINE_ROUND_R;
    const rot = keepIn(handleAt(1, OUTLINE_ROUND_REACH));
    const grow = keepIn(handleAt(2, OUTLINE_ROUND_REACH));
    const drawHandle = (h, kind, icon) => {
      const hot = (state.drag && state.drag.kind === kind) || (state.hover && state.hover.kind === kind);
      const corner = pts[kind === "rotate" ? 1 : 2];
      ctx.save();
      ctx.beginPath();
      ctx.moveTo(corner.x, corner.y);
      ctx.lineTo(h.x, h.y);
      ctx.strokeStyle = "rgba(8, 9, 12, 0.8)";
      ctx.lineWidth = 5;
      ctx.stroke();
      ctx.strokeStyle = hot ? "#e0f2fe" : borderColor;
      ctx.lineWidth = 2;
      ctx.stroke();
      ctx.beginPath();
      ctx.arc(h.x, h.y, roundR, 0, Math.PI * 2);
      ctx.fillStyle = hot ? "#12324a" : "#0b1220";
      ctx.fill();
      ctx.strokeStyle = "rgba(8, 9, 12, 0.9)";
      ctx.lineWidth = 6;
      ctx.stroke();
      ctx.strokeStyle = hot ? "#e0f2fe" : borderColor;
      ctx.lineWidth = 3;
      ctx.stroke();
      ctx.translate(h.x, h.y);
      ctx.strokeStyle = hot ? "#e0f2fe" : borderColor;
      ctx.fillStyle = hot ? "#e0f2fe" : borderColor;
      ctx.lineWidth = 2.6;
      ctx.lineCap = "round";
      if (icon === "rotate") {
        ctx.beginPath();
        ctx.arc(0, 0, 7, -Math.PI * 0.7, Math.PI * 0.55);
        ctx.stroke();
        const a = Math.PI * 0.55;
        const ax = Math.cos(a) * 7;
        const ay = Math.sin(a) * 7;
        const tx = -Math.sin(a), ty = Math.cos(a);
        const nx = Math.cos(a), ny = Math.sin(a);
        ctx.beginPath();
        ctx.moveTo(ax + tx * 4.8, ay + ty * 4.8);
        ctx.lineTo(ax + nx * 4, ay + ny * 4);
        ctx.lineTo(ax - nx * 4, ay - ny * 4);
        ctx.closePath();
        ctx.fill();
      } else {
        ctx.beginPath();
        ctx.moveTo(-6, -6);
        ctx.lineTo(6, 6);
        ctx.moveTo(6, 6);
        ctx.lineTo(1, 6);
        ctx.moveTo(6, 6);
        ctx.lineTo(6, 1);
        ctx.moveTo(-6, -6);
        ctx.lineTo(-1, -6);
        ctx.moveTo(-6, -6);
        ctx.lineTo(-6, -1);
        ctx.stroke();
      }
      ctx.restore();
    };
    drawHandle(rot, "rotate", "rotate");
    drawHandle(grow, "grow", "grow");
    const handleLabel = (text, h) => {
      const ly = clamp(h.y - roundR - 6, 22, Math.max(22, L.ch - 14));
      if (h.x > L.cw - 128) label(text, h.x - roundR - 10, ly, "#bae6fd", "right");
      else label(text, h.x + roundR + 10, ly, "#bae6fd");
    };
    if (state.drag && state.drag.kind === "rotate" && state.drag.angle != null) {
      const deg = state.drag.angle * 180 / Math.PI;
      handleLabel(`tilt ${deg >= 0 ? "+" : ""}${deg.toFixed(1)}°`, rot);
    } else if ((state.hover && state.hover.kind === "rotate") || (state.drag && state.drag.kind === "rotate")) {
      handleLabel("tilt", rot);
    }
    if (state.drag && state.drag.kind === "grow" && state.drag.factor != null) {
      handleLabel(`grow ${Math.round(state.drag.factor * 100)}%`, grow);
    } else if ((state.hover && state.hover.kind === "grow") || (state.drag && state.drag.kind === "grow")) {
      handleLabel("grow", grow);
    }
    hitList.push({ kind: "rotate", x: rot.x, y: rot.y, r: OUTLINE_HANDLE_HIT });
    hitList.push({ kind: "grow", x: grow.x, y: grow.y, r: OUTLINE_HANDLE_HIT });
  }

  function outlineFrameHits(pts, sides) {
    // The thin border itself is the last-picked move handle.
    for (let i = 0; i < 4; i++) {
      const a = pts[i];
      const b = pts[(i + 1) % 4];
      const s = sides[i];
      let prev = a;
      for (let k = 1; k <= 4; k++) {
        const t = k / 4;
        const mt = 1 - t;
        const x = mt * mt * a.x + 2 * mt * t * s.qx + t * t * b.x;
        const y = mt * mt * a.y + 2 * mt * t * s.qy + t * t * b.y;
        hitList.push({ kind: "frame", x1: prev.x, y1: prev.y, x2: x, y2: y });
        prev = { x, y };
      }
    }
  }

  function outlineTouchPointer(L, pts, cxs, cys, edgeSpots) {
    const d = state.drag;
    if (d && (d.kind === "quad" || d.kind === "bow" || d.kind === "edge"
        || d.kind === "rotate" || d.kind === "grow" || d.kind === "frame")) {
      const px = state.pointer ? state.pointer.x : cxs;
      const py = state.pointer ? state.pointer.y : cys;
      paintPointerBadge(L, px + 32, py - 32, cursorFor({ kind: d.kind, index: d.index }));
    } else if (state.selectedOutlineEdge != null && edgeSpots[state.selectedOutlineEdge]) {
      const spot = edgeSpots[state.selectedOutlineEdge];
      const cur = state.selectedOutlineEdge === 1 || state.selectedOutlineEdge === 3 ? "ew-resize" : "ns-resize";
      paintPointerBadge(L, spot.x + Math.cos(spot.angle) * 32, spot.y + Math.sin(spot.angle) * 32, cur);
    } else {
      const idx = clamp(state.selectedOutlineCorner, 0, 3);
      const p = pts[idx];
      const dx = cxs - p.x;
      const dy = cys - p.y;
      const len = Math.hypot(dx, dy) || 1;
      paintPointerBadge(L, p.x + (dx / len) * 30, p.y + (dy / len) * 30,
        idx === 0 || idx === 2 ? "nwse-resize" : "nesw-resize");
    }
  }

  function paintOutline(res, L, light = false) {
    const q = state.draftQuad || res.quad;
    const pts = q.map(([x, y]) => ({ x: L.tx + x * L.s, y: L.ty + y * L.s }));
    const sides = outlineSides(q, L);
    const dragging = !!(state.drag && (state.drag.kind === "quad" || state.drag.kind === "bow"
      || state.drag.kind === "edge" || state.drag.kind === "rotate" || state.drag.kind === "grow"
      || state.drag.kind === "frame"));
    const grasped = !!state.outlineGrasped;
    const borderColor = grasped ? "#22c55e" : dragging ? "#38bdf8" : "#fbbf24";
    const borderGlow = grasped ? "rgba(34, 197, 94, 0.30)" : dragging ? "rgba(56, 189, 248, 0.30)" : "rgba(251, 191, 36, 0.24)";
    const target = cardCorners(res) || q;
    if (!light) outlineMask(L, pts, sides);
    outlineBorder(pts, sides, borderColor);
    outlineBrackets(L, target, grasped);
    outlineButtons(pts, grasped);
    outlineBowMarks(sides);
    const edgeSpots = outlineEdgeBars(q, sides, L);

    const centre = quadCentre(q);
    const cxs = L.tx + centre[0] * L.s;
    const cys = L.ty + centre[1] * L.s;
    outlineTiltGrow(L, pts, cxs, cys, borderColor);
    outlineFrameHits(pts, sides);
    if (touchPointer()) outlineTouchPointer(L, pts, cxs, cys, edgeSpots);
    if (grasped) {
      const gx = clamp(L.cw / 2, 70, Math.max(70, L.cw - 70));
      const gy = clamp(L.ty + 18, 18, Math.max(18, L.ch - 44));
      label("card grasped · press Done", gx, gy, "#86efac", "center");
    }
  }

  // Damage marks: outline, number badge and label are drawn in fixed screen
  // pixels, not in card pixels, so they stay large enough to read at any zoom.
  const BADGE_R = 14;
  const BADGE_FONT = "700 15px 'JetBrains Mono', ui-monospace, SFMono-Regular, Menlo, monospace";
  const LABEL_FONT = "600 14px 'JetBrains Mono', ui-monospace, SFMono-Regular, Menlo, monospace";
  const LABEL_H = 26;
  const LABEL_PAD_X = 12;

  function paintFocusTarget(L, sx, sy) {
    if (!state.focusTarget || performance.now() >= state.focusTarget.until) return;
    const ft = state.focusTarget;
    const [bx, by, bw, bh] = ft.box;
    const elapsed = (performance.now() - ft.start) / 1000;
    const pulse = 0.5 + 0.5 * Math.sin(elapsed * 8.5);
    const pad = 6 + pulse * 6;
    const x = sx(bx) - pad;
    const y = sy(by) - pad;
    const w = Math.max(12, bw * L.s) + pad * 2;
    const h = Math.max(12, bh * L.s) + pad * 2;
    ctx.save();
    ctx.strokeStyle = ft.color || "#38bdf8";
    ctx.lineWidth = 2.2;
    ctx.globalAlpha = 0.75 + 0.25 * pulse;
    const arm = Math.min(18, Math.max(8, Math.min(w, h) * 0.35));
    ctx.beginPath();
    ctx.moveTo(x, y + arm); ctx.lineTo(x, y); ctx.lineTo(x + arm, y);
    ctx.moveTo(x + w - arm, y); ctx.lineTo(x + w, y); ctx.lineTo(x + w, y + arm);
    ctx.moveTo(x, y + h - arm); ctx.lineTo(x, y + h); ctx.lineTo(x + arm, y + h);
    ctx.moveTo(x + w - arm, y + h); ctx.lineTo(x + w, y + h); ctx.lineTo(x + w, y + h - arm);
    ctx.stroke();
    ctx.fillStyle = ft.color || "#38bdf8";
    ctx.globalAlpha = 0.08 + 0.08 * pulse;
    ctx.fillRect(x, y, w, h);
    ctx.restore();
    if (ft.label) {
      label(ft.label, clamp(x, 12, L.cw - 220), Math.max(18, y - 12), ft.color || "#38bdf8");
    }
  }

  function paintDefectsAndZones(res, L, sx, sy) {
    if (state.showDefects && Array.isArray(res.findings)) {
      const cw = canvas.clientWidth || L.cw;
      const ch = canvas.clientHeight || L.ch;
      const items = [];
      const placed = [];
      res.findings.forEach((f, idx) => {
        if (!f || !Array.isArray(f.box) || f.box.length !== 4) return;
        const [bx, by, bw, bh] = f.box;
        const x = sx(bx);
        const y = sy(by);
        const w = Math.max(8, bw * L.s);
        const h = Math.max(8, bh * L.s);
        // A finding whose mark is off the canvas at this zoom stays hidden: its
        // badge would otherwise stick to the canvas edge, away from the mark.
        if (x + w < 0 || y + h < 0 || x > cw || y > ch) return;
        const color = findingColor(f);
        // Fixed screen pixels: the number badge must stay readable at any zoom.
        const px = clamp(x, BADGE_R + 2, cw - BADGE_R - 2);
        const py = clamp(y, BADGE_R + 2, ch - BADGE_R - 2);
        items.push({ f, idx, x, y, w, h, color, px, py });
        placed.push([px - BADGE_R - 2, py - BADGE_R - 2, 2 * BADGE_R + 4, 2 * BADGE_R + 4]);
      });

      items.forEach((it) => {
        ctx.save();
        ctx.fillStyle = it.color;
        ctx.globalAlpha = 0.15;
        ctx.fillRect(it.x, it.y, it.w, it.h);
        ctx.globalAlpha = 1;
        ctx.strokeStyle = it.color;
        ctx.lineWidth = 2.4;
        if (it.f.grouped) ctx.setLineDash([6, 4]);
        ctx.strokeRect(it.x, it.y, it.w, it.h);
        ctx.setLineDash([]);
        // A leader ties the number to its outline when the canvas edge pushed
        // the badge off the mark.
        const tx = clamp(it.px, it.x, it.x + it.w);
        const ty = clamp(it.py, it.y, it.y + it.h);
        if (Math.hypot(tx - it.px, ty - it.py) > BADGE_R + 2) {
          ctx.beginPath();
          ctx.moveTo(it.px, it.py);
          ctx.lineTo(tx, ty);
          ctx.strokeStyle = it.color;
          ctx.lineWidth = 2;
          ctx.stroke();
        }
        ctx.beginPath();
        ctx.arc(it.px, it.py, BADGE_R, 0, Math.PI * 2);
        ctx.fillStyle = "rgba(8, 9, 12, 0.94)";
        ctx.fill();
        ctx.strokeStyle = it.color;
        ctx.lineWidth = 2.4;
        ctx.stroke();
        ctx.fillStyle = it.color;
        ctx.font = BADGE_FONT;
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText(String(it.idx + 1), it.px, it.py + 0.8);
        ctx.restore();
      });

      const hits = (a, b) => !(a[0] + a[2] + 4 <= b[0] || b[0] + b[2] + 4 <= a[0] ||
                               a[1] + a[3] + 4 <= b[1] || b[1] + b[3] + 4 <= a[1]);
      items.forEach((it) => {
        const text = it.f.label + (it.f.grouped && it.f.count > 1 ? " ×" + it.f.count : "");
        ctx.save();
        ctx.font = LABEL_FONT;
        const tw = ctx.measureText(text).width;
        const rw = tw + LABEL_PAD_X * 2;
        const rh = LABEL_H;
        const gap = BADGE_R + 9;
        // Right, left, below, above and the four diagonals. A pill must stay on
        // the canvas and clear every badge and label already placed.
        const options = [
          { ax: it.px + gap, ay: it.py, align: "left" },
          { ax: it.px - gap, ay: it.py, align: "right" },
          { ax: it.px, ay: it.py + gap + rh / 2, align: "center" },
          { ax: it.px, ay: it.py - gap - rh / 2, align: "center" },
          { ax: it.px + gap, ay: it.py - gap, align: "left" },
          { ax: it.px + gap, ay: it.py + gap, align: "left" },
          { ax: it.px - gap, ay: it.py - gap, align: "right" },
          { ax: it.px - gap, ay: it.py + gap, align: "right" },
        ];
        let chosen = null;
        for (const opt of options) {
          const rx = opt.align === "left" ? opt.ax : opt.align === "right" ? opt.ax - rw : opt.ax - rw / 2;
          const ry = opt.ay - rh / 2;
          if (rx < 4 || ry < 4 || rx + rw > cw - 4 || ry + rh > ch - 4) continue;
          const rect = [rx, ry, rw, rh];
          if (placed.some((p) => hits(rect, p))) continue;
          chosen = { rx, ry, rect };
          break;
        }
        if (!chosen) {
          // Crowded canvas: keep the label readable anyway, inside the canvas.
          const rx = it.px + gap + rw <= cw - 4 ? it.px + gap : Math.max(4, cw - rw - 4);
          const ry = clamp(it.py - rh / 2, 4, Math.max(4, ch - rh - 4));
          chosen = { rx, ry, rect: [rx, ry, rw, rh] };
        }
        const { rx, ry, rect } = chosen;
        // A line from the badge rim to the near edge of the pill shows which
        // mark the label belongs to.
        const lx = clamp(it.px, rx, rx + rw);
        const ly = clamp(it.py, ry, ry + rh);
        const dx = lx - it.px;
        const dy = ly - it.py;
        const len = Math.hypot(dx, dy);
        if (len > BADGE_R + 1) {
          ctx.beginPath();
          ctx.moveTo(it.px + (dx / len) * BADGE_R, it.py + (dy / len) * BADGE_R);
          ctx.lineTo(lx, ly);
          ctx.strokeStyle = it.color;
          ctx.globalAlpha = 0.9;
          ctx.lineWidth = 2.2;
          ctx.stroke();
          ctx.globalAlpha = 1;
        }
        ctx.fillStyle = "rgba(8, 9, 12, 0.93)";
        roundRect(rx, ry, rw, rh, 7);
        ctx.fill();
        ctx.strokeStyle = it.color;
        ctx.lineWidth = 2;
        ctx.stroke();
        ctx.fillStyle = it.color;
        ctx.textAlign = "left";
        ctx.textBaseline = "middle";
        ctx.fillText(text, rx + LABEL_PAD_X, ry + rh / 2 + 0.8);
        ctx.restore();
        placed.push(rect);
      });
    }

    paintFocusTarget(L, sx, sy);
  }

  /* --------------------------------------------------- guide pointer icons */

  // A touch screen has no mouse pointer to change on hover. There the stage and
  // the report show a small picture of the pointer instead, so the same hint is
  // there without a mouse. A touch on a hybrid screen turns the pictures on too.
  const noHoverScreen = window.matchMedia ? window.matchMedia("(hover: none)") : { matches: false };
  let sawTouch = false;
  const touchPointer = () => !!(sawTouch || noHoverScreen.matches);

  // The arrow picture of each pointer a guide button shows: the resize arrow
  // across a line, a diagonal resize arrow on a corner, and the four-way move
  // arrow on the centre button.
  const POINTER_PATHS = {
    "ew-resize": "M1.5 8h13M1.5 8l3-3M1.5 8l3 3M14.5 8l-3-3M14.5 8l-3 3",
    "ns-resize": "M8 1.5v13M8 1.5l-3 3M8 1.5l3 3M8 14.5l-3-3M8 14.5l3 3",
    "nwse-resize": "M2.5 2.5l11 11M2.5 2.5v4.2M2.5 2.5h4.2M13.5 13.5v-4.2M13.5 13.5h-4.2",
    "nesw-resize": "M13.5 2.5l-11 11M13.5 2.5h-4.2M13.5 2.5v4.2M2.5 13.5h4.2M2.5 13.5v-4.2",
    "move": "M8 1.5v13M1.5 8h13M8 1.5 5.7 3.8M8 1.5l2.3 2.3M8 14.5l-2.3-2.3M8 14.5l2.3-2.3M1.5 8l2.3-2.3M1.5 8l2.3 2.3M14.5 8l-2.3-2.3M14.5 8l-2.3 2.3",
    "grab": "M4.5 8.2V3.5a0.9 0.9 0 0 1 1.8 0v3.4M6.3 6.9V2.6a0.9 0.9 0 0 1 1.8 0v4.2M8.1 6.8V3.1a0.9 0.9 0 0 1 1.8 0v3.7M9.9 6.8V4.9a0.9 0.9 0 0 1 1.8 0v3.8c0 0.3 0 0.6-0.1 0.8M11.6 9.5v2.4c0 2.2-1.4 3.7-3.6 3.7H6.7c-1.7 0-3-0.7-3.9-2L1.6 11.7a0.95 0.95 0 0 1 1.5-1.2l1.4 1.5",
  };

  // The pointer picture beside a button. CSS shows it on a touch screen only.
  function pointerIcon(cursor) {
    const d = POINTER_PATHS[cursor];
    if (!d) return "";
    return `<span class="ptr" aria-hidden="true"><svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="${d}"/></svg></span>`;
  }

  // The mouse pointer for a handle under the pointer: a line gets the resize
  // arrow across it, a corner a diagonal resize arrow and the centre button
  // the four-way move arrow. The outline buttons follow the same idea.
  function cursorFor(hit) {
    if (!hit) return "";
    if (hit.kind === "line") return hit.id === "left" || hit.id === "right" ? "ew-resize" : "ns-resize";
    if (hit.kind === "corner") return hit.id === "tl" || hit.id === "br" ? "nwse-resize" : "nesw-resize";
    if (hit.kind === "center") return "move";
    if (hit.kind === "edge") return hit.index === 1 || hit.index === 3 ? "ew-resize" : "ns-resize";
    if (hit.kind === "quad") return hit.index === 0 || hit.index === 2 ? "nwse-resize" : "nesw-resize";
    if (hit.kind === "bow") return hit.index === 1 || hit.index === 3 ? "ew-resize" : "ns-resize";
    if (hit.kind === "grow") return "nwse-resize";
    if (hit.kind === "frame") return "move";
    return "grab";
  }

  // The pointer of the selected border-guide handle.
  function selectedCursor(sel) {
    return cursorFor(sel) || "ew-resize";
  }

  // On a touch screen, a small picture of the pointer sits beside the selected
  // border-guide handle. It keeps one screen size, like the handle itself.
  function paintPointerBadge(L, x, y, cursor) {
    const d = POINTER_PATHS[cursor];
    if (!d || typeof Path2D !== "function") return;
    // The badge sits on its handle. When zoom pushes the handle off the canvas,
    // the badge hides with it instead of sticking to the canvas edge.
    if (x < 0 || y < 0 || x > L.cw || y > L.ch) return;
    const half = 11;
    const bx = clamp(x, half + 3, Math.max(half + 3, L.cw - half - 3));
    const by = clamp(y, half + 3, Math.max(half + 3, L.ch - half - 3));
    ctx.save();
    ctx.translate(bx, by);
    roundRect(-half, -half, half * 2, half * 2, 5);
    ctx.fillStyle = "rgba(8, 9, 12, 0.92)";
    ctx.fill();
    ctx.strokeStyle = "#f59e0b";
    ctx.lineWidth = 1.6;
    ctx.stroke();
    ctx.translate(-10, -10);
    ctx.scale(1.25, 1.25);
    ctx.strokeStyle = "#fde68a";
    ctx.lineWidth = 1.5;
    ctx.lineCap = "round";
    ctx.lineJoin = "round";
    ctx.stroke(new Path2D(d));
    ctx.restore();
  }

  function paintIgnoredSpots(sx, sy, L) {
    const excluded = state.ignored[state.side] || [];
    if (!excluded.length) return;
    ctx.save();
    ctx.strokeStyle = "#22d3ee";
    ctx.fillStyle = "rgba(34, 211, 238, 0.22)";
    ctx.lineWidth = 1.2;
    for (const p of excluded) {
      const rr = Math.max(3, p.r * L.s);
      ctx.beginPath();
      ctx.arc(sx(p.x), sy(p.y), rr, 0, Math.PI * 2);
      ctx.fill();
      ctx.stroke();
    }
    ctx.restore();
  }

  function paintGradePointer(L, sx, sy, f, sel, cx, cy, centreR) {
    if (!touchPointer() || !sel) return;
    let bx = sx((f.left + f.right) / 2);
    let by = sy((f.top + f.bottom) / 2);
    if (sel.kind === "center") {
      bx = cx + centreR + 20;
      by = cy;
    } else if (sel.kind === "corner") {
      const atLeft = sel.id === "tl" || sel.id === "bl";
      const atTop = sel.id === "tl" || sel.id === "tr";
      bx = sx(atLeft ? f.left : f.right) + (atLeft ? 22 : -22);
      by = sy(atTop ? f.top : f.bottom) + (atTop ? 22 : -22);
    } else if (sel.id === "left") bx = sx(f.left) + 20;
    else if (sel.id === "right") bx = sx(f.right) - 20;
    else if (sel.id === "top") by = sy(f.top) + 20;
    else if (sel.id === "bottom") by = sy(f.bottom) - 20;
    paintPointerBadge(L, bx, by, selectedCursor(sel));
  }

  function paintCardCentre(L, sx, sy, cx, cy, W, H) {
    const ccx = sx(W / 2);
    const ccy = sy(H / 2);
    ctx.save();
    ctx.setLineDash([3, 3]);
    ctx.strokeStyle = "rgba(56, 189, 248, 0.9)";
    ctx.lineWidth = 1.2;
    ctx.beginPath();
    ctx.moveTo(ccx - 11, ccy); ctx.lineTo(ccx + 11, ccy);
    ctx.moveTo(ccx, ccy - 11); ctx.lineTo(ccx, ccy + 11);
    ctx.stroke();
    ctx.restore();
    // The tie to the frame centre is drawn only while that centre is in view;
    // at high zoom it would run off to a point the viewer cannot see.
    const inView = cx >= 0 && cy >= 0 && cx <= L.cw && cy <= L.ch;
    if (inView && Math.hypot(cx - ccx, cy - ccy) > 5) {
      ctx.save();
      ctx.strokeStyle = "rgba(56, 189, 248, 0.55)";
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(ccx, ccy);
      ctx.lineTo(cx, cy);
      ctx.stroke();
      ctx.restore();
    }
  }

  function paintGrade(res, L) {
    const f = state.frames[state.side];
    if (!f) return;
    const W = res.rect.w;
    const H = res.rect.h;
    const sx = (x) => L.tx + x * L.s;
    const sy = (y) => L.ty + y * L.s;

    paintCornerShape(res, L, sx, sy, W, H);
    paintDefectsAndZones(res, L, sx, sy);

    paintIgnoredSpots(sx, sy, L);

    // Outer card edge reference (coral-red)
    ctx.save();
    ctx.strokeStyle = "#fb7185";
    ctx.lineWidth = 1.8;
    ctx.strokeRect(sx(0) + 0.9, sy(0) + 0.9, Math.max(1, W * L.s - 1.8), Math.max(1, H * L.s - 1.8));
    ctx.restore();

    const sel = state.selected;
    const lines = [
      { id: "left", vertical: true, x: f.left },
      { id: "right", vertical: true, x: f.right },
      { id: "top", vertical: false, y: f.top },
      { id: "bottom", vertical: false, y: f.bottom },
    ];

    for (const line of lines) {
      const active = sel && sel.kind === "line" && sel.id === line.id;
      const hover = state.hover && state.hover.kind === "line" && state.hover.id === line.id;
      const color = active ? "#fbbf24" : "#f59e0b";

      ctx.save();
      ctx.strokeStyle = color;
      ctx.globalAlpha = active || hover ? 1 : 0.88;
      ctx.lineWidth = active ? 3.4 : 2.2;
      ctx.beginPath();
      if (line.vertical) {
        ctx.moveTo(sx(line.x), sy(0));
        ctx.lineTo(sx(line.x), sy(H));
      } else {
        ctx.moveTo(sx(0), sy(line.y));
        ctx.lineTo(sx(W), sy(line.y));
      }
      ctx.stroke();
      ctx.restore();

      if (line.vertical) {
        hitList.push({ kind: "line", id: line.id, x1: sx(line.x), y1: sy(0), x2: sx(line.x), y2: sy(H) });
      } else {
        hitList.push({ kind: "line", id: line.id, x1: sx(0), y1: sy(line.y), x2: sx(W), y2: sy(line.y) });
      }
    }

    // Corner buttons and the round centre button are the handles of the
    // centering frame. Like the outline guide buttons, they are drawn in fixed
    // screen pixels with a wide press circle, so the stage zoom never shrinks
    // them and each one is easy to press.
    const FRAME_CORNER_R = 7;     // radius of an amber frame corner button, px
    const FRAME_CENTRE_R = 12;    // radius of the round amber centre button, px
    const FRAME_HIT = 19;         // press radius round a frame handle, px
    const corners = {
      tl: [f.left, f.top],
      tr: [f.right, f.top],
      bl: [f.left, f.bottom],
      br: [f.right, f.bottom],
    };
    for (const [id, [x, y]] of Object.entries(corners)) {
      const px = sx(x);
      const py = sy(y);
      const hot = (state.drag && state.drag.kind === "corner" && state.drag.id === id) ||
        (state.hover && state.hover.kind === "corner" && state.hover.id === id) ||
        (sel && sel.kind === "corner" && sel.id === id);
      ctx.save();
      ctx.beginPath();
      ctx.arc(px, py, FRAME_CORNER_R, 0, Math.PI * 2);
      ctx.fillStyle = hot ? "#fde68a" : "#f59e0b";
      ctx.fill();
      ctx.strokeStyle = "rgba(8, 9, 12, 0.92)";
      ctx.lineWidth = 2.6;
      ctx.stroke();
      ctx.beginPath();
      ctx.arc(px, py, 2, 0, Math.PI * 2);
      ctx.fillStyle = "rgba(8, 9, 12, 0.65)";
      ctx.fill();
      ctx.restore();
      hitList.push({ kind: "corner", id, x: px, y: py, r: FRAME_HIT });
    }

    const cx = sx((f.left + f.right) / 2);
    const cy = sy((f.top + f.bottom) / 2);
    const cActive = sel && sel.kind === "center";
    const cHot = cActive ||
      (state.drag && state.drag.kind === "center") ||
      (state.hover && state.hover.kind === "center");
    ctx.save();
    ctx.beginPath();
    ctx.arc(cx, cy, FRAME_CENTRE_R, 0, Math.PI * 2);
    ctx.fillStyle = cHot ? "#3a2c0a" : "#0b1220";
    ctx.fill();
    ctx.strokeStyle = "rgba(8, 9, 12, 0.9)";
    ctx.lineWidth = 5;
    ctx.stroke();
    ctx.strokeStyle = cHot ? "#fde68a" : "#fbbf24";
    ctx.lineWidth = 3;
    ctx.stroke();
    ctx.lineWidth = 2.6;
    ctx.lineCap = "round";
    ctx.beginPath();
    ctx.moveTo(cx - 6, cy); ctx.lineTo(cx + 6, cy);
    ctx.moveTo(cx, cy - 6); ctx.lineTo(cx, cy + 6);
    ctx.stroke();
    ctx.restore();
    hitList.push({ kind: "center", x: cx, y: cy, r: FRAME_HIT });

    paintGradePointer(L, sx, sy, f, sel, cx, cy, FRAME_CENTRE_R);
    paintCardCentre(L, sx, sy, cx, cy, W, H);
  }

  function paintLoupe(L, img, p) {
    const R = 92;
    const Z = state.loupeZoom;
    let cx = p.x + 126;
    let cy = p.y - 126;
    if (cx + R > L.cw - 8) cx = p.x - 126;
    if (cy - R < 8) cy = p.y + 126;
    cx = clamp(cx, R + 8, L.cw - R - 8);
    cy = clamp(cy, R + 8, L.ch - R - 8);

    const u = screenToImage(p.x, p.y, L);
    const span = (2 * R) / (L.s * Z);

    ctx.save();
    ctx.beginPath();
    ctx.arc(cx, cy, R, 0, Math.PI * 2);
    ctx.clip();
    ctx.fillStyle = "#08090c";
    ctx.fillRect(cx - R, cy - R, R * 2, R * 2);
    // Past 12x the card image has no more pixels to give, so the loupe stops
    // interpolating and shows the real sensor pixels instead of a smooth blur.
    ctx.imageSmoothingEnabled = !state.pixel && Z < 12;
    ctx.drawImage(img, u.x - span / 2, u.y - span / 2, span, span, cx - R, cy - R, R * 2, R * 2);

    // Open-center precision reticle so exact pixel under cursor stays clear
    const gap = 8;
    ctx.strokeStyle = "rgba(56, 189, 248, 0.65)";
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(cx - R, cy); ctx.lineTo(cx - gap, cy);
    ctx.moveTo(cx + gap, cy); ctx.lineTo(cx + R, cy);
    ctx.moveTo(cx, cy - R); ctx.lineTo(cx, cy - gap);
    ctx.moveTo(cx, cy + gap); ctx.lineTo(cx, cy + R);
    ctx.stroke();

    ctx.strokeStyle = "rgba(245, 158, 11, 0.7)";
    ctx.strokeRect(cx - 2.5, cy - 2.5, 5, 5);
    ctx.restore();

    ctx.save();
    ctx.beginPath();
    ctx.arc(cx, cy, R, 0, Math.PI * 2);
    ctx.strokeStyle = state.outline ? "#38bdf8" : "#f59e0b";
    ctx.lineWidth = 2;
    ctx.stroke();

    // Magnification badge on rim
    const magText = `${Z}× · ${Math.round(u.x)},${Math.round(u.y)}`;
    ctx.font = "600 9.5px 'JetBrains Mono', monospace";
    const tw = ctx.measureText(magText).width;
    const bx = cx - tw / 2 - 6;
    const by = cy + R - 10;
    ctx.fillStyle = "rgba(8, 9, 12, 0.92)";
    roundRect(bx, by - 7, tw + 12, 15, 4);
    ctx.fill();
    ctx.strokeStyle = "rgba(255, 255, 255, 0.16)";
    ctx.lineWidth = 1;
    ctx.stroke();
    ctx.fillStyle = "#f3f4f6";
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText(magText, cx, by + 0.5);
    ctx.restore();
  }

  function paintCornerShape(res, L, sx, sy, W, H) {
    // A card with square corners has no rounded corner shape to show: the
    // corner wedges stay off the stage.
    if (state.cornerShape === "square") return;
    const radii = res.corner_radius || {};
    const corners = [
      ["tl", 1, 1], ["tr", -1, 1], ["bl", 1, -1], ["br", -1, -1],
    ];
    ctx.save();
    ctx.strokeStyle = "rgba(56, 189, 248, 0.85)";
    ctx.lineWidth = Math.max(1.5, 2.8 * L.s);
    for (const [name, sxDir, syDir] of corners) {
      const radius = Number(radii[name]);
      if (!(radius > 0)) continue;
      const r = radius;
      const cx = sxDir > 0 ? r : W - r;
      const cy = syDir > 0 ? r : H - r;
      const outer = { tl: [0, 0], tr: [W, 0], bl: [0, H], br: [W, H] }[name];
      const edge = { tl: [r, 0], tr: [W - r, 0], bl: [0, H - r], br: [W, H - r] }[name];
      const arc = {
        tl: [-Math.PI / 2, -Math.PI, true],
        tr: [-Math.PI / 2, 0, false],
        bl: [Math.PI, Math.PI / 2, true],
        br: [0, Math.PI / 2, false],
      }[name];
      ctx.beginPath();
      ctx.moveTo(sx(outer[0]), sy(outer[1]));
      ctx.lineTo(sx(edge[0]), sy(edge[1]));
      ctx.arc(sx(cx), sy(cy), r * L.s, arc[0], arc[1], arc[2]);
      ctx.lineTo(sx(outer[0]), sy(outer[1]));
      ctx.closePath();
      ctx.stroke();
    }
    ctx.restore();
  }

  /* --------------------------------------------------------------- hit test */

  function distToSegment(px, py, x1, y1, x2, y2) {
    const dx = x2 - x1;
    const dy = y2 - y1;
    const len = dx * dx + dy * dy;
    let t = len ? ((px - x1) * dx + (py - y1) * dy) / len : 0;
    t = clamp(t, 0, 1);
    return Math.hypot(px - (x1 + t * dx), py - (y1 + t * dy));
  }

  function pick(px, py) {
    for (const h of hitList) {
      if (h.kind === "center" && Math.hypot(px - h.x, py - h.y) <= h.r) return h;
    }
    // The whole-frame handles win over corner marks when both sit near the
    // stage edge (a clamped handle can overlap its corner's hit circle).
    for (const h of hitList) {
      if ((h.kind === "rotate" || h.kind === "grow") && Math.hypot(px - h.x, py - h.y) <= h.r) return h;
    }
    // Among the point handles in reach, the nearest one is pressed. Bigger
    // press circles can overlap (a bow diamond and its blue edge bar), and the
    // nearest rule keeps each button answering on its own side.
    let best = null;
    let bestD = Infinity;
    for (const h of hitList) {
      if (h.kind === "center" || h.kind === "line" || h.kind === "frame" || h.r == null) continue;
      const d = Math.hypot(px - h.x, py - h.y);
      if (d <= h.r && d < bestD) { best = h; bestD = d; }
    }
    if (best) return best;
    for (const h of hitList) {
      if (h.kind === "line" && distToSegment(px, py, h.x1, h.y1, h.x2, h.y2) <= 10) return h;
      if (h.kind === "frame" && distToSegment(px, py, h.x1, h.y1, h.x2, h.y2) <= 8) return h;
    }
    return null;
  }

  function localPoint(ev) {
    const r = canvas.getBoundingClientRect();
    return { x: ev.clientX - r.left, y: ev.clientY - r.top };
  }

  function frameLimits(res) {
    return { W: res.rect.w, H: res.rect.h };
  }

  function moveLine(id, value) {
    const res = state.results[state.side];
    if (!res) return;
    const f = state.frames[state.side];
    const { W, H } = frameLimits(res);
    if (id === "left") f.left = clamp(value, 1, f.right - MIN_GAP);
    if (id === "right") f.right = clamp(value, f.left + MIN_GAP, W - 1);
    if (id === "top") f.top = clamp(value, 1, f.bottom - MIN_GAP);
    if (id === "bottom") f.bottom = clamp(value, f.top + MIN_GAP, H - 1);
    state.frameDirty[state.side] = true;
  }

  function moveCenter(dx, dy) {
    const res = state.results[state.side];
    if (!res) return;
    const f = state.frames[state.side];
    const { W, H } = frameLimits(res);
    const ddx = clamp(dx, 1 - f.left, (W - 1) - f.right);
    const ddy = clamp(dy, 1 - f.top, (H - 1) - f.bottom);
    f.left += ddx; f.right += ddx; f.top += ddy; f.bottom += ddy;
    state.frameDirty[state.side] = true;
  }

  function nudgeSelected(dx, dy) {
    const res = state.results[state.side];
    if (!res) return false;
    if (!state.outline && !touchCentering()) return false;
    if (state.outline) {
      const q = (state.draftQuad || res.quad).map((pt) => [pt[0], pt[1]]);
      const edge = state.selectedOutlineEdge;
      if (edge != null) {
        // The selected edge moves across itself only, so the arrow that points
        // across it moves it and an arrow along it does nothing. Shift still
        // gives the ten-pixel step.
        const i0 = clamp(edge, 0, 3);
        const i1 = (i0 + 1) % 4;
        const ax = q[i1][0] - q[i0][0];
        const ay = q[i1][1] - q[i0][1];
        const length = Math.hypot(ax, ay) || 1;
        let nx = ay / length;
        let ny = -ax / length;
        const cx = (q[0][0] + q[1][0] + q[2][0] + q[3][0]) / 4;
        const cy = (q[0][1] + q[1][1] + q[2][1] + q[3][1]) / 4;
        const mx = (q[i0][0] + q[i1][0]) / 2;
        const my = (q[i0][1] + q[i1][1]) / 2;
        if ((mx - cx) * nx + (my - cy) * ny < 0) {
          nx = -nx;
          ny = -ny;
        }
        const move = clamp(dx * nx + dy * ny, -0.45 * length, 0.45 * length);
        for (const idx of [i0, i1]) {
          q[idx][0] = clamp(q[idx][0] + nx * move, 0, res.source.w - 1);
          q[idx][1] = clamp(q[idx][1] + ny * move, 0, res.source.h - 1);
        }
        state.draftQuad = q;
        updateGrasp(res);
        draw();
        return true;
      }
      const idx = clamp(state.selectedOutlineCorner, 0, 3);
      q[idx][0] = clamp(q[idx][0] + dx, 0, res.source.w - 1);
      q[idx][1] = clamp(q[idx][1] + dy, 0, res.source.h - 1);
      state.draftQuad = q;
      updateGrasp(res);
      draw();
      return true;
    }
    if (!state.selected) return false;
    const f = state.frames[state.side];
    if (!f) return false;
    if (state.selected.kind === "center") {
      moveCenter(dx, dy);
    } else if (state.selected.kind === "line") {
      const id = state.selected.id;
      if (id === "left" || id === "right") moveLine(id, f[id] + dx);
      else moveLine(id, f[id] + dy);
    } else if (state.selected.kind === "corner") {
      const id = state.selected.id;
      moveLine(id === "tl" || id === "bl" ? "left" : "right", f[id === "tl" || id === "bl" ? "left" : "right"] + dx);
      moveLine(id === "tl" || id === "tr" ? "top" : "bottom", f[id === "tl" || id === "tr" ? "top" : "bottom"] + dy);
    }
    draw();
    updateCenteringCard();
    scheduleGrade(180);
    return true;
  }

  /* --------------------------------------------------------------- pointers */

  const touchPoints = new Map();
  let pinch = null;

  function beginPinch() {
    const points = [...touchPoints.values()];
    if (points.length < 2) return;
    const [a, b] = points;
    pinch = {
      distance: Math.max(1, Math.hypot(b.x - a.x, b.y - a.y)),
      midpoint: { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 },
    };
    state.drag = null;
    canvas.classList.remove("panning");
  }

  function updatePinch() {
    if (!pinch || touchPoints.size < 2) return;
    const [a, b] = [...touchPoints.values()];
    const distance = Math.max(1, Math.hypot(b.x - a.x, b.y - a.y));
    const midpoint = { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 };
    const factor = distance / pinch.distance;
    zoomAt(factor, pinch.midpoint.x, pinch.midpoint.y);
    const L = layout();
    if (L) {
      state.view.x = clamp(state.view.x - (midpoint.x - pinch.midpoint.x) / (L.w * L.s), 0, 1);
      state.view.y = clamp(state.view.y - (midpoint.y - pinch.midpoint.y) / (L.h * L.s), 0, 1);
    }
    pinch.distance = distance;
    pinch.midpoint = midpoint;
    draw();
  }

  canvas.addEventListener("pointerdown", async (ev) => {
    const res = state.results[state.side];
    if (!res) return;
    const p = localPoint(ev);
    if (state.excludePick) {
      const L0 = layout();
      if (!L0) return;
      const ip = screenToImage(p.x, p.y, L0);
      if (ip.x >= 0 && ip.y >= 0 && ip.x < res.rect.w && ip.y < res.rect.h) {
        const list = state.ignored[state.side] || (state.ignored[state.side] = []);
        // One spot for one press: stop picking before the await, so a quick
        // second tap cannot add another spot.
        state.excludePick = false;
        syncChrome();
        const snapped = await pixelHit(res, ip.x, ip.y, Math.min(60, 14 / L0.s));
        const spot = snapped || { x: Math.round(ip.x), y: Math.round(ip.y) };
        list.push({ x: spot.x, y: spot.y, r: 8 });
        toast(snapped ? "Spot left out of the grade" : "No mark there · spot left out of the grade anyway");
        analyze(state.side, res.warp_quad || res.quad, true, null, true);
      }
      return;
    }
    if (ev.pointerType === "touch") {
      if (!sawTouch) {
        sawTouch = true;
        document.body.classList.add("touch-guide");
      }
      touchPoints.set(ev.pointerId, p);
      canvas.setPointerCapture(ev.pointerId);
      if (touchPoints.size === 2) beginPinch();
      if (touchPoints.size >= 2) {
        ev.preventDefault();
        return;
      }
    }
    const L = layout();
    if (!L) return;
    const hit = pick(p.x, p.y);

    if (hit) {
      if (!state.outline && !state.rawPeek && !touchCentering()) return;
      haptic(8);
      canvas.setPointerCapture(ev.pointerId);
      if (state.outline && hit.kind === "rotate") {
        const start = (state.draftQuad || res.quad).map((pt) => [pt[0], pt[1]]);
        const ip = screenToImage(p.x, p.y, L);
        const centre = quadCentre(start);
        state.selectedOutlineEdge = null;
        state.drag = {
          kind: "rotate",
          start,
          centre,
          startAngle: Math.atan2(ip.y - centre[1], ip.x - centre[0]),
        };
      } else if (state.outline && hit.kind === "grow") {
        const start = (state.draftQuad || res.quad).map((pt) => [pt[0], pt[1]]);
        const ip = screenToImage(p.x, p.y, L);
        const centre = quadCentre(start);
        state.selectedOutlineEdge = null;
        state.drag = {
          kind: "grow",
          start,
          centre,
          startDist: Math.max(1, Math.hypot(ip.x - centre[0], ip.y - centre[1])),
        };
      } else if (state.outline && hit.kind === "frame") {
        const start = (state.draftQuad || res.quad).map((pt) => [pt[0], pt[1]]);
        const ip = screenToImage(p.x, p.y, L);
        state.selectedOutlineEdge = null;
        state.drag = { kind: "frame", start, at: ip };
      } else if (state.outline && hit.kind === "bow") {
        state.drag = { kind: "bow", index: hit.index };
      } else if (state.outline && hit.kind === "edge") {
        // The whole side moves together from where it started, so the drag reads
        // as one line sliding, not as two corners being pulled apart.
        const start = (state.draftQuad || res.quad).map((pt) => [pt[0], pt[1]]);
        const ip = screenToImage(p.x, p.y, L);
        state.selectedOutlineEdge = hit.index;
        state.drag = { kind: "edge", index: hit.index, start, at: ip };
        draw();
      } else if (state.outline && hit.kind === "quad") {
        const ip = screenToImage(p.x, p.y, L);
        const q = state.draftQuad || res.quad;
        state.selectedOutlineCorner = hit.index;
        state.selectedOutlineEdge = null;
        state.drag = {
          kind: "quad",
          index: hit.index,
          handleOffsetX: hit.offsetX || 0,
          handleOffsetY: hit.offsetY || 0,
          grabOffsetX: ip.x - (q[hit.index][0] + (hit.offsetX || 0)),
          grabOffsetY: ip.y - (q[hit.index][1] + (hit.offsetY || 0)),
        };
      } else if (!state.outline && !state.rawPeek) {
        state.selected = hit.kind === "line"
          ? { kind: "line", id: hit.id }
          : hit.kind === "corner"
            ? { kind: "corner", id: hit.id }
            : { kind: "center" };
        const ip = screenToImage(p.x, p.y, L);
        const f = state.frames[state.side];
        state.drag = {
          kind: hit.kind,
          id: hit.id,
          start: ip,
          frame: { ...f },
        };
        updateCenteringCard();
      }
      syncCanvasTouch();
      draw();
      return;
    }

    canvas.setPointerCapture(ev.pointerId);
    state.drag = {
      kind: "pan",
      startClient: { x: p.x, y: p.y },
      view: { ...state.view },
      s: L.s,
    };
    canvas.classList.add("panning");
  });

  canvas.addEventListener("pointermove", (ev) => {
    const p = localPoint(ev);
    if (ev.pointerType === "touch" && touchPoints.has(ev.pointerId)) {
      touchPoints.set(ev.pointerId, p);
      if (pinch) {
        ev.preventDefault();
        updatePinch();
        return;
      }
    }
    state.pointer = p;
    const L = layout();
    const res = state.results[state.side];
    if (!L || !res) return;

    const ip = screenToImage(p.x, p.y, L);
    const info = $("#cursorinfo");
    const scale = res.source_scale || 1;
    if (ip.x >= 0 && ip.y >= 0 && ip.x <= L.w && ip.y <= L.h) {
      if (state.outline || state.rawPeek) {
        info.textContent = `photo ${Math.round(ip.x)}, ${Math.round(ip.y)} px`;
      } else {
        info.textContent = `${ip.x.toFixed(1)}, ${ip.y.toFixed(1)} px · photo ${Math.round(ip.x * scale)}, ${Math.round(ip.y * scale)}`;
      }
    } else {
      info.textContent = "";
    }

    if (state.drag) {
      const d = state.drag;
      if (d.kind === "pan") {
        const dx = p.x - d.startClient.x;
        const dy = p.y - d.startClient.y;
        state.view.x = clamp(d.view.x - dx / (L.w * d.s), 0, 1);
        state.view.y = clamp(d.view.y - dy / (L.h * d.s), 0, 1);
        draw();
        return;
      }
      if (d.kind === "rotate") {
        const angle = Math.atan2(ip.y - d.centre[1], ip.x - d.centre[0]);
        const delta = Math.atan2(Math.sin(angle - d.startAngle), Math.cos(angle - d.startAngle));
        d.angle = delta;
        state.draftQuad = rotateQuad(d.start, d.centre, delta);
        updateGrasp(res);
        draw();
        return;
      }
      if (d.kind === "grow") {
        const dist = Math.hypot(ip.x - d.centre[0], ip.y - d.centre[1]);
        const factor = clamp(dist / d.startDist, 0.2, 5);
        d.factor = factor;
        state.draftQuad = d.start.map(([x, y]) => [
          d.centre[0] + (x - d.centre[0]) * factor,
          d.centre[1] + (y - d.centre[1]) * factor,
        ]);
        updateGrasp(res);
        draw();
        return;
      }
      if (d.kind === "frame") {
        const dx = ip.x - d.at.x;
        const dy = ip.y - d.at.y;
        state.draftQuad = d.start.map(([x, y]) => [x + dx, y + dy]);
        updateGrasp(res);
        draw();
        return;
      }
      if (d.kind === "quad") {
        let cornerX = clamp(ip.x - d.handleOffsetX - d.grabOffsetX, 0, res.source.w - 1);
        let cornerY = clamp(ip.y - d.handleOffsetY - d.grabOffsetY, 0, res.source.h - 1);
        // The corner goes exactly where the pointer puts it: it never snaps.
        const q = (state.draftQuad || res.quad).map((pt) => [pt[0], pt[1]]);
        q[d.index] = [cornerX, cornerY];
        state.draftQuad = q;
        updateGrasp(res);
        draw();
        return;
      }
      if (d.kind === "edge") {
        const start = d.start;
        const side = outlineSides(start, L)[d.index];
        // How far the pointer sits across the line, in screen pixels, from where
        // it was pressed. Only that motion counts: a top or bottom edge then
        // moves up and down, a left or right edge moves side to side, and the
        // edge stays under the pointer while it is dragged.
        const across = (pt) => (L.tx + pt.x * L.s - side.mx) * side.nx
          + (L.ty + pt.y * L.s - side.my) * side.ny;
        const shift = (across(ip) - across(d.at)) / Math.max(L.s, 1e-6);
        const i0 = d.index;
        const i1 = (d.index + 1) % 4;
        const length = Math.hypot(start[i1][0] - start[i0][0], start[i1][1] - start[i0][1]) || 1;
        const move = clamp(shift, -0.45 * length, 0.45 * length);
        const q = start.map((pt) => [pt[0], pt[1]]);
        for (const idx of [i0, i1]) {
          q[idx][0] = clamp(start[idx][0] + side.nx * move, 0, res.source.w - 1);
          q[idx][1] = clamp(start[idx][1] + side.ny * move, 0, res.source.h - 1);
        }
        state.draftQuad = q;
        updateGrasp(res);
        draw();
        return;
      }
      if (d.kind === "bow") {
        const q = state.draftQuad || res.quad;
        const side = outlineSides(q, L)[d.index];
        const px = L.tx + ip.x * L.s;
        const py = L.ty + ip.y * L.s;
        const dimensions = outlineDimensions(q);
        const limit = Math.max(2, BOW_MAX_FRAC * Math.min(dimensions.width, dimensions.height));
        const sag = clamp(
          ((px - side.mx) * side.nx + (py - side.my) * side.ny) / L.s,
          -limit,
          limit
        );
        const bow = (state.bowDraft || [0, 0, 0, 0]).slice();
        bow[d.index] = Math.round(sag * 10) / 10;
        state.bowDraft = bow;
        updateGrasp(res);
        draw();
        return;
      }
      if (d.kind === "line" || d.kind === "center" || d.kind === "corner") {
        if (!touchCentering()) { state.drag = null; syncCanvasTouch(); return; }
      }
      if (d.kind === "line") {
        if (d.id === "left" || d.id === "right") moveLine(d.id, ip.x);
        else moveLine(d.id, ip.y);
      } else if (d.kind === "center") {
        moveCenter(ip.x - d.start.x, ip.y - d.start.y);
        d.start = ip;
      } else if (d.kind === "corner") {
        moveLine(d.id === "tl" || d.id === "bl" ? "left" : "right", ip.x);
        moveLine(d.id === "tl" || d.id === "tr" ? "top" : "bottom", ip.y);
      }
      draw();
      updateCenteringCard();
      scheduleGrade(160);
      return;
    }

    const hit = pick(p.x, p.y);
    const prev = state.hover;
    const changed = (prev ? prev.kind : "") !== (hit ? hit.kind : "")
      || (prev && hit && (prev.id !== hit.id || prev.index !== hit.index));
    state.hover = hit;
    canvas.style.cursor = cursorFor(hit) || (state.view.z > 1 ? "move" : "crosshair");
    // Repaint when the pointer enters or leaves a button, so the button lights
    // up and its label shows before it is pressed.
    if (state.loupe || changed) draw();
  });

  function endDrag(ev) {
    if (ev && ev.pointerType === "touch") {
      touchPoints.delete(ev.pointerId);
      if (touchPoints.size < 2) pinch = null;
    }
    if (!state.drag) return;
    const wasPan = state.drag.kind === "pan";
    const wasFrame = !wasPan && state.drag.kind !== "quad" && state.drag.kind !== "bow"
      && state.drag.kind !== "edge" && state.drag.kind !== "rotate" && state.drag.kind !== "grow"
      && state.drag.kind !== "frame";
    state.drag = null;
    syncCanvasTouch();
    canvas.classList.remove("panning");
    if (wasFrame) {
      if (!window.QUOTA || window.QUOTA.unlimited || (Number(window.QUOTA.cards_left) || 0) > 0) {
        quotaClock.centeringUntil = performance.now() + CENTERING_IDLE_MS;
      }
      scheduleGrade(0);
    }
    if (ev && ev.pointerId != null && canvas.hasPointerCapture(ev.pointerId)) {
      canvas.releasePointerCapture(ev.pointerId);
    }
    draw();
  }

  canvas.addEventListener("pointerup", endDrag);
  canvas.addEventListener("pointercancel", endDrag);
  canvas.addEventListener("pointerleave", () => {
    const hadHover = !!state.hover;
    state.pointer = null;
    state.hover = null;
    if (state.loupe || hadHover) draw();
  });

  // A guide line dragged with a finger moves only the line: keep the page from
  // scrolling under the finger at the same time.
  canvas.addEventListener("touchmove", (ev) => {
    if (state.drag && state.drag.kind !== "pan") ev.preventDefault();
  }, { passive: false });

  canvas.addEventListener("wheel", (ev) => {
    if (!state.results[state.side]) return;
    // On a page that scrolls, the wheel scrolls the page until the stage is
    // zoomed in; Ctrl + wheel always zooms.
    if (!ev.ctrlKey && state.view.z <= 1.001 && pageScrolls()) return;
    ev.preventDefault();
    const p = localPoint(ev);
    zoomAt(ev.deltaY < 0 ? 1.12 : 1 / 1.12, p.x, p.y);
  }, { passive: false });

  /* -------------------------------------------------------------- keyboard */

  function toggleShortcutsModal(force) {
    const modal = $("#shortcuts-modal");
    const show = typeof force === "boolean" ? force : modal.hidden;
    modal.hidden = !show;
  }

  window.addEventListener("keydown", (ev) => {
    // Camera modal shortcuts
    if (!$("#modal").hidden) {
      if (ev.key === "Escape") {
        ev.preventDefault();
        closeCamera();
      } else if ((ev.key === " " || ev.key === "Enter") && !["SELECT", "BUTTON"].includes(document.activeElement.tagName)) {
        ev.preventDefault();
        shoot();
      } else if (ev.key === " " && document.activeElement && document.activeElement.id === "btn-shoot") {
        ev.preventDefault();
        shoot();
      }
      return;
    }

    if (!$("#shortcuts-modal").hidden) {
      if (ev.key === "Escape" || ev.key === "?") {
        ev.preventDefault();
        toggleShortcutsModal(false);
      }
      return;
    }

    const tag = (ev.target && ev.target.tagName) || "";
    if (tag === "SELECT" || tag === "INPUT" || tag === "TEXTAREA") return;
    if (ev.ctrlKey || ev.metaKey || ev.altKey) return;

    if (ev.key === "Escape" && state.view.z > 1.001) {
      ev.preventDefault();
      fitView();
      return;
    }

    if (ev.key === "?") {
      ev.preventDefault();
      toggleShortcutsModal();
      return;
    }

    if (ev.key === "f" || ev.key === "F") { ev.preventDefault(); switchSide("front"); return; }
    if (ev.key === "b" || ev.key === "B") { ev.preventDefault(); switchSide("back"); return; }

    const res = state.results[state.side];
    if (!res) return;

    if (ev.key === "l" || ev.key === "L") {
      ev.preventDefault();
      state.loupe = !state.loupe;
      $("#chk-loupe").checked = state.loupe;
      draw();
      return;
    }
    if (ev.key === "p" || ev.key === "P") {
      ev.preventDefault();
      state.pixel = !state.pixel;
      $("#chk-pixel").checked = state.pixel;
      draw();
      return;
    }
    if (ev.key === "d" || ev.key === "D") {
      ev.preventDefault();
      state.showDefects = !state.showDefects;
      $("#chk-defects").checked = state.showDefects;
      draw();
      return;
    }
    if (ev.key === "v" || ev.key === "V") {
      ev.preventDefault();
      const idx = FILTER_ORDER.indexOf(state.filter);
      setOpticalFilter(FILTER_ORDER[(idx + 1) % FILTER_ORDER.length]);
      return;
    }
    if (ev.key === "0") {
      ev.preventDefault();
      state.view = { z: 1, x: 0.5, y: 0.5 };
      updateZLabel();
      draw();
      return;
    }
    if (ev.key === "=" || ev.key === "+") { ev.preventDefault(); setZoom(state.view.z * 1.4); return; }
    if (ev.key === "-" || ev.key === "_") { ev.preventDefault(); setZoom(state.view.z / 1.4); return; }

    if (["1", "2", "3", "4"].includes(ev.key)) {
      ev.preventDefault();
      if (state.outline) {
        state.selectedOutlineCorner = Number(ev.key) - 1;
        state.selectedOutlineEdge = null;
        draw();
      } else {
        const ids = ["tl", "tr", "bl", "br"];
        jumpToCorner(ids[Number(ev.key) - 1]);
      }
      return;
    }

    const step = ev.shiftKey ? 10 : 1;
    let dx = 0;
    let dy = 0;
    if (ev.key === "ArrowLeft") dx = -step;
    else if (ev.key === "ArrowRight") dx = step;
    else if (ev.key === "ArrowUp") dy = -step;
    else if (ev.key === "ArrowDown") dy = step;
    else return;

    if (nudgeSelected(dx, dy)) {
      ev.preventDefault();
    }
  });

  /* ------------------------------------------------------------------ chrome */

  function setOpticalFilter(mode) {
    state.filter = mode;
    document.querySelectorAll("#filter-group .seg").forEach((b) => {
      b.classList.toggle("active", b.dataset.filter === mode);
    });
    syncChrome();
    draw();
  }

  function switchSide(side) {
    if (state.side === side) return;
    state.side = side;
    state.outline = false;
    state.outlineGrasped = false;
    state.rawPeek = false;
    state.draftQuad = null;
    state.bowDraft = null;
    state.focusTarget = null;
    state.view = { z: 1, x: 0.5, y: 0.5 };
    updateZLabel();
    updateTabs();
    syncEmpty();
    syncChrome();
    draw();
    renderPanel();
    scheduleGrade(0);
  }

  // Thumbnail carousel of the loaded front and back pictures. Clicking a
  // thumbnail or an arrow switches sides and loops front, back, front, back.
  let sideCarouselPhotos = { front: null, back: null };

  function renderSideCarousel() {
    const box = $("#side-carousel");
    const strip = $("#side-thumbs");
    if (!box || !strip) return;
    const sides = ["front", "back"].filter((side) => state.photos[side]);
    box.hidden = !sides.length;
    const samePhotos = sideCarouselPhotos.front === (state.photos.front || null)
      && sideCarouselPhotos.back === (state.photos.back || null);
    if (samePhotos && (strip.children.length || !sides.length)) {
      // Only the active side changed: update the buttons in place so keyboard
      // focus stays on the thumbnail that was pressed.
      Array.prototype.forEach.call(strip.children, (btn) => {
        const on = btn.dataset.side === state.side;
        btn.classList.toggle("active", on);
        btn.setAttribute("aria-pressed", on ? "true" : "false");
      });
      return;
    }
    sideCarouselPhotos = { front: state.photos.front || null, back: state.photos.back || null };
    strip.textContent = "";
    const prev = $("#side-prev");
    const next = $("#side-next");
    if (prev) prev.disabled = sides.length < 2;
    if (next) next.disabled = sides.length < 2;
    sides.forEach((side) => {
      const photo = state.photos[side];
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "side-thumb" + (side === state.side ? " active" : "");
      btn.dataset.side = side;
      btn.title = `Show the ${side} picture`;
      btn.setAttribute("aria-label", `Show the ${side} picture`);
      btn.setAttribute("aria-pressed", side === state.side ? "true" : "false");
      const img = document.createElement("img");
      img.src = photo.url;
      img.alt = `${side} side picture`;
      img.draggable = false;
      const label = document.createElement("span");
      label.textContent = side.charAt(0).toUpperCase() + side.slice(1);
      btn.appendChild(img);
      btn.appendChild(label);
      btn.addEventListener("click", () => {
        if (side !== state.side) switchSide(side);
      });
      strip.appendChild(btn);
    });
  }

  function stepSide(dir) {
    const sides = ["front", "back"].filter((side) => state.photos[side]);
    if (sides.length < 2) return;
    const idx = sides.indexOf(state.side);
    const nextSide = sides[(idx + (dir < 0 ? -1 : 1) + sides.length) % sides.length];
    if (nextSide) switchSide(nextSide);
  }

  function updateTabs() {
    document.querySelectorAll(".tab, .mtab").forEach((tab) => {
      const side = tab.dataset.side;
      tab.classList.toggle("active", side === state.side);
      tab.classList.toggle("has", !!state.results[side]);
    });
    const res = state.results[state.side];
    const flag = $("#sideflag");
    if (!res) flag.textContent = "";
    else if (res.detection.default_outline) flag.textContent = "default outline";
    else if (res.detection.auto) {
      const label = /surface/.test(res.detection.method || "") ? "surface edge " : "auto outline ";
      flag.textContent = label + Math.round((res.detection.confidence || 0) * 100) + "%";
    }
    else flag.textContent = /surface/.test(res.detection.method || "") ? "surface edge" : "manual outline";
    renderSideCarousel();
    syncMobileBar();
  }

  function syncMobileBar() {
    const anyLoaded = !!(state.results.front || state.results.back);
    $("#mobile-bar").hidden = !anyLoaded;
    const grades = state.grades;
    const g = grades && (grades.combined ? grades.combined.grade : (grades.sides && grades.sides[state.side] && grades.sides[state.side].grade));
    const el = $("#mobile-grade");
    el.textContent = g != null ? `${(grades.scale || state.scale).toUpperCase()} ${fmtGrade(g)} (estimate)` : "–";
    el.className = "mobile-bar-grade " + gradeClass(g);
  }

  function syncEmpty() {
    const has = !!state.results[state.side];
    const hasPhoto = !!state.photos[state.side];
    const any = !!(state.results.front || state.results.back);
    $("#empty").hidden = has;
    const cornerPickerBtn = $("#btn-corner-picker");
    if (cornerPickerBtn) cornerPickerBtn.hidden = !hasPhoto;
    $("#btn-clear-side").disabled = !has && !state.photos[state.side];
    $("#btn-clear").disabled = !any && !state.photos.front && !state.photos.back;
    syncMobileBar();
  }

  function syncChrome() {
    const has = !!state.results[state.side];
    $("#btn-reset-auto").hidden = !state.outline;
    const growth = state.growth[state.side] || 0;
    const growBtn = $("#btn-grow");
    if (growBtn) growBtn.disabled = !has || growth >= PERIMETER_MAX;
    const growReset = $("#btn-grow-reset");
    if (growReset) growReset.disabled = !has || growth <= 0;
    const perim = $("#outline-perimeter");
    if (perim && document.activeElement !== perim) perim.value = String(Math.round(growth));
    $("#btn-raw-peek").classList.toggle("active", state.rawPeek && !state.outline);
    $("#btn-raw-peek").disabled = !has || state.outline;
    $("#btn-loupe-mag").textContent = `${state.loupeZoom}×`;
    $("#btn-surface-edge").hidden = !has;
    $("#btn-exclude").hidden = !has;
    $("#btn-exclude").classList.toggle("primary", state.excludePick);
    $("#btn-exclude").textContent = state.excludePick ? "Click a spot…" : "Exclude spot";
    const nIgn = (state.ignored[state.side] || []).length;
    $("#btn-unexclude").hidden = !nIgn;
    $("#btn-unexclude").textContent = nIgn ? `Undo exclusions (${nIgn})` : "Undo exclusions";
    const cmap = has ? state.results[state.side].colour_map : null;
    $("#stagehint").textContent = state.outline
        ? (state.outlineGrasped
            ? "Card grasped · press Done to keep this outline · drag the border to adjust it again."
            : "Drag a pink corner button to its mark · green only when exactly on the card corners.")
        : state.rawPeek
          ? "Showing the original photo. Click Raw to return to the card view."
          : state.filter === "colour" && state.results[state.side]
            ? (cmap
                ? `Colour map · flat ink contoured every ${cmap.level} levels off the ink around it · blue ${cmap.level}, green ${2 * cmap.level}, amber ${3 * cmap.level}, orange ${4 * cmap.level}, red ${5 * cmap.level}, pink ${6 * cmap.level}+ · ${cmap.pct}% of flat ink is ${cmap.level}+ levels off.`
                : "Colour map: no map for this photo.")
            : "Drag amber frame lines, corner buttons or the round centre button · Arrow keys nudge 1 px (Shift = 10 px) · Click any finding to zoom.";
    syncCanvasTouch();
    syncSaveButtons();
  }

  /* ------------------------------------------------------------------ panel */

  function localCentering(res, f) {
    const W = res.rect.w;
    const H = res.rect.h;
    const left = f.left;
    const right = W - f.right;
    const top = f.top;
    const bottom = H - f.bottom;
    const lp = (100 * left) / Math.max(left + right, 1e-6);
    const tp = (100 * top) / Math.max(top + bottom, 1e-6);
    return {
      left, right, top, bottom,
      lp, rp: 100 - lp, tp, bp: 100 - tp,
      dx: Math.abs(lp - 50), dy: Math.abs(tp - 50),
    };
  }

  function bar(pct) {
    return `<span class="bar"><span class="fill" style="width:${clamp(pct, 0, 100).toFixed(2)}%"></span><span class="mid"></span></span>`;
  }

  function describeLimitingFactor(grades, heroSource) {
    if (!grades || !heroSource) return "Calculating subgrades…";
    if (heroSource.grade === 1 && (heroSource.measurable === false || (grades.sides && Object.values(grades.sides).some((s) => s && s.measurable === false)))) {
      return "Capped at 1.0 due to unmeasurable capture/outline";
    }
    const sub = heroSource.subgrades || {};
    const keys = [
      ["centering", "Centering"],
      ["corners", "Corners"],
      ["edges", "Edges"],
      ["surface", "Surface"],
    ];
    let minVal = Infinity;
    for (const [k] of keys) {
      if (sub[k] != null && sub[k] < minVal) minVal = sub[k];
    }
    if (!Number.isFinite(minVal)) return "Awaiting subgrade measurements";
    if (minVal >= 9.5) return "All subgrades ≥ 9.5 (gem-grade range)";

    const limiting = [];
    for (const [k, labelName] of keys) {
      if (sub[k] === minVal) {
        let sideTag = "";
        if (grades.sides && grades.sides.front && grades.sides.back) {
          const fv = grades.sides.front.subgrades && grades.sides.front.subgrades[k];
          const bv = grades.sides.back.subgrades && grades.sides.back.subgrades[k];
          if (fv === minVal && bv === minVal) sideTag = "Front & Back ";
          else if (fv === minVal) sideTag = "Front ";
          else if (bv === minVal) sideTag = "Back ";
        }
        limiting.push(`${sideTag}${labelName} (${fmtGrade(minVal)})`);
      }
    }
    return "Limited by " + limiting.slice(0, 2).join(" & ");
  }

  function subcells(sub, measured, provisional) {
    const keys = [
      ["centering", "Centering"],
      ["corners", "Corners"],
      ["edges", "Edges"],
      ["surface", "Surface"],
    ];
    const vals = {};
    for (const [k] of keys) {
      if (measured && measured[k] != null) vals[k] = measured[k];
      else if (sub && sub[k] != null) vals[k] = sub[k];
      else vals[k] = null;
    }
    const capped = measured && sub && keys.some(([k]) => measured[k] != null && sub[k] != null && measured[k] !== sub[k]);
    const provisionalKeys = new Set(
      (provisional && provisional.subgrades) || []
    );
    const cells = keys.map(([k, labelName]) => {
      const v = vals[k];
      const pct = v != null ? clamp((v / 10) * 100, 8, 100) : 0;
      const prov = provisionalKeys.has(k);
      return `<div class="subcell${prov ? " prov" : ""}">
        <div class="k">${labelName}</div>
        <div class="v ${gradeClass(v)}">${fmtGrade(v)}</div>
        <div class="subbar"><i class="${gradeBarClass(v)}" style="width:${pct.toFixed(0)}%"></i></div>
        ${prov ? '<div class="provtag">provisional</div>' : ""}
      </div>`;
    }).join("");
    const note = capped
      ? `<div class="hintline">The overall estimate is capped at 1 because wear could not be graded on this photo. Subgrades still show their own values.</div>`
      : "";
    return `<div class="subgrid">${cells}</div>${note}`;
  }

  function outlineCard(res) {
    const growth = state.growth[state.side] || 0;
    const det = res.detection || {};
    const method = det.default_outline ? "default" : det.auto ? "auto" : "manual";
    const scale = state.scaleShift[state.side] || zeroScale();
    const showScale = (v) => `${v > 0 ? "+" : ""}${v}`;
    const scaleButton = (axis, step, text, title) => {
      const cursor = axis === "width" ? "ew-resize" : "ns-resize";
      return `<button type="button" class="nbtn cur-${cursor}" data-scale-axis="${axis}" data-scale-step="${step}" title="${title}">${text}${pointerIcon(cursor)}</button>`;
    };
    return `<div class="card" id="outline-card">
      <h3>Outline <span class="right">${esc(method)}</span></h3>
      <div class="nudge-row">
        <label class="nudge-label">Perimeter</label>
        <span class="nudge-label">width</span>
        ${scaleButton("width", -1, "&minus;", "Make the outline narrower")}
        <b>${showScale(scale.width)}</b>
        ${scaleButton("width", 1, "+", "Make the outline wider")}
        <span class="nudge-label">length</span>
        ${scaleButton("length", -1, "&minus;", "Make the outline shorter")}
        <b>${showScale(scale.length)}</b>
        ${scaleButton("length", 1, "+", "Make the outline longer")}
        <button type="button" class="nbtn" id="btn-scale-reset" title="Reset the outline"${growth > 0 || scale.width || scale.length ? "" : " disabled"}>Reset</button>
      </div>
      <div class="hintline"><b class="legend-magenta">Pink corner buttons</b> sit on the outline corners: drag one onto a pink corner mark. Drag the thin border to move it, and the two round arrow buttons to tilt and grow it. The outline turns green (card grasped) only when it sits exactly on the card corners (within 0.05 photo px, with no bent side); a corner does not snap. <b class="legend-cyan">Blue bars</b> move one edge. <b class="legend-violet">Violet diamonds</b> bend a side. Every button keeps its size when the stage zooms.</div>
    </div>`;
  }

  // Scale the perimeter on its width or its length, the way a bow mark bends a
  // side: the card grows about its own centre and the measurement follows.
  async function moveScale(axis, step) {
    if (state.busy) return;
    const side = state.side;
    const res = state.results[side];
    if (!res) return;
    const base = state.edgeBase[side] || res.edge_quad || res.quad;
    if (!base) return;
    if (!state.scaleShift[side]) state.scaleShift[side] = zeroScale();
    const scale = state.scaleShift[side];
    const next = clamp(scale[axis] + step, -SCALE_MAX, SCALE_MAX);
    if (next === scale[axis]) return;
    const before = scale[axis];
    scale[axis] = next;
    renderPanel();
    const ok = await analyze(side, guideQuad(base, side), true, null, true, 0, true, true);
    if (!ok) {
      scale[axis] = before;
      renderPanel();
    }
  }

  function resetPerimeter() {
    if (state.busy) return;
    const side = state.side;
    const res = state.results[side];
    if (!res) return;
    const base = state.edgeBase[side];
    state.scaleShift[side] = zeroScale();
    renderPanel();
    if (!base) return;
    analyze(side, base, true, null, true, 0, true, true);
  }

  function centeringCard(res, sideGrades) {
    const f = state.frames[state.side];
    // Centering is always shown. When the photo gives no border to read, the
    // frame is the listed border frame placed on the card: the split it shows
    // is still this card's centering, so the numbers and the subgrade stay.
    const listed = res.centering_measured === false;
    const c = localCentering(res, f);
    const scale = res.source_scale || 1;
    const g = sideGrades && sideGrades.centering ? sideGrades.centering : null;
    const tag = listed ? `<span class="pill amber">border frame</span>` : "";
    const listedNote = listed
      ? `<div class="hintline">No border was found on this photo. Drag the frame to the card edge if it is off.</div>`
      : "";
    const tilt = res.border_tilt && res.border_tilt.worst ? res.border_tilt.worst : null;
    const tiltNote = tilt
      ? `<div class="hintline tilt-note"><b>Askew inner border.</b> The ${esc(tilt.side)} border is ${Number(tilt.px).toFixed(1)} px wider at the ${esc(tilt.wide_end)} than at the ${esc(tilt.narrow_end)} (${Number(tilt.pct).toFixed(2)}% of card width). This is a centering issue; the grade uses the border line at its mean width along the side.</div>`
      : "";

    const dPx = Math.abs(c.left - c.right);
    const dSrc = dPx * scale;
    const sel = state.selected || { kind: "line", id: "left" };
    const isSel = (kind, id) => (kind === "center" ? sel.kind === "center" : sel.kind === "line" && sel.id === id);

    const handleButtons = [
      ["line", "left", "Left", "ew-resize", "Select the left line"],
      ["line", "right", "Right", "ew-resize", "Select the right line"],
      ["line", "top", "Top", "ns-resize", "Select the top line"],
      ["line", "bottom", "Bottom", "ns-resize", "Select the bottom line"],
      ["center", "center", "Center", "move", "Select the centre button"],
    ].map(([kind, id, text, cursor, hint]) =>
      `<button type="button" class="hpill cur-${cursor} ${isSel(kind, id) ? "active" : ""}" data-sel-kind="${kind}" data-sel-id="${id}" title="${hint}">${text}${pointerIcon(cursor)}</button>`
    ).join("");

    // Each button carries the pointer of the handle it moves. A line moves
    // across itself and the centre and corners move on both axes, so the
    // centre and every corner get the four arrow buttons.
    const selCursor = selectedCursor(sel);
    const selName = sel.kind === "center" ? "center" : esc(sel.id || "line");
    const nudgeLabel = `<span class="nudge-label">Nudge ${selName}:${pointerIcon(selCursor)}</span>`;
    const nudgeButtons = sel.kind === "line"
      ? `${nudgeLabel}
         <button type="button" class="nbtn cur-${selCursor}" data-nudge-delta="-1">&minus;1</button>
         <button type="button" class="nbtn cur-${selCursor}" data-nudge-delta="-0.5">&minus;0.5</button>
         <button type="button" class="nbtn cur-${selCursor}" data-nudge-delta="0.5">+0.5</button>
         <button type="button" class="nbtn cur-${selCursor}" data-nudge-delta="1">+1</button>`
      : `${nudgeLabel}
         <button type="button" class="nbtn cur-ew-resize" data-nudge-x="-1" data-nudge-y="0" title="Move left 1 px">&larr;</button>
         <button type="button" class="nbtn cur-ns-resize" data-nudge-x="0" data-nudge-y="-1" title="Move up 1 px">&uarr;</button>
         <button type="button" class="nbtn cur-ns-resize" data-nudge-x="0" data-nudge-y="1" title="Move down 1 px">&darr;</button>
         <button type="button" class="nbtn cur-ew-resize" data-nudge-x="1" data-nudge-y="0" title="Move right 1 px">&rarr;</button>`;

    return `
    <div class="card" id="centering-card">
      <h3>Centering ${tag} <span class="right">${g && g.tolerance ? esc(g.tolerance + " rule") : ""}</span></h3>
      ${listedNote}
      ${tiltNote}
      <div class="row">
        <span class="label">L/R</span>
        <span class="val"><b>${c.left.toFixed(1)}</b> / ${c.right.toFixed(1)} px<span class="srcpx">${(c.left * scale).toFixed(0)} / ${(c.right * scale).toFixed(0)} photo px</span></span>
        ${bar(c.lp)}
        <span class="val">${c.lp.toFixed(1)} / ${c.rp.toFixed(1)}%</span>
      </div>
      <div class="row">
        <span class="label">T/B</span>
        <span class="val"><b>${c.top.toFixed(1)}</b> / ${c.bottom.toFixed(1)} px<span class="srcpx">${(c.top * scale).toFixed(0)} / ${(c.bottom * scale).toFixed(0)} photo px</span></span>
        ${bar(c.tp)}
        <span class="val">${c.tp.toFixed(1)} / ${c.bp.toFixed(1)}%</span>
      </div>
      <div class="deviation">
        <span class="dev">${Math.max(c.dx, c.dy).toFixed(2)}</span>
        <span class="devsub">
          pts off 50:50 · worst axis
          <br>${dPx.toFixed(1)} px diff (${dSrc.toFixed(0)} photo px) · ×${scale.toFixed(2)} scale
        </span>
        <span class="devgrade ${gradeClass(g ? g.grade : null)}">${fmtGrade(g ? g.grade : null)}</span>
      </div>
      <div class="handle-bar">
        <div class="handle-pills">${handleButtons}</div>
        <div class="nudge-row">
          ${nudgeButtons}
          <button type="button" class="btn ghost btn-reset-inline" id="btn-reset-frame" title="Reset frame">Reset frame</button>
        </div>
      </div>
      <div class="hintline"><b class="legend-red">coral</b> = outer card edge, <b class="legend-amber">amber</b> = inner border and its drag buttons, <b class="legend-cyan">cyan</b> = card centre. Every button keeps its size when the stage zooms.</div>
    </div>`;
  }

  function cornersCard(sideGrades, res) {
    const items = (sideGrades && sideGrades.corners && sideGrades.corners.items) || [];
    const rawCorners = (res.metrics && res.metrics.corners) || {};
    const worst = sideGrades && sideGrades.corners ? sideGrades.corners.worst : null;
    const measured = sideGrades && sideGrades.measured_subgrades ? sideGrades.measured_subgrades.corners : null;
    const subOverall = measured != null ? measured : (sideGrades && sideGrades.corners ? sideGrades.corners.grade : null);

    const cells = ["tl", "tr", "bl", "br"].map((id) => {
      const it = items.find((i) => i.id === id) || { grade: null, damage_pct: 0, severity: 0 };
      const raw = rawCorners[id] || {};
      const g = it.grade;
      const pct = it.damage_pct != null ? Number(it.damage_pct).toFixed(2) : "–";
      const excess = raw.excess_pct != null && Number(raw.excess_pct) > 0 ? ` · +${Number(raw.excess_pct).toFixed(2)}%` : "";
      const glare = Number(raw.glare_pct || 0);
      const white = Number(raw.whitening_pct || 0);
      const tags = [];
      if (glare >= 0.5) {
        tags.push(`<span class="qtag ${raw.blocked === "glare" ? "warn" : "glare"}" title="This corner is too bright to grade fully.">glare ${glare.toFixed(0)}%</span>`);
      }
      if (white >= 0.5) {
        tags.push(`<span class="qtag white" title="Possible whitening at this corner.">whitening ${white.toFixed(1)}%</span>`);
      }
      if (Number(raw.blunt_severity || 0) >= 2) {
        tags.push(`<span class="qtag warn" title="This corner is rounder or softer than the card's other corners.">blunted</span>`);
      }
      if (Number(raw.fray_severity || 0) >= 2) {
        tags.push(`<span class="qtag warn" title="The cut at this corner is frayed.">frayed</span>`);
      }
      if (Number(raw.ding_severity || 0) >= 2) {
        tags.push(`<span class="qtag warn" title="A ding or chip sits on this corner tip.">ding</span>`);
      }
      if (it.bend_lowered || raw.bend_lowered) {
        tags.push(`<span class="qtag warn" title="A fold or crease line crosses this corner.">bent</span>`);
      }
      if (it.warp_lowered || raw.warp_lowered) {
        tags.push(`<span class="qtag warn" title="This corner is warped or pulled in.">warped</span>`);
      }
      const tagLine = tags.length ? `<span class="qtags">${tags.join("")}</span>` : "";
      const glareNote = raw.blocked === "glare" ? "Glare limits this corner. " : "";
      return `<button type="button" class="qcell ${id === worst ? "worst" : ""}" data-jump="${id}" title="${glareNote}Zoom to ${id.toUpperCase()} corner">
        <span class="qk">${id.toUpperCase()}</span>
        <span class="qmeta">
          <span class="qv ${gradeClass(g)}">${fmtGrade(g)}</span>
          <span class="qp">${pct}% wear · sev ${Number(it.severity || 0).toFixed(1)}${excess}</span>
          ${tagLine}
        </span>
      </button>`;
    }).join("");

    const views = res.corner_views || {};
    const shots = ["tl", "tr", "bl", "br"].map((id) => {
      const view = views[id] || {};
      // Show the untouched corner photograph. Diagnostic colour masks belong
      // in the numeric findings, never painted over the evidence image.
      const src = view.crop;
      if (!src) return "";
      const flaws = Array.isArray(view.flaws) && view.flaws.length ? view.flaws.join(", ") : "no named flaw";
      return `<button type="button" class="corner-shot" data-jump="${id}" title="Zoom to ${id.toUpperCase()} corner">
        <img src="${src}" alt="${id.toUpperCase()} corner crop">
        <span class="corner-shot-cap">${id.toUpperCase()} · ${esc(flaws)}</span>
      </button>`;
    }).join("");
    const gallery = shots ? `<div class="corner-views">${shots}</div>` : "";

    return `<div class="card">
      <h3>Corners <span class="right">subgrade <b class="${gradeClass(subOverall)}">${fmtGrade(subOverall)}</b> · worst ${worst ? worst.toUpperCase() : "–"}</span></h3>
      <div class="quadgrid">${cells}</div>
      ${gallery}
      <div class="hintline">Each crop is the unmarked, rectified corner photograph. A corner is downgraded only when a visible tip defect is detected: blunting, fraying, whitening or a chip. Click a corner to zoom the card.</div>
    </div>`;
  }

  function edgesCard(sideGrades) {
    const items = (sideGrades && sideGrades.edges && sideGrades.edges.items) || [];
    const worst = sideGrades && sideGrades.edges ? sideGrades.edges.worst : null;
    const measured = sideGrades && sideGrades.measured_subgrades ? sideGrades.measured_subgrades.edges : null;
    const subOverall = measured != null ? measured : (sideGrades && sideGrades.edges ? sideGrades.edges.grade : null);

    const rows = ["top", "right", "bottom", "left"].map((id) => {
      const it = items.find((i) => i.id === id) || { grade: null, severity: 0, damage_pct: 0 };
      const sev = Number(it.severity || 0);
      const dmg = Number(it.damage_pct || 0);
      const g = it.grade;
      return `<button type="button" class="erow" data-jump-edge="${id}" title="Zoom to ${id} edge">
        <span class="en">${id}</span>
        <span class="ebar"><i style="width:${clamp(sev, 0, 100).toFixed(1)}%"></i></span>
        <span class="es">${dmg.toFixed(2)}%<i class="esv">sev ${sev.toFixed(1)}${Number(it.pits || 0) > 0 ? " · " + Number(it.pits) + (Number(it.pits) === 1 ? " pit" : " pits") : ""}${it.warp_lowered ? " · warped" : ""}</i></span>
        <span class="eg ${gradeClass(g)}">${fmtGrade(g)}</span>
      </button>`;
    }).join("");

    return `<div class="card">
      <h3>Edges <span class="right">subgrade <b class="${gradeClass(subOverall)}">${fmtGrade(subOverall)}</b>${worst ? " · worst " + worst : ""}</span></h3>
      <div class="edgegrid">${rows}</div>
      <div class="hintline">Click any edge row to inspect it on the stage.</div>
    </div>`;
  }

  function wearMarksCard(res) {
    const marks = Array.isArray(res.findings) ? res.findings : [];
    if (!marks.length) return "";
    const rows = marks.map((f, i) => {
      const cls = f.kind === "corner" ? "corner" : f.kind === "edge" ? "edge" : f.kind === "fish_eye" ? "fisheye" : (f.kind === "spot" || f.kind === "scuff" || f.kind === "fade") ? "spot" : "scratch";
      return `<button type="button" class="defect-row" data-finding-idx="${i}" title="Zoom to wear mark ${i + 1}">
        <span class="defect-main">
          <span class="defect-dot ${cls}"></span>
          <span class="defect-info">
            <div class="defect-kind">#${i + 1} ${esc(f.label)}${f.grouped ? " (grouped)" : ""}</div>
            ${f.detail ? `<div class="tiny">${esc(f.detail)}</div>` : ""}
          </span>
        </span>
        <span class="defect-locate">Locate</span>
      </button>`;
    }).join("");
    return `<div class="card wear-card">
      <h3>Wear on the card <span class="right">worst ${marks.length} shown</span></h3>
      <div class="defect-list">${rows}</div>
      <div class="hintline">Outlines sit on the wear itself. Close moderate marks share one outline. Toggle <b>Wear</b> above to hide them.</div>
    </div>`;
  }

  function surfaceCard(sideGrades, res) {
    const s = (res.metrics && res.metrics.surface) || {};
    const counts = s.counts || {};
    const measured = sideGrades && sideGrades.measured_subgrades ? sideGrades.measured_subgrades.surface : null;
    const subOverall = measured != null ? measured : (sideGrades && sideGrades.surface ? sideGrades.surface.grade : null);
    const sev = Number(s.severity != null ? s.severity : (sideGrades && sideGrades.surface && sideGrades.surface.severity) || 0);
    const mag = s.graded_mag != null ? Number(s.graded_mag) : GRADE_ZOOM;
    const chips = `
      <div class="stat-chips">
        <div class="stat-chip"><div class="sk">Scratches</div><div class="sv">${counts.scratch || 0}</div></div>
        <div class="stat-chip"><div class="sk">Spots</div><div class="sv">${counts.spot || 0}</div></div>
        <div class="stat-chip"><div class="sk">Creases</div><div class="sv">${counts.crease || 0}</div></div>
        <div class="stat-chip"><div class="sk">Surface wear</div><div class="sv">${counts.scuff || 0}</div></div>
        <div class="stat-chip"><div class="sk">Faded print</div><div class="sv">${counts.fade || 0}</div></div>
        <div class="stat-chip"><div class="sk">Fish eyes</div><div class="sv">${counts.fish_eye || 0}</div></div>
        <div class="stat-chip"><div class="sk">Colour brk</div><div class="sv">${s.colour_break || 0}</div></div>
        <div class="stat-chip"><div class="sk">Area %</div><div class="sv">${(s.area_pct || 0).toFixed(3)}%</div></div>
        <div class="stat-chip"><div class="sk">Noise &sigma;</div><div class="sv">${s.noise_sigma != null ? s.noise_sigma : "–"}</div></div>
      </div>`;

    const spotCount = Number(counts.spot || 0);
    const scuffCount = Number(counts.scuff || 0);
    const fadeCount = Number(counts.fade || 0);
    const fishEyeCount = Number(counts.fish_eye || 0);
    const noMarks = Number(counts.scratch || 0) === 0 && Number(counts.crease || 0) === 0
      && scuffCount === 0 && fadeCount === 0 && fishEyeCount === 0;
    const spotNote = spotCount > 0
      ? `<div class="hintline">${Number(counts.scratch || 0) === 0 && Number(counts.crease || 0) === 0 ? "No scratches or creases found. " : ""}${spotCount} spot${spotCount === 1 ? "" : "s"} counted in the Surface grade.</div>`
      : (noMarks ? `<div class="hintline">No scratches, creases, surface wear, faded print, fish eyes or spots found.</div>` : "");
    const scuffNote = scuffCount > 0
      ? `<div class="hintline">${scuffCount} surface wear mark${scuffCount === 1 ? "" : "s"} counted in the Surface grade.</div>`
      : "";
    const fadeNote = fadeCount > 0
      ? `<div class="hintline">${fadeCount} faded print patch${fadeCount === 1 ? "" : "es"} counted in the Surface grade.</div>`
      : "";
    const fishEyeNote = fishEyeCount > 0
      ? `<div class="hintline">${fishEyeCount} fish eye print defect${fishEyeCount === 1 ? "" : "s"} counted in the Surface grade.</div>`
      : "";

    return `<div class="card">
      <h3>Surface <span class="right">subgrade <b class="${gradeClass(subOverall)}">${fmtGrade(subOverall)}</b> · sev ${sev.toFixed(1)} · ${mag}× limit</span></h3>
      ${chips}
      ${spotNote}
      ${scuffNote}
      ${fadeNote}
      ${fishEyeNote}
      <div class="hintline">${(res.findings || []).length
        ? "The worst wear marks are outlined on the card and listed above."
        : "No wear marks stand out on this side."}</div>
    </div>`;
  }

  function comparisonCard(grades) {
    if (!grades || !grades.sides || !grades.sides.front || !grades.sides.back) return "";
    const f = grades.sides.front;
    const b = grades.sides.back;
    const c = grades.combined || {};
    const rows = [
      ["Centering", f.subgrades.centering, b.subgrades.centering, c.subgrades && c.subgrades.centering],
      ["Corners", f.subgrades.corners, b.subgrades.corners, c.subgrades && c.subgrades.corners],
      ["Edges", f.subgrades.edges, b.subgrades.edges, c.subgrades && c.subgrades.edges],
      ["Surface", f.subgrades.surface, b.subgrades.surface, c.subgrades && c.subgrades.surface],
    ];
    return `<div class="card">
      <h3>Front vs Back <span class="right">worst-side merge</span></h3>
      <table class="cmp-table">
                  <thead><tr><th>Category</th><th>Front (estimate)</th><th>Back (estimate)</th><th>Card (estimate)</th></tr></thead>
        <tbody>
          ${rows.map(([name, fv, bv, cv]) => `
            <tr>
              <td>${name}</td>
              <td class="${gradeClass(fv)}">${fmtGrade(fv)}</td>
              <td class="${gradeClass(bv)}">${fmtGrade(bv)}</td>
              <td class="${gradeClass(cv)}">${fmtGrade(cv)}</td>
            </tr>
          `).join("")}
          <tr class="cmp-total">
            <td>Side Grade (estimate)</td>
            <td class="${gradeClass(f.grade)}">${fmtGrade(f.grade)}</td>
            <td class="${gradeClass(b.grade)}">${fmtGrade(b.grade)}</td>
            <td class="${gradeClass(c.grade)}">${fmtGrade(c.grade)}</td>
          </tr>
        </tbody>
      </table>
    </div>`;
  }

  function panelCard() {
    const identified = (state.identify && state.identify.card) || {};
    return {
      name: identified.name || "",
      number: inputText("#card-number") || String(identified.number || "").trim(),
      year: inputText("#card-year") || String(identified.year || "").trim(),
      maker: inputText("#card-maker") || String(identified.maker || "").trim(),
      set: inputText("#card-set") || String(identified.set || "").trim(),
      release: identified.release || "",
    };
  }

  // The grade the report shows on the card page.
  function heroGrade() {
    const grades = state.grades || {};
    const side = grades.sides ? grades.sides[state.side] : null;
    const combined = grades.combined || null;
    const g = combined || side;
    return g ? g.grade : null;
  }

  // The card has a page of its own, /card: the saved card fields and the
  // estimated grade in hand. The button fills that address for a card that
  // came from My list.
  function openCard() {
    const card = panelCard();
    const photo = (state.photos && state.photos[state.side]) || null;
    const photoName = String((photo && photo.savedName) || "").trim();
    if (!card.number && !card.name && !photoName) {
      toast("Grade a card or open a saved card from My list, so the card page knows which card it is.");
      return;
    }
    const grade = heroGrade();
    const grades = state.grades || {};
    const hero = grades.combined || (grades.sides ? grades.sides[state.side] : null);
    const desig = shownDesignation(hero, grades);
    const query = new URLSearchParams({
      name: card.name || "",
      number: card.number || "",
      year: card.year || "",
      maker: card.maker || "",
      set: card.set || "",
      release: card.release || "",
      grade: grade == null ? "" : String(grade),
      designation: desig,
      photo: photoName,
    });
    const url = "/card?" + query.toString();
    // The card page opens in its own tab, so the photo, both sides and the
    // measurements stay in the grader while the card is read there. A blocked
    // tab is not an error: the card page is opened in this tab instead.
    const opened = window.open(url, "_blank");
    if (opened) {
      opened.opener = null;
    } else {
      window.location.assign(url);
    }
  }

  function renderEmptyPanel() {
    const otherSide = state.side === "front" ? "back" : "front";
    const otherGrades = state.grades && state.grades.sides ? state.grades.sides[otherSide] : null;
    const otherDone = !!state.results[otherSide];
    panel.innerHTML = `<div class="panel-empty">
      <p>Nothing graded yet for the <b>${state.side}</b>.${otherDone
        ? ` The ${otherSide} side is graded${otherGrades ? ` at <b>${fmtGrade(otherGrades.grade)} (estimate)</b>` : ""} — add this side for a combined card grade.`
        : " Use Camera, Upload, or Paste (Ctrl+V)."}</p>
      ${otherDone ? `<div class="add-other-btns panel-add-btns">
        <button class="btn btn-sm" id="btn-show-other-side" type="button">Show the ${otherSide} grade${otherGrades ? ` (${fmtGrade(otherGrades.grade)} estimate)` : ""}</button>
      </div>` : ""}
    </div>`;
    const showOther = $("#btn-show-other-side");
    if (showOther) showOther.addEventListener("click", () => switchSide(otherSide));
    syncSaveButtons();
  }

  // The notes the grader shows for one side after the outline or the photo is
  // adjusted: the provisional-grade note, the wear-not-graded note and the
  // capture and outline advisories. Saved with the card for the details page.
  function graderNotes(res, heroSource) {
    const notes = [];
    if (!res) return notes;
    const provMark = heroSource && heroSource.provisional;
    if (provMark) {
      const names = { centering: "Centering", corners: "Corners", edges: "Edges", surface: "Surface" };
      const affected = (provMark.subgrades || []).map((k) => names[k] || k).join(", ");
      notes.push(`Provisional grade. ${provMark.reason} Affected subgrades: ${affected}. Other subgrades are not affected.`);
    }
    if (res.measurable === false) {
      notes.push(`Wear not graded. ${res.measure_note || "The card outline is not clear enough on this photo."} ${res.centering_measured === false ? "Centering uses a standard border frame on this photo." : "Centering is still shown for this photo."}`);
    }
    (res.warnings || []).forEach((w) => notes.push(String(w)));
    return notes;
  }

  function panelAlerts(res, heroSource) {
    const warnings = res.warnings || [];
    let alertsHtml = "";
    const provMark = heroSource && heroSource.provisional;
    if (provMark) {
      const names = { centering: "Centering", corners: "Corners", edges: "Edges", surface: "Surface" };
      const affected = (provMark.subgrades || []).map((k) => names[k] || k).join(", ");
      alertsHtml += `<div class="alert-box warn prov"><b>Provisional grade.</b> ${esc(provMark.reason)} Affected subgrades: <b>${esc(affected)}</b>. Other subgrades are not affected.</div>`;
    }
    if (res.measurable === false) {
      alertsHtml += `<div class="alert-box error"><b>Wear not graded.</b> ${esc(res.measure_note || "The card outline is not clear enough on this photo.")} ${res.centering_measured === false ? "Centering uses a standard border frame on this photo." : "Centering is still shown for this photo."}</div>`;
    }
    if (warnings.length) {
      alertsHtml += `<div class="alert-box warn"><b>Capture &amp; Outline Advisories</b><ul>${warnings.map((w) => `<li>${esc(w)}</li>`).join("")}</ul></div>`;
    }
    return alertsHtml;
  }

  function addOtherPrompt(otherSide, hasOther) {
    if (hasOther) return "";
    return `<div class="add-other-banner">
        <div class="add-other-copy">
          <b>+ Add ${otherSide} side</b>
          <span>Combine Front + Back for full card grade</span>
        </div>
        <div class="add-other-btns">
          <button type="button" class="btn primary btn-sm" id="btn-add-other-cam">Camera</button>
          <button type="button" class="btn btn-sm" id="btn-add-other-file">Upload</button>
        </div>
      </div>`;
  }

  function renderPanel() {
    const res = state.results[state.side];
    if (!res) {
      renderEmptyPanel();
      return;
    }

    const grades = state.grades;
    const sideGrades = grades && grades.sides ? grades.sides[state.side] : null;
    const combined = grades ? grades.combined : null;
    const heroSource = combined || (sideGrades ? { ...sideGrades, scale_label: grades.scale_label, game_label: grades.game_label } : null);
    const sub = heroSource ? heroSource.subgrades : null;
    const measuredSub = heroSource ? heroSource.measured_subgrades : null;
    const overallGrade = heroSource ? heroSource.grade : null;
    const designation = shownDesignation(heroSource, grades) || null;
    const blackLabel = designation === "Black Label";
    const pristine = designation === "Pristine";

    const otherSide = state.side === "front" ? "back" : "front";
    const hasOther = !!state.results[otherSide];
    const both = !!(grades && grades.sides && grades.sides.front && grades.sides.back);
    const cal = grades && grades.calibration;
    const calText = cal && cal.active ? `Calibrated (${cal.cards || "?"} cards)` : "Standard rubric";
    const calClass = cal && cal.active ? "green" : "blue";

    const frontPill = state.results.front
      ? `<button type="button" class="pill green" data-switch-side="front" title="Front side grade (estimate)">Front ${grades && grades.sides && grades.sides.front ? `${fmtGrade(grades.sides.front.grade)} (estimate)` : "✓"}</button>`
      : `<button type="button" class="pill" data-switch-side="front">Front missing</button>`;
    const backPill = state.results.back
      ? `<button type="button" class="pill green" data-switch-side="back" title="Back side grade (estimate)">Back ${grades && grades.sides && grades.sides.back ? `${fmtGrade(grades.sides.back.grade)} (estimate)` : "✓"}</button>`
      : `<button type="button" class="pill amber" data-switch-side="back">Back missing</button>`;

    const hero = `
      <div class="card slab-card">
        <div class="slab-top">
          <div class="slab-badge ${blackLabel ? "black-label" : pristine ? "pristine" : slabTierClass(overallGrade)}">
            <div class="slab-scale-tag">${esc((grades && grades.scale ? grades.scale : state.scale).toUpperCase())}</div>
            <div class="slab-num ${gradeClass(overallGrade)}">${overallGrade != null ? fmtGrade(overallGrade) : "…"}</div>
          </div>
          <div class="slab-meta">
            <div class="slab-title">${blackLabel ? "Black Label" : pristine ? "Pristine" : both ? "Combined Card Grade" : `${state.side.toUpperCase()} Side Grade`} <span class="slab-estimate">(estimate)</span></div>
            <div class="slab-profile">${grades ? esc(grades.game_label + " · " + grades.scale_label + " (estimate)") : "Calculating…"}</div>
            <div class="slab-limit">${esc(describeLimitingFactor(grades, heroSource))}</div>
          </div>
        </div>
        <div class="slab-pills">
          ${frontPill}
          ${backPill}
          ${designation ? `<span class="pill ${blackLabel ? "black-label" : "pristine"}">${esc(designation)}</span>` : ""}
          ${heroSource && heroSource.provisional ? `<span class="pill amber">Provisional</span>` : ""}
          <span class="pill ${calClass}">${esc(calText)}</span>
        </div>
        ${subcells(sub, measuredSub, heroSource && heroSource.provisional)}
        <div class="slab-actions">
          ${heroSource && heroSource.grade != null ? `<button class="btn primary btn-sm" id="btn-save-list" type="button" title="Keep the graded sides in My list">Save to my list</button>` : ""}
          <button class="btn btn-sm" id="btn-copy" type="button">Copy Report</button>
          <button class="btn btn-sm" id="btn-export" type="button">Export JSON</button>
        </div>
      </div>`;

    panel.innerHTML =
      hero +
      addOtherPrompt(otherSide, hasOther) +
      panelAlerts(res, heroSource) +
      wearMarksCard(res) +
      outlineCard(res) +
      centeringCard(res, sideGrades) +
      cornersCard(sideGrades, res) +
      edgesCard(sideGrades) +
      surfaceCard(sideGrades, res) +
      comparisonCard(grades);

    wirePanel();
    syncSaveButtons();
  }

  function updateCenteringCard() {
    const res = state.results[state.side];
    if (!res) return;
    const target = document.getElementById("centering-card");
    if (!target) return;
    const sideGrades = state.grades && state.grades.sides ? state.grades.sides[state.side] : null;
    const tmp = document.createElement("div");
    tmp.innerHTML = centeringCard(res, sideGrades);
    target.replaceWith(tmp.firstElementChild);
    wireCenteringCard();
  }

  function adjustGrowth(delta) {
    if (state.busy) return;
    const side = state.side;
    const res = state.results[side];
    if (!res) return;
    const current = state.growth[side] || 0;
    const next = clamp(Math.round(current + delta), 0, PERIMETER_MAX);
    if (next === current) return;
    // A button action ends editing: release the field so syncChrome can show
    // the resulting perimeter instead of preserving an old typed value.
    const perim = $("#outline-perimeter");
    if (perim && document.activeElement === perim) perim.blur();
    state.growth[side] = next;
    syncChrome();
    // One analysis at a time: a second click while this one is in flight would
    // race its response and leave the picture and the counter out of step.
    const grow = $("#btn-grow");
    if (grow) grow.disabled = true;
    const reset = $("#btn-grow-reset");
    if (reset) reset.disabled = true;
    // The perimeter is applied around the detected card edge itself, never
    // around the already-expanded outline, so every value is absolute.
    const base = (res.edge_quad || res.warp_quad || res.quad).map((p) => [p[0], p[1]]);
    analyze(side, base, true, null, true, next, true, true).then((ok) => {
      if (!ok) {
        state.growth[side] = current;
        syncChrome();
        renderPanel();
      }
    });
  }

  function setGrowth(value) {
    const next = clamp(Math.round(Number(value) || 0), 0, PERIMETER_MAX);
    const current = state.growth[state.side] || 0;
    if (next === current) return;
    adjustGrowth(next - current);
  }

  function wireOutlineCard() {
    const card = document.getElementById("outline-card");
    if (!card) return;
    const grow = card.querySelector("#btn-grow");
    if (grow) grow.addEventListener("click", () => adjustGrowth(1));
    const reset = card.querySelector("#btn-grow-reset");
    if (reset) reset.addEventListener("click", () => adjustGrowth(-(state.growth[state.side] || 0)));
    const perim = card.querySelector("#outline-perimeter");
    if (perim) {
      perim.addEventListener("change", () => setGrowth(perim.value));
      perim.addEventListener("keydown", (ev) => {
        if (ev.key === "Enter") {
          ev.preventDefault();
          perim.blur();
        }
      });
    }
    card.querySelectorAll("[data-scale-axis]").forEach((btn) => {
      btn.addEventListener("click", () =>
        moveScale(btn.dataset.scaleAxis, Number(btn.dataset.scaleStep))
      );
    });
    const scaleReset = card.querySelector("#btn-scale-reset");
    if (scaleReset) scaleReset.addEventListener("click", resetPerimeter);
  }

  function wireCenteringCard() {
    const card = document.getElementById("centering-card");
    if (!card) return;
    card.querySelectorAll("[data-sel-kind]").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (!touchCentering()) return;
        const kind = btn.dataset.selKind;
        const id = btn.dataset.selId;
        state.selected = kind === "center" ? { kind: "center" } : { kind, id };
        updateCenteringCard();
        draw();
      });
    });
    card.querySelectorAll("[data-nudge-delta]").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (!touchCentering()) return;
        const delta = Number(btn.dataset.nudgeDelta);
        const sel = state.selected || { kind: "line", id: "left" };
        if (sel.kind === "line") {
          const f = state.frames[state.side];
          if (f) {
            moveLine(sel.id, f[sel.id] + delta);
            draw();
            updateCenteringCard();
            scheduleGrade(180);
          }
        }
      });
    });
    card.querySelectorAll("[data-nudge-x]").forEach((btn) => {
      btn.addEventListener("click", (ev) => {
        const mult = ev.shiftKey ? 0.5 : 1;
        nudgeSelected(Number(btn.dataset.nudgeX) * mult, Number(btn.dataset.nudgeY) * mult);
      });
    });
    const rf = card.querySelector("#btn-reset-frame");
    if (rf) {
      rf.addEventListener("click", () => {
        if (!touchCentering()) return;
        const res = state.results[state.side];
        if (!res) return;
        state.frames[state.side] = {
          left: Number(res.frame.left),
          right: Number(res.frame.right),
          top: Number(res.frame.top),
          bottom: Number(res.frame.bottom),
        };
        state.frameDirty[state.side] = false;
        draw();
        renderPanel();
        scheduleGrade(0);
      });
    }
  }

  function wirePanel() {
    wireOutlineCard();
    wireCenteringCard();

    panel.querySelectorAll("[data-jump]").forEach((el) => {
      el.addEventListener("click", () => jumpToCorner(el.dataset.jump));
    });
    panel.querySelectorAll("[data-jump-edge]").forEach((el) => {
      el.addEventListener("click", () => jumpToEdge(el.dataset.jumpEdge));
    });
    panel.querySelectorAll("[data-finding-idx]").forEach((el) => {
      el.addEventListener("click", () => focusFinding(Number(el.dataset.findingIdx)));
    });
    panel.querySelectorAll("[data-switch-side]").forEach((el) => {
      el.addEventListener("click", () => switchSide(el.dataset.switchSide));
    });

    const addCam = $("#btn-add-other-cam");
    if (addCam) {
      addCam.addEventListener("click", () => {
        switchSide(state.side === "front" ? "back" : "front");
        openCamera();
      });
    }
    const addFile = $("#btn-add-other-file");
    if (addFile) {
      addFile.addEventListener("click", () => {
        switchSide(state.side === "front" ? "back" : "front");
        $("#file").click();
      });
    }

    const copy = $("#btn-copy");
    if (copy) copy.addEventListener("click", copyReport);
    const exp = $("#btn-export");
    if (exp) exp.addEventListener("click", exportReportJSON);
    const save = $("#btn-save-list");
    if (save) save.addEventListener("click", saveToList);
  }

  // Flaw boxes for the saved card: the worst wear findings. The boxes are in the
  // rectified card frame (1080 x 1512), so saved photos and the pages that show
  // them can draw the outlines at the same place.
  function collectFlaws(res, sideData) {
    if (!res || !Array.isArray(res.findings)) return [];
    const out = [];
    res.findings.slice(0, 12).forEach(function (f) {
      if (!f || !Array.isArray(f.box) || f.box.length !== 4) return;
      out.push({
        box: f.box.slice(),
        kind: f.kind || "flaw",
        label: (f.label || "wear") + (f.detail ? " · " + f.detail : ""),
      });
    });
    return out;
  }

  // True when the side on screen has a grade to save.
  function saveReady() {
    const grades = state.grades;
    const sides = grades && grades.sides
      ? ["front", "back"].filter((side) => state.results[side] && grades.sides[side])
      : [];
    const hero = grades && (grades.combined || grades.sides[state.side]);
    return !!(sides.length && hero && hero.grade != null);
  }

  // Keep every save control in step: the top toolbar button, the phone bar
  // button and the button under the grade. They show once a grade is ready
  // and are disabled while a save is in flight.
  function syncSaveButtons() {
    const ready = saveReady();
    ["#btn-save-top", "#btn-save-mobile", "#btn-save-list"].forEach((sel) => {
      const btn = $(sel);
      if (!btn) return;
      btn.hidden = !ready;
      btn.disabled = !ready || state.saveBusy;
    });
  }

  // The payload for one graded side: its own photo, breakdown, flaws and guide,
  // with the overall grade the card shows.
  function savePayloadFor(side, grades, hero) {
    const sideGrade = grades.sides ? grades.sides[side] : null;
    const sideData = sideGrade || {};
    const breakdown = {
      centering: sideData.centering || null,
      corners: (sideData.corners && sideData.corners.items) || [],
      edges: (sideData.edges && sideData.edges.items) || [],
      surface: sideData.surface || null,
      summary: (grades && grades.summary) || [],
    };
    const res = state.results[side];
    const photo = res && res.photo ? res.photo : "";
    const flaws = collectFlaws(res, sideData);
    const guide = collectGuide(side);
    const designation = shownDesignation(hero, grades);
    // The card outline on this photo, in photo pixels. A list page clips the
    // photo view to it without changing the kept photo.
    const photoQuad = res && Array.isArray(res.edge_quad) && res.edge_quad.length === 4
      ? res.edge_quad
      : (res && Array.isArray(res.quad) && res.quad.length === 4 ? res.quad : null);
    return {
      card: { ...panelCard(), game: state.game, side, photo, breakdown, flaws, guide, designation,
              notes: graderNotes(res, hero), photo_quad: photoQuad, group: state.group },
      side,
      scale: state.scale,
      grade: hero ? hero.grade : null,
      subgrades: hero ? hero.subgrades : null,
    };
  }

  // The signed-in person's list is kept on the server. One press saves every
  // graded side, so the back side is in the list, trade, search and details.
  async function saveToList() {
    if (state.saveBusy) return;
    const grades = state.grades;
    const sides = grades && grades.sides
      ? ["front", "back"].filter((side) => state.results[side] && grades.sides[side])
      : [];
    const hero = grades && (grades.combined || grades.sides[state.side]);
    if (!sides.length || !hero || hero.grade == null) {
      toast("Grade the card first, then save it.");
      return;
    }
    state.saveBusy = true;
    syncSaveButtons();
    let saved = false;
    try {
      for (const side of sides) {
        const res = await fetch("/api/list", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(savePayloadFor(side, grades, grades.combined || grades.sides[side])),
        });
        const out = await res.json().catch(() => ({}));
        if (res.status === 401) {
          window.location.assign("/login");
          return;
        }
        if (res.status !== 200) {
          toast((out && out.error) || "The card could not be saved.");
          return;
        }
      }
      const both = sides.length > 1;
      state.savedGrades = grades;
      saved = true;
      toast(window.USER ? (both ? "Saved both sides to My list." : "Saved to My list.")
        : "Saved. Your cards and photos are kept until you join and pay.", "info");
    } catch (_) {
      toast("The card could not be saved.");
    } finally {
      state.saveBusy = false;
      syncSaveButtons();
    }
    // The grading is safe in My list now, so a new build may take the page.
    if (saved && typeof window.cgCheckBuild === "function") window.cgCheckBuild();
  }

  // The guide on the card in hand, for the saved card: the outline request that
  // placed the outline (no quad for the photo's own automatic outline) and the
  // centering frame in the rectified card. "Put in grader" asks for the same
  // outline again, so the guide comes back where it was.
  function collectGuide(side) {
    if (!state.results[side]) return null;
    const req = state.guideReq[side];
    const round4 = (value) => Math.round(Number(value) * 10000) / 10000;
    const guide = {};
    if (req && Array.isArray(req.quad)) {
      const quad = req.quad.map((p) => [round4(p[0]), round4(p[1])]);
      if (quad.length !== 4 || quad.some((p) => !Number.isFinite(p[0]) || !Number.isFinite(p[1]))) {
        return null;
      }
      guide.quad = quad;
      if (req.exact) guide.exact = true;
      if (req.detect === "surface") guide.detect = "surface";
      if (Number(req.margin) > 0) guide.margin = round4(req.margin);
      if (Array.isArray(req.bow) && req.bow.length === 4) {
        const bow = req.bow.map(round4);
        if (bow.every(Number.isFinite)) guide.bow = bow;
      }
    }
    const f = state.frames[side];
    if (f) {
      const frame = {};
      let ok = true;
      for (const key of ["left", "right", "top", "bottom"]) {
        const value = round4(f[key]);
        if (!Number.isFinite(value)) { ok = false; break; }
        frame[key] = value;
      }
      if (ok) guide.frame = frame;
    }
    return guide.quad || guide.frame ? guide : null;
  }

  // The guide kept with a saved card, made safe before it goes back in the
  // grader. A card saved before guides were kept has none: its photo is
  // measured on the outline the photo itself gives.
  function savedGuide(card) {
    const g = card && card.guide;
    if (!g || typeof g !== "object") return null;
    const guide = {};
    if (g.quad != null) {
      if (!Array.isArray(g.quad) || g.quad.length !== 4) return null;
      const quad = g.quad.map((p) => [Number(p && p[0]), Number(p && p[1])]);
      if (quad.some((p) => !Number.isFinite(p[0]) || !Number.isFinite(p[1]))) return null;
      guide.quad = quad;
      guide.exact = !!g.exact;
      guide.detect = g.detect === "surface" ? "surface" : null;
      guide.margin = Number(g.margin) > 0 ? Number(g.margin) : 0;
      if (Array.isArray(g.bow) && g.bow.length === 4) {
        const bow = g.bow.map(Number);
        if (bow.every(Number.isFinite)) guide.bow = bow;
      }
    }
    const given = (value) => value != null && value !== "" && Number.isFinite(Number(value));
    const f = g.frame;
    if (f && typeof f === "object"
        && ["left", "right", "top", "bottom"].every((key) => given(f[key]))) {
      guide.frame = {
        left: Number(f.left), right: Number(f.right), top: Number(f.top), bottom: Number(f.bottom),
      };
    } else {
      // Cards saved before guides were kept still hold the centering frame's
      // border widths in their breakdown, in the 1080 x 1512 rectified card.
      const c = card && card.breakdown && card.breakdown.centering;
      if (c && typeof c === "object"
          && ["left_px", "right_px", "top_px", "bottom_px"].every((key) => given(c[key]))) {
        guide.frame = {
          left: Number(c.left_px),
          right: 1080 - Number(c.right_px),
          top: Number(c.top_px),
          bottom: 1512 - Number(c.bottom_px),
        };
      }
    }
    return guide.quad || guide.frame ? guide : null;
  }

  // Put a saved card back in the grader, with every side it has saved. The
  // card fields come from the list or the public card endpoint; each saved
  // photo goes through the normal photo path with the guide it was saved with.
  // The side that was clicked is loaded last, so it stays on screen.
  async function loadSavedCard(itemId, ownerKey) {
    try {
      let card = null;
      let activeSide = "front";
      const publicCard = !!ownerKey;
      if (publicCard) {
        // A seller card: the card details come from its public card endpoint.
        const res = await fetch(API + "/api/trade/card/" + encodeURIComponent(ownerKey)
          + "/" + encodeURIComponent(itemId), { cache: "no-store" });
        if (!res.ok) {
          toast("The card was not found.");
          return;
        }
        const data = await res.json();
        card = data.card || null;
      } else {
        const res = await fetch(API + "/api/list");
        if (res.status === 401) {
          window.location.assign("/login");
          return;
        }
        const data = await res.json();
        const rows = data.cards || [];
        let row = rows.find((item) => item.id === itemId) || null;
        if (row) {
          activeSide = row.side === "back" ? "back" : "front";
        } else {
          // Front and back are merged in one card; find the requested side inside it.
          for (const item of rows) {
            const sides = item.sides || {};
            const name = ["front", "back"].find((key) => sides[key] && sides[key].id === itemId);
            if (name) {
              row = item;
              activeSide = name;
              break;
            }
          }
        }
        card = row;
      }
      if (!card) {
        toast(publicCard ? "The card was not found." : "The saved card was not found.");
        return;
      }
      if (publicCard && (card.side === "front" || card.side === "back")) activeSide = card.side;
      // One entry per saved side: the clicked side and, when saved, the other side.
      const sides = {};
      const given = card.sides && typeof card.sides === "object" ? card.sides : {};
      for (const name of ["front", "back"]) {
        const sideCard = given[name];
        if (!sideCard || typeof sideCard !== "object") continue;
        sides[name] = publicCard ? sideCard : Object.assign({}, sideCard, {
          side: name,
          reuse_photo: sideCard.photo_url ? (sideCard.photo || "") : "",
        });
      }
      if (!sides.front && !sides.back) {
        sides[activeSide] = Object.assign({}, card, {
          side: activeSide,
          reuse_photo: publicCard ? (card.reuse_photo || "")
            : (card.photo_url ? (card.photo || "") : ""),
        });
      }
      // Whatever the page held before goes: the card fields and the grade.
      // A photo already in the grader is replaced without clearing the fields
      // the list gives this card.
      forgetCard();
      // A saved card keeps its group, so a later save changes the same card.
      state.group = String((card && card.group) || "") || newCardGroup();
      // The saved name, set, year and number stay with the card, so the panel,
      // the card page and a later save still know which card this is.
      state.identify = {
        card: {
          name: card.name || "",
          number: card.number || "",
          year: card.year || "",
          maker: card.maker || "",
          set: card.set || "",
          release: card.release || "",
        },
      };
      if (card.scale === "bgs" || card.scale === "psa") {
        state.scale = card.scale;
        const scaleSel = $("#scale");
        if (scaleSel) scaleSel.value = card.scale;
      }
      if (card.game) state.game = card.game;
      const setField = $("#card-set");
      if (setField) setField.value = card.set || "";
      const numField = $("#card-number");
      if (numField) numField.value = card.number || "";
      const yearField = $("#card-year");
      if (yearField) yearField.value = card.year || "";
      const makerField = $("#card-maker");
      if (makerField && card.maker) makerField.value = card.maker;
      syncSportField();
      syncCategoryField();
      // The saved photos replace any photo on their sides before loadFile runs,
      // so loadFile does not clear the fields just filled in.
      for (const name of ["front", "back"]) {
        if (sides[name]) {
          state.photos[name] = null;
          state.results[name] = null;
        }
      }
      let loaded = 0;
      const order = ["front", "back"].filter((name) => sides[name] && name !== activeSide);
      if (sides[activeSide]) order.push(activeSide);
      for (const name of order) {
        const sideCard = sides[name];
        const photoSrc = sideCard.photo_url
          || (!publicCard && sideCard.photo ? API + "/my-photo/" + encodeURIComponent(sideCard.photo) : "");
        if (!photoSrc) continue;
        try {
          // Fetch the saved photo back, then load it with the guide the card was
          // saved with. A seller card photo is copied into this account when it
          // is graded; only the owner's own photo keeps its stored file name.
          const photoRes = await fetch(photoSrc);
          if (!photoRes.ok) continue;
          const blob = await photoRes.blob();
          const photoName = sideCard.photo || sideCard.reuse_photo
            || decodeURIComponent(photoSrc.split("/").pop() || "") || "saved-card.jpg";
          // A stored photo in an unknown format can come back as a generic
          // download; its extension still names the image type.
          const type = blob.type && blob.type.startsWith("image/")
            ? blob.type
            : /\.png$/i.test(photoName) ? "image/png"
              : /\.webp$/i.test(photoName) ? "image/webp" : "image/jpeg";
          const file = new File([blob], photoName, { type });
          const savedName = publicCard ? (sideCard.reuse_photo || "") : (sideCard.photo || "");
          state.side = name;
          updateTabs();
          await loadFile(file, savedGuide(sideCard), savedName);
          loaded += 1;
        } catch (_) { /* the other side still loads */ }
      }
      state.side = activeSide;
      updateTabs();
      syncEmpty();
      syncChrome();
      draw();
      renderPanel();
      if (!loaded) {
        toast("Saved card loaded. Add its photo to grade it again.", "info");
      }
    } catch (_) {
      toast("The saved card could not be loaded.");
    }
  }

  function copyReport() {
    const text = state.grades && state.grades.summary ? state.grades.summary.join("\n") : "";
    if (!text) { toast("Report is not ready yet."); return; }
    const done = () => toast("Report copied to clipboard.", "info");
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(done, () => fallbackCopy(text, done));
    } else {
      fallbackCopy(text, done);
    }
  }

  function exportReportJSON() {
    if (!state.grades) { toast("Report is not ready yet."); return; }
    const cleanSide = (res, frame) => {
      if (!res) return null;
      const { rectified, overlay, colour_map, ...rest } = res;
      return { ...rest, adjusted_frame: frame };
    };
    const payload = {
      exported_at: new Date().toISOString(),
      game: state.game,
      scale: state.scale,
      grades: state.grades,
      analysis: {
        front: cleanSide(state.results.front, state.frames.front),
        back: cleanSide(state.results.back, state.frames.back),
      },
    };
    const blob = new Blob([JSON.stringify(payload, null, 2)], { type: "application/json" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `tcg-grade-${state.game}-${state.scale}.json`;
    document.body.appendChild(a);
    a.click();
    setTimeout(() => {
      URL.revokeObjectURL(a.href);
      document.body.removeChild(a);
    }, 100);
    toast("Exported JSON report.", "info");
  }

  function fallbackCopy(text, done) {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    try { document.execCommand("copy"); done(); } catch (_) { toast("Copy blocked by the browser."); }
    document.body.removeChild(ta);
  }

  /* ------------------------------------------------------------------ camera */

  let stream = null;
  let cameraBusy = false;

  /* The camera modal finds the card by its four corners in each preview
   * frame, checks that the whole card is in the frame, large enough and
   * sharp, and takes the photo by itself when the card stays clear and still. */
  const CAM_GUIDE = {
    far: 0.22,        // the card must cover at least this share of the picture
    aspectMin: 0.56,  // short side / long side of the card (a card is 0.716)
    aspectMax: 0.86,
    skewMax: 0.35,    // opposite sides may differ by this share at most
    focusMin: 32,     // sharp printed detail inside the card (blur check)
    stillMax: 5,      // mean grey change between frames (shake check)
    blobMin: 0.08,    // the bright card share of the picture
    marginMin: 2,     // small pixels between a card corner and the frame edge
    holdMs: 900,      // clear and still this long, then the photo is taken
    stepMs: 220       // time between two guide checks
  };
  let camGuideTimer = null;
  let camGuidePrev = null;
  let camGuideHeld = 0;
  let camGuideCanvas = null;
  let camGuideCtx = null;
  let lastFocusEl = null;
  // A phone's own still can be slow, and a build that never settles its promise
  // would leave Capture looking dead: the preview frame is always there, so the
  // still gets a few seconds and the frame is used when it does not answer.
  const STILL_TIMEOUT_MS = 6000;
  // The start-up resolution change, so a still waits for it to finish.
  let constrainTask = Promise.resolve();

  // The line under the camera buttons. It says what the modal is doing, because
  // taking and sending a full-resolution photo on a phone takes a few seconds.
  function camStatus(text, tone) {
    const el = $("#camerr");
    if (!el) return;
    el.className = "cam-status" + (tone ? " " + tone : "");
    el.textContent = text || "";
  }

  function stopCamGuide() {
    if (camGuideTimer) {
      clearInterval(camGuideTimer);
      camGuideTimer = null;
    }
    camGuidePrev = null;
    camGuideHeld = 0;
    drawCamQuad(null, false);
    const frame = document.querySelector(".cam-frame");
    if (frame) frame.classList.remove("ready");
  }

  function startCamGuide() {
    stopCamGuide();
    camGuideTimer = setInterval(camGuideTick, CAM_GUIDE.stepMs);
  }

  // Map one small-frame point to a pixel of the overlay canvas
  // (the preview video is drawn with object-fit: contain).
  function camQuadToOverlay(quad, sw, sh) {
    const video = $("#video");
    const el = $("#cam-quad");
    if (!video || !el || !video.videoWidth || !video.videoHeight) return null;
    const rect = el.getBoundingClientRect();
    if (!rect.width || !rect.height) return null;
    const vw = video.videoWidth;
    const vh = video.videoHeight;
    const scale = Math.min(rect.width / vw, rect.height / vh);
    const offX = (rect.width - vw * scale) / 2;
    const offY = (rect.height - vh * scale) / 2;
    return quad.map(([x, y]) => [offX + (x / sw) * vw * scale, offY + (y / sh) * vh * scale]);
  }

  function drawCamQuad(points, ready) {
    const el = $("#cam-quad");
    if (!el) return;
    const rect = el.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const w = Math.max(1, Math.round(rect.width * dpr));
    const h = Math.max(1, Math.round(rect.height * dpr));
    if (el.width !== w || el.height !== h) {
      el.width = w;
      el.height = h;
    }
    const g = el.getContext("2d");
    if (!g) return;
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    g.clearRect(0, 0, rect.width, rect.height);
    if (!points) return;
    g.beginPath();
    points.forEach(([x, y], i) => { if (i === 0) g.moveTo(x, y); else g.lineTo(x, y); });
    g.closePath();
    g.lineWidth = ready ? 3 : 2;
    g.strokeStyle = ready ? "#34d399" : "#38bdf8";
    g.stroke();
    if (ready) {
      g.fillStyle = "rgba(52, 211, 153, 0.12)";
      g.fill();
    }
    g.fillStyle = ready ? "#34d399" : "#38bdf8";
    for (const [x, y] of points) {
      g.beginPath();
      g.arc(x, y, ready ? 6 : 5, 0, Math.PI * 2);
      g.fill();
    }
  }

  function camGuideGrey(video, sw, sh) {
    if (!camGuideCanvas) {
      camGuideCanvas = document.createElement("canvas");
      camGuideCtx = camGuideCanvas.getContext("2d", { willReadFrequently: true });
    }
    if (camGuideCanvas.width !== sw || camGuideCanvas.height !== sh) {
      camGuideCanvas.width = sw;
      camGuideCanvas.height = sh;
    }
    camGuideCtx.drawImage(video, 0, 0, sw, sh);
    const data = camGuideCtx.getImageData(0, 0, sw, sh).data;
    const grey = new Uint8Array(sw * sh);
    for (let i = 0; i < grey.length; i++) {
      const p = i * 4;
      grey[i] = (data[p] * 299 + data[p + 1] * 587 + data[p + 2] * 114) / 1000;
    }
    return grey;
  }

  function camGuideTick() {
    if (cameraBusy) return;
    const modal = $("#modal");
    const video = $("#video");
    if (!modal || modal.hidden || !stream || !video || video.readyState < 2 || !video.videoWidth) return;
    const vw = video.videoWidth;
    const vh = video.videoHeight;
    let sw, sh;
    if (vw >= vh) { sw = 176; sh = Math.max(24, Math.round(vh * 176 / vw)); }
    else { sh = 176; sw = Math.max(24, Math.round(vw * 176 / vh)); }
    const grey = camGuideGrey(video, sw, sh);

    // How much the picture changed since the last check (shake check).
    let motion = 999;
    if (camGuidePrev && camGuidePrev.length === grey.length) {
      let sum = 0;
      for (let i = 0; i < grey.length; i += 2) sum += Math.abs(grey[i] - camGuidePrev[i]);
      motion = sum / (grey.length / 2);
    }
    camGuidePrev = grey;

    // Bright card against the darker desk: Otsu threshold and the biggest patch.
    const hist = new Uint32Array(256);
    for (let i = 0; i < grey.length; i++) hist[grey[i]]++;
    const total = grey.length;
    let sumAll = 0;
    for (let t = 0; t < 256; t++) sumAll += t * hist[t];
    let wB = 0, sumB = 0, bestT = 128, bestVar = -1;
    for (let t = 0; t < 256; t++) {
      wB += hist[t];
      if (!wB) continue;
      const wF = total - wB;
      if (!wF) break;
      sumB += t * hist[t];
      const mB = sumB / wB;
      const mF = (sumAll - sumB) / wF;
      const v = wB * wF * (mB - mF) * (mB - mF);
      if (v > bestVar) { bestVar = v; bestT = t; }
    }
    const mask = new Uint8Array(total);
    for (let i = 0; i < total; i++) mask[i] = grey[i] > bestT ? 1 : 0;
    const seen = new Uint8Array(total);
    const stack = new Int32Array(total);
    let best = null;
    for (let start = 0; start < total; start++) {
      if (!mask[start] || seen[start]) continue;
      let top = 0;
      stack[top++] = start;
      seen[start] = 1;
      let count = 0;
      let minSum = 1e9, maxSum = -1e9, minDiff = 1e9, maxDiff = -1e9;
      let tl = [0, 0], tr = [0, 0], br = [0, 0], bl = [0, 0];
      while (top) {
        const idx = stack[--top];
        const x = idx % sw;
        const y = (idx - x) / sw;
        count++;
        const s = x + y;
        const d = x - y;
        if (s < minSum) { minSum = s; tl = [x, y]; }
        if (s > maxSum) { maxSum = s; br = [x, y]; }
        if (d > maxDiff) { maxDiff = d; tr = [x, y]; }
        if (d < minDiff) { minDiff = d; bl = [x, y]; }
        if (x > 0 && mask[idx - 1] && !seen[idx - 1]) { seen[idx - 1] = 1; stack[top++] = idx - 1; }
        if (x < sw - 1 && mask[idx + 1] && !seen[idx + 1]) { seen[idx + 1] = 1; stack[top++] = idx + 1; }
        if (y > 0 && mask[idx - sw] && !seen[idx - sw]) { seen[idx - sw] = 1; stack[top++] = idx - sw; }
        if (y < sh - 1 && mask[idx + sw] && !seen[idx + sw]) { seen[idx + sw] = 1; stack[top++] = idx + sw; }
      }
      if (!best || count > best.count) best = { count, quad: [tl, tr, br, bl] };
    }

    let problem = "";
    let points = null;
    if (!best || best.count > total * 0.97) {
      problem = "Show the whole card inside the frame.";
    } else if (best.count < total * CAM_GUIDE.blobMin) {
      problem = "Move closer: the card is too small in the frame.";
    } else {
      const q = best.quad;
      const dist = (p, r) => Math.hypot(p[0] - r[0], p[1] - r[1]);
      const topSide = dist(q[0], q[1]);
      const rightSide = dist(q[1], q[2]);
      const bottomSide = dist(q[2], q[3]);
      const leftSide = dist(q[3], q[0]);
      const wSide = (topSide + bottomSide) / 2;
      const hSide = (leftSide + rightSide) / 2;
      const ratio = Math.min(wSide, hSide) / Math.max(wSide, hSide, 1);
      const skew = Math.max(
        Math.abs(topSide - bottomSide) / Math.max(topSide, bottomSide, 1),
        Math.abs(leftSide - rightSide) / Math.max(leftSide, rightSide, 1));
      const area = 0.5 * Math.abs(
        q[0][0] * q[1][1] - q[1][0] * q[0][1] +
        q[1][0] * q[2][1] - q[2][0] * q[1][1] +
        q[2][0] * q[3][1] - q[3][0] * q[2][1] +
        q[3][0] * q[0][1] - q[0][0] * q[3][1]);
      const areaFrac = area / total;
      const margin = Math.min(...q.map(([x, y]) => Math.min(x, y, sw - 1 - x, sh - 1 - y)));
      // Sharpness of the printed detail inside the card box.
      let x0 = sw, x1 = 0, y0 = sh, y1 = 0;
      for (const [x, y] of q) {
        if (x < x0) x0 = x;
        if (x > x1) x1 = x;
        if (y < y0) y0 = y;
        if (y > y1) y1 = y;
      }
      let lap = 0;
      let lapN = 0;
      for (let y = Math.max(1, y0); y <= Math.min(sh - 2, y1); y++) {
        for (let x = Math.max(1, x0); x <= Math.min(sw - 2, x1); x++) {
          const c = y * sw + x;
          lap += Math.abs(4 * grey[c] - grey[c - sw] - grey[c + sw] - grey[c - 1] - grey[c + 1]);
          lapN++;
        }
      }
      const focus = lapN ? lap / lapN : 0;
      points = camQuadToOverlay(q, sw, sh);
      if (margin < CAM_GUIDE.marginMin) {
        problem = "Show the whole card: move back until all four corners are inside the frame.";
      } else if (areaFrac < CAM_GUIDE.far) {
        problem = "Move closer: the card is too small in the frame.";
      } else if (ratio < CAM_GUIDE.aspectMin || ratio > CAM_GUIDE.aspectMax || skew > CAM_GUIDE.skewMax) {
        problem = "Hold the card flat and straight, with all four corners in view.";
      } else if (focus < CAM_GUIDE.focusMin) {
        problem = "Steady the card and keep it sharp: the picture is blurry.";
      } else if (motion > CAM_GUIDE.stillMax) {
        problem = "Hold still.";
      }
    }

    const frame = document.querySelector(".cam-frame");
    if (!problem && points) {
      if (!camGuideHeld) camGuideHeld = Date.now();
      const held = Date.now() - camGuideHeld;
      drawCamQuad(points, true);
      if (frame) frame.classList.add("ready");
      camStatus(held >= CAM_GUIDE.holdMs
        ? "Taking the photo…"
        : "Card is clear. Hold still: the photo is taken by itself, or press Capture.", "live");
      if (held >= CAM_GUIDE.holdMs) {
        camGuideHeld = 0;
        stopCamGuide();
        shoot();
      }
    } else {
      camGuideHeld = 0;
      drawCamQuad(points, false);
      if (frame) frame.classList.remove("ready");
      camStatus(problem || "Show the whole card inside the frame.");
    }
  }

  function cameraErrorMessage(error) {
    const name = error && error.name;
    if (name === "NotAllowedError" || name === "PermissionDeniedError") {
      return "Camera permission was denied. Allow camera access for this site, then try again or use Upload.";
    }
    if (name === "NotFoundError" || name === "DevicesNotFoundError") {
      return "No camera was found. Connect a camera or use Upload.";
    }
    if (name === "NotReadableError" || name === "TrackStartError") {
      return "The camera is busy in another app. Close it there, then try again.";
    }
    if (name === "OverconstrainedError") {
      return "The requested camera mode is unavailable. Try again or use Upload.";
    }
    return "Camera unavailable" + (error && (error.message || error.name) ? " (" + (error.message || error.name) + ")" : "") + ". Use Upload instead.";
  }

  // The track can report the sensor's landscape size while the element paints a
  // portrait frame (or the reverse), so the canvas must be sized from the
  // picture that drawImage() really draws. One frame on a 16x16 square shows
  // which way the paint spreads.
  function drawnFrameSize(video) {
    const rw = video.videoWidth || 0;
    const rh = video.videoHeight || 0;
    if (!rw || !rh) return { w: rw, h: rh, painted: false };
    const big = Math.max(rw, rh);
    const small = Math.min(rw, rh);
    const S = 16;
    try {
      const c = document.createElement("canvas");
      c.width = S;
      c.height = S;
      const g = c.getContext("2d", { willReadFrequently: true });
      if (!g) return { w: rw, h: rh, painted: false };
      g.scale(S / big, S / big);
      g.drawImage(video, 0, 0);
      const px = g.getImageData(0, 0, S, S).data;
      const painted = (x, y) => px[(y * S + x) * 4 + 3] > 0;
      let any = false;
      for (let i = 3; i < px.length; i += 4) if (px[i] > 0) { any = true; break; }
      if (!any) return { w: rw, h: rh, painted: false };
      if (painted(S - 1, 1) && !painted(1, S - 1)) return { w: big, h: small, painted: true };
      if (painted(1, S - 1) && !painted(S - 1, 1)) return { w: small, h: big, painted: true };
      return { w: rw, h: rh, painted: true };
    } catch (_) {
      return { w: rw, h: rh, painted: false };
    }
  }

  function waitForVideo(video, timeout = 8000) {
    const ready = () => video.readyState >= HTMLMediaElement.HAVE_CURRENT_DATA
      && video.videoWidth > 0 && video.videoHeight > 0 && drawnFrameSize(video).painted;
    if (ready()) return Promise.resolve();
    return new Promise((resolve, reject) => {
      let done = false;
      const finish = (error) => {
        if (done) return;
        done = true;
        clearTimeout(timer);
        clearInterval(poll);
        for (const name of ["loadedmetadata", "loadeddata", "canplay", "playing", "resize"]) {
          video.removeEventListener(name, onReady);
        }
        video.removeEventListener("error", onError);
        error ? reject(error) : resolve();
      };
      const onReady = () => { if (ready()) finish(); };
      const onError = () => finish(new Error("the camera video stream failed"));
      const timer = setTimeout(() => finish(new Error("camera did not become ready")), timeout);
      const poll = setInterval(onReady, 100);
      for (const name of ["loadedmetadata", "loadeddata", "canplay", "playing", "resize"]) {
        video.addEventListener(name, onReady);
      }
      video.addEventListener("error", onError);
      onReady();
    });
  }

  async function populateCameraDevices(activeTrack) {
    const sel = $("#cam-device");
    if (!navigator.mediaDevices || !navigator.mediaDevices.enumerateDevices) {
      sel.hidden = true;
      return;
    }
    try {
      const devices = await navigator.mediaDevices.enumerateDevices();
      const cams = devices.filter((d) => d.kind === "videoinput");
      if (cams.length <= 1) {
        sel.hidden = true;
        return;
      }
      const currentId = activeTrack && activeTrack.getSettings ? activeTrack.getSettings().deviceId : "";
      sel.innerHTML = cams.map((d, i) =>
        `<option value="${esc(d.deviceId)}" ${d.deviceId === currentId ? "selected" : ""}>${esc(d.label || `Camera ${i + 1}`)}</option>`
      ).join("");
      sel.hidden = false;
    } catch (_) {
      sel.hidden = true;
    }
  }

  async function startCameraStream(deviceId) {
    const video = $("#video");
    camStatus("");
    $("#cam-res").textContent = "";

    if (stream) {
      stream.getTracks().forEach((t) => t.stop());
      stream = null;
    }
    constrainTask = Promise.resolve();

    const size = { width: { ideal: 4096 }, height: { ideal: 4096 } };
    const preferred = deviceId
      ? { deviceId: { exact: deviceId }, ...size }
      : { facingMode: { ideal: "environment" }, ...size };
    let opened;
    try {
      opened = await navigator.mediaDevices.getUserMedia({ video: preferred, audio: false });
    } catch (e) {
      // Some phone cameras reject the large frame size. Ask for the same camera
      // (or the rear one) at its default size before reporting a failure.
      if (!e || (e.name !== "OverconstrainedError" && e.name !== "NotSupportedError" && e.name !== "TypeError")) {
        throw e;
      }
      const plain = deviceId ? { deviceId: { exact: deviceId } } : { facingMode: { ideal: "environment" } };
      opened = await navigator.mediaDevices.getUserMedia({ video: plain, audio: false });
    }
    stream = opened;

    // Phone Safari starts the preview only when these are attributes on the
    // element before the stream is attached.
    video.setAttribute("playsinline", "");
    video.setAttribute("autoplay", "");
    video.setAttribute("muted", "");
    video.muted = true;
    video.srcObject = stream;
    try { await video.play(); } catch (_) { /* autoplay still starts the preview */ }
    await waitForVideo(video);
    if (video.paused) {
      try { await video.play(); } catch (_) { /* waitForVideo has the frames */ }
    }
    const track = stream.getVideoTracks()[0];
    // The default preview is often 1080p; ask the sensor for its largest frame
    // so a capture is the camera's real resolution, not a video crop. Some
    // phones never settle this request, so it gets a short limit.
    if (track && track.getCapabilities) {
      const caps = track.getCapabilities() || {};
      const maxW = caps.width && caps.width.max;
      const maxH = caps.height && caps.height.max;
      if (maxW && maxH && (maxW > video.videoWidth || maxH > video.videoHeight)) {
        // Phone cameras have landscape sensor sizes and rotate the picture for
        // the screen. Ask in landscape numbers so the frame stays upright.
        const longSide = Math.max(maxW, maxH);
        const shortSide = Math.min(maxW, maxH);
        try {
          constrainTask = track.applyConstraints({
            width: { ideal: longSide },
            height: { ideal: shortSide },
          }).catch(() => {});
          await Promise.race([
            constrainTask,
            new Promise((_, reject) => setTimeout(() => reject(new Error("constraint timeout")), 1500)),
          ]);
          await new Promise((r) => setTimeout(r, 300));
          await video.play();
          await waitForVideo(video, 3000);
        } catch (_) { /* keep the frame the camera gave */ }
      }
    }
    const frame = drawnFrameSize(video);
    const w = frame.w || video.videoWidth || 0;
    const h = frame.h || video.videoHeight || 0;
    if (w && h) $("#cam-res").textContent = `${w}×${h}`;
    await populateCameraDevices(track);
  }

  // On a phone the phone's own camera app gives the real photo, at full
  // resolution and upright, and the file goes up as its own bytes. The webcam
  // preview stays for a computer. A new input element is made for every shot:
  // a reused phone camera input can hand back the photo it took before.
  function phoneCameraInput() {
    if (!window.matchMedia || !window.matchMedia("(pointer: coarse)").matches) return null;
    const input = document.createElement("input");
    input.type = "file";
    input.accept = "image/*";
    input.setAttribute("capture", "environment");
    input.className = "file-hold";
    input.tabIndex = -1;
    input.setAttribute("aria-hidden", "true");
    document.body.appendChild(input);
    return input;
  }

  async function openCamera() {
    if (!quotaAllowsUse()) return;
    // Use this click to unlock sound, so the alarm can beep on strict phones.
    unlockAlarmAudio();
    const native = phoneCameraInput();
    if (native) {
      if (quotaClock.nativeStop) quotaClock.nativeStop();
      if (!beginCameraUse()) {
        if (native.parentNode) native.parentNode.removeChild(native);
        return;
      }
      const openedAt = Date.now();
      let timer = null;
      let cleanupTimer = null;
      let ended = false;
      const cleanup = () => {
        clearTimeout(timer);
        clearTimeout(cleanupTimer);
        native.removeEventListener("change", onChange);
        window.removeEventListener("focus", onFocus);
        if (native.parentNode) native.parentNode.removeChild(native);
      };
      // The photo clock stops when the camera app returns, but the file can
      // arrive a moment later, so the change listener stays a short while.
      const stop = () => {
        if (ended) return;
        ended = true;
        quotaClock.nativeReturnAt = Date.now();
        if (quotaClock.nativeStop === stop) quotaClock.nativeStop = null;
        window.removeEventListener("focus", onFocus);
        clearTimeout(timer);
        endCameraUse();
        cleanupTimer = setTimeout(cleanup, 60000);
      };
      const onChange = (ev) => {
        const file = ev.target.files && ev.target.files[0];
        stop();
        cleanup();
        if (!file) return;
        // A photo taken now is new; a file the camera hands back from before
        // carries an older time.
        const made = Number(file.lastModified) || 0;
        if (made > 0 && made < openedAt - 15000) {
          toast("The camera gave back an old photo. Take the photo again.");
          return;
        }
        loadFile(file, null, "", true);
      };
      const onFocus = () => { if (document.visibilityState !== "hidden") stop(); };
      quotaClock.nativeStop = stop;
      native.addEventListener("change", onChange);
      window.addEventListener("focus", onFocus);
      timer = setTimeout(stop, 10 * 60 * 1000);
      native.value = "";
      native.click();
      return;
    }
    lastFocusEl = document.activeElement;
    const modal = $("#modal");
    camStatus("");
    $("#cam-res").textContent = "";
    $("#cam-device").hidden = true;
    modal.hidden = false;
    $("#btn-shoot").focus();

    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      camStatus("Camera access is unavailable here. Open the app on HTTPS or localhost, or use Upload.", "bad");
      return;
    }
    try {
      await startCameraStream();
      if (!beginCameraUse()) {
        closeCamera();
        return;
      }
      startCamGuide();
    } catch (e) {
      stopCamGuide();
      if (stream) {
        stream.getTracks().forEach((t) => t.stop());
        stream = null;
      }
      $("#video").srcObject = null;
      modal.hidden = false;
      camStatus(cameraErrorMessage(e), "bad");
    }
  }

  function closeCamera() {
    stopCamGuide();
    if (quotaClock.nativeStop) quotaClock.nativeStop();
    endCameraUse();
    const modal = $("#modal");
    modal.hidden = true;
    if (stream) {
      stream.getTracks().forEach((t) => t.stop());
      stream = null;
    }
    $("#video").srcObject = null;
    $("#cam-res").textContent = "";
    if (lastFocusEl && typeof lastFocusEl.focus === "function") {
      lastFocusEl.focus();
      lastFocusEl = null;
    }
  }

  async function captureStill(video) {
    // The device's own still is the sensor frame, not the compressed preview
    // stream, so take it whenever ImageCapture can deliver one and send its
    // bytes exactly as the camera wrote them.
    const track = stream && stream.getVideoTracks ? stream.getVideoTracks()[0] : null;
    if (track && typeof window.ImageCapture === "function") {
      try {
        // Let a start-up resolution change settle first, so Safari does not
        // reconfigure the camera twice at once.
        await Promise.race([constrainTask, new Promise((r) => setTimeout(r, 1500))]);
        const still = await Promise.race([
          new ImageCapture(track).takePhoto(),
          new Promise((_, reject) =>
            setTimeout(() => reject(new Error("the still did not arrive")), STILL_TIMEOUT_MS)),
        ]);
        if (still && still.size) {
          const url = await dataURLFromBlob(still);
          // Same rule as Upload: only a format the server can read goes up as-is.
          if (SEND_AS_IS.test(url) && url.length <= MAX_SEND_CHARS) return await photoFromURL(url);
        }
      } catch (_) { /* the preview frame is the fallback */ }
    }
    // No still support: copy the frame at its real drawn size as JPEG.
    const frame = drawnFrameSize(video);
    const w = frame.w || video.videoWidth;
    const h = frame.h || video.videoHeight;
    return redrawPhoto(video, w, h, MAX_CANVAS_PIXELS, false);
  }

  async function shoot() {
    if (cameraBusy) return;
    stopCamGuide();
    cameraBusy = true;
    const button = $("#btn-shoot");
    button.disabled = true;
    const video = $("#video");
    let photo = null;
    try {
      camStatus("Taking the photo…", "live");
      // The Capture tap is a user gesture: use it to start a paused preview.
      if (video.paused) {
        try { await video.play(); } catch (_) { /* waitForVideo below reports it */ }
      }
      await waitForVideo(video, 2500);
      photo = await captureStill(video);
      if (photo) camStatus("Preparing the photo…", "live");
    } catch (e) {
      camStatus(cameraErrorMessage(e), "bad");
    } finally {
      // The camera is released before the photo goes up: a slow upload on a
      // phone must never leave Capture disabled for the next shot.
      cameraBusy = false;
      button.disabled = false;
    }
    if (!photo) {
      if (stream) startCamGuide();
      return;
    }
    closeCamera();
    // A camera capture is always sent as its own bytes. The server still keeps
    // one copy of a picture by its hash, but an earlier kept file must never
    // replace what the camera just took.
    if (state.photos[state.side]) forgetCard();
    state.photos[state.side] = photo;
    state.results[state.side] = null;
    state.guideReq[state.side] = null;
    state.frames[state.side] = null;
    state.frameDirty[state.side] = false;
    state.growth[state.side] = 0;
    state.rawPeek = false;
    // Do not auto-measure a fresh camera image. Let the user capture all
    // four corners first; Apply starts the first analysis.
    openCornerPicker();
  }

  /* ------------------------------------------------------------------ wiring */

  // On a wide screen the account buttons are drawn at the right of the first
  // row, and the card ID row sits below them. Move the account group ahead of
  // the ID group in the page when it is drawn above it, so the Tab key walks
  // the header in the same order as the eye. The CSS grid puts each group in
  // its named area, so this page order does not change the drawing.
  function alignHeaderTabOrder() {
    const bar = $(".topbar");
    const idGroup = bar && bar.querySelector(":scope > .toolbar-id");
    const accountGroup = bar && bar.querySelector(":scope > .toolbar-account");
    if (!idGroup || !accountGroup) return;
    const drawnAbove = accountGroup.getBoundingClientRect().top < idGroup.getBoundingClientRect().top - 1;
    const isAbove = accountGroup.nextElementSibling === idGroup;
    if (drawnAbove === isAbove) return;
    const focused = document.activeElement;
    if (drawnAbove) bar.insertBefore(accountGroup, idGroup);
    else idGroup.after(accountGroup);
    if (focused && accountGroup.contains(focused)) focused.focus({ preventScroll: true });
  }

  function onUnexclude() {
    const side = state.side;
    const res = state.results[side];
    if (!res || !(state.ignored[side] || []).length) return;
    state.ignored[side] = [];
    toast("Spots put back in the grade");
    analyze(side, res.warp_quad || res.quad, true, null, true);
  }

  // Put the loaded side into Adjust outline mode with the outline in hand, so
  // the visitor can drag the corners and see the tool.
  function beginOutlineMode() {
    const res = state.results[state.side];
    if (!res) return;
    state.outline = true;
    state.rawPeek = false;
    const start = state.filter === "limbo" && res.edge_quad ? res.edge_quad : res.quad;
    enterOutline(res, start);
    state.view = { z: 1, x: 0.5, y: 0.5 };
    updateZLabel();
    syncChrome();
    draw();
    renderPanel();
  }

  function onOutlineButton() {
    const res = state.results[state.side];
    if (!res) return;
    if (!state.outline) {
      state.outline = true;
      state.rawPeek = false;
      const start = state.filter === "limbo" && res.edge_quad ? res.edge_quad : res.quad;
      enterOutline(res, start);
      state.view = { z: 1, x: 0.5, y: 0.5 };
      updateZLabel();
      syncChrome();
      draw();
      renderPanel();
      return;
    }
    if (!state.photos[state.side]) return;
    const q = state.draftQuad;
    const bow = state.bowDraft || [0, 0, 0, 0];
    const applied = res.outline_bow || [0, 0, 0, 0];
    const same = q
      && q.every((p, i) => Math.abs(p[0] - res.quad[i][0]) < 0.6 && Math.abs(p[1] - res.quad[i][1]) < 0.6)
      && bow.every((value, i) => Math.abs(value - applied[i]) < 0.05);
    if (same) {
      state.outline = false;
      state.outlineGrasped = false;
      state.bowDraft = null;
      state.view = { z: 1, x: 0.5, y: 0.5 };
      updateZLabel();
      syncChrome();
      draw();
      renderPanel();
      return;
    }
    const sent = (q || res.quad).map(([x, y]) => [
      clamp(x, 0, res.source.w - 1),
      clamp(y, 0, res.source.h - 1),
    ]);
    const shortest = Math.min(
      Math.hypot(sent[1][0] - sent[0][0], sent[1][1] - sent[0][1]),
      Math.hypot(sent[2][0] - sent[1][0], sent[2][1] - sent[1][1]),
      Math.hypot(sent[3][0] - sent[2][0], sent[3][1] - sent[2][1]),
      Math.hypot(sent[0][0] - sent[3][0], sent[0][1] - sent[3][1])
    );
    const area = Math.abs(sent.reduce((sum, p, i) => {
      const n = sent[(i + 1) % 4];
      return sum + p[0] * n[1] - n[0] * p[1];
    }, 0)) / 2;
    if (shortest < 60 || area < 0.02 * res.source.w * res.source.h) {
      toast("The outline is off the photo · drag it back over the card");
      return;
    }
    analyze(state.side, sent, false, null, true, 0, false, false, bow);
  }

  function bindCameraAndModals() {
    $("#btn-camera").addEventListener("click", openCamera);
    const c2 = $("#btn-camera2");
    if (c2) c2.addEventListener("click", openCamera);
    $("#btn-shoot").addEventListener("click", shoot);
    $("#btn-close").addEventListener("click", closeCamera);
    $("#modal").addEventListener("click", (ev) => { if (ev.target.id === "modal") closeCamera(); });
    $("#cam-device").addEventListener("change", async (ev) => {
      stopCamGuide();
      try {
        await startCameraStream(ev.target.value);
        startCamGuide();
      } catch (e) {
        camStatus(cameraErrorMessage(e), "bad");
      }
    });
    $("#btn-shortcuts").addEventListener("click", () => toggleShortcutsModal());
    $("#btn-close-shortcuts").addEventListener("click", () => toggleShortcutsModal(false));
    $("#shortcuts-modal").addEventListener("click", (ev) => {
      if (ev.target.id === "shortcuts-modal") toggleShortcutsModal(false);
    });
  }

  // The visitor sample card: the owner's BGS 10 Kareem Abdul-Jabbar sticker,
  // loaded into Adjust outline mode without using the visitor's free card.
  let sampleLoading = false;

  async function loadSampleCard() {
    const sample = window.SAMPLE_CARD;
    if (!sample || !sample.url || sampleLoading) return;
    if (state.results.front || state.results.back) return;
    sampleLoading = true;
    try {
      const res = await fetch(sample.url, { credentials: "same-origin" });
      if (!res.ok) return;
      const blob = await res.blob();
      const type = blob.type || "image/webp";
      const name = String(sample.url).split("?")[0].split("/").pop() || "sample.webp";
      const file = new File([blob], name, { type });
      await loadFile(file, null, "", false, true);
    } catch (_) {
      /* the page stays empty when the sample cannot be loaded */
    } finally {
      sampleLoading = false;
    }
  }

  async function pasteFromClipboard() {
    if (!(navigator.clipboard && navigator.clipboard.read)) {
      toast("Press Ctrl+V (or Cmd+V) to paste an image from your clipboard.", "info");
      return;
    }
    try {
      const items = await navigator.clipboard.read();
      for (const item of items) {
        const imgType = item.types.find((t) => t.startsWith("image/"));
        if (imgType) {
          const blob = await item.getType(imgType);
          await loadFile(new File([blob], "pasted.png", { type: imgType }));
          return;
        }
      }
      toast("No image found in clipboard. Copy a photo first, then press Ctrl+V.");
    } catch (_) {
      toast("Press Ctrl+V (or Cmd+V) to paste an image from your clipboard.", "info");
    }
  }

  function bindPasteControls() {
    const pasteBtn = $("#btn-paste");
    if (pasteBtn) pasteBtn.addEventListener("click", pasteFromClipboard);
    window.addEventListener("paste", (ev) => {
      const items = ev.clipboardData && ev.clipboardData.items;
      if (!items) return;
      for (const item of items) {
        if (item.type && item.type.startsWith("image/")) {
          const file = item.getAsFile();
          if (file) {
            ev.preventDefault();
            loadFile(file);
            return;
          }
        }
      }
    });
  }

  function bind() {
    $("#file").addEventListener("change", (ev) => {
      const file = ev.target.files && ev.target.files[0];
      ev.target.value = "";
      loadFile(file);
    });
    document.querySelectorAll('label[for="file"]').forEach((lbl) => {
      lbl.addEventListener("keydown", (ev) => {
        if (ev.key === "Enter" || ev.key === " ") {
          ev.preventDefault();
          $("#file").click();
        }
      });
    });
    const saveTop = $("#btn-save-top");
    if (saveTop) saveTop.addEventListener("click", saveToList);
    const saveMobile = $("#btn-save-mobile");
    if (saveMobile) saveMobile.addEventListener("click", saveToList);
    const quotaEl = $("#quota-chip");
    if (quotaEl) {
      quotaEl.addEventListener("click", (ev) => {
        if (ev.target && ev.target.closest && ev.target.closest("a")) {
          setTimeout(stopAlarmRing, 0);
          return;
        }
        if (alarm.ringUntil) stopAlarmRing();
      });
    }
    bindCameraAndModals();
    bindPasteControls();
    const sampleBtn = $("#btn-sample");
    if (sampleBtn) sampleBtn.addEventListener("click", loadSampleCard);


    $("#btn-reset-auto").addEventListener("click", () => {
      if (!state.photos[state.side]) return;
      analyze(state.side, null, false);
    });

    $("#btn-surface-edge").addEventListener("click", onSurfaceEdge);

    $("#btn-exclude").addEventListener("click", () => {
      state.excludePick = !state.excludePick;
      syncChrome();
    });

    $("#btn-unexclude").addEventListener("click", onUnexclude);

    $("#btn-clear-side").addEventListener("click", clearSide);
    $("#btn-clear").addEventListener("click", clearAll);
    const sidePrev = $("#side-prev");
    if (sidePrev) sidePrev.addEventListener("click", () => stepSide(-1));
    const sideNext = $("#side-next");
    if (sideNext) sideNext.addEventListener("click", () => stepSide(1));
    bindViewControls();
    bindJumpsAndDrop();
    const ro = new ResizeObserver(() => draw());
    ro.observe(stageWrap);
    window.addEventListener("resize", () => draw());
  }

  async function onSurfaceEdge() {
    const side = state.side;
    if (!state.photos[side]) return;
    state.outline = false;
    state.outlineGrasped = false;
    state.draftQuad = null;
    setOpticalFilter("surface");
    const current = state.results[side];
    const quad = current ? (current.edge_quad || current.quad) : null;
    await analyze(side, quad, true, "surface");
    const res = state.results[side];
    if (res && res.detection) {
      const support = res.detection.surface_support || 0;
      toast(
        res.detection.default_outline
          ? "The automatic outline is not a sure 90 degree card box - the default 2.5x3.5 outline was used."
          : support > 0
            ? `Surface edge snapped · ${Math.round(support * 100)}% of every side on a ridge`
            : "The surface relief did not confirm this outline - it was left unchanged."
      );
    }
  }

  function resetOutlineState() {
    state.outline = false;
    state.outlineGrasped = false;
    state.rawPeek = false;
    state.draftQuad = null;
    state.bowDraft = null;
    state.focusTarget = null;
  }

  function clearSide() {
    const s = state.side;
    forgetCard();
    state.photos[s] = null;
    state.results[s] = null;
    state.guideReq[s] = null;
    state.ignored[s] = [];
    state.excludePick = false;
    state.frames[s] = null;
    state.frameDirty[s] = false;
    resetOutlineState();
    state.growth[s] = 0;
    state.view = { z: 1, x: 0.5, y: 0.5 };
    updateZLabel();
    const other = s === "front" ? "back" : "front";
    if (!state.results[other]) state.grades = null;
    state.savedGrades = null;
    updateTabs();
    syncEmpty();
    syncChrome();
    draw();
    renderPanel();
    scheduleGrade(0);
  }

  function clearAll() {
    forgetCard();
    state.photos = { front: null, back: null };
    state.results = { front: null, back: null };
    state.guideReq = { front: null, back: null };
    state.frames = { front: null, back: null };
    state.frameDirty = { front: false, back: false };
    state.growth = { front: 0, back: 0 };
    state.grades = null;
    state.savedGrades = null;
    resetOutlineState();
    state.imgs.clear();
    state.filterCache.clear();
    state.view = { z: 1, x: 0.5, y: 0.5 };
    updateZLabel();
    updateTabs();
    syncEmpty();
    syncChrome();
    draw();
    renderPanel();
  }

  function bindViewControls() {
    document.querySelectorAll(".tab, .mtab").forEach((tab) => {
      tab.addEventListener("click", () => switchSide(tab.dataset.side));
    });
    document.querySelectorAll(".mview").forEach((btn) => {
      btn.addEventListener("click", () => {
        document.querySelectorAll(".mview").forEach((b) => b.classList.toggle("active", b === btn));
        const target = btn.dataset.mview === "report" ? panel : $("#stage-wrap");
        target.scrollIntoView({ behavior: "smooth", block: "start" });
      });
    });
    document.querySelectorAll("#filter-group .seg").forEach((btn) => {
      btn.addEventListener("click", () => setOpticalFilter(btn.dataset.filter));
    });
    document.querySelectorAll("[data-zoom]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const mode = btn.dataset.zoom;
        if (mode === "fit") {
          fitView();
        } else if (mode === "in") {
          setZoom(state.view.z * 1.5);
        } else {
          setZoom(state.view.z / 1.5);
        }
      });
    });
    const canvasFit = $("#btn-canvas-fit");
    if (canvasFit) canvasFit.addEventListener("click", () => fitView());
    $("#btn-raw-peek").addEventListener("click", () => {
      if (!state.results[state.side] || state.outline) return;
      state.rawPeek = !state.rawPeek;
      state.view = { z: 1, x: 0.5, y: 0.5 };
      updateZLabel();
      syncChrome();
      draw();
    });
    $("#chk-defects").addEventListener("change", (ev) => { state.showDefects = ev.target.checked; draw(); });
    $("#chk-pixel").addEventListener("change", (ev) => { state.pixel = ev.target.checked; draw(); });
    $("#chk-loupe").addEventListener("change", (ev) => { state.loupe = ev.target.checked; draw(); });
    $("#btn-loupe-mag").addEventListener("click", () => {
      const idx = LOUPE_MAGS.indexOf(state.loupeZoom);
      state.loupeZoom = LOUPE_MAGS[(idx + 1) % LOUPE_MAGS.length];
      if (!state.loupe) {
        state.loupe = true;
        $("#chk-loupe").checked = true;
      }
      syncChrome();
      draw();
    });
    $("#scale").addEventListener("change", (ev) => {
      state.scale = ev.target.value;
      scheduleGrade(0);
    });
    $("#corner-shape").addEventListener("change", async (ev) => {
      const next = ev.target.value === "square" ? "square" : "round";
      if (next === state.cornerShape) return;
      state.cornerShape = next;
      state.grades = null;
      draw();
      renderPanel();
      // Rebuild corner masks and scores from each loaded original photo.
      for (const side of ["front", "back"]) {
        if (!state.photos[side]) continue;
        const req = state.guideReq[side] || {};
        await analyze(side, Array.isArray(req.quad) ? req.quad : null, true,
          req.detect || null, !!req.exact, Number(req.margin) || 0, true, false,
          Array.isArray(req.bow) ? req.bow : undefined);
      }
    });
    const cornerPickerBtn = $("#btn-corner-picker");
    if (cornerPickerBtn) cornerPickerBtn.addEventListener("click", openCornerPicker);
    bindCornerPicker();
    const cardBtn = $("#btn-card");
    if (cardBtn) cardBtn.addEventListener("click", openCard);
    const sportSel = $("#card-sport");
    if (sportSel) sportSel.addEventListener("change", () => syncSportField());
    const categorySel = $("#card-category");
    if (categorySel) categorySel.addEventListener("change", (ev) => {
      const value = ev.target.value;
      if (value === "sports") state.game = "sports";
      else if (value === "tcg") state.game = "tcg";
      else if (value === "other") state.game = "other";
      else state.game = "";
      syncSportField();
      syncCategoryField();
      if (state.results[state.side]) scheduleGrade(0);
    });
    syncSportField();
    syncCategoryField();
  }


  const cornerPicker = { open:false, image:null, points:null, seedPoints:null, seedSteps:null, arms:null, selected:0, selectedSide:-1, side:null, clickCenter:null, zoom:1, animationFrame:0, dashPhase:0 };
  const CORNER_NAMES = ["Top left","Top right","Bottom right","Bottom left"];
  function cornerPickerSegmentDistance(p,a,b){
    const dx=b[0]-a[0],dy=b[1]-a[1],den=dx*dx+dy*dy;
    const t=den?clamp(((p[0]-a[0])*dx+(p[1]-a[1])*dy)/den,0,1):0;
    return Math.hypot(p[0]-(a[0]+t*dx),p[1]-(a[1]+t*dy));
  }
  function cornerPickerIsConvex(pts){
    let sign=0;
    for(let i=0;i<4;i++){
      const a=pts[i],b=pts[(i+1)%4],c=pts[(i+2)%4];
      const cross=(b[0]-a[0])*(c[1]-b[1])-(b[1]-a[1])*(c[0]-b[0]);
      if(Math.abs(cross)<1)return false;
      const next=Math.sign(cross);
      if(sign&&next!==sign)return false;
      sign=next;
    }
    return true;
  }
  function cornerPickerOffsetQuad(points, inwardPx) {
    if(!cornerPickerIsConvex(points))return null;
    let area=0;
    for(let i=0;i<4;i++){const a=points[i],b=points[(i+1)%4];area+=a[0]*b[1]-b[0]*a[1];}
    const orientation=area>=0?1:-1, lines=[];
    for(let i=0;i<4;i++){
      const a=points[i],b=points[(i+1)%4],dx=b[0]-a[0],dy=b[1]-a[1],len=Math.hypot(dx,dy);
      if(len<1e-6)return null;
      const nx=orientation*(-dy/len),ny=orientation*(dx/len);
      lines.push({x:a[0]+nx*inwardPx,y:a[1]+ny*inwardPx,dx,dy});
    }
    const out=[];
    for(let i=0;i<4;i++){
      const prev=lines[(i+3)%4],next=lines[i],den=prev.dx*next.dy-prev.dy*next.dx;
      if(Math.abs(den)<1e-8)return null;
      const t=((next.x-prev.x)*next.dy-(next.y-prev.y)*next.dx)/den;
      out.push([prev.x+t*prev.dx,prev.y+t*prev.dy]);
    }
    return cornerPickerIsConvex(out)?out:null;
  }
  function cornerPickerFitScale(){
    const image=cornerPicker.image;if(!image)return 1;
    return Math.min((window.innerWidth-64)/image.naturalWidth,(window.innerHeight*.66)/image.naturalHeight,1);
  }
  function setCornerPickerZoom(next,clientX,clientY){
    if(!cornerPicker.image)return;
    const wrap=$(".corner-picker-image-wrap"),canvas=$("#corner-picker-canvas"),oldRect=canvas.getBoundingClientRect(),wrapRect=wrap.getBoundingClientRect();
    const ax=Number.isFinite(clientX)?clientX:wrapRect.left+wrap.clientWidth/2;
    const ay=Number.isFinite(clientY)?clientY:wrapRect.top+wrap.clientHeight/2;
    const ix=oldRect.width?(ax-oldRect.left)/oldRect.width:.5,iy=oldRect.height?(ay-oldRect.top)/oldRect.height:.5;
    cornerPicker.zoom=clamp(next,1,10);drawCornerPicker();
    const nr=canvas.getBoundingClientRect();
    wrap.scrollLeft+=nr.left+ix*nr.width-ax;wrap.scrollTop+=nr.top+iy*nr.height-ay;
  }
  function moveSelectedCornerSide(inwardPx){
    const pts=cornerPicker.points,side=cornerPicker.selectedSide;
    if(!cornerPicker.open||side<0||!Array.isArray(pts)||pts.length!==4||!pts.every(p=>p&&Number.isFinite(p[0])&&Number.isFinite(p[1])))return false;
    const a=pts[side],b=pts[(side+1)%4],cx=pts.reduce((v,p)=>v+p[0],0)/4,cy=pts.reduce((v,p)=>v+p[1],0)/4;
    const mx=(a[0]+b[0])/2,my=(a[1]+b[1])/2,nx=cx-mx,ny=cy-my,len=Math.hypot(nx,ny);
    if(len<1e-6)return false;
    const dx=nx/len*inwardPx,dy=ny/len*inwardPx,candidate=pts.map(p=>p.slice());
    candidate[side]=[a[0]+dx,a[1]+dy];candidate[(side+1)%4]=[b[0]+dx,b[1]+dy];
    if(!cornerPickerIsConvex(candidate))return false;
    cornerPicker.points=candidate;
    $("#corner-picker-state").textContent=(["Top","Right","Bottom","Left"][side])+" side moved "+(inwardPx>0?"inward toward the card centre":"outward")+" by "+Math.abs(inwardPx)+" pixel.";
    drawCornerPicker();return true;
  }
  function nudgeCornerPicker(keyX,keyY,step=1){
    if(!cornerPicker.open)return false;
    const pts=cornerPicker.points;
    if(!Array.isArray(pts)||pts.length!==4||!pts.every(p=>p&&Number.isFinite(p[0])&&Number.isFinite(p[1])))return false;
    if(!keyX&&!keyY)return false;
    const dx=keyX*step,dy=keyY*step,candidate=pts.map(p=>p.slice());
    if(cornerPicker.selectedSide>=0){
      const side=cornerPicker.selectedSide,a=pts[side],b=pts[(side+1)%4];
      const cx=pts.reduce((v,p)=>v+p[0],0)/4,cy=pts.reduce((v,p)=>v+p[1],0)/4;
      const mx=(a[0]+b[0])/2,my=(a[1]+b[1])/2;
      let nx=cx-mx,ny=cy-my,n=Math.hypot(nx,ny);
      if(n<1e-6)return false;
      nx/=n;ny/=n;
      const inward=dx*nx+dy*ny>0;
      candidate[side]=[a[0]+dx,a[1]+dy];
      candidate[(side+1)%4]=[b[0]+dx,b[1]+dy];
      if(!cornerPickerIsConvex(candidate))return false;
      cornerPicker.points=candidate;
      $("#corner-picker-state").textContent=(["Top","Right","Bottom","Left"][side])+" side moved "+(inward?"toward the card centre":"outward")+". Both corner dots and the grading boundary follow.";
    }else{
      const corner=cornerPicker.selected;
      if(corner<0||corner>3)return false;
      candidate[corner]=[candidate[corner][0]+dx,candidate[corner][1]+dy];
      if(!cornerPickerIsConvex(candidate))return false;
      cornerPicker.points=candidate;
      $("#corner-picker-state").textContent=CORNER_NAMES[corner]+" apex moved. Both adjoining sides follow the dot.";
    }
    drawCornerPicker();
    return true;
  }
  function bindCornerPicker() {
    $("#corner-picker-close").addEventListener("click", closeCornerPicker);
    $("#corner-picker-spread-out").addEventListener("click",()=>{
      const pts=cornerPicker.points;if(!pts||!pts.every(p=>p&&Number.isFinite(p[0])&&Number.isFinite(p[1])))return;
      const next=cornerPickerOffsetQuad(pts,-1);if(!next)return;
      cornerPicker.points=next;$("#corner-picker-state").textContent="All four sides moved outward by 1 pixel.";drawCornerPicker();
    });
    $("#corner-picker-spread-in").addEventListener("click",()=>{
      const pts=cornerPicker.points;if(!pts||!pts.every(p=>p&&Number.isFinite(p[0])&&Number.isFinite(p[1])))return;
      const next=cornerPickerOffsetQuad(pts,1);if(!next)return;
      cornerPicker.points=next;$("#corner-picker-state").textContent="All four sides moved inward by 1 pixel.";drawCornerPicker();
    });
    $("#corner-picker-side-in").addEventListener("click",()=>moveSelectedCornerSide(1));
    $("#corner-picker-side-out").addEventListener("click",()=>moveSelectedCornerSide(-1));
    $("#corner-picker-zoom-in").addEventListener("click",()=>setCornerPickerZoom(cornerPicker.zoom*1.25));
    $("#corner-picker-zoom-out").addEventListener("click",()=>setCornerPickerZoom(cornerPicker.zoom/1.25));
    $("#corner-picker-zoom-fit").addEventListener("click",()=>setCornerPickerZoom(1));
    $(".corner-picker-image-wrap").addEventListener("wheel",ev=>{
      if(!cornerPicker.open)return;ev.preventDefault();
      setCornerPickerZoom(cornerPicker.zoom*(ev.deltaY<0?1.15:1/1.15),ev.clientX,ev.clientY);
    },{passive:false});
    $("#corner-picker-apply").addEventListener("click", applyCornerPicker);
    // Physical touch controls use the same validated movement path as keyboard arrows.
    document.querySelectorAll("[data-corner-dpad]").forEach(btn=>{
      btn.addEventListener("click",()=>{
        if(!cornerPicker.open)return;
        const dir=btn.dataset.cornerDpad;
        const move={up:[0,-1],right:[1,0],down:[0,1],left:[-1,0]}[dir];
        if(move)nudgeCornerPicker(move[0],move[1],1);
      });
    });
    // Handle mobile finger taps directly with Touch Events. Some mobile
    // browsers deliver an unreliable canvas PointerEvent after scrolling or
    // zooming, so touch input uses changedTouches while mouse/pen use pointers.
    const cornerCanvas=$("#corner-picker-canvas");
    const handleCornerPickerTap=(clientX,clientY)=>{
      if (!cornerPicker.open || !cornerPicker.image) return;
      const rect=cornerCanvas.getBoundingClientRect();
      if (!rect.width || !rect.height) return;
      const tap=[
        clamp((clientX-rect.left)*cornerCanvas.width/rect.width,0,cornerCanvas.width-1),
        clamp((clientY-rect.top)*cornerCanvas.height/rect.height,0,cornerCanvas.height-1)
      ];
      const pts=cornerPicker.points||[];
      const names=["Top","Right","Bottom","Left"];
      // Side midpoint handles have first refusal on every tap once the four
      // apexes exist. Their hit area follows the visible circle and is enlarged
      // slightly for finger accuracy; corner re-picks and edge hits run later.
      const complete=pts.length===4&&pts.every(p=>p&&Number.isFinite(p[0])&&Number.isFinite(p[1]));
      if(complete){
        const scale=cornerPickerFitScale()*cornerPicker.zoom;
        const visibleRadius=Math.max(18,34/scale);
        const hitRadius=Math.max(visibleRadius+8,26/scale);
        let midpointSide=-1,midpointDistance=Infinity;
        for(let i=0;i<4;i++){
          const a=pts[i],b=pts[(i+1)%4],mx=(a[0]+b[0])/2,my=(a[1]+b[1])/2;
          const d=Math.hypot(tap[0]-mx,tap[1]-my);
          if(d<=hitRadius&&d<midpointDistance){midpointDistance=d;midpointSide=i;}
        }
        if(midpointSide>=0){
          cornerPicker.selectedSide=midpointSide;
          $("#corner-picker-state").textContent=names[midpointSide]+" side selected. Use IN or OUT to move this side one pixel at a time.";
          drawCornerPicker();
          return;
        }
      }
      // Tapping an existing apex re-runs its finder. Each repeat advances the
      // seed by one source pixel in a deterministic spiral around the origin.
      let repeatedCorner=-1,repeatedDistance=Infinity;
      for(let i=0;i<4;i++){
        const p=pts[i];
        const target=p&&Number.isFinite(p[0])&&Number.isFinite(p[1])
          ? p
          : (i===cornerPicker.selected&&cornerPicker.clickCenter?cornerPicker.clickCenter:null);
        if(!target)continue;
        const d=Math.hypot(tap[0]-target[0],tap[1]-target[1]);
        if(d<Math.max(22,cornerCanvas.width*.009)&&d<repeatedDistance){repeatedDistance=d;repeatedCorner=i;}
      }
      if(repeatedCorner>=0){
        const selected=repeatedCorner;
        cornerPicker.selected=selected;cornerPicker.selectedSide=-1;
        cornerPicker.clickCenter=tap;
        cornerPicker.seedSteps=cornerPicker.seedSteps||[0,0,0,0];
        cornerPicker.seedPoints=cornerPicker.seedPoints||[null,null,null,null];
        const base=cornerPicker.seedPoints[selected]||pts[selected].slice();
        const step=++cornerPicker.seedSteps[selected];
        const spiral=[[0,0],[1,0],[1,1],[0,1],[-1,1],[-1,0],[-1,-1],[0,-1],[1,-1],[2,0],[0,2],[-2,0],[0,-2]];
        const offset=spiral[step%spiral.length];
        const seedPoint=[base[0]+offset[0],base[1]+offset[1]];
        const found=findSquareCornerInCircle(cornerPicker.image,tap,selected,seedPoint);
        cornerPicker.points[selected]=found.found?found.point:null;
        cornerPicker.arms[selected]=found.found?found.arms:null;
        $("#corner-picker-state").textContent=found.found
          ? CORNER_NAMES[selected]+" apex rechecked · seed advanced "+step+" pixel step(s)."
          : CORNER_NAMES[selected]+" apex not confirmed on this seed. Tap again to advance one pixel and retry.";
        drawCornerPicker();
        return;
      }
      if(complete){
        let nearest=-1,best=Infinity;
        for(let i=0;i<4;i++){
          const d=cornerPickerSegmentDistance(tap,pts[i],pts[(i+1)%4]);
          if(d<best){best=d;nearest=i;}
        }
        if(best<Math.max(24,cornerCanvas.width*.012)){
          cornerPicker.selectedSide=nearest;
          $("#corner-picker-state").textContent=names[nearest]+" side selected. Use the directional pad or arrow keys to move the side; point toward the card centre to move inward.";
          drawCornerPicker();
          return;
        }
      }
      cornerPicker.clickCenter=tap;
      const midX=cornerCanvas.width/2, midY=cornerCanvas.height/2;
      const left=tap[0]<midX, top=tap[1]<midY;
      let selected=top?(left?0:1):(left?3:2);
      // If the photo is off-centre, multiple taps can fall in the same
      // image quadrant. Do not overwrite an already-found corner: advance
      // clockwise to the next corner that still needs detection.
      const existing=cornerPicker.points||[null,null,null,null];
      const isFound=i=>Array.isArray(existing[i])&&existing[i].length===2&&existing[i].every(Number.isFinite);
      if(isFound(selected)){
        for(let offset=1;offset<4;offset++){
          const candidate=(selected+offset)%4;
          if(!isFound(candidate)){selected=candidate;break;}
        }
      }
      cornerPicker.selected=selected;
      cornerPicker.selectedSide=-1;
      cornerPicker.seedPoints=cornerPicker.seedPoints||[null,null,null,null];
      cornerPicker.seedSteps=cornerPicker.seedSteps||[0,0,0,0];
      const seed=cornerPicker.seedPoints[selected];
      const hasSeed=Array.isArray(seed)&&Number.isFinite(seed[0])&&Number.isFinite(seed[1]);
      const fallbackDirs=[[1,1],[-1,1],[-1,-1],[1,-1]];
      const fallbackDir=fallbackDirs[selected]||fallbackDirs[0];
      const fallbackRadius=Math.max(28,Math.min(90,cornerPicker.image.naturalWidth/9))*.5;
      const seedPoint=hasSeed?seed:[tap[0]+fallbackDir[0]*fallbackRadius,tap[1]+fallbackDir[1]*fallbackRadius];
      if(!hasSeed)cornerPicker.seedPoints[selected]=seedPoint.slice();
      cornerPicker.seedSteps[selected]=0;
      const found=findSquareCornerInCircle(cornerPicker.image,tap,selected,seedPoint);
      cornerPicker.points[selected]=found.found?found.point:null;
      cornerPicker.arms[selected]=found.found?found.arms:null;
      $("#corner-picker-state").textContent=found.found
        ? CORNER_NAMES[selected]+" apex found from two one-pixel edge traces. Zoom to 10× to inspect the intersection."
        : CORNER_NAMES[selected]+" not detected · both edges and their intersection were not confirmed. This point cannot be applied.";
      drawCornerPicker();
    };
    // Pointer-driven pan + tap: the image remains reachable at high zoom.
    // A short press selects; a drag scrolls the image viewport without losing
    // contact at the edge of the canvas on mobile.
    const imageWrap=$(".corner-picker-image-wrap");
    let pointer=null;
    let suppressCanvasClick=false;
    // Use native Touch Events on phones. Pointer capture on a scrollable
    // element is inconsistent in mobile Safari/Chrome when the finger reaches
    // the viewport edge, so keep the gesture owned by this image viewport.
    let touchPan=null;
    imageWrap.addEventListener("touchstart",ev=>{
      if(!cornerPicker.open||ev.touches.length!==1)return;
      const t=ev.touches[0];
      touchPan={x:t.clientX,y:t.clientY,lastX:t.clientX,lastY:t.clientY,moved:false};
      ev.preventDefault();
    },{passive:false});
    imageWrap.addEventListener("touchmove",ev=>{
      if(!touchPan||ev.touches.length!==1)return;
      const t=ev.touches[0],dx=t.clientX-touchPan.lastX,dy=t.clientY-touchPan.lastY;
      if(Math.hypot(t.clientX-touchPan.x,t.clientY-touchPan.y)>6)touchPan.moved=true;
      if(touchPan.moved){imageWrap.scrollLeft-=dx;imageWrap.scrollTop-=dy;}
      touchPan.lastX=t.clientX;touchPan.lastY=t.clientY;
      ev.preventDefault();
    },{passive:false});
    imageWrap.addEventListener("touchend",ev=>{
      if(!touchPan)return;
      const p=touchPan;touchPan=null;
      if(!p.moved&&cornerPicker.open)handleCornerPickerTap(p.x,p.y);
      suppressCanvasClick=true;
      setTimeout(()=>{suppressCanvasClick=false;},350);
      ev.preventDefault();
    },{passive:false});
    imageWrap.addEventListener("touchcancel",()=>{touchPan=null;},{passive:true});
    imageWrap.addEventListener("pointerdown",ev=>{
      if(ev.pointerType==="touch"||!cornerPicker.open||ev.button!==0)return;
      pointer={id:ev.pointerId,x:ev.clientX,y:ev.clientY,lastX:ev.clientX,lastY:ev.clientY,moved:false};
      try{imageWrap.setPointerCapture(ev.pointerId);}catch(_){}
      ev.preventDefault();
    });
    imageWrap.addEventListener("pointermove",ev=>{
      if(!pointer||ev.pointerId!==pointer.id)return;
      const dx=ev.clientX-pointer.lastX,dy=ev.clientY-pointer.lastY;
      if(Math.hypot(ev.clientX-pointer.x,ev.clientY-pointer.y)>6)pointer.moved=true;
      if(pointer.moved){imageWrap.scrollLeft-=dx;imageWrap.scrollTop-=dy;}
      pointer.lastX=ev.clientX;pointer.lastY=ev.clientY;
      if(pointer.moved)ev.preventDefault();
    });
    const finishPointer=ev=>{
      if(!pointer||ev.pointerId!==pointer.id)return;
      const p=pointer;pointer=null;
      if(!p.moved&&cornerPicker.open)handleCornerPickerTap(p.x,p.y);
      suppressCanvasClick=true;
      setTimeout(()=>{suppressCanvasClick=false;},350);
      try{if(imageWrap.hasPointerCapture(ev.pointerId))imageWrap.releasePointerCapture(ev.pointerId);}catch(_){}
      ev.preventDefault();
    };
    imageWrap.addEventListener("pointerup",finishPointer);
    imageWrap.addEventListener("pointercancel",ev=>{if(pointer&&ev.pointerId===pointer.id)pointer=null;});
    cornerCanvas.addEventListener("click",ev=>{
      if(!cornerPicker.open||suppressCanvasClick)return;
      handleCornerPickerTap(ev.clientX,ev.clientY);
    });
    document.addEventListener("keydown",ev=>{
      if(!cornerPicker.open)return;
      const keyX=ev.key==="ArrowRight"?1:ev.key==="ArrowLeft"?-1:0;
      const keyY=ev.key==="ArrowDown"?1:ev.key==="ArrowUp"?-1:0;
      if(!keyX&&!keyY)return;
      if(nudgeCornerPicker(keyX,keyY,ev.shiftKey?4:1))ev.preventDefault();
    });
    $("#corner-picker-modal").addEventListener("pointerdown",ev=>{if(ev.target===$("#corner-picker-modal"))closeCornerPicker();});
  }
  function openCornerPicker() {
    const side=state.side, photo=state.photos[side];
    if(!photo || !photo.url){toast("Capture or upload a card image first");return;}
    const samePhoto=cornerPicker.photoRef===photo;
    cornerPicker.open=true; cornerPicker.side=side;
    $("#corner-picker-modal").hidden=false;
    const image=new Image();
    image.onload=()=>{
      if(!cornerPicker.open || cornerPicker.side!==side)return;
      cornerPicker.image=image;
      if(!samePhoto){
        // A different upload starts a fresh guide session. Never seed it
        // from analysis output or from another photo's manually placed edges.
        cornerPicker.photoRef=photo;
        cornerPicker.clickCenter=null;
        cornerPicker.zoom=1;
        cornerPicker.seedPoints=[null,null,null,null];
        cornerPicker.seedSteps=[0,0,0,0];
        cornerPicker.points=[null,null,null,null];
        cornerPicker.arms=[null,null,null,null];
        cornerPicker.selected=0;
        cornerPicker.selectedSide=-1;
        $("#corner-picker-state").textContent="Tap near each of the four corners. The photo region selects the corner automatically; the card is measured after all four are confirmed.";
      }else{
        // Reopening the same photo restores the user's in-session geometry,
        // including partially placed corners and all subsequent side/dot edits.
        const pts=cornerPicker.points||[null,null,null,null];
        cornerPicker.points=pts.map(p=>p&&p.slice());
        cornerPicker.seedPoints=(cornerPicker.seedPoints||pts).map(p=>p&&p.slice());
        cornerPicker.seedSteps=cornerPicker.seedSteps||[0,0,0,0];
        cornerPicker.arms=cornerPicker.arms||[null,null,null,null];
        if(!cornerPicker.clickCenter && pts.every(p=>p&&Number.isFinite(p[0])&&Number.isFinite(p[1]))){
          cornerPicker.clickCenter=[pts.reduce((v,p)=>v+p[0],0)/4,pts.reduce((v,p)=>v+p[1],0)/4];
        }
        $("#corner-picker-state").textContent="Your previous corner and edge positions have been restored. Continue adjusting them or apply.";
      }
      syncCornerPicker();
    };
    image.onerror=()=>{closeCornerPicker();toast("Could not open the card image for corner picking");};
    image.src=photo.url;
  }
  function closeCornerPicker(){
    cornerPicker.open=false;
    if(cornerPicker.animationFrame)cancelAnimationFrame(cornerPicker.animationFrame);
    cornerPicker.animationFrame=0;
    $("#corner-picker-modal").hidden=true;
  }
  function syncCornerPicker(){
    drawCornerPicker();
    if(cornerPicker.animationFrame)cancelAnimationFrame(cornerPicker.animationFrame);
    const animate=()=>{
      if(!cornerPicker.open)return;
      cornerPicker.dashPhase=(cornerPicker.dashPhase+0.8)%1000;
      drawCornerPicker();
      cornerPicker.animationFrame=requestAnimationFrame(animate);
    };
    cornerPicker.animationFrame=requestAnimationFrame(animate);
  }
  function findSquareCornerInCircle(image, center, cornerIndex, seedPoint) {
    const radius=Math.max(28,Math.min(90,image.naturalWidth/9));
    const work=document.createElement("canvas");
    const scale=1; // Detect on original pixels; display zoom is independent.
    work.width=Math.max(1,Math.round(image.naturalWidth*scale));
    work.height=Math.max(1,Math.round(image.naturalHeight*scale));
    const wctx=work.getContext("2d",{willReadFrequently:true});
    wctx.drawImage(image,0,0,work.width,work.height);
    const pixels=wctx.getImageData(0,0,work.width,work.height).data;
    const cx=center[0]*scale,cy=center[1]*scale,rr=radius*scale;
    const arm=Math.max(12,Math.min(54,image.naturalWidth/22))*scale;
    const dirs=[[1,1],[-1,1],[-1,-1],[1,-1]];
    const [sxDir,syDir]=dirs[cornerIndex];
    const lum=(x,y)=>{
      x=Math.max(0,Math.min(work.width-1,Math.round(x)));
      y=Math.max(0,Math.min(work.height-1,Math.round(y)));
      const k=(y*work.width+x)*4;
      return .2126*pixels[k]+.7152*pixels[k+1]+.0722*pixels[k+2];
    };
    const edge=(x,y,nx,ny)=>Math.abs(lum(x+nx*2,y+ny*2)-lum(x-nx*2,y-ny*2));
    const seedAngle=Math.atan2((seedPoint[1]-center[1])*scale,(seedPoint[0]-center[0])*scale);
    const step=1; // Search every source-image pixel for the apex.
    const ridgeRadius=Math.max(3,Math.round(7*scale));
    const ridgeStep=1; // Trace each edge at one-pixel intervals.
    const angleOffsets=[-0.44,-0.22,0,0.22,0.44];

    const fitLine=(samples)=>{
      if(samples.length<3)return null;
      let sw=0,st=0,so=0,stt=0,sto=0;
      for(const p of samples){sw+=p.weight;st+=p.weight*p.t;so+=p.weight*p.offset;stt+=p.weight*p.t*p.t;sto+=p.weight*p.t*p.offset;}
      const den=sw*stt-st*st;
      if(sw<35||Math.abs(den)<1e-6)return null;
      const slope=(sw*sto-st*so)/den;
      const intercept=(so-slope*st)/sw;
      const mean=so/sw;
      const variance=samples.reduce((sum,p)=>sum+p.weight*(p.offset-mean)**2,0)/sw;
      if(!Number.isFinite(intercept)||!Number.isFinite(slope)||Math.sqrt(variance)>ridgeRadius*1.7)return null;
      return {intercept,slope};
    };
    const intersect=(p1,d1,p2,d2)=>{
      const cross=d1[0]*d2[1]-d1[1]*d2[0];
      if(Math.abs(cross)<0.35)return null;
      const qx=p2[0]-p1[0],qy=p2[1]-p1[1];
      const t=(qx*d2[1]-qy*d2[0])/cross;
      return [p1[0]+d1[0]*t,p1[1]+d1[1]*t];
    };

    const searchPass=(directionLimit)=>{
      let best=null,bestScore=-Infinity;
      for(let y=Math.max(2,cy-rr);y<=Math.min(work.height-3,cy+rr);y+=step){
        for(let x=Math.max(2,cx-rr);x<=Math.min(work.width-3,cx+rr);x+=step){
          const ox=x-cx,oy=y-cy,distance=Math.hypot(ox,oy);
          if(distance>rr)continue;
          const angleDelta=Math.abs(Math.atan2(Math.sin(Math.atan2(oy,ox)-seedAngle),Math.cos(Math.atan2(oy,ox)-seedAngle)));
          if(directionLimit!==null&&angleDelta>directionLimit)continue;
          for(const a1 of angleOffsets)for(const a2 of angleOffsets){
            const c1=Math.cos(a1),s1=Math.sin(a1),c2=Math.cos(a2),s2=Math.sin(a2);
            const d1=[sxDir*c1,sxDir*s1],d2=[-syDir*s2,syDir*c2];
            const n1=[-d1[1],d1[0]],n2=[-d2[1],d2[0]];
            let g1=0,g2=0,count=0;
            for(let t=Math.max(4*scale,4);t<=arm;t+=Math.max(3*scale,3)){
              g1+=edge(x+d1[0]*t,y+d1[1]*t,n1[0],n1[1]);
              g2+=edge(x+d2[0]*t,y+d2[1]*t,n2[0],n2[1]);
              count++;
            }
            if(!count)continue;
            g1/=count;g2/=count;
            const balance=Math.min(g1,g2)/Math.max(1,Math.max(g1,g2));
            const score=Math.min(g1,g2)*(.65+.35*balance)+(1-distance/rr)*4-angleDelta*.35;
            if(score>bestScore){bestScore=score;best={x,y,d1,d2,n1,n2,g1,g2};}
          }
        }
      }
      if(!best||Math.min(best.g1,best.g2)<10||Math.min(best.g1,best.g2)/Math.max(1,Math.max(best.g1,best.g2))<.20)return null;

      const collect=(d,n)=>{
        const samples=[];
        for(let t=Math.max(5*scale,5);t<=arm;t+=Math.max(3*scale,3)){
          let offset=0,strength=0;
          for(let off=-ridgeRadius;off<=ridgeRadius;off+=ridgeStep){
            const v=edge(best.x+d[0]*t+n[0]*off,best.y+d[1]*t+n[1]*off,n[0],n[1]);
            if(v>strength){strength=v;offset=off;}
          }
          if(strength>=8)samples.push({t,offset,weight:strength});
        }
        return samples;
      };
      const f1=fitLine(collect(best.d1,best.n1));
      const f2=fitLine(collect(best.d2,best.n2));
      if(!f1||!f2)return null;
      const p1=[best.x+best.n1[0]*f1.intercept,best.y+best.n1[1]*f1.intercept];
      const p2=[best.x+best.n2[0]*f2.intercept,best.y+best.n2[1]*f2.intercept];
      const v1=[best.d1[0]+best.n1[0]*f1.slope,best.d1[1]+best.n1[1]*f1.slope];
      const v2=[best.d2[0]+best.n2[0]*f2.slope,best.d2[1]+best.n2[1]*f2.slope];
      const apex=intersect(p1,v1,p2,v2);
      if(!apex||Math.hypot(apex[0]-cx,apex[1]-cy)>rr)return null;
      const unit=(v)=>{const n=Math.hypot(v[0],v[1])||1;return [v[0]/n,v[1]/n];};
      return {point:[apex[0]/scale,apex[1]/scale],arms:[unit(v1),unit(v2)]};
    };
    const preferred=searchPass(Math.PI/4);
    if(preferred)return {found:true,point:preferred.point,arms:preferred.arms,pass:"diagonal"};
    const fullCircle=searchPass(null);
    if(fullCircle)return {found:true,point:fullCircle.point,arms:fullCircle.arms,pass:"full-circle"};
    return {found:false,point:center.slice()};
  }
  function drawCornerPicker(){
    const image=cornerPicker.image;if(!image)return;
    const canvas=$("#corner-picker-canvas"),ctx=canvas.getContext("2d");
    const scale=cornerPickerFitScale()*cornerPicker.zoom;
    canvas.width=image.naturalWidth;canvas.height=image.naturalHeight;
    canvas.style.width=Math.round(canvas.width*scale)+"px";canvas.style.height=Math.round(canvas.height*scale)+"px";
    ctx.drawImage(image,0,0);
    // Keep the inspection ring legible at phone scale. Canvas drawing uses
    // source-image pixels, so compensate for CSS zoom when sizing the ring.
    const circleRadius=Math.max(28,Math.min(90,image.naturalWidth/9),42/scale);
    if(cornerPicker.clickCenter){
      ctx.save();
      ctx.beginPath();ctx.arc(cornerPicker.clickCenter[0],cornerPicker.clickCenter[1],circleRadius,0,Math.PI*2);
      ctx.lineWidth=Math.max(3/scale,image.naturalWidth/700);
      ctx.strokeStyle="#ff9800";ctx.setLineDash([12/scale,8/scale]);ctx.stroke();ctx.setLineDash([]);
      ctx.beginPath();ctx.arc(cornerPicker.clickCenter[0],cornerPicker.clickCenter[1],4/scale,0,Math.PI*2);
      ctx.fillStyle="#ff9800";ctx.fill();ctx.lineWidth=2/scale;ctx.strokeStyle="#fff";ctx.stroke();
      ctx.restore();
    }
    // The four connected segments are the actual grading boundary. The
    // selected side is emphasized so the user can adjust that exact segment.
    const outline=cornerPicker.points||[];
    const complete=outline.length===4&&outline.every(p=>p&&Number.isFinite(p[0])&&Number.isFinite(p[1]));
    if(complete){
      for(let i=0;i<4;i++){
        const a=outline[i],b=outline[(i+1)%4];
        ctx.beginPath();ctx.moveTo(a[0],a[1]);ctx.lineTo(b[0],b[1]);
        ctx.lineWidth=i===cornerPicker.selectedSide?Math.max(6,image.naturalWidth/300):Math.max(3,image.naturalWidth/420);
        ctx.lineCap="square";ctx.strokeStyle="#f59e0b";ctx.stroke();
      }
      // Hollow midpoint handles make each complete side independently selectable.
      for(let i=0;i<4;i++){
        const a=outline[i],b=outline[(i+1)%4],mx=(a[0]+b[0])/2,my=(a[1]+b[1])/2;
        ctx.beginPath();ctx.arc(mx,my,Math.max(18,34/scale),0,Math.PI*2);
        ctx.fillStyle=i===cornerPicker.selectedSide?"rgba(57,255,20,.20)":"rgba(255,255,255,.88)";
        ctx.fill();ctx.lineWidth=Math.max(2/scale,2.5);ctx.strokeStyle=i===cornerPicker.selectedSide?"#176b3b":"#39ff14";ctx.stroke();
        ctx.fillStyle="#174b2d";ctx.font="bold "+Math.max(14,22/scale)+"px sans-serif";ctx.textAlign="center";ctx.textBaseline="middle";ctx.fillText(String(i+1),mx,my);
      }
      // Animated neon-green marching dashes trace the complete card perimeter.
      ctx.save();
      ctx.beginPath();
      ctx.moveTo(outline[0][0],outline[0][1]);
      for(let i=1;i<4;i++)ctx.lineTo(outline[i][0],outline[i][1]);
      ctx.closePath();
      ctx.setLineDash([Math.max(7,14/scale),Math.max(5,10/scale)]);
      ctx.lineDashOffset=-(cornerPicker.dashPhase||0);
      ctx.lineWidth=Math.max(2/scale,2);
      ctx.lineJoin="round";ctx.strokeStyle="#39ff14";ctx.stroke();
      ctx.restore();
    }
    outline.forEach((p,i)=>{
      if(!p)return;
      const arms=(cornerPicker.arms||[])[i];
      if(Array.isArray(arms)&&arms.length===2){
        // The two one-source-pixel traces meet at the calculated apex.
        for(const arm of arms){
          ctx.beginPath();
          ctx.moveTo(p[0],p[1]);
          ctx.lineTo(p[0]+arm[0]*52,p[1]+arm[1]*52);
          ctx.lineWidth=1;
          ctx.lineCap="square";
          ctx.strokeStyle="#00e5a8";
          ctx.stroke();
        }
      }
      // Mark the detected apex with a hollow neon-green circle.
      ctx.beginPath();ctx.arc(p[0],p[1],Math.max(7,image.naturalWidth/500),0,Math.PI*2);
      ctx.fillStyle="rgba(0,0,0,0)";ctx.lineWidth=Math.max(2/scale,1.5);ctx.strokeStyle="#39ff14";ctx.stroke();
    });
    const hasFourCorners=Array.isArray(cornerPicker.points)&&cornerPicker.points.length===4&&cornerPicker.points.every(p=>p&&Number.isFinite(p[0])&&Number.isFinite(p[1]));
    $("#corner-picker-apply").disabled=!hasFourCorners || !cornerPicker.clickCenter || !cornerPickerIsConvex(cornerPicker.points);
    $("#corner-picker-spread-out").disabled=!hasFourCorners;
    $("#corner-picker-side-in").disabled=!hasFourCorners||cornerPicker.selectedSide<0;
    $("#corner-picker-side-out").disabled=!hasFourCorners||cornerPicker.selectedSide<0;
    const sideLabel=$("#corner-picker-side-label");
    if(sideLabel)sideLabel.textContent=hasFourCorners&&cornerPicker.selectedSide>=0?(["Top","Right","Bottom","Left"][cornerPicker.selectedSide]+" side selected · IN / OUT moves one pixel"):"Select a numbered side midpoint after all four corners are found";
    $("#corner-picker-spread-in").disabled=!hasFourCorners;
    $("#corner-picker-zoom-out").disabled=cornerPicker.zoom<=1.001;
    $("#corner-picker-zoom-in").disabled=cornerPicker.zoom>=9.999;
    $("#corner-picker-zoom-label").textContent=cornerPicker.zoom.toFixed(2).replace(/0+$/,"").replace(/\.$/,"")+"×";
  }
  async function applyCornerPicker(){
    const side=cornerPicker.side, points=cornerPicker.points;
    if(!side||side!==state.side||!Array.isArray(points)||points.length!==4||!points.every(p=>p&&Number.isFinite(p[0])&&Number.isFinite(p[1])))return;
    if(!cornerPickerIsConvex(points))return;
    const quad=points.map(p=>[Math.round(p[0]),Math.round(p[1])]);
    closeCornerPicker();state.outline=false;state.outlineGrasped=false;state.draftQuad=null;state.grades=null;
    if(await analyze(side,quad,true,null,true,0,true,false))toast("Corner positions updated · grading recalculated");
  }
  function syncOutlineDpad() {
    const pad=$("#outline-dpad");
    if(!pad)return;
    const edge=state.outline ? state.selectedOutlineEdge : null;
    pad.hidden=edge==null;
    if(edge==null)return;
    const verticalSide=edge===1||edge===3;
    pad.querySelector('[data-dpad="up"]').disabled=verticalSide;
    pad.querySelector('[data-dpad="down"]').disabled=verticalSide;
    pad.querySelector('[data-dpad="left"]').disabled=!verticalSide;
    pad.querySelector('[data-dpad="right"]').disabled=!verticalSide;
  }

  function bindJumpsAndDrop() {
    const pad=$("#outline-dpad");
    if(pad)pad.querySelectorAll("[data-dpad]").forEach(btn=>{
      btn.addEventListener("click",()=>{
        if(!state.outline||state.selectedOutlineEdge==null)return;
        const edge=state.selectedOutlineEdge,dir=btn.dataset.dpad;
        const verticalSide=edge===1||edge===3;
        if((verticalSide&&!(dir==="left"||dir==="right"))||(!verticalSide&&!(dir==="up"||dir==="down")))return;
        const step=2;
        nudgeSelected(dir==="left"?-step:dir==="right"?step:0,dir==="up"?-step:dir==="down"?step:0);
      });
    });
    document.querySelectorAll("#btn-jump-tl, #btn-jump-tr, #btn-jump-bl, #btn-jump-br").forEach((btn) => {
      btn.addEventListener("click", () => jumpToCorner(btn.id.replace("btn-jump-", "")));
    });
    document.querySelectorAll("[data-stage-edge]").forEach((btn) => {
      btn.addEventListener("click", () => jumpToEdge(btn.dataset.stageEdge));
    });
    let dragDepth = 0;
    stageWrap.addEventListener("dragenter", (ev) => {
      ev.preventDefault();
      dragDepth++;
      stageWrap.classList.add("dragover");
      $("#drop-side-label").textContent = state.side;
      $("#drop-banner").hidden = false;
    });
    stageWrap.addEventListener("dragover", (ev) => { ev.preventDefault(); });
    stageWrap.addEventListener("dragleave", (ev) => {
      ev.preventDefault();
      dragDepth = Math.max(0, dragDepth - 1);
      if (dragDepth === 0) {
        stageWrap.classList.remove("dragover");
        $("#drop-banner").hidden = true;
      }
    });
    stageWrap.addEventListener("drop", (ev) => {
      ev.preventDefault();
      dragDepth = 0;
      stageWrap.classList.remove("dragover");
      $("#drop-banner").hidden = true;
      const file = ev.dataTransfer.files && ev.dataTransfer.files[0];
      if (file) loadFile(file);
    });
  }

  // True while this page holds work a reload would throw away: a photo taken,
  // an analysis or upload in flight, the camera open, or the phone camera app
  // just back with its photo on the way. A saved grading is safe in My list,
  // so it does not hold the update back. startup.js asks this before it
  // reloads the page for a new build, so the camera return never wipes a photo.
  window.cgPageHasWork = function () {
    if (state.busy > 0 || quotaClock.cameraActive || quotaClock.nativeStop) return true;
    if (quotaClock.nativeReturnAt && Date.now() - quotaClock.nativeReturnAt < NATIVE_CAMERA_RETURN_MS) return true;
    if (state.savedGrades && state.savedGrades === state.grades) return false;
    for (const side of ["front", "back"]) {
      const photo = state.photos[side];
      if (photo && !photo.sample) return true;
    }
    return false;
  };

  bind();
  alignHeaderTabOrder();
  window.addEventListener("resize", alignHeaderTabOrder);
  fillYearOptions();
  fillMakerOptions();
  document.addEventListener("click", (ev) => {
    const btn = ev.target && ev.target.closest
      ? ev.target.closest("button, .btn, [role='button']") : null;
    if (btn && !btn.disabled) haptic(8);
  }, true);
  updateTabs();
  syncEmpty();
  syncChrome();
  quotaClock.lastTickAt = performance.now();
  syncQuota(window.QUOTA);
  setInterval(quotaTick, QUOTA_TICK_MS);
  scheduleMidnightRefresh();
  window.addEventListener("pagehide", () => flushUsage(true, true));
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "hidden") {
      flushUsage(true, true);
    } else if (window.QUOTA && Date.now() - quotaClock.lastSync > 60000) {
      refreshQuota();
    }
  });
  draw();
  renderPanel();
  const query = new URLSearchParams(window.location.search);
  const savedCard = query.get("card");
  const savedOwner = query.get("owner") || "";
  if (savedCard) loadSavedCard(savedCard, savedOwner);
  else if (window.SAMPLE_CARD) loadSampleCard();
})();
