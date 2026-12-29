"""Per-user saved card lists, one JSON file per user."""

from __future__ import annotations

import hashlib
import json
import math
import os
import threading
import time
from contextlib import contextmanager
from pathlib import Path

try:
    import fcntl
except ImportError:  # Windows has no fcntl; one process is enough for tests.
    fcntl = None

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
PRICE_MAX = 20_000_000
RECT_W = 1080.0
RECT_H = 1512.0
BREAKDOWN_MAX_ITEMS = 8
SUMMARY_MAX_LINES = 40
SUMMARY_LINE_MAX = 160
NOTES_MAX_LINES = 40
NOTES_LINE_MAX = 500
FLAWS_MAX = 48
SUBGRADES_MAX = 6
STAMP_FORMAT = "%Y-%m-%dT%H:%M:%S"
STAMP_FORMAT_UTC = "%Y-%m-%dT%H:%M:%SZ"
BOTH_SIDES_ERROR = "both the front and the back are needed before a card can be put up for sale"

_BREAKDOWN_CENTERING_NUM = (
    "left_pct", "right_pct", "top_pct", "bottom_pct",
    "deviation_x", "deviation_y", "deviation", "grade",
    "left_px", "right_px", "top_px", "bottom_px",
    "tilt_px", "tilt_pct",
)
_BREAKDOWN_CENTERING_TEXT = ("frame_source", "tolerance", "tilt_side", "tilt_wide_end", "tilt_narrow_end")
_BREAKDOWN_ITEM_NUM = ("grade", "damage_pct", "severity")
_BREAKDOWN_SURFACE_NUM = ("grade", "severity", "count", "specks", "area_pct")
_FLAW_NUM = ("grade", "damage_pct", "severity", "length", "thickness", "area")
_CARRIED_FIELDS = (
    "price", "slab_company", "cert_number", "flaws", "guide", "sold",
    "photo_permission", "photo_quad", "notes",
)
CARD_INFO_FIELDS = ("name", "year", "maker", "set", "number")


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


def _read_data(target: Path) -> dict:
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"cards": []}
    return data if isinstance(data, dict) else {"cards": []}


def _read_cards(target: Path) -> list:
    data = _read_data(target)
    cards = data.get("cards")
    out = []
    for card in (cards if isinstance(cards, list) else []):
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


_LOCKS = {}
_LOCKS_GUARD = threading.Lock()
_HELD_LOCKS = threading.local()


@contextmanager
def _user_lock(user_key: str):
    """Serialize card writes for one user across threads and web workers."""
    user_key = str(user_key or "")
    if not _valid_key(user_key):
        yield
        return
    with _LOCKS_GUARD:
        lock = _LOCKS.setdefault(user_key, threading.RLock())
    with lock:
        held = getattr(_HELD_LOCKS, "keys", None)
        if held is None:
            held = {}
            _HELD_LOCKS.keys = held
        if held.get(user_key):
            held[user_key] += 1
            try:
                yield
            finally:
                held[user_key] -= 1
            return
        if fcntl is None:
            held[user_key] = 1
            try:
                yield
            finally:
                held.pop(user_key, None)
            return
        handle = None
        try:
            lock_dir = root() / "locks"
            lock_dir.mkdir(parents=True, exist_ok=True)
            handle = open(lock_dir / (user_key + ".lock"), "a+", encoding="ascii")
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        except OSError:
            if handle is not None:
                handle.close()
            held[user_key] = 1
            try:
                yield
            finally:
                held.pop(user_key, None)
            return
        held[user_key] = 1
        try:
            yield
        finally:
            held.pop(user_key, None)
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            finally:
                handle.close()


def _write_by_key(user_key: str, cards: list, ledger: dict | None = None) -> None:
    target = folder() / (user_key + ".json")
    data = _read_data(target)
    sold = _ledger_from(data) if ledger is None else dict(ledger)
    sold = _with_card_sales(sold, cards)
    data["cards"] = cards
    if sold:
        data["sold_cards"] = sold
    else:
        data.pop("sold_cards", None)
    _write_json(target, data)


def _write(user_id: str, cards: list, ledger: dict | None = None) -> None:
    _write_by_key(key(user_id), cards, ledger)


def _group_name(value) -> str:
    """The page's tag for a card saved before it has a name, set or number."""
    text = "".join(ch for ch in str(value or "") if ch.isalnum() or ch in "-_")
    return text[:32]


