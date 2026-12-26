"""Star reviews that buyers and sellers leave about one paid card sale.

Only the two accounts of a paid card sale can review each other: the buyer
rates the seller and the seller rates the buyer. Each gives 1 to 5 stars and
an optional short note. One review for each side of one sale; a later send
replaces the earlier review. Reviews are kept in data/user_reviews and show
on the Trade page, on the sold card page and in the dashboard.
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

from . import accounts, chat, clock, profiles, sellers

STARS = (1, 2, 3, 4, 5)
TEXT_MAX = 300
SIDES = ("buyer", "seller")  # buyer reviews the seller, seller reviews the buyer
STAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
_LOCK = threading.Lock()


def folder() -> Path:
    path = accounts.root() / "user_reviews"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _record_path(order_id: str) -> Path:
    return folder() / (str(order_id) + ".json")


def _stamp() -> str:
    return time.strftime(STAMP_FORMAT, time.gmtime())


def _read(order_id: str) -> dict:
    order_id = str(order_id or "")
    if not sellers._valid_order_id(order_id):
        return {}
    try:
        data = json.loads(_record_path(order_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(order_id: str, data: dict) -> None:
    target = _record_path(order_id)
    temp = target.with_name(target.name + ".tmp")
    temp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(temp, target)


def side_of(sale: dict, user_key: str) -> str:
    """'buyer' or 'seller' for one party of a sale, else ''."""
    user_key = str(user_key or "")
    if not user_key or not isinstance(sale, dict):
        return ""
    buyer = str(sale.get("buyer_key") or "")
    seller = str(sale.get("seller_key") or "")
    if user_key == buyer and user_key != seller:
        return "buyer"
    if user_key == seller and user_key != buyer:
        return "seller"
    return ""


def other_key(sale: dict, side: str) -> str:
    """The account key of the other person in one side of a sale."""
    if not isinstance(sale, dict):
        return ""
    side = str(side or "")
    if side == "buyer":
        return str(sale.get("seller_key") or "")
    if side == "seller":
        return str(sale.get("buyer_key") or "")
    return ""


def _stars(value) -> int:
    if isinstance(value, bool):
        raise ValueError("stars")
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        raise ValueError("stars") from None
    if number not in STARS:
        raise ValueError("stars")
    return number


def _clean_text(text) -> str:
    value = " ".join(str(text or "").split())
    if len(value) > TEXT_MAX:
        raise ValueError("text")
    if value and chat.contact_reason(value):
        raise ValueError("contact")
    return value


def _base_record(order_id: str, sale: dict) -> dict:
    return {
        "order_id": order_id,
        "seller_key": str(sale.get("seller_key") or ""),
        "buyer_key": str(sale.get("buyer_key") or ""),
        "card_id": str(sale.get("card_id") or ""),
        "title": str(sale.get("title") or ""),
        "amount": str(sale.get("amount") or ""),
        "paid_at": str(sale.get("paid_at") or ""),
        "reviews": {},
    }


def submit(order_id: str, from_key: str, stars, text="") -> dict:
    """Save one side's review of a paid sale.

    Raises LookupError for an unknown sale, PermissionError when the account
    is not the buyer or the seller, and ValueError('stars' | 'text' |
    'contact') for a refused review.
    """
    order_id = str(order_id or "")
    sale = sellers.read_sale(order_id)
    if not sale:
        raise LookupError("sale not found")
    side = side_of(sale, from_key)
    if not side:
        raise PermissionError("not a party to this sale")
    value = _stars(stars)
    note = _clean_text(text)
    with _LOCK:
        record = _read(order_id) or _base_record(order_id, sale)
        reviews = record.get("reviews") if isinstance(record.get("reviews"), dict) else {}
        reviews[side] = {
            "stars": value,
            "text": note,
            "at": _stamp(),
            "by": str(from_key),
            "about": other_key(sale, side),
        }
        record["reviews"] = reviews
        _write(order_id, record)
        return record


def review_on(order_id: str, side: str) -> dict:
    """The saved review of one side of a sale, or an empty dict."""
    if str(side or "") not in SIDES:
        return {}
    reviews = _read(order_id).get("reviews")
    if not isinstance(reviews, dict):
        return {}
    review = reviews.get(side)
    return dict(review) if isinstance(review, dict) else {}


def _all_records() -> list:
    rows = []
    try:
        targets = sorted(folder().glob("*.json"))
    except OSError:
        return []
    for target in targets:
        record = _read(target.stem)
        if record:
            rows.append(record)
    rows.sort(key=lambda row: str(row.get("paid_at") or ""), reverse=True)
    return rows


def _name_of(key: str, cache: dict) -> str:
    key = str(key or "")
    if key not in cache:
        person = profiles.read_by_key(key) or {}
        cache[key] = str(person.get("name") or "User")
    return cache[key]


def _rows_of(record: dict, cache: dict) -> list:
    """Review rows of one sale record: one dict for each saved review."""
    rows = []
    sale = {"buyer_key": record.get("buyer_key"), "seller_key": record.get("seller_key")}
    reviews = record.get("reviews") if isinstance(record.get("reviews"), dict) else {}
    for side in SIDES:
        review = reviews.get(side)
        if not isinstance(review, dict):
            continue
        try:
            stars = int(review.get("stars") or 0)
        except (TypeError, ValueError):
            stars = 0
        if stars not in STARS:
            continue
        about = str(review.get("about") or other_key(sale, side) or "")
        by = str(review.get("by") or "")
        rows.append({
            "order_id": str(record.get("order_id") or ""),
            "stars": stars,
            "text": str(review.get("text") or ""),
            "at": str(review.get("at") or ""),
            "side": side,
            "about_role": "seller" if side == "buyer" else "buyer",
            "title": str(record.get("title") or ""),
            "card_id": str(record.get("card_id") or ""),
            "seller_key": str(record.get("seller_key") or ""),
            "from_key": by,
            "from_name": _name_of(by, cache),
            "to_key": about,
        })
    return rows


def _tally(rows: list) -> dict:
    count = len(rows)
    average = round(sum(row["stars"] for row in rows) / count, 2) if count else 0.0
    return {"count": count, "average": average}


def _summary_of(rows: list) -> dict:
    return {
        "count": len(rows),
        "average": _tally(rows)["average"],
        "as_seller": _tally([row for row in rows if row["about_role"] == "seller"]),
        "as_buyer": _tally([row for row in rows if row["about_role"] == "buyer"]),
    }


def _collect(user_key: str) -> tuple:
    """(reviews about this account, reviews written by this account)."""
    user_key = str(user_key or "")
    received, given = [], []
    if not user_key:
        return received, given
    cache = {}
    for record in _all_records():
        for row in _rows_of(record, cache):
            if row["to_key"] == user_key:
                received.append(row)
            if row["from_key"] == user_key:
                given.append(row)
    received.sort(key=lambda row: row["at"], reverse=True)
    given.sort(key=lambda row: row["at"], reverse=True)
    return received, given


def summary_for(user_key: str) -> dict:
    """Average stars and counts of the reviews about one account."""
    received, _ = _collect(user_key)
    return _summary_of(received)


def board(limit: int = 5) -> dict:
    """Summaries and newest reviews about every account, from one scan."""
    cache = {}
    buckets: dict = {}
    rows_by: dict = {}
    for record in _all_records():
        for row in _rows_of(record, cache):
            key = row["to_key"]
            if not key:
                continue
            bucket = buckets.setdefault(key, [])
            bucket.append(row)
            rows_by.setdefault(key, []).append(row)
    summaries = {key: _summary_of(rows) for key, rows in buckets.items()}
    for key, rows in rows_by.items():
        rows.sort(key=lambda row: row["at"], reverse=True)
        rows_by[key] = rows[:limit]
    return {"summaries": summaries, "reviews": rows_by}


def overview(user_key: str, limit: int = 20) -> dict:
    """Reviews about one account and the paid sales that wait for its review."""
    user_key = str(user_key or "")
    received, given = _collect(user_key)
    pending = []
    if user_key:
        for sale in sellers.list_sales(limit=sellers.SALES_SCAN_LIMIT):
            side = side_of(sale, user_key)
            if not side:
                continue
            order_id = str(sale.get("order_id") or "")
            if review_on(order_id, side):
                continue
            other = other_key(sale, side)
            person = profiles.read_by_key(other) or {}
            try:
                amount_text = "$%.2f" % float(sale.get("amount") or 0)
            except (TypeError, ValueError):
                amount_text = "$%s" % (sale.get("amount") or "0.00")
            pending.append({
                "order_id": order_id,
                "side": side,
                "to_key": other,
                "to_name": str(person.get("name") or "User"),
                "title": str(sale.get("title") or "Card"),
                "amount_text": amount_text,
                "date_text": clock.date(sale.get("paid_at")),
                "card_url": (("/trade/card/%s/%s" % (sale.get("seller_key"), sale.get("card_id")))
                             if sale.get("seller_key") and sale.get("card_id") else ""),
            })
    return {
        "received": received[:limit],
        "pending": pending[:limit],
        "summary": _summary_of(received),
        "given": len(given),
    }


def for_card(seller_key: str, card_id: str) -> dict | None:
    """Newest paid sale record of one card, or None."""
    seller_key = str(seller_key or "")
    card_id = str(card_id or "")
    if not seller_key or not card_id:
        return None
    for sale in sellers.list_sales(limit=sellers.SALES_SCAN_LIMIT):
        if (str(sale.get("seller_key") or "") == seller_key
                and str(sale.get("card_id") or "") == card_id):
            return sale
    return None
