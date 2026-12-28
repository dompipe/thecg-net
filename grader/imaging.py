"""Image primitives built on numpy and Pillow only.

Shared hosting does not reliably provide OpenCV or SciPy, so resampling,
filtering, connected components and data URLs are implemented here.
"""

from __future__ import annotations

import base64
import io

import numpy as np
from PIL import Image, ImageOps

# Grading keeps a photo's own resolution; this ceiling only stops a huge upload
# from exhausting memory. 6000 px covers a 24 MP photo.
MAX_SOURCE_SIDE = 6000
# Full-width integral images are exact and fast on cards and thumbnails but
# hold several copies of a full photo in memory; larger images use tiles.
INTEGRAL_MAX_PIXELS = 2_500_000
BLUR_TILE = 512
# Robust sigma needs enough samples to be meaningful.
SIGMA_MIN_SAMPLES = 32


class ImageDecodeError(ValueError):
    """The bytes could not be read as an image (a client-side problem)."""


# ---------------------------------------------------------------------------
# decoding / encoding
# ---------------------------------------------------------------------------

def decode_data_url(data_url: str) -> bytes:
    """Raw bytes of a ``data:image/...;base64,`` string or bare base64."""
    if not isinstance(data_url, str):
        raise ValueError("image must be a data URL string")
    if data_url.startswith("data:"):
        _, _, payload = data_url.partition(",")
        if not payload:
            raise ValueError("malformed data URL")
        return base64.b64decode(payload, validate=False)
    return base64.b64decode(data_url, validate=False)


def to_webp(raw: bytes, quality: int = 90, max_side: int | None = None) -> bytes:
    """Encode one picture as WebP with no EXIF metadata, keeping its aspect ratio."""
    if not raw:
        raise ImageDecodeError("no picture was sent")
    try:
        with Image.open(io.BytesIO(raw)) as opened:
            image = ImageOps.exif_transpose(opened)
    except Exception as exc:
        raise ImageDecodeError("could not read that picture: %s" % exc) from exc
    if image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info):
        image = image.convert("RGBA")
    elif image.mode != "RGB":
        image = image.convert("RGB")
    width, height = image.size
    if max_side and max(width, height) > int(max_side):
        scale = int(max_side) / float(max(width, height))
        image = image.resize((max(1, int(round(width * scale))),
                              max(1, int(round(height * scale)))), Image.Resampling.LANCZOS)
    out = io.BytesIO()
    image.save(out, "WEBP", quality=int(quality), method=4)
    return out.getvalue()


def decode_image(raw: bytes) -> np.ndarray:
    """Decode image bytes to a contiguous uint8 RGB array, honouring EXIF turn."""
    try:
        img = Image.open(io.BytesIO(raw))
        img.load()
    except Exception as exc:  # Pillow raises many unrelated error types
        raise ImageDecodeError("could not read that image: %s" % exc) from exc

    img = ImageOps.exif_transpose(img)
    if img.mode != "RGB":
        if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
            img = _flatten_alpha(img)
        else:
            img = img.convert("RGB")

    arr = np.asarray(img, dtype=np.uint8)
    h, w = arr.shape[:2]
    side = max(h, w)
    if side > MAX_SOURCE_SIDE:
        k = MAX_SOURCE_SIDE / float(side)
        arr = resize_rgb(arr, max(1, int(round(w * k))), max(1, int(round(h * k))))
    return np.ascontiguousarray(arr)


def _flatten_alpha(img: Image.Image) -> Image.Image:
    """Composite a transparent image onto black, as JPEG-less RGB."""
    rgba = img.convert("RGBA")
    backdrop = Image.new("RGB", rgba.size, (0, 0, 0))
    backdrop.paste(rgba, mask=rgba.split()[3])
    return backdrop


def resize_rgb(arr: np.ndarray, width: int, height: int) -> np.ndarray:
    """Lanczos-resize a uint8 RGB array to ``width`` x ``height``."""
    img = Image.fromarray(np.ascontiguousarray(arr))
    return np.asarray(img.resize((int(width), int(height)), Image.LANCZOS), dtype=np.uint8)


