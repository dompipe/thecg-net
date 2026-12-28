"""Kept graded photos, one folder per account hash."""

from __future__ import annotations

import hashlib
import io
import json
import math
import os
import shutil
import time
from pathlib import Path

from PIL import Image, ImageDraw, ImageOps

from . import accounts, imaging

FORMATS = {
    "JPEG": "jpg",
    "PNG": "png",
    "WEBP": "webp",
    "GIF": "gif",
    "BMP": "bmp",
    "TIFF": "tif",
}
SIDES = ("front", "back")
FALLBACK_EXTENSION = "img"
DIGEST_LEN = 16
HEX_CHARS = frozenset("0123456789abcdef")
TMP_SUFFIX = ".tmp"
PHOTO_QUALITY = 90
CROP_FOLDER = "crops"
CARD_FOLDER = "cards"
CROP_DIRS = {False: "wo", True: "w"}
CROP_EXTENSION = "webp"
CROP_MAX_SIDE = 720
CROP_OUTSIDE_PX = 5.0  # photo pixels kept outside the card edge in a crop
CROP_GUIDE_W = 1080
CROP_GUIDE_H = 1512
STAMP_FORMAT = "%Y%m%d-%H%M%S"
NAME_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-"
)
NAME_MAX = 160


def folder_by_key(user_key: str) -> Path:
    """The photo folder of one user, named by the account hash."""
    path = accounts.root() / "pictures" / str(user_key)
    path.mkdir(parents=True, exist_ok=True)
    return path


def folder(user_id: str) -> Path:
    """The photo folder of one user. It is made when it is first needed."""
    return folder_by_key(accounts.key(user_id))


def _extension(raw: bytes) -> str:
    try:
        with Image.open(io.BytesIO(raw)) as picture:
            return FORMATS.get(str(picture.format or "").upper(), FALLBACK_EXTENSION)
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        return FALLBACK_EXTENSION


def digest(raw: bytes) -> str:
    """The short content hash of a photo that is part of its file name."""
    return hashlib.sha256(raw).hexdigest()[:DIGEST_LEN]


def _name_hash(name: str) -> str:
    """The hash part of a kept photo's name, or an empty string."""
    stem = name.rsplit(".", 1)[0]
    if name.endswith(TMP_SUFFIX) or "_" not in stem:
        return ""
    tail = stem.rsplit("_", 1)[1]
    if len(tail) != DIGEST_LEN or any(ch not in HEX_CHARS for ch in tail):
        return ""
    return tail


def exists_by_key(user_key: str, name: str) -> bool:
    """True when one kept photo file exists for this account hash."""
    name = str(name or "")
    if (not name or len(name) > NAME_MAX or name in (".", "..")
            or name.endswith(TMP_SUFFIX)
            or any(ch not in NAME_CHARS for ch in name)):
        return False
    path = accounts.root() / "pictures" / str(user_key) / name
    try:
        return path.is_file()
    except OSError:
        return False


def known_hashes(user_id: str) -> dict[str, str]:
    """Every kept photo of one user as content hash -> file name."""
    found: dict[str, str] = {}
    try:
        entries = sorted(folder(user_id).iterdir())
    except OSError:
        return found
    for path in entries:
        if not path.is_file() or path.name.endswith(TMP_SUFFIX):
            continue
        key = _name_hash(path.name)
        if not key:
            try:
                key = digest(path.read_bytes())
            except OSError:
                continue
        found.setdefault(key, path.name)
    return found


def read(user_id: str, name: str) -> bytes | None:
    """The bytes of one kept photo of this user, or None."""
    name = os.path.basename(str(name or ""))
    if not name or name in (".", ".."):
        return None
    path = folder(user_id) / name
    if not path.is_file():
        return None
    try:
        return path.read_bytes()
    except OSError:
        return None


def delete(user_id: str, name: str) -> bool:
    """Delete one kept photo of this user. True when a file was removed."""
    name = str(name or "")
    if (not name or len(name) > NAME_MAX or name in (".", "..")
            or name.endswith(TMP_SUFFIX)
            or any(ch not in NAME_CHARS for ch in name)):
        return False
    path = folder(user_id) / name
    try:
        if not path.is_file():
            return False
        path.unlink()
        shutil.rmtree(folder(user_id) / CROP_FOLDER / name.rsplit(".", 1)[0],
                      ignore_errors=True)
        return True
    except OSError:
        return False


def _existing_photo(target_folder: Path, content_hash: str) -> Path | None:
    for old in target_folder.glob("*_%s.*" % content_hash):
        if old.is_file() and not old.name.endswith(TMP_SUFFIX):
            return old
    return None


def _store_photo(target: Path, raw: bytes) -> None:
    temp = target.with_name(target.name + "." + os.urandom(4).hex() + TMP_SUFFIX)
    try:
        temp.write_bytes(raw)
        os.replace(temp, target)
    except OSError:
        temp.unlink(missing_ok=True)
        raise


