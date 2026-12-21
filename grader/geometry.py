"""Projective geometry: quad ordering, homography, warping, line fitting."""

from __future__ import annotations

import numpy as np

# Nominal trading-card size: 2.5 x 3.5 in = 63.5 x 88.9 mm (5:7, aspect 1.4).
# TCG cards are often quoted as 63 x 88 mm, a rounding of the same size.
CARD_WIDTH_MM = 63.5
CARD_HEIGHT_MM = 88.9
CARD_ASPECT = 1.4  # CARD_HEIGHT_MM / CARD_WIDTH_MM
# Every wear measurement runs on a card rectified to this width; the height
# follows from the aspect ratio (1080 x 1512).
RECTIFIED_WIDTH = 1080


def order_quad(points) -> np.ndarray:
    """Order four points as top-left, top-right, bottom-right, bottom-left."""
    pts = np.asarray(points, dtype=np.float64).reshape(4, 2)
    centre = pts.mean(axis=0)
    ang = np.arctan2(pts[:, 1] - centre[1], pts[:, 0] - centre[0])
    pts = pts[np.argsort(ang)]
    start = int(np.argmin(pts.sum(axis=1)))
    return np.roll(pts, -start, axis=0)


def polygon_area(quad: np.ndarray) -> float:
    x = quad[:, 0]
    y = quad[:, 1]
    return float(abs(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1))) * 0.5)


def is_convex(quad: np.ndarray) -> bool:
    p = np.asarray(quad, dtype=np.float64)
    signs = []
    for i in range(4):
        a, b, c = p[i], p[(i + 1) % 4], p[(i + 2) % 4]
        cross = (b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0])
        signs.append(np.sign(cross))
    return abs(sum(signs)) == 4 and 0.0 not in signs


def side_lengths(quad: np.ndarray) -> np.ndarray:
    p = np.asarray(quad, dtype=np.float64)
    return np.array([np.linalg.norm(p[(i + 1) % 4] - p[i]) for i in range(4)])


# An automatic outline is a near rectangle: every corner within ten degrees of
# a right angle. A box the app builds on its own with a sharper or flatter
# corner is a wrong outline, not a tilted card.
BOX_CORNER_MIN_DEG = 80.0
BOX_CORNER_MAX_DEG = 100.0


def corner_angles(quad) -> np.ndarray:
    """Interior angle at each corner of a quad, in degrees."""
    p = np.asarray(quad, dtype=np.float64).reshape(4, 2)
    angles = np.zeros(4, dtype=np.float64)
    for i in range(4):
        a = p[(i - 1) % 4] - p[i]
        b = p[(i + 1) % 4] - p[i]
        den = float(np.linalg.norm(a) * np.linalg.norm(b))
        if den > 1e-12:
            cos = float(np.clip((a @ b) / den, -1.0, 1.0))
            angles[i] = float(np.degrees(np.arccos(cos)))
    return angles


def box_corners_ok(quad, low: float = BOX_CORNER_MIN_DEG, high: float = BOX_CORNER_MAX_DEG) -> bool:
    """True when every corner of the box is between ``low`` and ``high`` degrees."""
    p = np.asarray(quad, dtype=np.float64)
    if p.shape != (4, 2) or not np.isfinite(p).all():
        return False
    angles = corner_angles(p)
    return bool((angles >= low).all() and (angles <= high).all())


# A positive card find: the automatic box meets each side at 90 degrees and
# measures like the card's own 2.5 x 3.5. The tolerances leave room for the
# perspective of a hand-held photo.
BOX_RIGHT_ANGLE_TOL_DEG = 5.0
BOX_CARD_RATIO_TOL = 0.10


def box_card_ratio_error(quad) -> float:
    """How far a box's height/width is from the card's 2.5 x 3.5, as a fraction."""
    lengths = side_lengths(np.asarray(quad, dtype=np.float64).reshape(4, 2))
    width = float((lengths[0] + lengths[2]) * 0.5)
    height = float((lengths[1] + lengths[3]) * 0.5)
    if width <= 1e-9:
        return 1.0
    return abs(height / width / CARD_ASPECT - 1.0)