def png_data_url(arr: np.ndarray) -> str:
    """Lossless PNG data URL for an RGB or RGBA array."""
    a = np.ascontiguousarray(arr)
    img = Image.fromarray(a)
    buf = io.BytesIO()
    img.save(buf, format="PNG", compress_level=6)
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


# ---------------------------------------------------------------------------
# colour helpers (arrays float32 or uint8, shape (h, w, 3), 0..255)
# ---------------------------------------------------------------------------

def luminance(rgb: np.ndarray) -> np.ndarray:
    """Rec. 601 luminance of an RGB array."""
    a = np.asarray(rgb, dtype=np.float32)
    return 0.299 * a[..., 0] + 0.587 * a[..., 1] + 0.114 * a[..., 2]


def saturation(rgb: np.ndarray) -> np.ndarray:
    """HSV saturation in 0..1 (0 for black)."""
    a = np.asarray(rgb, dtype=np.float32)
    mx = a.max(axis=2)
    mn = a.min(axis=2)
    return np.where(mx > 1e-3, (mx - mn) / np.maximum(mx, 1e-3), 0.0)


# ---------------------------------------------------------------------------
# filters
# ---------------------------------------------------------------------------

def box_blur(arr: np.ndarray, radius: int) -> np.ndarray:
    """Mean over a (2r+1)^2 window with edge padding, via an integral image."""
    a = np.asarray(arr, dtype=np.float32)
    radius = int(radius)
    if radius < 1:
        return a.copy()

    original = a.ndim
    if original == 1:
        a = a[None, :, None]
    elif original == 2:
        a = a[:, :, None]

    h, w = a.shape[:2]
    if h * w <= INTEGRAL_MAX_PIXELS:
        out = _box_blur_integral(a, radius)
    else:
        out = _box_blur_tiled(a, radius)
    if original == 1:
        return out[0, :, 0]
    if original == 2:
        return out[:, :, 0]
    return out


def _box_blur_integral(a: np.ndarray, radius: int) -> np.ndarray:
    """One full integral image in float32; exact values for card-size arrays."""
    h, w = a.shape[:2]
    r2 = 2 * radius
    scale = 1.0 / float((2 * radius + 1) ** 2)
    p = np.pad(a, ((radius, radius), (radius, radius), (0, 0)), mode="edge")
    # In-place cumsum writes each running sum once and has the same values.
    np.cumsum(p, axis=0, dtype=np.float32, out=p)
    np.cumsum(p, axis=1, dtype=np.float32, out=p)
    out = p[r2 : r2 + h, r2 : r2 + w].copy()
    if h > 1:
        out[1:, :] -= p[0 : h - 1, r2 : r2 + w]
    if w > 1:
        out[:, 1:] -= p[r2 : r2 + h, 0 : w - 1]
    if h > 1 and w > 1:
        out[1:, 1:] += p[0 : h - 1, 0 : w - 1]
    out *= scale
    return out


def _box_blur_tiled(a: np.ndarray, radius: int) -> np.ndarray:
    """Overlapping tiles keep a full-resolution photo from tripling in memory."""
    h, w = a.shape[:2]
    r2 = 2 * radius
    scale = 1.0 / float((2 * radius + 1) ** 2)
    out = np.empty((h, w, a.shape[2]), dtype=np.float32)
    for y0 in range(0, h, BLUR_TILE):
        y1 = min(h, y0 + BLUR_TILE)
        sy0, sy1 = max(0, y0 - radius), min(h, y1 + radius)
        for x0 in range(0, w, BLUR_TILE):
            x1 = min(w, x0 + BLUR_TILE)
            sx0, sx1 = max(0, x0 - radius), min(w, x1 + radius)
            p = np.pad(
                a[sy0:sy1, sx0:sx1],
                (
                    (radius - (y0 - sy0), radius - (sy1 - y1)),
                    (radius - (x0 - sx0), radius - (sx1 - x1)),
                    (0, 0),
                ),
                mode="edge",
            )
            # The second cumsum spans the whole tile and needs float64 to keep
            # 0..255 blur values accurate to a fraction of a level.
            np.cumsum(p, axis=0, dtype=np.float32, out=p)
            p = np.cumsum(p, axis=1, dtype=np.float64)
            th, tw = y1 - y0, x1 - x0
            res = p[r2 : r2 + th, r2 : r2 + tw].copy()
            if th > 1:
                res[1:, :] -= p[0 : th - 1, r2 : r2 + tw]
            if tw > 1:
                res[:, 1:] -= p[r2 : r2 + th, 0 : tw - 1]
            if th > 1 and tw > 1:
                res[1:, 1:] += p[0 : th - 1, 0 : tw - 1]
            res *= scale
            out[y0:y1, x0:x1] = res
    return out


