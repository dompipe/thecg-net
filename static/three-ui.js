/* 3D keycaps for the site's buttons, tabs and nav pills, drawn with three.js.
 *
 * Every control keeps its real HTML element, label, focus ring and click
 * behaviour. A small canvas sits behind the label inside the control. One
 * shared three.js renderer paints a rounded, bevelled, extruded slab for that
 * control through an orthographic camera, so it keeps a flat 2D silhouette
 * while the bevel, side wall, light and small tilt make the depth obvious.
 * The slab is copied into the control's own 2D canvas, so there is no overlay
 * layer to fight with menus, modals or scrolling, and only one WebGL context
 * is used for the whole page.
 *
 * If WebGL or the module fails, or Windows high-contrast mode is on, nothing
 * is added and the normal CSS buttons stay in place.
 */
import * as THREE from "./vendor/three.module.min.js";

const SELECTOR = [
  ".btn",
  ".icon-btn",
  ".site-nav a.nav-link",
  ".site-nav .nav-more > summary",
  ".tab",
  ".seg",
  ".zbtn",
  ".chip",
  ".mtab",
  ".mview",
].join(", ");

const PAD = 12; // CSS px of canvas around the control for shadow, glow and lift
const RAISED = new Set(["navActive", "tabActive", "segActive", "chipActive", "mobileActive"]);
const REST = { rx: -0.17, ry: 0.07, y: 0, s: 1, h: 0 };
const ZERO_VEL = { rx: 0, ry: 0, y: 0, s: 0, h: 0 };
const SPRING_K = 0.26;
const SPRING_DAMP = 0.68;
const PROX_RADIUS = 58;

let renderer = null;
let glCanvas = null;
let scene = null;
let camera = null;
let dpr = 1;
let reduceMotion = false;
let rafId = 0;
const entries = new Map();
const animating = new Set();
let shownGroup = null;
const _p0 = new THREE.Vector3();
const _pX = new THREE.Vector3();
const _pY = new THREE.Vector3();

const LOOKS = (() => {
  const make = (cap, side, glow, opts = {}) => {
    const capColor = new THREE.Color(cap);
    const sideColor = new THREE.Color(side);
    const white = new THREE.Color(0xffffff);
    const lighten = opts.lighten == null ? 0.16 : opts.lighten;
    return {
      cap: capColor,
      capHot: capColor.clone().lerp(white, lighten),
      side: sideColor,
      sideHot: sideColor.clone().lerp(white, 0.2),
      glow,
      roughness: opts.rough == null ? 0.46 : opts.rough,
      metalness: opts.metal == null ? 0.03 : opts.metal,
      emissive: new THREE.Color(opts.emissive == null ? 0x000000 : opts.emissive),
      emissiveK: opts.emissiveK == null ? 0 : opts.emissiveK,
    };
  };
  return {
    amber: make(0xffb531, 0x9a5208, [255, 164, 46, 0.5], {
      lighten: 0.22, emissive: 0xff8a12, emissiveK: 0.08, rough: 0.38,
    }),
    cardPage: make(0x2fd09a, 0x0a6447, [63, 224, 165, 0.42], {
      lighten: 0.16, emissive: 0x18a678, emissiveK: 0.07, rough: 0.4,
    }),
    google: make(0xf2f7ff, 0x93a9c6, [150, 205, 255, 0.36], { rough: 0.46 }),
    subtle: make(0x175678, 0x0a3147, [92, 200, 255, 0.38], {
      lighten: 0.18, emissive: 0x1b6f9e, emissiveK: 0.07,
    }),
    ghost: make(0x1c355a, 0x0b1c33, [92, 200, 255, 0.2]),
    plain: make(0x223c63, 0x0e1e36, [92, 200, 255, 0.26]),
    nav: make(0x203b62, 0x0d1f39, [92, 200, 255, 0.16]),
    navActive: make(0x1b5b8e, 0x0c3557, [92, 200, 255, 0.5], {
      emissive: 0x1f7ab8, emissiveK: 0.08,
    }),
    tab: make(0x0f1e37, 0x071222, [92, 200, 255, 0.18]),
    tabActive: make(0x146354, 0x082f27, [63, 224, 165, 0.42], {
      emissive: 0x1a9a7d, emissiveK: 0.07,
    }),
    seg: make(0x10203a, 0x070f1d, [92, 200, 255, 0.16]),
    segActive: make(0x5e3b08, 0x2e1c04, [255, 176, 32, 0.38], {
      lighten: 0.12, emissive: 0x8a560c, emissiveK: 0.07,
    }),
    zbtn: make(0x223a5c, 0x0e1f37, [92, 200, 255, 0.14]),
    chip: make(0x1c3354, 0x0b1b31, [92, 200, 255, 0.18]),
    chipActive: make(0x174866, 0x0a2940, [92, 200, 255, 0.38]),
    icon: make(0x223c63, 0x0e1e36, [92, 200, 255, 0.22]),
    mobile: make(0x1c3354, 0x0b1b31, [92, 200, 255, 0.18]),
    mobileActive: make(0x5e3b08, 0x2e1c04, [255, 176, 32, 0.38]),
    disabled: make(0x42526a, 0x222d3e, [120, 150, 190, 0.06], { rough: 0.6, metal: 0 }),
  };
})();

