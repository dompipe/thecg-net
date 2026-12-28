"""Card identification by the outline of the inner picture border.

One image for each sport, year and maker is enough to teach a small gallery.
Each image is reduced to a colourless outline map: the background of the card
and the printed border are removed, and only the inner edge of the border that
holds the picture is kept. A new card is identified by comparing its outline
map with the outlines in the gallery.

The module uses only numpy and Pillow. No outside model or service is called.
"""

from __future__ import annotations

import base64
import json
import os
import threading
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
from PIL import Image

from . import imaging

VERSION = 1
OUTLINE_W = 64
OUTLINE_H = 88
ANALYSIS_W = 160
BORDER_TOL = 42.0          # colour distance from the border colour
MIN_AREA_FRAC = 0.04       # smallest picture area that counts as a card picture
MIN_QUALITY = 0.45
MIN_MATCH = 0.58           # below this the card is not a known border
MAX_PEELS = 2              # outer border, then the inner picture border
PALETTE_TOL = 40.0         # colour distance that matches a palette colour
MIN_RING_MATCH = 0.72
MIN_PEEL_SHARE = 0.20
DEFAULT_MODEL = "border_model.json"
WORKERS = 4                # cards checked at the same time on the server
_MODEL_CACHE: dict = {}
_MODEL_LOCK = threading.Lock()
_EXECUTOR = None
_EXECUTOR_LOCK = threading.Lock()


def _decode(image) -> np.ndarray:
    """Accept bytes, a path, a Pillow image or a numpy array, and return RGB."""
    if isinstance(image, np.ndarray):
        arr = image
    elif isinstance(image, (bytes, bytearray)):
        arr = imaging.decode_image(bytes(image))
    elif isinstance(image, Image.Image):
        arr = np.asarray(image.convert("RGB"), dtype=np.uint8)
    else:
        arr = imaging.decode_image(Path(image).read_bytes())
    if arr.ndim == 2:
        arr = np.repeat(arr[:, :, None], 3, axis=2)
    if arr.shape[2] > 3:
        arr = arr[:, :, :3]
    return np.ascontiguousarray(arr[:, :, :3], dtype=np.uint8)


def _components(mask: np.ndarray) -> list[np.ndarray]:
    """Connected 4-neighbour regions of a bool mask, as flat index arrays."""
    h, w = mask.shape
    seen = np.zeros((h, w), dtype=bool)
    out = []
    flat = mask.ravel()
    for start in np.flatnonzero(flat):
        if seen.ravel()[start]:
            continue
        y, x = divmod(int(start), w)
        if not mask[y, x] or seen[y, x]:
            continue
        seen[y, x] = True
        queue = deque([(y, x)])
        points = []
        while queue:
            cy, cx = queue.popleft()
            points.append(cy * w + cx)
            for ny, nx in ((cy - 1, cx), (cy + 1, cx), (cy, cx - 1), (cy, cx + 1)):
                if 0 <= ny < h and 0 <= nx < w and mask[ny, nx] and not seen[ny, nx]:
                    seen[ny, nx] = True
                    queue.append((ny, nx))
        out.append(np.asarray(points, dtype=np.int32))
    return out


def _fill_holes(comp: np.ndarray) -> np.ndarray:
    """Fill border-coloured holes inside a picture region."""
    h, w = comp.shape
    outside = np.zeros((h, w), dtype=bool)
    queue = deque()
    for x in range(w):
        for y in (0, h - 1):
            if not comp[y, x] and not outside[y, x]:
                outside[y, x] = True
                queue.append((y, x))
    for y in range(h):
        for x in (0, w - 1):
            if not comp[y, x] and not outside[y, x]:
                outside[y, x] = True
                queue.append((y, x))
    while queue:
        y, x = queue.popleft()
        for ny, nx in ((y - 1, x), (y + 1, x), (y, x - 1), (y, x + 1)):
            if 0 <= ny < h and 0 <= nx < w and not comp[ny, nx] and not outside[ny, nx]:
                outside[ny, nx] = True
                queue.append((ny, nx))
    return comp | ~outside


