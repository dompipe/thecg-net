/* Camera for the driver license check on /verify.
 *
 * One button readies the phone for each photo. "Take picture of front" opens
 * the camera and holds it ready for the front of the license; the camera takes
 * the photo by itself only when the license is clear: a light card in the
 * guide frame, sharp printed detail, not overexposed, and still for about one
 * second. The server reads the printed name and address and fills the boxes.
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
      return "Turn the license over and show the back inside the frame. " +
        "The photo is taken by itself only when the license is clear, sharp and still.";
    }
    return "Hold the front of the license inside the frame. " +
      "The photo is taken by itself only when the license is clear, sharp and still.";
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

  function take() {
    if (busy || !stream || !video.videoWidth) return;
    if (stage !== "front" && stage !== "back") return;
    busy = true;
    waiting = false;
    ready(false);
    setProgress(0);
    heldSince = 0;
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

    if (stage === "back" && !armed) {
      /* The license must be turned over: wait until the picture changes. */
      if (frontGrey) {
        var change = 0;
        var changed = 0;
        for (var k = 0; k < grey.length; k += 4) {
          change += Math.abs(grey[k] - frontGrey[k]);
          changed += 1;
        }
        if (changed && change / changed > 18) {
          armed = true;
          say("Back in view. Hold still.");
        }
      }
      if (!armed) return;
    }

    /* Look inside the guide frame: a light card with sharp printed detail. */
    var x0 = Math.round(SW * 0.10);
    var x1 = Math.round(SW * 0.90);
    var y0 = Math.round(SH * 0.10);
    var y1 = Math.round(SH * 0.90);
    var total = 0;
    var totalSq = 0;
    var bright = 0;
    var over = 0;
    var edges = 0;
    var lap = 0;
    var cells = 0;
    var diff = 0;
    var diffCount = 0;
    for (var y = y0; y < y1; y++) {
      for (var x = x0; x < x1; x++) {
        var c = y * SW + x;
        var g = grey[c];
        total += g;
        totalSq += g * g;
        if (g >= 150) bright += 1;
        if (g > 248) over += 1;
        var gx = Math.abs(grey[c + 1] - grey[c - 1]);
        var gy = Math.abs(grey[c + SW] - grey[c - SW]);
        if (gx + gy > 60) edges += 1;
        lap += Math.abs(4 * g - grey[c - SW] - grey[c + SW] - grey[c - 1] - grey[c + 1]);
        cells += 1;
        if (prevGrey) {
          diff += Math.abs(g - prevGrey[c]);
          diffCount += 1;
        }
      }
    }
    var mean = total / cells;
    var variance = totalSq / cells - mean * mean;
    var contrast = variance > 0 ? Math.sqrt(variance) : 0;
    var brightFrac = bright / cells;
    var overFrac = over / cells;
    var edgeRate = edges / cells;
    var focus = lap / cells;
    var motion = diffCount ? diff / diffCount : 0;
    prevGrey = grey;

    /* Clear means: a light card in the frame, printed detail that is sharp,
     * not washed out, and the picture not moving. */
    var good = mean >= 65 && mean <= 245 &&
      brightFrac >= 0.20 && overFrac <= 0.92 &&
      contrast >= 20 && edgeRate >= 0.09 && focus >= 18 &&
      motion < 7;
    var now = Date.now();
    if (good) {
      if (!heldSince) heldSince = now;
      var held = (now - heldSince) / 1000;
      ready(true);
      setProgress(Math.min(1, held / 1.0));
      if (held >= 1.0) {
        heldSince = 0;
        take();
      }
    } else {
      heldSince = 0;
      ready(false);
      setProgress(0);
    }
  }

  function beginWaiting() {
    if (!stream || busy || stage === "reading" || stage === "done") return;
    waiting = true;
    heldSince = 0;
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
