"""Public card browsing: collect, filter and order cards for sale."""

from __future__ import annotations

import unicodedata
from urllib.parse import quote

from . import accounts, games, moderation, pictures, profiles, search_prefs

CORNER_WORDS = {"tl": "top left", "tr": "top right", "bl": "bottom left", "br": "bottom right"}
WORD_PUNCT = ".,;:!?()[]{}'\""
STATE_WORDS = {"raw": False, "graded": True, "slab": True}
FLAW_KEYS = ("kind", "label", "grade", "damage_pct", "severity", "length",
             "thickness", "area")


def _title(card: dict) -> str:
    parts = [card.get("year") or "", card.get("set") or "", card.get("name") or ""]
    text = " ".join(str(part) for part in parts if part).strip()
    if card.get("number"):
        text += " #%s" % card["number"]
    return text or "Card"


def _display_card(raw: dict, key: str, owner_name: str) -> dict:
    card = dict(raw)
    owner = quote(str(key))
    photo = str(card.get("photo") or "")
    if photo and not pictures.exists_by_key(key, photo):
        card["photo"] = ""
        photo = ""
    card["photo_url"] = "/trade/photo/%s/%s" % (owner, quote(photo)) if photo else ""
    if photo:
        card.update(pictures.crop_urls(
            "/trade/photo/crop/%s/%s/" % (owner, quote(str(card.get("id") or ""))), card))
    card["detail_url"] = "/trade/card/%s/%s" % (key, card.get("id") or "")
    card["owner_key"] = key
    card["owner_name"] = owner_name
    card["title"] = _title(card)
    card["graded_slab"] = bool(card.get("slab_company") and card.get("cert_number"))
    sides = {}
    for side_name, side_raw in (raw.get("sides") or {}).items():
        if not isinstance(side_raw, dict):
            continue
        side_card = dict(side_raw)
        side_photo = str(side_card.get("photo") or "")
        if side_photo and not pictures.exists_by_key(key, side_photo):
            side_card["photo"] = ""
            side_photo = ""
        side_card["photo_url"] = ("/trade/photo/%s/%s" % (owner, quote(side_photo))
                                  if side_photo else "")
        if side_photo:
            side_card.update(pictures.crop_urls(
                "/trade/photo/crop/%s/%s/" % (owner, quote(str(side_card.get("id") or ""))),
                side_card))
        side_card["detail_url"] = "/trade/card/%s/%s" % (key, side_card.get("id") or "")
        sides[side_name] = side_card
    if sides:
        card["sides"] = sides
        other = sides.get(card.get("other_side") or "")
        if other is not None:
            card["other_side_card"] = other
    return card


def _profile_rows(profile: dict) -> list[dict]:
    key = str(profile.get("key") or "")
    name = profile.get("name") or "User"
    rows = []
    for raw in accounts.active_for_sale(accounts.read_by_key(key),
                                        accounts.sold_ledger_by_key(key)):
        card = _display_card(raw, key, name)
        rows.append({
            "key": key,
            "name": name,
            "card": card,
            "photo_url": card["photo_url"],
            "detail_url": card["detail_url"],
        })
    return rows


def listings() -> list:
    """Every card marked for sale, with its public display links."""
    rows = []
    blocked = moderation.blocked_keys()
    for profile in profiles.list_profiles():
        if str(profile.get("key") or "") in blocked:
            continue
        rows.extend(_profile_rows(profile))
    return rows


def _number(value):
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _in_range(value, low, high) -> bool:
    if low is None and high is None:
        return True
    number = _number(value)
    if number is None:
        return False
    if low is not None and number < low:
        return False
    if high is not None and number > high:
        return False
    return True


def _slab_matches(card: dict, wanted: str) -> bool:
    if not wanted:
        return True
    if wanted == "raw":
        return not card.get("graded_slab")
    return (card.get("slab_company") or "").upper() == wanted


def _fold(value) -> str:
    """Search text in lower case with accents removed and spaces tidied."""
    raw = unicodedata.normalize("NFKD", str(value or ""))
    plain = "".join(ch for ch in raw if not unicodedata.combining(ch))
    return " ".join(plain.casefold().split())


def _query_words(text) -> list[str]:
    """Each word of a query, with case, accents and edge punctuation ignored."""
    spaced = _fold(text).replace(",", " ").replace(";", " ")
    words = []
    for part in spaced.split():
        word = part.strip(WORD_PUNCT)
        if word:
            words.append(word)
    return words


def _mapping_words(data: dict) -> list[str]:
    """Every label and value in one flat stat map."""
    words = []
    for name, value in data.items():
        words.extend(str(name).replace("_", " ").split())
        if value not in (None, ""):
            words.append(str(value))
    return words


def _breakdown_words(breakdown: dict) -> list[str]:
    """Every value and label in a saved score breakdown."""
    words = []
    centering = breakdown.get("centering")
    if isinstance(centering, dict):
        words.extend(_mapping_words(centering))
    for group in ("corners", "edges"):
        for item in breakdown.get(group) or []:
            if not isinstance(item, dict):
                continue
            for value in item.values():
                if value not in (None, ""):
                    words.append(str(value))
            corner = CORNER_WORDS.get(str(item.get("id") or ""))
            if corner:
                words.append(corner)
    surface = breakdown.get("surface")
    if isinstance(surface, dict):
        words.extend(_mapping_words(surface))
    for line in breakdown.get("summary") or []:
        words.append(str(line))
    return words