# Shifting a boolean mask is much faster than an integral-image blur for the
# small radii used on masks. The result is the same: a pixel is set when any
# pixel in its window is set.
SHIFT_DILATE_MAX_RADIUS = 12


def _dilate_mask(mask: np.ndarray, radius: int) -> np.ndarray:
    """Binary dilation by a (2r+1)^2 window, done as row and column shifts."""
    m = np.asarray(mask, dtype=bool)
    out = m.copy()
    for d in range(1, radius + 1):
        out[:, d:] |= m[:, :-d]
        out[:, :-d] |= m[:, d:]
    # Each axis is dilated from a fixed copy, so a shift never feeds its
    # neighbour and stretches the window past its radius.
    rows = out
    grown = rows.copy()
    for d in range(1, radius + 1):
        grown[d:, :] |= rows[:-d, :]
        grown[:-d, :] |= rows[d:, :]
    return grown


def dilate(mask: np.ndarray, radius: int) -> np.ndarray:
    """Binary dilation by a (2r+1)^2 window."""
    radius = int(radius)
    if radius < 1:
        return np.asarray(mask, dtype=bool).copy()
    if radius <= SHIFT_DILATE_MAX_RADIUS:
        return _dilate_mask(mask, radius)
    return box_blur(np.asarray(mask, dtype=np.float32), radius) > 1e-4


def erode(mask: np.ndarray, radius: int) -> np.ndarray:
    """Binary erosion by a (2r+1)^2 window."""
    radius = int(radius)
    if radius < 1:
        return np.asarray(mask, dtype=bool).copy()
    if radius <= SHIFT_DILATE_MAX_RADIUS:
        return ~_dilate_mask(~np.asarray(mask, dtype=bool), radius)
    return box_blur(np.asarray(mask, dtype=np.float32), radius) >= (1.0 - 1e-4)


def robust_sigma(values: np.ndarray, mask: np.ndarray | None = None) -> float:
    """MAD-based standard deviation estimate, ignoring outliers."""
    a = np.asarray(values, dtype=np.float32)
    a = a[mask] if mask is not None else a.ravel()
    if a.size < SIGMA_MIN_SAMPLES:
        return 0.0
    med = float(np.median(a))
    return float(np.median(np.abs(a - med)) * 1.4826)


# ---------------------------------------------------------------------------
# connected components (8-connected, run-length union find)
# ---------------------------------------------------------------------------

def label_mask(mask: np.ndarray) -> tuple[np.ndarray, list[dict]]:
    """Label a boolean mask with 8-connectivity.

    Returns ``(labels, stats)``: int32 labels (0 = background) and one dict per
    label with ``label``, ``area``, ``x0``, ``y0``, ``x1``, ``y1``, ``width``,
    ``height``, ``length`` and ``thickness``.

    All runs are found in one numpy pass; only the union of runs in adjacent
    rows is done in Python. The labels are then painted and measured in bulk.
    """
    mask = np.asarray(mask, dtype=bool)
    h, w = mask.shape
    ys, ss, ee, parent = _collect_runs(mask)
    labels = np.zeros((h, w), dtype=np.int32)
    n = int(ys.size)
    if n == 0:
        return labels, []
    labs = _run_labels(parent)
    _paint_labels(labels, w, ys, ss, ee, labs)
    return labels, _label_stats(ys, ss, ee, labs, w, h)


