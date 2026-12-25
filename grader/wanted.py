"""Cards a member wants ("I want this card").

A signed-in member marks a card they want from its card page. The list is
kept per account under ``data/wanted/<user_key>.json``. When a matching card
goes up for sale, the site sends a phone push to every member who wants it,
with the picture of the card that was just listed. Matching uses the card name,
card number, year and set name.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time

from . import accounts, profiles

STAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
MAX_WANTED = 100
_LOCK_KEY = hashlib.sha256(b"carder-wanted-cards").hexdigest()[:32]


def folder():
    path = accounts.root() / "wanted"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _valid_key(user_key) -> bool:
    return profiles.valid_key(str(user_key or ""))


def _path(user_key: str):
    return folder() / (user_key + ".json")


def _words(value) -> list:
    text = re.sub(r"[^a-z0-9]+", " ", str(value or "").lower())
    return [part for part in text.split() if part]


def _number(value) -> str:
    return re.sub(r"[^a-z0-9]", "", str(value or "").lower())


def _year(value) -> str:
    found = re.search(r"(19|20)\d{2}", str(value or ""))
    return found.group(0) if found else ""


def card_row(card: dict) -> dict:
    """The wanted-card row for one card."""
    name = " ".join(str(card.get("name") or "").split())
    year = str(card.get("year") or "").strip()
    set_name = " ".join(str(card.get("set") or "").split())
    number = str(card.get("number") or "").strip()
    ident = hashlib.sha1(("|".join([" ".join(_words(name)), _number(number),
                                    _year(year), " ".join(_words(set_name))]))
                         .encode("utf-8")).hexdigest()[:16]
    label = " ".join(part for part in (year, set_name, name, ("#" + number) if number else "") if part)
    return {"id": ident, "name": name, "year": year, "set": set_name,
            "number": number, "label": label[:160]}


def matches(card: dict, want: dict) -> bool:
    """True when one for-sale card is the card a member said they want."""
    card_name, want_name = _words(card.get("name")), _words(want.get("name"))
    if not card_name or not want_name:
        return False
    a, b = set(card_name), set(want_name)
    if not (a <= b or b <= a):
        return False
    if _number(card.get("number")) != _number(want.get("number")):
        return False
    card_year, want_year = _year(card.get("year")), _year(want.get("year"))
    if card_year and want_year and card_year != want_year:
        return False
    card_set, want_set = _words(card.get("set")), _words(want.get("set"))
    if card_set and want_set:
        a, b = set(card_set), set(want_set)
        if not (a <= b or b <= a):
            return False
    return True


def list_for(user_key: str) -> list:
    """Every card one member wants, oldest first."""
    user_key = str(user_key or "")
    if not _valid_key(user_key):
        return []
    try:
        data = json.loads(_path(user_key).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    rows = []
    for item in data if isinstance(data, list) else []:
        if isinstance(item, dict) and item.get("id") and item.get("name"):
            rows.append(item)
    return rows


def _save(user_key: str, rows: list) -> None:
    target = _path(user_key)
    temp = target.with_name(target.name + ".%d.tmp" % os.getpid())
    temp.write_text(json.dumps(rows[-MAX_WANTED:], indent=2), encoding="utf-8")
    os.replace(temp, target)


def ids_for(user_key: str) -> set:
    return {str(row.get("id") or "") for row in list_for(user_key)}


def has(user_key: str, card: dict) -> bool:
    """True when the member already said they want this card."""
    return bool(card) and card_row(card)["id"] in ids_for(user_key)


def toggle(user_key: str, card: dict) -> tuple:
    """Add or remove one wanted card. Returns (added, row)."""
    user_key = str(user_key or "")
    row = card_row(card)
    if not _valid_key(user_key) or not row["name"] or not row["id"]:
        return False, row
    with accounts._user_lock(_LOCK_KEY):
        rows = list_for(user_key)
        kept = [item for item in rows if str(item.get("id") or "") != row["id"]]
        if len(kept) == len(rows):
            row["added"] = time.strftime(STAMP_FORMAT, time.gmtime())
            kept.append(row)
            _save(user_key, kept)
            return True, row
        _save(user_key, kept)
        return False, row


def remove(user_key: str, want_id: str) -> bool:
    """Remove one wanted card by its row id."""
    user_key = str(user_key or "")
    want_id = str(want_id or "")
    if not _valid_key(user_key) or not want_id:
        return False
    with accounts._user_lock(_LOCK_KEY):
        rows = list_for(user_key)
        kept = [item for item in rows if str(item.get("id") or "") != want_id]
        if len(kept) == len(rows):
            return False
        _save(user_key, kept)
        return True


def summary(query: str = "") -> list:
    """Public list of wanted cards: card details and how many members want each."""
    groups = {}
    try:
        files = sorted(folder().glob("*.json"))
    except OSError:
        files = []
    for target in files:
        user_key = target.stem
        if not _valid_key(user_key):
            continue
        for row in list_for(user_key):
            ident = str(row.get("id") or "")
            if not ident:
                continue
            group = groups.setdefault(ident, {
                "id": ident, "name": row.get("name") or "",
                "number": row.get("number") or "", "year": row.get("year") or "",
                "set": row.get("set") or "", "label": row.get("label") or "",
                "count": 0, "last_added": "",
            })
            group["count"] += 1
            added = str(row.get("added") or "")
            if added > group["last_added"]:
                group["last_added"] = added
    tokens = _words(query)
    rows = []
    for group in groups.values():
        if tokens:
            words = _words(group.get("label") or "%s %s" % (group.get("name"), group.get("number")))
            if not all(any(token in word for word in words) for token in tokens):
                continue
        rows.append(group)
    rows.sort(key=lambda row: (-int(row.get("count") or 0), (row.get("label") or "").lower()))
    return rows


def find_watchers(card: dict, exclude_key: str = "") -> list:
    """Every (user_key, wanted row) pair that wants a matching card."""
    hits = []
    try:
        files = sorted(folder().glob("*.json"))
    except OSError:
        return hits
    for target in files:
        user_key = target.stem
        if not _valid_key(user_key) or (exclude_key and user_key == exclude_key):
            continue
        for row in list_for(user_key):
            if matches(card, row):
                hits.append((user_key, row))
                break
    return hits
