"""Per-user saved card lists, one JSON file per user."""

from __future__ import annotations

import hashlib
import json
import math
import os
import time
from pathlib import Path

from . import scales

DATA_ENV = "CARDER_DATA"
DEFAULT_FOLDER = "data"
PHOTO_PERMISSION_VERSION = "2026-12-16-promotion"
LIMIT = 500  # cards kept per list
TEXT_MAX = 80  # characters in one card text field

KEY_LEN = 32
CARD_ID_LEN = 16
HEX_CHARS = frozenset("0123456789abcdef")
PHOTO_NAME_MAX = 160
PHOTO_NAME_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-"
)
NUM_DIGITS = 3
GRADE_DIGITS = 1
PRICE_MIN = 0.01
PRICE_MAX = 1_000_000
RECT_W = 1080.0
RECT_H = 1512.0
BREAKDOWN_MAX_ITEMS = 8
SUMMARY_MAX_LINES = 40
SUMMARY_LINE_MAX = 160
FLAWS_MAX = 48
SUBGRADES_MAX = 6
STAMP_FORMAT = "%Y-%m-%dT%H:%M:%S"
STAMP_FORMAT_UTC = "%Y-%m-%dT%H:%M:%SZ"
BOTH_SIDES_ERROR = "both the front and the back are needed before a card can be put up for sale"

_BREAKDOWN_CENTERING_NUM = (
    "left_pct", "right_pct", "top_pct", "bottom_pct",
    "deviation_x", "deviation_y", "deviation", "grade",
    "left_px", "right_px", "top_px", "bottom_px",
)
_BREAKDOWN_CENTERING_TEXT = ("frame_source", "tolerance")
_BREAKDOWN_ITEM_NUM = ("grade", "damage_pct", "severity")
_BREAKDOWN_SURFACE_NUM = ("grade", "severity", "count", "specks", "area_pct")
_FLAW_NUM = ("grade", "damage_pct", "severity", "length", "thickness", "area")
_CARRIED_FIELDS = (
    "price", "slab_company", "cert_number", "flaws", "guide", "sold",
    "photo_permission",
)


def root() -> Path:
    """The folder the app writes its own data into."""
    told = os.environ.get(DATA_ENV)
    if told:
        return Path(told)
    return Path(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))) / DEFAULT_FOLDER


def folder() -> Path:
    path = root() / "lists"
    path.mkdir(parents=True, exist_ok=True)
    return path


def key(user_id: str) -> str:
    """The file name of one user's list: a hash, not the account id."""
    seed = "carder-list:%s" % str(user_id or "")
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:KEY_LEN]


def path(user_id: str) -> Path:
    return folder() / (key(user_id) + ".json")


def _valid_key(user_key: str) -> bool:
    return len(user_key) == KEY_LEN and all(ch in HEX_CHARS for ch in user_key)


def _clean(text, limit: int = TEXT_MAX) -> str:
    """One field as stored: a short line of plain text."""
    return " ".join(str(text or "").split())[:limit]


def _designation(card: dict) -> str:
    """BGS label tier for a saved card: Black Label, Pristine, or empty."""
    if str(card.get("scale") or "").strip().lower() != "bgs":
        return ""
    told = scales.known_designation(card.get("designation"))
    if told:
        return told
    subs = card.get("subgrades")
    if not isinstance(subs, dict):
        return ""
    return scales.bgs_designation(subs)


def _read_cards(target: Path) -> list:
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    cards = data.get("cards") if isinstance(data, dict) else None
    out = []
    for card in (cards or []):
        if isinstance(card, dict):
            card["designation"] = _designation(card)
            out.append(card)
    return out


def read(user_id: str) -> list:
    """The cards this user saved, newest first."""
    return _read_cards(path(user_id))


def _write_json(target: Path, data: dict) -> None:
    temp = target.with_suffix(".tmp")
    try:
        temp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(temp, target)
    except OSError:
        temp.unlink(missing_ok=True)
        raise


def _write_by_key(user_key: str, cards: list) -> None:
    _write_json(folder() / (user_key + ".json"), {"cards": cards})