def save(user_id: str, raw: bytes, side: str = "") -> Path:
    """Keep one graded photo and give back its path."""
    if not raw:
        raise ValueError("a photo is needed before it can be kept")
    target_folder = folder(user_id)
    content_hash = digest(raw)
    existing = _existing_photo(target_folder, content_hash)
    if existing is not None:
        return existing
    try:
        body = imaging.to_webp(raw, quality=PHOTO_QUALITY)
    except imaging.ImageDecodeError as exc:
        raise ValueError("that photo is not a valid image") from exc
    side_name = side if side in SIDES else "photo"
    stamp = time.strftime(STAMP_FORMAT, time.gmtime())
    name = "%s_%s_%s.webp" % (stamp, side_name, content_hash)
    target = target_folder / name
    _store_photo(target, body)
    return target


def _crop_frame_lines(quad: list, frame: dict | None) -> list:
    """Guide lines in photo pixels: the frame mapped through the four corners."""
    if not isinstance(frame, dict):
        return []
    try:
        left = float(frame.get("left")) / CROP_GUIDE_W
        right = float(frame.get("right")) / CROP_GUIDE_W
        top = float(frame.get("top")) / CROP_GUIDE_H
        bottom = float(frame.get("bottom")) / CROP_GUIDE_H
    except (TypeError, ValueError):
        return []
    if not all(value == value for value in (left, right, top, bottom)):
        return []

    def project(u: float, v: float):
        top_x = quad[0][0] + (quad[1][0] - quad[0][0]) * u
        top_y = quad[0][1] + (quad[1][1] - quad[0][1]) * u
        bot_x = quad[3][0] + (quad[2][0] - quad[3][0]) * u
        bot_y = quad[3][1] + (quad[2][1] - quad[3][1]) * u
        return (top_x + (bot_x - top_x) * v, top_y + (bot_y - top_y) * v)

    lines = []
    for u in (left, right):
        if 0 < u < 1:
            lines.append((project(u, 0), project(u, 1)))
    for v in (top, bottom):
        if 0 < v < 1:
            lines.append((project(0, v), project(1, v)))
    return lines