def _details_seed(card: dict) -> str:
    """The printed card details: game, set and number, or its group when blank."""
    identity = "|".join(str(card.get(field) or "") for field in ("game", "set", "number"))
    if any(str(card.get(field) or "") for field in ("game", "set", "number")):
        return identity
    group = str(card.get("group") or "")
    return ("group:" + group) if group else identity


def _card_seed(card: dict) -> str:
    """One saved card side: its details plus its copy tag for duplicates."""
    seed = _details_seed(card)
    copy = str(card.get("copy") or "")
    return (seed + "|copy:" + copy) if copy else seed


def card_id(card: dict) -> str:
    """A card's own id: the same card side saved again keeps its place."""
    seed = _card_seed(card) + "|" + str(card.get("side") or "")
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


def _clean_notes(raw) -> list:
    """The grader notes kept with a saved card for the details page."""
    if not isinstance(raw, list):
        return []
    out = []
    for line in raw[:NOTES_MAX_LINES]:
        text = _clean(line, NOTES_LINE_MAX)
        if text and text not in out:
            out.append(text)
    return out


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


def _clean_photo_quad(raw):
    """Four outline points in photo pixels, for a cropped view of the card photo."""
    if not isinstance(raw, (list, tuple)) or len(raw) != 4:
        return None
    points = []
    for point in raw:
        if not isinstance(point, (list, tuple)) or len(point) != 2:
            return None
        x = _guide_num(point[0], -100000.0, 100000.0)
        y = _guide_num(point[1], -100000.0, 100000.0)
        if x is None or y is None:
            return None
        points.append([x, y])
    area = abs(sum(points[i][0] * points[(i + 1) % 4][1]
                   - points[(i + 1) % 4][0] * points[i][1] for i in range(4))) * 0.5
    return points if area >= 1.0 else None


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
        "group": _group_name(payload.get("group")),
        "copy": _group_name(payload.get("copy")),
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
        "notes": _clean_notes(payload.get("notes")),
        "guide": _clean_guide(payload.get("guide")),
        "photo_quad": _clean_photo_quad(payload.get("photo_quad")),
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


def graded(card: dict) -> bool:
    """True when this card side has a saved grade."""
    return isinstance(card, dict) and _card_grade(card) is not None


def graded_cards(cards: list) -> list:
    """Only the card records that were graded."""
    return [card for card in cards or []
            if isinstance(card, dict) and graded(card)]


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
    if isinstance(old.get("sold"), dict) and not isinstance(card.get("sold"), dict):
        card["sold"] = dict(old["sold"])
    if old.get("for_sale"):
        card["for_sale"] = True
    if not card.get("photo") and old.get("photo"):
        card["photo"] = old["photo"]
    if not card.get("breakdown") and old.get("breakdown"):
        card["breakdown"] = old["breakdown"]
    for field in _CARRIED_FIELDS:
        if old.get(field) not in (None, "", []) and card.get(field) in (None, "", []):
            card[field] = old[field]


def _new_copy_tag(taken: set) -> str:
    """A fresh short tag for one more copy of the same card."""
    for _ in range(20):
        tag = hashlib.sha1(os.urandom(16)).hexdigest()[:CARD_ID_LEN]
        if tag not in taken:
            return tag
    return "copy%d" % len(taken)


def _target_copy(existing: list, card: dict) -> str:
    """The copy tag for one saved card side.

    A different picture on the same side makes another copy of the card, so
    each copy keeps its own price and sale. The same picture on the same side
    keeps the saved side, and a side with no partner yet takes the next free
    copy.
    """
    details = _details_seed(card)
    same = [row for row in existing
            if isinstance(row, dict)
            and str(row.get("side") or "front") in ("front", "back")
            and _details_seed(row) == details]
    if not same:
        return ""
    side = str(card.get("side") or "front")
    other_side = "back" if side == "front" else "front"
    photo = str(card.get("photo") or "")
    group = str(card.get("group") or "")
    copies = {str(row.get("copy") or "") for row in same}
    if not photo and not group:
        return ""

    def has_copy(copy_tag: str, want_side: str) -> bool:
        return any(str(row.get("copy") or "") == copy_tag
                   and row.get("side") == want_side for row in same)

    def photo_taken(copy_tag: str) -> bool:
        """True when this copy already has a different picture on this side."""
        if not photo:
            return False
        return any(str(row.get("copy") or "") == copy_tag
                   and row.get("side") == side
                   and row.get("photo") and row.get("photo") != photo
                   for row in same)

    # The same side picture means the same saved side.
    if photo:
        match = next((row for row in same
                      if row.get("side") == side and row.get("photo") == photo), None)
        if match is not None:
            return str(match.get("copy") or "")
    # A saved card loaded back into the grader keeps its session group,
    # unless this copy already has a different picture on this side.
    if group:
        matches = {str(row.get("copy") or "") for row in same
                   if row.get("group") == group}
        if len(matches) == 1:
            copy_tag = next(iter(matches))
            if not photo_taken(copy_tag):
                return copy_tag
    # Calls without a grader session (old links, scripts) keep the first copy.
    if not group:
        return "" if "" in copies else _new_copy_tag(copies)
    # A side with no partner yet takes the next free copy.
    for copy_tag in dict.fromkeys(str(row.get("copy") or "") for row in same):
        if has_copy(copy_tag, other_side) and not has_copy(copy_tag, side):
            return copy_tag
    if group not in copies:
        return group
    return _new_copy_tag(copies)


