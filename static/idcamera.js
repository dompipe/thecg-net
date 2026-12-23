/* Camera for the driver license check on /verify.
 *
 * The browser shows the camera stream. The member presses "Take picture of
 * front", holds the license inside the guide frame, and the camera takes the
 * photo by itself when the frame is bright, sharp and still. The server reads
 * the printed name and address and fills the boxes. Then the member presses
 * "Take picture of back", turns the license over, and the camera takes the
 * back photo. The two pictures go into the form's file inputs.
 *
 * stage: "front"  camera open, waiting for the member to press the front button
 *        "reading" front photo taken, the server reads the license text
 *        "back"  front text boxes are filled, waiting for the back button
 *        "done"  both photos are taken
 */
(function () {
  "use strict";

  var root = document.getElementById("id-cam");
  if (!root) return;
  var video = document.getElementById("id-cam-video");
  var guide = document.getElementById("id-cam-guide");
  var statusEl = document.getElementById("id-cam-status");
  var startBtn = document.getElementById("id-cam-start");
  var frontBtn = document.getElementById("id-cam-front-btn");
  var backBtn = document.getElementById("id-cam-back-btn");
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

  var W = 192;
  var H = 108;
  var stream = null;
  var timer = null;
  var stage = "front";
  var waiting = false;      // the button was pressed: wait for a good, still picture
  var busy = false;
  var heldSince = 0;
  var prevGrey = null;
  var frontGrey = null;     // small grey picture of the front photo
  var armed = true;         // the back waits for the picture to change
  var scanSeq = 0;          // the front photo number; older scan answers are dropped
  var small = document.createElement("canvas");
  small.width = W;
  small.height = H;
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

  function syncButtons() {
    if (frontBtn) frontBtn.hidden = !(stream && stage === "front" && !waiting && !busy);
    if (backBtn) backBtn.hidden = !(stream && stage === "back" && !waiting && !busy);
  }

  function startLabel() {
    if (stage === "done") return "Retake photos";
    if (stage === "back" || stage === "reading") return "Continue camera";
    return "Start camera";
  }

  function cameraSupported() {
    return !!(navigator.mediaDevices && navigator.mediaDevices.getUserMedia &&
      window.isSecureContext !== false);
  }

  function stop(message) {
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
    if (startBtn) startBtn.hidden = false;
    if (startBtn) startBtn.textContent = startLabel();
    if (stopBtn) stopBtn.hidden = true;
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
      sctx.drawImage(video, 0, 0, W, H);
      var data = sctx.getImageData(0, 0, W, H).data;
      var grey = new Uint8Array(W * H);
      for (var i = 0; i < W * H; i++) {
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
        say("The photo did not save. Press the button and try again.");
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
        stop("Both license pictures are taken. Check the name and address, then press Send for review.");
      }
    }, "image/jpeg", 0.92);
  }

  function tick() {
    if (!stream || busy || !waiting) return;
    if (video.readyState < 2 || !video.videoWidth) return;
    sctx.drawImage(video, 0, 0, W, H);
    var data;
    try {
      data = sctx.getImageData(0, 0, W, H).data;
    } catch (e) {
      return;
    }
    var grey = new Uint8Array(W * H);
    var i;
    for (i = 0; i < W * H; i++) {
      var p = i * 4;
      grey[i] = (data[p] * 299 + data[p + 1] * 587 + data[p + 2] * 114) / 1000;
    }
    var x0 = Math.round(W * 0.14);
    var x1 = Math.round(W * 0.86);
    var y0 = Math.round(H * 0.16);
    var y1 = Math.round(H * 0.84);
    var total = 0;
    var edges = 0;
    var lap = 0;
    var lapCount = 0;
    var diff = 0;
    var diffCount = 0;
    for (var y = y0; y < y1; y++) {
      for (var x = x0; x < x1; x++) {
        var c = y * W + x;
        var g = grey[c];
        total += g;
        var gx = Math.abs(grey[c + 1] - grey[c - 1]);
        var gy = Math.abs(grey[c + W] - grey[c - W]);
        if (gx + gy > 66) edges += 1;
        lap += Math.abs(4 * g - grey[c - W] - grey[c + W] - grey[c - 1] - grey[c + 1]);
        lapCount += 1;
        if (prevGrey) {
          diff += Math.abs(g - prevGrey[c]);
          diffCount += 1;
        }
      }
    }
    var area = (x1 - x0) * (y1 - y0);
    var bright = total / area;
    var edgeRate = edges / area;
    var focus = lapCount ? lap / lapCount : 0;
    var motion = diffCount ? diff / diffCount : 0;
    prevGrey = grey;

    if (stage === "back" && !armed) {
      /* The license must be turned over: wait until the picture changes. */
      if (frontGrey) {
        var change = 0;
        var count = 0;
        for (var k = 0; k < grey.length; k += 4) {
          change += Math.abs(grey[k] - frontGrey[k]);
          count += 1;
        }
        if (count && change / count > 18) {
          armed = true;
          say("Back in view. Hold still.");
        }
      }
      if (!armed) return;
    }

    var good = bright > 45 && bright < 238 && edgeRate > 0.035 && focus > 6 && motion < 9;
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

  function waitForFront() {
    if (!stream || busy || stage !== "front") return;
    waiting = true;
    armed = true;
    heldSince = 0;
    prevGrey = null;
    ready(false);
    setProgress(0);
    syncButtons();
    say("Hold the front of the license inside the frame. The camera takes the photo by itself when it is sharp and still.");
  }

  function waitForBack() {
    if (!stream || busy || stage !== "back") return;
    waiting = true;
    armed = false;
    heldSince = 0;
    prevGrey = null;
    ready(false);
    setProgress(0);
    syncButtons();
    say("Turn the license over and show the back inside the frame. The camera takes the photo by itself when it is sharp and still.");
  }

  function start() {
    if (!cameraSupported()) {
      say("This browser cannot open the camera here. Open this page on a phone or a computer with a camera.");
      return;
    }
    if (stream) return;
    if (stage === "done") {
      stage = "front";
      armed = true;
      frontGrey = null;
      scanSeq += 1;
      clearShot(frontFig, frontPreview, frontInput);
      clearShot(backFig, backPreview, backInput);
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
      if (startBtn) startBtn.hidden = true;
      if (stopBtn) stopBtn.hidden = false;
      waiting = false;
      heldSince = 0;
      prevGrey = null;
      armed = stage !== "back" || !frontGrey;
      syncButtons();
      if (stage === "reading") {
        say("Front taken. Reading the license text...");
      } else if (stage === "back") {
        say("Press Take picture of back, then turn the license over and show the back inside the frame.");
      } else {
        say("Press Take picture of front, then hold the front of the license inside the frame.");
      }
      timer = window.setInterval(tick, 140);
    }).catch(function (err) {
      var name = err && err.name ? err.name : "";
      if (name === "NotAllowedError" || name === "SecurityError") {
        say("The camera is blocked. Allow the camera in the browser, then press Start camera again.");
      } else if (name === "NotFoundError" || name === "OverconstrainedError") {
        say("No camera was found. Open this page on a phone or a computer with a camera.");
      } else {
        say("The camera did not open. Press Start camera again.");
      }
    });
  }

  if (startBtn) startBtn.addEventListener("click", start);
  if (frontBtn) frontBtn.addEventListener("click", waitForFront);
  if (backBtn) backBtn.addEventListener("click", waitForBack);
  if (stopBtn) {
    stopBtn.addEventListener("click", function () {
      stop("Camera stopped. Press the button to open it again.");
    });
  }
  window.addEventListener("pagehide", function () {
    if (stream) stop();
  });
})();
