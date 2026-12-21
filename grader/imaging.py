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
    p = np.cumsum(p, axis=0, dtype=np.float32)
    p = np.cumsum(p, axis=1, dtype=np.float32)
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
            p = np.cumsum(p, axis=0, dtype=np.float32)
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


def dilate(mask: np.ndarray, radius: int) -> np.ndarray:
    """Binary dilation by a (2r+1)^2 window."""
    return box_blur(np.asarray(mask, dtype=np.float32), radius) > 1e-4


def erode(mask: np.ndarray, radius: int) -> np.ndarray:
    """Binary erosion by a (2r+1)^2 window."""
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
    """
    mask = np.asarray(mask, dtype=bool)
    h, w = mask.shape
    runs, parent = _collect_runs(mask)
    labels = np.zeros((h, w), dtype=np.int32)
    if not runs:
        return labels, []
    stats_index = _paint_labels(labels, runs, parent)
    return labels, _finish_stats(stats_index)


def _collect_runs(mask: np.ndarray):
    """Run-length encode each row and union touching runs of adjacent rows."""
    h, w = mask.shape
    parent: list[int] = []
    runs: list[tuple[int, int, int, int]] = []
    prev: list[tuple[int, int, int]] = []

    def find(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    for y in range(h):
        row = mask[y]
        if not row.any():
            prev = []
            continue
        cur: list[tuple[int, int, int]] = []
        pi = 0
        for s, e in _row_runs(row):
            idx = len(parent)
            parent.append(idx)
            # Runs touching diagonally (prev start <= end, prev end >= start) join.
            while pi < len(prev) and prev[pi][1] < s:
                pi += 1
            j = pi
            while j < len(prev) and prev[j][0] <= e:
                if prev[j][1] >= s:
                    union(prev[j][2], idx)
                j += 1
            cur.append((s, e, idx))
            runs.append((y, s, e, idx))
        prev = cur
    return runs, parent


def _row_runs(row: np.ndarray) -> list[tuple[int, int]]:
    """Half-open (start, end) runs of True values in one row."""
    padded = np.empty(row.size + 2, dtype=np.int8)
    padded[0] = 0
    padded[1:-1] = row
    padded[-1] = 0
    d = np.diff(padded)
    return list(zip(np.flatnonzero(d == 1).tolist(), np.flatnonzero(d == -1).tolist()))


def _paint_labels(labels: np.ndarray, runs, parent) -> dict[int, dict]:
    """Assign compact label ids and accumulate bounding boxes and areas."""
    root_to_label: dict[int, int] = {}
    stats_index: dict[int, dict] = {}
    for y, s, e, idx in runs:
        root = idx
        while parent[root] != root:
            parent[root] = parent[parent[root]]
            root = parent[root]
        lab = root_to_label.get(root)
        if lab is None:
            lab = len(root_to_label) + 1
            root_to_label[root] = lab
            stats_index[lab] = {"label": lab, "area": 0, "x0": s, "y0": y, "x1": e - 1, "y1": y}
        labels[y, s:e] = lab
        st = stats_index[lab]
        st["area"] += e - s
        st["x0"] = min(st["x0"], s)
        st["x1"] = max(st["x1"], e - 1)
        st["y1"] = max(st["y1"], y)
    return stats_index


def _finish_stats(stats_index: dict[int, dict]) -> list[dict]:
    """Add width, height, length and mean thickness to each component."""
    stats = []
    for st in stats_index.values():
        bw = st["x1"] - st["x0"] + 1
        bh = st["y1"] - st["y0"] + 1
        st["width"] = bw
        st["height"] = bh
        st["length"] = max(bw, bh)
        st["thickness"] = st["area"] / float(max(bw, bh))
        stats.append(st)
    return stats


def clip01(v: float) -> float:
    """Clamp a number to the closed interval 0..1."""
    return float(min(1.0, max(0.0, v)))