function lookKeyFor(el) {
  const cl = el.classList;
  if (el.id === "btn-card") return "cardPage";
  if (cl.contains("google-btn")) return "google";
  if (cl.contains("primary")) return "amber";
  if (cl.contains("btn")) {
    if (cl.contains("subtle")) return "subtle";
    if (cl.contains("ghost")) return "ghost";
    return "plain";
  }
  if (el.matches(".site-nav a.nav-link, .site-nav .nav-more > summary")) {
    const open = el.tagName === "SUMMARY" && el.parentElement && el.parentElement.open;
    return cl.contains("active") || open ? "navActive" : "nav";
  }
  if (cl.contains("tab")) return cl.contains("active") ? "tabActive" : "tab";
  if (cl.contains("seg")) return cl.contains("active") ? "segActive" : "seg";
  if (cl.contains("zbtn")) return "zbtn";
  if (cl.contains("chip")) return cl.contains("active") ? "chipActive" : "chip";
  if (cl.contains("icon-btn")) return "icon";
  if (cl.contains("mtab") || cl.contains("mview")) return cl.contains("active") ? "mobileActive" : "mobile";
  return "plain";
}

function roundedRectShape(w, h, r) {
  const x = -w / 2;
  const y = -h / 2;
  const s = new THREE.Shape();
  s.moveTo(x + r, y);
  s.lineTo(x + w - r, y);
  s.absarc(x + w - r, y + r, r, -Math.PI / 2, 0, false);
  s.lineTo(x + w, y + h - r);
  s.absarc(x + w - r, y + h - r, r, 0, Math.PI / 2, false);
  s.lineTo(x + r, y + h);
  s.absarc(x + r, y + h - r, r, Math.PI / 2, Math.PI, false);
  s.lineTo(x, y + r);
  s.absarc(x + r, y + r, r, Math.PI, Math.PI * 1.5, false);
  return s;
}

function roundRectPath(ctx, x, y, w, h, r) {
  const rr = Math.max(0, Math.min(r, w / 2, h / 2));
  ctx.beginPath();
  ctx.moveTo(x + rr, y);
  ctx.lineTo(x + w - rr, y);
  ctx.arcTo(x + w, y, x + w, y + rr, rr);
  ctx.lineTo(x + w, y + h - rr);
  ctx.arcTo(x + w, y + h, x + w - rr, y + h, rr);
  ctx.lineTo(x + rr, y + h);
  ctx.arcTo(x, y + h, x, y + h - rr, rr);
  ctx.lineTo(x, y + rr);
  ctx.arcTo(x, y, x + rr, y, rr);
  ctx.closePath();
}

