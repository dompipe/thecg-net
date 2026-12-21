"""Synthetic card photos with known geometry and known damage.

These make the measurements testable without a camera: borders are known to the
pixel, scratches have known length and contrast, chips are known triangles.
"""

from __future__ import annotations

import io

import numpy as np
from PIL import Image

from grader.geometry import homography, order_quad, sample_bilinear

MAT = (32, 35, 40)
BORDER = (242, 238, 226)


def hsv_to_rgb(h: np.ndarray, s: np.ndarray, v: np.ndarray) -> np.ndarray:
    i = np.floor(h * 6.0).astype(np.int32) % 6
    f = h * 6.0 - np.floor(h * 6.0)
    p = v * (1.0 - s)
    q = v * (1.0 - f * s)
    t = v * (1.0 - (1.0 - f) * s)
    out = np.zeros(h.shape + (3,), dtype=np.float32)
    for idx, (r, g, b) in enumerate(
        [(v, t, p), (q, v, p), (p, v, t), (p, q, v), (t, p, v), (v, p, q)]
    ):
        m = i == idx
        out[m, 0] = r[m]
        out[m, 1] = g[m]
        out[m, 2] = b[m]
    return out * 255.0


def draw_line(arr: np.ndarray, p0, p1, width: float, colour, softness: float = 1.4) -> None:
    h, w = arr.shape[:2]
    x0, y0 = p0
    x1, y1 = p1
    pad = int(width + 4)
    xa = max(0, int(min(x0, x1)) - pad)
    xb = min(w, int(max(x0, x1)) + pad)
    ya = max(0, int(min(y0, y1)) - pad)
    yb = min(h, int(max(y0, y1)) + pad)
    ys, xs = np.mgrid[ya:yb, xa:xb]
    dx = x1 - x0
    dy = y1 - y0
    seg = dx * dx + dy * dy
    t = ((xs - x0) * dx + (ys - y0) * dy) / max(seg, 1e-6)
    t = np.clip(t, 0.0, 1.0)
    dist = np.hypot(xs - (x0 + t * dx), ys - (y0 + t * dy))
    alpha = np.clip((width * 0.5 + softness - dist) / softness, 0.0, 1.0)[..., None]
    region = arr[ya:yb, xa:xb]
    arr[ya:yb, xa:xb] = region * (1.0 - alpha) + np.asarray(colour, np.float32) * alpha