# ---------------------------------------------------------------------------
# homography
# ---------------------------------------------------------------------------

def homography(src, dst) -> np.ndarray:
    """3x3 matrix mapping the four ``src`` points onto the four ``dst`` points."""
    s = np.asarray(src, dtype=np.float64).reshape(4, 2)
    d = np.asarray(dst, dtype=np.float64).reshape(4, 2)
    a = np.zeros((8, 8), dtype=np.float64)
    b = np.zeros(8, dtype=np.float64)
    for i, ((x, y), (u, v)) in enumerate(zip(s, d)):
        a[2 * i] = [x, y, 1, 0, 0, 0, -u * x, -u * y]
        a[2 * i + 1] = [0, 0, 0, x, y, 1, -v * x, -v * y]
        b[2 * i] = u
        b[2 * i + 1] = v
    try:
        h = np.linalg.solve(a, b)
    except np.linalg.LinAlgError:
        h, *_ = np.linalg.lstsq(a, b, rcond=None)
    return np.append(h, 1.0).reshape(3, 3)


def inspect_homography(m: np.ndarray) -> float:
    """Largest |h| value, used to reject degenerate matrices."""
    return float(np.max(np.abs(m)))


# ---------------------------------------------------------------------------
# warping
# ---------------------------------------------------------------------------

def sample_bilinear(img: np.ndarray, x: np.ndarray, y: np.ndarray) -> np.ndarray:
    """Bilinear sample ``img`` at continuous coordinates (pixel centres at i+0.5)."""
    arr = np.asarray(img)
    h, w = arr.shape[:2]
    x = np.clip(np.asarray(x, dtype=np.float32) - 0.5, 0.0, w - 1.001)
    y = np.clip(np.asarray(y, dtype=np.float32) - 0.5, 0.0, h - 1.001)
    x0 = x.astype(np.int32)
    y0 = y.astype(np.int32)
    x1 = np.minimum(x0 + 1, w - 1)
    y1 = np.minimum(y0 + 1, h - 1)
    fx = x - x0
    fy = y - y0
    gx = (1.0 - fx)[..., None]
    fx = fx[..., None]
    gy = (1.0 - fy)[..., None]
    fy = fy[..., None]

    single = arr.ndim == 2
    if single:
        arr = arr[..., None]
    # Gather one neighbour at a time and blend it in place. The old form kept
    # every gathered neighbour and several 3-channel temporaries alive at
    # once, so a 24 MP warp added about 250 MB for a small rectified output.
    top = np.asarray(arr[y0, x0], dtype=np.float32)
    top *= gx
    tmp = np.asarray(arr[y0, x1], dtype=np.float32)
    tmp *= fx
    top += tmp
    bot = np.asarray(arr[y1, x0], dtype=np.float32)
    bot *= gx
    del tmp
    tmp = np.asarray(arr[y1, x1], dtype=np.float32)
    tmp *= fx
    bot += tmp
    top *= gy
    bot *= fy
    top += bot
    return top[..., 0] if single else top


