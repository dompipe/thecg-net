"""Unsigned visitor archives, kept until an account claims them."""

from __future__ import annotations

import os
import re
import secrets
import shutil
from pathlib import Path

from . import accounts, pictures, usage

COOKIE = "carder_visitor"
COOKIE_DAYS = 90
ARCHIVE_PREFIX = "visitor:"
TMP_SUFFIX = ".tmp"
_HASH = re.compile(r"^[0-9a-f]{32}$")


def new_hash() -> str:
    """A new random hash for the visitor cookie."""
    return secrets.token_hex(16)


def valid_hash(value) -> bool:
    """True when a value can be a visitor cookie hash: 32 lowercase hex."""
    return isinstance(value, str) and bool(_HASH.match(value))


def user_id(archive_hash: str) -> str:
    """The pseudo account id that holds one visitor archive."""
    return ARCHIVE_PREFIX + str(archive_hash)


def guest_user(archive_hash: str) -> dict:
    """The visitor identity: a pseudo account with no email and no profile."""
    return {"id": user_id(archive_hash), "email": "", "name": "",
            "guest": True, "archive": str(archive_hash)}


def is_guest(user) -> bool:
    """True when a user value is a visitor archive, not a signed-in account."""
    return bool(isinstance(user, dict) and user.get("guest"))


def _photo_dir(visitor_id: str) -> Path:
    """The pictures folder of a visitor account, without making it."""
    return accounts.root() / "pictures" / accounts.key(visitor_id)


def has_archive(archive_hash) -> bool:
    """True when this visitor hash holds at least one saved card or photo."""
    if not valid_hash(archive_hash):
        return False
    gid = user_id(archive_hash)
    if accounts.read(gid):
        return True
    path = _photo_dir(gid)
    try:
        return path.is_dir() and any(item.is_file() for item in path.iterdir())
    except OSError:
        return False


def _keepable(path: Path) -> bool:
    return path.is_file() and not path.name.endswith(TMP_SUFFIX)


def _move_photos(source: Path, target: Path) -> int:
    if not source.is_dir():
        return 0
    moved = 0
    for path in sorted(source.iterdir()):
        if not _keepable(path):
            continue
        dest = target / path.name
        if dest.exists():
            continue
        temp = dest.with_name(dest.name + TMP_SUFFIX)
        temp.write_bytes(path.read_bytes())
        os.replace(temp, dest)
        moved += 1
    return moved


def _leftovers(source: Path, target: Path, cards: list, user_id: str) -> tuple[list, list]:
    have_ids = {str(card.get("id") or "") for card in accounts.read(user_id)}
    left_cards = [card for card in cards if str(card.get("id") or "") not in have_ids]
    if source.is_dir():
        left_photos = [path.name for path in source.iterdir()
                       if _keepable(path) and not (target / path.name).exists()]
    else:
        left_photos = []
    return left_cards, left_photos


def _drop_archive(gid: str, source: Path) -> None:
    try:
        accounts.path(gid).unlink(missing_ok=True)
    except OSError:
        pass
    shutil.rmtree(source, ignore_errors=True)
    try:
        usage.path(gid).unlink(missing_ok=True)
    except OSError:
        pass


def claim(user, archive_hash) -> int:
    """Move one visitor archive into a signed-in account after payment."""
    if not (isinstance(user, dict) and user.get("id") and not is_guest(user)):
        return 0
    if not valid_hash(archive_hash):
        return 0
    gid = user_id(archive_hash)
    cards = accounts.read(gid)
    ledger = accounts.sold_ledger(gid)
    merged = (accounts.merge_cards(user["id"], cards, ledger=ledger)
              if (cards or ledger) else 0)
    source = _photo_dir(gid)
    target = pictures.folder(user["id"])
    moved = _move_photos(source, target)
    left_cards, left_photos = _leftovers(source, target, cards, user["id"])
    if not left_cards and not left_photos:
        _drop_archive(gid, source)
    return merged + moved
