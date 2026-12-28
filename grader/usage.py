"""Each signed-in user's daily free cards, $10 month pass and $1 week trial.

A signed-in account gets 4 free cards each Detroit day: the 1 free card a visitor
gets, plus 3 more for being signed in, once a day. A visitor archive gets
one free card each Detroit day, then the visitor must sign in. One card is one photo.
The same photo sent again does not use another free card. The $10 month pass
makes grading unlimited for 30 days and also covers selling on Trade and buying
in The CG Store on this site. A new account can take one trial: $1 for 7 days.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import accounts, clock, sellers

GUEST_FREE_CARDS = 1
SIGNED_IN_BONUS = 3
FREE_CARDS = GUEST_FREE_CARDS + SIGNED_IN_BONUS
PASS_DAYS = sellers.PLAN_DAYS
PASS_PRICE_USD = int(float(sellers.PLAN_PRICE_USD))
TRIAL_DAYS = 7
TRIAL_PRICE_USD = 1
UNLIMITED_EMAILS = ("baboonxiv@gmail.com",)
DAY_SECONDS = 86400
HEX_KEY_CHARS = 32       # characters in a usage-file hash key
MAX_CARDS_KEPT = 2000    # photo hashes kept per day
MAX_HASH_CHARS = 64
_LOCK = threading.Lock()


def free_cards_for(user) -> int:
    """Free cards each Detroit day: 1 for a visitor, 1 + 3 for a signed-in account."""
    if isinstance(user, dict) and user.get("guest"):
        return GUEST_FREE_CARDS
    return FREE_CARDS


def _as_utc(now=None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)


def _day(now=None) -> str:
    return clock.day(_as_utc(now))


def _parse_until(value) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _until_text(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def folder() -> Path:
    path = accounts.root() / "usage"
    path.mkdir(parents=True, exist_ok=True)
    return path


def key(user_id: str) -> str:
    seed = "carder-usage:%s" % str(user_id or "")
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:HEX_KEY_CHARS]


def path(user_id: str) -> Path:
    return folder() / (key(user_id) + ".json")


def _clean_seconds(value) -> float:
    try:
        return max(0.0, float(value or 0.0))
    except (TypeError, ValueError):
        return 0.0


def _clean_hash(value) -> str:
    text = str(value or "").strip().lower()
    if not text or len(text) > MAX_HASH_CHARS:
        return ""
    return text


def _clean(data, day: str) -> dict:
    if not isinstance(data, dict):
        data = {}
    same_day = str(data.get("day") or "") == day
    cards = []
    if same_day and isinstance(data.get("cards"), list):
        for item in data["cards"]:
            text = _clean_hash(item)
            if text and text not in cards and len(cards) < MAX_CARDS_KEPT:
                cards.append(text)
    pass_until = _parse_until(data.get("pass_until"))
    trial_until = _parse_until(data.get("trial_until"))
    return {
        "day": day,
        "cards": cards,
        "paid_seconds": _clean_seconds(data.get("paid_seconds")),
        "pass_until": _until_text(pass_until) if pass_until else "",
        "trial_used": str(data.get("trial_used") or ""),
        "trial_paid": _clean_seconds(data.get("trial_paid")),
        "trial_until": _until_text(trial_until) if trial_until else "",
        "trial_order": str(data.get("trial_order") or ""),
        "email": str(data.get("email") or ""),
    }


def _read_target(target: Path, day: str) -> dict:
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    return _clean(data, day)


def _read(user_id: str, day: str) -> dict:
    return _read_target(path(user_id), day)


def _write(user_id: str, data: dict) -> None:
    target = path(user_id)
    temp = target.with_name(target.name + ".tmp")
    temp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(temp, target)


def _write_target(target: Path, data: dict) -> None:
    temp = target.with_name(target.name + ".tmp")
    temp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(temp, target)


def _hex_key(user_key: str) -> bool:
    return len(user_key) == HEX_KEY_CHARS and all(ch in "0123456789abcdef" for ch in user_key)


def is_unlimited(user) -> bool:
    """True for the owner address (Google accounts only)."""
    if not isinstance(user, dict) or user.get("passkey"):
        return False
    email = str(user.get("email") or "").strip().lower()
    return email in UNLIMITED_EMAILS


def _seller_paid(user, now=None) -> bool:
    """True when a legacy seller month is paid for the current month."""
    if not (isinstance(user, dict) and user.get("id")):
        return False
    try:
        return bool(sellers.month_paid(user, now))
    except Exception:
        return False


def pass_end(user, now=None):
    """End time of the active month pass for this account, or None."""
    if not (isinstance(user, dict) and user.get("id")):
        return None
    now = _as_utc(now)
    with _LOCK:
        data = _read(str(user["id"]), _day(now))
    end = _parse_until(data.get("pass_until"))
    return end if end and end > now else None


def pass_active(user, now=None) -> bool:
    """True when the month pass is active (grading and selling included)."""
    return pass_end(user, now) is not None


def valid_key(user_key: str) -> bool:
    """True for a 32-character lowercase hex usage key."""
    return _hex_key(str(user_key or ""))


def _read_key(user_key: str, day: str) -> dict:
    if not valid_key(user_key):
        return _clean({}, day)
    return _read_target(folder() / (user_key + ".json"), day)


def pass_end_by_key(user_key: str, now=None):
    """End of the active month pass of one usage key, or None."""
    now = _as_utc(now)
    with _LOCK:
        data = _read_key(str(user_key or ""), _day(now))
    end = _parse_until(data.get("pass_until"))
    return end if end and end > now else None


def _pass_days_left(end: datetime, now: datetime) -> int:
    if not end or end <= now:
        return 0
    return max(1, int(math.ceil((end - now).total_seconds() / DAY_SECONDS)))


def _pass_days(days) -> float:
    if days is None:
        return float(PASS_DAYS)
    try:
        value = float(days)
    except (TypeError, ValueError):
        raise ValueError("days must be more than zero") from None
    if not math.isfinite(value) or value <= 0:
        raise ValueError("days must be more than zero")
    return value


def _extend_pass(data: dict, now: datetime, days: float) -> None:
    current = _parse_until(data.get("pass_until"))
    start = max(now, current) if current else now
    data["pass_until"] = _until_text(start + timedelta(days=days))


def _stamp_email(data: dict, user) -> None:
    email = str((user or {}).get("email") or "").strip()
    if email:
        data["email"] = email


def credit_pass_by_key(user_key: str, days: float | None = None, now=None) -> str:
    """Add pass days to one usage-file key; returns the new end time."""
    user_key = str(user_key or "")
    if not valid_key(user_key):
        raise ValueError("bad usage key")
    days = _pass_days(days)
    now = _as_utc(now)
    day = _day(now)
    with _LOCK:
        data = _read_key(user_key, day)
        _extend_pass(data, now, days)
        target = folder() / (user_key + ".json")
        _write_target(target, data)
    return data["pass_until"]


def status(user, now=None) -> dict:
    """Free-card and pass status of one account."""
    now = _as_utc(now)
    day = _day(now)
    owner = is_unlimited(user)
    seller_paid = _seller_paid(user, now)
    with _LOCK:
        data = _read(str((user or {}).get("id") or ""), day)
    pass_until = _parse_until(data.get("pass_until"))
    pass_active = bool(pass_until and pass_until > now)
    unlimited = owner or seller_paid or pass_active
    trial_used = bool(data.get("trial_used"))
    trial_paid = data["trial_paid"]
    trial_until = _parse_until(data.get("trial_until"))
    trial_active = bool(pass_active and trial_used and trial_paid > 0
                        and trial_until and trial_until > now
                        and pass_until and pass_until <= trial_until)
    trial_available = bool(not owner and not seller_paid and not pass_active
                           and not pass_until and not trial_used)
    if owner:
        reason = "owner"
    elif seller_paid:
        reason = "seller"
    elif pass_active:
        reason = "pass"
    else:
        reason = ""
    free_cards = free_cards_for(user)
    used = len(data["cards"])
    left = max(0, free_cards - used)
    return {
        "unlimited": unlimited,
        "unlimited_reason": reason,
        "seller_paid": seller_paid,
        "seller_included": bool(seller_paid and not owner),
        "pass_active": pass_active,
        "pass_until": _until_text(pass_until) if pass_active else "",
        "pass_days_left": _pass_days_left(pass_until, now) if pass_active else 0,
        "pass_days": PASS_DAYS,
        "pass_price": PASS_PRICE_USD,
        "trial_available": trial_available,
        "trial_used": trial_used,
        "trial_active": trial_active,
        "trial_paid": trial_paid,
        "trial_until": data["trial_until"],
        "trial_days": TRIAL_DAYS,
        "trial_price": TRIAL_PRICE_USD,
        "day": day,
        "free_cards": free_cards,
        "cards_used": used,
        "cards_left": left,
        "remaining_cards": None if unlimited else left,
        "paid_seconds": round(data["paid_seconds"], 1),
    }


def allowed(user, now=None) -> bool:
    data = status(user, now)
    if data["unlimited"]:
        return True
    return int(data["cards_left"] or 0) > 0


def photo_allowed(user, photo_hash, now=None) -> bool:
    """True when this photo may be graded now (a repeated photo is always free)."""
    now = _as_utc(now)
    digest = _clean_hash(photo_hash)
    current = status(user, now)
    if current["unlimited"]:
        return True
    if not digest:
        return int(current["cards_left"] or 0) > 0
    user_id = str((user or {}).get("id") or "")
    with _LOCK:
        data = _read(user_id, _day(now))
    if digest in data["cards"]:
        return True
    return len(data["cards"]) < free_cards_for(user)


def charge_card(user, photo_hash, now=None) -> dict:
    """Use one free card for a new photo. A repeat of the same photo is free."""
    now = _as_utc(now)
    current = status(user, now)
    if current["unlimited"]:
        return current
    digest = _clean_hash(photo_hash)
    if not digest:
        return current
    day = _day(now)
    user_id = str((user or {}).get("id") or "")
    with _LOCK:
        data = _read(user_id, day)
        _stamp_email(data, user)
        if digest not in data["cards"] and len(data["cards"]) < free_cards_for(user):
            data["cards"].append(digest)
            _write(user_id, data)
    return status(user, now)


def credit_pass(user, days: float | None = None, now=None) -> dict:
    """Add pass days to one signed-in account after a payment."""
    days = _pass_days(days)
    now = _as_utc(now)
    day = _day(now)
    user_id = str((user or {}).get("id") or "")
    with _LOCK:
        data = _read(user_id, day)
        _stamp_email(data, user)
        _extend_pass(data, now, days)
        _write(user_id, data)
    return status(user, now)


def trial_available(user, now=None) -> bool:
    """True when the account may take the one-time $1 week trial."""
    return bool(status(user, now).get("trial_available"))


def credit_trial(user, order_id: str = "", now=None) -> dict:
    """Add the one-time $1 7-day trial and mark it as a paid $1 trial."""
    now = _as_utc(now)
    day = _day(now)
    user_id = str((user or {}).get("id") or "")
    if not user_id:
        raise ValueError("a signed-in account is needed")
    with _LOCK:
        data = _read(user_id, day)
        _stamp_email(data, user)
        data["trial_used"] = _until_text(now)
        data["trial_paid"] = float(TRIAL_PRICE_USD)
        data["trial_order"] = str(order_id or "manual")
        # The trial ends after exactly 7 days (168 hours) from the payment.
        end = _until_text(now + timedelta(days=TRIAL_DAYS))
        data["pass_until"] = end
        data["trial_until"] = end
        _write(user_id, data)
    return status(user, now)


def credit_user(user, seconds: float) -> dict:
    """Keep legacy paid seconds from an old $5 minute order (not used for the limit)."""
    seconds = _clean_seconds(seconds)
    day = _day()
    user_id = str((user or {}).get("id") or "")
    with _LOCK:
        data = _read(user_id, day)
        _stamp_email(data, user)
        data["paid_seconds"] += seconds
        _write(user_id, data)
    return status(user)


def _account_row(target: Path, now: datetime) -> dict | None:
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    clean = _clean(data, _day(now))
    end = _parse_until(clean["pass_until"])
    return {
        "file": target.name,
        "email": clean["email"],
        "day": clean["day"],
        "cards_used": len(clean["cards"]),
        "paid_seconds": round(clean["paid_seconds"], 1),
        "pass_until": clean["pass_until"],
        "pass_days_left": _pass_days_left(end, now),
        "trial_used": clean["trial_used"],
        "trial_paid": clean["trial_paid"],
    }


def list_accounts() -> list:
    """Every usage record, for the owner's credit tool."""
    now = datetime.now(timezone.utc)
    rows = []
    for target in sorted(folder().glob("*.json")):
        row = _account_row(target, now)
        if row:
            rows.append(row)
    return rows


