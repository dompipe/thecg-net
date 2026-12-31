"""Card outline detection and inner-frame estimation (numpy only)."""

from __future__ import annotations

import numpy as np

from .imaging import box_blur, clip01, erode, label_mask, resize_rgb
from .geometry import (
    CARD_ASPECT,
    RECTIFIED_WIDTH as _RECTIFIED_WIDTH,
    box_corners_ok,
    corner_angles,
    fit_line,
    is_convex,
    line_intersect,
    order_quad,
    polygon_area,
    point_line_distance,
    sample_bilinear,
    side_lengths,
)

# Working resolution and geometry guards.
DETECT_SIDE = 1400             # px, long side of the detector thumbnail
MIN_PHOTO_SIDE = 80            # px, smaller photos cannot be graded
MIN_QUAD_SIDE = 40.0           # px, shortest acceptable outline side in the detector
MIN_QUAD_AREA_FRAC = 0.05      # share of the photo an outline must cover
OUTER_BOUNDARY_MARGIN_PX = 5.0  # px at source scale kept outside the edge line
MIN_RECTIFIED_OUTSIDE_PX = 10.0  # rectified px kept outside the edge line
OUTLINE_EDGE_BAND_PX = 40.0    # full width of the edge-search band, source px
RECTIFIED_WIDTH = float(_RECTIFIED_WIDTH)
RECTIFIED_HEIGHT = RECTIFIED_WIDTH * CARD_ASPECT

# Right-angle rotation search. Rotating the gradient image and summing along the
# rotated axes turns each straight edge into one tall spike. The outermost
# rectangle that measures like a card wins, so a printed inner frame cannot win
# over the card edge.
ROT_WORK = 520                 # px, long side of the rotation-search thumbnail
ROT_ANGLE_LIMIT_DEG = 10.0     # search covers +/- this rotation
ROT_ANGLE_STEP_DEG = 0.5
ROT_ANGLES = np.arange(-ROT_ANGLE_LIMIT_DEG, ROT_ANGLE_LIMIT_DEG + 1e-3, ROT_ANGLE_STEP_DEG)
RECT_ASPECT_TOL = 0.10         # allowed aspect error of a profile rectangle
RECT_MIN_SEP_FRAC = 0.25       # shortest allowed side as a share of the profile
RECT_SUPPORT_FRAC = 0.02       # peak floor relative to the strongest peak


class DetectionError(ValueError):
    pass


# ---------------------------------------------------------------------------
# outline
# ---------------------------------------------------------------------------

def _mask_topology(fg: np.ndarray) -> np.ndarray:
    """Fill background-coloured holes and keep the largest component."""
    h, w = fg.shape
    ds = max(1, int(np.ceil(max(h, w) / 360.0)))
    small = fg[::ds, ::ds]
    if small.size == 0:
        return fg

    labels, _ = label_mask(~small)
    border = np.concatenate([labels[0], labels[-1], labels[:, 0], labels[:, -1]])
    border_labels = np.unique(border)
    border_labels = border_labels[border_labels != 0]
    if border_labels.size:
        bg_small = np.isin(labels, border_labels)
    else:
        bg_small = np.zeros_like(small)
    filled_small = ~bg_small

    labels2, stats2 = label_mask(filled_small)
    if not stats2:
        return fg
    best = max(stats2, key=lambda s: s["area"])
    keep_small = labels2 == best["label"]

    ys = np.minimum((np.arange(h) / ds).astype(np.int32), keep_small.shape[0] - 1)
    xs = np.minimum((np.arange(w) / ds).astype(np.int32), keep_small.shape[1] - 1)
    keep = keep_small[ys][:, xs]
    return fg & keep


def _initial_quad(fg: np.ndarray) -> np.ndarray:
    ys, xs = np.nonzero(fg)
    s = xs + ys
    d = xs - ys
    pts = np.array(
        [
            [xs[np.argmin(s)], ys[np.argmin(s)]],
            [xs[np.argmax(d)], ys[np.argmax(d)]],
            [xs[np.argmax(s)], ys[np.argmax(s)]],
            [xs[np.argmin(d)], ys[np.argmin(d)]],
        ],
        dtype=np.float64,
    )
    return order_quad(pts)


MASK_EDGE_TRIM_MIN_PX = 8.0    # skip sides shorter than this in the mask fit
MASK_EDGE_SAMPLE_MARGIN_PX = 22.0  # boundary points further than this from a side are ignored
MASK_EDGE_MIN_POINTS = 25      # samples needed before fitting an edge
MASK_EDGE_ITERATIONS = 3
MASK_REFINE_SHIFT_PX = 0.25    # stop iterating when corners move less


def _refine_quad(fg: np.ndarray, quad: np.ndarray) -> tuple[np.ndarray, float, float]:
    """Fit the four border lines to the mask boundary and intersect them."""
    boundary = fg & ~erode(fg, 1)
    by, bx = np.nonzero(boundary)
    pts = np.column_stack([bx, by]).astype(np.float64)
    if pts.shape[0] < 40:
        return quad, 0.0, 0.0

    cur = quad
    rms = 0.0
    inlier_ratio = 0.0
    for _ in range(MASK_EDGE_ITERATIONS):
        fitted = [_fit_mask_edge(pts, cur[i], cur[(i + 1) % 4]) for i in range(4)]
        lines = [item[0] if item else None for item in fitted]
        if any(line is None for line in lines):
            break
        candidates = sum(item[1] for item in fitted)
        inliers_all = sum(item[2] for item in fitted)
        residual_all = [item[3] for item in fitted]
        new_quad = _cross_lines(lines)
        if new_quad is None:
            break
        shift = float(np.max(np.linalg.norm(new_quad - cur, axis=1)))
        cur = new_quad
        if residual_all:
            rms = float(np.sqrt(np.mean(np.concatenate(residual_all) ** 2)))
        inlier_ratio = inliers_all / float(max(candidates, 1))
        if shift < MASK_REFINE_SHIFT_PX:
            break
    return cur, rms, inlier_ratio


def _fit_mask_edge(pts: np.ndarray, p0: np.ndarray, p1: np.ndarray):
    """Fit one side line to mask-boundary points near the segment p0-p1."""
    edge = p1 - p0
    length = float(np.linalg.norm(edge))
    if length < MASK_EDGE_TRIM_MIN_PX:
        return None
    u = edge / length
    t = (pts - p0) @ u
    n = np.array([-u[1], u[0]])
    dist = (pts - p0) @ n
    sel = (t > 0.12 * length) & (t < 0.88 * length) & (np.abs(dist) < MASK_EDGE_SAMPLE_MARGIN_PX)
    sel_pts = pts[sel]
    if sel_pts.shape[0] < MASK_EDGE_MIN_POINTS:
        return None
    c, d = fit_line(sel_pts)
    for _trim in range(2):
        r = point_line_distance(sel_pts, c, d)
        med = np.median(r)
        mad = np.median(np.abs(r - med)) * 1.4826
        keep = np.abs(r - med) < max(2.0, 2.5 * mad)
        if keep.all() or keep.sum() < 20:
            break
        sel_pts = sel_pts[keep]
        c, d = fit_line(sel_pts)
    r = np.abs(point_line_distance(sel_pts, c, d))
    return (c, d), int(sel_pts.shape[0]), int((r < 2.5).sum()), r


def _cross_lines(lines, validate: bool = False) -> np.ndarray | None:
    """Ordered quad from four (point, direction) lines, or None if degenerate."""
    corners = []
    for i in range(4):
        prev = lines[(i + 3) % 4]
        point = line_intersect(prev[0], prev[1], lines[i][0], lines[i][1])
        if point is None or not np.isfinite(point).all():
            return None
        corners.append(point)
    quad = order_quad(np.asarray(corners, dtype=np.float64))
    if validate and (not is_convex(quad) or polygon_area(quad) <= 0.0):
        return None
    return quad


def _trim_line_fit(points: np.ndarray, min_keep: int, keep_on_small: bool = False):
    """Fit a line with up to three MAD trimming passes.

    Returns ``(centroid, direction, keep)``. With ``keep_on_small`` a pass that
    leaves fewer than ``min_keep`` points stops the loop on the previous fit;
    otherwise the fit fails (None).
    """
    c, d = fit_line(points)
    keep = np.ones(points.shape[0], dtype=bool)
    for _ in range(3):
        residual = np.abs(point_line_distance(points, c, d))
        med = float(np.median(residual[keep]))
        mad = float(np.median(np.abs(residual[keep] - med)) * 1.4826)
        nxt = residual <= max(1.25, med + 2.5 * mad)
        if int(nxt.sum()) < min_keep:
            if keep_on_small:
                break
            return None
        if np.array_equal(nxt, keep):
            break
        keep = nxt
        c, d = fit_line(points[keep])
    return c, d, keep


def _gray(rgb: np.ndarray) -> np.ndarray:
    f = np.asarray(rgb, dtype=np.float32)
    return 0.299 * f[..., 0] + 0.587 * f[..., 1] + 0.114 * f[..., 2]