def make_card(
    width: int = 900,
    borders=(60, 90, 46, 46),
    seed: int = 7,
    scratches=(),
    chip=None,
    foil=None,
    art_contrast: float = 1.0,
    round_corners: float = 0.0,
    border_colour=None,
) -> tuple[np.ndarray, dict]:
    """Build a card image. ``borders`` is (left, right, top, bottom) in pixels.

    ``border_colour`` draws the printed border in another colour, so a card whose
    border matches the bed it lies on can be made too.
    """
    left, right, top, bottom = borders
    height = int(round(width * 1.4))
    rng = np.random.default_rng(seed)
    colour = BORDER if border_colour is None else border_colour
    arr = np.full((height, width, 3), colour, dtype=np.float32)

    ix0, ix1 = left, width - right
    iy0, iy1 = top, height - bottom
    ys, xs = np.mgrid[iy0:iy1, ix0:ix1]
    u = (xs - ix0) / max(ix1 - ix0 - 1, 1)
    v = (ys - iy0) / max(iy1 - iy0 - 1, 1)
    base = np.zeros(u.shape + (3,), np.float32)
    base[..., 0] = 26 + 26 * u
    base[..., 1] = 58 + 40 * v
    base[..., 2] = 108 + 30 * (1 - u)
    base *= art_contrast

    for _ in range(7):
        cx = ix0 + rng.uniform(0.1, 0.9) * (ix1 - ix0)
        cy = iy0 + rng.uniform(0.1, 0.9) * (iy1 - iy0)
        rad = rng.uniform(40, 130)
        d = np.hypot(xs - cx, ys - cy)
        # smooth (parabolic) band, no cusp, so the art itself is not line-like
        ring = np.clip(1.0 - ((d - rad) / 9.0) ** 2, 0, 1) ** 2
        base += ring[..., None] * np.array([60, 70, 70], np.float32) * 0.45

    base += rng.normal(0, 4.0, base.shape)
    arr[iy0:iy1, ix0:ix1] = np.clip(base, 0, 255)

    for sc in scratches:
        x0, y0, x1, y1 = sc["from"] + sc["to"]
        colour = sc.get("colour", (250, 250, 248))
        draw_line(arr, (ix0 + x0, iy0 + y0), (ix0 + x1, iy0 + y1), sc.get("width", 2.0), colour)

    if chip:
        corner, size = chip
        # chip the card corner itself (missing material), not the art corner
        x0 = 0 if "l" in corner else width - 1
        y0 = 0 if corner[0] == "t" else height - 1
        sx = 1 if "l" in corner else -1
        sy = 1 if corner[0] == "t" else -1
        tri = np.array([[x0, y0], [x0 + sx * size, y0], [x0, y0 + sy * size]], np.float32)
        _fill_polygon(arr, tri, MAT)

    if foil:
        x0, y0, x1, y1 = foil
        fy, fx = np.mgrid[iy0 + y0 : iy0 + y1, ix0 + x0 : ix0 + x1]
        hue = rng.random(fx.shape)
        sat = np.full(fx.shape, 0.85, np.float32)
        val = np.full(fx.shape, 0.92, np.float32)
        arr[iy0 + y0 : iy0 + y1, ix0 + x0 : ix0 + x1] = hsv_to_rgb(hue, sat, val)

    if round_corners:
        # real cards have rounded corners; the mat shows through them
        ys, xs = np.mgrid[0:height, 0:width]
        cx = np.clip(xs, round_corners, width - 1 - round_corners)
        cy = np.clip(ys, round_corners, height - 1 - round_corners)
        arr[np.hypot(xs - cx, ys - cy) > round_corners] = MAT

    return np.clip(arr, 0, 255).astype(np.uint8), {
        "width": width,
        "height": height,
        "borders": borders,
        "art": (ix0, iy0, ix1, iy1),
    }


def _fill_polygon(arr: np.ndarray, tri: np.ndarray, colour) -> None:
    h, w = arr.shape[:2]
    x0 = max(0, int(np.floor(tri[:, 0].min())))
    x1 = min(w, int(np.ceil(tri[:, 0].max())) + 1)
    y0 = max(0, int(np.floor(tri[:, 1].min())))
    y1 = min(h, int(np.ceil(tri[:, 1].max())) + 1)
    ys, xs = np.mgrid[y0:y1, x0:x1]
    (ax, ay), (bx, by), (cx, cy) = tri[0], tri[1], tri[2]
    d = (by - cy) * (ax - cx) + (cx - bx) * (ay - cy)
    l1 = ((by - cy) * (xs - cx) + (cx - bx) * (ys - cy)) / d
    l2 = ((cy - ay) * (xs - cx) + (ax - cx) * (ys - cy)) / d
    l3 = 1.0 - l1 - l2
    inside = (l1 >= 0) & (l2 >= 0) & (l3 >= 0)
    region = arr[y0:y1, x0:x1]
    region[inside] = np.asarray(colour, np.float32)


def rotated_quad(cx, cy, card_w, card_h, angle_deg=0.0, scale=1.0, perspective=0.0) -> np.ndarray:
    w = card_w * scale
    h = card_h * scale
    pts = np.array(
        [[-w / 2, -h / 2], [w / 2, -h / 2], [w / 2, h / 2], [-w / 2, h / 2]], dtype=np.float64
    )
    if perspective:
        pts[0, 0] += w * perspective * 0.5
        pts[1, 0] -= w * perspective * 0.5
        pts[2, 1] += h * perspective * 0.25
        pts[3, 1] += h * perspective * 0.25
    a = np.deg2rad(angle_deg)
    rot = np.array([[np.cos(a), -np.sin(a)], [np.sin(a), np.cos(a)]])
    pts = pts @ rot.T + np.array([cx, cy])
    return order_quad(pts)