def _write(user_id: str, cards: list) -> None:
    _write_by_key(key(user_id), cards)


def card_id(card: dict) -> str:
    """A card's own id: the same card side saved again keeps its place."""
    seed = "|".join(str(card.get(field) or "") for field in ("game", "set", "number", "side"))
    return hashlib.sha1(seed.encode("utf-8")).hexdigest()[:CARD_ID_LEN]


def _photo_name(value) -> str:
    name = os.path.basename(str(value or "").strip())
    if not name or len(name) > PHOTO_NAME_MAX:
        return ""
    if any(ch not in PHOTO_NAME_CHARS for ch in name):
        return ""
    return name


def _num(value):
    try:
        return round(float(value), NUM_DIGITS)
    except (TypeError, ValueError):
        return None


def _clean_numbered(raw: dict, keys) -> dict:
    row = {}
    for name in keys:
        value = _num(raw.get(name))
        if value is not None:
            row[name] = value
    return row


def _clean_centering(raw):
    if not isinstance(raw, dict):
        return None
    row = _clean_numbered(raw, _BREAKDOWN_CENTERING_NUM)
    for name in _BREAKDOWN_CENTERING_TEXT:
        if raw.get(name):
            row[name] = _clean(raw.get(name), 30)
    return row


def _clean_item(item) -> dict | None:
    if not isinstance(item, dict):
        return None
    row = {"id": _clean(item.get("id"), 12)}
    row.update(_clean_numbered(item, _BREAKDOWN_ITEM_NUM))
    return row


def _clean_group_items(items) -> list | None:
    if not isinstance(items, list):
        return None
    rows = [_clean_item(item) for item in items[:BREAKDOWN_MAX_ITEMS]]
    return [row for row in rows if row is not None]


def _clean_surface(raw):
    if not isinstance(raw, dict):
        return None
    return _clean_numbered(raw, _BREAKDOWN_SURFACE_NUM)


def _clean_summary(raw):
    if not isinstance(raw, list):
        return None
    return [_clean(line, SUMMARY_LINE_MAX) for line in raw[:SUMMARY_MAX_LINES]
            if str(line or "").strip()]


def _clean_breakdown(raw) -> dict:
    """The score breakdown a card page can show after Show More."""
    if not isinstance(raw, dict):
        return {}
    out = {}
    centering = _clean_centering(raw.get("centering"))
    if centering is not None:
        out["centering"] = centering
    for group in ("corners", "edges"):
        items = _clean_group_items(raw.get(group))
        if items is not None:
            out[group] = items
    surface = _clean_surface(raw.get("surface"))
    if surface is not None:
        out["surface"] = surface
    summary = _clean_summary(raw.get("summary"))
    if summary is not None:
        out["summary"] = summary
    return out


def _clean_price(value):
    """A sale price in USD, or None when no price is set."""
    if value is None or str(value).strip() == "":
        return None
    try:
        price = round(float(value), 2)
    except (TypeError, ValueError):
        return None
    if price < PRICE_MIN or price > PRICE_MAX:
        return None
    return price


def _clean_slab_company(value) -> str:
    text = _clean(value, 10).upper()
    return text if text in ("PSA", "BGS", "CGC") else ""


def _clean_cert(value) -> str:
    text = "".join(ch for ch in str(value or "") if ch.isalnum()).upper()
    return text[:24]


def _clean_flaw_box(box) -> list | None:
    if not isinstance(box, (list, tuple)) or len(box) != 4:
        return None
    nums = [_num(value) for value in box]
    if any(value is None for value in nums):
        return None
    x = min(max(nums[0], 0.0), RECT_W)
    y = min(max(nums[1], 0.0), RECT_H)
    w = min(max(nums[2], 1.0), RECT_W - x)
    h = min(max(nums[3], 1.0), RECT_H - y)
    return [round(x, 1), round(y, 1), round(w, 1), round(h, 1)]