def _erode(mask: np.ndarray) -> np.ndarray:
    """One-pixel 4-neighbour erosion."""
    out = mask.copy()
    out[1:, :] &= mask[:-1, :]
    out[:-1, :] &= mask[1:, :]
    out[:, 1:] &= mask[:, :-1]
    out[:, :-1] &= mask[:, 1:]
    out[0, :] = False
    out[-1, :] = False
    out[:, 0] = False
    out[:, -1] = False
    return out


def _dilate(mask: np.ndarray) -> np.ndarray:
    """One-pixel 8-neighbour dilation."""
    out = mask.copy()
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            if not dy and not dx:
                continue
            src = mask
            dst = out
            ys = slice(max(dy, 0), mask.shape[0] + min(dy, 0))
            xs = slice(max(dx, 0), mask.shape[1] + min(dx, 0))
            yd = slice(max(-dy, 0), mask.shape[0] + min(-dy, 0))
            xd = slice(max(-dx, 0), mask.shape[1] + min(-dx, 0))
            dst[yd, xd] |= src[ys, xs]
    return out


def _erode_n(mask: np.ndarray, steps: int) -> np.ndarray:
    out = mask
    for _ in range(max(0, int(steps))):
        out = _erode(out)
    return out


def _palette(a: np.ndarray, ring: np.ndarray) -> tuple[np.ndarray, float]:
    """Main border colours on a ring and the share of ring pixels they cover."""
    pts = a[ring]
    if len(pts) == 0:
        return np.zeros((0, 3), dtype=np.float32), 0.0
    q = (pts // 32).astype(np.int32)
    bins = q[:, 0] * 64 + q[:, 1] * 8 + q[:, 2]
    uniq, counts = np.unique(bins, return_counts=True)
    order = np.argsort(-counts)
    total = float(len(pts))
    cols = []
    cover = 0.0
    for idx in order[:8]:
        share = float(counts[idx]) / total
        if share < 0.05 and cols:
            break
        sel = bins == uniq[idx]
        cols.append(pts[sel].mean(axis=0))
        cover += share
        if cover >= 0.96:
            break
    colours = np.asarray(cols, dtype=np.float32)
    dist = np.min(np.linalg.norm(pts[:, None, :] - colours[None, :, :], axis=2), axis=1)
    return colours, float((dist <= PALETTE_TOL).mean())


def extract_outline(image) -> dict:
    """Follow the borders inward and trace the picture border outline.

    Starting at the card edge, each flat border layer is removed in turn
    (outer border, inner frame) until the region inside is the picture itself.
    Only the colourless outline of that innermost border is returned, as a
    bool map of OUTLINE_H rows by OUTLINE_W columns, with its box and quality.
    The image is expected to be cropped to the card edge.
    """
    a = _decode(image)
    if a.shape[0] < a.shape[1]:
        a = np.ascontiguousarray(np.rot90(a))
    h, w = a.shape[:2]
    if h < 20 or w < 20:
        raise ValueError("image is too small")
    ah = max(20, int(round(ANALYSIS_W * h / float(max(w, 1)))))
    small = np.asarray(
        Image.fromarray(a).resize((ANALYSIS_W, ah), Image.Resampling.BILINEAR),
        dtype=np.float32,
    )
    region = np.ones((ah, ANALYSIS_W), dtype=bool)
    peels = 0
    for _ in range(MAX_PEELS):
        ring = _erode_n(region, 1) & ~_erode_n(region, 3)
        colours, match = _palette(small, ring)
        if len(colours) == 0 or match < MIN_RING_MATCH:
            break
        dist = np.min(
            np.linalg.norm(small[:, :, None, :] - colours[None, None, :, :], axis=3),
            axis=2,
        )
        core = _erode_n(region, 1) & (dist > BORDER_TOL)
        area_now = float(region.sum())
        comps = [c for c in _components(core) if c.size >= max(8, 0.01 * area_now)]
        if not comps:
            break
        comps.sort(key=len, reverse=True)
        if float(comps[0].size) < MIN_PEEL_SHARE * area_now:
            break
        inner = np.zeros((ah, ANALYSIS_W), dtype=bool)
        inner.ravel()[comps[0]] = True
        inner = _fill_holes(inner)
        ratio = float(inner.sum()) / max(area_now, 1.0)
        if ratio >= 0.96 or ratio < 0.15:
            break
        region = inner
        peels += 1
    ys, xs = np.nonzero(region)
    y0, y1 = int(ys.min()), int(ys.max()) + 1
    x0, x1 = int(xs.min()), int(xs.max()) + 1
    area = float(region.sum()) / float(region.size)
    box = (x0 / float(ANALYSIS_W), y0 / float(ah),
           x1 / float(ANALYSIS_W), y1 / float(ah))
    fill = float(region[y0:y1, x0:x1].mean()) if y1 > y0 and x1 > x0 else 0.0
    centred = 1.0 - min(1.0, 2.0 * abs((x0 + x1) / (2.0 * ANALYSIS_W) - 0.5))
    quality = max(0.0, min(1.0, 0.30 + 0.35 * fill + 0.20 * min(1.0, area / 0.35)
                         + 0.10 * centred + 0.05 * min(1.0, peels / 2.0)))
    if region.all():
        outline = np.zeros((OUTLINE_H, OUTLINE_W), dtype=bool)
        outline[0, :] = outline[-1, :] = True
        outline[:, 0] = outline[:, -1] = True
    else:
        grid = np.asarray(
            Image.fromarray((region.astype(np.uint8) * 255)).resize(
                (OUTLINE_W, OUTLINE_H), Image.Resampling.BOX),
            dtype=np.float32,
        ) >= 127.5
        outline = grid & ~_erode(grid)
    if not outline.any():
        raise ValueError("no picture border found")
    return {
        "outline": outline,
        "box": tuple(round(float(v), 4) for v in box),
        "area": round(float(area), 4),
        "quality": round(float(quality), 3),
        "peels": peels,
    }


def _pack(outline: np.ndarray) -> str:
    bits = np.packbits(outline.astype(np.uint8).ravel()).tobytes()
    return base64.b64encode(bits).decode("ascii")


def _unpack(text: str) -> np.ndarray:
    bits = np.frombuffer(base64.b64decode(text), dtype=np.uint8)
    flat = np.unpackbits(bits)[:OUTLINE_W * OUTLINE_H]
    return flat.reshape(OUTLINE_H, OUTLINE_W).astype(bool)


def label_key(entry: dict) -> tuple[str, str, str]:
    """Normalised (sport, year, maker) group key."""
    return (
        " ".join(str(entry.get("sport") or "").strip().lower().split()),
        str(entry.get("year") or "").strip(),
        " ".join(str(entry.get("maker") or "").strip().lower().split()),
    )


def _search_cover(a: np.ndarray, b_dil: np.ndarray) -> float:
    if not a.any():
        return 0.0
    return float((a & b_dil).sum()) / float(a.sum())


def similarity(first: np.ndarray, second: np.ndarray) -> float:
    """How closely two outline maps agree, allowing one cell of movement."""
    if first.shape != second.shape:
        return 0.0
    cover_a = _search_cover(first, _dilate(second))
    cover_b = _search_cover(second, _dilate(first))
    return round(0.5 * (cover_a + cover_b), 4)


def model_path(path=None) -> Path:
    return Path(path or os.environ.get("CARDER_BORDER_MODEL")
                or Path(__file__).resolve().parents[1] / DEFAULT_MODEL)


def train(entries: list[dict], image_loader=None) -> dict:
    """Build the gallery: one outline per sport, year and maker.

    ``entries`` are dicts with ``sport``, ``year``, ``maker`` and ``image``
    (a path or image bytes). Extra images of the same group are ignored, so
    each group uses just one image.
    """
    gallery = []
    seen = set()
    skipped = []
    for entry in entries or []:
        group = label_key(entry)
        if not all(group) or group in seen:
            continue
        source = entry.get("image") or entry.get("path") or entry.get("file")
        if not source:
            skipped.append({"group": group, "reason": "no image"})
            continue
        try:
            raw = image_loader(entry) if image_loader else source
            got = extract_outline(raw)
        except Exception as exc:  # noqa: BLE001 - a bad sample is skipped
            skipped.append({"group": group, "reason": str(exc)})
            continue
        if got["quality"] < MIN_QUALITY:
            skipped.append({"group": group, "reason": "weak outline"})
            continue
        seen.add(group)
        gallery.append({
            "sport": group[0], "year": group[1], "maker": group[2],
            "outline": _pack(got["outline"]),
            "box": list(got["box"]),
            "quality": got["quality"],
            "source": str(entry.get("source") or ""),
        })
    gallery.sort(key=lambda row: (row["sport"], row["year"], row["maker"]))
    return {
        "version": VERSION, "width": OUTLINE_W, "height": OUTLINE_H,
        "labels": gallery, "skipped": skipped,
    }


def save(model: dict, path=None) -> Path:
    target = model_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".tmp")
    tmp.write_text(json.dumps(model, ensure_ascii=True, separators=(",", ":")),
                   encoding="utf-8")
    tmp.replace(target)
    return target