def _draw_guides(base: Image.Image, quad: list, frame: dict | None,
                 left: int, top: int, crop_w: int, crop_h: int) -> Image.Image:
    lines = _crop_frame_lines(quad, frame)
    if not lines:
        return base
    out_w, out_h = base.size
    work = 2
    overlay = Image.new("RGBA", (out_w * work, out_h * work), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    factor = max(1.0, out_w / 300.0)

    def on_canvas(point):
        x = (point[0] - left) * out_w / float(crop_w) * work
        y = (point[1] - top) * out_h / float(crop_h) * work
        return (x, y)

    strokes = (
        (int(round(3.4 * factor * work)), (8, 9, 12, 184)),
        (int(round(1.8 * factor * work)), (245, 158, 11, 255)),
    )
    for width, color in strokes:
        width = max(1, width)
        for start, end in lines:
            a, b = on_canvas(start), on_canvas(end)
            draw.line([a, b], fill=color, width=width)
            radius = width / 2.0
            for cx, cy in (a, b):
                draw.ellipse([cx - radius, cy - radius, cx + radius, cy + radius], fill=color)
    overlay = overlay.resize((out_w, out_h), Image.Resampling.LANCZOS)
    return Image.alpha_composite(base, overlay)


def _outside_quad(points: list, width: int, height: int) -> list:
    """Move the outline 5 photo pixels outward from the card edge."""
    if CROP_OUTSIDE_PX <= 0 or not points:
        return points
    try:
        import numpy as np
        from . import detect

        expanded = detect.expand_quad_outward(
            np.asarray(points, dtype=np.float64), CROP_OUTSIDE_PX)
        out = [(min(max(float(x), 0.0), float(width)),
                min(max(float(y), 0.0), float(height))) for x, y in expanded]
    except Exception:
        return points
    return out if len(out) == 4 else points


def crop(user_key: str, name: str, quad, frame: dict | None = None,
         guides: bool = False, card_id: str = "", side: str = "") -> Path:
    """A small cropped card picture of one kept photo, made once and kept.

    ``user_key`` is the account hash that names the photo folder. The kept
    photo is not changed. ``guides`` adds the amber inner guide lines.
    """
    if not isinstance(quad, (list, tuple)) or len(quad) != 4:
        raise ValueError("a four-point outline is needed")
    points = []
    for point in quad:
        try:
            x, y = float(point[0]), float(point[1])
        except (TypeError, ValueError, IndexError):
            raise ValueError("bad outline point") from None
        if not (x == x and y == y):
            raise ValueError("bad outline point")
        points.append((x, y))
    source = folder_by_key(user_key) / name
    if not name or not source.is_file():
        raise ValueError("no such photo")
    key = hashlib.sha1(json.dumps(
        [name, points, frame if guides else None, bool(guides), CROP_MAX_SIDE,
         CROP_OUTSIDE_PX],
        sort_keys=True, default=str).encode("utf-8")).hexdigest()[:16]
    stamp_path = None
    if str(card_id or "").strip():
        target = crop_path(user_key, card_id, side, guides)
        target_dir = target.parent
        stamp_path = target.with_name(target.name + ".stamp")
        if target.is_file() and stamp_path.is_file():
            try:
                if stamp_path.read_text(encoding="utf-8").strip() == key:
                    return target
            except OSError:
                pass
    else:
        target_dir = folder_by_key(user_key) / CROP_FOLDER / name.rsplit(".", 1)[0]
        target = target_dir / ("%s_%s.webp" % (key, "guides" if guides else "plain"))
        if target.is_file():
            return target
    with Image.open(source) as opened:
        image = ImageOps.exif_transpose(opened).convert("RGBA")
    width, height = image.size
    clamped = [(min(max(x, 0.0), float(width)), min(max(y, 0.0), float(height)))
               for x, y in points]
    # Cut from the original kept photo, with 5 px outside the card edge so
    # the card's own border is not clipped.
    shown = _outside_quad(clamped, width, height)
    xs = [p[0] for p in shown]
    ys = [p[1] for p in shown]
    left = max(0, int(math.floor(min(xs))))
    top = max(0, int(math.floor(min(ys))))
    right = min(width, int(math.ceil(max(xs))))
    bottom = min(height, int(math.ceil(max(ys))))
    if right - left < 2 or bottom - top < 2:
        raise ValueError("outline too small")
    crop_w, crop_h = right - left, bottom - top
    scale = min(1.0, float(CROP_MAX_SIDE) / float(max(crop_w, crop_h)))
    out_w = max(2, int(round(crop_w * scale)))
    out_h = max(2, int(round(crop_h * scale)))
    piece = image.crop((left, top, right, bottom)).resize(
        (out_w, out_h), Image.Resampling.LANCZOS)
    mask = Image.new("L", (out_w, out_h), 0)
    poly = [((x - left) * out_w / float(crop_w), (y - top) * out_h / float(crop_h))
            for x, y in shown]
    ImageDraw.Draw(mask).polygon(poly, fill=255)
    piece.putalpha(mask)
    if guides:
        piece = _draw_guides(piece, clamped, frame, left, top, crop_w, crop_h)
    buf = io.BytesIO()
    piece.save(buf, "WEBP", quality=80, method=4)
    target_dir.mkdir(parents=True, exist_ok=True)
    try:
        _store_photo(target, buf.getvalue())
        if stamp_path is not None:
            _store_photo(stamp_path, key.encode("utf-8"))
    except OSError:
        # Another request may have just made the same file and be serving it.
        if not target.is_file():
            raise
    return target


def card_quad(card: dict):
    """The saved outline of one card side in photo pixels, or None."""
    quad = card.get("photo_quad") or ((card.get("guide") or {}).get("quad"))
    return quad if isinstance(quad, list) and len(quad) == 4 else None


def card_frame(card: dict) -> dict | None:
    """The saved centering frame, or one built from the saved centering widths."""
    frame = (card.get("guide") or {}).get("frame")
    if isinstance(frame, dict):
        return frame
    centering = ((card.get("breakdown") or {}).get("centering")) or {}
    names = ("left_px", "right_px", "top_px", "bottom_px")
    if all(centering.get(name) is not None for name in names):
        try:
            return {"left": float(centering["left_px"]),
                    "right": 1080.0 - float(centering["right_px"]),
                    "top": float(centering["top_px"]),
                    "bottom": 1512.0 - float(centering["bottom_px"])}
        except (TypeError, ValueError):
            return None
    return None


def crop_file_name(card_id: str, side: str, guides: bool = False) -> str:
    """Name one cropped card picture with a double extension.

    The same card id starts every variant: ``<card_id>.frontwo.webp`` for a
    front picture without outline and ``<card_id>.frontw.webp`` for one with
    the outline. The folders ``cards/wo`` and ``cards/w`` keep them apart.
    """
    safe = "".join(ch for ch in str(card_id or "") if ch in NAME_CHARS).strip(".")
    if not safe:
        safe = "card"
    side_name = str(side or "").strip().lower()
    if side_name not in SIDES:
        side_name = "photo"
    suffix = "w" if guides else "wo"
    return "%s.%s%s.%s" % (safe, side_name, suffix, CROP_EXTENSION)


def crop_path(user_key: str, card_id: str, side: str, guides: bool = False) -> Path:
    """Where one cropped card picture lives: cards/wo or cards/w."""
    variant = CROP_DIRS[bool(guides)]
    return (folder_by_key(user_key) / CARD_FOLDER / variant
            / crop_file_name(card_id, side, guides))


def crop_urls(base: str, card: dict) -> dict:
    """The plain and guide cropped picture URLs under ``base`` for one side."""
    name = str(card.get("photo") or "")
    quad = card_quad(card)
    if not name or not quad:
        return {}
    frame = card_frame(card)
    signature = hashlib.sha1(json.dumps(
        [name, quad, frame, CROP_OUTSIDE_PX],
        sort_keys=True, default=str).encode("utf-8")).hexdigest()[:10]
    base = base.rstrip("/") + "/"
    return {"crop_plain_url": base + "plain?v=" + signature,
            "crop_guides_url": base + "guides?v=" + signature}
