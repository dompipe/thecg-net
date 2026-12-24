/* Camera for the driver license check on /verify.
 *
 * One button readies the phone for each photo. "Take picture of front" opens
 * the camera and holds it ready for the front of the license; the camera takes
 * the photo by itself only when the license is clear: a light card in the
 * guide frame with all four borders found, sharp printed detail, not
 * overexposed, and still for about 2.4 seconds so the member can line up.
 * The photo is cut around the detected license border. The server reads the
 * printed name and address and fills the boxes.
 * The photo is dropped and taken again if the text is not clear. Then "Take
 * picture of back" readies the camera for the turned license and takes it when
 * the back is clear. The two pictures go into the form's file inputs.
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
  var quadCanvas = document.getElementById("id-cam-quad");
  var statusEl = document.getElementById("id-cam-status");
  var actionBtn = document.getElementById("id-cam-action");
  var stopBtn = document.getElementById("id-cam-stop");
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

  /* Small grey copy of the camera frame for the clarity checks. */
  var SW = 320;
  var SH = 180;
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
  var cardBox = null;       // detected license border in small-buffer pixels
  var HOLD_SECONDS = 2.4;   // clear and still this long, so the member can line up
  var SHARP_MIN = 0.18;     // sharper than this for the light in the room, less blur
  var AREA_MIN = 0.10;      // the license must cover at least this share of the picture
  var ASPECT_MIN = 0.40;    // short side / long side of the license card (about 0.63)
  var ASPECT_MAX = 0.88;
  var SKEW_MAX = 0.35;      // opposite sides may differ by this share at most
  var EDGE_MARGIN = 2;      // small pixels between a license corner and the picture edge
  var MOTION_LIMIT = 22;    // smoothed motion a shaky hand can still make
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

  /* Map one small-buffer point to a pixel of the overlay canvas. The video is
   * drawn with object-fit: cover, so the overlay is cropped the same way. */
  function quadToOverlay(quad) {
    var el = quadCanvas;
    var vw = video.videoWidth;
    var vh = video.videoHeight;
    if (!el || !vw || !vh) return null;
    var rect = el.getBoundingClientRect();
    if (!rect.width || !rect.height) return null;
    var scale = Math.max(rect.width / vw, rect.height / vh);
    var offX = (rect.width - vw * scale) / 2;
    var offY = (rect.height - vh * scale) / 2;
    return quad.map(function (pt) {
      return [offX + (pt[0] / SW) * vw * scale, offY + (pt[1] / SH) * vh * scale];
    });
  }

  /* Draw the license border found in the picture: a square corner dot on each
   * license corner, and the outline between them. */
  function drawQuad(quad, good) {
    var el = quadCanvas;
    if (!el) return;
    var rect = el.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    var dpr = Math.min(window.devicePixelRatio || 1, 2);
    var w = Math.max(1, Math.round(rect.width * dpr));
    var h = Math.max(1, Math.round(rect.height * dpr));
    if (el.width !== w || el.height !== h) {
      el.width = w;
      el.height = h;
    }
    var g = el.getContext("2d");
    if (!g) return;
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    g.clearRect(0, 0, rect.width, rect.height);
    if (!quad) return;
    var pts = quadToOverlay(quad);
    if (!pts) return;
    g.beginPath();
    pts.forEach(function (pt, i) { if (i === 0) g.moveTo(pt[0], pt[1]); else g.lineTo(pt[0], pt[1]); });
    g.closePath();
    g.lineWidth = good ? 3 : 2;
    g.strokeStyle = good ? "#34d399" : "#5cc8ff";
    g.stroke();
    if (good) {
      g.fillStyle = "rgba(52, 211, 153, 0.10)";
      g.fill();
    }
    /* A small square on each license corner. */
    var half = good ? 5 : 4;
    g.fillStyle = good ? "#34d399" : "#5cc8ff";
    pts.forEach(function (pt) {
      g.fillRect(pt[0] - half, pt[1] - half, half * 2, half * 2);
    });
  }

  function actionLabel() {
    if (stage === "done") return "Retake photos";
    if (stage === "back") return "Take picture of back";
    return "Take picture of front";
  }

  function syncButtons() {
    var cameraBusy = !!stream && (waiting || busy || stage === "reading");
    if (stopBtn) stopBtn.hidden = !stream;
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
      return "Turn the license over and show all four edges of the back inside the frame. " +
        "The photo is taken by itself after about 2 seconds of a clear, sharp, still picture.";
    }
    return "Hold the front of the license inside the frame with all four edges in view. " +
      "The photo is taken by itself after about 2 seconds of a clear, sharp, still picture.";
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
    drawQuad(null, false);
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
      sctx.drawImage(video, 0, 0, SW, SH);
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

  function cardSourceRect() {
    /* The detected license border in video pixels, with a small margin. */
    if (!cardBox) return null;
    var vw = video.videoWidth;
    var vh = video.videoHeight;
    if (!vw || !vh) return null;
    var sx = vw / SW;
    var sy = vh / SH;
    var bw = (cardBox.x1 - cardBox.x0 + 1) * sx;
    var bh = (cardBox.y1 - cardBox.y0 + 1) * sy;
    if (bw < 48 || bh < 28) return null;
    var margin = 0.06;
    var x = Math.max(0, cardBox.x0 * sx - bw * margin);
    var y = Math.max(0, cardBox.y0 * sy - bh * margin);
    var w = Math.min(vw - x, bw * (1 + margin * 2));
    var h = Math.min(vh - y, bh * (1 + margin * 2));
    if (w < 48 || h < 28) return null;
    return { x: x, y: y, w: w, h: h };
  }

  function take() {
    if (busy || !stream || !video.videoWidth) return;
    if (stage !== "front" && stage !== "back") return;
    busy = true;
    waiting = false;
    ready(false);
    drawQuad(null, false);
    setProgress(0);
    heldSince = 0;
    motionAvg = 0;
    lastGoodAt = 0;
    syncButtons();
    var w = video.videoWidth;
    var h = video.videoHeight;
    /* Cut out the detected license border; fall back to the guide frame. */
    var rect = cardSourceRect() || guideSourceRect();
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

  function tick() {
    if (!stream || busy || !waiting) return;
    if (video.readyState < 2 || !video.videoWidth) return;
    sctx.drawImage(video, 0, 0, SW, SH);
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

    /* Look inside the guide frame: a card brighter than the desk with sharp
     * printed detail. The checks follow the light, so a dim room still works,
     * and hand shake is smoothed so small jitter does not stop the photo. */
    var x0 = Math.round(SW * 0.10);
    var x1 = Math.round(SW * 0.90);
    var y0 = Math.round(SH * 0.10);
    var y1 = Math.round(SH * 0.90);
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

    var bright = 0;
    var brightSum = 0;
    var darkSum = 0;
    var darkCount = 0;
    var edges = 0;
    var lap = 0;
    var diff = 0;
    var diffCount = 0;
    var edgeLimit = Math.max(20, 0.8 * contrast);
    for (var y2 = y0; y2 < y1; y2++) {
      for (var x2 = x0; x2 < x1; x2++) {
        var c = y2 * SW + x2;
        var g2 = grey[c];
        if (g2 > split) { bright += 1; brightSum += g2; }
        else { darkSum += g2; darkCount += 1; }
        var dx = Math.abs(grey[c + 1] - grey[c - 1]);
        var dy = Math.abs(grey[c + SW] - grey[c - SW]);
        if (dx + dy > edgeLimit) edges += 1;
        lap += Math.abs(4 * g2 - grey[c - SW] - grey[c + SW] - grey[c - 1] - grey[c + 1]);
        if (prevGrey) {
          diff += Math.abs(g2 - prevGrey[c]);
          diffCount += 1;
        }
      }
    }
    var brightShare = bright / cells;
    var cardMean = bright ? brightSum / bright : 0;
    var deskMean = darkCount ? darkSum / darkCount : 0;
    var edgeRate = edges / cells;
    var focus = lap / cells;
    var sharp = focus / (contrast + 1);
    var motion = diffCount ? diff / diffCount : 0;
    motionAvg = motionAvg ? motionAvg * 0.55 + motion * 0.45 : motion;
    prevGrey = grey;

    /* License border detection like the grading camera: Otsu threshold on the
     * whole picture, bridge the dark printed rows (magnetic stripe, text) by
     * filling each card column from its top bright pixel to its bottom bright
     * pixel, then take the biggest patch and its four corners. The corners
     * are drawn on the overlay so they sit on the license corners. */
    var fullHist = new Uint32Array(256);
    for (var fi = 0; fi < grey.length; fi++) fullHist[grey[fi]]++;
    var fullTotal = grey.length;
    var fullSum = 0;
    for (var ft = 0; ft < 256; ft++) fullSum += ft * fullHist[ft];
    var fwB = 0;
    var fSumB = 0;
    var fullSplit = 128;
    var fBest = -1;
    for (var ft2 = 0; ft2 < 256; ft2++) {
      fwB += fullHist[ft2];
      if (!fwB) continue;
      var fwF = fullTotal - fwB;
      if (!fwF) break;
      fSumB += ft2 * fullHist[ft2];
      var fmB = fSumB / fwB;
      var fmF = (fullSum - fSumB) / fwF;
      var fv = fwB * fwF * (fmB - fmF) * (fmB - fmF);
      if (fv > fBest) { fBest = fv; fullSplit = ft2; }
    }
    var colTop = new Int16Array(SW);
    var colBottom = new Int16Array(SW);
    var colCount = new Uint16Array(SW);
    for (var cx = 0; cx < SW; cx++) {
      colTop[cx] = -1;
      colBottom[cx] = -1;
    }
    for (var cy = 0; cy < SH; cy++) {
      for (var cx2 = 0; cx2 < SW; cx2++) {
        if (grey[cy * SW + cx2] > fullSplit) {
          if (colTop[cx2] < 0) colTop[cx2] = cy;
          colBottom[cx2] = cy;
          colCount[cx2] += 1;
        }
      }
    }
    var cardMask = new Uint8Array(fullTotal);
    for (var fx = 0; fx < SW; fx++) {
      if (colCount[fx] < 3) continue;
      for (var fy = colTop[fx]; fy <= colBottom[fx]; fy++) cardMask[fy * SW + fx] = 1;
    }
    var seen = new Uint8Array(fullTotal);
    var stack = new Int32Array(fullTotal);
    var bestBlob = null;
    for (var start = 0; start < fullTotal; start++) {
      if (!cardMask[start] || seen[start]) continue;
      var top = 0;
      stack[top++] = start;
      seen[start] = 1;
      var count = 0;
      var minSum = 1e9;
      var maxSum = -1e9;
      var minDiff = 1e9;
      var maxDiff = -1e9;
      var tl = [0, 0];
      var tr = [0, 0];
      var br = [0, 0];
      var bl = [0, 0];
      while (top) {
        var idx = stack[--top];
        var px = idx % SW;
        var py = (idx - px) / SW;
        count += 1;
        var s = px + py;
        var d = px - py;
        if (s < minSum) { minSum = s; tl = [px, py]; }
        if (s > maxSum) { maxSum = s; br = [px, py]; }
        if (d > maxDiff) { maxDiff = d; tr = [px, py]; }
        if (d < minDiff) { minDiff = d; bl = [px, py]; }
        if (px > 0 && cardMask[idx - 1] && !seen[idx - 1]) { seen[idx - 1] = 1; stack[top++] = idx - 1; }
        if (px < SW - 1 && cardMask[idx + 1] && !seen[idx + 1]) { seen[idx + 1] = 1; stack[top++] = idx + 1; }
        if (py > 0 && cardMask[idx - SW] && !seen[idx - SW]) { seen[idx - SW] = 1; stack[top++] = idx - SW; }
        if (py < SH - 1 && cardMask[idx + SW] && !seen[idx + SW]) { seen[idx + SW] = 1; stack[top++] = idx + SW; }
      }
      if (!bestBlob || count > bestBlob.count) bestBlob = { count: count, quad: [tl, tr, br, bl] };
    }
    cardBox = null;
    var borderOk = false;
    var borderProblem = "Show the whole license inside the frame.";
    var quadPoints = bestBlob ? bestBlob.quad : null;
    if (!bestBlob || bestBlob.count > fullTotal * 0.97) {
      borderProblem = "Show the whole license inside the frame.";
    } else {
      var q = bestBlob.quad;
      var dist = function (a, b) {
        return Math.sqrt((a[0] - b[0]) * (a[0] - b[0]) + (a[1] - b[1]) * (a[1] - b[1]));
      };
      var topSide = dist(q[0], q[1]);
      var rightSide = dist(q[1], q[2]);
      var bottomSide = dist(q[2], q[3]);
      var leftSide = dist(q[3], q[0]);
      var wSide = (topSide + bottomSide) / 2;
      var hSide = (leftSide + rightSide) / 2;
      var ratio = Math.min(wSide, hSide) / Math.max(wSide, hSide, 1);
      var skew = Math.max(
        Math.abs(topSide - bottomSide) / Math.max(topSide, bottomSide, 1),
        Math.abs(leftSide - rightSide) / Math.max(leftSide, rightSide, 1));
      var area = 0.5 * Math.abs(
        q[0][0] * q[1][1] - q[1][0] * q[0][1] +
        q[1][0] * q[2][1] - q[2][0] * q[1][1] +
        q[2][0] * q[3][1] - q[3][0] * q[2][1] +
        q[3][0] * q[0][1] - q[0][0] * q[3][1]);
      var areaFrac = area / fullTotal;
      var margin = Math.min.apply(null, q.map(function (pt) {
        return Math.min(pt[0], pt[1], SW - 1 - pt[0], SH - 1 - pt[1]);
      }));
      var qx0 = SW;
      var qx1 = 0;
      var qy0 = SH;
      var qy1 = 0;
      for (var qi = 0; qi < 4; qi++) {
        if (q[qi][0] < qx0) qx0 = q[qi][0];
        if (q[qi][0] > qx1) qx1 = q[qi][0];
        if (q[qi][1] < qy0) qy0 = q[qi][1];
        if (q[qi][1] > qy1) qy1 = q[qi][1];
      }
      cardBox = { x0: qx0, x1: qx1, y0: qy0, y1: qy1 };
      quadPoints = q;
      if (bestBlob.count < fullTotal * AREA_MIN) {
        borderProblem = "Move closer: the license is too small in the frame.";
      } else if (margin < EDGE_MARGIN) {
        borderProblem = "Show the whole license: all four corners must be inside the frame.";
      } else if (areaFrac < AREA_MIN) {
        borderProblem = "Move closer: the license is too small in the frame.";
      } else if (ratio < ASPECT_MIN || ratio > ASPECT_MAX || skew > SKEW_MAX) {
        borderProblem = "Hold the license flat and straight, with all four corners in view.";
      } else {
        borderOk = true;
      }
    }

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

    /* Clear means: the license borders are found, the card is brighter than
     * the desk, the printed detail is sharp for the light in the room, and
     * the picture holds still long enough to line up. */
    var lightOk = mean >= 18 && mean <= 245 &&
      contrast >= 12 &&
      brightShare >= 0.22 && brightShare <= 0.92 &&
      cardMean >= 34 && (cardMean - deskMean) >= 14;
    var sharpOk = edgeRate >= 0.09 && sharp >= SHARP_MIN;
    var good = borderOk && lightOk && sharpOk && motionAvg < MOTION_LIMIT;
    var problem = "";
    if (motionAvg >= MOTION_LIMIT) {
      problem = "Hold still: the photo is taken in a moment.";
    } else if (!borderOk) {
      problem = borderProblem;
    } else if (!lightOk) {
      problem = "Show the license in better light.";
    } else if (!sharpOk) {
      problem = "Hold the license flat and keep it sharp: the picture is blurry.";
    }
    drawQuad(quadPoints, good);
    var now = Date.now();
    if (good) {
      if (!heldSince) heldSince = now;
      lastGoodAt = now;
      var held = (now - heldSince) / 1000;
      ready(true);
      say("Clear. Hold still: the photo is taken in a moment.");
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

  function onStop() {
    stopCamera("Camera stopped. Press " + actionLabel() + " to open it again.");
  }

  if (actionBtn) actionBtn.addEventListener("click", onAction);
  if (stopBtn) stopBtn.addEventListener("click", onStop);
  window.addEventListener("pagehide", function () {
    if (stream) stopCamera();
  });
})();
