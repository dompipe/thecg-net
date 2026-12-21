/* Randomised holiday snowfall.
 *
 * Every flake gets its own size, fall speed, sideways drift, sway and twinkle
 * phase, so nothing lands on a grid or moves in step. The canvas is
 * pointer-events: none and stops drawing while the tab is hidden or when the
 * visitor has asked for reduced motion. */

(function () {
  "use strict";

  var host = document.querySelector(".xmas-snow");
  if (!host) return;
  var canvas = host.querySelector("canvas");
  if (!canvas) return;
  var ctx = canvas.getContext("2d");
  if (!ctx) return;

  var reduced = window.matchMedia("(prefers-reduced-motion: reduce)");
  var COUNT = 140;
  var flakes = [];
  var w = 0;
  var h = 0;
  var dpr = 1;
  var raf = 0;
  var last = 0;

  function rand(a, b) {
    return a + Math.random() * (b - a);
  }

  function makeFlake(anywhere) {
    return {
      x: rand(-4, w + 4),
      y: anywhere ? rand(-30, h) : rand(-80, -6),
      r: rand(0.7, 2.4),
      vy: rand(16, 52),
      vx: rand(-7, 7),
      phase: rand(0, Math.PI * 2),
      sway: rand(3, 15),
      swaySpeed: rand(0.3, 1.2),
      alpha: rand(0.3, 0.9),
      twinkle: rand(0.5, 1.8),
      twinklePhase: rand(0, Math.PI * 2)
    };
  }

  function scatter() {
    flakes = [];
    for (var i = 0; i < COUNT; i += 1) flakes.push(makeFlake(true));
  }

  function sizeCanvas() {
    dpr = Math.min(window.devicePixelRatio || 1, 2);
    w = window.innerWidth;
    h = window.innerHeight;
    canvas.width = Math.max(1, Math.round(w * dpr));
    canvas.height = Math.max(1, Math.round(h * dpr));
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  }

  function paint() {
    ctx.clearRect(0, 0, w, h);
    ctx.fillStyle = "#ffffff";
    for (var i = 0; i < flakes.length; i += 1) {
      var f = flakes[i];
      ctx.globalAlpha = f.alpha;
      ctx.beginPath();
      ctx.arc(f.x, f.y, f.r, 0, Math.PI * 2);
      ctx.fill();
    }
    ctx.globalAlpha = 1;
  }

  function step(t) {
    raf = 0;
    var dt = last ? Math.min((t - last) / 1000, 0.05) : 0.016;
    last = t;
    ctx.clearRect(0, 0, w, h);
    ctx.fillStyle = "#ffffff";
    for (var i = 0; i < flakes.length; i += 1) {
      var f = flakes[i];
      f.y += f.vy * dt;
      f.phase += f.swaySpeed * dt;
      f.twinklePhase += f.twinkle * dt;
      f.x += (f.vx + Math.sin(f.phase) * f.sway) * dt;
      if (f.y - f.r > h) {
        f = makeFlake(false);
        flakes[i] = f;
      }
      if (f.x < -8) f.x = w + 6;
      else if (f.x > w + 8) f.x = -6;
      ctx.globalAlpha = f.alpha * (0.78 + 0.22 * Math.sin(f.twinklePhase));
      ctx.beginPath();
      ctx.arc(f.x, f.y, f.r, 0, Math.PI * 2);
      ctx.fill();
    }
    ctx.globalAlpha = 1;
    if (document.hidden) raf = 0;
    else raf = window.requestAnimationFrame(step);
  }

  function start() {
    if (reduced.matches) return;
    // A hidden tab stops firing requestAnimationFrame, so the stored id is stale
    // by the time the tab returns: cancel whatever is pending and start over.
    if (raf) window.cancelAnimationFrame(raf);
    last = 0;
    raf = window.requestAnimationFrame(step);
  }

  function stop() {
    if (!raf) return;
    window.cancelAnimationFrame(raf);
    raf = 0;
  }

  function onResize() {
    stop();
    sizeCanvas();
    scatter();
    if (reduced.matches) paint();
    else start();
  }

  sizeCanvas();
  scatter();
  window.addEventListener("resize", onResize);
  document.addEventListener("visibilitychange", function () {
    if (document.hidden) stop();
    else start();
  });
  if (reduced.matches) paint();
  else start();
})();
