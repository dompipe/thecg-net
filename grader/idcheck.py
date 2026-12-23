"""Private address check with a driver license front and back.

A signed-in member sends the front and back pictures of their driver license
or state ID and types the address on it. The pictures are resized and stored
under data/id_checks, never on a public page. The owner account reviews the
pictures and marks the address check verified or rejected.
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


def folder() -> Path:
    path = accounts.root() / "id_checks"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _valid_key(value) -> bool:
    return profiles.valid_key(str(value or ""))


def _record_path(key: str) -> Path:
    return folder() / (key + ".json")


def _images_folder(key: str) -> Path:
    path = folder() / key
    path.mkdir(parents=True, exist_ok=True)
    return path


def image_path(key: str, side: str) -> Path:
    return _images_folder(key) / (side + ".jpg")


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


def _empty_view() -> dict:
    out = {field: "" for field in FIELDS}
    out.update({
        "status": "",
        "submitted_at": "",
        "reviewed_at": "",
        "note": "",
        "postal": _empty_postal(),
        "name_check": _empty_name_check(),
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


def prepare_image(raw) -> bytes:
    """Check one license picture and save it as a small JPEG without metadata."""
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
    out = io.BytesIO()
    picture.save(out, "JPEG", quality=85)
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
        }
        record.update(fields)
        target = _record_path(key)
        temp = target.with_name(target.name + ".tmp")
        temp.write_text(json.dumps(record, indent=2), encoding="utf-8")
        os.replace(temp, target)
        return _view(key, record)


def review(user_key: str, decision: str, note: str = "") -> dict | None:
    """Owner decision for one pending check: 'verified' or 'rejected'."""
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
    IDENTIFICATION IDENTIFICATION CARD DEPARTMENT MOTOR VEHICLES DMV
    COMMERCIAL MOTORCYCLE INSTRUCTION PERMIT PROVISIONAL BASIC STANDARD
    ENHANCED DOB EXP EXPIRES EXPIRATION ISSUED ISS CLASS REST RESTRICTIONS
    END ENDORSEMENTS SEX HGT WGT EYES HAIR ORGAN DONOR VETERAN SAMPLE VOID
    DUPLICATE LIMITED TERM INTERIM TEMPORARY REAL FEDERAL LIMITS APPLIES
    NOT A NONE SAFE UNDER DL CDL ID
    """.split()
)
CITY_STATE_ZIP_RE = re.compile(
    r"\b([A-Z][A-Z.' -]{1,30}?)\s*,?\s+([A-Z]{2})\s+(\d{5})(?:-\d{4})?\b"
)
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
    return shutil.which("tesseract") or ""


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
            state = match.group(2)
            if state not in STATES:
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
            city = " ".join(words).strip(" .,-")
            if len(city) < 2 or not re.match(r"^[A-Z][A-Z .'-]+$", city):
                continue
            found["city"] = city[:120]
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
        address = street
    if not address:
        for index, line in enumerate(lines):
            if DATE_RE.search(line):
                continue
            match = re.match(r"^\d{1,6}\s+[A-Z][A-Z0-9 .'-]{3,60}$", line)
            if match and not re.search(r"\b(?:DOB|EXP|ISS|DL|CLASS)\b", line):
                address = line.strip(" .,-")
                break
    if address:
        found["address"] = address[:120]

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
    if not (first and last) and (address or found.get("city")):
        limit = city_index if city_index is not None else len(lines)
        pool = []
        for line in lines[:limit]:
            if not re.match(r"^[A-Z][A-Z' -]{1,29}$", line):
                continue
            words = line.split()
            if len(words) > 3 or any(word in NAME_SKIP for word in words):
                continue
            pool.append(line)
        if len(pool) >= 2:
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


def scan_license_with_digest(front_raw) -> tuple:
    """(printed name and address, SHA-256 of the cleaned picture) for one front photo."""
    if not front_raw:
        raise ValueError("send the front picture of the license")
    if len(front_raw) > MAX_IMAGE_BYTES:
        raise ValueError("each license picture must be 12 MB or less")
    picture = prepare_image(front_raw)
    return parse_license_text(_ocr_text(picture)), hashlib.sha256(picture).hexdigest()


def scan_license(front_raw) -> dict:
    """Read the printed name and address on a license front picture, kept in memory only."""
    fields, _digest = scan_license_with_digest(front_raw)
    return fields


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


def list_records() -> list:
    """Every address check, newest first, for the owner review page."""
    rows = []
    for target in folder().glob("*.json"):
        key = target.stem
        if not _valid_key(key):
            continue
        raw = _raw(key)
        if not raw:
            continue
        view = _view(key, raw)
        profile = profiles.read_by_key(key) or {}
        view["key"] = key
        view["name"] = _clean(profile.get("name"), 80)
        view["email"] = _clean(profile.get("email"), 120)
        view["front_url"] = "/id-check/%s/front" % key if view["has_front"] else ""
        view["back_url"] = "/id-check/%s/back" % key if view["has_back"] else ""
        rows.append(view)
    rows.sort(key=lambda row: row.get("submitted_at") or "", reverse=True)
    return rows