def _clean_flaw(item) -> dict | None:
    if not isinstance(item, dict):
        return None
    box = _clean_flaw_box(item.get("box"))
    if box is None:
        return None
    row = {"box": box, "kind": _clean(item.get("kind"), 20) or "flaw"}
    label = _clean(item.get("label"), 60)
    if label:
        row["label"] = label
    row.update(_clean_numbered(item, _FLAW_NUM))
    return row


def _clean_flaws(raw) -> list:
    """Flaw boxes in the rectified card frame (1080 x 1512), for outline overlays."""
    if not isinstance(raw, list):
        return []
    rows = [_clean_flaw(item) for item in raw[:FLAWS_MAX]]
    return [row for row in rows if row is not None]


def _guide_num(value, lo: float, hi: float):
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(number) or not lo <= number <= hi:
        return None
    return round(number, 4)


def _clean_quad(raw: dict):
    quad = raw.get("quad")
    if quad is None:
        return {}
    if not isinstance(quad, list) or len(quad) != 4:
        return None
    points = []
    for point in quad:
        if not isinstance(point, (list, tuple)) or len(point) != 2:
            return None
        x = _guide_num(point[0], -100000.0, 100000.0)
        y = _guide_num(point[1], -100000.0, 100000.0)
        if x is None or y is None:
            return None
        points.append([x, y])
    outline = {"quad": points, "exact": bool(raw.get("exact"))}
    if raw.get("detect") == "surface":
        outline["detect"] = "surface"
    margin = _guide_num(raw.get("margin"), 0.0, 30.0)
    if margin:
        outline["margin"] = margin
    bow = raw.get("bow")
    if isinstance(bow, (list, tuple)) and len(bow) == 4:
        offsets = [_guide_num(value, -10000.0, 10000.0) for value in bow]
        if all(value is not None for value in offsets):
            outline["bow"] = offsets
    return outline


def _clean_frame(raw):
    if not isinstance(raw, dict):
        return None
    limits = {"left": RECT_W, "right": RECT_W, "top": RECT_H, "bottom": RECT_H}
    rows = {}
    for name, high in limits.items():
        value = _guide_num(raw.get(name), 0.0, high)
        if value is None:
            return None
        rows[name] = value
    return rows or None


def _clean_guide(raw) -> dict | None:
    """The guide (outline request and centering frame) reused to regrade a card."""
    if not isinstance(raw, dict):
        return None
    guide = _clean_quad(raw)
    if guide is None:
        return None
    frame = _clean_frame(raw.get("frame"))
    if frame:
        guide["frame"] = frame
    return guide or None


def _card_base(payload: dict, side: str) -> dict:
    return {
        "id": "",
        "game": _clean(payload.get("game")),
        "set": _clean(payload.get("set")),
        "number": _clean(payload.get("number")),
        "name": _clean(payload.get("name")),
        "year": _clean(payload.get("year")),
        "maker": _clean(payload.get("maker")),
        "release": _clean(payload.get("release")),
        "side": _clean(side or payload.get("side")) or "front",
        "scale": _clean(payload.get("scale")),
        "grade": None,
        "subgrades": {},
        "designation": scales.known_designation(payload.get("designation")),
        "photo": _photo_name(payload.get("photo")),
        "for_sale": bool(payload.get("for_sale")),
        "price": _clean_price(payload.get("price")),
        "slab_company": _clean_slab_company(payload.get("slab_company")),
        "cert_number": _clean_cert(payload.get("cert_number")),
        "flaws": _clean_flaws(payload.get("flaws")),
        "guide": _clean_guide(payload.get("guide")),
        "sold": payload.get("sold") if isinstance(payload.get("sold"), dict) else None,
        "breakdown": _clean_breakdown(payload.get("breakdown")),
        "added": time.strftime(STAMP_FORMAT),
    }


def _card_grade(payload: dict) -> float | None:
    try:
        return round(float(payload.get("grade")), GRADE_DIGITS)
    except (TypeError, ValueError):
        return None


def _card_subgrades(payload: dict) -> dict:
    subs = payload.get("subgrades")
    out = {}
    if isinstance(subs, dict):
        for name, value in list(subs.items())[:SUBGRADES_MAX]:
            try:
                out[_clean(name, 20)] = round(float(value), GRADE_DIGITS)
            except (TypeError, ValueError):
                continue
    return out


