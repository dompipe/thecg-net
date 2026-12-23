"""Anonymous star reviews for the site, kept as counts only.

A review is 1 to 5 stars, or no stars for "nothing". Only the number of
reviews for each star value and the skip count are saved; no user id,
email address or IP address is kept.
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path

from . import accounts

STARS = (1, 2, 3, 4, 5)
_LOCK = threading.Lock()


def path() -> Path:
    return accounts.root() / "reviews.json"


def _empty() -> dict:
    return {"stars": {str(star): 0 for star in STARS}, "skipped": 0}


def _read() -> dict:
    try:
        raw = json.loads(path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = {}
    data = _empty()
    if not isinstance(raw, dict):
        return data
    stars = raw.get("stars") if isinstance(raw.get("stars"), dict) else {}
    for star in STARS:
        value = stars.get(str(star), stars.get(star, 0))
        try:
            count = max(0, int(value or 0))
        except (TypeError, ValueError):
            count = 0
        data["stars"][str(star)] = count
    try:
        data["skipped"] = max(0, int(raw.get("skipped") or 0))
    except (TypeError, ValueError):
        data["skipped"] = 0
    return data


def _write(data: dict) -> None:
    target = path()
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(target.name + ".tmp")
    temp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(temp, target)


def _stars_value(value) -> int:
    if value is None or isinstance(value, bool):
        return 0
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return 0
    return number if number in STARS else 0


def record(stars=None) -> dict:
    """Count one anonymous review. 1-5 stars, or no stars for a skip."""
    value = _stars_value(stars)
    with _LOCK:
        data = _read()
        if value:
            data["stars"][str(value)] += 1
        else:
            data["skipped"] += 1
        _write(data)
    return summary(data)


def summary(data=None) -> dict:
    """Anonymous review totals: counts per star, skips, rated count and average."""
    data = _read() if data is None else data
    counts = {star: int(data["stars"].get(str(star)) or 0) for star in STARS}
    rated = sum(counts.values())
    skipped = int(data.get("skipped") or 0)
    average = round(sum(star * count for star, count in counts.items()) / rated, 2) if rated else 0.0
    return {
        "stars": counts,
        "rated": rated,
        "skipped": skipped,
        "total": rated + skipped,
        "average": average,
    }
