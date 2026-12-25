"""Phone push alerts for the owner and signed-in members (Web Push).

A signed-in member opens /alerts on the phone and turns alerts on. The phone
gives a push subscription and the site keeps it under ``data/alerts`` with the
account key. Each notification can carry a title, a body, a link and an image
of the card. Owner alerts (license checks, card price mismatches, sales) go to
the owner phones. Member alerts (sale of your card, a wanted card for sale) go
to that member's phones.

Settings in ``site.env``:
  CARDER_VAPID_PUBLIC_KEY   public key (base64url), also given to the phone
  CARDER_VAPID_PRIVATE_KEY  path of the private key PEM file, or the PEM text
  CARDER_VAPID_SUBJECT      mailto: address for the push service
"""

from __future__ import annotations

import hashlib
import json
import os
import time

from . import accounts

MAX_SUBSCRIPTIONS = 20
MAX_ENDPOINT = 600
_LOCK_KEY = hashlib.sha256(b"carder-owner-push").hexdigest()[:32]
STAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def _env(name: str) -> str:
    return os.environ.get(name, "").strip()


def public_key() -> str:
    return _env("CARDER_VAPID_PUBLIC_KEY")


def private_key() -> str:
    return _env("CARDER_VAPID_PRIVATE_KEY")


def subject() -> str:
    return _env("CARDER_VAPID_SUBJECT") or "mailto:baboonxiv@gmail.com"


def configured() -> bool:
    """True when the server has a VAPID key pair for phone push."""
    return bool(public_key() and private_key())


def _path():
    folder = accounts.root() / "alerts"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / "push_subscriptions.json"


def _clean_row(item) -> dict | None:
    if not isinstance(item, dict):
        return None
    endpoint = str(item.get("endpoint") or "").strip()[:MAX_ENDPOINT]
    keys = item.get("keys") if isinstance(item.get("keys"), dict) else {}
    p256dh = str(keys.get("p256dh") or "").strip()[:200]
    auth = str(keys.get("auth") or "").strip()[:100]
    if not endpoint.startswith("https://") or not p256dh or not auth:
        return None
    row = {"endpoint": endpoint, "keys": {"p256dh": p256dh, "auth": auth}}
    added = str(item.get("added") or "").strip()[:40]
    if added:
        row["added"] = added
    key = str(item.get("key") or "").strip()[:64]
    if key:
        row["key"] = key
    return row


def subscriptions(user_key=None) -> list:
    """Saved phone subscriptions: every phone, or the phones of one account."""
    try:
        data = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    rows = []
    for item in data if isinstance(data, list) else []:
        row = _clean_row(item)
        if not row:
            continue
        if user_key is not None and str(row.get("key") or "") != str(user_key or ""):
            continue
        rows.append(row)
    return rows


def owner_keys() -> set:
    """Profile keys of the owner addresses."""
    from . import notify, profiles
    emails = {str(email).strip().lower() for email in notify.OWNER_EMAILS}
    keys = set()
    try:
        for profile in profiles.list_profiles():
            key = str(profile.get("key") or "")
            if not key and profile.get("id"):
                key = profiles.key(profile["id"])
            if key and str(profile.get("email") or "").strip().lower() in emails:
                keys.add(key)
    except Exception:
        pass
    return keys


def _save(rows) -> None:
    target = _path()
    clean = [row for row in (_clean_row(item) for item in rows) if row]
    temp = target.with_name(target.name + ".%d.tmp" % os.getpid())
    temp.write_text(json.dumps(clean, indent=2), encoding="utf-8")
    os.replace(temp, target)


def clean_subscription(data) -> dict | None:
    """One phone push subscription as stored, or None when it is not valid."""
    return _clean_row(data)


def add_subscription(data, user_key: str = "") -> dict | None:
    """Save the push subscription of one phone. The same phone replaces its old row."""
    sub = clean_subscription(data)
    if not sub:
        return None
    sub["added"] = time.strftime(STAMP_FORMAT, time.gmtime())
    if str(user_key or "").strip():
        sub["key"] = str(user_key).strip()[:64]
    with accounts._user_lock(_LOCK_KEY):
        rows = [row for row in subscriptions() if row["endpoint"] != sub["endpoint"]]
        rows.append(sub)
        if len(rows) > MAX_SUBSCRIPTIONS:
            rows = rows[-MAX_SUBSCRIPTIONS:]
        _save(rows)
    return sub


def remove_subscription(endpoint, user_key=None) -> bool:
    """Forget the push subscription of one phone (only its own account when given)."""
    endpoint = str(endpoint or "").strip()[:MAX_ENDPOINT]
    if not endpoint:
        return False
    with accounts._user_lock(_LOCK_KEY):
        rows = subscriptions()
        kept = []
        removed = False
        for row in rows:
            if row["endpoint"] == endpoint and (user_key is None
                                               or str(row.get("key") or "") == str(user_key)):
                removed = True
                continue
            kept.append(row)
        if not removed:
            return False
        _save(kept)
    return True


def _send_one(sub: dict, payload: str, timeout: int = 10) -> None:
    """Send one Web Push message to one phone. Raises on failure."""
    from pywebpush import webpush
    webpush(subscription_info=sub, data=payload, vapid_private_key=private_key(),
            vapid_claims={"sub": subject()}, timeout=timeout, ttl=3600)


def _gone(exc) -> bool:
    """True when the push service says that subscription no longer exists."""
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    if status is None:
        status = getattr(response, "status", None)
    return status in (404, 410)


def _send_rows(rows, title, body, url, image, tag, timeout=10) -> int:
    """Send one notification to the given phones. Returns how many took it."""
    if not configured() or not rows:
        return 0
    data = {
        "title": " ".join(str(title or "").split())[:120],
        "body": " ".join(str(body or "").split())[:240],
        "url": str(url or "/")[:300],
        "tag": tag,
    }
    if image:
        data["image"] = str(image)[:600]
    payload = json.dumps(data)
    sent = 0
    gone = []
    for row in rows:
        try:
            _send_one(row, payload, timeout=timeout)
            sent += 1
        except Exception as exc:
            if _gone(exc):
                gone.append(row["endpoint"])
    if gone:
        with accounts._user_lock(_LOCK_KEY):
            kept = [row for row in subscriptions() if row["endpoint"] not in gone]
            _save(kept)
    return sent


def send_owner_push(title, body="", url="/id-checks", timeout=10, image="") -> int:
    """Send one notification to every owner phone. Returns how many phones took it."""
    owners = owner_keys()
    rows = [row for row in subscriptions()
            if not row.get("key") or row["key"] in owners]
    return _send_rows(rows, title, body, url, image, "cg-owner-alert", timeout=timeout)


def send_user_push(user_key, title, body="", url="/", image="", tag="cg-alert",
                   timeout=10) -> int:
    """Send one notification to the phones of one account (owner phones include old rows)."""
    user_key = str(user_key or "").strip()
    if not user_key:
        return 0
    if user_key in owner_keys():
        rows = [row for row in subscriptions()
                if row.get("key") == user_key or not row.get("key")]
    else:
        rows = subscriptions(user_key)
    return _send_rows(rows, title, body, url, image, tag, timeout=timeout)
