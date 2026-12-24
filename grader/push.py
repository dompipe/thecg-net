"""Phone push alerts for the owner account (Web Push for the phone web app).

The owner opens /alerts on the phone and turns alerts on. The phone gives a
push subscription and the site keeps it under ``data/alerts``. When something
needs the owner, for example a new license check, the site sends a Web Push
message. It arrives as a normal Android notification and a tap opens the page
for that check.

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
    return row


def subscriptions() -> list:
    """Every saved phone subscription."""
    try:
        data = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    rows = []
    for item in data if isinstance(data, list) else []:
        row = _clean_row(item)
        if row:
            rows.append(row)
    return rows


def _save(rows) -> None:
    target = _path()
    clean = [row for row in (_clean_row(item) for item in rows) if row]
    temp = target.with_name(target.name + ".%d.tmp" % os.getpid())
    temp.write_text(json.dumps(clean, indent=2), encoding="utf-8")
    os.replace(temp, target)


def clean_subscription(data) -> dict | None:
    """One phone push subscription as stored, or None when it is not valid."""
    return _clean_row(data)


def add_subscription(data) -> dict | None:
    """Save the push subscription of one phone. The same phone replaces its old row."""
    sub = clean_subscription(data)
    if not sub:
        return None
    sub["added"] = time.strftime(STAMP_FORMAT, time.gmtime())
    with accounts._user_lock(_LOCK_KEY):
        rows = [row for row in subscriptions() if row["endpoint"] != sub["endpoint"]]
        rows.append(sub)
        if len(rows) > MAX_SUBSCRIPTIONS:
            rows = rows[-MAX_SUBSCRIPTIONS:]
        _save(rows)
    return sub


def remove_subscription(endpoint) -> bool:
    """Forget the push subscription of one phone."""
    endpoint = str(endpoint or "").strip()[:MAX_ENDPOINT]
    if not endpoint:
        return False
    with accounts._user_lock(_LOCK_KEY):
        rows = subscriptions()
        kept = [row for row in rows if row["endpoint"] != endpoint]
        if len(kept) == len(rows):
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


def send_owner_push(title, body="", url="/id-checks", timeout=10) -> int:
    """Send one notification to every saved phone. Returns how many phones took it."""
    if not configured():
        return 0
    rows = subscriptions()
    if not rows:
        return 0
    payload = json.dumps({
        "title": " ".join(str(title or "").split())[:120],
        "body": " ".join(str(body or "").split())[:240],
        "url": str(url or "/id-checks")[:300],
        "tag": "cg-owner-alert",
    })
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
