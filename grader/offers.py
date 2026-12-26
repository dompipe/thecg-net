"""Offers from buyers on cards that are for sale.

One offer is one amount from one signed-in member on one card that is for sale.
The seller can accept or decline an offer. An accepted offer can be paid with
PayPal for the offer amount, and then the card is marked sold.

Offers live in ``data/offers/offers.json``. A card that is sold or taken off
sale closes its open offers.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import secrets
import time

from . import accounts

OPEN = "open"
ACCEPTED = "accepted"
DECLINED = "declined"
CLOSED = "closed"
PAID = "paid"
STATUSES = (OPEN, ACCEPTED, DECLINED, CLOSED, PAID)
MAX_OFFERS = 2000
NAME_MAX = 80
_LOCK_KEY = hashlib.sha256(b"carder-offers").hexdigest()[:32]


def _stamp() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _valid_key(value) -> bool:
    text = str(value or "")
    return len(text) == 32 and all(ch in "0123456789abcdef" for ch in text)


def folder():
    path = accounts.root() / "offers"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _path():
    return folder() / "offers.json"


def _clean(row) -> dict | None:
    if not isinstance(row, dict):
        return None
    offer_id = str(row.get("id") or "")[:32]
    owner_key = str(row.get("owner_key") or "")
    buyer_key = str(row.get("buyer_key") or "")
    card_id = str(row.get("card_id") or "")[:40]
    status = str(row.get("status") or "")
    if (not offer_id or not _valid_key(owner_key) or not _valid_key(buyer_key)
            or not card_id or status not in STATUSES):
        return None
    try:
        amount = round(float(row.get("amount")), 2)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(amount) or amount < accounts.PRICE_MIN or amount > accounts.PRICE_MAX:
        return None
    out = {
        "id": offer_id,
        "owner_key": owner_key,
        "buyer_key": buyer_key,
        "buyer_name": " ".join(str(row.get("buyer_name") or "").split())[:NAME_MAX] or "User",
        "card_id": card_id,
        "amount": "%.2f" % amount,
        "status": status,
        "created": str(row.get("created") or "")[:32],
        "updated": str(row.get("updated") or row.get("created") or "")[:32],
    }
    if row.get("paid_at"):
        out["paid_at"] = str(row.get("paid_at"))[:32]
    return out


def _read() -> list:
    try:
        data = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    rows = []
    for item in data if isinstance(data, list) else []:
        row = _clean(item)
        if row:
            rows.append(row)
    return rows


def _write(rows: list) -> None:
    target = _path()
    clean = [row for row in (_clean(item) for item in rows) if row]
    temp = target.with_name(target.name + ".%d.tmp" % os.getpid())
    temp.write_text(json.dumps(clean, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(temp, target)


def _new_id() -> str:
    return secrets.token_hex(8)


def _find(rows: list, offer_id: str):
    target = str(offer_id or "")
    return next((row for row in rows if row.get("id") == target), None)


def get(offer_id: str) -> dict | None:
    """One offer by its id, or None."""
    return _find(_read(), offer_id)


def _newest(rows: list) -> list:
    return sorted(rows, key=lambda row: (str(row.get("created") or ""),
                                         str(row.get("id") or "")), reverse=True)


def list_for_card(owner_key: str, card_id: str) -> list:
    """Offers on one card, newest first."""
    return _newest([row for row in _read()
                    if row.get("owner_key") == str(owner_key or "")
                    and row.get("card_id") == str(card_id or "")])


def list_for_seller(owner_key: str) -> list:
    """Every offer on a seller's cards, newest first."""
    return _newest([row for row in _read()
                    if row.get("owner_key") == str(owner_key or "")])


def between(first_key: str, second_key: str) -> bool:
    """True when the two people have an offer between them."""
    pair = {str(first_key or ""), str(second_key or "")}
    if len(pair) != 2 or "" in pair:
        return False
    return any({row.get("buyer_key"), row.get("owner_key")} == pair
               for row in _read())


def buyer_offer(buyer_key: str, owner_key: str, card_id: str) -> dict | None:
    """The newest offer from one buyer on one card, or None."""
    for row in _newest(_read()):
        if (row.get("buyer_key") == str(buyer_key or "")
                and row.get("owner_key") == str(owner_key or "")
                and row.get("card_id") == str(card_id or "")):
            return row
    return None