def card_of(payload: dict, side: str = "") -> dict:
    """A saved card, made from what the page sent. Numbers are kept as sent."""
    card = _card_base(payload, side)
    if card["slab_company"] and not card["cert_number"]:
        card["slab_company"] = ""
    if card["cert_number"] and not card["slab_company"]:
        card["cert_number"] = ""
    card["grade"] = _card_grade(payload)
    card["subgrades"] = _card_subgrades(payload)
    card["designation"] = _designation(card)
    card["id"] = card_id(card)
    return card


def _carry_old_fields(card: dict, old: dict) -> None:
    if old.get("added"):
        card["added"] = old["added"]
    if old.get("for_sale"):
        card["for_sale"] = True
    if not card.get("photo") and old.get("photo"):
        card["photo"] = old["photo"]
    if not card.get("breakdown") and old.get("breakdown"):
        card["breakdown"] = old["breakdown"]
    for field in _CARRIED_FIELDS:
        if old.get(field) not in (None, "", []) and card.get(field) in (None, "", []):
            card[field] = old[field]


def add(user_id: str, payload: dict, side: str = "") -> list:
    """Save one card side and give back the whole list."""
    card = card_of(payload, side)
    if not card["number"] and not card["name"]:
        raise ValueError("a card needs a name or a number before it can be saved")
    existing = read(user_id)
    old = next((item for item in existing if item.get("id") == card["id"]), None)
    if old:
        _carry_old_fields(card, old)
    requested_sale = bool(payload.get("for_sale"))
    other = _other_side(existing, card)
    if requested_sale and other is None:
        raise ValueError(BOTH_SIDES_ERROR)
    if requested_sale and other is not None:
        if card.get("sold") or other.get("sold"):
            raise ValueError("a sold card cannot be put up for sale")
        _put_for_sale(card)
        _put_for_sale(other)
    elif card["for_sale"] and other is None:
        card["for_sale"] = False
    cards = [item for item in existing if item.get("id") != card["id"]]
    cards.insert(0, card)
    cards = cards[:LIMIT]
    _write(user_id, cards)
    return cards


def read_by_key(user_key: str) -> list:
    """The cards of one user, found by the hash of their account id."""
    user_key = str(user_key or "")
    if not _valid_key(user_key):
        return []
    return _read_cards(folder() / (user_key + ".json"))


def get_by_key(user_key: str, item_id: str) -> dict | None:
    """One card of one user, found by the account hash and the card id."""
    for card in read_by_key(user_key):
        if card.get("id") == str(item_id or ""):
            return card
    return None


def _end_photo_permission(card: dict) -> None:
    """Mark a stored photo permission as no longer active for public display."""
    record = card.get("photo_permission")
    if isinstance(record, dict):
        record["active"] = False


def promotion_allowed(card: dict) -> bool:
    """True when a card's saved photo permission covers promotion."""
    record = card.get("photo_permission") if isinstance(card, dict) else None
    return bool(isinstance(record, dict) and record.get("active")
                and record.get("version") == PHOTO_PERMISSION_VERSION)


def _find_card(cards: list, item_id: str) -> dict | None:
    target = str(item_id or "")
    return next((card for card in cards if card.get("id") == target), None)


def _other_side(cards: list, card: dict) -> dict | None:
    """The saved other side of the same card, when the list has it."""
    side = str(card.get("side") or "front")
    if side not in ("front", "back"):
        return None
    other_side = "back" if side == "front" else "front"
    return _find_card(cards, card_id(dict(card, side=other_side)))


def base_id(card: dict) -> str:
    """The id of the physical card: front and back sides share it."""
    return card_id(dict(card, side=""))


