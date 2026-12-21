"""Ground truth for the five wear scenes, and the border model at each defect.

The drawn quad is known to the pixel, so every side of the outline the grader
found can be compared with the side it should have found. For each scene the
border model is also printed at the exact place the defect sits: the colour the
model expected there, the colour the card actually has, the residual, and the
threshold that residual has to beat. A mark that is not caught shows which of
the three numbers is wrong.

    py -3 tools/wear_probe.py
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

from grader import scales

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from grader import defects, detect, geometry, pipeline  # noqa: E402
from tests import synth  # noqa: E402
from tests.test_edge_cloud import BORDER, card, scuffed_corners, worn  # noqa: E402

BORDERS = (60, 90, 46, 46)


def side_offsets(found, truth) -> dict:
    """Signed distance of each found side from the true side, + = outside."""
    q = np.asarray(found, dtype=np.float64).reshape(4, 2)
    t = np.asarray(truth, dtype=np.float64).reshape(4, 2)
    centre = t.mean(axis=0)
    out = {}
    names = ("top", "right", "bottom", "left")
    for i, name in enumerate(names):
        a0, a1 = q[i], q[(i + 1) % 4]
        direction = a1 - a0
        u = direction / max(float(np.linalg.norm(direction)), 1e-9)
        normal = np.array([-u[1], u[0]])
        mid_t = 0.5 * (t[i] + t[(i + 1) % 4])
        if float((mid_t - centre) @ normal) < 0.0:
            normal = -normal
        # distance of the true side from the found line, + when the found line
        # lies outside the true one
        out[name] = -float((mid_t - a0) @ normal)
    return out


def spy_analysis(raw: bytes, side: str = "front", **kw):
    """Run the grader and keep the border model it measured."""
    kept = []
    original = defects._damage

    def spied(ctx, model, whitening):
        out = original(ctx, model, whitening)
        kept.append({"ctx": ctx, "model": model, "whitening": whitening, "damage": out})
        return out

    defects._damage = spied
    try:
        res = pipeline.analyse_photo(raw, side, **kw)
    finally:
        defects._damage = original
    return res, (kept[-1] if kept else None)


def report(res, kept, true_quad, regions=()):
    det = res.get("detection", {})
    bevel = det.get("bevel_quad")
    print("  method %-20s conf %.3f  trim %s  centering_measured %s"
          % (det.get("method"), det.get("confidence", 0.0),
             det.get("rect_trim"), res.get("centering_measured")))
    if bevel is not None:
        off = side_offsets(bevel, true_quad)
        print("  side offset vs drawn (%+.1f px is outside): %s"
              % (0.0, {k: round(v, 2) for k, v in off.items()}))
    print("  edges  %s" % {k: (v["damage_pct"], v["severity"])
                           for k, v in res["metrics"]["edges"].items()})
    print("  corner %s" % {k: (v["damage_pct"], v["severity"])
                            for k, v in res["metrics"]["corners"].items()})
    graded = scales.grade_side(res["rect"], res["frame"], res["metrics"], "bgs")
    print("  grades %s" % graded["subgrades"])
    if kept is None:
        return
    ctx, model = kept["ctx"], kept["model"]
    hot = kept["damage"]
    if hot.any():
        ys, xs = np.nonzero(hot)
        print("  damage pixels %d  x %d-%d  y %d-%d  rgb %s"
              % (int(hot.sum()), xs.min(), xs.max(), ys.min(), ys.max(),
                 np.asarray(ctx["rgb"])[ys, xs].mean(axis=0).round(0).astype(int).tolist()))
    print("  model  median %s  sigma %.2f  threshold %.2f"
          % (np.asarray(model["median"]).round(1).tolist(), model["sigma"], model["threshold"]))
    a = ctx["rgb"]
    for name, (x0, x1, y0, y1) in regions:
        sl = (slice(int(y0), int(y1)), slice(int(x0), int(x1)))
        actual = a[sl].reshape(-1, 3)
        exp = model["expected"][sl].reshape(-1, 3)
        resid = model["residual"][sl].ravel()
        print("    %-14s x%4d-%4d y%4d-%4d  actual %s  expected %s  resid mean %5.1f "
              "max %5.1f  over %4d/%4d"
              % (name, x0, x1, y0, y1, actual.mean(axis=0).round(0).astype(int).tolist(),
                 exp.mean(axis=0).round(0).astype(int).tolist(), resid.mean(), resid.max(),
                 int((resid > model["threshold"]).sum()), resid.size))
        print("    %-14s damage here %d" % ("", int(kept["damage"][sl].sum())))


def q(quad):
    return np.asarray(quad, dtype=np.float64).reshape(4, 2)


def main() -> int:
    rng = np.random.default_rng(4)
    del rng

    # 1. edge-cloud clean card
    src = card()
    quad = synth.rotated_quad(600, 780, 900, 1260, 1.5, 1.0, 0.01)
    raw = synth.capture(synth.compose(src, (1200, 1560), quad))
    res, kept = spy_analysis(raw)
    print("clean card (edge cloud, sharp)")
    ph = synth.compose(src, (1200, 1560), quad)
    for name, (x, y) in (("border top", (600, 165)), ("border bottom", (600, 1395)),
                         ("border left", (165, 780))):
        print("  drawn %s pixel %s" % (name, ph[y, x].tolist()))
    report(res, kept, q(quad), (
        ("bottom mid", (400, 700, 1490, 1508)),
        ("left mid", (4, 22, 600, 900)),
    ))

    # 2. corner scuff
    src = scuffed_corners(card())
    raw = synth.capture(synth.compose(src, (1200, 1560), quad))
    res, kept = spy_analysis(raw)
    print("corner scuff (edge cloud)")
    report(res, kept, q(quad), (
        ("bl corner", (4, 120, 1390, 1508)),
        ("tl corner", (4, 120, 4, 120)),
    ))

    # 3. worn edge
    src = worn(card(), 4)
    raw = synth.capture(synth.compose(src, (1200, 1560), quad))
    res, kept = spy_analysis(raw)
    print("worn edge 4 px (edge cloud)")
    report(res, kept, q(quad), (
        ("top mid", (400, 700, 4, 22)),
        ("bottom mid", (400, 700, 1490, 1508)),
    ))

    # 4. border scuff, photo-like capture
    base, _ = synth.make_card(900, borders=BORDERS)
    scuffed = base.astype(np.float32)
    synth.draw_line(scuffed, (10, 300), (16, 430), 4.0, (196, 190, 178))
    scuffed = np.clip(scuffed, 0, 255).astype(np.uint8)
    src = synth.sheen(synth.print_grain(scuffed, 6.0))
    pq = synth.rotated_quad(750, 975, 900 * 0.86, 1260 * 0.86, 2.5, 1.0, 0.02)
    raw = synth.capture(synth.compose(src, (1500, 1950), pq))
    res, kept = spy_analysis(raw)
    print("border scuff (photo-like)")
    report(res, kept, q(pq), (
        ("left scuff", (4, 30, 350, 530)),
    ))

    # 5. matching bed scan
    sc, _ = synth.make_card(500, borders=(50, 55, 24, 26), round_corners=14)
    rim = 8
    img = np.full((728, 616, 3), (240, 240, 235), np.float32)
    img[rim:rim + 700, rim:rim + 500] = sc
    tq = np.array([[8, 8], [508, 8], [508, 708], [8, 708]], np.float64)
    raw = synth.encode(np.clip(img, 0, 255).astype(np.uint8), fmt="PNG")
    res, kept = spy_analysis(raw, game="sports")
    print("matching bed (right-angle)")
    report(res, kept, tq, (
        ("bottom mid", (200, 320, 690, 706)),
        ("left mid", (4, 20, 300, 420)),
    ))

    # 6. pennant
    pc, _ = synth.make_card(700, borders=(70, 78, 30, 32), seed=4, round_corners=12)
    painted = pc.astype(np.float32)
    painted[0:120, 0:250] = np.array([248, 212, 40], np.float32)
    src = np.clip(painted, 0, 255).astype(np.uint8)
    pq2 = synth.rotated_quad(650, 900, 700, 980, 2.5, 1.0, 0.03)
    raw = synth.capture(synth.compose(src, (1300, 1800), pq2), quality=88, blur=0)
    res, kept = spy_analysis(raw)
    print("pennant over the border (printed design)")
    report(res, kept, q(pq2), (
        ("bl print", (0, 200, 1250, 1420)),
        ("bl corner", (4, 120, 1390, 1508)),
    ))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