def _email_keys(rows: list) -> dict:
    keys = {}
    for row in rows:
        email = str(row.get("email") or "").strip().lower()
        if email:
            keys.setdefault(email, str(row.get("key") or ""))
    return keys


def _seat_keys(stores_list: list) -> dict:
    keys = {}
    for store in stores_list:
        for seat in store.get("seats") or []:
            usage_key = str(seat.get("usage") or "")
            if usage_key:
                keys[usage_key] = str(seat.get("key") or "")
    return keys


def _paying_usage_keys(now: datetime, key_of_seat: dict, key_of_email: dict) -> set:
    paying = set()
    for target in sorted(folder().glob("*.json")):
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        clean = _clean(data, _day(now))
        end = _parse_until(clean["pass_until"])
        if not end or end <= now:
            continue
        usage_key = target.stem
        email = clean["email"].strip().lower()
        paying.add(key_of_seat.get(usage_key) or key_of_email.get(email)
                   or ("usage:" + usage_key))
    return paying


def _paying_seller_keys(month: str) -> set:
    paying = set()
    for target in sorted(sellers.folder().glob("*.json")):
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and str(data.get("month") or "") == month:
            paying.add(target.stem)
    return paying


def account_counts(now=None) -> dict:
    """Count signed-in accounts and accounts with a paid plan active now."""
    from . import profiles, stores

    now = _as_utc(now)
    rows = [row for row in profiles.list_profiles() if not is_unlimited(row)]
    key_of_email = _email_keys(rows)
    key_of_seat = _seat_keys(stores.list_stores())
    paying = _paying_usage_keys(now, key_of_seat, key_of_email)
    paying |= _paying_seller_keys(now.strftime("%Y-%m"))
    return {"accounts": len(rows), "paying": len(paying)}


