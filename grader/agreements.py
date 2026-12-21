"""Join agreement records, one JSON file per account."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

from . import accounts

# Bump this string when the joined terms change in a way that needs a new agree.
JOIN_VERSION = "2026-12-17-deals"

KEY_LEN = 32
HEX_CHARS = frozenset("0123456789abcdef")
STAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
TERMS_PATH = "/terms"


def folder() -> Path:
    path = accounts.root() / "agreements"
    path.mkdir(parents=True, exist_ok=True)
    return path


def key(user_id: str) -> str:
    return accounts.key(user_id)


def path(user_id: str) -> Path:
    return folder() / (key(user_id) + ".json")


def valid_key(user_key: str) -> bool:
    text = str(user_key or "")
    return len(text) == KEY_LEN and all(ch in HEX_CHARS for ch in text)


def _write(target: Path, data: dict) -> None:
    temp = target.with_suffix(".tmp")
    try:
        temp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(temp, target)
    except OSError:
        temp.unlink(missing_ok=True)
        raise


def record(user: dict, now: float | None = None) -> dict:
    """Keep the join agreement of one signed-in account."""
    user_id = (user or {}).get("id") if isinstance(user, dict) else ""
    if not user_id:
        raise ValueError("a join agreement needs a signed-in account")
    data = {
        "version": JOIN_VERSION,
        "accepted_at": time.strftime(STAMP_FORMAT, time.gmtime(now)),
        "terms": TERMS_PATH,
    }
    _write(path(user_id), data)
    return data


def read_by_key(user_key: str) -> dict | None:
    if not valid_key(user_key):
        return None
    try:
        data = json.loads((folder() / (user_key + ".json")).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not data.get("version"):
        return None
    return data


def read(user_id: str) -> dict | None:
    return read_by_key(key(user_id))


def accepted(user_id: str) -> bool:
    """True when this account agreed to the current join terms."""
    agreed = read(user_id)
    return bool(agreed and agreed.get("version") == JOIN_VERSION)
