"""Member feedback: 1 to 5 stars, a note and a Positive/Negative feeling check.

After the stars and note, the member says whether the stars and note got their
feelings correctly: Positive means they did, Negative means they did not.
Feedback is kept in ``data/feedback/feedback.json`` and shown to the admin and
moderators on the moderation page.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import time

from . import accounts

STARS = (1, 2, 3, 4, 5)
FEELINGS = ("positive", "negative")
NOTE_MIN = 1
NOTE_MAX = 1000
NAME_MAX = 80
KEEP_MAX = 5000
_LOCK_KEY = hashlib.sha256(b"carder-feedback").hexdigest()[:32]
STAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def folder():
    path = accounts.root() / "feedback"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _path():
    return folder() / "feedback.json"


def _now() -> str:
    return time.strftime(STAMP_FORMAT, time.gmtime())


def _clean(value, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit]


def valid_key(value) -> bool:
    text = str(value or "")
    return len(text) == 32 and all(ch in "0123456789abcdef" for ch in text)


def _clean_stars(value) -> int:
    if isinstance(value, bool):
        raise ValueError("stars")
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        raise ValueError("stars") from None
    if number not in STARS:
        raise ValueError("stars")
    return number


def _clean_note(value) -> str:
    note = " ".join(str(value or "").split())
    if len(note) < NOTE_MIN:
        raise ValueError("note")
    if len(note) > NOTE_MAX:
        raise ValueError("note")
    return note


def _clean_feeling(value) -> str:
    feeling = str(value or "").strip().lower()
    if feeling not in FEELINGS:
        raise ValueError("feeling")
    return feeling


def _clean_row(item) -> dict | None:
    if not isinstance(item, dict):
        return None
    try:
        stars = _clean_stars(item.get("stars"))
    except ValueError:
        return None
    note = _clean(item.get("note"), NOTE_MAX)
    feeling = str(item.get("feeling") or "").strip().lower()
    if not note or feeling not in FEELINGS:
        return None
    return {
        "id": str(item.get("id") or "")[:24],
        "user_key": str(item.get("user_key") or "")[:32],
        "user_name": _clean(item.get("user_name"), NAME_MAX) or "Member",
        "stars": stars,
        "note": note,
        "feeling": feeling,
        "created": str(item.get("created") or "")[:32],
    }


def _read() -> list:
    try:
        data = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    rows = []
    for item in data if isinstance(data, list) else []:
        row = _clean_row(item)
        if row:
            rows.append(row)
    return rows


def _write(rows: list) -> None:
    target = _path()
    temp = target.with_name(target.name + ".%d.tmp" % os.getpid())
    temp.write_text(json.dumps(rows[-KEEP_MAX:], indent=2, ensure_ascii=False),
                    encoding="utf-8")
    os.replace(temp, target)


def submit(user_key: str, user_name: str, stars, note, feeling) -> dict:
    """Save one feedback entry: stars 1-5, a note and Positive or Negative."""
    key = str(user_key or "")
    if not valid_key(key):
        raise ValueError("user")
    value = _clean_stars(stars)
    text = _clean_note(note)
    mood = _clean_feeling(feeling)
    row = {
        "id": secrets.token_hex(6),
        "user_key": key,
        "user_name": _clean(user_name, NAME_MAX) or "Member",
        "stars": value,
        "note": text,
        "feeling": mood,
        "created": _now(),
    }
    with accounts._user_lock(_LOCK_KEY):
        rows = _read()
        rows.append(row)
        _write(rows)
    return row


def list_feedback(limit: int = 100, user_key: str = "") -> list:
    """Feedback entries, newest first, optionally only one member's entries."""
    try:
        count = max(1, min(int(limit or 100), KEEP_MAX))
    except (TypeError, ValueError):
        count = 100
    rows = _read()
    key = str(user_key or "")
    if key:
        rows = [row for row in rows if row.get("user_key") == key]
    rows = sorted(rows, key=lambda row: (str(row.get("created") or ""),
                                         str(row.get("id") or "")), reverse=True)
    return rows[:count]


def summary() -> dict:
    """Counts of Positive and Negative feeling checks and the star average."""
    rows = _read()
    count = len(rows)
    positive = sum(1 for row in rows if row.get("feeling") == "positive")
    negative = count - positive
    average = round(sum(int(row.get("stars") or 0) for row in rows) / count, 2) if count else 0.0
    return {"total": count, "positive": positive, "negative": negative,
            "average": average}