function slabGeometry(w, h, radius) {
  const fw = Math.max(8, w - 4);
  const fh = Math.max(8, h - 4);
  const bevelS = Math.max(0.6, Math.min(1.5, fh * 0.08, fw * 0.05));
  const bevelT = bevelS * 0.9;
  const depth = Math.max(1.6, Math.min(3.4, fh * 0.12));
  const sw = Math.max(2, fw - bevelS * 2);
  const sh = Math.max(2, fh - bevelS * 2);
  const outerR = Math.max(2, Math.min(radius - 2, fh / 2));
  const shapeR = Math.max(0.4, Math.min(outerR - bevelS, sh / 2 - 0.2));
  const shape = roundedRectShape(sw, sh, shapeR);
  const geo = new THREE.ExtrudeGeometry(shape, {
    depth,
    steps: 1,
    curveSegments: 6,
    bevelEnabled: true,
    bevelThickness: bevelT,
    bevelSize: bevelS,
    bevelSegments: 4,
  });
  geo.translate(0, 0, -depth / 2);
  geo.computeVertexNormals();
  return { geo, zCap: depth / 2 + bevelT };
}

function layout(entry) {
  const el = entry.el;
  const w = el.offsetWidth;
  const h = el.offsetHeight;
  if (!w || !h) {
    entry.visible = false;
    entry.hover = false;
    entry.pressed = false;
    entry.canvas.style.display = "none";
    return;
  }
  entry.visible = true;
  entry.canvas.style.display = "block";
  const cs = getComputedStyle(el);
  const radius = parseFloat(cs.borderTopLeftRadius) || 0;
  if (entry.w === w && entry.h === h && Math.abs(entry.radius - radius) < 0.5) return;
  entry.w = w;
  entry.h = h;
  entry.radius = radius;
  entry.cw = w + PAD * 2;
  entry.ch = h + PAD * 2;
  const canvas = entry.canvas;
  canvas.width = Math.max(2, Math.round(entry.cw * dpr));
  canvas.height = Math.max(2, Math.round(entry.ch * dpr));
  canvas.style.width = entry.cw + "px";
  canvas.style.height = entry.ch + "px";
  const bw = parseFloat(cs.borderTopWidth) || 0;
  const bl = parseFloat(cs.borderLeftWidth) || 0;
  canvas.style.left = -(bl + PAD) + "px";
  canvas.style.top = -(bw + PAD) + "px";
  if (entry.geo) entry.geo.dispose();
  const built = slabGeometry(w, h, radius);
  entry.geo = built.geo;
  entry.zCap = built.zCap;
  if (entry.mesh) {
    entry.mesh.geometry = entry.geo;
  } else {
    entry.mesh = new THREE.Mesh(entry.geo, [entry.capMat, entry.sideMat]);
    entry.group.add(entry.mesh);
  }
}

function targetFor(entry) {
  if (entry.disabled) return { rx: -0.1, ry: 0.035, y: -0.5, s: 1, h: 0 };
  if (entry.pressed) return { rx: -0.04, ry: 0.025, y: -1.35, s: 0.978, h: 0.32 };
  if (entry.hover || entry.focus) {
    const nx = entry.hover ? entry.nx : 0;
    const ny = entry.hover ? entry.ny : 0;
    return { rx: -0.32 + ny * 0.12, ry: 0.12 + nx * 0.18, y: 1.75, s: 1.024, h: 1 };
  }
  if (entry.prox > 0.02) {
    const p = entry.prox;
    return {
      rx: -0.17 - p * 0.08 + entry.ny * 0.05 * p,
      ry: 0.07 + entry.nx * 0.08 * p,
      y: p * 0.85,
      s: 1 + p * 0.01,
      h: p * 0.5,
    };
  }
  if (RAISED.has(entry.lookKey)) return { rx: -0.24, ry: 0.075, y: 0.9, s: 1, h: 0.75 };
  return { ...REST };
}

function aim(entry) {
  entry.target = targetFor(entry);
  if (reduceMotion) {
    Object.assign(entry.cur, entry.target);
    animating.delete(entry);
    render(entry);
    return;
  }
  animating.add(entry);
  scheduleTick();
}

