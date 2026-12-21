"""Store banners: one store name with invitation-only seats."""

from __future__ import annotations

import json
import os
import re
import secrets
import threading
import time
from pathlib import Path

from . import accounts, usage

NAME_MAX = 60            # characters in a store or seat name
NAME_MIN = 2             # characters in a store name
SEAT_LIMIT = 100         # seats in one store, head included
HEAD_KEY_CHARS = 32      # hash characters in an account or usage key
EMAIL_CHARS = 120        # characters in a seat mail address
_HEX = "0123456789abcdef"
_INVITE_RE = re.compile(r"[A-Za-z0-9_-]{12,64}")
_KEY_RE = re.compile(r"[0-9a-f]{16,32}")
# Serialises read-modify-write of every store file across worker threads.
_LOCK = threading.Lock()


def folder() -> Path:
    path = accounts.root() / "stores"
    path.mkdir(parents=True, exist_ok=True)
    return path


def valid_key(store_key: str) -> bool:
    return bool(_KEY_RE.fullmatch(str(store_key or "")))


def invite_ok(token: str) -> bool:
    return bool(_INVITE_RE.fullmatch(str(token or "")))


def _hash_ok(value, length: int = HEAD_KEY_CHARS) -> bool:
    text = str(value or "")
    return len(text) == length and all(ch in _HEX for ch in text)


def _clean(text, limit: int) -> str:
    """One line of printable text: single spaces, length limit."""
    raw = "".join(ch if ch >= " " else " " for ch in str(text or ""))
    return " ".join(raw.split())[:limit]


def _now_text() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _path(store_key: str) -> Path:
    return folder() / (store_key + ".json")