def add(user_id: str, payload: dict, side: str = "") -> list:
    """Save one card side and give back the whole list."""
    card = card_of(payload, side)
    if not graded(card):
        raise ValueError("grade the card before saving it to your list")
    with _user_lock(key(user_id)):
        existing = read(user_id)
        ledger = sold_ledger(user_id)
        card["copy"] = _target_copy(existing, card)
        card["id"] = card_id(card)
        # One picture can belong to one saved copy only.
        if card.get("photo"):
            for row in existing:
                if (row.get("id") != card["id"]
                        and base_id(row) != base_id(card)
                        and _details_seed(row) == _details_seed(card)
                        and row.get("photo") == card["photo"]):
                    raise ValueError("this picture is already used by another card in your list")
        old = next((item for item in existing if item.get("id") == card["id"]), None)
        if old:
            _carry_old_fields(card, old)
        recorded = _ledger_hit(ledger, card)
        if recorded and not isinstance(card.get("sold"), dict):
            card["sold"] = dict(recorded)
        requested_sale = bool(payload.get("for_sale"))
        other = _other_side(existing, card)
        if requested_sale and other is None:
            raise ValueError(BOTH_SIDES_ERROR)
        if requested_sale and other is not None:
            if is_sold(card, ledger) or is_sold(other, ledger):
                raise ValueError("a sold card cannot be put up for sale")
            if _sale_conflict(existing, ledger, card):
                raise ValueError("this card is already for sale and cannot be listed twice")
            _put_for_sale(card)
            _put_for_sale(other)
        elif card["for_sale"] and other is None:
            card["for_sale"] = False
        cards = [item for item in existing if item.get("id") != card["id"]]
        cards.insert(0, card)
        cards = cards[:LIMIT]
        _write(user_id, cards, ledger)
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


def _photo_key(card: dict) -> str:
    """Content hash part of a card's saved photo name, when it has one."""
    name = _photo_name(card.get("photo"))
    if not name or "." not in name:
        return ""
    stem = name.rsplit(".", 1)[0]
    if "_" not in stem:
        return ""
    tail = stem.rsplit("_", 1)[1].lower()
    if len(tail) != CARD_ID_LEN or any(ch not in HEX_CHARS for ch in tail):
        return ""
    return "photo:" + tail


def _identity_keys(card: dict) -> tuple[str, ...]:
    """Keys of one physical copy for sale and sold checks.

    A different picture makes a different copy of the same printed card, so
    each copy sells with its own price. A shared picture or a shared slab cert
    still stops a second sale of the same copy or the same slab.
    """
    photo = _photo_key(card)
    primary = "card:" + base_id(card)
    if photo:
        primary += "|" + photo
    keys = [primary]
    company = _clean_slab_company(card.get("slab_company"))
    cert = _clean_cert(card.get("cert_number"))
    if company and cert:
        keys.append("slab:%s:%s" % (company, cert))
    if photo:
        keys.append(photo)
    return tuple(dict.fromkeys(keys))


def sale_keys(card: dict) -> tuple[str, ...]:
    """Stable keys for a physical card, used by the sold ledger."""
    return _identity_keys(card)


def _ledger_from(data: dict) -> dict:
    raw = data.get("sold_cards") if isinstance(data, dict) else None
    if not isinstance(raw, dict):
        return {}
    return {str(name): dict(sale) for name, sale in raw.items()
            if name and isinstance(sale, dict)}