function restore(entry) {
  const el = entry.el;
  if (!el.contains(entry.label)) {
    // A script replaced the control's content (textContent or innerHTML).
    // Drop the old label text and wrap the new content.
    if (entry.canvas.parentNode === el) el.removeChild(entry.canvas);
    entry.label.textContent = "";
    while (el.firstChild) entry.label.appendChild(el.firstChild);
    el.append(entry.canvas, entry.label);
    return;
  }
  // A script may append a badge or spinner to the control. Move any stray
  // child into the label so it follows the slab too.
  for (const node of Array.from(el.childNodes)) {
    if (node !== entry.canvas && node !== entry.label) entry.label.appendChild(node);
  }
  if (!el.contains(entry.canvas)) el.insertBefore(entry.canvas, el.firstChild);
}

function refresh(entry, immediate = false) {
  const el = entry.el;
  if (!el.isConnected) return;
  restore(entry);
  if (!entry.visible || !entry.w) layout(entry);
  const lookKey = lookKeyFor(el);
  const disabled = !!el.disabled || el.getAttribute("aria-disabled") === "true";
  if (disabled) {
    // A disabled control stops getting pointer events, so clear any hover or
    // press it had. It will start fresh when it is enabled again.
    entry.hover = false;
    entry.pressed = false;
    entry.nx = 0;
    entry.ny = 0;
  }
  const sig = [lookKey, disabled, entry.hover, entry.focus, entry.pressed].join("|");
  if (!immediate && sig === entry.sig) return;
  entry.sig = sig;
  entry.lookKey = lookKey;
  entry.disabled = disabled;
  entry.look = disabled ? LOOKS.disabled : (LOOKS[lookKey] || LOOKS.plain);
  if (immediate) {
    entry.target = targetFor(entry);
    Object.assign(entry.cur, entry.target);
    render(entry);
    return;
  }
  aim(entry);
}

function render(entry) {
  if (!entry.visible || !entry.mesh || !entry.w) return;
  const look = entry.look || LOOKS.plain;
  const cur = entry.cur;
  const h = cur.h;
  entry.capMat.color.copy(look.cap).lerp(look.capHot, h * 0.35);
  entry.capMat.roughness = look.roughness;
  entry.capMat.metalness = look.metalness;
  entry.capMat.emissive.copy(look.emissive);
  entry.capMat.emissiveIntensity = look.emissiveK + h * 0.035;
  entry.sideMat.color.copy(look.side).lerp(look.sideHot, h * 0.35);
  entry.sideMat.roughness = look.roughness + 0.12;
  entry.group.position.set(0, cur.y, 0);
  entry.group.rotation.set(cur.rx, cur.ry, 0);
  entry.group.scale.setScalar(cur.s);

  // Move the HTML label with the slab's top face. The camera is orthographic,
  // so the face projects to an exact 2D affine map: take the centre and the
  // X and Y edges of the front face and hand that matrix to CSS. The text then
  // lifts, tilts and presses with its key instead of staying still.
  entry.group.updateMatrix();
  const m = entry.group.matrix;
  const zc = entry.zCap || 0;
  _p0.set(0, 0, zc).applyMatrix4(m);
  _pX.set(1, 0, zc).applyMatrix4(m);
  _pY.set(0, 1, zc).applyMatrix4(m);
  const a = _pX.x - _p0.x;
  const b = -(_pX.y - _p0.y);
  const c = -(_pY.x - _p0.x);
  const d = _pY.y - _p0.y;
  // At rest the pose is almost flat. Leave the text untransformed there so it
  // stays pixel-sharp; once the key lifts or tilts, the label follows it.
  const flat = Math.abs(a - 1) < 0.02 && Math.abs(d - 1) < 0.02
    && Math.abs(b) < 0.02 && Math.abs(c) < 0.02
    && Math.abs(_p0.x) < 0.75 && Math.abs(_p0.y) < 0.75;
  entry.label.style.transform = flat ? "none" : "matrix(" + a.toFixed(4) + "," + b.toFixed(4) + ","
    + c.toFixed(4) + "," + d.toFixed(4) + "," + _p0.x.toFixed(3) + "," + (-_p0.y).toFixed(3) + ")";

  camera.left = -entry.cw / 2;
  camera.right = entry.cw / 2;
  camera.top = entry.ch / 2;
  camera.bottom = -entry.ch / 2;
  camera.updateProjectionMatrix();
  renderer.setSize(entry.cw, entry.ch, false);
  if (shownGroup !== entry.group) {
    if (shownGroup) scene.remove(shownGroup);
    shownGroup = entry.group;
    scene.add(entry.group);
  }
  renderer.clear();
  renderer.render(scene, camera);

  const ctx = entry.ctx;
  const cw = entry.cw;
  const ch = entry.ch;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, cw, ch);

  const boxX = PAD + 2;
  const boxY = PAD + 2;
  const boxW = entry.w - 4;
  const boxH = entry.h - 4;
  const r = Math.max(1, Math.min(entry.radius, boxW / 2, boxH / 2) - 2);

  // Soft ground shadow. The slab covers the filled shape, the blur shows around it.
  ctx.save();
  ctx.shadowColor = "rgba(0, 4, 12, " + (0.8 - h * 0.14).toFixed(3) + ")";
  ctx.shadowBlur = 7 + h * 5 + Math.max(0, cur.y) * 1.2;
  ctx.shadowOffsetY = 3 + cur.y * 1.6;
  ctx.fillStyle = "rgba(2, 6, 14, 0.72)";
  roundRectPath(ctx, boxX + 1, boxY + 1, boxW - 2, boxH - 2, Math.max(1, r - 1));
  ctx.fill();
  ctx.restore();

  // Coloured glow for primary and raised keys, cast from the slab silhouette.
  ctx.save();
  const glowA = look.glow[3] * (0.45 + 0.55 * h);
  if (glowA > 0.03 && !entry.disabled) {
    ctx.shadowColor = "rgba(" + look.glow[0] + ", " + look.glow[1] + ", " + look.glow[2] + ", "
      + Math.min(1, glowA).toFixed(3) + ")";
    ctx.shadowBlur = 8 + h * 8;
  }
  ctx.drawImage(glCanvas, 0, 0, cw, ch);
  ctx.restore();
}