def _collect_runs(mask: np.ndarray):
    """Run-length encode every row at once and union runs of adjacent rows."""
    h, w = mask.shape
    # A zero column on each side turns every False->True step into a run start.
    padded = np.zeros((h, w + 2), dtype=np.int8)
    padded[:, 1:-1] = mask
    d = np.diff(padded, axis=1)
    ys, ss = np.nonzero(d == 1)
    _, ee = np.nonzero(d == -1)
    n = int(ys.size)
    if n == 0:
        return ys, ss, ee, []
    y_list = ys.tolist()
    s_list = ss.tolist()
    e_list = ee.tolist()
    parent = list(range(n))

    counts = np.bincount(ys, minlength=h)
    offsets = np.zeros(h + 1, dtype=np.int64)
    np.cumsum(counts, out=offsets[1:])
    off_list = offsets.tolist()

    def find(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    prev: list[tuple[int, int, int]] = []
    prev_y = -2
    for y in range(h):
        lo, hi = off_list[y], off_list[y + 1]
        if lo == hi:
            prev = []
            prev_y = y
            continue
        if y != prev_y + 1:
            prev = []
        prev_y = y
        cur: list[tuple[int, int, int]] = []
        pi = 0
        prev_len = len(prev)
        for idx in range(lo, hi):
            s = s_list[idx]
            e = e_list[idx]
            # Runs touching diagonally (prev start <= end, prev end >= start) join.
            while pi < prev_len and prev[pi][1] < s:
                pi += 1
            j = pi
            while j < prev_len and prev[j][0] <= e:
                if prev[j][1] >= s:
                    ra = find(prev[j][2])
                    rb = find(idx)
                    if ra != rb:
                        parent[rb] = ra
                j += 1
            cur.append((s, e, idx))
        prev = cur
    return ys, ss, ee, parent


def _run_labels(parent: list[int]) -> np.ndarray:
    """Compact label id (1..k) for every run, created in first-seen order."""
    root_to_label: dict[int, int] = {}
    labs = np.empty(len(parent), dtype=np.int32)
    for idx in range(len(parent)):
        root = idx
        while parent[root] != root:
            parent[root] = parent[parent[root]]
            root = parent[root]
        lab = root_to_label.get(root)
        if lab is None:
            lab = len(root_to_label) + 1
            root_to_label[root] = lab
        labs[idx] = lab
    return labs


def _paint_labels(labels: np.ndarray, w: int, ys, ss, ee, labs) -> None:
    """Write every run's label into the flat label image in one numpy pass."""
    lens = ee - ss
    total = int(lens.sum())
    if total <= 0:
        return
    cum = np.cumsum(lens)
    starts = ys.astype(np.int64) * w + ss
    positions = np.repeat(starts, lens)
    positions += np.arange(total, dtype=np.int64) - np.repeat(cum - lens, lens)
    labels.ravel()[positions] = np.repeat(labs, lens)


def _label_stats(ys, ss, ee, labs, w: int, h: int) -> list[dict]:
    """Component area and bounding box per label, in label-id order."""
    k = int(labs.max())
    lens = ee - ss
    areas = np.bincount(labs, weights=lens, minlength=k + 1)
    x0 = np.full(k + 1, w, dtype=np.int64)
    y0 = np.full(k + 1, h, dtype=np.int64)
    x1 = np.full(k + 1, -1, dtype=np.int64)
    y1 = np.full(k + 1, -1, dtype=np.int64)
    np.minimum.at(x0, labs, ss)
    np.minimum.at(y0, labs, ys)
    np.maximum.at(x1, labs, ee - 1)
    np.maximum.at(y1, labs, ys)
    stats = []
    for lab in range(1, k + 1):
        left = int(x0[lab])
        top = int(y0[lab])
        right = int(x1[lab])
        bottom = int(y1[lab])
        bw = right - left + 1
        bh = bottom - top + 1
        area = int(areas[lab])
        length = max(bw, bh)
        stats.append({
            "label": lab,
            "area": area,
            "x0": left,
            "y0": top,
            "x1": right,
            "y1": bottom,
            "width": bw,
            "height": bh,
            "length": length,
            "thickness": area / float(max(length, 1)),
        })
    return stats


def clip01(v: float) -> float:
    """Clamp a number to the closed interval 0..1."""
    return float(min(1.0, max(0.0, v)))