def _with_card_sales(ledger: dict, cards: list) -> dict:
    out = dict(ledger)
    for card in cards or []:
        sale = card.get("sold") if isinstance(card, dict) else None
        if isinstance(sale, dict):
            for name in _identity_keys(card):
                out.setdefault(name, dict(sale))
    return out


def _record_sale(ledger: dict, cards: list, sale: dict) -> dict:
    out = dict(ledger)
    for card in cards or []:
        if isinstance(card, dict):
            for name in _identity_keys(card):
                out[name] = dict(sale)
    return out


def _ledger_hit(ledger: dict, card: dict):
    if not isinstance(card, dict):
        return None
    for name in _identity_keys(card):
        sale = ledger.get(name)
        if isinstance(sale, dict):
            return sale
    # Older sold records used the card key without the picture.
    if _photo_key(card):
        sale = ledger.get("card:" + base_id(card))
        if isinstance(sale, dict):
            return sale
    return None


def sold_ledger(user_id: str) -> dict:
    """Every recorded sale of this user, kept even after a card is removed."""
    return _ledger_from(_read_data(path(user_id)))


def sold_ledger_by_key(user_key: str) -> dict:
    """Every recorded sale of one user, found by the account hash."""
    user_key = str(user_key or "")
    if not _valid_key(user_key):
        return {}
    return _ledger_from(_read_data(folder() / (user_key + ".json")))


def is_sold(card: dict, ledger: dict | None = None) -> bool:
    """True when the card or the same physical card was already sold."""
    if not isinstance(card, dict):
        return False
    if card.get("sold"):
        return True
    return bool(ledger and _ledger_hit(ledger, card))


def _sale_conflict(cards: list, ledger: dict, card: dict) -> bool:
    """True when another active listing is the same physical card."""
    mine = set(_identity_keys(card))
    other = _other_side(cards, card)
    if other is not None:
        mine.update(_identity_keys(other))
    for listed in merged_cards(cards):
        if base_id(listed) == base_id(card):
            continue
        sides = [side for side in (listed.get("sides") or {}).values()
                 if isinstance(side, dict)] or [listed]
        if listed.get("sold") or any(is_sold(side, ledger) for side in sides):
            continue
        if not all(side.get("for_sale") for side in sides):
            continue
        keys = set()
        for side in sides:
            keys.update(_identity_keys(side))
        if mine & keys:
            return True
    return False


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
        flags = [item.get("featured") for item in sides.values()
                 if isinstance(item.get("featured"), dict)]
        featured = next((flag for flag in flags if flag.get("active")), None)
        merged["featured_active"] = bool(featured) and sold is None
        if featured is not None:
            merged["featured"] = featured
        active = bool(merged["complete"] and sold is None
                      and all(item.get("for_sale") for item in sides.values()))
        merged["for_sale"] = active
        out.append(merged)
    return out


def active_for_sale(cards: list, ledger: dict | None = None) -> list:
    """One merged card per physical card that has both sides on sale."""
    ledger = ledger if isinstance(ledger, dict) else {}
    out = []
    seen = set()
    for card in merged_cards(cards):
        if not card.get("for_sale") or card.get("sold"):
            continue
        sides = [side for side in (card.get("sides") or {}).values()
                 if isinstance(side, dict)] or [card]
        if not all(graded(side) for side in sides):
            continue
        keys = set()
        sold = False
        for side in sides:
            if is_sold(side, ledger):
                sold = True
                break
            keys.update(_identity_keys(side))
        if sold or keys & seen:
            continue
        seen.update(keys)
        out.append(card)
    return out


def paired_other_for_sale(cards: list, card: dict, ledger: dict | None = None) -> dict | None:
    """The saved other side of a card when it is also on sale and not sold."""
    other = _other_side(cards, card)
    if not other or not other.get("for_sale") or other.get("sold"):
        return None
    if ledger is not None and (is_sold(card, ledger) or is_sold(other, ledger)):
        return None
    return other


def _put_for_sale(card: dict) -> None:
    card["for_sale"] = True
    card["photo_permission"] = {
        "version": PHOTO_PERMISSION_VERSION,
        "accepted_at": time.strftime(STAMP_FORMAT_UTC, time.gmtime()),
        "active": True,
    }