function tick() {
  rafId = 0;
  let more = false;
  for (const entry of Array.from(animating)) {
    let done = true;
    for (const key of ["rx", "ry", "y", "s", "h"]) {
      const force = (entry.target[key] - entry.cur[key]) * SPRING_K;
      entry.vel[key] = (entry.vel[key] + force) * SPRING_DAMP;
      entry.cur[key] += entry.vel[key];
      if (Math.abs(entry.target[key] - entry.cur[key]) > 0.0018 || Math.abs(entry.vel[key]) > 0.0018) {
        done = false;
      } else {
        entry.cur[key] = entry.target[key];
        entry.vel[key] = 0;
      }
    }
    render(entry);
    if (done) animating.delete(entry);
    else more = true;
  }
  if (more) scheduleTick();
}

function scheduleTick() {
  if (!rafId) rafId = requestAnimationFrame(tick);
}

let resizeObserver = null;

function bindEvents(entry) {
  const el = entry.el;
  el.addEventListener("pointerenter", () => {
    if (entry.disabled) return;
    entry.hover = true;
    entry.nx = 0;
    entry.ny = 0;
    refresh(entry);
  });
  el.addEventListener("pointermove", (ev) => {
    if (entry.disabled || !entry.hover) return;
    const rect = el.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    entry.nx = Math.max(-1, Math.min(1, ((ev.clientX - rect.left) / rect.width) * 2 - 1));
    entry.ny = Math.max(-1, Math.min(1, ((ev.clientY - rect.top) / rect.height) * 2 - 1));
    aim(entry);
  });
  el.addEventListener("pointerleave", () => {
    entry.hover = false;
    entry.pressed = false;
    entry.nx = 0;
    entry.ny = 0;
    refresh(entry);
  });
  el.addEventListener("pointerdown", (ev) => {
    if (entry.disabled || ev.button > 0) return;
    entry.pressed = true;
    entry.vel.y -= 0.45;
    refresh(entry);
  });
  const release = () => {
    if (!entry.pressed) return;
    entry.pressed = false;
    refresh(entry);
  };
  el.addEventListener("pointerup", release);
  el.addEventListener("pointercancel", release);
  el.addEventListener("focus", () => {
    let visible = false;
    try {
      visible = el.matches(":focus-visible");
    } catch (err) {
      visible = false;
    }
    entry.focus = visible;
    refresh(entry);
  });
  el.addEventListener("blur", () => {
    entry.focus = false;
    refresh(entry);
  });
}

