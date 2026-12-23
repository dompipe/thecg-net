"""Saved card-search filters for one signed-in user or browser session."""

from __future__ import annotations

import json
import math
import os
from pathlib import Path

from . import accounts, games

SORT_KEYS = ("newest", "price_asc", "price_desc", "grade_desc", "grade_asc",
             "name_asc", "seller_asc")
VIEW_KEYS = ("overall", "subgrades", "full")
SLAB_KEYS = ("", "raw", "PSA", "BGS", "CGC")

SORT_OPTIONS = (
    ("newest", "Newest first"),
    ("price_asc", "Price: low to high"),
    ("price_desc", "Price: high to low"),
    ("grade_desc", "Grade: high to low"),
    ("grade_asc", "Grade: low to high"),
    ("name_asc", "Card name A to Z"),
    ("seller_asc", "Seller name A to Z"),
)

VIEW_OPTIONS = (
    ("overall", "Overall grade (estimate) only"),
    ("subgrades", "With subgrades"),
    ("full", "Full details and breakdown"),
)

DEFAULTS = {
    "q": "",
    "game": "",
    "scale": "",
    "min_grade": None,
    "max_grade": None,
    "min_price": None,
    "max_price": None,
    "seller": "",
    "slab": "",
    "sort": "newest",
    "view": "overall",
}

QUERY_CHARS = 80
GAME_CHARS = 20
SCALE_CHARS = 10
SELLER_CHARS = 32
SLAB_CHARS = 10
SORT_CHARS = 20
VIEW_CHARS = 20
GRADE_RANGE = (1.0, 10.0)
PRICE_RANGE = (0.0, 20000000.0)
SCALES = ("bgs", "psa")
HEX_KEY_CHARS = 32


def folder() -> Path:
    path = accounts.root() / "search"
    path.mkdir(parents=True, exist_ok=True)
    return path


def path(user_id: str) -> Path:
    return folder() / (accounts.key(user_id) + ".json")


def _text(value, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit]


def _number(value, low: float, high: float):
    if value is None or str(value).strip() == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or number < low or number > high:
        return None
    return round(number, 2)


def _hex_key(value: str) -> bool:
    return len(value) == HEX_KEY_CHARS and all(ch in "0123456789abcdef" for ch in value)


def _choice(raw, field: str, limit: int, allowed, fallback: str) -> str:
    value = _text(raw.get(field), limit)
    return value if value in allowed else fallback


def _slab(raw) -> str:
    value = _text(raw.get("slab"), SLAB_CHARS)
    if value.lower() == "raw":
        return "raw"
    value = value.upper()
    return value if value in SLAB_KEYS else ""


def _pair(raw, low_key: str, high_key: str, low: float, high: float):
    first = _number(raw.get(low_key), low, high)
    second = _number(raw.get(high_key), low, high)
    if first is not None and second is not None and first > second:
        first, second = second, first
    return first, second


def _as_dict(raw) -> dict:
    if isinstance(raw, dict):
        return raw
    try:
        return dict(raw)
    except (TypeError, ValueError):
        return {}


def sanitize(raw) -> dict:
    """Clean filter values from a form, query string or file."""
    source = _as_dict(raw)
    data = dict(DEFAULTS)
    data["q"] = _text(source.get("q"), QUERY_CHARS)
    game = _text(source.get("game"), GAME_CHARS).lower()
    data["game"] = game if game in games.GAME_KEYS else ""
    scale = _text(source.get("scale"), SCALE_CHARS).lower()
    data["scale"] = scale if scale in SCALES else ""
    data["min_grade"], data["max_grade"] = _pair(
        source, "min_grade", "max_grade", *GRADE_RANGE
    )
    data["min_price"], data["max_price"] = _pair(
        source, "min_price", "max_price", *PRICE_RANGE
    )
    seller = _text(source.get("seller"), SELLER_CHARS).lower()
    data["seller"] = seller if _hex_key(seller) else ""
    data["slab"] = _slab(source)
    data["sort"] = _choice(source, "sort", SORT_CHARS, SORT_KEYS, "newest")
    data["view"] = _choice(source, "view", VIEW_CHARS, VIEW_KEYS, "overall")
    return data


def _read_file(user_id: str) -> dict:
    try:
        data = json.loads(path(user_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return sanitize(data) if isinstance(data, dict) else {}


def load_for(user=None, sess=None) -> dict:
    """Saved search filters for a signed-in user or one browser session."""
    if user and user.get("id"):
        return _read_file(user["id"]) or dict(DEFAULTS)
    if sess is not None:
        saved = sess.get("search_prefs")
        if isinstance(saved, dict):
            return sanitize(saved)
    return dict(DEFAULTS)


def _write_file(user_id: str, data: dict) -> None:
    target = path(user_id)
    temp = target.with_name(target.name + ".tmp")
    temp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(temp, target)


def save_for(user, sess, prefs: dict) -> dict:
    clean = sanitize(prefs)
    if user and user.get("id"):
        try:
            _write_file(user["id"], clean)
        except OSError:
            pass
    if sess is not None:
        sess["search_prefs"] = clean
    return clean


def reset_filters_for(user=None, sess=None) -> None:
    """Clear the saved search filters after a card goes up for sale.

    The order and the view stay. A new listing is then not hidden by an old
    saved search word, game or price range.
    """
    prefs = load_for(user, sess)
    for name in ("q", "game", "scale", "min_grade", "max_grade", "min_price",
                 "max_price", "seller", "slab"):
        prefs[name] = DEFAULTS[name]
    save_for(user, sess, prefs)


def clear_for(user=None, sess=None) -> None:
    if user and user.get("id"):
        try:
            path(user["id"]).unlink()
        except OSError:
            pass
    if sess is not None:
        sess.pop("search_prefs", None)
