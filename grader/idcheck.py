"""Private address check with a driver license front and back.

A signed-in member sends the front and back pictures of their driver license
or state ID and types the address on it. The pictures are resized and stored
under data/id_checks, never on a public page. The owner account reviews the
pictures and marks the address check verified or rejected.
"""

from __future__ import annotations

import io
import json
import os
import re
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


def _empty_view() -> dict:
    out = {field: "" for field in FIELDS}
    out.update({
        "status": "",
        "submitted_at": "",
        "reviewed_at": "",
        "note": "",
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


def submit(user_id, data, front_raw, back_raw) -> dict:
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