function hostGroup(el) {
  if (!el.matches(".seg, .zbtn")) return;
  const host = el.parentElement;
  if (host && host.matches(".seg-group, .zoomgroup")) host.classList.add("tw3d-host");
}

function enhance(el) {
  if (entries.has(el)) return;
  const canvas = document.createElement("canvas");
  canvas.className = "tw3d-slab";
  canvas.setAttribute("aria-hidden", "true");
  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  const label = document.createElement("span");
  label.className = "tw3d-label";
  while (el.firstChild) label.appendChild(el.firstChild);
  const entry = {
    el,
    canvas,
    label,
    zCap: 0,
    ctx,
    w: 0,
    h: 0,
    radius: 0,
    cw: 0,
    ch: 0,
    geo: null,
    mesh: null,
    group: new THREE.Group(),
    capMat: new THREE.MeshPhysicalMaterial({
      color: 0xffffff,
      roughness: 0.46,
      metalness: 0.03,
      clearcoat: 0.42,
      clearcoatRoughness: 0.38,
    }),
    sideMat: new THREE.MeshStandardMaterial({ color: 0xffffff, roughness: 0.56, metalness: 0.03 }),
    look: LOOKS.plain,
    lookKey: "plain",
    disabled: false,
    hover: false,
    focus: false,
    pressed: false,
    prox: 0,
    nx: 0,
    ny: 0,
    cur: { ...REST },
    target: { ...REST },
    vel: { ...ZERO_VEL },
    visible: true,
    sig: "",
  };
  el.classList.add("tw3d");
  hostGroup(el);
  el.append(canvas, label);
  entries.set(el, entry);
  bindEvents(entry);
  if (resizeObserver) resizeObserver.observe(el);
  layout(entry);
  refresh(entry, true);
}

function dispose(entry) {
  if (resizeObserver) resizeObserver.unobserve(entry.el);
  animating.delete(entry);
  if (entry.geo) entry.geo.dispose();
  entry.capMat.dispose();
  entry.sideMat.dispose();
  if (entry.group.parent) entry.group.parent.remove(entry.group);
  entry.canvas.remove();
  if (entry.label.parentNode) {
    const el = entry.el;
    while (entry.label.firstChild) el.insertBefore(entry.label.firstChild, entry.label);
    entry.label.remove();
    el.classList.remove("tw3d");
  }
}

function syncAll() {
  document.querySelectorAll(SELECTOR).forEach((el) => {
    const entry = entries.get(el);
    if (!entry) {
      enhance(el);
      return;
    }
    restore(entry);
    refresh(entry);
  });
  for (const [el, entry] of Array.from(entries)) {
    if (!el.isConnected) {
      dispose(entry);
      entries.delete(el);
    }
  }
}