def compose(card: np.ndarray, canvas, quad, mat=MAT, noise=1.6, seed=11) -> np.ndarray:
    """Render a card into a photo at the given quad (perspective aware)."""
    ch, cw = card.shape[:2]
    W, H = canvas
    rng = np.random.default_rng(seed)
    photo = np.empty((H, W, 3), np.float32)
    photo[:] = np.asarray(mat, np.float32)
    photo += rng.normal(0, noise, (H, W, 3))

    m = homography(np.array([[0, 0], [cw, 0], [cw, ch], [0, ch]], float), np.asarray(quad, float))
    inv = np.linalg.inv(m)
    ys, xs = np.mgrid[0:H, 0:W]
    gx = xs.astype(np.float32) + 0.5
    gy = ys.astype(np.float32) + 0.5
    den = inv[2, 0] * gx + inv[2, 1] * gy + inv[2, 2]
    den = np.where(np.abs(den) < 1e-9, 1e-9, den)
    sx = (inv[0, 0] * gx + inv[0, 1] * gy + inv[0, 2]) / den
    sy = (inv[1, 0] * gx + inv[1, 1] * gy + inv[1, 2]) / den
    inside = (sx >= 0) & (sx < cw) & (sy >= 0) & (sy < ch)
    sampled = sample_bilinear(card, sx, sy)
    photo[inside] = sampled[inside]
    return np.clip(photo, 0, 255).astype(np.uint8)


def encode(arr: np.ndarray, quality: int = 94, fmt: str = "JPEG") -> bytes:
    buf = io.BytesIO()
    Image.fromarray(arr, "RGB").save(buf, format=fmt, quality=quality) if fmt == "JPEG" else Image.fromarray(
        arr, "RGB"
    ).save(buf, format=fmt)
    return buf.getvalue()


def print_grain(card: np.ndarray, amp: float = 6.0, seed: int = 3) -> np.ndarray:
    """Faint printed grain, like real card stock under a lens."""
    a = card.astype(np.float32)
    h, w = a.shape[:2]
    rng = np.random.default_rng(seed)
    ys, xs = np.mgrid[0:h, 0:w]
    grain = (
        0.6 * np.sin(xs / 3.1) * np.cos(ys / 2.7)
        + 0.4 * np.sin((xs + ys) / 5.3)
        + rng.normal(0.0, 0.5, (h, w))
    )
    from grader.imaging import box_blur

    grain = box_blur(grain.astype(np.float32), 1)
    a += (grain * amp)[..., None]
    return np.clip(a, 0, 255).astype(np.uint8)


def sheen(card: np.ndarray, strength: float = 16.0, cx=0.32, cy=0.40, rad=0.55) -> np.ndarray:
    """A broad specular reflection across part of the card."""
    a = card.astype(np.float32)
    h, w = a.shape[:2]
    ys, xs = np.mgrid[0:h, 0:w]
    d = np.hypot((xs - cx * w) / (rad * w), (ys - cy * h) / (rad * h))
    glow = np.clip(1.0 - d, 0.0, 1.0) ** 2
    a += (glow * strength)[..., None]
    return np.clip(a, 0, 255).astype(np.uint8)


def capture(photo: np.ndarray, vignette: float = 0.13, cast=(1.03, 1.0, 0.955),
            blur: int = 1, noise: float = 2.6, quality: int = 80, seed: int = 5) -> bytes:
    """What a phone camera does to a clean card: vignetting, cast, softness, noise, JPEG."""
    from grader.imaging import box_blur

    a = photo.astype(np.float32)
    h, w = a.shape[:2]
    ys, xs = np.mgrid[0:h, 0:w]
    r = np.hypot((xs - w / 2) / (w / 2), (ys - h / 2) / (h / 2)) / np.sqrt(2.0)
    a *= (1.0 - vignette * r ** 2)[..., None]
    a *= np.asarray(cast, np.float32)
    if blur:
        a = box_blur(a, blur)
    a += np.random.default_rng(seed).normal(0.0, noise, a.shape)
    return encode(np.clip(a, 0, 255).astype(np.uint8), quality=quality)


def data_url(arr: np.ndarray, fmt: str = "PNG") -> str:
    import base64

    raw = encode(arr, fmt=fmt)
    mime = "image/png" if fmt == "PNG" else "image/jpeg"
    return "data:%s;base64,%s" % (mime, base64.b64encode(raw).decode("ascii"))