def merged_cards(cards: list) -> list:
    """One card per physical card, with its saved front and back merged inside it."""
    groups: dict[str, dict] = {}
    order: list[str] = []
    for card in cards:
        if not isinstance(card, dict):
            continue
        pid = base_id(card)
        if pid not in groups:
            groups[pid] = {"front": None, "back": None}
            order.append(pid)
        side = str(card.get("side") or "front")
        side = side if side in ("front", "back") else "front"
        if groups[pid][side] is None:
            groups[pid][side] = card
    out = []
    for pid in order:
        group = groups[pid]
        front, back = group["front"], group["back"]
        primary = front or back
        if primary is None:
            continue
        sides = {}
        if front is not None:
            sides["front"] = dict(front)
        if back is not None:
            sides["back"] = dict(back)
        merged = dict(primary)
        merged["sides"] = sides
        merged["complete"] = bool(front and back)
        merged["merged"] = merged["complete"]
        other_name = "back" if primary.get("side") != "back" else "front"
        other = sides.get(other_name)
        merged["other_side"] = other_name if other is not None else ""
        merged["other_side_card"] = other
        merged["other_id"] = (other or {}).get("id") or ""
        if other is not None and merged.get("price") is None:
            merged["price"] = other.get("price")
        added = [str(item.get("added") or "") for item in sides.values()]
        if any(added):
            merged["added"] = max(added)
        sold = next((item.get("sold") for item in sides.values()
                     if isinstance(item.get("sold"), dict)), None)
        merged["sold"] = sold
        active = bool(merged["complete"] and sold is None
                      and all(item.get("for_sale") for item in sides.values()))
        merged["for_sale"] = active
        out.append(merged)
    return out


def active_for_sale(cards: list) -> list:
    """One merged card per physical card that has both sides on sale."""
    return [card for card in merged_cards(cards)
            if card.get("for_sale") and not card.get("sold")]


def paired_other_for_sale(cards: list, card: dict) -> dict | None:
    """The saved other side of a card when it is also on sale and not sold."""
    other = _other_side(cards, card)
    if not other or not other.get("for_sale") or other.get("sold"):
        return None
    return other


def _put_for_sale(card: dict) -> None:
    card["for_sale"] = True
    card["photo_permission"] = {
        "version": PHOTO_PERMISSION_VERSION,
        "accepted_at": time.strftime(STAMP_FORMAT_UTC, time.gmtime()),
        "active": True,
    }
    if card.get("sold"):
        card["sold"] = None


def set_for_sale(user_id: str, item_id: str, for_sale: bool) -> list:
    """Put a card up for sale, with its saved other side, or take it off sale."""
    cards = read(user_id)
    card = _find_card(cards, item_id)
    if card is None:
        raise ValueError("card not found")
    other = _other_side(cards, card)
    if for_sale:
        if other is None:
            raise ValueError(BOTH_SIDES_ERROR)
        if card.get("sold") or other.get("sold"):
            raise ValueError("a sold card cannot be put up for sale")
        _put_for_sale(card)
        _put_for_sale(other)
    else:
        card["for_sale"] = False
        _end_photo_permission(card)
        if other is not None and other.get("for_sale"):
            other["for_sale"] = False
            _end_photo_permission(other)
    _write(user_id, cards)
    return cards


def delete_photo(user_id: str, item_id: str) -> tuple[list, str]:
    """Clear one card's saved photo and take it off sale. Returns (cards, old name)."""
    cards = read(user_id)
    card = _find_card(cards, item_id)
    if card is None:
        raise ValueError("card not found")
    old_photo = str(card.get("photo") or "")
    if not old_photo:
        return cards, ""
    card["photo"] = ""
    if card.get("for_sale"):
        card["for_sale"] = False
        _end_photo_permission(card)
        other = _other_side(cards, card)
        if other is not None and other.get("for_sale"):
            other["for_sale"] = False
            _end_photo_permission(other)
    _write(user_id, cards)
    return cards, old_photo


def _sell_direct(card: dict) -> None:
    if card.get("sold"):
        raise ValueError("card is already marked sold")
    if not card.get("for_sale"):
        raise ValueError("put the card up for sale before marking it sold")
    price = _clean_price(card.get("price"))
    card["for_sale"] = False
    _end_photo_permission(card)
    card["sold"] = {
        "method": "direct",
        "amount": ("%.2f" % price) if price is not None else "",
        "paid_at": time.strftime(STAMP_FORMAT_UTC, time.gmtime()),
    }