def set_for_sale(user_id: str, item_id: str, for_sale: bool) -> list:
    """Put a card up for sale, with its saved other side, or take it off sale."""
    with _user_lock(key(user_id)):
        cards = read(user_id)
        ledger = sold_ledger(user_id)
        card = _find_card(cards, item_id)
        if card is None:
            raise ValueError("card not found")
        other = _other_side(cards, card)
        if for_sale:
            if other is None:
                raise ValueError(BOTH_SIDES_ERROR)
            if not graded(card) or not graded(other):
                raise ValueError("grade the card before putting it up for sale")
            if is_sold(card, ledger) or is_sold(other, ledger):
                raise ValueError("a sold card cannot be put up for sale")
            if _sale_conflict(cards, ledger, card):
                raise ValueError("this card is already for sale and cannot be listed twice")
            _put_for_sale(card)
            _put_for_sale(other)
        else:
            card["for_sale"] = False
            _end_photo_permission(card)
            if other is not None and other.get("for_sale"):
                other["for_sale"] = False
                _end_photo_permission(other)
        _write(user_id, cards, ledger)
        return cards


def set_featured(user_id: str, item_id: str, featured: dict) -> list:
    """Mark one for-sale card (and its saved other side) as featured until sold."""
    with _user_lock(key(user_id)):
        cards = read(user_id)
        ledger = sold_ledger(user_id)
        card = _find_card(cards, item_id)
        if card is None:
            raise ValueError("card not found")
        if not card.get("for_sale") or is_sold(card, ledger):
            raise ValueError("put the card up for sale before featuring it")
        other = _other_side(cards, card)
        if other is not None and (not other.get("for_sale") or is_sold(other, ledger)):
            raise ValueError("put the card up for sale before featuring it")
        record = dict(featured if isinstance(featured, dict) else {})
        record["active"] = True
        card["featured"] = record
        if other is not None:
            other["featured"] = dict(record)
        _write(user_id, cards, ledger)
        return cards


def delete_photo(user_id: str, item_id: str) -> tuple[list, str]:
    """Clear one card's saved photo and take it off sale. Returns (cards, old name)."""
    with _user_lock(key(user_id)):
        cards = read(user_id)
        ledger = sold_ledger(user_id)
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
        _write(user_id, cards, ledger)
        return cards, old_photo


def _sell_direct(card: dict) -> None:
    if card.get("sold"):
        raise ValueError("card is already marked sold")
    if not graded(card):
        raise ValueError("grade the card before marking it sold")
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
    with _user_lock(key(user_id)):
        cards = read(user_id)
        ledger = sold_ledger(user_id)
        card = _find_card(cards, item_id)
        if card is None:
            raise ValueError("card not found")
        if card.get("sold") or not card.get("for_sale"):
            _sell_direct(card)
        other = _other_side(cards, card)
        if other is None:
            raise ValueError(BOTH_SIDES_ERROR)
        if _ledger_hit(ledger, card) or _ledger_hit(ledger, other):
            raise ValueError("card is already marked sold")
        _sell_direct(card)
        if other.get("for_sale"):
            other["for_sale"] = False
            _end_photo_permission(other)
        other["sold"] = dict(card["sold"])
        ledger = _record_sale(ledger, [card, other], card["sold"])
        _write(user_id, cards, ledger)
        return cards


def _strict_price(price) -> float | None:
    if price is None or str(price).strip() == "":
        return None
    try:
        clean = round(float(price), 2)
    except (TypeError, ValueError):
        raise ValueError("price must be a number") from None
    if clean < PRICE_MIN or clean > PRICE_MAX:
        raise ValueError("price must be between $0.01 and $20,000,000")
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


def clean_card_info(info) -> dict:
    """The card identity fields the page sent, cleaned, only the ones present."""
    if not isinstance(info, dict):
        return {}
    return {field: _clean(info.get(field))
            for field in CARD_INFO_FIELDS if field in info}


