"""Persona identity checks with a government ID and a selfie.

A signed-in member opens a Persona hosted flow. Persona takes a picture of
the front and back of a government ID (such as a driver license) and a selfie,
then asks the member to match the face to the ID. Persona sends the result to
our webhook at /webhooks/persona. We keep only the status and the inquiry id,
never the ID pictures or the selfie.

Server-only settings in site.env:
  PERSONA_TEMPLATE_ID     the inquiry template id (itmpl_...)
  PERSONA_WEBHOOK_SECRET  the webhook secret from the Persona dashboard
  PERSONA_API_KEY         optional, only to read the result when the member comes back
  PERSONA_VERSION         optional API version header (default 2023-01-05)
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from . import accounts, profiles

_LOCK = threading.Lock()
API_BASE = "https://api.withpersona.com/api/v1"
HOSTED_URL = "https://inquiry.withpersona.com/verify"
API_VERSION = "2023-01-05"
TIMEOUT = 15
STAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
STATUSES = ("pending", "verified", "rejected")
STATUS_MAP = {
    "created": "pending",
    "pending": "pending",
    "completed": "pending",
    "needs_review": "pending",
    "approved": "verified",
    "declined": "rejected",
    "failed": "rejected",
    "expired": "rejected",
}


def template_id() -> str:
    return (os.environ.get("PERSONA_TEMPLATE_ID") or "").strip()


def webhook_secret() -> str:
    return (os.environ.get("PERSONA_WEBHOOK_SECRET") or "").strip()


def api_key() -> str:
    return (os.environ.get("PERSONA_API_KEY") or "").strip()


def configured() -> bool:
    """True when a Persona inquiry template is set, so members can start a check."""
    return bool(template_id())


def webhook_ready() -> bool:
    return bool(webhook_secret())


def folder() -> Path:
    path = accounts.root() / "persona"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _record_path(key: str) -> Path:
    return folder() / (key + ".json")


def _clean(value, limit: int = 120) -> str:
    return " ".join(str(value or "").split())[:limit]


def _stamp() -> str:
    return time.strftime(STAMP_FORMAT, time.gmtime())


def _raw(key: str) -> dict:
    if not profiles.valid_key(str(key or "")):
        return {}
    try:
        data = json.loads(_record_path(key).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(key: str, data: dict) -> None:
    target = _record_path(key)
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(target.name + ".tmp")
    temp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(temp, target)


def _empty_view() -> dict:
    return {
        "status": "",
        "raw_status": "",
        "inquiry_id": "",
        "started_at": "",
        "updated_at": "",
        "note": "",
    }


def _view(raw: dict) -> dict:
    out = _empty_view()
    status = str(raw.get("status") or "")
    out["status"] = status if status in STATUSES else ""
    out["raw_status"] = _clean(raw.get("raw_status"), 40)
    out["inquiry_id"] = _clean(raw.get("inquiry_id"), 80)
    out["started_at"] = _clean(raw.get("started_at"), 40)
    out["updated_at"] = _clean(raw.get("updated_at"), 40)
    out["note"] = _clean(raw.get("note"), 200)
    return out


def get(user_id) -> dict:
    key = profiles.key(str(user_id or ""))
    return _view(_raw(key))


def get_by_key(user_key: str) -> dict:
    return _view(_raw(user_key))


def start_url(reference_key: str, redirect_uri: str) -> str:
    """Hosted Persona flow link for one member. Uses the template and reference id."""
    params = {
        "inquiry-template-id": template_id(),
        "reference-id": reference_key,
    }
    if redirect_uri:
        params["redirect-uri"] = redirect_uri
    return HOSTED_URL + "?" + urllib.parse.urlencode(params, quote_via=urllib.parse.quote)


def start(user_id, redirect_uri: str) -> str:
    """Mark a Persona check as pending and return the hosted flow link."""
    key = profiles.key(str(user_id or ""))
    if not profiles.valid_key(key):
        raise ValueError("sign in before starting a Persona check")
    if not configured():
        raise ValueError("Persona is not set up yet")
    with _LOCK:
        raw = _raw(key)
        now = _stamp()
        record = {
            "status": "pending",
            "raw_status": "created",
            "inquiry_id": "",
            "started_at": now,
            "updated_at": now,
            "note": raw.get("note") or "",
        }
        _write(key, record)
    return start_url(key, redirect_uri)


def _apply(key: str, status: str, inquiry_id: str = "", note=None) -> dict | None:
    """Update a saved check from a Persona result. Requires an earlier start record."""
    raw_status = str(status or "").strip().lower()
    mapped = STATUS_MAP.get(raw_status)
    if not mapped:
        return None
    with _LOCK:
        raw = _raw(key)
        if not raw or not raw.get("started_at"):
            return None
        raw["status"] = mapped
        raw["raw_status"] = raw_status
        if inquiry_id:
            raw["inquiry_id"] = _clean(inquiry_id, 80)
        if note is not None:
            raw["note"] = _clean(note, 200)
        raw["updated_at"] = _stamp()
        _write(key, raw)
        return _view(raw)


def verify_signature(header: str, body: bytes, secret: str) -> bool:
    """Check the Persona-Signature header against the raw request body."""
    if not header or not secret:
        return False
    text = body.decode("utf-8", errors="replace") if isinstance(body, bytes) else str(body or "")
    for pair in str(header).split():
        parts = {}
        for item in pair.split(","):
            if "=" in item:
                name, _, value = item.partition("=")
                parts[name.strip()] = value.strip()
        t, v1 = parts.get("t"), parts.get("v1")
        if not t or not v1:
            continue
        digest = hmac.new(secret.encode("utf-8"), (t + "." + text).encode("utf-8"),
                          hashlib.sha256).hexdigest()
        if hmac.compare_digest(v1, digest):
            return True
    return False


def handle_event(payload) -> dict | None:
    """Apply one Persona webhook event. Unknown or unstarted checks are ignored."""
    if not isinstance(payload, dict):
        return None
    data = payload.get("data")
    if not isinstance(data, dict):
        return None
    attrs = data.get("attributes") if isinstance(data.get("attributes"), dict) else {}
    event_name = str(attrs.get("name") or "")
    if event_name and not event_name.startswith("inquiry."):
        return None
    body = attrs.get("payload") if isinstance(attrs.get("payload"), dict) else {}
    inquiry = body.get("data") if isinstance(body.get("data"), dict) else {}
    iattrs = inquiry.get("attributes") if isinstance(inquiry.get("attributes"), dict) else {}
    reference = str(iattrs.get("reference-id") or "")
    status = str(iattrs.get("status") or "")
    if not profiles.valid_key(reference) or not status:
        return None
    return _apply(reference, status, str(inquiry.get("id") or ""), iattrs.get("note"))


def _api_get(path: str):
    key = api_key()
    if not key:
        return None
    url = API_BASE + path
    request = urllib.request.Request(url, method="GET", headers={
        "Authorization": "Bearer " + key,
        "Persona-Version": (os.environ.get("PERSONA_VERSION") or API_VERSION).strip(),
        "Accept": "application/json",
    })
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as answer:
            return json.loads(answer.read().decode("utf-8"))
    except (urllib.error.HTTPError, urllib.error.URLError, ValueError, OSError):
        return None


def refresh_inquiry(user_id, inquiry_id: str) -> dict | None:
    """Read one inquiry from the Persona API on return, when an API key is set."""
    if not api_key() or not inquiry_id or not str(inquiry_id).startswith("inq_"):
        return None
    key = profiles.key(str(user_id or ""))
    if not profiles.valid_key(key):
        return None
    quoted = urllib.parse.quote(str(inquiry_id), safe="")
    answer = _api_get("/inquiries/" + quoted)
    if not isinstance(answer, dict):
        return None
    inquiry = answer.get("data") if isinstance(answer.get("data"), dict) else {}
    iattrs = inquiry.get("attributes") if isinstance(inquiry.get("attributes"), dict) else {}
    reference = str(iattrs.get("reference-id") or "")
    status = str(iattrs.get("status") or "")
    if reference != key or not status:
        return None
    return _apply(key, status, str(inquiry.get("id") or inquiry_id), iattrs.get("note"))


def list_records() -> list:
    """Every Persona check, newest first, for the owner page."""
    rows = []
    for target in folder().glob("*.json"):
        key = target.stem
        if not profiles.valid_key(key):
            continue
        raw = _raw(key)
        if not raw:
            continue
        view = _view(raw)
        if not view["status"]:
            continue
        profile = profiles.read_by_key(key) or {}
        view["key"] = key
        view["name"] = _clean(profile.get("name"), 80)
        view["email"] = _clean(profile.get("email"), 120)
        rows.append(view)
    rows.sort(key=lambda row: row.get("updated_at") or "", reverse=True)
    return rows