def mark_sold_direct(user_id: str, item_id: str) -> list:
    """Mark one own card sold after a direct PayPal payment and take it off sale."""
    cards = read(user_id)
    card = _find_card(cards, item_id)
    if card is None:
        raise ValueError("card not found")
    if card.get("sold") or not card.get("for_sale"):
        _sell_direct(card)
    other = _other_side(cards, card)
    if other is None:
        raise ValueError(BOTH_SIDES_ERROR)
    _sell_direct(card)
    if other.get("for_sale"):
        other["for_sale"] = False
        _end_photo_permission(other)
    other["sold"] = dict(card["sold"])
    _write(user_id, cards)
    return cards


def _strict_price(price) -> float | None:
    if price is None or str(price).strip() == "":
        return None
    try:
        clean = round(float(price), 2)
    except (TypeError, ValueError):
        raise ValueError("price must be a number") from None
    if clean < PRICE_MIN or clean > PRICE_MAX:
        raise ValueError("price must be between $0.01 and $1,000,000")
    return clean


def _slab_fields(slab_company, cert_number) -> tuple[str, str]:
    company = _clean_slab_company(slab_company)
    raw_company = _clean(slab_company, 10).upper()
    if raw_company and not company:
        raise ValueError("slab grader must be PSA, BGS or CGC")
    cert = _clean_cert(cert_number)
    if bool(company) != bool(cert):
        raise ValueError("give both a slab grader and a cert number, or leave both empty")
    return company, cert


def set_details(user_id: str, item_id: str, *, price=None, slab_company="", cert_number="") -> list:
    """Set the sale price, slab grader and cert number of one own card."""
    clean_price = _strict_price(price)
    company, cert = _slab_fields(slab_company, cert_number)
    cards = read(user_id)
    card = _find_card(cards, item_id)
    if card is None:
        raise ValueError("card not found")
    targets = [card]
    other = _other_side(cards, card)
    if other is not None:
        targets.append(other)
    for target in targets:
        target["price"] = clean_price
        target["slab_company"] = company
        target["cert_number"] = cert
    _write(user_id, cards)
    return cards


def mark_sold_by_key(owner_key: str, item_id: str, sale: dict) -> dict | None:
    """Mark a card sold and take it and its saved other side off sale."""
    cards = read_by_key(owner_key)
    card = _find_card(cards, item_id)
    if card is None:
        return None
    card["for_sale"] = False
    _end_photo_permission(card)
    card["sold"] = dict(sale)
    other = _other_side(cards, card)
    if other is not None:
        if other.get("for_sale"):
            other["for_sale"] = False
            _end_photo_permission(other)
        other["sold"] = dict(sale)
    _write_by_key(owner_key, cards)
    return card


def _merge_incoming(existing: list, incoming: list) -> int:
    known = {str(card.get("id") or "") for card in existing}
    added = 0
    for card in incoming or []:
        if not isinstance(card, dict):
            continue
        cid = str(card.get("id") or "")
        if not cid or cid in known:
            continue
        existing.append(card)
        known.add(cid)
        added += 1
    return added


def merge_cards(user_id: str, incoming: list) -> int:
    """Add cards from an archive that this list does not have yet, by card id."""
    existing = read(user_id)
    added = _merge_incoming(existing, incoming)
    if added:
        existing.sort(key=lambda card: str(card.get("added") or ""), reverse=True)
        _write(user_id, existing[:LIMIT])
    return added


def remove(user_id: str, item_id: str) -> list:
    """Take one card, with its saved other side, off the list."""
    current = read(user_id)
    card = _find_card(current, item_id)
    if card is None:
        return current
    other = _other_side(current, card)
    drop = {str(card.get("id") or "")}
    if other is not None:
        drop.add(str(other.get("id") or ""))
    cards = [old for old in current if str(old.get("id") or "") not in drop]
    _write(user_id, cards)
    return cards
