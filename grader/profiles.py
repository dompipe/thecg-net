"""Public user profiles, one JSON file per account hash."""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

from . import accounts

NAME_MAX = 80
EMAIL_MAX = 120
PICTURE_MAX = 300
CONTACT_MAX = 300
KEY_LEN = 32
HEX_CHARS = frozenset("0123456789abcdef")
STAMP_FORMAT = "%Y-%m-%dT%H:%M:%S"
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def folder() -> Path:
    path = accounts.root() / "profiles"
    path.mkdir(parents=True, exist_ok=True)
    return path


def key(user_id: str) -> str:
    return accounts.key(user_id)


def valid_key(user_key: str) -> bool:
    return len(user_key) == KEY_LEN and all(ch in HEX_CHARS for ch in user_key)


def path_by_key(user_key: str) -> Path:
    return folder() / (str(user_key) + ".json")


def path(user_id: str) -> Path:
    return path_by_key(key(user_id))


def _clean(text, limit: int) -> str:
    return " ".join(str(text or "").split())[:limit]


def _clean_contact(text) -> str:
    return _clean(text, CONTACT_MAX)


def _stamp() -> str:
    return time.strftime(STAMP_FORMAT)


def normal_email(text) -> str:
    """One email address as used for matching: cleaned and lowercase."""
    return _clean(text, EMAIL_MAX).lower()


def _write(user_key: str, data: dict) -> None:
    target = path_by_key(user_key)
    temp = target.with_name(target.name + ".tmp")
    try:
        temp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(temp, target)
    except OSError:
        temp.unlink(missing_ok=True)
        raise


def _normalise(data: dict, user_key: str) -> dict:
    data["key"] = user_key
    data["name"] = _clean(data.get("name"), NAME_MAX) or "User"
    data["email"] = _clean(data.get("email"), EMAIL_MAX)
    data["picture"] = str(data.get("picture") or "")[:PICTURE_MAX]
    data["contact"] = _clean_contact(data.get("contact"))
    data["paypal_email"] = _clean(data.get("paypal_email"), EMAIL_MAX).lower()
    return data


def read_by_key(user_key: str) -> dict | None:
    if not valid_key(user_key):
        return None
    try:
        data = json.loads(path_by_key(user_key).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    return _normalise(data, user_key)


def read(user_id: str) -> dict | None:
    return read_by_key(key(user_id))


def save_profile(user: dict) -> dict:
    """Keep the profile from the Google sign-in, and keep any contact text."""
    user_key = key(user.get("id"))
    old = read_by_key(user_key) or {}
    email = _clean(user.get("email"), EMAIL_MAX)
    data = {
        "key": user_key,
        "name": _clean(user.get("name") or email, NAME_MAX) or "User",
        "email": email,
        "picture": str(user.get("picture") or "")[:PICTURE_MAX],
        "contact": old.get("contact") or "",
        "paypal_email": old.get("paypal_email") or "",
        "added": old.get("added") or _stamp(),
        "updated": _stamp(),
    }
    # A passkey account keeps its mark so a later email is not taken for Google.
    if old.get("passkey") or user.get("passkey"):
        data["passkey"] = True
    # The owner account gets no analytics or live visit counts.
    try:
        from . import usage
        if old.get("owner_private") or usage.is_unlimited(user) or usage.is_unlimited(old):
            data["owner_private"] = True
    except Exception:
        pass
    _write(user_key, data)
    if not old:
        try:
            from . import notify, usage
            if not usage.is_unlimited(user):
                notify.note_new_user(user_key)
        except Exception:
            pass
    return data


def set_identity(user: dict, name, email) -> dict:
    """Save the name and email address of a passkey account after payment."""
    data = save_profile(user)
    new_name = _clean(name, NAME_MAX)
    new_email = _clean(email, EMAIL_MAX).lower()
    if not new_name:
        raise ValueError("enter your name")
    if not new_email or not _EMAIL_RE.match(new_email):
        raise ValueError("enter a valid email address")
    data["name"] = new_name
    data["email"] = new_email
    data["updated"] = _stamp()
    _write(data["key"], data)
    return data


def combine_profile(source_id: str, target_id: str, fresh: dict | None = None) -> dict:
    """Move the useful profile fields of one account into another and remove it."""
    source = read(source_id) or {}
    target = read(target_id) or {}
    fresh = fresh if isinstance(fresh, dict) else {}
    name = _clean(fresh.get("name") or target.get("name"), NAME_MAX)
    if not name or name == "User":
        name = _clean(source.get("name"), NAME_MAX) or "User"
    email = _clean(fresh.get("email") or target.get("email"), EMAIL_MAX)
    if not email:
        email = _clean(source.get("email"), EMAIL_MAX)
    picture = str(fresh.get("picture") or target.get("picture") or source.get("picture") or "")[:PICTURE_MAX]
    added_values = [str(value) for value in (target.get("added"), source.get("added")) if value]
    data = {
        "key": key(target_id),
        "name": name or "User",
        "email": email,
        "picture": picture,
        "contact": target.get("contact") or source.get("contact") or "",
        "paypal_email": target.get("paypal_email") or source.get("paypal_email") or "",
        "added": min(added_values) if added_values else _stamp(),
        "updated": _stamp(),
    }
    if target.get("passkey") or fresh.get("passkey"):
        data["passkey"] = True
    _write(key(target_id), data)
    try:
        path(source_id).unlink(missing_ok=True)
    except OSError:
        pass
    return _normalise(data, key(target_id))


def set_contact(user: dict, text) -> dict:
    """Save the optional contact info of one signed-in user."""
    data = save_profile(user)
    data["contact"] = _clean_contact(text)
    data["updated"] = _stamp()
    _write(data["key"], data)
    return data


def set_paypal_email(user: dict, text) -> dict:
    """Save the PayPal mail address that receives money for the user's card sales."""
    email = _clean(text, EMAIL_MAX).lower()
    if email and not _EMAIL_RE.match(email):
        raise ValueError("enter a valid PayPal email address")
    data = save_profile(user)
    data["paypal_email"] = email
    data["updated"] = _stamp()
    _write(data["key"], data)
    return data


def list_profiles() -> list:
    """Every known profile, sorted by name."""
    rows = []
    for target in sorted(folder().glob("*.json")):
        if not valid_key(target.stem):
            continue
        profile = read_by_key(target.stem)
        if profile:
            rows.append(profile)
    rows.sort(key=lambda row: ((row.get("name") or "").lower(), row.get("key") or ""))
    return rows