def _flaw_words(flaws) -> list[str]:
    """Every public raw-card flaw stat, with display labels and word forms."""
    words = []
    for flaw in flaws or []:
        if not isinstance(flaw, dict):
            continue
        for key in FLAW_KEYS:
            value = flaw.get(key)
            if value not in (None, ""):
                words.append(str(value))
        label = str(flaw.get("label") or "")
        if label:
            words.extend([label.replace("-", " "), label.replace(" ", "-")])
    if words:
        words.extend(["flaw", "flaw outlines"])
    return words


def _stat_words(card: dict) -> list[str]:
    """Every public card stat as search text, with its display words."""
    words = []
    for key in ("name", "set", "number", "year", "maker", "release", "side",
                "game", "scale", "slab_company", "cert_number", "designation",
                "added"):
        value = card.get(key)
        if value not in (None, ""):
            words.append(str(value))
    cert = str(card.get("cert_number") or "").strip()
    if cert:
        words.append("#%s" % cert)
    added = str(card.get("added") or "")
    if added:
        words.append(added[:16].replace("T", " "))
    label = games.label(card.get("game"))
    if label:
        words.append(label)
    scale = str(card.get("scale") or "").strip().lower()
    if scale:
        words.append("%s-style" % scale)
    grade = card.get("grade")
    if grade is not None:
        words.append(str(grade))
    price = card.get("price")
    if price is not None:
        try:
            value = float(price)
            words.extend([str(price), "%.2f" % value, "$%.2f" % value])
        except (TypeError, ValueError):
            words.append(str(price))
    subs = card.get("subgrades")
    if isinstance(subs, dict):
        for name, value in subs.items():
            words.append(str(name))
            if value is not None:
                words.append(str(value))
    breakdown = card.get("breakdown")
    if isinstance(breakdown, dict):
        words.extend(_breakdown_words(breakdown))
    graded_slab = bool(card.get("graded_slab") or (
        card.get("slab_company") and card.get("cert_number")))
    if not graded_slab:
        words.extend(_flaw_words(card.get("flaws")))
    sides = card.get("sides")
    if isinstance(sides, dict):
        for side_card in sides.values():
            if isinstance(side_card, dict):
                words.extend(_stat_words(side_card))
    return [word for word in words if str(word).strip()]


def _haystack(row: dict) -> str:
    """Everything public about a listing: every card stat, title and seller."""
    card = row.get("card") or {}
    words = [row.get("name"), row.get("key"), _title(card)]
    words.extend(_stat_words(card))
    return _fold(" ".join(str(word) for word in words if word))


def _word_matches(haystack: str, card: dict, word: str) -> bool:
    """True when a query word names the card's slab state or is in its text."""
    state = STATE_WORDS.get(word)
    if state is not None:
        return bool(card.get("graded_slab")) is state
    return word in haystack


def _matches(row: dict, prefs: dict, words: list[str]) -> bool:
    card = row["card"]
    if prefs["game"] and (card.get("game") or "").lower() != prefs["game"]:
        return False
    if prefs["scale"] and (card.get("scale") or "").lower() != prefs["scale"]:
        return False
    if prefs["seller"] and row["key"] != prefs["seller"]:
        return False
    if not _slab_matches(card, prefs["slab"]):
        return False
    if not _in_range(card.get("grade"), prefs["min_grade"], prefs["max_grade"]):
        return False
    if not _in_range(card.get("price"), prefs["min_price"], prefs["max_price"]):
        return False
    if words:
        haystack = _haystack(row)
        if not all(_word_matches(haystack, card, word) for word in words):
            return False
    return True


def _value_key(row: dict, field: str):
    value = _number(row["card"].get(field))
    return (value is None, value if value is not None else 0.0,
            row["card"].get("title") or "")


def _desc_value_key(row: dict, field: str):
    value = _number(row["card"].get(field))
    return (value is None, -value if value is not None else 0.0,
            row["card"].get("title") or "")


def _name_key(row: dict):
    card = row["card"]
    return ((card.get("name") or card.get("title") or "").lower(), row["key"])


def _seller_key(row: dict):
    return ((row["name"] or "").lower(), (row["card"].get("title") or "").lower())


def _newest_key(row: dict):
    card = row["card"]
    return (str(card.get("added") or ""), str(card.get("id") or ""))


def _sort_rows(rows: list, order: str) -> list:
    if order == "price_asc":
        rows.sort(key=lambda row: _value_key(row, "price"))
    elif order == "price_desc":
        rows.sort(key=lambda row: _desc_value_key(row, "price"))
    elif order == "grade_desc":
        rows.sort(key=lambda row: _desc_value_key(row, "grade"))
    elif order == "grade_asc":
        rows.sort(key=lambda row: _value_key(row, "grade"))
    elif order == "name_asc":
        rows.sort(key=_name_key)
    elif order == "seller_asc":
        rows.sort(key=_seller_key)
    else:
        rows.sort(key=_newest_key, reverse=True)
    return rows


def filter_sort(rows: list, prefs: dict) -> list:
    """Apply saved filters and chosen order to public listings."""
    p = search_prefs.sanitize(prefs)
    words = _query_words(p["q"])
    out = [row for row in rows if _matches(row, p, words)]
    out = _sort_rows(out, p["sort"])
    # Paid featured listings sit above all other matching cards, in the chosen order.
    return sorted(out, key=lambda row: 0 if row["card"].get("featured_active") else 1)


def seller_options(rows: list) -> list:
    """Sellers with at least one card for sale, sorted by name."""
    seen = {}
    for row in rows:
        seen[row["key"]] = row["name"]
    return sorted(seen.items(), key=lambda item: (item[1].lower(), item[0]))