def create(buyer_key: str, buyer_name: str, owner_key: str, card_id: str,
           amount) -> dict:
    """Save one new open offer and give it back."""
    buyer_key = str(buyer_key or "")
    owner_key = str(owner_key or "")
    card_id = str(card_id or "")[:40]
    if (not _valid_key(buyer_key) or not _valid_key(owner_key) or not card_id
            or buyer_key == owner_key):
        raise ValueError("this offer cannot be made")
    try:
        clean = round(float(amount), 2)
    except (TypeError, ValueError):
        raise ValueError("enter an offer amount") from None
    if not math.isfinite(clean) or clean < accounts.PRICE_MIN:
        raise ValueError("the offer must be at least $0.01")
    if clean > accounts.PRICE_MAX:
        raise ValueError("the offer is too large")
    name = " ".join(str(buyer_name or "").split())[:NAME_MAX] or "User"
    with accounts._user_lock(_LOCK_KEY):
        rows = _read()
        for row in rows:
            if (row.get("buyer_key") == buyer_key
                    and row.get("owner_key") == owner_key
                    and row.get("card_id") == card_id):
                if row.get("status") == OPEN:
                    raise ValueError("you already have an offer waiting for this card")
                if row.get("status") == ACCEPTED:
                    raise ValueError("the seller accepted your offer. Pay it with PayPal.")
        stamp = _stamp()
        offer = {
            "id": _new_id(),
            "owner_key": owner_key,
            "buyer_key": buyer_key,
            "buyer_name": name,
            "card_id": card_id,
            "amount": "%.2f" % clean,
            "status": OPEN,
            "created": stamp,
            "updated": stamp,
        }
        rows.append(offer)
        rows = rows[-MAX_OFFERS:]
        _write(rows)
        return _clean(offer) or offer


def _seller_change(offer_id: str, seller_key: str, wanted: str) -> dict:
    offer_id = str(offer_id or "")
    seller_key = str(seller_key or "")
    with accounts._user_lock(_LOCK_KEY):
        rows = _read()
        row = _find(rows, offer_id)
        if row is None:
            raise LookupError("offer not found")
        if row.get("owner_key") != seller_key:
            raise PermissionError("this offer is not for your card")
        if row.get("status") != OPEN:
            raise ValueError("this offer is no longer open")
        stamp = _stamp()
        row["status"] = wanted
        row["updated"] = stamp
        if wanted == ACCEPTED:
            for other in rows:
                if (other.get("id") != offer_id
                        and other.get("owner_key") == seller_key
                        and other.get("card_id") == row.get("card_id")
                        and other.get("status") == OPEN):
                    other["status"] = CLOSED
                    other["updated"] = stamp
        _write(rows)
        return row


def accept(offer_id: str, seller_key: str) -> dict:
    """Accept one open offer. Other open offers on the card close."""
    return _seller_change(offer_id, seller_key, ACCEPTED)


def decline(offer_id: str, seller_key: str) -> dict:
    """Decline one open offer."""
    return _seller_change(offer_id, seller_key, DECLINED)


def mark_paid(offer_id: str) -> dict | None:
    """Mark one accepted offer paid after PayPal confirms the payment."""
    offer_id = str(offer_id or "")
    with accounts._user_lock(_LOCK_KEY):
        rows = _read()
        row = _find(rows, offer_id)
        if row is None or row.get("status") not in (ACCEPTED, PAID):
            return None
        stamp = _stamp()
        row["status"] = PAID
        row["paid_at"] = stamp
        row["updated"] = stamp
        _write(rows)
        return row


def close_for_buyer(buyer_key: str) -> None:
    """Close open and accepted offers from one buyer (suspended or banned)."""
    buyer_key = str(buyer_key or "")
    with accounts._user_lock(_LOCK_KEY):
        rows = _read()
        changed = False
        stamp = _stamp()
        for row in rows:
            if (row.get("buyer_key") == buyer_key
                    and row.get("status") in (OPEN, ACCEPTED)):
                row["status"] = CLOSED
                row["updated"] = stamp
                changed = True
        if changed:
            _write(rows)


def close_for_card(owner_key: str, card_id: str, keep_id: str = "") -> None:
    """Close open and accepted offers on one card that is sold or off sale."""
    owner_key = str(owner_key or "")
    card_id = str(card_id or "")
    keep = str(keep_id or "")
    with accounts._user_lock(_LOCK_KEY):
        rows = _read()
        changed = False
        stamp = _stamp()
        for row in rows:
            if (row.get("owner_key") == owner_key
                    and row.get("card_id") == card_id
                    and row.get("id") != keep
                    and row.get("status") in (OPEN, ACCEPTED)):
                row["status"] = CLOSED
                row["updated"] = stamp
                changed = True
        if changed:
            _write(rows)
