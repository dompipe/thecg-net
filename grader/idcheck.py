"""Private address check with a driver license front and back.

A signed-in member sends the front and back pictures of their driver license
or state ID and types the address on it. The pictures are resized and stored
under data/id_checks, never on a public page. The owner account reviews the
pictures and marks the address check verified or rejected. The pictures are
kept while the check waits for review and after a rejection, so the owner can
look again; when the owner approves (verifies) the check, the pictures are
deleted.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from PIL import Image, ImageOps

from . import accounts, profiles

_LOCK = threading.Lock()
MAX_IMAGE_BYTES = 12 * 1024 * 1024
MAX_SIDE_PX = 1600
STAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
STATUSES = ("pending", "verified", "rejected")
STATES = frozenset(
    "AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS "
    "MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV "
    "WI WY DC".split()
)
ZIP_RE = re.compile(r"^\d{5}(-\d{4})?$")
FIELDS = ("first_name", "last_name", "address", "city", "state", "zip", "license_state")
TEXT_MAX = 120
NOTE_MAX = 200


PAUSE_FILE = "idcheck_paused"
PAUSED_MESSAGE = ("License verification is paused for now. "
                  "Please come back later to send your license check.")


def folder() -> Path:
    path = accounts.root() / "id_checks"
    path.mkdir(parents=True, exist_ok=True)
    return path


def pause_path() -> Path:
    """The flag file that pauses license verification while it exists."""
    return accounts.root() / PAUSE_FILE


def paused() -> bool:
    """True when the owner paused license verification."""
    return pause_path().exists()


def _valid_key(value) -> bool:
    return profiles.valid_key(str(value or ""))


def _record_path(key: str) -> Path:
    return folder() / (key + ".json")


def _images_folder(key: str) -> Path:
    path = folder() / key
    path.mkdir(parents=True, exist_ok=True)
    return path


def image_path(key: str, side: str) -> Path:
    return _images_folder(key) / (side + ".webp")


def _clean(value, limit: int = TEXT_MAX) -> str:
    return " ".join(str(value or "").split())[:limit]


def _raw(key: str) -> dict:
    if not _valid_key(key):
        return {}
    try:
        data = json.loads(_record_path(key).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _empty_postal() -> dict:
    return {"checked": False, "matched": False, "source": "", "standardized": "",
            "note": "", "at": ""}


def _postal_view(raw) -> dict:
    out = _empty_postal()
    if not isinstance(raw, dict):
        return out
    out["checked"] = bool(raw.get("checked"))
    out["matched"] = bool(raw.get("matched"))
    out["source"] = _clean(raw.get("source"), 40)
    out["standardized"] = _clean(raw.get("standardized"), 200)
    out["note"] = _clean(raw.get("note"), 200)
    out["at"] = _clean(raw.get("at"), 40)
    return out


def _empty_name_check() -> dict:
    return {"checked": False, "matched": False, "kind": "", "owner": "",
            "note": "", "at": "", "confirmed": False, "confirmed_at": ""}


def _name_check_view(raw) -> dict:
    out = _empty_name_check()
    if not isinstance(raw, dict):
        return out
    out["checked"] = bool(raw.get("checked"))
    out["matched"] = bool(raw.get("matched"))
    kind = _clean(raw.get("kind"), 20)
    out["kind"] = kind if kind in ("resident", "business") else ""
    out["owner"] = _clean(raw.get("owner"), 160)
    out["note"] = _clean(raw.get("note"), 200)
    out["at"] = _clean(raw.get("at"), 40)
    out["confirmed"] = bool(raw.get("confirmed"))
    out["confirmed_at"] = _clean(raw.get("confirmed_at"), 40)
    return out


def name_ok(check) -> bool:
    """True when the name fits the address record or the owner confirmed it by review."""
    if not isinstance(check, dict):
        return False
    name_check = check.get("name_check")
    if not isinstance(name_check, dict):
        return False
    return bool(name_check.get("matched") or name_check.get("confirmed"))


def good_standing(check) -> bool:
    """True when a verified check has a fitting or owner-confirmed name."""
    if not isinstance(check, dict) or check.get("status") != "verified":
        return False
    return name_ok(check)


_SELLER_TRUST = (
    {"level": 0, "color": "red", "percent": 0, "label": "Not verified",
     "note": "No verified license check yet."},
    {"level": 1, "color": "orange", "percent": 33, "label": "Check sent",
     "note": "License check sent. Waiting for owner review."},
    {"level": 2, "color": "amber", "percent": 66, "label": "ID verified",
     "note": "The license address check is verified. The name at the address is not confirmed yet."},
    {"level": 3, "color": "green", "percent": 100, "label": "Fully verified",
     "note": "Good standing: the license address check is verified and the name fits the address record."},
)


def seller_trust(check) -> dict:
    """How verified a seller is, on a red (0) to green (100) scale for buyers."""
    status = str(check.get("status") or "") if isinstance(check, dict) else ""
    if status == "verified":
        level = 3 if name_ok(check) else 2
    elif status == "pending":
        level = 1
    else:
        level = 0
    return dict(_SELLER_TRUST[level])


LOCKED_MESSAGE = ("Your saved check is verified and cannot be changed. "
                  "Ask the owner for a change first.")
CHANGE_MAX = 400
CHANGE_STATES = ("", "pending", "allowed", "denied")


def _empty_change() -> dict:
    return {"state": "", "note": "", "at": "", "decided_at": "", "reply": "",
            "emailed": False}


def _change_view(raw) -> dict:
    out = _empty_change()
    if not isinstance(raw, dict):
        return out
    state = str(raw.get("state") or "")
    out["state"] = state if state in CHANGE_STATES else ""
    out["note"] = _clean(raw.get("note"), CHANGE_MAX)
    out["at"] = _clean(raw.get("at"), 40)
    out["decided_at"] = _clean(raw.get("decided_at"), 40)
    out["reply"] = _clean(raw.get("reply"), NOTE_MAX)
    out["emailed"] = bool(raw.get("emailed"))
    return out


def can_change(check) -> bool:
    """True when a new camera check may replace the saved name and address.

    A check with no error (verified) is locked. To change it, the member asks
    the owner and the owner must allow the change first.
    """
    if not isinstance(check, dict) or check.get("status") != "verified":
        return True
    change = check.get("change_request")
    return isinstance(change, dict) and change.get("state") == "allowed"


def _empty_view() -> dict:
    out = {field: "" for field in FIELDS}
    out.update({
        "status": "",
        "submitted_at": "",
        "reviewed_at": "",
        "note": "",
        "postal": _empty_postal(),
        "name_check": _empty_name_check(),
        "change_request": _empty_change(),
        "has_front": False,
        "has_back": False,
    })
    return out


def _view(key: str, raw: dict) -> dict:
    out = _empty_view()
    for field in FIELDS:
        out[field] = _clean(raw.get(field))
    status = str(raw.get("status") or "")
    out["status"] = status if status in STATUSES else ""
    out["submitted_at"] = _clean(raw.get("submitted_at"), 40)
    out["reviewed_at"] = _clean(raw.get("reviewed_at"), 40)
    out["note"] = _clean(raw.get("note"), NOTE_MAX)
    out["postal"] = _postal_view(raw.get("postal"))
    out["name_check"] = _name_check_view(raw.get("name_check"))
    out["change_request"] = _change_view(raw.get("change_request"))
    out["has_front"] = image_path(key, "front").is_file()
    out["has_back"] = image_path(key, "back").is_file()
    return out


def get(user_id) -> dict:
    """The saved check of one account, or an empty record."""
    key = profiles.key(str(user_id or ""))
    return _view(key, _raw(key))


def get_by_key(user_key: str) -> dict:
    key = str(user_key or "")
    return _view(key, _raw(key)) if _valid_key(key) else _empty_view()


def clean_fields(data) -> dict:
    """Check the typed license address. Raises ValueError with a short message."""
    data = data if isinstance(data, dict) else {}
    fields = {field: _clean(data.get(field)) for field in FIELDS}
    fields["state"] = fields["state"].upper()
    fields["license_state"] = (fields["license_state"] or fields["state"]).upper()
    problems = []
    if not fields["first_name"]:
        problems.append("first name is needed")
    if not fields["last_name"]:
        problems.append("last name is needed")
    if not fields["address"]:
        problems.append("street address is needed")
    if not fields["city"]:
        problems.append("city is needed")
    if fields["state"] not in STATES:
        problems.append("state must be a two-letter US state code")
    if not ZIP_RE.match(fields["zip"]):
        problems.append("ZIP code must be 5 digits")
    if fields["license_state"] not in STATES:
        problems.append("license state must be a two-letter US state code")
    if problems:
        raise ValueError("; ".join(problems))
    return fields


def _longest_run(flags) -> tuple | None:
    """(start, end) of the longest run of True values, or None."""
    best = None
    start = None
    total = len(flags)
    for index in range(total):
        if flags[index] and start is None:
            start = index
        elif not flags[index] and start is not None:
            if best is None or index - start > best[1] - best[0]:
                best = (start, index)
            start = None
    if start is not None and (best is None or total - start > best[1] - best[0]):
        best = (start, total)
    return best


def _blob_box(mask, seed_y: int, seed_x: int):
    """Bounding box (x0, y0, x1, y1) of the True blob around one seed cell."""
    height, width = mask.shape[0], mask.shape[1]
    if not (0 <= seed_y < height and 0 <= seed_x < width) or not mask[seed_y, seed_x]:
        return None
    seen = set()
    stack = [(seed_y, seed_x)]
    x0 = x1 = seed_x
    y0 = y1 = seed_y
    count = 0
    while stack:
        y, x = stack.pop()
        if (y, x) in seen:
            continue
        seen.add((y, x))
        count += 1
        if x < x0: x0 = x
        if x > x1: x1 = x
        if y < y0: y0 = y
        if y > y1: y1 = y
        for ny, nx in ((y - 1, x), (y + 1, x), (y, x - 1), (y, x + 1)):
            if 0 <= ny < height and 0 <= nx < width and mask[ny, nx] and (ny, nx) not in seen:
                stack.append((ny, nx))
    return (x0, y0, x1 + 1, y1 + 1, count)


def card_crop_box(img) -> tuple | None:
    """Find the license card in one photo: (left, top, right, bottom), or None.

    The card has printed text, so its rows and columns hold many picture edges
    (dark-to-light changes). The outer desk and background hold few. The box is
    accepted only when it looks like a card and covers a fair part of the photo.
    """
    try:
        import numpy as np
    except Exception:
        return None
    width, height = img.size
    if width < 120 or height < 80:
        return None
    sw = 360
    sh = int(round(height * (sw / float(width))))
    if sh < 24 or sh > 1200:
        return None
    small = img.convert("L").resize((sw, sh), Image.BILINEAR)
    a = np.asarray(small, dtype=np.float32)
    gx = np.abs(a[1:-1, 2:] - a[1:-1, :-2])
    gy = np.abs(a[2:, 1:-1] - a[:-2, 1:-1])
    edges = gx + gy
    strong = edges > 22.0
    row_rate = strong.mean(axis=1)
    col_rate = strong.mean(axis=0)
    if float(row_rate.max()) < 0.06 or float(col_rate.max()) < 0.06:
        return None
    window = max(5, int(round(sh * 0.04)) | 1)
    kernel = np.ones(window, dtype=np.float32) / float(window)
    row_smooth = np.convolve(row_rate, kernel, mode="same")
    col_smooth = np.convolve(col_rate, kernel, mode="same")
    rows = _longest_run(row_smooth > max(0.015, 0.4 * float(row_smooth.max())))
    cols = _longest_run(col_smooth > max(0.015, 0.4 * float(col_smooth.max())))
    if not rows or not cols:
        return None
    y0, y1 = rows[0] + 1, rows[1] + 1
    x0, x1 = cols[0] + 1, cols[1] + 1
    if y1 - y0 < 6 or x1 - x0 < 10:
        return None
    # Grow the printed-text box to the card outline: the card is one even-toned
    # area around the text. If that area is not card shaped, keep the text box.
    seed_y, seed_x = (y0 + y1) // 2, (x0 + x1) // 2
    inside = float(a[seed_y, seed_x])
    card_mask = (np.abs(a - inside) < 42.0) & (a > 90.0)
    blob = _blob_box(card_mask, seed_y, seed_x)
    if blob:
        bx0, by0, bx1, by1, count = blob
        blob_w = (bx1 - bx0) / float(sw) * width
        blob_h = (by1 - by0) / float(sh) * height
        blob_aspect = blob_w / blob_h if blob_h else 0.0
        if (count < card_mask.size * 0.92 and blob_w >= width * 0.25
                and blob_h >= height * 0.25 and 1.15 <= blob_aspect <= 2.35):
            x0, x1, y0, y1 = bx0, bx1, by0, by1
    box_w = (x1 - x0) / float(sw) * width
    box_h = (y1 - y0) / float(sh) * height
    if box_w < width * 0.25 or box_h < height * 0.25:
        return None
    aspect = box_w / box_h if box_h else 0.0
    if not (1.15 <= aspect <= 2.35):
        return None
    left = max(0, int(round(x0 / float(sw) * width - box_w * 0.03)))
    top = max(0, int(round(y0 / float(sh) * height - box_h * 0.03)))
    right = min(width, int(round(x1 / float(sw) * width + box_w * 0.03)))
    bottom = min(height, int(round(y1 / float(sh) * height + box_h * 0.03)))
    if right - left < width * 0.25 or bottom - top < height * 0.25:
        return None
    return (left, top, right, bottom)


def prepare_image(raw) -> bytes:
    """Check one license picture, crop it around the card and save a small WebP."""
    if not raw:
        raise ValueError("send both the front and the back of the license")
    if len(raw) > MAX_IMAGE_BYTES:
        raise ValueError("each license picture must be 12 MB or less")
    try:
        with Image.open(io.BytesIO(raw)) as img:
            if str(img.format or "").upper() not in ("JPEG", "PNG", "WEBP"):
                raise ValueError("the license picture must be a JPEG, PNG or WebP image")
            picture = ImageOps.exif_transpose(img).convert("RGB")
    except ValueError:
        raise
    except Exception:
        raise ValueError("the license picture is not a valid image") from None
    picture.thumbnail((MAX_SIDE_PX, MAX_SIDE_PX))
    box = card_crop_box(picture)
    if box:
        picture = picture.crop(box)
    out = io.BytesIO()
    picture.save(out, "WEBP", quality=85, method=4)
    return out.getvalue()


def submit(user_id, data, front_raw, back_raw, postal=None, name_check=None) -> dict:
    """Save one address check from the license pictures and typed address."""
    fields = clean_fields(data)
    front = prepare_image(front_raw)
    back = prepare_image(back_raw)
    key = profiles.key(str(user_id or ""))
    if not _valid_key(key):
        raise ValueError("sign in before sending a license")
    with _LOCK:
        old = _raw(key)
        if old.get("status") == "verified" and not can_change(_view(key, old)):
            raise ValueError(LOCKED_MESSAGE)
        for side, raw in (("front", front), ("back", back)):
            target = image_path(key, side)
            temp = target.with_name(target.name + ".tmp")
            temp.write_bytes(raw)
            os.replace(temp, target)
        record = {
            "status": "pending",
            "submitted_at": time.strftime(STAMP_FORMAT, time.gmtime()),
            "reviewed_at": "",
            "note": "",
            "postal": _postal_view(postal),
            "name_check": _name_check_view(name_check),
            "change_request": _empty_change(),
        }
        record.update(fields)
        target = _record_path(key)
        temp = target.with_name(target.name + ".tmp")
        temp.write_text(json.dumps(record, indent=2), encoding="utf-8")
        os.replace(temp, target)
        return _view(key, record)


def _save_raw(key: str, data: dict) -> None:
    target = _record_path(key)
    temp = target.with_name(target.name + ".tmp")
    temp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(temp, target)


def request_change(user_key: str, note: str) -> dict:
    """Member asks the owner for a change to a verified (no error) check."""
    key = str(user_key or "")
    if not _valid_key(key):
        raise ValueError("sign in before asking for a change")
    text = _clean(note, CHANGE_MAX)
    if len(text) < 3:
        raise ValueError("say what should change")
    with _LOCK:
        data = _raw(key)
        if not data or not data.get("submitted_at"):
            raise ValueError("send a license check first")
        if data.get("status") != "verified":
            raise ValueError("your check is not verified; verify with your license again")
        change = _change_view(data.get("change_request"))
        if change["state"] == "pending":
            raise ValueError("you already asked for a change; wait for the owner review")
        if change["state"] == "allowed":
            raise ValueError("the owner already allowed a change; verify with your license again")
        data["change_request"] = {
            "state": "pending",
            "note": text,
            "at": time.strftime(STAMP_FORMAT, time.gmtime()),
            "decided_at": "",
            "reply": "",
            "emailed": False,
        }
        _save_raw(key, data)
        return _view(key, data)


def mark_change_emailed(user_key: str, sent) -> dict | None:
    """Remember whether the owner mail for the waiting change request went out."""
    key = str(user_key or "")
    if not _valid_key(key):
        return None
    with _LOCK:
        data = _raw(key)
        change = _change_view(data.get("change_request"))
        if change["state"] != "pending":
            return None
        change["emailed"] = bool(sent)
        data["change_request"] = change
        _save_raw(key, data)
        return _view(key, data)


def decide_change(user_key: str, allow, reply: str = "") -> dict | None:
    """Owner decision on one pending change request: allow the change or deny it."""
    key = str(user_key or "")
    if not _valid_key(key):
        return None
    with _LOCK:
        data = _raw(key)
        if not data or not data.get("submitted_at"):
            return None
        change = _change_view(data.get("change_request"))
        if change["state"] != "pending":
            return None
        change["state"] = "allowed" if allow else "denied"
        change["decided_at"] = time.strftime(STAMP_FORMAT, time.gmtime())
        change["reply"] = _clean(reply, NOTE_MAX)
        data["change_request"] = change
        _save_raw(key, data)
        return _view(key, data)


def _delete_images(key: str) -> None:
    """Remove the saved front and back pictures of one check (after approval)."""
    for side in ("front", "back"):
        try:
            image_path(key, side).unlink()
        except OSError:
            pass


def review(user_key: str, decision: str, note: str = "") -> dict | None:
    """Owner decision for one pending check: 'verified' or 'rejected'.

    An approval (verified) deletes both license pictures: they are kept only
    until the owner approves the check. A rejection keeps them.
    """
    key = str(user_key or "")
    if not _valid_key(key):
        return None
    choice = str(decision or "").strip().lower()
    if choice not in ("verified", "rejected"):
        raise ValueError("decision must be verified or rejected")
    with _LOCK:
        data = _raw(key)
        if not data or not data.get("submitted_at"):
            return None
        data["status"] = choice
        data["reviewed_at"] = time.strftime(STAMP_FORMAT, time.gmtime())
        data["note"] = _clean(note, NOTE_MAX)
        target = _record_path(key)
        temp = target.with_name(target.name + ".tmp")
        temp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        os.replace(temp, target)
        if choice == "verified":
            _delete_images(key)
        return _view(key, data)


# ------------------------------------------------------------------ OCR read


class OcrUnavailable(RuntimeError):
    """The text reader (tesseract) is not installed on this server."""


STATE_NAMES = {
    "ALABAMA": "AL", "ALASKA": "AK", "ARIZONA": "AZ", "ARKANSAS": "AR",
    "CALIFORNIA": "CA", "COLORADO": "CO", "CONNECTICUT": "CT",
    "DELAWARE": "DE", "FLORIDA": "FL", "GEORGIA": "GA", "HAWAII": "HI",
    "IDAHO": "ID", "ILLINOIS": "IL", "INDIANA": "IN", "IOWA": "IA",
    "KANSAS": "KS", "KENTUCKY": "KY", "LOUISIANA": "LA", "MAINE": "ME",
    "MARYLAND": "MD", "MASSACHUSETTS": "MA", "MICHIGAN": "MI",
    "MINNESOTA": "MN", "MISSISSIPPI": "MS", "MISSOURI": "MO",
    "MONTANA": "MT", "NEBRASKA": "NE", "NEVADA": "NV",
    "NEW HAMPSHIRE": "NH", "NEW JERSEY": "NJ", "NEW MEXICO": "NM",
    "NEW YORK": "NY", "NORTH CAROLINA": "NC", "NORTH DAKOTA": "ND",
    "OHIO": "OH", "OKLAHOMA": "OK", "OREGON": "OR",
    "PENNSYLVANIA": "PA", "RHODE ISLAND": "RI", "SOUTH CAROLINA": "SC",
    "SOUTH DAKOTA": "SD", "TENNESSEE": "TN", "TEXAS": "TX", "UTAH": "UT",
    "VERMONT": "VT", "VIRGINIA": "VA", "WASHINGTON": "WA",
    "WEST VIRGINIA": "WV", "WISCONSIN": "WI", "WYOMING": "WY",
    "DISTRICT OF COLUMBIA": "DC",
}
STREET_WORDS = frozenset(
    "ST STREET AVE AVENUE RD ROAD DR DRIVE LN LANE BLVD BOULEVARD CT COURT "
    "WAY PL PLACE CIR CIRCLE PKWY PARKWAY HWY HIGHWAY TRL TRAIL TER TERRACE "
    "LOOP SQ SQUARE".split()
)
STREET_SUFFIX = ("ST", "STREET", "AVE", "AVENUE", "RD", "ROAD", "DR", "DRIVE",
                 "LN", "LANE", "BLVD", "BOULEVARD", "CT", "COURT", "WAY", "PL",
                 "PLACE", "CIR", "CIRCLE", "PKWY", "PARKWAY", "HWY", "HIGHWAY",
                 "TRL", "TRAIL", "TER", "TERRACE", "LOOP", "SQ", "SQUARE")
NAME_SKIP = frozenset(
    list(STATE_NAMES) + """
    USA UNITED STATES AMERICA STATE OF DRIVER DRIVERS LICENSE LICENCE
    IDENTIFICATION CARD DEPARTMENT MOTOR VEHICLES DMV
    COMMERCIAL MOTORCYCLE INSTRUCTION PERMIT PROVISIONAL BASIC STANDARD
    ENHANCED DOB EXP EXPIRES EXPIRATION ISSUED ISS CLASS REST RESTRICTIONS
    END ENDORSEMENTS SEX HGT WGT EYES HAIR ORGAN DONOR VETERAN SAMPLE VOID
    DUPLICATE LIMITED TERM INTERIM TEMPORARY REAL FEDERAL LIMITS APPLIES
    NOT A NONE SAFE UNDER DL CDL ID CARD
    DRIVERLICENSE DRIVERSLICENSE IDENTIFICATIONCARD CARDHOLDER
    """.split()
)
CITY_STATE_ZIP_RE = re.compile(
    r"\b([A-Z][A-Z.' -]{1,30}?)\s*,?\s+([A-Z0-9]{2})\.?,?\s+(\d{5})(?:-\d{4})?\b"
)
_STATE_OCR_FIX = str.maketrans({"0": "O", "1": "I", "5": "S", "8": "B", "L": "I"})
NAME_SUFFIX = frozenset(("JR", "SR", "II", "III", "IV", "V"))
ADDRESS_RE = re.compile(
    r"\b(\d{1,6}\s+(?:[NSEW]\.?\s+)?[A-Z0-9][A-Z0-9 .'-]{1,40}?\s+(?:"
    + "|".join(STREET_SUFFIX)
    + r")\.?(?:\s+(?:APT|UNIT|STE|SUITE|#)\s*[A-Z0-9-]+)?)\b"
)
DATE_RE = re.compile(r"\b\d{1,2}[/-]\d{1,2}[/-]\d{2,4}\b")
LABEL_STOP_RE = re.compile(
    r"\s+(?:FN|LN|DOB|EXP|ISS|ADDR|ADDRESS|CLASS|REST|SEX|HGT|WGT|EYES|HAIR)\b"
)
LAST_LABEL_RE = re.compile(r"^(?:LN|LAST(?:\s+NAME)?)\s*[:#]?\s*(.+)$")
FIRST_LABEL_RE = re.compile(r"^(?:FN|FIRST(?:\s+NAME)?|GIVEN(?:\s+NAME)?)\s*[:#]?\s*(.+)$")
COMMA_NAME_RE = re.compile(r"^([A-Z][A-Z' -]{1,30}?)\s*,\s*([A-Z][A-Z' -]{1,30})$")
OCR_FIELDS = ("first_name", "last_name", "address", "city", "state", "zip", "license_state")


def _tesseract_binary() -> str:
    told = (os.environ.get("CARDER_TESSERACT") or "").strip()
    if told and os.path.isfile(told):
        return told
    found = shutil.which("tesseract")
    if found:
        return found
    # The service can run with a PATH that holds only the Python folder
    # (for example PATH=/var/www/thecg.net/.venv/bin). Look in the usual
    # places too, so the text reader is found without a PATH entry.
    for path in ("/usr/bin/tesseract", "/usr/local/bin/tesseract", "/bin/tesseract"):
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return ""


def _ocr_text(jpeg_bytes: bytes) -> str:
    """Read printed text from one license picture with the local tesseract."""
    binary = _tesseract_binary()
    if not binary:
        raise OcrUnavailable("the text reader is not installed")
    try:
        with Image.open(io.BytesIO(jpeg_bytes)) as img:
            grey = ImageOps.autocontrast(img.convert("L"), cutoff=1)
            if max(grey.size) < 1400:
                factor = 1400.0 / max(1, max(grey.size))
                grey = grey.resize((max(1, int(grey.width * factor)),
                                    max(1, int(grey.height * factor))), Image.LANCZOS)
    except Exception:
        raise ValueError("the license picture is not a valid image") from None
    out = io.BytesIO()
    grey.save(out, "PNG")
    best = ""
    with tempfile.TemporaryDirectory() as tmp:
        source = Path(tmp) / "front.png"
        source.write_bytes(out.getvalue())
        for mode in ("6", "11"):
            try:
                done = subprocess.run(
                    [binary, str(source), "stdout", "--psm", mode, "-l", "eng"],
                    capture_output=True, timeout=25)
            except (OSError, subprocess.TimeoutExpired):
                raise OcrUnavailable("the text reader failed") from None
            text = done.stdout.decode("utf-8", "replace") if done.returncode == 0 else ""
            if len(text.strip()) > len(best.strip()):
                best = text
            if len(best.strip()) >= 40:
                break
    return best


def _ocr_lines(text: str) -> list:
    lines = []
    for raw in str(text or "").splitlines():
        line = " ".join(raw.replace("|", " ").split()).strip(" .:;,-_")
        if line:
            lines.append(line.upper())
    return lines


def _state_code(value) -> str:
    """Two-letter state code; fixes common OCR swaps such as Ml (M + l) for MI."""
    code = re.sub(r"[^A-Z]", "", str(value or "").upper())
    if code in STATES:
        return code
    fixed = code.translate(_STATE_OCR_FIX)
    return fixed if fixed in STATES else ""


def _name_words(value) -> list:
    """Upper-case name words on one line without OCR noise (digits, symbols, single letters)."""
    words = []
    for token in str(value or "").upper().split():
        word = re.sub(r"[^A-Z'-]", "", token).strip("'-")
        if len(word) < 2 or word in NAME_SKIP:
            continue
        words.append(word)
    return words


def _clean_name(value: str) -> str:
    value = str(value or "").upper()
    value = LABEL_STOP_RE.split(value)[0]
    value = re.sub(r"[^A-Z' -]", " ", value)
    words = [w for w in value.split() if len(w) > 1 and w not in NAME_SKIP]
    return " ".join(words)[:80]


def _guess_state(lines: list) -> str:
    head = " ".join(lines[:8])
    best = ""
    for name in sorted(STATE_NAMES, key=len, reverse=True):
        if re.search(r"\b" + name.replace(" ", r"\s+") + r"\b", head):
            best = STATE_NAMES[name]
            break
    return best


def _clean_city(value: str) -> str:
    """Drop short noise words OCR puts in front of a city name."""
    words = " ".join(str(value or "").upper().split()).strip(" .,-").split()
    while words and len(words[0].strip(".,-")) <= 2:
        words = words[1:]
    city = " ".join(words).strip(" .,-")
    if len(city) < 2 or not re.match(r"^[A-Z][A-Z .'-]+$", city):
        return ""
    return city[:120]


def _clean_street(value: str) -> str:
    """Drop noise numbers OCR puts in front of a street address."""
    text = " ".join(str(value or "").upper().split()).strip(" .,-")
    tokens = text.split()
    numbers = [pos for pos, tok in enumerate(tokens) if tok.isdigit() and 1 <= len(tok) <= 6]
    if len(numbers) > 1:
        tokens = tokens[numbers[-1]:]
    return " ".join(tokens)[:120]


def parse_license_text(text: str) -> dict:
    """Pull the printed name and address out of license text. Missing keys stay out."""
    lines = _ocr_lines(text)
    if not lines:
        return {}
    found = {}

    city_index = None
    city_at = -1
    for index, line in enumerate(lines):
        for match in CITY_STATE_ZIP_RE.finditer(line):
            state = _state_code(match.group(2))
            if not state:
                continue
            words = match.group(1).strip(" .,-").split()
            last_street = -1
            for pos, word in enumerate(words):
                if word.strip(".") in STREET_WORDS:
                    last_street = pos
            if last_street >= 0:
                words = words[last_street + 1:]
            while words and not re.match(r"^[A-Z]", words[0]):
                words = words[1:]
            city = _clean_city(" ".join(words).strip(" .,-"))
            if not city:
                continue
            found["city"] = city
            found["state"] = state
            found["zip"] = match.group(3)
            city_index = index
            city_at = match.start()
            break
        if city_index is not None:
            break

    address = ""
    candidates = []
    for index, line in enumerate(lines):
        if DATE_RE.search(line):
            continue
        if re.search(r"\b(?:DOB|EXP|ISS|CLASS|REST|DL|ID)\b", line):
            continue
        for match in ADDRESS_RE.finditer(line):
            candidates.append((index, match.start(), match.group(1).strip(" .,-")))
    if candidates:
        above = [item for item in candidates if city_index is None or item[0] <= city_index]
        pick = above[-1] if above else candidates[0]
        street = pick[2]
        if city_at >= 0 and pick[0] == city_index and city_at > pick[1]:
            street = street[:max(0, city_at - pick[1])].strip(" .,-")
        address = _clean_street(street)
    if not address:
        for index, line in enumerate(lines):
            if DATE_RE.search(line):
                continue
            match = re.match(r"^\d{1,6}\s+[A-Z][A-Z0-9 .'-]{3,60}$", line)
            if not match or re.search(r"\b(?:DOB|EXP|ISS|DL|CLASS)\b", line):
                continue
            # A street line has letters in its name; a number with digits only
            # (a license or document number) is not an address.
            words = line.split()
            if any(re.search(r"\d{4,}", word) for word in words[1:]):
                continue
            if not any(re.search(r"[A-Z]{2,}", word) for word in words[1:]):
                continue
            address = line.strip(" .,-")
            break
    if address:
        found["address"] = _clean_street(address)

    first = last = ""
    for line in lines:
        if not last:
            match = LAST_LABEL_RE.match(line)
            if match:
                last = _clean_name(match.group(1))
        if not first:
            match = FIRST_LABEL_RE.match(line)
            if match:
                first = _clean_name(match.group(1))
    if not (first and last):
        for line in lines:
            match = COMMA_NAME_RE.match(line)
            if not match:
                continue
            left, right = _clean_name(match.group(1)), _clean_name(match.group(2))
            if left and right:
                last, first = last or left, first or right
                break
    # Layout like the Michigan ID: "ANTHONY DAVID, JR" on one line and the last
    # name "PULSE" on the next line.
    if not (first and last):
        for index, line in enumerate(lines):
            if "," not in line:
                continue
            head, tail = line.split(",", 1)
            tail_words = _name_words(tail)
            if not tail_words or tail_words[0] not in NAME_SUFFIX:
                continue
            head_words = _name_words(head)
            if not head_words:
                continue
            last_words = []
            for nxt in lines[index + 1:index + 3]:
                words = _name_words(nxt)
                if not words:
                    continue
                if last_words == [] and len(words) == 1 and words[0] in NAME_SUFFIX:
                    continue
                last_words = words
                break
            if len(last_words) != 1:
                continue
            first = first or head_words[0]
            last = last or last_words[0]
            break
    if not (first and last) and (address or found.get("city")):
        limit = city_index if city_index is not None else len(lines)
        pool = []
        for line in lines[:limit]:
            if not re.match(r"^[A-Z][A-Z' -]{1,29}$", line):
                continue
            words = line.split()
            if len(words) > 3 or any(word in NAME_SKIP or word.endswith("CARDHOLDER") for word in words):
                continue
            if DATE_RE.search(line) or re.search(r"\b(?:DOB|EXP|ISS|DL|CLASS|REST|SEX|HGT|WGT|EYES|HAIR|END|NONE)\b", line):
                continue
            pool.append(line)
        if len(pool) >= 2:
            words0, words1 = pool[0].split(), pool[1].split()
            if len(words0) >= 2 and len(words1) == 1:
                # First name (and middle) on the first line, last name below.
                first = first or _clean_name(pool[0])
                last = last or _clean_name(pool[1])
            else:
                last = last or _clean_name(pool[0])
                first = first or _clean_name(pool[1])
        elif len(pool) == 1:
            last = last or _clean_name(pool[0])
    if first:
        found["first_name"] = first.split()[0][:120]
    if last:
        found["last_name"] = last[:120]

    license_state = _guess_state(lines) or found.get("state", "")
    if license_state:
        found["license_state"] = license_state
    return {key: found[key] for key in OCR_FIELDS if found.get(key)}


def _plain_image(raw) -> bytes:
    """The whole picture as a JPEG, without the card crop, for a second OCR pass."""
    try:
        with Image.open(io.BytesIO(raw)) as img:
            picture = ImageOps.exif_transpose(img).convert("RGB")
    except Exception:
        return b""
    picture.thumbnail((MAX_SIDE_PX, MAX_SIDE_PX))
    out = io.BytesIO()
    picture.save(out, "JPEG", quality=85)
    return out.getvalue()


def _merge_fields(*parses) -> dict:
    """Join the fields of several OCR passes; the first good value of each wins."""
    merged = {}
    names = [item for item in parses if item.get("first_name") or item.get("last_name")]
    pair = next((item for item in names if item.get("first_name") and item.get("last_name")), None)
    if pair:
        merged["first_name"] = pair["first_name"]
        merged["last_name"] = pair["last_name"]
    for field in ("city", "address"):
        values = [item[field] for item in parses if item.get(field)]
        if values:
            pick = values[0]
            for other in values[1:]:
                if other != pick and other in pick:
                    pick = other  # the longer value carries OCR noise in front
            merged[field] = pick
    for field in OCR_FIELDS:
        if merged.get(field):
            continue
        for item in parses:
            if item.get(field):
                merged[field] = item[field]
                break
    return {key: merged[key] for key in OCR_FIELDS if merged.get(key)}


def scan_license_with_digest(front_raw) -> tuple:
    """(printed name and address, SHA-256 of the cleaned picture) for one front photo.

    The text is read twice: on the card crop that is saved, and on the whole
    photo, so a bad crop or a noisy corner does not lose the name and address.
    """
    if not front_raw:
        raise ValueError("send the front picture of the license")
    if len(front_raw) > MAX_IMAGE_BYTES:
        raise ValueError("each license picture must be 12 MB or less")
    picture = prepare_image(front_raw)
    parses = [parse_license_text(_ocr_text(picture))]
    full = _plain_image(front_raw)
    if full and full != picture:
        try:
            parses.append(parse_license_text(_ocr_text(full)))
        except OcrUnavailable:
            raise
        except ValueError:
            pass
    return _merge_fields(*parses), hashlib.sha256(picture).hexdigest()


def scan_license(front_raw) -> dict:
    """Read the printed name and address on a license front picture, kept in memory only."""
    fields, _digest = scan_license_with_digest(front_raw)
    return fields


VERIFY_LABELS = (("first_name", "First name"), ("last_name", "Last name"),
                 ("address", "Street address"), ("city", "City"),
                 ("state", "State"), ("zip", "ZIP"),
                 ("license_state", "License state"))
_ADDRESS_WORDS = {"ROAD": "RD", "STREET": "ST", "AVENUE": "AVE", "AV": "AVE",
                  "DRIVE": "DR", "BOULEVARD": "BLVD", "LANE": "LN",
                  "COURT": "CT", "PLACE": "PL", "TRAIL": "TRL",
                  "HIGHWAY": "HWY", "NORTH": "N", "SOUTH": "S",
                  "EAST": "E", "WEST": "W"}


def _norm_text(value) -> str:
    text = re.sub(r"[^A-Z0-9]+", " ", str(value or "").upper())
    return " ".join(_ADDRESS_WORDS.get(part, part) for part in text.split())


def compare_license_fields(saved: dict, read: dict) -> list:
    """Compare the saved license fields with the text read on the front picture.

    One row per field with ``field``, ``label``, ``saved``, ``read`` and a
    ``result`` of ``match``, ``different`` or ``not_read``. The token compare
    accepts a short typed field inside the longer printed line (for example
    the typed first name Anthony inside the printed ANTHONY DAVID).
    """
    saved = saved if isinstance(saved, dict) else {}
    read = read if isinstance(read, dict) else {}
    rows = []
    for field, label in VERIFY_LABELS:
        saved_text = _clean(saved.get(field))
        read_text = _clean(read.get(field))
        if not read_text:
            result = "not_read"
        else:
            saved_norm, read_norm = _norm_text(saved_text), _norm_text(read_text)
            if saved_norm == read_norm:
                result = "match"
            else:
                a, b = set(saved_norm.split()), set(read_norm.split())
                result = "match" if (a and b and (a <= b or b <= a)) else "different"
        rows.append({"field": field, "label": label, "saved": saved_text,
                     "read": read_text, "result": result})
    return rows


def _one_edit(a: str, b: str) -> bool:
    """True when two words are at most one letter apart."""
    if a == b:
        return True
    if abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        return sum(1 for x, y in zip(a, b) if x != y) <= 1
    short, long_ = (a, b) if len(a) < len(b) else (b, a)
    i = j = 0
    skipped = False
    while i < len(short) and j < len(long_):
        if short[i] == long_[j]:
            i += 1
            j += 1
        elif skipped:
            return False
        else:
            skipped = True
            j += 1
    return True


def _ocr_verify_texts(front_raw: bytes) -> list:
    """Raw text read on the saved license front in a few tesseract passes."""
    binary = _tesseract_binary()
    if not binary:
        raise OcrUnavailable("the text reader is not installed")
    try:
        with Image.open(io.BytesIO(front_raw)) as img:
            base = ImageOps.autocontrast(img.convert("L"), cutoff=1)
    except Exception:
        raise ValueError("the license picture is not a valid image") from None
    views = [(base, ("3", "4", "6"))]
    if max(base.size) < 1400:
        factor = 1400.0 / max(1, max(base.size))
        big = base.resize((max(1, int(base.width * factor)),
                           max(1, int(base.height * factor))), Image.LANCZOS)
        views.append((big, ("6", "11")))
    texts = []
    with tempfile.TemporaryDirectory() as tmp:
        for index, (view, modes) in enumerate(views):
            source = Path(tmp) / ("front%d.png" % index)
            view.save(source, "PNG")
            for mode in modes:
                try:
                    done = subprocess.run(
                        [binary, str(source), "stdout", "--psm", mode, "-l", "eng"],
                        capture_output=True, timeout=25)
                except (OSError, subprocess.TimeoutExpired):
                    raise OcrUnavailable("the text reader failed") from None
                text = done.stdout.decode("utf-8", "replace") if done.returncode == 0 else ""
                if text.strip():
                    texts.append(text)
    return texts


def compare_license_text(saved: dict, texts) -> list:
    """Look for each saved field word in the text read on the license front.

    One row per field with ``field``, ``label``, ``saved``, ``read`` (the words
    found) and ``result``: ``match`` when every saved word is found,
    ``partly`` when some are found, ``not_found`` when none are found, or
    ``not_read`` when no text was read from the picture.
    """
    saved = saved if isinstance(saved, dict) else {}
    joined = " ".join(str(text or "") for text in (texts or []))
    words = set(_norm_text(joined).split())
    rows = []
    for field, label in VERIFY_LABELS:
        saved_text = _clean(saved.get(field))
        saved_norm = _norm_text(saved_text)
        tokens = saved_norm.split()
        found = []
        for token in tokens:
            for word in words:
                if word == token or (len(token) >= 3 and (token in word or word in token)) \
                        or (token.isalpha() and len(token) >= 4 and _one_edit(token, word)):
                    found.append(token)
                    break
        state_name = ""
        if field in ("state", "license_state") and len(tokens) == 1 and tokens[0] in STATES:
            for name, code in STATE_NAMES.items():
                if code == tokens[0] and all(part in words for part in _norm_text(name).split()):
                    state_name = name
                    break
        if not words:
            result, read_text = "not_read", ""
        elif state_name and not found:
            result, read_text = "match", state_name
        elif tokens and len(found) == len(tokens):
            result, read_text = "match", " ".join(found)
        elif found:
            result, read_text = "partly", " ".join(found)
        else:
            result, read_text = "not_found", ""
        rows.append({"field": field, "label": label, "saved": saved_text,
                     "read": read_text, "result": result})
    return rows


def verify_license(user_key: str) -> dict:
    """Read the saved license front again and check it against the saved fields.

    The owner page calls this to show the saved fields side by side with the
    text found on the license. Nothing is saved by this check.
    """
    key = str(user_key or "")
    out = {"checked": False, "ok": False, "texts": 0, "rows": [], "note": ""}
    record = _raw(key)
    if not record or not record.get("submitted_at"):
        out["rows"] = compare_license_text({}, [])
        out["note"] = "No saved license check was found."
        return out
    front = image_path(key, "front") if _valid_key(key) else None
    if front is None or not front.is_file():
        out["rows"] = compare_license_text(record, [])
        out["note"] = "No license front picture is saved. Check the saved fields another way."
        return out
    try:
        texts = _ocr_verify_texts(front.read_bytes())
    except OcrUnavailable:
        out["rows"] = compare_license_text(record, [])
        out["note"] = ("The text reader (tesseract) is not available on this server. "
                       "Check the license picture by eye.")
        return out
    except Exception:
        out["rows"] = compare_license_text(record, [])
        out["note"] = "The license front picture could not be read. Check the picture by eye."
        return out
    rows = compare_license_text(record, texts)
    out["rows"] = rows
    out["texts"] = len(texts)
    if not texts:
        out["note"] = "No printed text was read on the front picture. Check the picture by eye."
        return out
    out["checked"] = True
    bad = [row for row in rows if row["result"] != "match"]
    out["ok"] = not bad
    if not bad:
        out["note"] = ("Every saved field was found in the text read on the license front. "
                       "Look at the picture yourself too.")
    else:
        words = {"partly": "partly found", "not_found": "not found",
                 "not_read": "not read"}
        names = ", ".join("%s (%s)" % (row["label"], words.get(row["result"], row["result"]))
                          for row in bad)
        out["note"] = "Check these fields by eye: %s." % names
    return out


def image_digest(raw) -> str:
    """SHA-256 of the cleaned picture, the same value a camera scan returns."""
    return hashlib.sha256(prepare_image(raw)).hexdigest()


def set_checks(user_key: str, *, postal=None, name_check=None) -> dict | None:
    """Save new address record and name check results on a sent license check."""
    key = str(user_key or "")
    if not _valid_key(key):
        return None
    with _LOCK:
        data = _raw(key)
        if not data or not data.get("submitted_at"):
            return None
        if postal is not None:
            data["postal"] = _postal_view(postal)
        if name_check is not None:
            view = _name_check_view(name_check)
            old = data.get("name_check") if isinstance(data.get("name_check"), dict) else {}
            if old.get("confirmed"):
                view["confirmed"] = True
                view["confirmed_at"] = _clean(old.get("confirmed_at"), 40)
            data["name_check"] = view
        target = _record_path(key)
        temp = target.with_name(target.name + ".tmp")
        temp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        os.replace(temp, target)
        return _view(key, data)


def set_name_confirmed(user_key: str, confirmed: bool) -> dict | None:
    """Owner confirms the name by hand when the owner of record has another name.

    A renter, a family member or a person in a foster care home is often not
    the owner of record at the address. The owner review confirms the name.
    """
    key = str(user_key or "")
    if not _valid_key(key):
        return None
    with _LOCK:
        data = _raw(key)
        if not data or not data.get("submitted_at"):
            return None
        check = _name_check_view(data.get("name_check"))
        check["confirmed"] = bool(confirmed)
        check["confirmed_at"] = time.strftime(STAMP_FORMAT, time.gmtime()) if confirmed else ""
        data["name_check"] = check
        target = _record_path(key)
        temp = target.with_name(target.name + ".tmp")
        temp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        os.replace(temp, target)
        return _view(key, data)


def owner_record(user_key: str) -> dict | None:
    """One saved check with its account name, email and picture links, for the owner."""
    key = str(user_key or "")
    if not _valid_key(key):
        return None
    raw = _raw(key)
    if not raw:
        return None
    view = _view(key, raw)
    profile = profiles.read_by_key(key) or {}
    view["key"] = key
    view["name"] = _clean(profile.get("name"), 80)
    view["email"] = _clean(profile.get("email"), 120)
    view["front_url"] = "/id-check/%s/front" % key if view["has_front"] else ""
    view["back_url"] = "/id-check/%s/back" % key if view["has_back"] else ""
    view["detail_url"] = "/id-checks/%s" % key
    return view


def list_records() -> list:
    """Every address check, newest first, for the owner review page."""
    rows = []
    for target in folder().glob("*.json"):
        row = owner_record(target.stem)
        if row:
            rows.append(row)
    rows.sort(key=lambda row: row.get("submitted_at") or "", reverse=True)
    return rows