def _gradients(gray: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    gx = np.zeros_like(gray, dtype=np.float32)
    gy = np.zeros_like(gray, dtype=np.float32)
    gx[:, 1:-1] = (gray[:, 2:] - gray[:, :-2]) * 0.5
    gy[1:-1, :] = (gray[2:, :] - gray[:-2, :]) * 0.5
    return gx, gy


def _rgb_step_contrast(image, x: np.ndarray, y: np.ndarray,
                       nx: float, ny: float, reach: float = 1.5) -> np.ndarray:
    """RGB distance across an edge, sampled from the outside toward the card.

    The inward sample is always on the positive normal side. Euclidean RGB
    distance makes a same-luminance hue change just as detectable as black to
    white, without assuming the card must be lighter or darker than its mat.
    ``image`` can be an array or a sampling function.
    """
    if callable(image):
        outside = image(x - nx * reach, y - ny * reach)
        inside = image(x + nx * reach, y + ny * reach)
    else:
        outside = sample_bilinear(image, x - nx * reach, y - ny * reach)
        inside = sample_bilinear(image, x + nx * reach, y + ny * reach)
    return np.sqrt(np.sum((inside - outside) ** 2, axis=-1))


def _rotation_setup(gray: np.ndarray):
    """Pixel-centre grids and gradients shared by every angle of one sweep."""
    h, w = gray.shape
    ys, xs = np.mgrid[0:h, 0:w]
    xs = xs.astype(np.float32) + 0.5
    ys = ys.astype(np.float32) + 0.5
    gx, gy = _gradients(gray)
    return xs, ys, gx, gy


def _rotation_profiles(gray: np.ndarray, theta: float, setup=None):
    """Edge strength binned along the two axes of a card rotated by theta."""
    xs, ys, gx, gy = _rotation_setup(gray) if setup is None else setup
    a = np.deg2rad(theta)
    c, s = float(np.cos(a)), float(np.sin(a))
    u = xs * c + ys * s
    v = -xs * s + ys * c
    u_min = float(u.min())
    v_min = float(v.min())
    ui = np.rint(u - u_min).astype(np.int32)
    vi = np.rint(v - v_min).astype(np.int32)

    # an edge perpendicular to u carries its whole gradient along u, so a line
    # lands in one bin and a diagonal smears across many
    along_u = np.abs(gx * c + gy * s)
    along_v = np.abs(gy * c - gx * s)
    n = int(max(ui.max(), vi.max())) + 2
    U = np.bincount(ui.ravel(), weights=along_u.ravel(), minlength=n).astype(np.float32)
    V = np.bincount(vi.ravel(), weights=along_v.ravel(), minlength=n).astype(np.float32)
    return box_blur(U, 1), box_blur(V, 1), u_min, v_min


def _profile_peaks(profile: np.ndarray, limit: int = 8) -> list[tuple[float, float]]:
    """Local maxima of an edge profile as (strength, sub-bin position)."""
    n = len(profile)
    found = []
    for i in range(1, n - 1):
        if profile[i] >= profile[i - 1] and profile[i] >= profile[i + 1] and profile[i] > 0:
            found.append((float(profile[i]), i))
    if not found:
        return []
    found.sort(reverse=True)
    floor = found[0][0] * RECT_SUPPORT_FRAC
    out = []
    for strength, i in found:
        if strength < floor:
            break
        lo = float(profile[max(i - 1, 0)])
        mid = float(profile[i])
        hi = float(profile[min(i + 1, n - 1)])
        den = lo - 2.0 * mid + hi
        shift = 0.5 * (lo - hi) / den if abs(den) > 1e-6 else 0.0
        out.append((strength, float(i) + float(np.clip(shift, -0.5, 0.5))))
        if len(out) >= limit:
            break
    return out


def _rect_quad(theta: float, ua: float, ub: float, va: float, vb: float,
               u_min: float, v_min: float) -> np.ndarray:
    """The four crossings of two u lines and two v lines, as a quad."""
    a = np.deg2rad(theta)
    c, s = float(np.cos(a)), float(np.sin(a))
    corners = []
    for uu in (ua, ub):
        for vv in (va, vb):
            p = uu + u_min - 0.5 * (c + s)
            q = vv + v_min - 0.5 * (c - s)
            corners.append([c * p - s * q, s * p + c * q])
    return order_quad(np.array(corners, dtype=np.float64))


def _best_rectangle_in_profiles(U, V, theta, u_min, v_min):
    """Outermost right-angled rectangle whose four sides are real edges."""
    pu = _profile_peaks(U)
    pv = _profile_peaks(V)
    if len(pu) < 2 or len(pv) < 2:
        return None
    best = None
    for i in range(len(pu)):
        for j in range(i + 1, len(pu)):
            (sa, ua), (sb, ub) = pu[i], pu[j]
            width = ub - ua
            if width < RECT_MIN_SEP_FRAC * len(U):
                continue
            for m in range(len(pv)):
                for n in range(m + 1, len(pv)):
                    (sc, va), (sd, vb) = pv[m], pv[n]
                    height = vb - va
                    if height < RECT_MIN_SEP_FRAC * len(V):
                        continue
                    aspect = height / max(width, 1e-6)
                    err = abs(aspect - CARD_ASPECT) / CARD_ASPECT
                    if err > RECT_ASPECT_TOL:
                        continue
                    # A card is the outermost rectangle that still measures like
                    # a card. The printed area is a rectangle too, often a
                    # stronger one, and preferring strength is what cut the
                    # border off on a scan whose edge was almost invisible.
                    support = min(sa, sb, sc, sd)
                    score = width * height * (1.0 - 0.8 * err) * float(np.sqrt(support))
                    if best is None or score > best[0]:
                        best = (score, ua, ub, va, vb, support, err)
    if best is None:
        return None
    _, ua, ub, va, vb, support, err = best
    strongest = max(float(U.max()), float(V.max()), 1e-6)
    return {
        "quad": _rect_quad(theta, ua, ub, va, vb, u_min, v_min),
        "angle": float(theta),
        "support": float(support) / strongest,
        "aspect_error": float(err),
    }


def _quad_in_bounds(quad, h: int, w: int, margin: float = 2.0) -> bool:
    """True when all four corners lie inside the photo."""
    p = np.asarray(quad, dtype=np.float64)
    if not np.isfinite(p).all():
        return False
    return bool(
        (p[:, 0] >= -margin).all()
        and (p[:, 0] <= w - 1 + margin).all()
        and (p[:, 1] >= -margin).all()
        and (p[:, 1] <= h - 1 + margin).all()
    )


def _quad_usable(quad, h: int, w: int) -> bool:
    """Big enough, convex, square-cornered, and not covering too little of the photo."""
    p = np.asarray(quad, dtype=np.float64)
    if p.shape != (4, 2) or not np.isfinite(p).all():
        return False
    if not is_convex(p) or not box_corners_ok(p):
        return False
    lengths = side_lengths(p)
    if lengths.min() < MIN_QUAD_SIDE:
        return False
    return polygon_area(p) / float(max(h * w, 1)) >= MIN_QUAD_AREA_FRAC


def _aspect(quad) -> float:
    """Height over width of a quad, the measure a card is known by."""
    lengths = side_lengths(np.asarray(quad, dtype=np.float64))
    width = float((lengths[0] + lengths[2]) * 0.5)
    height = float((lengths[1] + lengths[3]) * 0.5)
    return height / max(width, 1e-9)


def _contains(outer, inner, margin: float = 2.0) -> bool:
    """True when every corner of ``inner`` lies inside ``outer``."""
    o = np.asarray(outer, dtype=np.float64)
    for p in np.asarray(inner, dtype=np.float64):
        for i in range(4):
            a = o[i]
            b = o[(i + 1) % 4]
            d = b - a
            length = float(np.linalg.norm(d))
            if length < 1e-9:
                return False
            normal = np.array([-d[1], d[0]]) / length
            if float((p - a) @ normal) < margin:
                return False
    return True


def _right_angle_error(quad) -> float:
    """Worst |cos| between adjacent sides; 0 is a perfect right angle."""
    p = np.asarray(quad, dtype=np.float64)
    worst = 0.0
    for i in range(4):
        a = p[i] - p[(i + 1) % 4]
        b = p[(i + 2) % 4] - p[(i + 1) % 4]
        den = float(np.linalg.norm(a) * np.linalg.norm(b))
        if den < 1e-9:
            return 1.0
        worst = max(worst, abs(float(a @ b)) / den)
    return worst


def expand_quad(quad: np.ndarray, margin: float, h: int | None = None, w: int | None = None) -> np.ndarray:
    """Move each edge outward by ``margin`` pixels and recross the corners."""
    p = order_quad(np.asarray(quad, dtype=np.float64).reshape(4, 2))
    centre = p.mean(axis=0)
    lines = []
    for i in range(4):
        start = p[i]
        edge = p[(i + 1) % 4] - start
        length = float(np.linalg.norm(edge))
        if length < 1e-9:
            return p
        normal = np.array([edge[1], -edge[0]], dtype=np.float64) / length
        midpoint = (start + p[(i + 1) % 4]) * 0.5
        if float((centre - midpoint) @ normal) > 0:
            normal = -normal
        lines.append((start + margin * normal, edge))

    expanded = []
    for i in range(4):
        point = line_intersect(*lines[(i - 1) % 4], *lines[i])
        if point is None:
            return p
        expanded.append(point)
    expanded = order_quad(np.asarray(expanded, dtype=np.float64))
    if h is not None and w is not None:
        expanded[:, 0] = np.clip(expanded[:, 0], 0, w - 1)
        expanded[:, 1] = np.clip(expanded[:, 1], 0, h - 1)
    return expanded


def _blur1_sampler(rgb: np.ndarray):
    """Bilinear sampler for a radius-1 box blur of ``rgb``, with no full copy.

    The edge-band tools read a few thousand points along the outline. Blurring
    the whole 24 MP RGB photo in float32 first made a single check hold several
    hundred megabytes; this computes the same 3x3 mean only at the sampled
    points, straight from the uint8 pixels.
    """
    arr = np.asarray(rgb)
    h, w = arr.shape[:2]

    def sampler(x, y):
        xs = np.clip(np.asarray(x, dtype=np.float32) - 0.5, 0.0, w - 1.001)
        ys = np.clip(np.asarray(y, dtype=np.float32) - 0.5, 0.0, h - 1.001)
        x0 = xs.astype(np.int32)
        y0 = ys.astype(np.int32)
        x1 = np.minimum(x0 + 1, w - 1)
        y1 = np.minimum(y0 + 1, h - 1)
        fx = (xs - x0)[..., None]
        fy = (ys - y0)[..., None]

        # All four bilinear corners of every sample are blurred in one batch.
        # Each tap still sums in the same order as before, so values match.
        yy = np.stack((y0, y0, y1, y1), axis=0)
        xx = np.stack((x0, x1, x0, x1), axis=0)
        yf = yy.ravel()
        xf = xx.ravel()
        left = np.clip(xf - 1, 0, w - 1)
        right = np.clip(xf + 1, 0, w - 1)
        total = np.zeros((yf.size, 3), dtype=np.float32)
        for dy in (-1, 0, 1):
            row = np.clip(yf + dy, 0, h - 1)
            total += arr[row, left]
            total += arr[row, xf]
            total += arr[row, right]
        total *= (1.0 / 9.0)
        total = total.reshape(yy.shape + (3,))
        top = total[0] * (1.0 - fx) + total[1] * fx
        bot = total[2] * (1.0 - fx) + total[3] * fx
        return top * (1.0 - fy) + bot * fy

    return sampler


OUTLINE_SIDE_MIN = 24.0         # px, sides shorter than this are not refined
OUTLINE_SIDE_SAMPLES = 100      # cross-sections per side
OUTLINE_SIDE_MIN_POINTS = 55    # samples required to support an edge
OUTLINE_SIDE_STEP = 0.5         # px between band samples
OUTLINE_SIDE_STRENGTH = 3.0     # minimum colour step that counts
OUTLINE_SIDE_SPAN = 0.68        # share of a side the fitted edge must cover
OUTLINE_SIDE_MAX_RMS = 2.5      # px, maximum fitted line residual


def _refine_rectangle(rgb: np.ndarray, quad: np.ndarray, half: float = OUTLINE_EDGE_BAND_PX / 2) -> np.ndarray:
    """Fit long straight edges inside the band around each side and recross them."""
    image = _blur1_sampler(rgb)
    centre = quad.mean(axis=0)
    lines = []
    for i in range(4):
        fitted = _fit_outline_side(image, quad[i], quad[(i + 1) % 4], centre, half)
        if fitted is None:
            return quad
        lines.append(fitted)
    refined = _cross_lines(lines, validate=True)
    if refined is None:
        return quad
    if float(np.max(np.linalg.norm(refined - order_quad(quad), axis=1))) > half + 4.0:
        return quad
    return refined


def _fit_outline_side(image, p0: np.ndarray, p1: np.ndarray, centre: np.ndarray, half: float):
    """Fit one side inside a +/-half band; None when no long edge is found."""
    edge = p1 - p0
    length = float(np.linalg.norm(edge))
    if length < OUTLINE_SIDE_MIN:
        return None
    u = edge / length
    n = np.array([-u[1], u[0]])
    if float((centre - (p0 + edge * 0.5)) @ n) > 0:
        n = -n
    offsets = np.arange(-half, half + 1e-6, OUTLINE_SIDE_STEP)
    ts = np.linspace(0.045, 0.955, OUTLINE_SIDE_SAMPLES) * length
    xs = (p0[0] + u[0] * ts[:, None]) + offsets[None, :] * n[0]
    ys = (p0[1] + u[1] * ts[:, None]) + offsets[None, :] * n[1]
    contrast = _rgb_step_contrast(image, xs, ys, n[0], n[1])
    best = np.argmax(contrast, axis=1)
    strengths = contrast[np.arange(ts.size), best]
    valid = strengths > OUTLINE_SIDE_STRENGTH
    if int(valid.sum()) < OUTLINE_SIDE_MIN_POINTS:
        return None
    cut = max(0.5, 0.35 * float(np.median(strengths[valid])))
    keep_points = valid & (strengths >= cut)
    arr = p0 + ts[keep_points, None] * u + offsets[best[keep_points], None] * n
    if arr.shape[0] < OUTLINE_SIDE_MIN_POINTS:
        return None
    trimmed = _trim_line_fit(arr, OUTLINE_SIDE_MIN_POINTS)
    if trimmed is None:
        return None
    c, d, keep = trimmed
    supported = arr[keep]
    along = (supported - p0) @ u
    if float(np.ptp(along)) < OUTLINE_SIDE_SPAN * length:
        return None
    if float(np.sqrt(np.mean(point_line_distance(supported, c, d) ** 2))) > OUTLINE_SIDE_MAX_RMS:
        return None
    return c, d


def inspect_outline_edges(rgb: np.ndarray, quad: np.ndarray, band: float = OUTLINE_EDGE_BAND_PX) -> dict:
    """Live per-side straight edge fits for an outline; found only on long edges."""
    image = _blur1_sampler(rgb)
    q = order_quad(np.asarray(quad, dtype=np.float64))
    centre = q.mean(axis=0)
    h, w = np.asarray(rgb).shape[:2]
    band = float(band)
    offsets = np.arange(-band / 2, band / 2 + 1e-6, 0.5)
    names = ("top", "right", "bottom", "left")
    result = {}
    for i, name in enumerate(names):
        p0 = q[i]
        edge = q[(i + 1) % 4] - p0
        length = float(np.linalg.norm(edge))
        empty = {"found": False, "points": []}
        if length < 24.0:
            result[name] = empty
            continue
        u = edge / length
        n = np.array([-u[1], u[0]])
        if float((centre - (p0 + edge * 0.5)) @ n) > 0:
            n = -n
        ts = np.linspace(0.045, 0.955, 100) * length
        pts, strengths = [], []
        for t in ts:
            qpoint = p0 + u * t
            xs = qpoint[0] + offsets * n[0]
            ys = qpoint[1] + offsets * n[1]
            contrast = _rgb_step_contrast(image, xs, ys, n[0], n[1])
            k = int(np.argmax(contrast))
            if contrast[k] > 3.0:
                pts.append(qpoint + offsets[k] * n)
                strengths.append(float(contrast[k]))
        if len(pts) < 55:
            result[name] = empty
            continue
        cut = max(0.5, 0.35 * float(np.median(strengths)))
        arr = np.asarray([p for p, strength in zip(pts, strengths) if strength >= cut])
        if arr.shape[0] < 55:
            result[name] = empty
            continue
        c, d, keep = _trim_line_fit(arr, OUTLINE_SIDE_MIN_POINTS, keep_on_small=True)
        supported = arr[keep]
        along = (supported - p0) @ u
        found = (
            float(np.ptp(along)) >= OUTLINE_SIDE_SPAN * length
            and float(np.sqrt(np.mean(point_line_distance(supported, c, d) ** 2))) <= OUTLINE_SIDE_MAX_RMS
        )
        if not found:
            result[name] = empty
            continue
        along_fit = (supported - c) @ d
        endpoints = [
            (c + float(t) * d).tolist()
            for t in (float(along_fit.min()), float(along_fit.max()))
        ]
        endpoints_valid = all(
            np.isfinite(point).all()
            and -2.0 <= point[0] <= w + 1.0
            and -2.0 <= point[1] <= h + 1.0
            for point in endpoints
        )
        result[name] = {
            "found": bool(endpoints_valid),
            "points": endpoints if endpoints_valid else [],
        }
    return result


# ---------------------------------------------------------------------------
# finishing an outline with the card's own proportion
# ---------------------------------------------------------------------------

ASPECT_REPAIR_ACCEPT = 0.03     # a repaired outline has to land this close to 2.5 x 3.5
# Three real sides pin the fourth outright, however far out it is. Two sides
# leave two unknowns for one equation, so the solve is only allowed to nudge
# them: past this the outline is wrong in a way the ratio cannot settle.
ASPECT_REPAIR_SHIFT_3 = 0.45    # of the card width, with three anchored sides
ASPECT_REPAIR_SHIFT_2 = 0.12    # ... and with two


def _quad_sides(quad: np.ndarray):
    """(name, point, unit direction, outward normal) for each side."""
    centre = np.asarray(quad, dtype=np.float64).mean(axis=0)
    names = ("top", "right", "bottom", "left")
    sides = []
    for i, name in enumerate(names):
        p0 = np.asarray(quad[i], dtype=np.float64)
        edge = np.asarray(quad[(i + 1) % 4], dtype=np.float64) - p0
        length = float(np.linalg.norm(edge))
        if length <= 1e-9:
            return None
        u = edge / length
        normal = np.array([u[1], -u[0]], dtype=np.float64)
        if float((centre - (p0 + edge * 0.5)) @ normal) > 0.0:
            normal = -normal
        sides.append((name, p0, u, normal))
    return sides


def _quad_aspect(quad: np.ndarray) -> float:
    """Height over width, the same measure the detector reports."""
    lengths = side_lengths(np.asarray(quad, dtype=np.float64))
    width = float((lengths[0] + lengths[2]) * 0.5)
    height = float((lengths[1] + lengths[3]) * 0.5)
    return height / max(width, 1e-9)


ASPECT_SNAP_TOL = 0.01        # relative aspect error left alone as perspective
ASPECT_SNAP_MOVE_PX = 0.75     # smaller side adjustments are not a repair
ASPECT_SOLVE_ITERATIONS = 8
ASPECT_SOLVE_GAP = 0.002
ASPECT_SOLVE_STEP_PX = 0.5


def _aspect_repair_info(aspect: float) -> dict:
    """Empty repair report before any side is inspected."""
    return {
        "repaired": False,
        "adjusted": False,
        "moved_px": 0.0,
        "anchored_sides": 0,
        "inferred": [],
        "aspect_before": round(aspect, 4),
        "aspect_after": round(aspect, 4),
        "shift_px": {},
        "confidence": 0.0,
    }


def _anchored_side_lines(sides, edges: dict, found: list[str]):
    """Edge lines for traced sides, original quad lines for the others."""
    lines = []
    for name, p0, u, _normal in sides:
        if name in found:
            points = np.asarray(edges[name]["points"], dtype=np.float64)
            direction = points[1] - points[0]
            norm = float(np.linalg.norm(direction))
            if norm > 1e-6:
                lines.append((points[0], direction / norm))
                continue
        lines.append((p0, u))
    return lines


def _reject_snap(q: np.ndarray, info: dict):
    """Keep the incoming quad when the snapped box loses its square corners."""
    info.update({
        "adjusted": False,
        "moved_px": 0.0,
        "aspect_after": info["aspect_before"],
        "rejected": "corners",
    })
    return q, info


def _shifted_quad(now, deltas: dict):
    """Cross the side lines of ``now`` after moving sides by ``deltas`` px."""
    moved = []
    for i, (_name, p0, u, normal) in enumerate(now):
        moved.append((p0 + float(deltas.get(i, 0.0)) * normal, u))
    return _cross_lines(moved, validate=True)


def _aspect_gradients(now, movable: list[int]) -> dict:
    """d(aspect)/d(side shift) for each movable side, by central difference."""
    grads = {}
    for i in movable:
        step = ASPECT_SOLVE_STEP_PX
        plus = _shifted_quad(now, {i: step})
        minus = _shifted_quad(now, {i: -step})
        if plus is None or minus is None:
            continue
        grads[i] = (_quad_aspect(plus) - _quad_aspect(minus)) / (2.0 * step)
    return grads


def _solve_aspect_repair(current: np.ndarray, movable: list[int], names: tuple, max_total: float):
    """Move movable sides towards the card aspect; returns (quad, shift_by_name)."""
    total = {names[i]: 0.0 for i in movable}
    for _ in range(ASPECT_SOLVE_ITERATIONS):
        gap = CARD_ASPECT - _quad_aspect(current)
        if abs(gap) <= ASPECT_SOLVE_GAP:
            break
        now = _quad_sides(current)
        if now is None:
            break
        grads = _aspect_gradients(now, movable)
        denom = sum(g * g for g in grads.values())
        if denom < 1e-12:
            break
        scale = gap / denom
        deltas = {}
        for i, g in grads.items():
            name = names[i]
            wanted = total[name] + scale * g
            allowed = float(np.clip(wanted, -max_total, max_total))
            deltas[i] = allowed - total[name]
        if max(abs(d) for d in deltas.values()) < 1e-6:
            break
        nxt = _shifted_quad(now, deltas)
        if nxt is None:
            break
        current = nxt
        for i, d in deltas.items():
            total[names[i]] += d
    return current, total


def repair_card_aspect(rgb: np.ndarray, quad) -> tuple[np.ndarray, dict]:
    """Finish an outline from the card's 2.5 x 3.5 proportion.

    Real edges keep their traced lines. With two or three anchored sides the
    rest are moved until the outline measures like a card; anything else, or a
    solve that misses by more than 3%, is rejected and the input is returned.
    """
    names = ("top", "right", "bottom", "left")
    q = order_quad(np.asarray(quad, dtype=np.float64).reshape(4, 2))
    aspect = _quad_aspect(q)
    info = _aspect_repair_info(aspect)
    sides = _quad_sides(q)
    if sides is None:
        return q, info

    edges = inspect_outline_edges(rgb, q)
    found = [name for name in names if edges.get(name, {}).get("found")]
    info["anchored_sides"] = len(found)
    lines = _anchored_side_lines(sides, edges, found)
    current = _cross_lines(lines, validate=True)
    if current is None:
        return q, info
    info["aspect_after"] = round(_quad_aspect(current), 4)
    moved = float(np.max(np.linalg.norm(current - q, axis=1)))
    info["moved_px"] = round(moved, 2)
    info["adjusted"] = bool(moved >= ASPECT_SNAP_MOVE_PX)

    # The ratio pins missing sides only with two or three real edges.
    if not 2 <= len(found) <= 3:
        return (current, info) if box_corners_ok(current) else _reject_snap(q, info)
    if abs(info["aspect_after"] - CARD_ASPECT) / CARD_ASPECT <= ASPECT_SNAP_TOL:
        return (current, info) if box_corners_ok(current) else _reject_snap(q, info)

    h, w = np.asarray(rgb).shape[:2]
    lengths = side_lengths(current)
    width = float((lengths[0] + lengths[2]) * 0.5)
    share = ASPECT_REPAIR_SHIFT_3 if len(found) >= 3 else ASPECT_REPAIR_SHIFT_2
    max_total = max(6.0, share * width)
    movable = [i for i, name in enumerate(names) if name not in found]
    snapped_aspect = info["aspect_after"]
    current, total = _solve_aspect_repair(current, movable, names, max_total)

    final = _quad_aspect(current)
    info["aspect_after"] = round(final, 4)
    if abs(final - CARD_ASPECT) / CARD_ASPECT > ASPECT_REPAIR_ACCEPT:
        info["shift_px"] = {}
        info["aspect_after"] = snapped_aspect
        return q, info
    info["shift_px"] = {name: round(value, 2) for name, value in total.items()}
    if not _quad_in_bounds(current, h, w) or not _quad_usable(current, h, w):
        info["aspect_after"] = round(aspect, 4)
        return q, info
    info.update({
        "repaired": True,
        "adjusted": True,
        "moved_px": round(float(np.max(np.linalg.norm(current - q, axis=1))), 2),
        "inferred": [names[i] for i in movable],
        "confidence": 0.62 if len(found) >= 3 else 0.58,
    })
    return current, info


def expand_quad_outward(quad: np.ndarray, margin_px: float, sides=None) -> np.ndarray:
    """Move selected outline sides outward and intersect their shifted lines."""
    q = order_quad(np.asarray(quad, dtype=np.float64))
    margin = float(margin_px)
    if not np.isfinite(margin) or margin <= 0:
        return q
    if margin > 30.0:
        raise ValueError("outline margin must be between 0 and 30 photo pixels")

    names = ("top", "right", "bottom", "left")
    selected = set(names if sides is None else sides)
    if not selected.issubset(names):
        raise ValueError("outline margin sides must be top, right, bottom or left")
    centre = q.mean(axis=0)
    shifted = []
    for i, name in enumerate(names):
        start = q[i]
        edge = q[(i + 1) % 4] - start
        length = float(np.linalg.norm(edge))
        if length < 1e-6:
            return q
        direction = edge / length
        normal = np.array([direction[1], -direction[0]])
        midpoint = (start + q[(i + 1) % 4]) * 0.5
        if float((centre - midpoint) @ normal) > 0:
            normal = -normal
        distance = margin if name in selected else 0.0
        shifted.append((start + distance * normal, edge))

    expanded = []
    for i in range(4):
        point = line_intersect(*shifted[(i - 1) % 4], *shifted[i])
        if point is None or not np.isfinite(point).all():
            return q
        expanded.append(point)
    result = order_quad(np.asarray(expanded, dtype=np.float64))
    if not is_convex(result) or polygon_area(result) <= 0:
        return q
    for i, name in enumerate(names):
        if name not in selected:
            continue
        edge = q[(i + 1) % 4] - q[i]
        length = float(np.linalg.norm(edge))
        if length <= 1e-9:
            return q
        outward = np.array([edge[1], -edge[0]], dtype=np.float64) / length
        midpoint = (q[i] + q[(i + 1) % 4]) * 0.5
        if float((centre - midpoint) @ outward) > 0:
            outward = -outward
        endpoint_offsets = (result[i : i + 2] - q[i]) @ outward
        if float(endpoint_offsets.min()) < margin - 1e-6:
            return q
    return result


def refine_outline_in_band(rgb: np.ndarray, quad: np.ndarray) -> np.ndarray:
    """Refine a proposed card outline using only its highlighted edge band."""
    return _refine_rectangle(rgb, order_quad(np.asarray(quad, dtype=np.float64)), OUTLINE_EDGE_BAND_PX / 2)


def _corner_patch_colours(img: np.ndarray, quad: np.ndarray, size: float) -> dict:
    """Median colour of five-by-five samples at each corner of the outline."""
    inset = np.linspace(0.12, 0.55, 5) * size
    ss, tt = np.meshgrid(inset, inset)
    out = {}
    for name, i in (("tl", 0), ("tr", 1), ("br", 2), ("bl", 3)):
        p = quad[i]
        along = quad[(i + 1) % 4] - p
        down = quad[(i + 3) % 4] - p
        along = along / max(float(np.linalg.norm(along)), 1e-9)
        down = down / max(float(np.linalg.norm(down)), 1e-9)
        xs = p[0] + ss.ravel() * along[0] + tt.ravel() * down[0]
        ys = p[1] + ss.ravel() * along[1] + tt.ravel() * down[1]
        out["corner_" + name] = np.median(sample_bilinear(img, xs, ys), axis=0).astype(np.float32)
    return out


def _side_patch_colours(img: np.ndarray, quad: np.ndarray, size: float) -> dict:
    """Median colour of a small patch at the middle of each side."""
    out = {}
    for name, i in (("top", 0), ("right", 1), ("bottom", 2), ("left", 3)):
        p0 = quad[i]
        edge = quad[(i + 1) % 4] - p0
        length = float(np.linalg.norm(edge))
        if length < 12.0:
            continue
        u = edge / length
        n = np.array([-u[1], u[0]])
        mid = p0 + u * (0.5 * length)
        along = np.linspace(-0.2, 0.2, 5) * size
        into = np.linspace(0.12, 0.5, 4) * size
        aa, dd = np.meshgrid(along, into)
        xs = mid[0] + aa.ravel() * u[0] + dd.ravel() * n[0]
        ys = mid[1] + aa.ravel() * u[1] + dd.ravel() * n[1]
        out["side_" + name] = np.median(sample_bilinear(img, xs, ys), axis=0).astype(np.float32)
    return out


PATCH_RADII = (24.0, 32.0, 40.0)   # tighten first; widen only when no colour holds half the votes
PATCH_SIDE_WEIGHT = 3.0            # side middle patches outvote wear-prone corner patches


def _dominant_patch_colour(stack: np.ndarray, weights=None):
    """Most prevalent tight colour cluster among border patches -> (colour, votes, spread).

    Side-middle patches carry more weight than corner patches, because small
    corner wear or glare can change a corner patch but not the card border.
    The first tight cluster that holds at least half the weight is kept as is:
    nearby but different colours cannot drag the chosen colour away from it.
    """
    stack = np.asarray(stack, dtype=np.float32)
    if stack.ndim != 2 or stack.shape[0] == 0:
        return np.zeros(3, dtype=np.float32), 0, 0.0
    n = stack.shape[0]
    if weights is None:
        weight = np.ones(n, dtype=np.float64)
    else:
        weight = np.asarray(weights, dtype=np.float64).reshape(-1)
        if weight.shape[0] != n:
            weight = np.ones(n, dtype=np.float64)
    total = float(weight.sum()) or 1.0
    distances = np.linalg.norm(stack[:, None, :] - stack[None, :, :], axis=2)
    chosen = None
    for radius in PATCH_RADII:
        best = None
        for i in range(n):
            near = distances[i] <= radius
            held = float(weight[near].sum())
            count = int(near.sum())
            tightness = float((distances[i][near] * weight[near]).sum() / max(held, 1e-9))
            score = (held, count, -tightness)
            if best is None or score > best[0]:
                best = (score, near)
        chosen = best[1]
        if float(weight[chosen].sum()) >= 0.5 * total:
            break
    inside = stack[chosen]
    colour = np.median(inside, axis=0).astype(np.float32)
    spread = float(np.average(np.linalg.norm(inside - colour, axis=1), weights=weight[chosen]))
    return colour, int(chosen.sum()), spread


def border_reference(rgb: np.ndarray, quad: np.ndarray, frac: float = 0.06) -> dict:
    """Border colour voted by eight corner and side-middle patches."""
    img = np.asarray(rgb, dtype=np.float32)
    lengths = side_lengths(quad)
    size = max(4.0, frac * float(min(lengths)))
    corner_patches = _corner_patch_colours(img, quad, size)
    side_patches = _side_patch_colours(img, quad, size)
    patches = dict(corner_patches)
    patches.update(side_patches)
    stack = np.array(list(patches.values()), dtype=np.float32)
    weights = ([1.0] * len(corner_patches)
               + [PATCH_SIDE_WEIGHT] * len(side_patches))
    colour, votes, spread = _dominant_patch_colour(stack, weights)
    corners = {name: patches["corner_" + name] for name in ("tl", "tr", "br", "bl")}
    return {
        "corners": corners,
        "patches": {k: v for k, v in patches.items()},
        "colour": colour,
        "votes": votes,
        "spread": spread,
    }


def border_sweep(rgb: np.ndarray, quad: np.ndarray, colour, tol: float = 30.0) -> dict:
    """Walk each side inwards for border width and outwards for carried colour."""
    img = np.asarray(rgb, dtype=np.float32)
    ref = np.asarray(colour, dtype=np.float32).reshape(3)
    widths = {}
    outside = {}
    for name, i in (("top", 0), ("right", 1), ("bottom", 2), ("left", 3)):
        p0 = quad[i]
        edge = quad[(i + 1) % 4] - p0
        length = float(np.linalg.norm(edge))
        if length < 16.0:
            widths[name] = 0.0
            outside[name] = 0.0
            continue
        u = edge / length
        n = np.array([-u[1], u[0]])
        ts = np.linspace(0.2, 0.8, 24) * length
        # a border is a fraction of the card, so the walk has to scale with the
        # card in the photo, not with a fixed pixel count
        stops = np.arange(2.5, max(6.0, 0.22 * length), 1.5)
        width = 0.0
        streak = 0
        for d in stops:
            xs = p0[0] + ts * u[0] + d * n[0]
            ys = p0[1] + ts * u[1] + d * n[1]
            px = sample_bilinear(img, xs, ys)
            if px.ndim == 1:
                continue
            dev = float(np.median(np.linalg.norm(px - ref, axis=1)))
            if dev > tol:
                streak += 1
                if streak >= 2:
                    break
            else:
                streak = 0
                width = float(d)
        widths[name] = round(width, 1)

        carried = 0.0
        for d in (-2.0, -3.5, -5.0, -6.5, -8.0):
            xs = p0[0] + ts * u[0] + d * n[0]
            ys = p0[1] + ts * u[1] + d * n[1]
            px = sample_bilinear(img, xs, ys)
            if px.ndim == 1:
                break
            if float(np.median(np.linalg.norm(px - ref, axis=1))) <= tol:
                carried = abs(float(d))
            else:
                break
        outside[name] = round(carried, 1)
    return {"widths": widths, "outside": outside, "tolerance": tol}


BORDER_SNAP_REACH = 0.08       # of the card's short side: how far border colour may carry a side
BORDER_SNAP_STEP_PX = 0.5
BORDER_SNAP_MIN_SIDE_FRAC = 0.2
BORDER_SNAP_MIN_WIDTH_PX = 16.0
BORDER_SNAP_FIT_RMS = 2.5
BORDER_SNAP_MIN_SPAN = 0.60
BORDER_SNAP_MIN_SHIFT_PX = -0.75


def _outline_side_frames(q: np.ndarray, centre: np.ndarray, names: tuple) -> list[dict]:
    """Point, unit direction, outward normal and length for each side."""
    frames = []
    for i, name in enumerate(names):
        p0 = q[i]
        edge = q[(i + 1) % 4] - p0
        length = float(np.linalg.norm(edge))
        u = edge / max(length, 1e-9)
        n = np.array([-u[1], u[0]])
        if float((centre - (p0 + edge * 0.5)) @ n) < 0.0:
            n = -n
        frames.append({"name": name, "p0": p0, "u": u, "n": n, "length": length})
    return frames


def _inward_border_width(img: np.ndarray, ref: np.ndarray, tol: float, frame: dict) -> float:
    """Width in px that the border colour holds walking in from one side."""
    length = frame["length"]
    if length < BORDER_SNAP_MIN_WIDTH_PX:
        return 0.0
    p0, u, n = frame["p0"], frame["u"], frame["n"]
    ts_in = np.linspace(0.2, 0.8, 24) * length
    streak = 0
    width = 0.0
    for d in np.arange(2.5, max(6.0, 0.22 * length), 1.5):
        xs = p0[0] + ts_in * u[0] + d * n[0]
        ys = p0[1] + ts_in * u[1] + d * n[1]
        px = sample_bilinear(img, xs, ys)
        if px.ndim == 1:
            continue
        if float(np.median(np.linalg.norm(px - ref, axis=1))) > tol:
            streak += 1
            if streak >= 2:
                break
        else:
            streak = 0
            width = float(d)
    return width


def _outward_border_end(img: np.ndarray, ref: np.ndarray, tol: float, frame: dict,
                        short: float, steps: np.ndarray):
    """Distance along each outward ray where the border colour ends."""
    p0, u, n, length = frame["p0"], frame["u"], frame["n"], frame["length"]
    ts = np.linspace(0.10, 0.90, 40) * length
    end = np.zeros(ts.size)
    if length < BORDER_SNAP_MIN_SIDE_FRAC * short:
        return ts, end
    xs = p0[0] + ts[:, None] * u[0] - steps[None, :] * n[0]
    ys = p0[1] + ts[:, None] * u[1] - steps[None, :] * n[1]
    good = np.linalg.norm(sample_bilinear(img, xs, ys) - ref, axis=-1) <= tol
    m = steps.size
    for j in range(ts.size):
        g = good[j]
        k = m - 1
        while k >= 0:
            if g[k]:
                start = k
                while start > 0 and g[start - 1]:
                    start -= 1
                if k - start >= 1:  # at least two samples (1 px) of border colour
                    end[j] = steps[k]
                    break
                k = start - 1
            else:
                k -= 1
    return ts, end


def _snap_side_line(img: np.ndarray, ref: np.ndarray, tol: float, frame: dict,
                    ref_width: float, short: float, steps: np.ndarray, info: dict):
    """Return the fitted edge line for a side that sits inside its border."""
    p0, u, n, length = frame["p0"], frame["u"], frame["n"], frame["length"]
    ts, e = _outward_border_end(img, ref, tol, frame, short, steps)
    end_med = float(np.median(e))
    width = frame["width"]
    cut = (
        length >= BORDER_SNAP_MIN_SIDE_FRAC * short
        and end_med >= 1.5
        and abs(width + end_med - ref_width) < abs(width - ref_width)
    )
    if not cut:
        return p0, u
    arr = p0 + ts[:, None] * u - (e[:, None] + 0.25) * n
    c, d, keep = _trim_line_fit(arr, 0.55 * ts.size, keep_on_small=True)
    supported = arr[keep]
    along = (supported - p0) @ u
    rms = float(np.sqrt(np.mean(point_line_distance(supported, c, d) ** 2)))
    shift = float(np.median((supported - p0) @ n))  # negative is outwards
    if float(np.ptp(along)) < BORDER_SNAP_MIN_SPAN * length or rms > BORDER_SNAP_FIT_RMS or shift > BORDER_SNAP_MIN_SHIFT_PX:
        return p0, u
    info["shift_px"][frame["name"]] = round(-shift, 1)
    info["moved"].append(frame["name"])
    return c, d


def snap_outline_to_border(rgb: np.ndarray, quad, colour, spread: float) -> tuple[np.ndarray, dict]:
    """Move sides out to the far end of the card's border colour when cut short."""
    img = np.asarray(rgb, dtype=np.float32)
    ref = np.asarray(colour, dtype=np.float32).reshape(3)
    q = order_quad(np.asarray(quad, dtype=np.float64).reshape(4, 2))
    lengths = side_lengths(q)
    short = float(np.min(lengths))
    reach = BORDER_SNAP_REACH * short
    tol = float(np.clip(3.0 * float(spread), 10.0, 30.0))
    centre = q.mean(axis=0)
    steps = np.arange(BORDER_SNAP_STEP_PX, reach + 1e-6, BORDER_SNAP_STEP_PX)
    names = ("top", "right", "bottom", "left")
    info = {"shift_px": {}, "moved": [], "tolerance": round(tol, 1)}
    frames = _outline_side_frames(q, centre, names)
    for frame in frames:
        frame["width"] = _inward_border_width(img, ref, tol, frame)
        _ts, frame["end"] = _outward_border_end(img, ref, tol, frame, short, steps)

    trusted = [
        f for f in frames
        if f["length"] >= BORDER_SNAP_MIN_SIDE_FRAC * short and float(np.median(f["end"])) < 1.5
    ]
    if len(trusted) < 2:
        return q, info
    ref_width = float(np.median([f["width"] for f in trusted]))
    lines = [_snap_side_line(img, ref, tol, f, ref_width, short, steps, info) for f in frames]
    snapped = _cross_lines(lines, validate=True)
    if snapped is None:
        return q, info
    if float(np.max(np.linalg.norm(snapped - q, axis=1))) > reach + 2.0:
        info["rejected"] = "far"
        return q, info
    return snapped, info


def rotation_rectangle(rgb: np.ndarray) -> dict | None:
    """Outermost right-angled card rectangle, found by summing rotated gradients."""
    h, w = rgb.shape[:2]
    if min(h, w) < 120:
        return None
    k = min(1.0, ROT_WORK / float(max(h, w)))
    if k >= 1.0:
        work = rgb
    else:
        small = np.clip(np.asarray(rgb, dtype=np.float32), 0, 255).astype(np.uint8)
        work = resize_rgb(small, max(8, int(round(w * k))), max(8, int(round(h * k))))
    gray = box_blur(_gray(work), 1)
    setup = _rotation_setup(gray)

    best = None
    for theta in ROT_ANGLES:
        U, V, u_min, v_min = _rotation_profiles(gray, theta, setup)
        cand = _best_rectangle_in_profiles(U, V, float(theta), u_min, v_min)
        if cand is None:
            continue
        # A rectangle whose corners leave the photo is a diagonal of the art, not
        # the card. At a wrong angle the projection stacks art edges into tall
        # peaks and the largest "rectangle" then overflows the frame; the card
        # itself is always inside the picture.
        if not _quad_in_bounds(cand["quad"], work.shape[0], work.shape[1]):
            continue
        score = polygon_area(cand["quad"]) * (1.0 - 0.5 * cand["aspect_error"])
        if best is None or score > best[0]:
            best = (score, cand)
    if best is None:
        return None
    best = best[1]

    quad = best["quad"] / max(k, 1e-9)
    refined = refine_outline_in_band(rgb, quad)
    # A tight crop can put the true edge beyond the normal guide search band.
    # Only use the wider search when the perimeter contrasts with the mat;
    # otherwise it can snap a same-colour card border onto the printed frame.
    if np.array_equal(refined, quad):
        candidate = _refine_rectangle(rgb, quad, half=40.0)
        bg, spread = background_stats(rgb)
        border = border_reference(rgb, candidate)
        if float(np.linalg.norm(border["colour"] - bg)) > 45.0:
            refined = candidate
    if _right_angle_error(refined) <= 0.06:
        quad = refined
    return {
        "quad": quad,
        "angle": best["angle"],
        "support": best["support"],
        "aspect_error": best["aspect_error"],
        "right_angle_error": _right_angle_error(quad),
    }


REFINE_SIDE_MIN = 40.0          # px, shorter sides keep their line
REFINE_SIDE_SAMPLES = 140
REFINE_SIDE_STEP = 0.5          # px between band samples
REFINE_SIDE_COVER = 0.55        # share of samples that must hold a step
REFINE_SIDE_RMS = 2.5
REFINE_SIDE_SPAN = 0.60
REFINE_SIDE_RIDGE_FRAC = 0.6    # a step this strong relative to the best one is a candidate


def _outermost_ridge(contrast: np.ndarray) -> np.ndarray:
    """Index of the outermost strong ridge in each row of a contrast band."""
    best = contrast.max(axis=1)
    strong = contrast >= REFINE_SIDE_RIDGE_FRAC * best[:, None]
    before = np.concatenate([contrast[:, :1], contrast[:, :-1]], axis=1)
    after = np.concatenate([contrast[:, 1:], contrast[:, -1:]], axis=1)
    ridge = strong & (contrast >= before) & (contrast >= after)
    usable = ridge.any(axis=1)
    outermost = (contrast.shape[1] - 1) - np.argmax(ridge[:, ::-1], axis=1)
    return np.where(usable, outermost, np.argmax(contrast, axis=1))


def _refine_one_side(image, p0: np.ndarray, p1: np.ndarray, centre: np.ndarray, ds: np.ndarray):
    """Fit one outline side to the card edge; returns (line, shift_px or None)."""
    edge = p1 - p0
    length = float(np.linalg.norm(edge))
    if length < REFINE_SIDE_MIN:
        return (p0, edge / max(length, 1e-9)), None
    u = edge / length
    n = np.array([-u[1], u[0]])
    if float((centre - (p0 + edge * 0.5)) @ n) > 0:
        n = -n
    ts = np.linspace(0.05, 0.95, REFINE_SIDE_SAMPLES) * length
    xs = p0[0] + ts[:, None] * u[0] + ds[None, :] * n[0]
    ys = p0[1] + ts[:, None] * u[1] + ds[None, :] * n[1]
    contrast = _rgb_step_contrast(image, xs, ys, n[0], n[1])
    # The card's own edge is the outermost strong ridge across the band, not
    # the strongest one: the border-to-art step can be sharper than the mat step.
    k = _outermost_ridge(contrast)
    strength = contrast[np.arange(ts.size), k]
    keep = strength > 3.0
    if int(keep.sum()) < REFINE_SIDE_COVER * ts.size:
        return (p0, u), None
    arr = p0 + ts[keep, None] * u + ds[k[keep], None] * n
    c, d, w = _trim_line_fit(arr, REFINE_SIDE_COVER * ts.size, keep_on_small=True)
    supported = arr[w]
    along = (supported - p0) @ u
    rms = float(np.sqrt(np.mean(point_line_distance(supported, c, d) ** 2)))
    if float(np.ptp(along)) < REFINE_SIDE_SPAN * length or rms > REFINE_SIDE_RMS:
        return (p0, u), None
    shift = float(np.median((supported - p0) @ n))
    return (c, d), shift


def refine_outline_sides(rgb: np.ndarray, quad, band_frac: float = 0.05) -> tuple[np.ndarray, dict]:
    """Move each outline side onto the card's own edge when a long edge is found."""
    image = box_blur(np.asarray(rgb, dtype=np.float32), 1)
    q = order_quad(np.asarray(quad, dtype=np.float64).reshape(4, 2))
    lengths = side_lengths(q)
    width = float((lengths[0] + lengths[2]) * 0.5)
    band = float(band_frac) * width
    centre = q.mean(axis=0)
    ds = np.arange(-band, band + 1e-6, REFINE_SIDE_STEP)
    names = ("top", "right", "bottom", "left")
    info = {"shift_px": {}, "moved": []}
    lines = []
    for i, name in enumerate(names):
        line, shift = _refine_one_side(image, q[i], q[(i + 1) % 4], centre, ds)
        lines.append(line)
        if shift is not None:
            info["shift_px"][name] = round(shift, 1)
            info["moved"].append(name)
    refined = _cross_lines(lines, validate=True)
    if refined is None:
        return q, info
    if float(np.max(np.linalg.norm(refined - q, axis=1))) > band + 2.0:
        return q, info
    if not box_corners_ok(refined):
        info["shift_px"] = {}
        info["moved"] = []
        info["rejected"] = "corners"
        return q, info
    return refined, info


# ---------------------------------------------------------------------------
# right-angle corner repair for small corner wear
# ---------------------------------------------------------------------------

SQUARE_FIX_TRIGGER_DEG = 1.0     # worst corner angle off 90 that starts the repair
SQUARE_FIX_REACH_FRAC = 0.08     # largest corner move, share of the short side
SQUARE_FIX_MIN_SUPPORT = 0.35    # weakest side score, share of the median side
SQUARE_FIX_SAMPLES = 25
SQUARE_FIX_TOP_FRAC = 0.50       # each side is scored on its best-supported part
SQUARE_FIX_PRIOR = 0.02
SQUARE_FIX_ROUNDS = 9
SQUARE_FIX_STEPS = (4.0, 4.0, 0.8, 4.0, 4.0)  # cx, cy, degrees, width, height


def _square_rect_quad(params) -> np.ndarray:
    """Corners of a rectangle with four 90 degree corners from five numbers."""
    cx, cy, theta, width, height = params
    a = np.deg2rad(theta)
    c, s = float(np.cos(a)), float(np.sin(a))
    local = np.array(
        [[-width / 2.0, -height / 2.0], [width / 2.0, -height / 2.0],
         [width / 2.0, height / 2.0], [-width / 2.0, height / 2.0]],
        dtype=np.float64,
    )
    rot = local @ np.array([[c, s], [-s, c]], dtype=np.float64)
    return order_quad(rot + np.array([cx, cy], dtype=np.float64))


def _square_rect_params(quad: np.ndarray) -> list[float]:
    """Best rectangle start for a detected quad: centre, angle, width, height."""
    q = order_quad(np.asarray(quad, dtype=np.float64).reshape(4, 2))
    top = q[1] - q[0]
    bottom = q[2] - q[3]
    direction = top / max(float(np.linalg.norm(top)), 1e-9) + bottom / max(float(np.linalg.norm(bottom)), 1e-9)
    theta = float(np.degrees(np.arctan2(direction[1], direction[0])))
    if theta > 45.0:
        theta -= 90.0
    if theta < -45.0:
        theta += 90.0
    lengths = side_lengths(q)
    centre = q.mean(axis=0)
    return [float(centre[0]), float(centre[1]), theta,
            float((lengths[0] + lengths[2]) * 0.5),
            float((lengths[1] + lengths[3]) * 0.5)]


def _square_rect_side_scores(image: np.ndarray, q: np.ndarray) -> list[float]:
    """Edge strength on the best-supported part of each of the four sides."""
    centre = q.mean(axis=0)
    scores = []
    keep = max(1, int(round(SQUARE_FIX_SAMPLES * SQUARE_FIX_TOP_FRAC)))
    for i in range(4):
        p0, p1 = q[i], q[(i + 1) % 4]
        edge = p1 - p0
        length = float(np.linalg.norm(edge))
        if length < 8.0:
            scores.append(0.0)
            continue
        u = edge / length
        normal = np.array([-u[1], u[0]], dtype=np.float64)
        if float((centre - (p0 + edge * 0.5)) @ normal) > 0.0:
            normal = -normal
        ts = np.linspace(0.10, 0.90, SQUARE_FIX_SAMPLES) * length
        best = np.zeros(ts.size, dtype=np.float32)
        for offset in (-2.0, -1.0, 0.0, 1.0, 2.0):
            xs = p0[0] + ts * u[0] + offset * normal[0]
            ys = p0[1] + ts * u[1] + offset * normal[1]
            inside = sample_bilinear(image, xs + normal[0] * 1.5, ys + normal[1] * 1.5)
            outside = sample_bilinear(image, xs - normal[0] * 1.5, ys - normal[1] * 1.5)
            contrast = np.sqrt(np.sum((inside - outside) ** 2, axis=-1))
            best = np.maximum(best, contrast)
        scores.append(float(np.mean(np.sort(best)[-keep:])))
    return scores


def _square_rect_score(image: np.ndarray, params: list[float], prior: list[float]) -> float:
    """Rectangle border score, with a small pull to stay near the first outline."""
    q = _square_rect_quad(params)
    total = float(sum(_square_rect_side_scores(image, q)))
    dcx = params[0] - prior[0]
    dcy = params[1] - prior[1]
    dtheta = params[2] - prior[2]
    dw = params[3] - prior[3]
    dh = params[4] - prior[4]
    total -= SQUARE_FIX_PRIOR * (dcx * dcx + dcy * dcy)
    total -= 0.5 * SQUARE_FIX_PRIOR * dtheta * dtheta
    total -= 0.01 * SQUARE_FIX_PRIOR * (dw * dw + dh * dh)
    return total


def _square_outline_corners(rgb: np.ndarray, quad) -> tuple[np.ndarray, dict | None]:
    """Find the true border and make every corner 90 degrees when corner wear skews it.

    Small edge wear or a bent corner can pull the traced corner just inside or
    outside the true border. The four sides are searched in a band around the
    traced outline for the strongest straight border, with the rectangle kept
    right-angled, so a damaged corner is rebuilt where the two straight sides
    meet at 90 degrees.
    """
    q = order_quad(np.asarray(quad, dtype=np.float64).reshape(4, 2))
    angles = corner_angles(q)
    worst_angle = float(np.max(np.abs(angles - 90.0)))
    if worst_angle <= SQUARE_FIX_TRIGGER_DEG:
        return q, None
    image = box_blur(np.asarray(rgb, dtype=np.float32), 1)
    params = _square_rect_params(q)
    prior = list(params)
    best = _square_rect_score(image, params, prior)
    steps = list(SQUARE_FIX_STEPS)
    for _ in range(SQUARE_FIX_ROUNDS):
        improved = True
        guard = 0
        while improved and guard < 40:
            improved = False
            guard += 1
            for i in range(5):
                if steps[i] < 0.05:
                    continue
                for sign in (1.0, -1.0):
                    trial = list(params)
                    trial[i] += sign * steps[i]
                    if trial[3] <= 8.0 or trial[4] <= 8.0:
                        continue
                    value = _square_rect_score(image, trial, prior)
                    if value > best + 1e-6:
                        best = value
                        params = trial
                        improved = True
                        break
        steps = [step * 0.5 for step in steps]
    fixed = _square_rect_quad(params)
    side_scores = _square_rect_side_scores(image, fixed)
    median_score = float(np.median(side_scores))
    short = float(np.min(side_lengths(q)))
    move = float(np.max(np.linalg.norm(fixed - q, axis=1)))
    info = {
        "trigger_deg": round(worst_angle, 2),
        "move_px": round(move, 1),
        "side_scores": [round(value, 1) for value in side_scores],
    }
    if not np.isfinite(fixed).all() or not is_convex(fixed) or polygon_area(fixed) <= 0.0:
        info["rejected"] = "shape"
        return q, info
    if move > SQUARE_FIX_REACH_FRAC * short + 2.0:
        info["rejected"] = "far"
        return q, info
    if min(side_scores) < max(6.0, SQUARE_FIX_MIN_SUPPORT * median_score):
        info["rejected"] = "support"
        return q, info
    before_aspect = _right_angle_error(q)
    after_aspect = _right_angle_error(fixed)
    info.update({
        "before_deg": [round(float(value), 2) for value in angles],
        "after_deg": [round(float(value), 2) for value in corner_angles(fixed)],
        "right_angle_error_before": round(before_aspect, 4),
        "right_angle_error_after": round(after_aspect, 4),
    })
    return fixed, info


OUTLINE_SUPPORT_MIN = 12.0      # weakest step that counts as a real edge
OUTLINE_SUPPORT_NOISE_K = 2.5   # times the photo's own noise


def outline_support(rgb: np.ndarray, quad) -> float:
    """Share of an outline that lies on a real photo step above noise."""
    image = box_blur(np.asarray(rgb, dtype=np.float32), 1)
    chroma = np.stack([image[..., 0] - image[..., 2], image[..., 1] - image[..., 2]], axis=-1)
    q = order_quad(np.asarray(quad, dtype=np.float64).reshape(4, 2))
    h, w = image.shape[:2]
    ring = max(3, int(round(0.012 * min(h, w))))
    samples = []
    for x0, y0, x1, y1 in (
        (ring, 0, w - ring, ring), (ring, h - ring, w - ring, h),
        (0, ring, ring, h - ring), (w - ring, ring, w, h - ring),
    ):
        xs, ys = np.meshgrid(
            np.arange(x0, max(x0 + 1, x1), 3) + 0.5, np.arange(y0, max(y0 + 1, y1), 3) + 0.5
        )
        xs = xs.ravel()
        ys = ys.ravel()
        if xs.size == 0:
            continue
        for img in (image, chroma):
            a = sample_bilinear(img, xs + 1.5, ys) - sample_bilinear(img, xs - 1.5, ys)
            b = sample_bilinear(img, xs, ys + 1.5) - sample_bilinear(img, xs, ys - 1.5)
            samples.append(np.hypot(np.linalg.norm(a, axis=-1), np.linalg.norm(b, axis=-1)))
    if not samples:
        return 0.0
    noise = max(
        float(np.median(np.concatenate(samples[0::2]))),
        float(np.median(np.concatenate(samples[1::2]))),
    )
    threshold = max(OUTLINE_SUPPORT_MIN, OUTLINE_SUPPORT_NOISE_K * noise)
    hits = 0
    total = 0
    centre = q.mean(axis=0)
    for i in range(4):
        p0 = q[i]
        edge = q[(i + 1) % 4] - p0
        length = float(np.linalg.norm(edge))
        if length < 8.0:
            continue
        u = edge / length
        n = np.array([-u[1], u[0]])
        if float((centre - (p0 + edge * 0.5)) @ n) < 0.0:
            n = -n
        ts = np.linspace(0.06, 0.94, 60) * length
        best = np.zeros(ts.size)
        for ds in (-2.0, -1.0, 0.0, 1.0, 2.0):
            xs = p0[0] + ts * u[0] + ds * n[0]
            ys = p0[1] + ts * u[1] + ds * n[1]
            r = _rgb_step_contrast(image, xs, ys, n[0], n[1])
            c = _rgb_step_contrast(chroma, xs, ys, n[0], n[1])
            best = np.maximum(best, np.maximum(r, c))
        hits += int((best >= threshold).sum())
        total += ts.size
    return float(hits) / float(max(total, 1))


# Tight card scans (the picture is the card, with no surrounding mat).
SCAN_ASPECT_TOL = 0.08          # photo aspect this close to 2.5x3.5 can be a scan
SCAN_RING_FRAC = 0.012          # outer ring read as the photo edge
SCAN_INSET_FRAC = 0.07          # ring this far in, still near a printed border
SCAN_QUIET_MAD = 12.0           # outer ring quieter than this can be a mat
SCAN_RING_MATCH = 18.0          # RGB distance at which two rings count as the same
SCAN_QUAD_INSET_PX = 0.75       # px kept inside a scan so the warp stays on the card
# Background that matches no card pixel, used when a scan has no mat.
SCAN_BG_COLOR = np.array([-1000.0, -1000.0, -1000.0], dtype=np.float32)
SCAN_BG_SPREAD = 1.0


def _ring_stats(rgb: np.ndarray, frac: float, width_frac: float = 0.015):
    """Median colour and mean absolute deviation of a rectangular ring."""
    arr = np.asarray(rgb)
    h, w = arr.shape[:2]
    t = max(2, int(round(frac * min(h, w))))
    t2 = min(min(h, w) // 3, t + max(2, int(round(width_frac * min(h, w)))))
    if t2 <= t:
        t2 = min(min(h, w) // 3, t + 2)
    mask = np.zeros((h, w), dtype=bool)
    mask[:t2, :] = True
    mask[-t2:, :] = True
    mask[:, :t2] = True
    mask[:, -t2:] = True
    inner = np.zeros((h, w), dtype=bool)
    inner[:t, :] = True
    inner[-t:, :] = True
    inner[:, :t] = True
    inner[:, -t:] = True
    band = mask & ~inner
    if not band.any():
        band = mask
    px = arr[band].astype(np.float32)
    med = np.median(px, axis=0)
    mad = float(np.mean(np.abs(px - med)))
    return med.astype(np.float32), mad


def photo_card_aspect(rgb: np.ndarray) -> bool:
    """True when the photo itself is shaped like a 2.5 x 3.5 card."""
    h, w = np.asarray(rgb).shape[:2]
    short = float(min(h, w))
    if short < 1.0:
        return False
    aspect = float(max(h, w)) / short
    return abs(aspect / CARD_ASPECT - 1.0) <= SCAN_ASPECT_TOL


def scan_quad(rgb: np.ndarray) -> np.ndarray:
    """Card outline of a tight scan: the photo frame, inset by a fraction of a pixel."""
    h, w = np.asarray(rgb).shape[:2]
    inset = float(SCAN_QUAD_INSET_PX)
    return np.array(
        [
            [inset, inset],
            [w - 1.0 - inset, inset],
            [w - 1.0 - inset, h - 1.0 - inset],
            [inset, h - 1.0 - inset],
        ],
        dtype=np.float64,
    )


def quad_has_surround(rgb: np.ndarray, quad) -> bool:
    """True when a mat or scan rim sits outside the detected card.

    A tight scan's picture corners are the card. A card photographed on a mat,
    or a scan with a thin rim, has picture corners that match the gap outside
    the detected outline and differ from the card itself.
    """
    arr = np.asarray(rgb)
    if arr.ndim != 3 or quad is None:
        return False
    h, w = arr.shape[:2]
    tips = np.stack([
        arr[1, 1], arr[1, w - 2], arr[h - 2, 1], arr[h - 2, w - 2],
    ]).astype(np.float32)
    tip = np.median(tips, axis=0)
    if float(np.max(np.linalg.norm(tips - tip, axis=1))) > 36.0:
        return False
    q = np.asarray(quad, dtype=np.float64).reshape(-1, 2)
    if q.shape[0] < 4:
        return False
    centre = q.mean(axis=0)
    outside = []
    inside = []
    # Side midpoints, not corners: a rounded corner or a scan rim makes the
    # corner sample miss the card border.
    for i in range(4):
        a = q[i]
        b = q[(i + 1) % 4]
        mx, my = (a + b) / 2.0
        vx, vy = float(centre[0] - mx), float(centre[1] - my)
        norm = float(np.hypot(vx, vy)) or 1.0
        ux, uy = vx / norm, vy / norm
        ox = int(np.clip(round(mx - 4.0 * ux), 0, w - 1))
        oy = int(np.clip(round(my - 4.0 * uy), 0, h - 1))
        ix = int(np.clip(round(mx + 6.0 * ux), 0, w - 1))
        iy = int(np.clip(round(my + 6.0 * uy), 0, h - 1))
        outside.append(arr[oy, ox].astype(np.float32))
        inside.append(arr[iy, ix].astype(np.float32))
    out_med = np.median(np.stack(outside), axis=0)
    in_med = np.median(np.stack(inside), axis=0)
    if float(np.linalg.norm(tip - out_med)) > 36.0:
        return False
    # The surround has to differ clearly from the card. A synthetic scan's
    # inner field can sit near the border colour, and that is still a scan.
    if float(np.linalg.norm(tip - in_med)) < 48.0:
        return False
    # A scan whose detector locked onto the inner frame also has picture
    # corners that match the band outside that frame. The card border sits
    # outside the frame, so the colour just inside the frame changes quickly.
    # A real card on a mat has its printed border just inside the outline,
    # and that border holds for many pixels.
    runs = []
    for i in range(4):
        a = q[i]
        b = q[(i + 1) % 4]
        mx, my = (a + b) / 2.0
        vx, vy = float(centre[0] - mx), float(centre[1] - my)
        norm = float(np.hypot(vx, vy)) or 1.0
        ux, uy = vx / norm, vy / norm
        base = None
        run = 0
        for step in range(3, 42):
            ix = int(np.clip(round(mx + step * ux), 0, w - 1))
            iy = int(np.clip(round(my + step * uy), 0, h - 1))
            px = arr[iy, ix].astype(np.float32)
            if base is None:
                base = px
            if float(np.linalg.norm(px - base)) <= 28.0:
                run += 1
            else:
                break
        runs.append(run)
    return float(np.median(runs)) >= 16.0


def tight_card_scan(rgb: np.ndarray) -> bool:
    """True when the photo is a card scan with no surrounding mat.

    Sample scans and cropped card pictures fill the frame: the photo edge is
    the printed border, so a detector that treats the photo edge as a mat
    locks onto the inner printed frame and never sees the card corners. A
    photo of a card on a table has a quiet surround, and a ring a little
    further in still looks like that surround.
    """
    arr = np.asarray(rgb)
    if arr.ndim != 3 or arr.shape[2] < 3 or not photo_card_aspect(arr):
        return False
    outer, outer_mad = _ring_stats(arr, SCAN_RING_FRAC)
    inset, _ = _ring_stats(arr, SCAN_INSET_FRAC)
    ring_delta = float(np.linalg.norm(outer - inset))
    # A quiet surround that continues inward is a mat, even when the photo
    # happens to be cropped to card proportions.
    if outer_mad <= SCAN_QUIET_MAD and ring_delta <= SCAN_RING_MATCH:
        return False
    # Rounded card corners on a scan are often a different fill from the
    # printed border, so the picture corners are not required to match the
    # edge mids. The quiet-mat test above already keeps table photos out.
    return True


def background_stats(rgb: np.ndarray) -> tuple[np.ndarray, float]:
    """Median colour and spread of the photo border (the mat / table)."""
    arr = np.asarray(rgb)
    h, w = arr.shape[:2]
    ring = max(3, int(round(0.012 * min(h, w))))
    # Read the border strips before converting to float: casting the whole
    # 24 MP photo first added a 288 MB copy for a few million border pixels.
    border_px = np.concatenate(
        [
            arr[:ring].reshape(-1, 3),
            arr[-ring:].reshape(-1, 3),
            arr[:, :ring].reshape(-1, 3),
            arr[:, -ring:].reshape(-1, 3),
        ]
    ).astype(np.float32)
    bg = np.median(border_px, axis=0)
    mad = float(np.mean(np.abs(border_px - bg)) * 1.4826)
    return bg.astype(np.float32), mad


# Outline detection thresholds.
FG_MIN_COVERAGE = 0.02          # share of the photo the card must cover
FG_SKIP_FILL_COVERAGE = 0.995   # above this a mask needs no hole filling
FG_DIFF_SIGMA_K = 6.0           # background distance in noise sigmas
FG_DIFF_MIN = 16.0              # levels
FG_DIFF_MAX = 45.0
SEGMENT_RMS_BASE_PX = 4.0       # loose segmentation residual on looked images
SEGMENT_RMS_WIDTH_FRAC = 0.025  # ... or this share of the card width
SEGMENT_ASPECT_MAX_ERROR = 0.12
ROT_OUTER_AREA_FRAC = 0.95      # rotation quad must be at least this big vs mask quad
LINE_REFINE_BAND_FRAC = 0.06    # side refinement search band, share of card width
BORDER_SNAP_MIN_RMS = 4.0       # ragged mask residual that allows a border snap
OUTLINE_MAX_ASPECT_ERROR = 0.20
SUPPORT_CONF_FLOOR = 0.70       # outline support below this adds no confidence
SUPPORT_CONF_SPAN = 0.25


def _foreground_fit(work: np.ndarray):
    """Segment the card by background distance and fit the mask quad."""
    f = work.astype(np.float32)
    bg, mad = background_stats(work)
    threshold = float(np.clip(FG_DIFF_SIGMA_K * mad, FG_DIFF_MIN, FG_DIFF_MAX))
    fg = np.sqrt(np.sum((f - bg) ** 2, axis=2)) > threshold
    coverage = float(fg.mean())
    if coverage < FG_MIN_COVERAGE:
        raise DetectionError(
            "could not separate the card from the background - shoot it on a "
            "plain, matte surface that contrasts with the card edges"
        )
    if coverage < FG_SKIP_FILL_COVERAGE:
        fg = _mask_topology(fg)
    if not fg.any():
        raise DetectionError("could not find the card")
    seg_quad = _initial_quad(fg)
    seg_quad, rms, inlier_ratio = _refine_quad(fg, seg_quad)
    return seg_quad, rms, inlier_ratio, coverage


def _choose_quad(seg_quad: np.ndarray, rms: float, rot: dict | None, own_look: bool,
                 wh: int, ww: int) -> tuple[np.ndarray, str]:
    """Pick the segmentation fit or the right-angle rectangle, whichever is the card."""
    quad = seg_quad
    method = "segmentation+line-fit"
    seg_err = abs(_aspect(seg_quad) - CARD_ASPECT) / CARD_ASPECT
    if rot is None:
        return quad, method
    rot_quad = rot["quad"]
    seg_out_of_bounds = not _quad_in_bounds(seg_quad, wh, ww)
    seg_len = side_lengths(seg_quad)
    seg_width = float((seg_len[0] + seg_len[2]) * 0.5)
    seg_loose = rms > (max(SEGMENT_RMS_BASE_PX, SEGMENT_RMS_WIDTH_FRAC * seg_width) if own_look else SEGMENT_RMS_BASE_PX)
    rot_is_outer_card = (
        polygon_area(rot_quad) > ROT_OUTER_AREA_FRAC * polygon_area(seg_quad)
        and (_contains(rot_quad, seg_quad) or seg_out_of_bounds or seg_loose)
    )
    seg_is_not_a_card = not _quad_usable(seg_quad, wh, ww) or seg_err > SEGMENT_ASPECT_MAX_ERROR or seg_loose
    if _quad_usable(rot_quad, wh, ww) and (seg_is_not_a_card or rot_is_outer_card):
        return rot_quad, "rotation+line-fit"
    return quad, method


def _snap_border(colour_work: np.ndarray, quad: np.ndarray, method: str, rms: float,
                 own_look: bool, wh: int, ww: int) -> tuple[np.ndarray, dict | None]:
    """Snap a ragged segmentation outline out to the border colour's far end."""
    border_snap = None
    if not (own_look and method.startswith("seg") and rms > BORDER_SNAP_MIN_RMS):
        return quad, border_snap
    try:
        corner_ref = border_reference(colour_work, quad)
        snapped, border_snap = snap_outline_to_border(
            colour_work, quad, corner_ref["colour"], corner_ref["spread"]
        )
        if border_snap.get("moved") and _quad_usable(snapped, wh, ww):
            quad = snapped
    except Exception:  # noqa: BLE001 - a refinement must never fail the request
        border_snap = None
    return quad, border_snap


def _validate_detected_quad(quad: np.ndarray, wh: int, ww: int) -> None:
    """Reject an outline that is not square, too small or not card-shaped."""
    if not box_corners_ok(quad):
        raise DetectionError(
            "the automatic outline has a corner outside 80-100 degrees - adjust the outline manually"
        )
    if not _quad_usable(quad, wh, ww):
        raise DetectionError("card outline is not clear - adjust the outline manually")
    if abs(_aspect(quad) - CARD_ASPECT) / CARD_ASPECT > OUTLINE_MAX_ASPECT_ERROR:
        raise DetectionError(
            "the card outline does not measure like a card - adjust the outline manually"
        )


def _outline_confidence(method: str, rot: dict | None, inlier_ratio: float, rms: float,
                        aspect_err: float) -> tuple[float, float, float]:
    """Confidence of the chosen outline, with inlier ratio and rms updated for rotation."""
    if method == "rotation+line-fit":
        support = clip01(rot["support"] / 0.20)
        confidence = float(
            np.clip((0.62 + 0.30 * support) * clip01(1.0 - rot["aspect_error"] / 0.25), 0.0, 1.0)
        )
        return confidence, float(rot["support"]), 0.0
    confidence = (
        0.45 * clip01(inlier_ratio)
        + 0.35 * clip01(1.0 - rms / 8.0)
        + 0.20 * clip01(1.0 - aspect_err / 0.40)
    )
    return float(np.clip(confidence, 0.0, 1.0)), inlier_ratio, rms


def _outline_support_score(colour_work: np.ndarray, quad: np.ndarray) -> float:
    """Share of the outline on a real photo step; failures count as zero."""
    try:
        return outline_support(colour_work, quad)
    except Exception:  # noqa: BLE001 - a refinement must never fail the request
        return 0.0


def _border_summary(colour_work: np.ndarray, quad: np.ndarray, k: float) -> dict | None:
    """Border colour, corner votes and inward/outward widths, or None on failure."""
    try:
        corner = border_reference(colour_work, quad)
        sweep = border_sweep(colour_work, quad, corner["colour"])
        scale = max(k, 1e-9)
        return {
            "colour": [round(float(v), 1) for v in corner["colour"]],
            "corners": {
                key: [round(float(v), 1) for v in val] for key, val in corner["corners"].items()
            },
            "votes": corner["votes"],
            "spread": round(corner["spread"], 1),
            "widths": {key: round(val / scale, 1) for key, val in sweep["widths"].items()},
            "outside": {key: round(val / scale, 1) for key, val in sweep["outside"].items()},
            "tolerance": sweep["tolerance"],
        }
    except Exception:  # noqa: BLE001 - a refinement must never fail the request
        return None


def _boundary_quads(quad: np.ndarray, lengths: np.ndarray, wh: int, ww: int, k: float):
    """Expanded boundary guide and edge quad, converted back to source pixels."""
    source_width = float((lengths[0] + lengths[2]) * 0.5)
    source_height = float((lengths[1] + lengths[3]) * 0.5)
    minimum_margin = max(
        OUTER_BOUNDARY_MARGIN_PX,
        MIN_RECTIFIED_OUTSIDE_PX * source_width / RECTIFIED_WIDTH,
        MIN_RECTIFIED_OUTSIDE_PX * source_height / RECTIFIED_HEIGHT,
    )
    boundary_quad = expand_quad(quad, minimum_margin * k, wh, ww)
    if not box_corners_ok(boundary_quad):
        boundary_quad = quad.copy()
    scale = max(k, 1e-9)
    return boundary_quad / scale, quad.copy() / scale, minimum_margin


def detect_card_outline(rgb: np.ndarray, look: np.ndarray | None = None) -> dict:
    """Find the card quadrilateral in an RGB uint8 photo.

    ``look`` is the picture edges are traced in (defaults to rgb). Border colour
    and its widths are always read from ``rgb``.
    """
    if look is None or np.shape(look) != np.shape(rgb):
        look = rgb
    own_look = look is rgb
    h, w = rgb.shape[:2]
    if min(h, w) < MIN_PHOTO_SIDE:
        raise DetectionError("image is too small to grade")

    k = min(1.0, DETECT_SIDE / float(max(h, w)))
    work = look if k >= 1.0 else resize_rgb(look, int(round(w * k)), int(round(h * k)))
    colour_work = work if look is rgb else (
        rgb if k >= 1.0 else resize_rgb(rgb, int(round(w * k)), int(round(h * k)))
    )
    wh, ww = work.shape[:2]

    seg_quad, rms, inlier_ratio, coverage = _foreground_fit(work)
    try:
        rot = rotation_rectangle(work)
    except Exception:  # noqa: BLE001 - fall back to the segmented outline
        rot = None
    quad, method = _choose_quad(seg_quad, rms, rot, own_look, wh, ww)
    quad, side_fit = refine_outline_sides(work, quad, band_frac=LINE_REFINE_BAND_FRAC)
    quad, border_snap = _snap_border(colour_work, quad, method, rms, own_look, wh, ww)
    quad, square_fix = _square_outline_corners(work, quad)
    _validate_detected_quad(quad, wh, ww)

    lengths = side_lengths(quad)
    width = float((lengths[0] + lengths[2]) * 0.5)
    height = float((lengths[1] + lengths[3]) * 0.5)
    aspect = height / max(width, 1e-6)
    aspect_err = abs(aspect - CARD_ASPECT) / CARD_ASPECT
    confidence, inlier_ratio, rms = _outline_confidence(method, rot, inlier_ratio, rms, aspect_err)
    support = _outline_support_score(colour_work, quad)
    confidence = float(max(
        confidence, float(np.clip((support - SUPPORT_CONF_FLOOR) / SUPPORT_CONF_SPAN, 0.0, 1.0))
    ))
    border = _border_summary(colour_work, quad, k)
    boundary_quad, bevel_quad, minimum_margin = _boundary_quads(quad, lengths, wh, ww, k)
    reference_quad = seg_quad if method.startswith("seg") else rot["quad"]
    return {
        "quad": boundary_quad,
        "bevel_quad": bevel_quad,
        "boundary_margin_px": round(minimum_margin, 2),
        "confidence": confidence,
        "rms": rms,
        "inlier_ratio": inlier_ratio,
        "coverage": coverage,
        "aspect": aspect,
        "aspect_error": aspect_err,
        "method": method,
        "side_fit": side_fit,
        "border_snap": border_snap,
        "square_fix": square_fix,
        "support": round(support, 3),
        "angle": rot["angle"] if (method == "rotation+line-fit" and rot) else 0.0,
        "right_angle_error": round(_right_angle_error(reference_quad), 4),
        "border": border,
    }


def fallback_quad(rgb: np.ndarray, inset: float = 0.06) -> np.ndarray:
    """The default card box: a 90-degree rectangle at the card's 2.5 x 3.5 ratio.

    It is the starting outline when the card has not been positively found, so
    the first box on the photo always has the shape of a card. It is centred on
    the photo and is as large as fits with at least ``inset`` of the frame kept
    free on each side.
    """
    h, w = rgb.shape[:2]
    room_w = max(float(w) * (1.0 - 2.0 * inset), 1.0)
    room_h = max(float(h) * (1.0 - 2.0 * inset), 1.0)
    if room_h / room_w > CARD_ASPECT:
        width = room_w
        height = width * CARD_ASPECT
    else:
        height = room_h
        width = height / CARD_ASPECT
    cx = (w - 1) * 0.5
    cy = (h - 1) * 0.5
    x0, x1 = cx - width * 0.5, cx + width * 0.5
    y0, y1 = cy - height * 0.5, cy + height * 0.5
    return np.array([[x0, y0], [x1, y0], [x1, y1], [x0, y1]], dtype=np.float64)


def validate_quad(rgb: np.ndarray, quad) -> np.ndarray:
    q = order_quad(np.asarray(quad, dtype=np.float64).reshape(4, 2))
    h, w = rgb.shape[:2]
    if not np.isfinite(q).all():
        raise DetectionError("outline contains invalid numbers")
    if (q[:, 0] < -2).any() or (q[:, 1] < -2).any() or (q[:, 0] > w + 2).any() or (q[:, 1] > h + 2).any():
        raise DetectionError("outline extends outside the photo")
    lengths = side_lengths(q)
    if lengths.min() < 60:
        raise DetectionError("outline is too small")
    if polygon_area(q) < 0.02 * w * h:
        raise DetectionError("outline covers too little of the photo")
    return q


# ---------------------------------------------------------------------------
# printed inner frame
# ---------------------------------------------------------------------------

def _difference_profile(profile: np.ndarray, half: int = 3) -> np.ndarray:
    """Central colour difference along a profile; peaks on colour steps."""
    n = profile.shape[0]
    out = np.zeros(n, dtype=np.float32)
    if n <= 2 * half + 2:
        return out
    d = np.abs(profile[half:-half] - profile[:-2 * half]).sum(axis=1)
    out[half : half + d.shape[0]] = d
    return box_blur(out, 2)


def _peak_in_window(profile: np.ndarray, lo: int, hi: int) -> tuple[int, float]:
    lo = int(np.clip(lo, 2, len(profile) - 3))
    hi = int(np.clip(hi, lo + 1, len(profile) - 2))
    window = profile[lo:hi]
    if window.size == 0:
        return int((lo + hi) // 2), 0.0
    idx = int(np.argmax(window)) + lo
    peak = float(profile[idx])
    baseline = float(np.median(profile[lo:hi])) + 1e-3
    return idx, peak / baseline


FRAME_EDGE_MARGIN = 0.012   # of the card width
FRAME_EDGE_MIN = 12         # px, so a small rectified card keeps the same guard
FRAME_BAND_LO = 0.20        # share of card skipped before sampling a frame profile
FRAME_BAND_HI = 0.80
FRAME_LEFT_LIMIT = 0.32     # search windows for the four frame lines
FRAME_RIGHT_LIMIT = 0.68
FRAME_TOP_LIMIT = 0.30
FRAME_BOTTOM_LIMIT = 0.70
FRAME_CLAMP_EDGE_PX = 4     # px minimum distance from the card edge
FRAME_SPLIT_MIN = 0.45      # plausible frame lines stay out of the middle cross
FRAME_SPLIT_MAX = 0.55
FRAME_CONF_FLOOR = 1.5      # peak-to-baseline ratio mapped to confidence
FRAME_CONF_SPAN = 3.0


def suggest_inner_frame(rgb: np.ndarray) -> dict:
    """Estimate the four inner-frame line positions, in rectified pixels."""
    h, w = rgb.shape[:2]
    f = rgb.astype(np.float32)

    row_band = f[int(FRAME_BAND_LO * h) : int(FRAME_BAND_HI * h), :, :]
    col_profile = np.median(row_band, axis=0) if row_band.size else np.median(f, axis=0)
    col_steps = _difference_profile(col_profile)

    col_band = f[:, int(FRAME_BAND_LO * w) : int(FRAME_BAND_HI * w), :]
    row_profile = np.median(col_band, axis=1) if col_band.size else np.median(f, axis=1)
    row_steps = _difference_profile(row_profile)

    # Never start on the card's own edge. A worn edge whitens, and that whitened
    # strip is the brightest step in the profile: a suggestion that locked onto it
    # put the "inner frame" a few pixels inside the card edge, which both moved the
    # centering counts and shrank the border band the edges and corners are
    # measured in to almost nothing.
    margin_x = max(FRAME_EDGE_MIN, int(round(FRAME_EDGE_MARGIN * w)))
    margin_y = max(FRAME_EDGE_MIN, int(round(FRAME_EDGE_MARGIN * h)))
    left_x, left_conf = _peak_in_window(col_steps, margin_x, int(FRAME_LEFT_LIMIT * w))
    right_x, right_conf = _peak_in_window(col_steps, int(FRAME_RIGHT_LIMIT * w), w - margin_x)
    top_y, top_conf = _peak_in_window(row_steps, margin_y, int(FRAME_TOP_LIMIT * h))
    bottom_y, bottom_conf = _peak_in_window(row_steps, int(FRAME_BOTTOM_LIMIT * h), h - margin_y)
    left_x = int(np.clip(left_x, FRAME_CLAMP_EDGE_PX, FRAME_SPLIT_MIN * w))
    right_x = int(np.clip(right_x, FRAME_SPLIT_MAX * w, w - FRAME_CLAMP_EDGE_PX))
    top_y = int(np.clip(top_y, FRAME_CLAMP_EDGE_PX, FRAME_SPLIT_MIN * h))
    bottom_y = int(np.clip(bottom_y, FRAME_SPLIT_MAX * h, h - FRAME_CLAMP_EDGE_PX))
    return {
        "left": float(left_x),
        "right": float(right_x),
        "top": float(top_y),
        "bottom": float(bottom_y),
        "confidence": {
            "left": clip01((left_conf - FRAME_CONF_FLOOR) / FRAME_CONF_SPAN),
            "right": clip01((right_conf - FRAME_CONF_FLOOR) / FRAME_CONF_SPAN),
            "top": clip01((top_conf - FRAME_CONF_FLOOR) / FRAME_CONF_SPAN),
            "bottom": clip01((bottom_conf - FRAME_CONF_FLOOR) / FRAME_CONF_SPAN),
        },
    }


# ---------------------------------------------------------------------------
# bow / warp guide
# ---------------------------------------------------------------------------

BOW_SAMPLES = 15               # points traced along each side
BOW_WARN_PCT = 0.6             # bow share of card width that warns
CARD_BOW_BAND_FRAC = 0.030     # of the photo width: initial band around the quad
CARD_BOW_PASSES = 2            # second pass follows the first fit into a big bow
CARD_BOW_MAX_BAND_FRAC = 0.075  # widest search band as a share of photo width
CARD_BOW_MIN_SAMPLES = 5       # samples needed for a quadratic fit
CARD_BOW_BAND_RANGE = (8, 44)  # px clamp on the search band
CARD_BOW_OUTLIER_K = 3.0
CARD_BOW_MIN_RESIDUAL_PX = 1.0
CARD_CORNER_COARSE_SEARCH = 0.18   # side parameter radius around each corner
CARD_CORNER_COARSE_PX = 9.0        # px crossing distance accepted on coarse pass
CARD_CORNER_FINE_SEARCH = 0.012
CARD_CORNER_FINE_PX = 4.0          # px crossing distance accepted on fine pass


def _fg_runs(values: np.ndarray) -> tuple[int, int]:
    """Outer end of the longest run of foreground samples along one ray."""
    best_end = -1
    best_len = 0
    start = None
    for i, hit in enumerate(values):
        if hit and start is None:
            start = i
        elif not hit and start is not None:
            if i - start > best_len:
                best_len = i - start
                best_end = i - 1
            start = None
    if start is not None and values.size - start > best_len:
        best_end = values.size - 1
    return best_end, best_len


def _trace_offsets(fg_sample, p0, p1, outward, band: int, centre=None):
    """Offsets of the card edge along one side, relative to the outline.

    ``centre`` is where the previous pass found the edge; the ray is then
    searched around that prediction, so a bow larger than one search band is
    still followed instead of being cut off at the band's end.
    ``fg_sample`` returns the bilinear foreground level at sampled points.
    """
    ss = np.arange(-band, band + 1, dtype=np.float64)
    ts: list[float] = []
    offs: list[float] = []
    for t in np.linspace(0.1, 0.9, BOW_SAMPLES):
        base = p0 + (p1 - p0) * t
        c = 0.0 if centre is None else float(centre(t))
        xs = base[0] + (ss + c) * outward[0]
        ys = base[1] + (ss + c) * outward[1]
        vals = fg_sample(xs[None, :], ys[None, :])[0]
        end, run = _fg_runs(vals >= 0.5)
        # An edge outside the band is not an edge: the run must both start and
        # finish inside the searched ray, or the band end would be read as the
        # card's boundary and bend it by the whole band.
        if end <= 0 or end >= ss.size - 1 or run < 5:
            continue
        # the card is the longest run of card-coloured samples on the ray; its
        # outer end is the edge, interpolated across the half-level
        edge = float(ss[end])
        if end + 1 < ss.size and vals[end] >= 0.5 > vals[end + 1]:
            span = float(vals[end] - vals[end + 1]) or 1.0
            edge += float((vals[end] - 0.5) / span * (ss[end + 1] - ss[end]))
        ts.append(float(t))
        offs.append(c + edge)
    return np.asarray(ts), np.asarray(offs)


def _curve_point(side: dict, t: float) -> np.ndarray:
    """A point on a traced side curve, in photo coordinates."""
    p0 = np.asarray(side["p0"], dtype=np.float64)
    p1 = np.asarray(side["p1"], dtype=np.float64)
    point = p0 + (p1 - p0) * t
    if side["found"]:
        normal = np.asarray(side["normal"], dtype=np.float64)
        point = point + normal * float(np.polyval(side["coef"], t))
    return point


def _curve_corner(a: dict, ta: float, b: dict, tb: float):
    """Where two traced sides cross, refined from a coarse search.

    The fit is valid along the middle of a side; the corner is where its
    extension meets the neighbouring side's extension. That is the sharp corner
    of the card, which is the point the rectangle should be pinned to.
    """
    if not (a["found"] and b["found"]):
        return None

    def closest(us, vs):
        pa = np.array([_curve_point(a, u) for u in us])
        pb = np.array([_curve_point(b, v) for v in vs])
        d = ((pa[:, None, :] - pb[None, :, :]) ** 2).sum(axis=2)
        i, j = np.unravel_index(int(np.argmin(d)), d.shape)
        return float(np.sqrt(d[i, j])), us[i], vs[j], (pa[i] + pb[j]) * 0.5

    # A detected quad can sit well inside a strongly bowed card, so the
    # neighbouring side may cross it far from its own end. The search stays
    # local to that end but wide enough to reach the real corner.
    dist, u, v, point = closest(
        ta + np.linspace(-CARD_CORNER_COARSE_SEARCH, CARD_CORNER_COARSE_SEARCH, 25),
        tb + np.linspace(-CARD_CORNER_COARSE_SEARCH, CARD_CORNER_COARSE_SEARCH, 25),
    )
    if dist > CARD_CORNER_COARSE_PX:
        return None
    dist2, u, v, point = closest(
        u + np.linspace(-CARD_CORNER_FINE_SEARCH, CARD_CORNER_FINE_SEARCH, 9),
        v + np.linspace(-CARD_CORNER_FINE_SEARCH, CARD_CORNER_FINE_SEARCH, 9),
    )
    if dist2 > CARD_CORNER_FINE_PX:
        return None
    return point


def _foreground_sampler(arr: np.ndarray, bg: np.ndarray, thr: float):
    """Bilinear foreground-mask sampler, computed only at queried points."""
    h, w = arr.shape[:2]

    def fg_at(yy, xx):
        px = np.asarray(arr[yy, xx], dtype=np.float32)
        dist = np.sqrt(np.sum((px - bg) ** 2, axis=-1))
        return (dist >= thr).astype(np.float32)[..., None]

    def sample_fg(x, y):
        xs = np.clip(np.asarray(x, dtype=np.float32) - 0.5, 0.0, w - 1.001)
        ys = np.clip(np.asarray(y, dtype=np.float32) - 0.5, 0.0, h - 1.001)
        x0 = xs.astype(np.int32)
        y0 = ys.astype(np.int32)
        x1 = np.minimum(x0 + 1, w - 1)
        y1 = np.minimum(y0 + 1, h - 1)
        fx = (xs - x0)[..., None]
        fy = (ys - y0)[..., None]
        top = fg_at(y0, x0) * (1.0 - fx) + fg_at(y0, x1) * fx
        bot = fg_at(y1, x0) * (1.0 - fx) + fg_at(y1, x1) * fx
        return (top * (1.0 - fy) + bot * fy)[..., 0]

    return sample_fg


def _trace_fit_side(sample_fg, p0: np.ndarray, p1: np.ndarray, outward: np.ndarray,
                    band: int, width: int):
    """Fit a quadratic to the card edge along one side, widening if needed."""
    span = band
    ts, offs = _trace_offsets(sample_fg, p0, p1, outward, span)
    fit = _bow_curve(ts, offs) if ts.size >= CARD_BOW_MIN_SAMPLES else None
    max_span = int(CARD_BOW_MAX_BAND_FRAC * width)
    while fit is None and span < max_span:
        span = int(min(round(span * 1.6), max_span))
        ts, offs = _trace_offsets(sample_fg, p0, p1, outward, span)
        fit = _bow_curve(ts, offs) if ts.size >= CARD_BOW_MIN_SAMPLES else None
    if fit is not None and CARD_BOW_PASSES > 1:
        coef = fit["coef"]
        ts2, offs2 = _trace_offsets(
            sample_fg, p0, p1, outward, span, centre=lambda t: float(np.polyval(coef, t))
        )
        fit2 = _bow_curve(ts2, offs2) if ts2.size >= CARD_BOW_MIN_SAMPLES else None
        if fit2 is not None:
            fit = fit2
    return fit


def _traced_corners(traced: dict, q: np.ndarray, band: int) -> dict:
    """Cross traced side curves at the corners, clamped to the local band."""
    top, right = traced["top"], traced["right"]
    bottom, left = traced["bottom"], traced["left"]
    specs = (
        ("tl", 0, top, 0.0, left, 0.0),
        ("tr", 1, top, 1.0, right, 0.0),
        ("bl", 3, bottom, 0.0, left, 1.0),
        ("br", 2, bottom, 1.0, right, 1.0),
    )
    limit = 2.5 * band
    corner_points = {}
    for name, index, sa, ta, sb, tb in specs:
        point = _curve_corner(sa, ta, sb, tb)
        if point is None:
            # One side may be missing; move the outline corner by each side's
            # end offset along that side's normal only.
            point = q[index].copy()
            for side, end in ((sa, ta), (sb, tb)):
                if side["found"]:
                    normal = np.asarray(side["normal"], dtype=np.float64)
                    point = point + normal * float(np.polyval(side["coef"], end))
        shift = point - q[index]
        length = float(np.hypot(shift[0], shift[1]))
        if length > limit:
            point = q[index] + shift * (limit / length)
        corner_points[name] = point
    return corner_points


def _rebase_traced_sides(traced: dict, corner_points: dict) -> None:
    """Express each side curve as the bow between its two traced corners."""
    for side in traced.values():
        if not side["found"]:
            continue
        e0 = float(np.polyval(side["coef"], 0.0))
        e1 = float(np.polyval(side["coef"], 1.0))
        side["coef"] = side["coef"] - np.array([0.0, e1 - e0, e0])
    for name, p0_name, p1_name in (("top", "tl", "tr"), ("right", "tr", "br"),
                                  ("bottom", "bl", "br"), ("left", "tl", "bl")):
        traced[name]["p0"] = corner_points[p0_name].tolist()
        traced[name]["p1"] = corner_points[p1_name].tolist()


def trace_card_sides(rgb: np.ndarray, quad, bg_color, bg_spread: float) -> dict:
    """Follow the card's boundary on each side of an outline and fit its bow."""
    arr = np.asarray(rgb)
    h, w = arr.shape[:2]
    bg = np.asarray(bg_color, dtype=np.float32).reshape(3)
    thr = float(np.clip(4.0 * bg_spread, 26.0, 70.0))
    sample_fg = _foreground_sampler(arr, bg, thr)

    q = order_quad(quad).astype(np.float64)
    centre = q.mean(axis=0)
    band = int(np.clip(round(CARD_BOW_BAND_FRAC * w), *CARD_BOW_BAND_RANGE))
    sides = (("top", 0, 1), ("right", 1, 2), ("bottom", 3, 2), ("left", 0, 3))
    traced: dict[str, dict] = {}
    for name, i0, i1 in sides:
        p0, p1 = q[i0], q[i1]
        outward = (p0 + p1) * 0.5 - centre
        length = float(np.hypot(outward[0], outward[1])) or 1.0
        outward = outward / length
        fit = _trace_fit_side(sample_fg, p0, p1, outward, band, w)
        traced[name] = {
            "found": fit is not None,
            "coef": fit["coef"] if fit else None,
            "normal": outward.tolist(),
            "p0": p0.tolist(),
            "p1": p1.tolist(),
            "bow_px": round(float(fit["sagitta"]), 1) if fit else 0.0,
        }

    corner_points = _traced_corners(traced, q, band)
    _rebase_traced_sides(traced, corner_points)
    corners = [corner_points["tl"], corner_points["tr"],
               corner_points["br"], corner_points["bl"]]
    quad_ok = is_convex(np.array(corners)) and polygon_area(np.array(corners)) > 0.0
    found = sum(1 for side in traced.values() if side["found"])
    worst = max((side["bow_px"] for side in traced.values()), default=0.0)
    return {
        "sides": traced,
        "found": found if quad_ok else 0,
        "worst_px": round(float(worst), 1),
        "corners": {name: [round(float(pt[0]), 1), round(float(pt[1]), 1)]
                    for name, pt in corner_points.items()},
        "band_px": band,
    }


def _bow_curve(ts: np.ndarray, offs: np.ndarray):
    """Quadratic through offsets along a side, with MAD outlier rejection."""
    keep = np.ones(ts.size, dtype=bool)
    coef = None
    for _ in range(3):
        if int(keep.sum()) < CARD_BOW_MIN_SAMPLES:
            return None
        coef = np.polyfit(ts[keep], offs[keep], 2)
        resid = offs - np.polyval(coef, ts)
        med = float(np.median(resid[keep]))
        mad = float(np.median(np.abs(resid[keep] - med)) * 1.4826)
        nxt = np.abs(resid - med) <= max(CARD_BOW_MIN_RESIDUAL_PX, CARD_BOW_OUTLIER_K * mad)
        if np.array_equal(nxt, keep):
            break
        keep = nxt
    if coef is None or int(keep.sum()) < CARD_BOW_MIN_SAMPLES:
        return None
    span = np.linspace(0.0, 1.0, 33)
    curve = np.polyval(coef, span)
    chord = curve[0] + (curve[-1] - curve[0]) * span
    return {
        "coef": coef,
        "sagitta": float(np.max(np.abs(curve - chord))),
        "kept": int(keep.sum()),
        "samples": int(ts.size),
    }


def _trace_frame_line(f: np.ndarray, base: float, vertical: bool, side_len: int,
                      cross_len: int, band: int):
    """Follow one printed frame line along its side and fit its curve."""
    centre = int(round(base))
    if cross_len < 2 * band + 1:
        return None
    # The search window follows the line as it moves, so a bow larger than the
    # band is still tracked from one sample to the next instead of being lost at
    # the edge of a fixed window.
    track = 0.0
    ts: list[float] = []
    offs: list[float] = []
    for t in np.linspace(0.1, 0.9, BOW_SAMPLES):
        i = int(round(float(t) * (side_len - 1)))
        base_i = centre + int(round(track))
        start = int(np.clip(base_i - band, 0, cross_len - 2 * band - 1))
        sample = f[i, start:start + 2 * band, :] if vertical else f[start:start + 2 * band, i, :]
        steps = _difference_profile(sample)
        best = int(np.argmax(steps - 0.3 * np.abs(np.arange(steps.size) - (base_i - start))))
        if float(steps[best]) <= 4.0:
            continue
        # A blurred step peaks over a few pixels; the centre of that plateau is
        # the line, while the peak alone leans towards the window's middle.
        lo = max(0, best - 3)
        hi = min(steps.size, best + 4)
        weights = steps[lo:hi].astype(np.float64)
        total = float(weights.sum())
        if total <= 0.0:
            continue
        centroid = float((np.arange(lo, hi) * weights).sum() / total)
        offset = float(start + centroid - centre)
        track = 0.6 * track + 0.4 * offset
        ts.append(float(t))
        offs.append(offset)
    if len(ts) < 5:
        return None
    return _bow_curve(np.asarray(ts), np.asarray(offs))


def _inner_border_entry(a: np.ndarray, base: float, vertical: bool, side_len: int,
                        cross_len: int, band: int, h: int, w: int) -> dict:
    """Traced inner frame line of one side, with points and mean position."""
    fit = _trace_frame_line(a, base, vertical, side_len, cross_len, band)
    if not fit:
        return {"found": False, "bow_px": 0.0, "points": []}
    t = np.linspace(0.03, 0.97, 17)
    off = np.polyval(fit["coef"], t)
    if vertical:
        points = [[base + dx, float(tt) * (h - 1)] for dx, tt in zip(off, t)]
    else:
        points = [[float(tt) * (w - 1), base + dx] for dx, tt in zip(off, t)]
    mean_offset = float(np.mean(np.polyval(fit["coef"], np.linspace(0.0, 1.0, 33))))
    return {
        "found": True,
        "bow_px": round(fit["sagitta"], 1),
        "mean_px": round(base + mean_offset, 1),
        "mean_offset": round(mean_offset, 2),
        "points": [[round(float(x), 1), round(float(y), 1)] for x, y in points],
    }


def _outer_bow_points(name: str, w: int, h: int, t: np.ndarray, sag: np.ndarray):
    """Outer-edge points for one side from the fitted sag values."""
    if name == "left":
        return [[depth, float(tt) * (h - 1)] for depth, tt in zip(sag, t)]
    if name == "right":
        return [[w - 1 - depth, float(tt) * (h - 1)] for depth, tt in zip(sag, t)]
    if name == "top":
        return [[float(tt) * (w - 1), depth] for depth, tt in zip(sag, t)]
    return [[float(tt) * (w - 1), h - 1 - depth] for depth, tt in zip(sag, t)]


def _outer_border_entry(bglike: np.ndarray, name: str, vertical: bool, h: int, w: int,
                        cap: int, ts: np.ndarray) -> dict:
    """Trace the card's own edge on one side as background reaching in from the rim."""
    side_len = h if vertical else w
    depths = np.zeros(ts.size, dtype=np.float32)
    for k, t in enumerate(ts):
        i = int(round(float(t) * (side_len - 1)))
        run = 0
        for d in range(cap):
            if name == "left":
                hit = bglike[i, d]
            elif name == "right":
                hit = bglike[i, w - 1 - d]
            elif name == "top":
                hit = bglike[d, i]
            else:
                hit = bglike[h - 1 - d, i]
            if not hit:
                break
            run = d + 1
        depths[k] = run
    fit = _bow_curve(ts, depths)
    if not fit:
        return {"found": False, "bow_px": 0.0, "points": []}
    t = np.linspace(0.03, 0.97, 17)
    sag = np.maximum(np.polyval(fit["coef"], t), 0.0)
    points = _outer_bow_points(name, w, h, t, sag)
    return {
        "found": True,
        "bow_px": round(fit["sagitta"], 1),
        "points": [[round(float(x), 1), round(float(y), 1)] for x, y in points],
    }


def _worst_bow(inner: dict, outer: dict, w: int) -> dict:
    """Largest bow over both borders, as px and percent of card width."""
    worst = {"border": None, "side": None, "bow_px": 0.0, "bow_pct": 0.0}
    for border, group in (("inner", inner), ("outer", outer)):
        for name, side in group.items():
            if not side["found"] or side["bow_px"] <= worst["bow_px"]:
                continue
            worst = {
                "border": border,
                "side": name,
                "bow_px": side["bow_px"],
                "bow_pct": round(100.0 * side["bow_px"] / max(w, 1), 2),
            }
    return worst


def _bow_note(worst: dict) -> str | None:
    """Warn text for the worst bow, or None when it is within tolerance."""
    if not worst["border"] or worst["bow_pct"] < BOW_WARN_PCT:
        return None
    where = "printed inner border" if worst["border"] == "inner" else "outer edge"
    return (
        "the card looks bowed: its %s along the %s runs %.1f px off a straight "
        "line (%.1f%% of the card width). Each frame line is placed on the border "
        "averaged along its side, but a bow still shifts the projected borders, so "
        "lay the card flat and shoot again for a dependable grade"
        % (where, worst["side"], worst["bow_px"], worst["bow_pct"])
    )


BOW_FRAME_BAND_FRAC = 0.022     # of card width: search band for the inner line
BOW_FRAME_BAND_RANGE = (10, 48)  # px clamp on that band
BOW_EDGE_CAP_FRAC = 0.035       # of the short side: how far in the card edge is searched


def bow_profile(rgb: np.ndarray, frame: dict, bg_color, bg_spread: float) -> dict:
    """Trace the outer edge and printed inner border as curves on each side."""
    a = np.asarray(rgb, dtype=np.float32)
    h, w = a.shape[:2]
    band = int(np.clip(round(BOW_FRAME_BAND_FRAC * w), *BOW_FRAME_BAND_RANGE))
    sides = (("top", False), ("right", True), ("bottom", False), ("left", True))
    inner: dict[str, dict] = {}
    for name, vertical in sides:
        side_len, cross_len = (h, w) if vertical else (w, h)
        inner[name] = _inner_border_entry(a, float(frame[name]), vertical, side_len, cross_len, band, h, w)

    bg = np.asarray(bg_color, dtype=np.float32).reshape(3)
    thr = float(np.clip(4.0 * bg_spread, 26.0, 70.0))
    bglike = np.sqrt(np.sum((a - bg) ** 2, axis=2)) < thr
    cap = int(max(4.0, BOW_EDGE_CAP_FRAC * min(w, h)))
    ts = np.linspace(0.1, 0.9, BOW_SAMPLES)
    outer = {name: _outer_border_entry(bglike, name, vertical, h, w, cap, ts) for name, vertical in sides}
    worst = _worst_bow(inner, outer, w)
    return {"inner": inner, "outer": outer, "worst": worst, "note": _bow_note(worst), "band_px": band}


def average_frame(frame: dict, bow: dict, rect_w: float, rect_h: float) -> dict:
    """Put each inner-frame line on the mean position of its traced border."""
    out = {
        "left": float(frame["left"]),
        "right": float(frame["right"]),
        "top": float(frame["top"]),
        "bottom": float(frame["bottom"]),
        "confidence": dict(frame.get("confidence") or {}),
        "shift": {},
    }
    limits = {
        "left": (2.0, rect_w * 0.45),
        "right": (rect_w * 0.55, rect_w - 2.0),
        "top": (2.0, rect_h * 0.45),
        "bottom": (rect_h * 0.55, rect_h - 2.0),
    }
    for name, (lo, hi) in limits.items():
        side = ((bow or {}).get("inner") or {}).get(name) or {}
        if not side.get("found") or float(side.get("bow_px", 0.0)) < 1.0:
            continue
        mean = side.get("mean_px")
        if mean is None or not np.isfinite(mean):
            continue
        moved = float(np.clip(float(mean), lo, hi))
        out["shift"][name] = round(moved - out[name], 1)
        out[name] = round(moved, 1)
    return out


# ---------------------------------------------------------------------------
# capture quality
# ---------------------------------------------------------------------------

def capture_quality(rgb: np.ndarray, quad, source_rgb: np.ndarray, glare_pct: float) -> dict:
    h, w = rgb.shape[:2]
    lum = 0.299 * rgb[..., 0] + 0.587 * rgb[..., 1] + 0.114 * rgb[..., 2]
    inner = lum[int(0.1 * h) : int(0.9 * h), int(0.1 * w) : int(0.9 * w)]
    if inner.size < 100:
        inner = lum
    lap = (
        -4.0 * inner
        + np.roll(inner, 1, 0)
        + np.roll(inner, -1, 0)
        + np.roll(inner, 1, 1)
        + np.roll(inner, -1, 1)
    )
    blur = float(np.var(lap))
    lengths = side_lengths(np.asarray(quad, dtype=np.float64))
    width_px = float((lengths[0] + lengths[2]) * 0.5)

    warnings = []
    # card size in the photo is reported (card_width_px) but never warned about or gated on
    if blur < 18.0:
        warnings.append("image looks soft or out of focus")
    if glare_pct > 4.0:
        warnings.append(
            "%.1f%% of the card is glare - glare hides wear, consider a diffuse light"
            % glare_pct
        )
    return {
        "sharpness": round(blur, 2),
        "card_width_px": round(width_px, 1),
        "warnings": warnings,
    }