def set_details(user_id: str, item_id: str, *, price=None, slab_company="",
                cert_number="", info=None) -> list:
    """Set the card info, sale price, slab grader and cert number of one own card.

    Card info changes the card's saved id (its identity is game, set, number
    and side), so both saved sides get the new fields and the new id together.
    """
    clean_price = _strict_price(price)
    company, cert = _slab_fields(slab_company, cert_number)
    changes = clean_card_info(info)
    with _user_lock(key(user_id)):
        cards = read(user_id)
        ledger = sold_ledger(user_id)
        card = _find_card(cards, item_id)
        if card is None:
            raise ValueError("card not found")
        targets = [card]
        other = _other_side(cards, card)
        if other is not None:
            targets.append(other)
        if changes:
            for target in targets:
                target.update(changes)
            for target in targets:
                target["id"] = card_id(target)
            if not any(target.get("number") or target.get("name") for target in targets):
                raise ValueError("a card needs a name or a number before it can be saved")
            target_ids = {id(row) for row in targets}
            conflicts = [(target, row) for target in targets for row in cards
                         if id(row) not in target_ids
                         and str(row.get("id") or "") == str(target.get("id") or "")]
            if conflicts:
                # A different picture makes this card another copy of the
                # other card, so it gets its own copy tag, price and sale.
                different_picture = all(
                    target.get("photo") and row.get("photo")
                    and target.get("photo") != row.get("photo")
                    for target, row in conflicts)
                if not different_picture:
                    raise ValueError("another card in your list already has these details")
                details = _details_seed(targets[0])
                taken = {str(row.get("copy") or "") for row in cards
                         if id(row) not in target_ids and _details_seed(row) == details}
                copy_tag = _new_copy_tag(taken)
                for target in targets:
                    target["copy"] = copy_tag
                    target["id"] = card_id(target)
        for target in targets:
            target["price"] = clean_price
            target["slab_company"] = company
            target["cert_number"] = cert
        if any(target.get("for_sale") for target in targets):
            if _sale_conflict(cards, ledger, card):
                raise ValueError("another card with these details is already for sale")
        _write(user_id, cards, ledger)
        return cards


def mark_sold_by_key(owner_key: str, item_id: str, sale: dict) -> dict | None:
    """Mark a card sold once and take it and its saved other side off sale."""
    owner_key = str(owner_key or "")
    if not _valid_key(owner_key):
        return None
    with _user_lock(owner_key):
        cards = read_by_key(owner_key)
        card = _find_card(cards, item_id)
        if card is None or card.get("sold") or not card.get("for_sale"):
            return None
        ledger = sold_ledger_by_key(owner_key)
        if _ledger_hit(ledger, card):
            return None
        other = _other_side(cards, card)
        if other is None or other.get("sold") or not other.get("for_sale"):
            return None
        if not graded(other):
            return None
        if _ledger_hit(ledger, other):
            return None
        card["for_sale"] = False
        _end_photo_permission(card)
        card["sold"] = dict(sale)
        other["for_sale"] = False
        _end_photo_permission(other)
        other["sold"] = dict(sale)
        ledger = _record_sale(ledger, [card, other], sale)
        _write_by_key(owner_key, cards, ledger)
        return card


def _merge_incoming(existing: list, incoming: list) -> int:
    known = {str(card.get("id") or "") for card in existing}
    added = 0
    for card in incoming or []:
        if not graded(card):
            continue
        cid = str(card.get("id") or "")
        if not cid or cid in known:
            continue
        existing.append(card)
        known.add(cid)
        added += 1
    return added


def merge_cards(user_id: str, incoming: list, ledger: dict | None = None) -> int:
    """Add cards from an archive that this list does not have yet, by card id."""
    with _user_lock(key(user_id)):
        existing = read(user_id)
        current = sold_ledger(user_id)
        if isinstance(ledger, dict):
            for name, sale in _ledger_from({"sold_cards": ledger}).items():
                current.setdefault(name, sale)
        incoming = list(incoming or [])
        for index, card in enumerate(incoming):
            if not isinstance(card, dict):
                continue
            hit = _ledger_hit(current, card)
            if hit and not isinstance(card.get("sold"), dict):
                copied = dict(card)
                copied["sold"] = dict(hit)
                incoming[index] = copied
        added = _merge_incoming(existing, incoming)
        final_ledger = _with_card_sales(current, existing)
        if added:
            existing.sort(key=lambda card: str(card.get("added") or ""), reverse=True)
        if added or final_ledger != _ledger_from(_read_data(path(user_id))):
            _write(user_id, existing[:LIMIT] if added else existing, final_ledger)
        return added


def remove(user_id: str, item_id: str) -> list:
    """Take one card, with its saved other side, off the list."""
    with _user_lock(key(user_id)):
        current = read(user_id)
        card = _find_card(current, item_id)
        if card is None:
            return current
        ledger = _with_card_sales(sold_ledger(user_id), current)
        other = _other_side(current, card)
        drop = {str(card.get("id") or "")}
        if other is not None:
            drop.add(str(other.get("id") or ""))
        cards = [old for old in current if str(old.get("id") or "") not in drop]
        _write(user_id, cards, ledger)
        return cards
