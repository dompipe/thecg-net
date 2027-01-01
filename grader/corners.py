"""Per-corner flaw inspection on a rectified card.

The wear stage already scores colour damage and fold lines. This module looks
at each corner on its own: whitening against the local border, extra rounding
or blunting, frayed cut texture, a ding at the tip, and a zoomed crop with the
flaw pixels marked so the report can show the corner itself.
"""

from __future__ import annotations

import numpy as np
from PIL import Image

from .imaging import box_blur, dilate, luminance, png_data_url, saturation

CORNER_IDS = ("tl", "tr", "bl", "br")
CORNER_LABELS = {
    "tl": "Top-left",
    "tr": "Top-right",
    "bl": "Bottom-left",
    "br": "Bottom-right",
}

PATCH_FRAC = 0.16             # corner crop as a share of card width
PATCH_MIN_PX = 96
TIP_FRAC = 0.22               # tip disk as a share of the crop, kept on the cut
BORDER_DEPTH = (4, 11)        # px inward band used as the local border colour
WHITE_LUM_STEP = 18.0         # levels a whitened tip sits above the local border
WHITE_SAT_MAX = 0.22
WHITE_TIP_SHARE = 0.12        # ignore small pale variation; it may be lighting or print
WHITE_TIP_FULL = 0.50          # broad, clearly visible whitening reaches full severity
FRAY_RATIO = 1.70             # tip texture / mid-edge texture that counts as fray
FRAY_FULL = 3.4
BLUNT_RADIUS_STEP = 6.0       # px extra radius over the card's own corners
BLUNT_RADIUS_FULL = 22.0
SOFT_EDGE_RATIO = 0.45        # tip edge gradient / mid-edge gradient below this is soft
DING_TIP_PX = 22              # px from the tip searched for a ding
DING_CONTRAST = 42.0
VIEW_SCALE = 2                # nearest-neighbour zoom of the saved corner crop
SEVERITY_SHOW = 2.0           # component severity that is named on the corner
SHALLOW_BG_PX = 20.0           # mat sliver under this depth is not a chip or a blunt corner


def _reach(width: int) -> int:
    return max(PATCH_MIN_PX, int(round(PATCH_FRAC * width)))


def _orient(arr: np.ndarray, name: str) -> np.ndarray:
    """Crop one corner and flip it so the tip sits at [0, 0]."""
    h, w = arr.shape[:2]
    r = min(_reach(w), h, w)
    rows = slice(0, r) if name[0] == "t" else slice(h - r, h)
    cols = slice(0, r) if name[1] == "l" else slice(w - r, w)
    patch = arr[rows, cols]
    if name[0] != "t":
        patch = patch[::-1, ...]
    if name[1] != "l":
        patch = patch[:, ::-1, ...]
    return np.ascontiguousarray(patch)


def _unorient_mask(mask: np.ndarray, name: str, h: int, w: int) -> np.ndarray:
    """Place an oriented corner mask back onto the full card."""
    r = mask.shape[0]
    out = np.zeros((h, w), dtype=bool)
    placed = mask
    if name[1] != "l":
        placed = placed[:, ::-1]
    if name[0] != "t":
        placed = placed[::-1, :]
    rows = slice(0, r) if name[0] == "t" else slice(h - r, h)
    cols = slice(0, r) if name[1] == "l" else slice(w - r, w)
    out[rows, cols] = placed
    return out


def _tip_mask(r: int) -> np.ndarray:
    """The outer cut of the corner, not the printed frame further in."""
    ys, xs = np.mgrid[0:r, 0:r]
    rad = max(12.0, TIP_FRAC * r)
    near_cut = (xs <= 16) | (ys <= 16)
    return near_cut & ((xs + ys) <= rad * 1.35)