def _write(store: dict) -> dict:
    """Atomically write one store file."""
    target = _path(store["key"])
    temp = target.with_name(target.name + ".%d.%d.tmp" % (os.getpid(), threading.get_ident()))
    temp.write_text(json.dumps(store, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(temp, target)
    return store


def _clean_seat(raw: dict, head: str) -> dict | None:
    seat_key = str(raw.get("key") or "")
    usage_key = str(raw.get("usage") or "")
    if not _hash_ok(seat_key) or not _hash_ok(usage_key):
        return None
    role = "head" if seat_key == head else "seat"
    active = raw.get("status") == "active" or role == "head"
    return {
        "key": seat_key,
        "usage": usage_key,
        "name": _clean(raw.get("name"), NAME_MAX) or "Seat",
        "email": _clean(raw.get("email"), EMAIL_CHARS),
        "role": role,
        "status": "active" if active else "pending",
        "requested": str(raw.get("requested") or ""),
        "approved": str(raw.get("approved") or ""),
    }


def _clean_seats(raw_seats, head: str) -> list[dict]:
    seats = []
    seen = set()
    for raw in raw_seats if isinstance(raw_seats, list) else []:
        if not isinstance(raw, dict):
            continue
        seat = _clean_seat(raw, head)
        if not seat or seat["key"] in seen:
            continue
        seen.add(seat["key"])
        seats.append(seat)
    return seats


def _clean_store(data) -> dict | None:
    if not isinstance(data, dict):
        return None
    key = str(data.get("key") or "")
    invite = str(data.get("invite") or "")
    head = str(data.get("head") or "")
    if not valid_key(key) or not invite_ok(invite) or not _hash_ok(head):
        return None
    seats = _clean_seats(data.get("seats"), head)
    if not any(seat["role"] == "head" for seat in seats):
        return None
    return {
        "key": key,
        "name": _clean(data.get("name"), NAME_MAX) or "Store",
        "invite": invite,
        "head": head,
        "head_name": _clean(data.get("head_name"), NAME_MAX) or "Head",
        "created": str(data.get("created") or ""),
        "seats": seats,
    }


def get(store_key: str) -> dict | None:
    """One store by key, or None."""
    key = str(store_key or "")
    if not valid_key(key):
        return None
    try:
        data = json.loads(_path(key).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return _clean_store(data)


def list_stores() -> list:
    rows = []
    for target in sorted(folder().glob("*.json")):
        store = get(target.stem)
        if store:
            rows.append(store)
    return rows


def find_by_invite(token: str) -> dict | None:
    """Store whose invite link holds this token, or None."""
    token = str(token or "")
    if not invite_ok(token):
        return None
    for store in list_stores():
        if secrets.compare_digest(str(store.get("invite") or ""), token):
            return store
    return None


def seat_of(store: dict, user_key: str) -> dict | None:
    """The seat of one account key in a store, or None."""
    for seat in (store or {}).get("seats") or []:
        if seat.get("key") == str(user_key or ""):
            return seat
    return None


def find_for_key(user_key: str) -> tuple:
    """(store, seat) for one account key, or (None, None)."""
    user_key = str(user_key or "")
    if not _hash_ok(user_key):
        return None, None
    for store in list_stores():
        seat = seat_of(store, user_key)
        if seat:
            return store, seat
    return None, None


def find_seat(seat_key: str) -> tuple:
    """(store, seat) for one active seat key, or (None, None)."""
    store, seat = find_for_key(seat_key)
    if store and seat and seat.get("status") == "active":
        return store, seat
    return None, None


def _seat_record(user: dict, status: str = "pending") -> dict:
    user_key = accounts.key(user.get("id"))
    email = _clean(user.get("email"), EMAIL_CHARS)
    return {
        "key": user_key,
        "usage": usage.key(user.get("id")),
        "name": _clean(user.get("name") or email, NAME_MAX) or "Seat",
        "email": email,
        "role": "seat",
        "status": status,
        "requested": _now_text(),
        "approved": _now_text() if status == "active" else "",
    }


def _new_store(user: dict, name: str) -> dict:
    user_key = accounts.key(user["id"])
    head_seat = _seat_record(user, "active")
    head_seat["role"] = "head"
    return {
        "key": secrets.token_hex(8),
        "name": name,
        "invite": secrets.token_urlsafe(12),
        "head": user_key,
        "head_name": head_seat["name"],
        "created": _now_text(),
        "seats": [head_seat],
    }


def create(user: dict, name) -> dict:
    """Make a new store with its head as the first active seat."""
    if not (isinstance(user, dict) and user.get("id")):
        raise ValueError("sign in to make a store banner")
    name = _clean(name, NAME_MAX)
    if len(name) < NAME_MIN:
        raise ValueError("type the store name (at least %d characters)" % NAME_MIN)
    user_key = accounts.key(user["id"])
    with _LOCK:
        store, _ = find_for_key(user_key)
        if store:
            raise ValueError("this Google account is already in the store %s" % store["name"])
        return _write(_new_store(user, name))


def request_join(store_key: str, user: dict) -> tuple:
    """Ask for a seat in a store. Returns (store, seat); asking twice is safe."""
    if not (isinstance(user, dict) and user.get("id")):
        raise ValueError("sign in to ask for a seat")
    with _LOCK:
        store = get(store_key)
        if not store:
            raise ValueError("store not found")
        other, existing = find_for_key(accounts.key(user["id"]))
        if existing:
            if other["key"] == store["key"]:
                return other, existing
            raise ValueError("this Google account is already in the store %s" % other["name"])
        if len(store["seats"]) >= SEAT_LIMIT:
            raise ValueError("this store has no open seat right now")
        seat = _seat_record(user, "pending")
        store["seats"].append(seat)
        _write(store)
        return store, seat


def _head_store(store_key: str, head_key: str) -> dict:
    store = get(store_key)
    if not store:
        raise ValueError("store not found")
    if not head_key or store.get("head") != head_key:
        raise PermissionError("only the head of the store can do that")
    return store


def _drop_seat(store: dict, seat_key) -> dict:
    store["seats"] = [item for item in store["seats"] if item.get("key") != seat_key]
    return _write(store)


def approve(store_key: str, head_key: str, seat_key: str) -> dict:
    """The head approves one request: the person becomes an active seat."""
    with _LOCK:
        store = _head_store(store_key, head_key)
        seat = seat_of(store, seat_key)
        if not seat:
            raise ValueError("seat not found")
        if seat.get("status") != "active":
            seat["status"] = "active"
            seat["approved"] = _now_text()
            _write(store)
        return store


def _removable_seat(store: dict, seat_key: str) -> dict:
    seat = seat_of(store, seat_key)
    if not seat:
        raise ValueError("seat not found")
    if seat.get("role") == "head" or seat.get("key") == store.get("head"):
        raise ValueError("the head of the store stays")
    return seat


def decline(store_key: str, head_key: str, seat_key: str) -> dict:
    """The head turns down one pending request for a seat."""
    with _LOCK:
        store = _head_store(store_key, head_key)
        seat = _removable_seat(store, seat_key)
        if seat.get("status") == "pending":
            return _drop_seat(store, seat_key)
        return store


def remove(store_key: str, head_key: str, seat_key: str) -> dict:
    """The head takes an active seat out of the store."""
    with _LOCK:
        store = _head_store(store_key, head_key)
        seat = _removable_seat(store, seat_key)
        return _drop_seat(store, seat["key"])


def leave(store_key: str, user_key: str) -> dict:
    """A person withdraws a pending request, or a seat leaves the store."""
    with _LOCK:
        store = get(store_key)
        if not store:
            raise ValueError("store not found")
        seat = _removable_seat(store, user_key)
        return _drop_seat(store, seat["key"])
