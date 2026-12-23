/* Camera for the driver license check on /verify.
 *
 * One button readies the phone for each photo. "Take picture of front" opens
 * the camera and holds it ready for the front of the license; the camera takes
 * the photo by itself when the license fills most of the guide frame, its
 * corners sit inside the frame, the printed text is readable in the small grey
 * camera buffer (dark text rows, sharp for the light in the room), it is not
 * overexposed, and it holds still for a moment. The server reads the printed
 * name and address, fills the boxes, and drops the photo when the text is not
 * clear. The member can also press "Take photo now" at any time to take the
 * photo by hand; the server OCR is then the text check. Then "Take picture of
 * back" readies the camera for the turned license. The two pictures go into
 * the form's file inputs.
 *
 * stage: "front"  waiting for the member to press Take picture of front
 *        "reading" front photo taken, the server reads the license text
 *        "back"  front text boxes are filled, ready for Take picture of back
 *        "done"  both photos are taken
 */
(function () {
  "use strict";

  var root = document.getElementById("id-cam");
  if (!root) return;
  var video = document.getElementById("id-cam-video");
  var guide = document.getElementById("id-cam-guide");
  var statusEl = document.getElementById("id-cam-status");
  var actionBtn = document.getElementById("id-cam-action");
  var stopBtn = document.getElementById("id-cam-stop");
  var shootBtn = document.getElementById("id-cam-shoot");
  var canvas = document.getElementById("id-cam-canvas");
  var frontInput = document.getElementById("v-front");
  var backInput = document.getElementById("v-back");
  var frontFig = document.getElementById("id-cam-front-fig");
  var frontPreview = document.getElementById("id-cam-front-preview");
  var backFig = document.getElementById("id-cam-back-fig");
  var backPreview = document.getElementById("id-cam-back-preview");
  var scanUrl = root.getAttribute("data-scan-url") || "/verify/scan";

  var FIELD_IDS = {
    first_name: "v-first",
    last_name: "v-last",
    address: "v-address",
    city: "v-city",
    state: "v-state",
    zip: "v-zip",
    license_state: "v-license-state"
  };

  /* Small grey copy of the camera picture for the clarity checks.
   * It has the 16:10 shape of the camera stage on the page. */
  var SW = 320;
  var SH = 200;
  var stream = null;
  var timer = null;
  var stage = "front";
  var waiting = false;      // camera is open and ready; take the photo when clear
  var busy = false;
  var heldSince = 0;
  var prevGrey = null;
  var frontGrey = null;     // small grey picture of the front photo
  var armed = true;         // the back waits for the picture to change
  var scanSeq = 0;          // the front photo number; older scan answers are dropped
  var motionAvg = 0;        // smoothed frame-to-frame change (hand shake)
  var lastGoodAt = 0;       // last clear frame time, for a short grace period
  var HOLD_SECONDS = 0.8;   // clear and still this long, then the photo is taken
  var MOTION_LIMIT = 30;    // smoothed motion a shaky hand can still make
  var FILL_W = 0.55;        // the card must span this much of the guide frame width
  var FILL_H = 0.45;        // and this much of the guide frame height
  var SHARP_MIN = 0.12;     // sharpness for the light in the room
  var INK_MIN = 0.01;       // share of dark printed marks on the card
  var TEXT_ROWS_MIN = 2;    // printed text rows the small camera buffer must show
  var GRACE_MS = 650;       // a short jitter or dark frame does not reset the hold
  var small = document.createElement("canvas");
  small.width = SW;
  small.height = SH;
  var sctx = small.getContext("2d", { willReadFrequently: true });

  function say(text) {
    if (statusEl) statusEl.textContent = text;
  }

  function setProgress(value) {
    if (guide) guide.style.setProperty("--p", String(value));
  }

  function ready(on) {
    if (guide) guide.classList.toggle("hot", !!on);
  }

  function actionLabel() {
    if (stage === "done") return "Retake photos";
    if (stage === "back") return "Take picture of back";
    return "Take picture of front";
  }

  function syncButtons() {
    var cameraBusy = !!stream && (waiting || busy || stage === "reading");
    if (stopBtn) stopBtn.hidden = !stream;
    if (shootBtn) shootBtn.hidden = !(stream && waiting && (stage === "front" || stage === "back"));
    if (actionBtn) {
      actionBtn.hidden = cameraBusy;
      actionBtn.textContent = actionLabel();
    }
  }

  function cameraSupported() {
    return !!(navigator.mediaDevices && navigator.mediaDevices.getUserMedia &&
      window.isSecureContext !== false);
  }

  function holdMessage() {
    if (stage === "back") {
      return "Turn the license over and fill the guide frame with the back of the license. " +
        "The photo is taken by itself when it is clear and still, or press Take photo now.";
    }
    return "Fill the guide frame with the front of the license. " +
      "The photo is taken by itself when it is clear and still, or press Take photo now.";
  }

  function stopCamera(message) {
    if (timer) {
      window.clearInterval(timer);
      timer = null;
    }
    if (stream) {
      stream.getTracks().forEach(function (track) { track.stop(); });
      stream = null;
    }
    video.srcObject = null;
    waiting = false;
    busy = false;
    motionAvg = 0;
    lastGoodAt = 0;
    syncButtons();
    ready(false);
    setProgress(0);
    if (message) say(message);
  }

  function clearShot(fig, img, input) {
    if (fig) fig.hidden = true;
    if (img) {
      if (img.src) URL.revokeObjectURL(img.src);
      img.removeAttribute("src");
    }
    if (input) {
      try { input.value = ""; } catch (e) { /* nothing to clear */ }
    }
  }

  function showShot(fig, img, blob) {
    if (!fig || !img) return;
    if (img.src) URL.revokeObjectURL(img.src);
    img.src = URL.createObjectURL(blob);
    fig.hidden = false;
  }

  function putFile(input, blob, name) {
    if (!input) return;
    try {
      var file = new File([blob], name, { type: "image/jpeg" });
      var transfer = new DataTransfer();
      transfer.items.add(file);
      input.files = transfer.files;
      input.required = true;
    } catch (e) {
      /* Older browser: the picture file boxes stay as the fallback. */
    }
  }

  function fillFields(fields) {
    var count = 0;
    Object.keys(FIELD_IDS).forEach(function (name) {
      var value = fields && fields[name] ? String(fields[name]).trim() : "";
      if (!value) return;
      var input = document.getElementById(FIELD_IDS[name]);
      if (!input) return;
      var limit = input.maxLength > 0 ? input.maxLength : 120;
      input.value = value.slice(0, limit);
      input.classList.add("id-cam-filled");
      count += 1;
    });
    return count;
  }

  function finishReading(seq, filled, error) {
    if (seq !== scanSeq || stage !== "reading") return;
    stage = "back";
    syncButtons();
    var tail = "Now press Take picture of back, then turn the license over and show the back inside the frame.";
    if (filled) {
      say("Front taken. " + filled + " boxes are filled from the license; check them below. " + tail);
    } else if (error) {
      say("Front taken. " + error + " Type the name and address below. " + tail);
    } else {
      say("Front taken. Type the name and address below. " + tail);
    }
  }

  function unclearFront(seq, message) {
    if (seq !== scanSeq || stage !== "reading") return;
    /* The photo was not clear enough to read: drop it and ready the front again. */
    clearShot(frontFig, frontPreview, frontInput);
    frontGrey = null;
    stage = "front";
    syncButtons();
    say((message || "The front photo is not clear.") +
        " Hold the license flat inside the frame in good light, then press Take picture of front again.");
  }

  function readFront(blob, seq) {
    if (!window.fetch || !window.FormData) {
      finishReading(seq, 0, "");
      return;
    }
    var body = new FormData();
    body.append("license_front", blob, "license-front.jpg");
    say("Front taken. Reading the license text...");
    fetch(scanUrl, { method: "POST", body: body, credentials: "same-origin" })
      .then(function (res) { return res.json(); })
      .then(function (data) {
        if (seq !== scanSeq || stage !== "reading") return;
        if (data && data.ok && data.clear === false) {
          unclearFront(seq, data.error);
          return;
        }
        var filled = data && data.ok ? fillFields(data.fields || {}) : 0;
        var error = data && data.error ? data.error : "";
        finishReading(seq, filled, error);
      })
      .catch(function () {
        if (seq !== scanSeq || stage !== "reading") return;
        finishReading(seq, 0, "The text reader did not answer.");
      });
  }

  function snapshotGrey() {
    try {
      if (!drawSmall()) return null;
      var data = sctx.getImageData(0, 0, SW, SH).data;
      var grey = new Uint8Array(SW * SH);
      for (var i = 0; i < SW * SH; i++) {
        var p = i * 4;
        grey[i] = (data[p] * 299 + data[p + 1] * 587 + data[p + 2] * 114) / 1000;
      }
      return grey;
    } catch (e) {
      return null;
    }
  }

  function guideSourceRect() {
    /* The guide frame in video pixels, for a video shown with object-fit: cover. */
    var vw = video.videoWidth;
    var vh = video.videoHeight;
    var stageEl = video.parentElement;
    if (!vw || !vh || !stageEl || !guide) return null;
    var sr = stageEl.getBoundingClientRect();
    var gr = guide.getBoundingClientRect();
    if (!sr.width || !sr.height || !gr.width || !gr.height) return null;
    var scale = Math.max(sr.width / vw, sr.height / vh);
    var offX = (sr.width - vw * scale) / 2;
    var offY = (sr.height - vh * scale) / 2;
    var x = (gr.left - sr.left - offX) / scale;
    var y = (gr.top - sr.top - offY) / scale;
    var w = gr.width / scale;
    var h = gr.height / scale;
    var margin = 0.03;
    x -= w * margin;
    y -= h * margin;
    w *= 1 + margin * 2;
    h *= 1 + margin * 2;
    x = Math.max(0, x);
    y = Math.max(0, y);
    w = Math.min(w, vw - x);
    h = Math.min(h, vh - y);
    if (w < 32 || h < 20) return null;
    return { x: x, y: y, w: w, h: h };
  }

  function take() {
    if (busy || !stream || !video.videoWidth) return;
    if (stage !== "front" && stage !== "back") return;
    busy = true;
    waiting = false;
    ready(false);
    setProgress(0);
    heldSince = 0;
    motionAvg = 0;
    lastGoodAt = 0;
    syncButtons();
    var w = video.videoWidth;
    var h = video.videoHeight;
    var rect = guideSourceRect();
    var outW = rect ? rect.w : w;
    var outH = rect ? rect.h : h;
    var scale = Math.min(1, 1600 / Math.max(outW, outH));
    canvas.width = Math.max(1, Math.round(outW * scale));
    canvas.height = Math.max(1, Math.round(outH * scale));
    var ctx = canvas.getContext("2d");
    if (rect) {
      ctx.drawImage(video, rect.x, rect.y, rect.w, rect.h, 0, 0, canvas.width, canvas.height);
    } else {
      ctx.drawImage(video, 0, 0, canvas.width, canvas.height);
    }
    var shotStage = stage;
    canvas.toBlob(function (blob) {
      if (!blob) {
        busy = false;
        syncButtons();
        say("The photo did not save. Press " + actionLabel() + " and try again.");
        return;
      }
      if (shotStage === "front") {
        putFile(frontInput, blob, "license-front.jpg");
        showShot(frontFig, frontPreview, blob);
        frontGrey = snapshotGrey();
        stage = "reading";
        busy = false;
        syncButtons();
        scanSeq += 1;
        readFront(blob, scanSeq);
      } else {
        putFile(backInput, blob, "license-back.jpg");
        showShot(backFig, backPreview, blob);
        stage = "done";
        busy = false;
        syncButtons();
        stopCamera("Both license pictures are taken. Check the name and address, then press Send for review.");
      }
    }, "image/jpeg", 0.92);
  }

  /* The visible part of the camera picture: the same crop the member sees in
   * the stage (object-fit: cover). A phone camera picture is often taller
   * than the stage, so the hidden top and bottom are left out here too. */
  function visibleSource() {
    var vw = video.videoWidth;
    var vh = video.videoHeight;
    var stageEl = video.parentElement;
    if (!vw || !vh || !stageEl) return null;
    var sr = stageEl.getBoundingClientRect();
    if (!sr.width || !sr.height) return null;
    var scale = Math.max(sr.width / vw, sr.height / vh);
    var visW = sr.width / scale;
    var visH = sr.height / scale;
    if (visW < 8 || visH < 8) return null;
    return { x: (vw - visW) / 2, y: (vh - visH) / 2, w: visW, h: visH };
  }

  function drawSmall() {
    var src = visibleSource();
    if (!src) return false;
    try {
      sctx.drawImage(video, src.x, src.y, src.w, src.h, 0, 0, SW, SH);
      return true;
    } catch (e) {
      return false;
    }
  }

  /* The guide frame (the dashed box on the page) in small-buffer pixels,
   * with a small 5% margin for the card edges. */
  function guideRegion() {
    var fallback = { x0: Math.round(SW * 0.05), x1: Math.round(SW * 0.95),
      y0: Math.round(SH * 0.05), y1: Math.round(SH * 0.95) };
    var stageEl = video.parentElement;
    if (!stageEl || !guide) return fallback;
    var sr = stageEl.getBoundingClientRect();
    var gr = guide.getBoundingClientRect();
    if (!sr.width || !sr.height || !gr.width || !gr.height) return fallback;
    var mx = gr.width * 0.05;
    var my = gr.height * 0.05;
    var x0 = Math.max(1, Math.floor((gr.left - sr.left - mx) / sr.width * SW));
    var x1 = Math.min(SW - 1, Math.ceil((gr.right - sr.left + mx) / sr.width * SW));
    var y0 = Math.max(1, Math.floor((gr.top - sr.top - my) / sr.height * SH));
    var y1 = Math.min(SH - 1, Math.ceil((gr.bottom - sr.top + my) / sr.height * SH));
    if (x1 - x0 < 40 || y1 - y0 < 24) return fallback;
    return { x0: x0, x1: x1, y0: y0, y1: y1 };
  }

  function tick() {
    if (!stream || busy || !waiting) return;
    if (video.readyState < 2 || !video.videoWidth) return;
    if (!drawSmall()) return;
    var data;
    try {
      data = sctx.getImageData(0, 0, SW, SH).data;
    } catch (e) {
      return;
    }
    var grey = new Uint8Array(SW * SH);
    for (var i = 0; i < SW * SH; i++) {
      var p = i * 4;
      grey[i] = (data[p] * 299 + data[p + 1] * 587 + data[p + 2] * 114) / 1000;
    }

    /* Look inside the guide frame the member sees: a card brighter than the
     * desk with sharp printed detail. The checks follow the light, so a dim
     * room still works, and hand shake is smoothed so small jitter does not
     * stop the photo. */
    var region = guideRegion();
    var x0 = region.x0;
    var x1 = region.x1;
    var y0 = region.y0;
    var y1 = region.y1;
    var total = 0;
    var totalSq = 0;
    var cells = 0;
    var hist = new Uint32Array(256);
    for (var y = y0; y < y1; y++) {
      for (var x = x0; x < x1; x++) {
        var g = grey[y * SW + x];
        total += g;
        totalSq += g * g;
        cells += 1;
        hist[Math.round(g)]++;
      }
    }
    var mean = total / cells;
    var variance = totalSq / cells - mean * mean;
    var contrast = variance > 0 ? Math.sqrt(variance) : 0;

    /* Otsu split inside the guide frame separates the card from the desk. */
    var sumAll = 0;
    for (var t = 0; t < 256; t++) sumAll += t * hist[t];
    var wB = 0;
    var sumB = 0;
    var split = 128;
    var bestVar = -1;
    for (var t2 = 0; t2 < 256; t2++) {
      wB += hist[t2];
      if (!wB) continue;
      var wF = cells - wB;
      if (!wF) break;
      sumB += t2 * hist[t2];
      var mB = sumB / wB;
      var mF = (sumAll - sumB) / wF;
      var v = wB * wF * (mB - mF) * (mB - mF);
      if (v > bestVar) { bestVar = v; split = t2; }
    }

    var regW = x1 - x0;
    var regH = y1 - y0;
    var rowBright = new Uint16Array(regH);
    var colBright = new Uint16Array(regW);
    var bright = 0;
    var brightSum = 0;
    var darkSum = 0;
    var darkCount = 0;
    for (var yb = y0; yb < y1; yb++) {
      for (var xb = x0; xb < x1; xb++) {
        var gb = grey[yb * SW + xb];
        if (gb > split) {
          bright += 1;
          brightSum += gb;
          rowBright[yb - y0] += 1;
          colBright[xb - x0] += 1;
        } else {
          darkSum += gb;
          darkCount += 1;
        }
      }
    }
    var brightShare = bright / cells;
    var cardMean = bright ? brightSum / bright : 0;
    var deskMean = darkCount ? darkSum / darkCount : 0;

    /* The card fills the guide frame: card rows and columns are the lines
     * where most of the line is bright card, and all four corners must be
     * inside the frame, not cut by its edge. */
    var cardTop = -1;
    var cardBottom = -1;
    var cardLeft = -1;
    var cardRight = -1;
    var rowNeed = Math.max(1, Math.round(regW * 0.30));
    var colNeed = Math.max(1, Math.round(regH * 0.30));
    for (var r = 0; r < regH; r++) {
      if (rowBright[r] >= rowNeed) {
        if (cardTop < 0) cardTop = y0 + r;
        cardBottom = y0 + r;
      }
    }
    for (var q = 0; q < regW; q++) {
      if (colBright[q] >= colNeed) {
        if (cardLeft < 0) cardLeft = x0 + q;
        cardRight = x0 + q;
      }
    }
    var fillW = cardLeft >= 0 && cardRight > cardLeft ? (cardRight - cardLeft + 1) / regW : 0;
    var fillH = cardTop >= 0 && cardBottom > cardTop ? (cardBottom - cardTop + 1) / regH : 0;
    var cardInside = cardLeft >= x0 + 2 && cardTop >= y0 + 2 &&
      cardRight <= x1 - 3 && cardBottom <= y1 - 3;
    var fillsFrame = cardInside && fillW >= FILL_W && fillH >= FILL_H;

    var edges = 0;
    var lap = 0;
    var diff = 0;
    var diffCount = 0;
    var ink = 0;
    var cardPixels = 0;
    var textRows = 0;
    var edgeLimit = Math.max(10, 0.8 * contrast);
    var inkLimit = cardMean - 0.45 * Math.max(1, cardMean - deskMean);
    var minRowInk = Math.max(2, Math.round(regW * 0.015));
    for (var y2 = y0; y2 < y1; y2++) {
      var rowInk = 0;
      var inRows = cardTop >= 0 && y2 >= cardTop && y2 <= cardBottom;
      for (var x2 = x0; x2 < x1; x2++) {
        var c = y2 * SW + x2;
        var g2 = grey[c];
        var dx = Math.abs(grey[c + 1] - grey[c - 1]);
        var dy = Math.abs(grey[c + SW] - grey[c - SW]);
        if (dx + dy > edgeLimit) edges += 1;
        lap += Math.abs(4 * g2 - grey[c - SW] - grey[c + SW] - grey[c - 1] - grey[c + 1]);
        if (prevGrey) {
          diff += Math.abs(g2 - prevGrey[c]);
          diffCount += 1;
        }
        if (inRows && x2 >= cardLeft && x2 <= cardRight) {
          cardPixels += 1;
          if (g2 < inkLimit) { ink += 1; rowInk += 1; }
        }
      }
      if (inRows && rowInk >= minRowInk) textRows += 1;
    }
    var edgeRate = edges / cells;
    var focus = lap / cells;
    var sharp = focus / (contrast + 1);
    var inkShare = cardPixels ? ink / cardPixels : 0;
    var motion = diffCount ? diff / diffCount : 0;
    motionAvg = motionAvg ? motionAvg * 0.55 + motion * 0.45 : motion;
    prevGrey = grey;

    if (stage === "back" && !armed) {
      /* The license must be turned over: wait until the picture changes.
       * The limit follows the light, so a dim room still sees the turn. */
      if (frontGrey) {
        var change = 0;
        var changed = 0;
        for (var k = 0; k < grey.length; k += 4) {
          change += Math.abs(grey[k] - frontGrey[k]);
          changed += 1;
        }
        if (changed && change / changed > Math.max(6, contrast * 0.12)) {
          armed = true;
          say("Back in view. Hold still.");
        }
      }
      if (!armed) return;
    }

    /* Readable in the small camera buffer: dark printed marks in several
     * text rows on the card, sharp for the light in the room. A blank card,
     * a blurry card or a card too far away does not pass. */
    var readable = inkShare >= INK_MIN && inkShare <= 0.55 &&
      textRows >= TEXT_ROWS_MIN && sharp >= SHARP_MIN && edgeRate >= 0.06;
    /* Clear means: the card fills the guide frame, it is brighter than the
     * desk, its printed text is readable, and the picture holds still. The
     * limits are soft: the member can always press Take photo now, and the
     * server reads the front text as the real check. */
    var good = mean >= 12 && mean <= 245 &&
      contrast >= 10 &&
      brightShare >= 0.30 && brightShare <= 0.92 &&
      fillsFrame &&
      cardMean >= 24 && (cardMean - deskMean) >= 10 &&
      readable &&
      motionAvg < MOTION_LIMIT;
    var problem = "";
    if (!fillsFrame) {
      problem = "Fill the guide frame with the license, or press Take photo now.";
    } else if (mean < 12 || contrast < 10 || cardMean < 24 || (cardMean - deskMean) < 10) {
      problem = "Show the license in better light, or press Take photo now.";
    } else if (sharp < SHARP_MIN || edgeRate < 0.06) {
      problem = "Hold the license flat until the text is sharp, or press Take photo now.";
    } else if (!readable) {
      problem = "Hold the license so the printed text is clear, or press Take photo now.";
    } else if (motionAvg >= MOTION_LIMIT) {
      problem = "Steady the card: hold it still.";
    }
    var now = Date.now();
    if (good) {
      if (!heldSince) heldSince = now;
      lastGoodAt = now;
      var held = (now - heldSince) / 1000;
      ready(true);
      say("Clear. Hold still: the photo is taken by itself.");
      setProgress(Math.min(1, held / HOLD_SECONDS));
      if (held >= HOLD_SECONDS) {
        heldSince = 0;
        lastGoodAt = 0;
        take();
      }
    } else if (heldSince && now - lastGoodAt <= GRACE_MS) {
      /* A short jitter or one dark frame does not throw the hold away. */
      var kept = (lastGoodAt - heldSince) / 1000;
      setProgress(Math.min(1, kept / HOLD_SECONDS));
    } else {
      heldSince = 0;
      lastGoodAt = 0;
      ready(false);
      setProgress(0);
      if (problem && statusEl && statusEl.textContent !== problem) say(problem);
    }
  }

  function beginWaiting() {
    if (!stream || busy || stage === "reading" || stage === "done") return;
    waiting = true;
    heldSince = 0;
    motionAvg = 0;
    lastGoodAt = 0;
    prevGrey = null;
    armed = stage === "back" ? !frontGrey : true;
    ready(false);
    setProgress(0);
    syncButtons();
    say(holdMessage());
  }

  function openCamera() {
    if (!cameraSupported()) {
      syncButtons();
      say("This browser cannot open the camera here. Open this page on a phone or a computer with a camera.");
      return;
    }
    say("Opening the camera...");
    navigator.mediaDevices.getUserMedia({
      audio: false,
      video: {
        facingMode: { ideal: "environment" },
        width: { ideal: 1920 },
        height: { ideal: 1080 }
      }
    }).then(function (media) {
      stream = media;
      video.srcObject = media;
      var playing = video.play();
      if (playing && playing.catch) playing.catch(function () {});
      waiting = true;
      heldSince = 0;
      motionAvg = 0;
      lastGoodAt = 0;
      prevGrey = null;
      armed = stage === "back" ? !frontGrey : true;
      ready(false);
      setProgress(0);
      syncButtons();
      say(holdMessage());
      timer = window.setInterval(tick, 140);
    }).catch(function (err) {
      waiting = false;
      syncButtons();
      var name = err && err.name ? err.name : "";
      if (name === "NotAllowedError" || name === "SecurityError") {
        say("The camera is blocked. Allow the camera in the browser, then press " + actionLabel() + " again.");
      } else if (name === "NotFoundError" || name === "OverconstrainedError") {
        say("No camera was found. Open this page on a phone or a computer with a camera.");
      } else {
        say("The camera did not open. Press " + actionLabel() + " again.");
      }
    });
  }

  function onAction() {
    if (busy || waiting || stage === "reading") return;
    if (stage === "done") {
      stage = "front";
      frontGrey = null;
      scanSeq += 1;
      clearShot(frontFig, frontPreview, frontInput);
      clearShot(backFig, backPreview, backInput);
    }
    if (stream) {
      beginWaiting();
    } else {
      openCamera();
    }
  }

  function onShoot() {
    /* The member can always take the photo by hand. The server reads the
     * front text and asks for a new photo when it is not readable. */
    if (!stream || busy || !waiting) return;
    if (stage !== "front" && stage !== "back") return;
    take();
  }

  function onStop() {
    stopCamera("Camera stopped. Press " + actionLabel() + " to open it again.");
  }

  if (actionBtn) actionBtn.addEventListener("click", onAction);
  if (shootBtn) shootBtn.addEventListener("click", onShoot);
  if (stopBtn) stopBtn.addEventListener("click", onStop);
  window.addEventListener("pagehide", function () {
    if (stream) stopCamera();
  });
})();