def credit_trial_by_email(email: str, now=None) -> int:
    """Credit the one-time $1 trial and mark it paid and used for one mail address."""
    wanted = str(email or "").strip().lower()
    if not wanted:
        raise ValueError("an email address is needed")
    now = _as_utc(now)
    day = _day(now)
    changed = 0
    with _LOCK:
        for target in sorted(folder().glob("*.json")):
            try:
                data = json.loads(target.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(data, dict):
                continue
            if str(data.get("email") or "").strip().lower() != wanted:
                continue
            clean = _clean(data, day)
            if clean.get("trial_used") or clean.get("pass_until"):
                continue
            clean["trial_used"] = _until_text(now)
            clean["trial_paid"] = float(TRIAL_PRICE_USD)
            clean["trial_order"] = "manual"
            # The trial ends after exactly 7 days (168 hours) from the payment.
            end = _until_text(now + timedelta(days=TRIAL_DAYS))
            clean["pass_until"] = end
            clean["trial_until"] = end
            _write_target(target, clean)
            changed += 1
    return changed


def revoke_pass_by_email(email: str, now=None) -> int:
    """Remove the active month pass and trial from every record with this email."""
    wanted = str(email or "").strip().lower()
    if not wanted:
        return 0
    now = _as_utc(now)
    day = _day(now)
    changed = 0
    with _LOCK:
        for target in sorted(folder().glob("*.json")):
            try:
                data = json.loads(target.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(data, dict):
                continue
            if str(data.get("email") or "").strip().lower() != wanted:
                continue
            clean = _clean(data, day)
            if not clean.get("pass_until") and not clean.get("trial_until"):
                continue
            clean["pass_until"] = ""
            clean["trial_until"] = ""
            _write_target(target, clean)
            changed += 1
    return changed


def credit_pass_by_email(email: str, days: float | None = None, now=None) -> int:
    """Add pass days to every usage record with this mail address."""
    wanted = str(email or "").strip().lower()
    if not wanted:
        raise ValueError("an email address is needed")
    days = _pass_days(days)
    now = _as_utc(now)
    day = _day(now)
    changed = 0
    with _LOCK:
        for target in sorted(folder().glob("*.json")):
            try:
                data = json.loads(target.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(data, dict):
                continue
            if str(data.get("email") or "").strip().lower() != wanted:
                continue
            clean = _clean(data, day)
            _extend_pass(clean, now, days)
            _write_target(target, clean)
            changed += 1
    return changed
