"""Cards a member wants ("I want this card").

A signed-in member marks a card they want from its card page. The list is
kept per account under ``data/wanted/<user_key>.json``. When a matching card
goes up for sale, the site sends a phone push to every member who wants it,
with the picture of the card that was just listed. Matching uses the card name,
card number, year and set name.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import time

from . import accounts, profiles

STAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
MAX_WANTED = 100
IMAGE_KEEP_SECONDS = 86400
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


def clean_min_grade(value):
    """Optional minimum grade: None for empty, a number 1 to 10 in 0.5 steps, or None."""
    text = str(value if value is not None else "").strip().replace(",", ".")
    if not text:
        return None
    try:
        number = float(text)
    except (TypeError, ValueError):
        return None
    if number != number or not (1 <= number <= 10):
        return None
    if abs(number * 2 - round(number * 2)) > 1e-9:
        return None
    return round(number, 2)


def _grade_text(value) -> str:
    number = clean_min_grade(value)
    return ("%g+" % number) if number is not None else ""


def _card_grade(card: dict):
    try:
        return float(card.get("grade"))
    except (TypeError, ValueError):
        return None


def grade_ok(card: dict, want: dict) -> bool:
    """True when a listed card meets the wanted grade minimum (empty means any grade)."""
    need = clean_min_grade(want.get("min_grade"))
    if need is None:
        return True
    have = _card_grade(card)
    return have is not None and have >= need


def card_row(card: dict, min_grade=None) -> dict:
    """The wanted-card row for one card."""
    name = " ".join(str(card.get("name") or "").split())
    year = str(card.get("year") or "").strip()
    set_name = " ".join(str(card.get("set") or "").split())
    maker = " ".join(str(card.get("maker") or "").split())
    variant = " ".join(str(card.get("variant") or "").split())
    number = str(card.get("number") or "").strip()
    ident = hashlib.sha1(("|".join([" ".join(_words(name)), _number(number),
                                    _year(year), " ".join(_words(set_name))]))
                         .encode("utf-8")).hexdigest()[:16]
    label = " ".join(part for part in (year, set_name, name, ("#" + number) if number else "") if part)
    return {"id": ident, "name": name, "year": year, "set": set_name,
            "maker": maker, "variant": variant,
            "number": number, "label": label[:160],
            "min_grade": clean_min_grade(min_grade)}


def image_folder():
    path = accounts.root() / "wanted_images"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _valid_want_id(want_id) -> bool:
    text = str(want_id or "")
    return len(text) == 16 and all(ch in "0123456789abcdef" for ch in text)


def image_path(want_id: str):
    return image_folder() / (str(want_id or "") + ".webp")


def has_image(want_id: str) -> bool:
    return _valid_want_id(want_id) and image_path(want_id).is_file()


def _wanted_ids() -> set:
    ids = set()
    try:
        files = sorted(folder().glob("*.json"))
    except OSError:
        return ids
    for target in files:
        if not _valid_key(target.stem):
            continue
        for row in list_for(target.stem):
            ident = str(row.get("id") or "")
            if ident:
                ids.add(ident)
    return ids


def _prune_images() -> None:
    """Remove old confirmation pictures that no wanted list uses."""
    try:
        files = list(image_folder().glob("*.webp")) + list(image_folder().glob("*.jpg"))
    except OSError:
        return
    if not files:
        return
    kept = _wanted_ids()
    cutoff = time.time() - IMAGE_KEEP_SECONDS
    for target in files:
        ident = target.stem
        if ident in kept:
            continue
        try:
            if target.stat().st_mtime < cutoff:
                target.unlink()
        except OSError:
            pass


def save_image(want_id: str, raw: bytes) -> bool:
    """Save a local WebP copy of the Sports Card Pro card picture."""
    if not _valid_want_id(want_id) or not raw:
        return False
    try:
        from PIL import Image
        with Image.open(io.BytesIO(raw)) as picture:
            card_picture = picture.convert("RGB")
            card_picture.thumbnail((480, 480))
            target = image_path(want_id)
            temp = target.with_name(target.name + ".%d.tmp" % os.getpid())
            card_picture.save(temp, "WEBP", quality=88, method=4)
        os.replace(temp, target)
    except Exception:
        return False
    _prune_images()
    return True


def decorate(row: dict) -> dict:
    """A stored wanted row plus picture and grade text for page display."""
    item = dict(row)
    ident = str(item.get("id") or "")
    item["min_grade"] = clean_min_grade(item.get("min_grade"))
    item["min_grade_text"] = _grade_text(item.get("min_grade"))
    item["has_image"] = has_image(ident)
    return item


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


def clean_price_guide(guide) -> dict:
    """Clean a saved Sports Card Pro price guide for one wanted card."""
    if not isinstance(guide, dict):
        return {}
    prices = {}
    raw_prices = guide.get("prices")
    if isinstance(raw_prices, dict):
        for label, value in raw_prices.items():
            label = str(label or "").strip()[:60]
            try:
                number = float(value)
            except (TypeError, ValueError):
                continue
            if label and number == number and number >= 0:
                prices[label] = round(number, 2)
    out = {
        "prices": prices,
        "url": str(guide.get("url") or "")[:300],
        "product": str(guide.get("product") or "")[:160],
        "updated": str(guide.get("updated") or "")[:30],
        "note": str(guide.get("note") or "")[:200],
    }
    if not prices and not out["note"] and not out["url"]:
        return {}
    return out


def _price_text(value) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return ""
    if number != number or number < 0:
        return ""
    return "$%s" % "{:,.2f}".format(number)


def _graded_column(grade) -> str:
    try:
        from . import card_prices
        return card_prices.grade_column(grade, "bgs")
    except Exception:
        return ""


def _stored_row(card: dict, min_grade=None, scp=None, image_bytes: bytes = b"",
                price_guide=None) -> dict:
    row = card_row(card, min_grade=min_grade)
    if not row["id"]:
        return row
    if image_bytes:
        save_image(row["id"], image_bytes)
    ref = scp if isinstance(scp, dict) else {}
    if ref:
        row["scp_product"] = str(ref.get("product") or "")[:160]
        row["scp_set"] = str(ref.get("set") or "")[:160]
        row["scp_url"] = str(ref.get("url") or "")[:300]
        row["scp_id"] = str(ref.get("product_id") or "")[:40]
    guide = clean_price_guide(price_guide)
    if guide:
        row["price_guide"] = guide
    row["image_source"] = "sportscardspro" if has_image(row["id"]) else ""
    return row


def set_price_guide(user_key: str, want_id: str, guide) -> bool:
    """Save Sports Card Pro raw and graded prices on one wanted row."""
    user_key = str(user_key or "")
    want_id = str(want_id or "")
    clean = clean_price_guide(guide)
    if not _valid_key(user_key) or not want_id or not clean:
        return False
    with accounts._user_lock(_LOCK_KEY):
        rows = list_for(user_key)
        found = False
        for row in rows:
            if str(row.get("id") or "") == want_id:
                row["price_guide"] = clean
                found = True
        if found:
            _save(user_key, rows)
        return found


def price_rows() -> list:
    """Every (user_key, wanted row) pair, for the price refresh tool."""
    out = []
    try:
        files = sorted(folder().glob("*.json"))
    except OSError:
        return out
    for target in files:
        user_key = str(target.stem or "")
        if not _valid_key(user_key):
            continue
        for row in list_for(user_key):
            out.append((user_key, row))
    return out


def toggle(user_key: str, card: dict, min_grade=None, scp=None,
           image_bytes: bytes = b"", price_guide=None) -> tuple:
    """Add or remove one wanted card. Returns (added, row)."""
    user_key = str(user_key or "")
    row = _stored_row(card, min_grade=min_grade, scp=scp, image_bytes=image_bytes,
                      price_guide=price_guide)
    if not _valid_key(user_key) or not row["name"] or not row["id"]:
        return False, row
    with accounts._user_lock(_LOCK_KEY):
        rows = list_for(user_key)
        kept = [item for item in rows if str(item.get("id") or "") != row["id"]]
        if len(kept) == len(rows):
            row["added"] = time.strftime(STAMP_FORMAT, time.gmtime())
            kept.append(row)
            _save(user_key, kept)
            return True, decorate(row)
        _save(user_key, kept)
        return False, decorate(row)


def add(user_key: str, card: dict, min_grade=None, scp=None,
        image_bytes: bytes = b"", price_guide=None) -> tuple:
    """Add or update one wanted card after the picture check. Returns (added, row)."""
    user_key = str(user_key or "")
    row = _stored_row(card, min_grade=min_grade, scp=scp, image_bytes=image_bytes,
                      price_guide=price_guide)
    if not _valid_key(user_key) or not row["name"] or not row["id"]:
        return False, row
    with accounts._user_lock(_LOCK_KEY):
        rows = list_for(user_key)
        old = next((item for item in rows if str(item.get("id") or "") == row["id"]), None)
        kept = [item for item in rows if str(item.get("id") or "") != row["id"]]
        if (old and not row.get("price_guide")
                and isinstance(old.get("price_guide"), dict)):
            row["price_guide"] = old["price_guide"]
        row["added"] = str((old or {}).get("added") or "") or time.strftime(STAMP_FORMAT, time.gmtime())
        kept.append(row)
        _save(user_key, kept)
        return (old is None), decorate(row)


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
    """Public list of wanted cards with counts and Sports Card Pro prices."""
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
                "set": row.get("set") or "", "maker": row.get("maker") or "",
                "variant": row.get("variant") or "", "label": row.get("label") or "",
                "count": 0, "last_added": "", "min_grade": None,
                "grade_counts": {}, "grade_values": {}, "price_guide": {},
                "scp_url": str(row.get("scp_url") or ""),
            })
            group["count"] += 1
            added = str(row.get("added") or "")
            if added > group["last_added"]:
                group["last_added"] = added
            grade = clean_min_grade(row.get("min_grade"))
            label = ("Grade " + _grade_text(grade)) if _grade_text(grade) else "Any grade"
            group["grade_counts"][label] = group["grade_counts"].get(label, 0) + 1
            if grade is not None:
                group["grade_values"][label] = grade
                if group["min_grade"] is None or grade < group["min_grade"]:
                    group["min_grade"] = grade
            if not group.get("scp_url") and row.get("scp_url"):
                group["scp_url"] = str(row.get("scp_url"))[:300]
            guide = row.get("price_guide")
            if isinstance(guide, dict) and isinstance(guide.get("prices"), dict):
                old_guide = group.get("price_guide") or {}
                old_updated = str(old_guide.get("updated") or "")
                new_updated = str(guide.get("updated") or "")
                if not old_guide or new_updated >= old_updated:
                    group["price_guide"] = guide
    tokens = _words(query)
    rows = []
    for group in groups.values():
        if tokens:
            words = _words(group.get("label") or "%s %s" % (group.get("name"), group.get("number")))
            if not all(any(token in word for word in words) for token in tokens):
                continue
        group["has_image"] = has_image(str(group.get("id") or ""))
        group["min_grade_text"] = _grade_text(group.get("min_grade"))
        grades = sorted(group.pop("grade_counts", {}).items(),
                        key=lambda pair: (pair[0] == "Any grade", -pair[1], pair[0]))
        grade_values = group.pop("grade_values", {})
        group["grades"] = [{"label": label, "count": count} for label, count in grades]
        guide = group.pop("price_guide", {}) or {}
        prices = guide.get("prices") if isinstance(guide.get("prices"), dict) else {}
        raw_value = prices.get("Ungraded")
        group["has_prices"] = bool(prices)
        group["raw_price_text"] = _price_text(raw_value)
        min_prices = []
        for grade in sorted(set(grade_values.values()), reverse=True):
            column = _graded_column(grade)
            value = prices.get(column) if column else None
            min_prices.append({
                "label": "Grade %g+" % grade,
                "column": column,
                "price_text": _price_text(value) if value is not None else "",
            })
        group["min_prices"] = min_prices
        rows.append(group)
    rows.sort(key=lambda row: (-int(row.get("count") or 0), (row.get("label") or "").lower()))
    return rows


def remove_matching(user_key: str, card: dict) -> int:
    """Remove a buyer's wanted entries that match the card they just bought."""
    user_key = str(user_key or "")
    if not _valid_key(user_key) or not isinstance(card, dict):
        return 0
    removed = 0
    with accounts._user_lock(_LOCK_KEY):
        rows = list_for(user_key)
        kept = []
        for row in rows:
            if matches(card, row) and grade_ok(card, row):
                removed += 1
            else:
                kept.append(row)
        if removed:
            _save(user_key, kept)
    return removed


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
            if matches(card, row) and grade_ok(card, row):
                hits.append((user_key, row))
                break
    return hits