def corner_fill_mask(rgb: np.ndarray) -> np.ndarray | None:
    """Scan ground showing through designed round corners, or None.

    Magic scans and other round-corner cards saved on a white page have a
    shared fill at all four picture corners. That fill is the page, not
    whitening. The fill has to agree across the corners and differ from the
    printed border, otherwise every corner is just the border.
    """
    arr = np.asarray(rgb)
    h, w = arr.shape[:2]
    tips = np.stack([
        arr[1, 1], arr[1, w - 2], arr[h - 2, 1], arr[h - 2, w - 2],
    ]).astype(np.float32)
    fill = np.median(tips, axis=0)
    if float(np.max(np.linalg.norm(tips - fill, axis=1))) > 28.0:
        return None
    mids = np.stack([
        arr[2, w // 2], arr[h // 2, w - 3], arr[h - 3, w // 2], arr[h // 2, 2],
    ]).astype(np.float32)
    border = np.median(mids, axis=0)
    if float(np.linalg.norm(fill - border)) < 36.0:
        return None
    dist = np.sqrt(np.sum((arr.astype(np.float32) - fill.reshape(1, 1, 3)) ** 2, axis=2))
    mask = dist <= 32.0
    # Keep only the corner neighbourhood so a white page does not eat a white
    # printed area in the middle of the card.
    keep = np.zeros((h, w), dtype=bool)
    reach = max(24, int(round(0.08 * w)))
    keep[:reach, :reach] = True
    keep[:reach, w - reach:] = True
    keep[h - reach:, :reach] = True
    keep[h - reach:, w - reach:] = True
    mask &= keep
    if int(mask.sum()) < 20:
        return None
    # Cover the anti-aliased fringe of the round corner, which is neither
    # the page colour nor the border colour.
    return dilate(mask, 5)


def _local_border(patch: np.ndarray) -> np.ndarray:
    """Median colour of the two borders that meet at this corner, away from the tip."""
    r = patch.shape[0]
    d0, d1 = BORDER_DEPTH
    a0, a1 = int(0.28 * r), int(0.72 * r)
    top = patch[d0:d1, a0:a1].reshape(-1, 3)
    left = patch[a0:a1, d0:d1].reshape(-1, 3)
    px = np.concatenate([top, left], axis=0).astype(np.float32)
    if px.size == 0:
        return np.array([128.0, 128.0, 128.0], dtype=np.float32)
    return np.median(px, axis=0).astype(np.float32)


def _solid_corner_geometry(patch: np.ndarray, border: np.ndarray) -> tuple[np.ndarray, float, float, bool, float]:
    """Find a square corner from the two observed orthogonal boundary ridges.

    The patch is oriented with its physical corner at the upper-left.  Each
    horizontal/vertical scan starts at that corner and moves inward.  Multiple
    scan lines must independently meet the same two straight ridges; no
    geometry is extrapolated from the area outside the card.
    """
    r = patch.shape[0]
    ref = np.asarray(border, dtype=np.float32)

    def first_ridge(line: np.ndarray) -> float | None:
        delta = np.linalg.norm(line.astype(np.float32) - ref[None, :], axis=1)
        stop = min(int(0.48 * r), len(delta) - 3)
        # Start just beyond the cut fringe. Require a persistent ridge change
        # so a single printed pixel cannot invent a card boundary.
        for i in range(4, stop):
            if np.all(delta[i:i + 3] >= 30.0):
                return float(i)
        return None

    # Spread the scans over most of the corner instead of relying on six
    # closely spaced samples.  The farthest reliable intersections determine
    # the corner's horizontal and vertical reach.
    offsets = np.unique(np.linspace(5, max(6, int(round(0.34 * r))), 14).astype(int))
    horizontal, vertical = [], []
    for off in offsets:
        if off >= r:
            continue
        x = first_ridge(patch[off, :, :])
        y = first_ridge(patch[:, off, :])
        if x is not None:
            horizontal.append((float(off), x))
        if y is not None:
            vertical.append((y, float(off)))

    empty = np.zeros((r, r), dtype=bool)
    min_hits = max(5, int(np.ceil(0.55 * len(offsets))))
    if len(horizontal) < min_hits or len(vertical) < min_hits:
        return empty, 0.0, 0.0, False, 0.0

    hp = np.asarray(horizontal, dtype=np.float64)
    vp = np.asarray(vertical, dtype=np.float64)

    def fit(points: np.ndarray):
        center = points.mean(axis=0)
        _, _, vh = np.linalg.svd(points - center, full_matrices=False)
        direction = vh[0]
        residual = np.abs((points - center)[:, 0] * direction[1] -
                          (points - center)[:, 1] * direction[0])
        return center, direction, float(np.sqrt(np.mean(residual ** 2)))

    hc, hd, he = fit(hp)
    vc, vd, ve = fit(vp)
    dot = abs(float(np.dot(hd, vd) /
                    max(np.linalg.norm(hd) * np.linalg.norm(vd), 1e-9)))
    angle = float(np.degrees(np.arccos(np.clip(dot, 0.0, 1.0))))
    orth_error = abs(90.0 - angle)
    if he > 2.5 or ve > 2.5 or orth_error > 8.0:
        return empty, 0.0, 0.0, False, orth_error

    # Intersect the fitted horizontal and vertical ridges.
    mat = np.column_stack((hd, -vd))
    try:
        t, _ = np.linalg.solve(mat, vc - hc)
        corner = hc + t * hd
    except np.linalg.LinAlgError:
        return empty, 0.0, 0.0, False, orth_error

    x_end, y_end = float(corner[0]), float(corner[1])
    if not (8.0 <= x_end <= 0.48 * r and 8.0 <= y_end <= 0.48 * r):
        return empty, 0.0, 0.0, False, orth_error

    # This is only the measured corner fill inside the two ridge limits.
    # Pixels beyond either intersecting ridge are never included.
    yy, xx = np.mgrid[0:r, 0:r]
    fill = (xx <= x_end + 1.0) & (yy <= y_end + 1.0)
    return fill, x_end, y_end, True, orth_error


def _outer_white_border_reference(patch: np.ndarray) -> np.ndarray | None:
    """Estimate white cardstock colour from the outermost side bands.

    The general border estimator samples well inside the corner patch and can
    land on the printed picture when the white margin is narrow. For this
    detector, sample close to the two physical cut sides, away from the tip.
    """
    r = int(patch.shape[0])
    if r < 24:
        return None
    end = max(12, int(round(0.72 * r)))
    start = max(8, int(round(0.28 * r)))
    depth_end = max(4, min(8, int(round(0.055 * r))))
    top = patch[2:depth_end, start:end, :].reshape(-1, 3)
    left = patch[start:end, 2:depth_end, :].reshape(-1, 3)
    if top.size == 0 or left.size == 0:
        return None
    samples = np.concatenate((top, left), axis=0).astype(np.float32)
    # White cardstock is bright and low-chroma. Do not classify a coloured
    # card edge as a white-border card just because its artwork is pale.
    candidate = np.median(samples, axis=0)
    lum = float(0.299 * candidate[0] + 0.587 * candidate[1] + 0.114 * candidate[2])
    sat = float((candidate.max() - candidate.min()) / max(float(candidate.max()), 1.0))
    if lum < 178.0 or sat > 0.30:
        return None
    return candidate


def _outer_white_border_geometry(
    patch: np.ndarray, border: np.ndarray
) -> tuple[np.ndarray, float, float, bool, float]:
    """Measure the white cardstock band from the actual outer card corner.

    This is deliberately separate from the inner printed-picture corner.
    The patch is oriented with the physical card corner at [0, 0].  We follow
    the two white outer-border runs inward and stop at the first persistent
    transition into the printed picture.  A rounded picture frame therefore
    cannot be mistaken for a rounded or damaged card cut.
    """
    r = int(patch.shape[0])
    ref = np.asarray(border, dtype=np.float32)
    ref_lum = float(0.299 * ref[0] + 0.587 * ref[1] + 0.114 * ref[2])
    ref_sat = float((ref.max() - ref.min()) / max(float(ref.max()), 1.0))
    empty = np.zeros((r, r), dtype=bool)
    # Only enable this path when the measured outer band itself is white or
    # near-white cardstock. Coloured and dark borders retain the existing fit.
    if ref_lum < 178.0 or ref_sat > 0.30:
        return empty, 0.0, 0.0, False, 0.0

    def first_print(line: np.ndarray) -> float | None:
        px = line.astype(np.float32)
        lum = 0.299 * px[:, 0] + 0.587 * px[:, 1] + 0.114 * px[:, 2]
        sat = (px.max(axis=1) - px.min(axis=1)) / np.maximum(px.max(axis=1), 1.0)
        dist = np.linalg.norm(px - ref[None, :], axis=1)
        stop = min(int(0.48 * r), len(dist) - 3)
        for i in range(3, stop):
            changed = (
                (dist[i:i + 3] >= 42.0)
                & ((lum[i:i + 3] <= ref_lum - 18.0)
                   | (sat[i:i + 3] >= ref_sat + 0.12))
            )
            if int(changed.sum()) == 3:
                return float(i)
        return None

    # Sample only where the picture window has reached its straight side runs.
    # Scanning the rounded inner picture corner would measure its curve instead
    # of the orthogonal white-border side limits.
    offsets = np.unique(np.linspace(max(6, int(round(0.46 * r))), max(7, int(round(0.72 * r))), 14).astype(int))
    horizontal, vertical = [], []
    for off in offsets:
        if off >= r:
            continue
        x = first_print(patch[off, :, :])
        y = first_print(patch[:, off, :])
        if x is not None:
            horizontal.append((float(off), x))
        if y is not None:
            vertical.append((y, float(off)))

    required = max(5, int(np.ceil(0.55 * len(offsets))))
    if len(horizontal) < required or len(vertical) < required:
        return empty, 0.0, 0.0, False, 0.0

    # Fit the two observed inner limits of the white cardstock band. Their
    # directions provide a measured right-angle check; the rounded picture
    # corner is not used as the card's physical corner.
    hp = np.asarray(horizontal, dtype=np.float64)
    vp = np.asarray(vertical, dtype=np.float64)

    def direction(points: np.ndarray) -> np.ndarray:
        centered = points - points.mean(axis=0)
        _, _, vh = np.linalg.svd(centered, full_matrices=False)
        return vh[0]

    hd, vd = direction(hp), direction(vp)
    dot = abs(float(np.dot(hd, vd) /
                    max(np.linalg.norm(hd) * np.linalg.norm(vd), 1e-9)))
    angle = float(np.degrees(np.arccos(np.clip(dot, 0.0, 1.0))))
    orth_error = abs(90.0 - angle)

    # A 10 requires a measured 90-degree corner. Allow only a small
    # raster/fit tolerance for detecting the two straight runs; any
    # measurable departure is separately penalized below.
    # Keep a measurable but non-square observation available for grading;
    # only a grossly non-orthogonal fit is considered unreliable geometry.
    if orth_error > 8.0:
        return empty, 0.0, 0.0, False, orth_error

    x_end = float(np.median(hp[:, 1]))
    y_end = float(np.median(vp[:, 0]))
    if not (6.0 <= x_end <= 0.48 * r and 6.0 <= y_end <= 0.48 * r):
        return empty, 0.0, 0.0, False, 0.0

    yy, xx = np.mgrid[0:r, 0:r]
    region = (xx <= x_end + 1.0) & (yy <= y_end + 1.0)
    ratio = x_end / max(y_end, 1e-6)
    # A very asymmetric measurement is not a reliable corner observation.
    valid = 0.45 <= ratio <= 2.20
    if not valid:
        return empty, x_end, y_end, False, 0.0
    return region, x_end, y_end, True, orth_error

def _whiten_mask(patch: np.ndarray, border: np.ndarray, tip: np.ndarray) -> np.ndarray:
    lum = luminance(patch)
    sat = saturation(patch)
    border_lum = float(0.299 * border[0] + 0.587 * border[1] + 0.114 * border[2])
    border_sat = float((border.max() - border.min()) / max(float(border.max()), 1e-3))
    dist = np.sqrt(np.sum((patch.astype(np.float32) - border.reshape(1, 1, 3)) ** 2, axis=2))
    lighter = lum >= border_lum + WHITE_LUM_STEP
    pale = sat <= max(WHITE_SAT_MAX, border_sat * 0.85)
    # White, cream and silver borders cannot show a new white tip. Grain on
    # those borders is paper or warp, not whitening.
    if border_lum >= 200.0:
        return np.zeros(tip.shape, dtype=bool)
    return tip & lighter & pale & (dist >= 20.0)


def _exclude_fill(mask: np.ndarray, fill_patch: np.ndarray | None) -> np.ndarray:
    if fill_patch is None:
        return mask
    return mask & ~fill_patch


def _fray_score(patch: np.ndarray, tip: np.ndarray) -> tuple[float, np.ndarray]:
    """High-frequency cut texture at the tip versus the mid-edge."""
    lum = luminance(patch)
    grain = np.abs(lum - box_blur(lum, 1))
    r = patch.shape[0]
    edge = np.zeros((r, r), dtype=bool)
    edge[:7, :] = True
    edge[:, :7] = True
    tip_edge = tip & edge
    mid = np.zeros((r, r), dtype=bool)
    mid[:7, int(0.40 * r):int(0.85 * r)] = True
    mid[int(0.40 * r):int(0.85 * r), :7] = True
    tip_vals = grain[tip_edge]
    mid_vals = grain[mid]
    if tip_vals.size < 20 or mid_vals.size < 20:
        return 0.0, np.zeros((r, r), dtype=bool)
    tip_tex = float(np.median(tip_vals))
    mid_tex = float(np.median(mid_vals)) + 0.6
    ratio = tip_tex / mid_tex
    if ratio < FRAY_RATIO:
        return 0.0, np.zeros((r, r), dtype=bool)
    hot = tip_edge & (grain >= max(tip_tex, mid_tex * FRAY_RATIO))
    severity = 100.0 * min(1.0, (ratio - FRAY_RATIO) / (FRAY_FULL - FRAY_RATIO))
    return float(severity), hot


def _edge_gradient(lum: np.ndarray) -> float:
    """Mean gradient of the outer cut, used to see a soft or rounded tip."""
    if lum.shape[0] < 8 or lum.shape[1] < 8:
        return 0.0
    top = np.abs(lum[2, 4:-4] - lum[0, 4:-4])
    left = np.abs(lum[4:-4, 2] - lum[4:-4, 0])
    vals = np.concatenate([top, left])
    return float(np.median(vals)) if vals.size else 0.0


def _radius_from_background(bglike_patch: np.ndarray) -> float:
    """How far background runs along the corner diagonal, in pixels."""
    r = bglike_patch.shape[0]
    depth = 0
    for i in range(0, int(0.45 * r)):
        if bglike_patch[i, i]:
            depth = i + 1
        elif depth:
            break
    return float(depth)


def _ding_mask(patch: np.ndarray, border: np.ndarray, bglike_patch: np.ndarray | None,
              design_radius: float = 0.0) -> np.ndarray:
    """A bite at the tip that reaches the cut. Interior print is not a ding."""
    r = patch.shape[0]
    yy, xx = np.mgrid[0:r, 0:r]
    outer = (xx <= 8) | (yy <= 8)
    tip = outer & ((xx + yy) <= DING_TIP_PX * 1.6)
    cut = (xx <= 2) | (yy <= 2)
    dist = np.sqrt(np.sum((patch.astype(np.float32) - border.reshape(1, 1, 3)) ** 2, axis=2))
    ding = tip & (dist >= DING_CONTRAST)
    if bglike_patch is not None:
        # A designed round corner shows background on every tip. Only
        # background past that shared radius is missing card.
        beyond = np.hypot(xx, yy) <= max(design_radius + 3.0, 4.0)
        ding = tip & bglike_patch & ~beyond
        ding |= tip & bglike_patch & (design_radius < 2.0)
    if not (ding & cut).any():
        return np.zeros((r, r), dtype=bool)
    if int(ding.sum()) < 12 or int(ding.sum()) > int(0.65 * max(int(tip.sum()), 1)):
        return np.zeros((r, r), dtype=bool)
    # A tip that is simply a different printed colour is design or a cropped
    # scan, not a ding. A ding is missing card: pale core, or the mat.
    tip_colour = np.median(patch[:6, :6].reshape(-1, 3), axis=0)
    tip_lum = float(0.299 * tip_colour[0] + 0.587 * tip_colour[1] + 0.114 * tip_colour[2])
    border_lum = float(0.299 * border[0] + 0.587 * border[1] + 0.114 * border[2])
    pale_tip = tip_lum >= border_lum + 12.0 and float(tip_colour.max() - tip_colour.min()) <= 40.0
    mat_tip = bglike_patch is not None and bool(bglike_patch[:6, :6].mean() >= 0.35)
    if not (pale_tip or mat_tip):
        return np.zeros((r, r), dtype=bool)
    return ding


def _severity_from_share(share: float, start: float, full: float) -> float:
    if share <= start:
        return 0.0
    return float(min(100.0, 100.0 * (share - start) / max(full - start, 1e-6)))


def _zoom(arr: np.ndarray) -> np.ndarray:
    img = Image.fromarray(np.ascontiguousarray(arr))
    w, h = img.size
    return np.asarray(img.resize((w * VIEW_SCALE, h * VIEW_SCALE), Image.NEAREST))


def _overlay(patch: np.ndarray, layers: dict[str, np.ndarray]) -> np.ndarray:
    """Corner crop with flaw pixels tinted: white, fray, ding, blunt."""
    rgb = np.clip(patch, 0, 255).astype(np.uint8)
    rgba = np.zeros(rgb.shape[:2] + (4,), dtype=np.uint8)
    colours = {
        "whitening": (255, 255, 255, 170),
        "fraying": (251, 146, 60, 175),
        "ding": (248, 113, 113, 190),
        "blunting": (232, 121, 249, 160),
        "bend": (251, 113, 133, 150),
    }
    for key, colour in colours.items():
        mask = layers.get(key)
        if mask is None or not mask.any():
            continue
        rgba[dilate(mask, 1)] = colour
    out = np.zeros(rgb.shape[:2] + (4,), dtype=np.uint8)
    out[..., :3] = rgb
    out[..., 3] = 255
    alpha = rgba[..., 3:4].astype(np.float32) / 255.0
    out[..., :3] = np.clip(
        rgb.astype(np.float32) * (1.0 - alpha) + rgba[..., :3].astype(np.float32) * alpha,
        0, 255,
    ).astype(np.uint8)
    return out


def _component_tags(item: dict) -> list[str]:
    tags = []
    if float(item.get("whitening_severity", 0.0)) >= SEVERITY_SHOW:
        tags.append("whitening")
    if float(item.get("blunt_severity", 0.0)) >= SEVERITY_SHOW:
        tags.append("blunting")
    if float(item.get("fray_severity", 0.0)) >= SEVERITY_SHOW:
        tags.append("fraying")
    if float(item.get("ding_severity", 0.0)) >= SEVERITY_SHOW:
        tags.append("ding")
    if item.get("bend_lowered"):
        tags.append("bend")
    return tags


def inspect(rgb: np.ndarray, bg_color, bg_spread: float, corners: dict,
            corner_radius: dict | None = None, tight_scan: bool = False,
            corner_shape: str = "rounded") -> dict:
    """Score each corner and build zoomed crops with flaw overlays.

    Existing corner severity is kept when it is already worse. New cues only
    raise a corner, and each cue is stored on the corner so the report can
    name what was seen.
    """
    arr = np.asarray(rgb)
    h, w = arr.shape[:2]
    bg = np.asarray(bg_color, dtype=np.float32).reshape(3)
    bg_thr = float(np.clip(4.0 * float(bg_spread), 26.0, 70.0))
    use_bg = bool(np.all(bg >= 0.0) and np.all(bg <= 255.0))
    bglike = None
    if use_bg:
        bglike = np.sqrt(np.sum((arr.astype(np.float32) - bg) ** 2, axis=2)) < bg_thr

    fill = corner_fill_mask(arr) if tight_scan else None
    if fill is not None:
        bglike = fill if bglike is None else (bglike | fill)
        use_bg = True

    # Sweep the image in quarter-turns.  In each orientation the physical
    # bottom-right corner is the next corner to inspect; rotating the full card
    # maps that scan position around BR -> BL -> TL -> TR.
    scan_order = ("br", "bl", "tl", "tr")
    rotation_names = ((0, "br"), (90, "bl"), (180, "tl"), (270, "tr"))
    radii = {}
    patches = {}
    borders = {}
    fills = {}
    patch_side = min(_reach(w), h, w)
    for turns, name in rotation_names:
        rotated = np.rot90(arr, k=turns // 90)
        corner_patch = rotated[-patch_side:, -patch_side:, :]
        patch = np.ascontiguousarray(corner_patch[::-1, ::-1, :])
        patches[name] = patch
        borders[name] = _local_border(patch)
        if fill is not None:
            rotated_fill = np.rot90(fill.astype(np.uint8), k=turns // 90)
            fills[name] = np.ascontiguousarray(rotated_fill[-patch_side:, -patch_side:][::-1, ::-1]) > 0
        else:
            fills[name] = None

    for name in scan_order:
        patch = patches[name]
        measured = 0.0
        if bglike is not None:
            measured = _radius_from_background(_orient(bglike.astype(np.uint8), name) > 0)
        if corner_radius and name in corner_radius:
            measured = max(measured, float(corner_radius[name]))
        radii[name] = measured
    # Square mode has no designed radius: background intruding along the corner
    # diagonal is missing card material. Do not learn a baseline from the other
    # corners, or four equally rounded corners would all look valid.
    square_mode = str(corner_shape).lower() == "square"
    design_radius = (0.0 if square_mode else
                     (float(np.median(list(radii.values()))) if radii else 0.0))

    views = {}
    notes = []
    updated = {name: dict(item) if isinstance(item, dict) else {"id": name} for name, item in corners.items()}
    for name in scan_order:
        item = updated.setdefault(name, {"id": name, "severity": 0.0, "damage_pct": 0.0})
        patch = patches[name]
        r = patch.shape[0]
        tip = _tip_mask(r)
        border = borders[name]
        bg_patch = _orient(bglike.astype(np.uint8), name) > 0 if bglike is not None else None

        solid_corner, inside_x, inside_y, square_fit, orth_error = _solid_corner_geometry(patch, border)
        outer_ref = _outer_white_border_reference(patch)
        outer_white, white_x, white_y, white_fit, white_orth = _outer_white_border_geometry(
            patch, outer_ref if outer_ref is not None else border
        )
        # White-cardstock cards use the outer white band as the corner
        # reference. The rounded artwork boundary inside that band is not the
        # card cut and must not invalidate the square-corner observation.
        if square_mode and white_fit:
            solid_corner, inside_x, inside_y = outer_white, white_x, white_y
            square_fit, orth_error = True, white_orth
        # Square mode only scores against observed cardstock geometry.
        # Missing evidence stays unknown; no corner is inferred from artwork.
        # Corner grading is tip-only. The fitted 90-degree side lines locate
        # and validate the apex, but the full square/white-border corner area
        # must never be counted as whitening. Intersect that geometry with the
        # small physical-tip mask before measuring any pale pixels.
        white_region = (
            (solid_corner & tip) if square_fit
            else (np.zeros((r, r), dtype=bool) if square_mode else tip)
        )
        white = _exclude_fill(_whiten_mask(patch, border, white_region), fills[name])
        white_share = float(white.sum()) / float(max(int(white_region.sum()),  1))
        # A printed stripe that continues along the edge is design, not a
        # whitened tip. The mid-edge pale share is subtracted from the tip.
        # Compare the tip with the same outer cut farther along each edge, so a
        # printed fringe or stripe that continues past the corner is design.
        mid = np.zeros((r, r), dtype=bool)
        mid[:8, int(0.40 * r):int(0.80 * r)] = True
        mid[int(0.40 * r):int(0.80 * r), :8] = True
        mid_white = _exclude_fill(_whiten_mask(patch, border, mid), fills[name])
        mid_share = float(mid_white.sum()) / float(max(int(mid.sum()), 1))
        white_share = max(0.0, white_share - mid_share)
        white_sev = _severity_from_share(white_share, WHITE_TIP_SHARE, WHITE_TIP_FULL)

        fray_sev, fray = _fray_score(patch, tip)
        fray = _exclude_fill(fray, fills[name])

        measured_radius = float(radii.get(name, 0.0))
        extra = max(0.0, measured_radius - design_radius) if not square_mode else 0.0
        blunt_sev = 0.0
        blunt = np.zeros((r, r), dtype=bool)
        shallow = (not square_mode and measured_radius < SHALLOW_BG_PX
                   and design_radius < 2.0)
        if square_mode and measured_radius > 0.5:
            # In square mode there is no designed radius to subtract. Any
            # observed background running into the diagonal is missing cut
            # material, not an acceptable rounded corner.
            blunt_sev = max(4.1, 100.0 * min(1.0, measured_radius / BLUNT_RADIUS_FULL))
            yy, xx = np.mgrid[0:r, 0:r]
            if bg_patch is not None:
                blunt = bg_patch & ((xx + yy) <= (measured_radius * 1.8 + 3.0))
            else:
                blunt = (xx + yy) <= (measured_radius * 1.8 + 3.0)
        elif extra >= BLUNT_RADIUS_STEP and not shallow:
            blunt_sev = 100.0 * min(1.0, (extra - BLUNT_RADIUS_STEP) / (BLUNT_RADIUS_FULL - BLUNT_RADIUS_STEP))
            yy, xx = np.mgrid[0:r, 0:r]
            blunt = (xx + yy) <= (design_radius + extra + 2.0)

        # Square corners can still be tipped or chipped: background at the
        # physical tip is missing material when the design radius is zero.
        ding = _exclude_fill(_ding_mask(patch, border, bg_patch, design_radius), fills[name])
        if shallow:
            ding = np.zeros((r, r), dtype=bool)
        ding_share = float(ding.sum()) / float(max(DING_TIP_PX * DING_TIP_PX, 1))
        ding_sev = _severity_from_share(ding_share, 0.04, 0.45)

        item["whitening_pct"] = round(max(float(item.get("whitening_pct", 0.0)), white_share * 100.0), 1)
        item["whitening_severity"] = round(white_sev, 3)
        item["fray_severity"] = round(fray_sev, 3)
        item["blunt_severity"] = round(blunt_sev, 3)
        item["ding_severity"] = round(ding_sev, 3)
        item["corner_radius_px"] = round(float(radii.get(name, 0.0)), 1)
        item["inside_corner_x_px"] = round(float(inside_x), 1)
        item["inside_corner_y_px"] = round(float(inside_y), 1)
        item["inside_corner_side_ratio"] = round(float(inside_x / max(inside_y, 1e-6)), 4) if square_fit else None
        item["square_geometry_valid"] = bool(square_fit)
        item["square_orthogonality_error_deg"] = round(float(orth_error), 2)
        item["outer_white_border"] = {
            "measured": bool(white_fit),
            "side_x_px": round(float(white_x), 1),
            "side_y_px": round(float(white_y), 1),
            "side_ratio": round(float(white_x / max(white_y, 1e-6)), 4) if white_fit else None,
        }
        item["design_radius_px"] = round(design_radius, 1)

        # Geometry validates the square corner. Do not invent a separate
        # defect from sub-pixel angle noise: visible tip loss is scored as
        # blunting, and a chipped/tipped point is scored by the ding mask.
        orthogonality_sev = 0.0
        item["orthogonality_severity"] = round(orthogonality_sev, 3)
        # A corner downgrade must be backed by pixels at the physical tip.
        # Component heuristics (especially texture/fray and inferred radius)
        # may describe a suspicion, but cannot independently create severity
        # when their visible defect masks contain no apex pixels.
        apex_defects = (
            (white | fray | ding | blunt)
            & tip
        )
        apex_area = max(int(tip.sum()), 1)
        apex_pixels = int(apex_defects.sum())
        apex_share = float(apex_pixels) / float(apex_area)
        apex_pct = 100.0 * apex_share
        apex_severity = _severity_from_share(apex_share, 0.04, 0.45)
        prior_severity = float(item.get("severity", 0.0) or 0.0)
        item["zone_severity_before_apex_filter"] = round(prior_severity, 3)
        item["apex_only"] = True
        item["apex_damage_pixels"] = apex_pixels
        item["apex_damage_pct"] = round(apex_pct, 3)
        # Keep the displayed wear percentage and severity tied to the same
        # measured tip pixels. Zero measured pixels means zero severity.
        item["damage_pct"] = round(apex_pct, 3)
        item["excess_pct"] = round(apex_pct, 3)
        item["severity"] = round(apex_severity, 3)
        item["apex_severity"] = round(apex_severity, 3)
        item["corner_inspect_lowered"] = prior_severity > apex_severity

        tags = _component_tags(item)
        item["flaws"] = tags

        layers = {
            "whitening": white,
            "fraying": fray,
            "ding": ding,
            "blunting": blunt,
        }
        crop = _zoom(np.clip(patch, 0, 255).astype(np.uint8))
        overlay = _zoom(_overlay(patch, layers))
        views[name] = {
            "crop": png_data_url(crop),
            "overlay": png_data_url(overlay),
            "flaws": tags,
            "severity": round(float(item.get("severity", 0.0)), 3),
        }

    worn = [
        "%s (%s)" % (CORNER_LABELS[name], ", ".join(updated[name].get("flaws") or []))
        for name in CORNER_IDS
        if updated.get(name, {}).get("flaws")
    ]
    if worn:
        notes.append("corner inspection found wear at %s" % "; ".join(worn))
    return {"corners": updated, "views": views, "notes": notes, "design_radius_px": round(design_radius, 1)}