def warp_to_rect_bowed(img: np.ndarray, sides: dict, out_w: int, out_h: int) -> np.ndarray:
    """Rectify a card whose four sides were traced as curves.

    Each side is the line between two corner points plus its traced offset along
    that side's outward normal. The four curves are stitched into a Coons patch,
    so a bowed card's middle is pulled onto the rectangle instead of crossing it.
    """
    top, right = sides["top"], sides["right"]
    bottom, left = sides["bottom"], sides["left"]
    u = (np.arange(out_w, dtype=np.float64) + 0.5) / out_w
    v = (np.arange(out_h, dtype=np.float64) + 0.5) / out_h

    def curve(side: dict, t: np.ndarray) -> np.ndarray:
        p0 = np.asarray(side["p0"], dtype=np.float64)
        p1 = np.asarray(side["p1"], dtype=np.float64)
        pts = p0[None, :] + (p1 - p0)[None, :] * t[:, None]
        coef = side.get("coef")
        if coef is not None:
            off = np.polyval(coef, t)
            pts = pts + np.asarray(side["normal"], dtype=np.float64)[None, :] * off[:, None]
        return pts

    t_curve = curve(top, u)
    b_curve = curve(bottom, u)
    l_curve = curve(left, v)
    r_curve = curve(right, v)
    tl = np.asarray(top["p0"], dtype=np.float64)
    tr = np.asarray(top["p1"], dtype=np.float64)
    bl = np.asarray(bottom["p0"], dtype=np.float64)
    br = np.asarray(bottom["p1"], dtype=np.float64)

    uu = u[None, :]
    vv = v[:, None]
    sx = (
        (1.0 - vv) * t_curve[None, :, 0] + vv * b_curve[None, :, 0]
        + (1.0 - uu) * l_curve[:, None, 0] + uu * r_curve[:, None, 0]
        - ((1.0 - uu) * (1.0 - vv) * tl[0] + uu * (1.0 - vv) * tr[0]
           + (1.0 - uu) * vv * bl[0] + uu * vv * br[0])
    )
    sy = (
        (1.0 - vv) * t_curve[None, :, 1] + vv * b_curve[None, :, 1]
        + (1.0 - uu) * l_curve[:, None, 1] + uu * r_curve[:, None, 1]
        - ((1.0 - uu) * (1.0 - vv) * tl[1] + uu * (1.0 - vv) * tr[1]
           + (1.0 - uu) * vv * bl[1] + uu * vv * br[1])
    )
    return sample_bilinear(img, sx, sy)


def warp_to_rect(img: np.ndarray, quad, out_w: int, out_h: int) -> np.ndarray:
    """Rectify the quadrilateral ``quad`` of ``img`` into an out_w x out_h image."""
    dst = np.array([[0.0, 0.0], [out_w, 0.0], [out_w, out_h], [0.0, out_h]])
    m = homography(quad, dst)
    if inspect_homography(m) == 0 or not np.isfinite(m).all():
        raise ValueError("degenerate card outline")
    inv = np.linalg.inv(m)

    xs = np.arange(out_w, dtype=np.float32) + 0.5
    ys = np.arange(out_h, dtype=np.float32) + 0.5
    gx, gy = np.meshgrid(xs, ys)
    den = inv[2, 0] * gx + inv[2, 1] * gy + inv[2, 2]
    den = np.where(np.abs(den) < 1e-9, 1e-9, den)
    sx = (inv[0, 0] * gx + inv[0, 1] * gy + inv[0, 2]) / den
    sy = (inv[1, 0] * gx + inv[1, 1] * gy + inv[1, 2]) / den
    return sample_bilinear(img, sx, sy)


# ---------------------------------------------------------------------------
# lines
# ---------------------------------------------------------------------------

def fit_line(points: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Total-least-squares line through points -> (centroid, unit direction)."""
    pts = np.asarray(points, dtype=np.float64)
    c = pts.mean(axis=0)
    d = pts - c
    # 2x2 covariance, eigenvector of the largest eigenvalue is the direction
    cov = d.T @ d
    w, v = np.linalg.eigh(cov)
    return c, v[:, int(np.argmax(w))]


def line_intersect(c1, d1, c2, d2) -> np.ndarray | None:
    a = np.array([[d1[0], -d2[0]], [d1[1], -d2[1]]], dtype=np.float64)
    b = np.asarray(c2, dtype=np.float64) - np.asarray(c1, dtype=np.float64)
    det = a[0, 0] * a[1, 1] - a[0, 1] * a[1, 0]
    if abs(det) < 1e-9:
        return None
    t = (b[0] * a[1, 1] - b[1] * a[0, 1]) / det
    return np.asarray(c1, dtype=np.float64) + t * np.asarray(d1, dtype=np.float64)


def point_line_distance(points: np.ndarray, c: np.ndarray, d: np.ndarray) -> np.ndarray:
    n = np.array([-d[1], d[0]], dtype=np.float64)
    return (np.asarray(points, dtype=np.float64) - c) @ n


def rectified_scale(quad, out_w: int) -> float:
    """Source pixels per rectified pixel, used to report true photo pixel counts."""
    lengths = side_lengths(quad)
    mean_width = float((lengths[0] + lengths[2]) * 0.5)
    if mean_width <= 1e-6:
        return 1.0
    return mean_width / float(out_w)