def load(path=None) -> dict | None:
    target = model_path(path)
    key = str(target)
    try:
        mtime = target.stat().st_mtime_ns
        with _MODEL_LOCK:
            cached = _MODEL_CACHE.get(key)
            if cached and cached[0] == mtime:
                return cached[1]
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("labels"), list):
        return None
    if data.get("width") != OUTLINE_W or data.get("height") != OUTLINE_H:
        return None
    with _MODEL_LOCK:
        _MODEL_CACHE[key] = (mtime, data)
    return data


def identify(image, model: dict | None = None, top: int = 3) -> dict:
    """Identify a card by its inner picture border outline.

    Returns the best group (sport, year, maker), its score and the runner-up
    groups. A score below MIN_MATCH is marked unknown.
    """
    gallery = model if isinstance(model, dict) else load()
    if not gallery or not gallery.get("labels"):
        return {"known": False, "reason": "model not trained", "matches": []}
    got = extract_outline(image)
    scored = []
    for row in gallery["labels"]:
        proto = _unpack(row["outline"])
        score = similarity(got["outline"], proto)
        scored.append({
            "sport": row.get("sport") or "",
            "year": row.get("year") or "",
            "maker": row.get("maker") or "",
            "score": score,
        })
    scored.sort(key=lambda row: row["score"], reverse=True)
    best = scored[0] if scored else None
    known = bool(best and best["score"] >= MIN_MATCH)
    return {
        "known": known,
        "sport": best["sport"] if known else "",
        "year": best["year"] if known else "",
        "maker": best["maker"] if known else "",
        "score": best["score"] if best else 0.0,
        "matches": scored[:max(1, int(top))],
        "quality": got["quality"],
        "box": got["box"],
    }


def _executor():
    """One shared pool: at most WORKERS card checks run at the same time."""
    global _EXECUTOR
    with _EXECUTOR_LOCK:
        if _EXECUTOR is None:
            _EXECUTOR = ThreadPoolExecutor(max_workers=WORKERS,
                                           thread_name_prefix="border-id")
        return _EXECUTOR


def identify_many(images, workers: int = WORKERS, model: dict | None = None) -> list:
    """Identify a list of card images, four cards at a time on the server."""
    items = list(images or [])
    if not items:
        return []
    gallery = model if isinstance(model, dict) else load()

    def one(image):
        try:
            return identify(image, model=gallery)
        except Exception as exc:  # noqa: BLE001 - one bad photo does not stop the batch
            return {"known": False, "reason": str(exc), "matches": []}

    if int(workers) == WORKERS:
        futures = [_executor().submit(one, image) for image in items]
        return [future.result() for future in futures]
    pool = ThreadPoolExecutor(max_workers=max(1, int(workers)),
                              thread_name_prefix="border-id")
    try:
        return list(pool.map(one, items))
    finally:
        pool.shutdown(wait=True)
