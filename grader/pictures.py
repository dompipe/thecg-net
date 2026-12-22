"""Kept graded photos, one folder per account hash."""

from __future__ import annotations

import hashlib
import io
import os
import time
from pathlib import Path

from PIL import Image

from . import accounts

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
        return True
    except OSError:
        return False


def _existing_photo(target_folder: Path, content_hash: str) -> Path | None:
    for old in target_folder.glob("*_%s.*" % content_hash):
        if old.is_file() and not old.name.endswith(TMP_SUFFIX):
            return old
    return None


def _store_photo(target: Path, raw: bytes) -> None:
    temp = target.with_name(target.name + TMP_SUFFIX)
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
    side_name = side if side in SIDES else "photo"
    stamp = time.strftime(STAMP_FORMAT, time.gmtime())
    name = "%s_%s_%s.%s" % (stamp, side_name, content_hash, _extension(raw))
    target = target_folder / name
    _store_photo(target, raw)
    return target