function start() {
  if (window.matchMedia && window.matchMedia("(forced-colors: active)").matches) return;
  if (typeof WebGLRenderingContext === "undefined") return;
  try {
    renderer = new THREE.WebGLRenderer({
      antialias: true,
      alpha: true,
      preserveDrawingBuffer: true,
      powerPreference: "low-power",
    });
  } catch (err) {
    renderer = null;
    return;
  }
  glCanvas = renderer.domElement;
  dpr = Math.min(window.devicePixelRatio || 1, 2);
  renderer.setPixelRatio(dpr);
  renderer.setClearColor(0x000000, 0);
  reduceMotion = !!(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);

  scene = new THREE.Scene();
  camera = new THREE.OrthographicCamera(-1, 1, 1, -1, 1, 1500);
  camera.position.set(0, 0, 500);
  camera.lookAt(0, 0, 0);
  scene.add(new THREE.HemisphereLight(0xe6f6ff, 0x0a1424, 1.5));
  const key = new THREE.DirectionalLight(0xffffff, 1.7);
  key.position.set(-0.8, 1.15, 0.85);
  scene.add(key);
  const rim = new THREE.DirectionalLight(0x7fd8ff, 0.65);
  rim.position.set(0.95, -0.4, 0.55);
  scene.add(rim);

  if (typeof ResizeObserver !== "undefined") {
    resizeObserver = new ResizeObserver((list) => {
      for (const item of list) {
        const entry = entries.get(item.target);
        if (!entry) continue;
        layout(entry);
        if (entry.visible) render(entry);
      }
    });
  }

  let queued = false;
  const queueSync = () => {
    if (queued) return;
    queued = true;
    requestAnimationFrame(() => {
      queued = false;
      syncAll();
    });
  };

  const observer = new MutationObserver((records) => {
    let need = false;
    for (const rec of records) {
      if (rec.type === "childList") {
        const target = entries.get(rec.target);
        if (target) restore(target);
        const ours = (n) => n.nodeType === 1
          && (n.classList.contains("tw3d-slab") || n.classList.contains("tw3d-label"));
        const realAdded = Array.from(rec.addedNodes).some((n) => !ours(n));
        const realRemoved = Array.from(rec.removedNodes).some((n) => !ours(n));
        if (realAdded || realRemoved || target) need = true;
      } else if (rec.type === "attributes") {
        const t = rec.target;
        if (t.nodeType === 1 && (t.classList.contains("tw3d-slab") || t.classList.contains("tw3d-label"))) continue;
        need = true;
      }
    }
    if (need) queueSync();
  });
  observer.observe(document.body, {
    childList: true,
    subtree: true,
    attributes: true,
    attributeFilter: ["class", "disabled", "hidden", "open", "aria-disabled", "aria-expanded", "aria-pressed"],
  });

  // Anticipatory magnetic proximity: nearby controls pre-lift as the pointer approaches.
  if (!reduceMotion) {
    let proxTimer = 0;
    window.addEventListener("pointermove", (ev) => {
      if (ev.pointerType === "touch" || proxTimer) return;
      proxTimer = requestAnimationFrame(() => {
        proxTimer = 0;
        const px = ev.clientX;
        const py = ev.clientY;
        for (const entry of entries.values()) {
          if (!entry.visible || entry.disabled || entry.hover || entry.pressed) {
            if (entry.prox) { entry.prox = 0; aim(entry); }
            continue;
          }
          const r = entry.el.getBoundingClientRect();
          if (!r.width || !r.height) continue;
          const cx = Math.max(r.left, Math.min(px, r.right));
          const cy = Math.max(r.top, Math.min(py, r.bottom));
          const dist = Math.hypot(px - cx, py - cy);
          const nextProx = dist < PROX_RADIUS ? (1 - dist / PROX_RADIUS) : 0;
          if (Math.abs(nextProx - entry.prox) > 0.04) {
            entry.prox = nextProx;
            if (nextProx > 0) {
              entry.nx = Math.max(-1, Math.min(1, (px - (r.left + r.width / 2)) / (r.width * 0.5 + PROX_RADIUS)));
              entry.ny = Math.max(-1, Math.min(1, (py - (r.top + r.height / 2)) / (r.height * 0.5 + PROX_RADIUS)));
            }
            aim(entry);
          }
        }
      });
    }, { passive: true });
  }

  // A pointerup outside the control must still lift the pressed key back up.
  window.addEventListener("pointerup", () => {
    for (const entry of entries.values()) {
      if (entry.pressed) {
        entry.pressed = false;
        refresh(entry);
      }
    }
  });

  document.documentElement.classList.add("tw3d-ready");
  syncAll();
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", start, { once: true });
} else {
  start();
}
