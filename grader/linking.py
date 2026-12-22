"""Combine a Windows passkey account with a Google account that uses the same email."""

from __future__ import annotations

import json
import os
import shutil
import threading
from pathlib import Path

from . import accounts, agreements, chat, passkeys, pictures, profiles, search_prefs, sellers, stores, usage

_LOCK = threading.RLock()


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".link.tmp")
    try:
        temp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(temp, path)
    except OSError:
        temp.unlink(missing_ok=True)
        raise


def _unlink(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def _move_photos(source_key: str, target_key: str) -> None:
    if source_key == target_key:
        return
    source = accounts.root() / "pictures" / source_key
    if not source.is_dir():
        return
    target = accounts.root() / "pictures" / target_key
    target.mkdir(parents=True, exist_ok=True)
    for item in sorted(source.iterdir()):
        if not item.is_file() or item.name.endswith(".tmp"):
            continue
        dest = target / item.name
        if dest.exists():
            continue
        temp = dest.with_name(dest.name + ".link.tmp")
        try:
            temp.write_bytes(item.read_bytes())
            os.replace(temp, dest)
        except OSError:
            temp.unlink(missing_ok=True)
            raise
    shutil.rmtree(source, ignore_errors=True)


def _merge_cards(source_id: str, target_id: str, source_key: str) -> None:
    cards = accounts.read(source_id)
    ledger = accounts.sold_ledger(source_id)
    if cards or ledger:
        accounts.merge_cards(target_id, cards, ledger=ledger)
    _unlink(accounts.folder() / (source_key + ".json"))


def _merge_usage(source_id: str, target_id: str, email: str) -> None:
    source_path = usage.path(source_id)
    if not source_path.is_file():
        return
    source = _read_json(source_path)
    target_path = usage.path(target_id)
    target = _read_json(target_path)
    today = usage._day()
    source_day = str(source.get("day") or "")
    target_day = str(target.get("day") or "")

    def _cards(data: dict, day: str) -> list:
        if day != today or not isinstance(data.get("cards"), list):
            return []
        return [str(item) for item in data["cards"] if isinstance(item, str) and item]

    cards = []
    for item in _cards(source, source_day) + _cards(target, target_day):
        if item not in cards and len(cards) < usage.FREE_CARDS:
            cards.append(item)
    try:
        paid = max(0.0, float(source.get("paid_seconds") or 0.0)) + max(
            0.0, float(target.get("paid_seconds") or 0.0))
    except (TypeError, ValueError):
        paid = 0.0
    ends = [value for value in (usage._parse_until(source.get("pass_until")),
                                usage._parse_until(target.get("pass_until"))) if value]
    pass_until = usage._until_text(max(ends)) if ends else ""
    data = {
        "day": today,
        "cards": cards,
        "paid_seconds": paid,
        "pass_until": pass_until,
        "email": email or str(target.get("email") or source.get("email") or ""),
    }
    _write_json(target_path, data)
    _unlink(source_path)


def _merge_agreement(source_id: str, target_id: str) -> None:
    source = agreements.read(source_id)
    if not source:
        return
    target = agreements.read(target_id)
    if (not target or (source.get("version") == agreements.JOIN_VERSION
                       and target.get("version") != agreements.JOIN_VERSION)):
        _write_json(agreements.path(target_id), source)
    _unlink(agreements.path(source_id))


def _merge_search_prefs(source_id: str, target_id: str) -> None:
    source_path = search_prefs.path(source_id)
    if not source_path.is_file():
        return
    target_path = search_prefs.path(target_id)
    if not target_path.exists():
        data = _read_json(source_path)
        if data:
            _write_json(target_path, data)
    _unlink(source_path)


def _merge_seller_records(source_id: str, target_id: str, source_key: str, target_key: str) -> None:
    source_path = sellers.path(source_id)
    if source_path.is_file():
        source = _read_json(source_path)
        target_path = sellers.path(target_id)
        target = _read_json(target_path)
        source_rank = (str(source.get("month") or ""), str(source.get("paid_at") or ""))
        target_rank = (str(target.get("month") or ""), str(target.get("paid_at") or ""))
        if source and (not target or source_rank > target_rank):
            _write_json(target_path, source)
        _unlink(source_path)

    for target in sorted(sellers.sales_folder().glob("*.json")):
        sale = _read_json(target)
        if not sale:
            continue
        changed = False
        for field in ("seller_key", "buyer_key"):
            if sale.get(field) == source_key:
                sale[field] = target_key
                changed = True
        if changed:
            _write_json(target, sale)

    for target in sorted(sellers.orders_folder().glob("*.json")):
        order = _read_json(target)
        if not order:
            continue
        changed = False
        if order.get("user_key") == source_key:
            order["user_key"] = target_key
            changed = True
        if order.get("seller_key") == source_key:
            order["seller_key"] = target_key
            changed = True
        if order.get("seat_key") == source_key:
            order["seat_key"] = target_key
            changed = True
        if isinstance(order.get("seat_usages"), list):
            fixed = [usage.key(target_id) if item == usage.key(source_id) else item
                     for item in order["seat_usages"]]
            if fixed != order["seat_usages"]:
                order["seat_usages"] = fixed
                changed = True
        if changed:
            _write_json(target, order)


def _merge_stores(source_key: str, target_key: str, target_id: str, email: str, name: str) -> None:
    if source_key == target_key:
        return
    for store in stores.list_stores():
        seats = list(store.get("seats") or [])
        old_seats = [seat for seat in seats if seat.get("key") == source_key]
        if not old_seats:
            continue
        old_seat = old_seats[0]
        has_target = any(seat.get("key") == target_key for seat in seats)
        if has_target:
            seats = [seat for seat in seats if seat.get("key") != source_key]
            if store.get("head") == source_key:
                store["head"] = target_key
        else:
            seat = dict(old_seat)
            seat["key"] = target_key
            seat["usage"] = usage.key(target_id)
            if email and not seat.get("email"):
                seat["email"] = email
            if name and (not seat.get("name") or seat.get("name") == "Seat"):
                seat["name"] = name
            seats = [seat if item is old_seat else item for item in seats]
            if store.get("head") == source_key:
                store["head"] = target_key
                seat["role"] = "head"
        store["seats"] = seats
        if store.get("head") == target_key:
            head = next((seat for seat in seats if seat.get("key") == target_key), None)
            if head:
                store["head_name"] = head.get("name") or store.get("head_name") or "Head"
        stores._write(store)


def _merge_chats(source_key: str, target_key: str) -> None:
    if source_key == target_key:
        return
    base = accounts.root() / "chats"
    if not base.is_dir():
        return
    for target in sorted(base.glob("*.json")):
        data = _read_json(target)
        users = [str(item) for item in (data.get("users") or [])]
        if source_key not in users:
            continue
        messages = [item for item in (data.get("messages") or []) if isinstance(item, dict)]
        other = next((item for item in users if item != source_key), "")
        if not other:
            _unlink(target)
            continue
        if other == target_key:
            _unlink(target)
            continue
        new_path = chat.path(target_key, other)
        existing = _read_json(new_path)
        known = {str(item.get("id") or "") for item in (existing.get("messages") or [])
                 if isinstance(item, dict)}
        merged = [item for item in (existing.get("messages") or []) if isinstance(item, dict)]
        for message in messages:
            if str(message.get("from") or "") == source_key:
                message = dict(message, **{"from": target_key})
            mid = str(message.get("id") or "")
            if mid and mid in known:
                continue
            merged.append(message)
            if mid:
                known.add(mid)
        merged.sort(key=lambda item: str(item.get("ts") or ""))
        _write_json(new_path, {"users": sorted((target_key, other)),
                               "messages": merged[-chat.MESSAGE_CAP:]})
        _unlink(target)


def combine_accounts(source_id: str, target_id: str, google_profile: dict | None = None) -> dict | None:
    """Move one passkey account into a Google account with the same email."""
    source_id = str(source_id or "")
    target_id = str(target_id or "")
    if not source_id or not target_id or source_id == target_id:
        return profiles.read(target_id)
    with _LOCK:
        source = profiles.read(source_id) or {}
        target = profiles.read(target_id) or {}
        fresh = google_profile if isinstance(google_profile, dict) else {}
        email = profiles.normal_email(fresh.get("email") or target.get("email") or source.get("email") or "")
        name = " ".join(str(fresh.get("name") or target.get("name") or source.get("name") or "").split())
        source_key = accounts.key(source_id)
        target_key = accounts.key(target_id)

        _move_photos(source_key, target_key)
        _merge_cards(source_id, target_id, source_key)
        _merge_usage(source_id, target_id, email)
        _merge_agreement(source_id, target_id)
        _merge_search_prefs(source_id, target_id)
        _merge_seller_records(source_id, target_id, source_key, target_key)
        _merge_stores(source_key, target_key, target_id, email, name)
        _merge_chats(source_key, target_key)
        passkeys.reassign(source_id, target_id)
        return profiles.combine_profile(source_id, target_id, google_profile)


def _same_email(first, second) -> bool:
    one = profiles.normal_email(first)
    two = profiles.normal_email(second)
    return bool(one and two and one == two)


def link_google_profile(profile: dict, signed_user: dict | None = None) -> dict:
    """Combine the signed-in passkey account into Google when both emails match.

    The browser must already be signed in as the passkey account. A typed email
    alone is not proof that the passkey account and Google account are the same
    person.
    """
    if not isinstance(profile, dict) or not profile.get("id"):
        return profile
    signed = signed_user if isinstance(signed_user, dict) else {}
    source_id = str(signed.get("id") or "")
    target_id = str(profile["id"])
    if not source_id or source_id == target_id:
        return profile
    source = profiles.read(source_id) or {}
    if not (signed.get("passkey") or source.get("passkey")):
        return profile
    if not _same_email(source.get("email"), profile.get("email")):
        return profile
    with _LOCK:
        combine_accounts(source_id, target_id, google_profile=profile)
    return profile


def link_passkey_to_google(passkey_id: str, signed_google: dict | None = None) -> str:
    """Combine a passkey account into the Google account signed in on this browser."""
    passkey_id = str(passkey_id or "")
    signed = signed_google if isinstance(signed_google, dict) else {}
    target_id = str(signed.get("id") or "")
    if not passkey_id or not target_id or passkey_id == target_id:
        return ""
    if signed.get("passkey"):
        return ""
    source = profiles.read(passkey_id) or {}
    target = profiles.read(target_id) or {}
    if not source or not target or target.get("passkey"):
        return ""
    if not _same_email(source.get("email"), signed.get("email") or target.get("email")):
        return ""
    with _LOCK:
        combine_accounts(passkey_id, target_id, google_profile=target)
    return target_id
