"""PayPal partner onboarding for sellers.

Each seller connects a PayPal business account through a Partner Referrals
link. On return, the site saves the merchant ID and checks the merchant
integration record. A seller can take card payments only when PayPal reports
that payments are receivable, the email is confirmed and the required
third-party permissions are granted.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

from . import accounts, paypal, profiles

FEATURES = ("PAYMENT", "REFUND", "DELAY_FUNDS_DISBURSEMENT")
PRODUCTS = ("PPCP",)
STAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
MERCHANT_ID_MAX = 80
_STATUS_FLAGS = ("accountStatus", "permissionsGranted", "isEmailConfirmed",
                 "consentStatus", "riskStatus")


def _folder() -> Path:
    path = accounts.root() / "seller_onboarding"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _path(key: str) -> Path:
    return _folder() / (str(key) + ".json")


def _write(key: str, data: dict) -> dict:
    target = _path(key)
    temp = target.with_name(target.name + ".tmp")
    temp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(temp, target)
    return data


def _stamp() -> str:
    return time.strftime(STAMP_FORMAT, time.gmtime())


def _clean(text, limit: int) -> str:
    return " ".join(str(text or "").split())[:limit]


def read(key: str) -> dict:
    """The saved onboarding record of one seller, or an empty dict."""
    if not profiles.valid_key(str(key or "")):
        return {}
    try:
        data = json.loads(_path(key).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def seller_ready(key: str) -> bool:
    """True when this seller passed the PayPal merchant checks."""
    record = read(key)
    return bool(record.get("merchant_id") and record.get("ready") is True)


def public_view(key: str) -> dict:
    """Fields for the seller payout panel on the Trade page."""
    record = read(key) if key else {}
    connected = bool(record.get("merchant_id"))
    ready = bool(connected and record.get("ready") is True)
    return {
        "connected": connected,
        "ready": ready,
        "merchant_id": str(record.get("merchant_id") or ""),
        "label": ("PayPal payouts verified" if ready
                  else "PayPal connected. Check again." if connected
                  else "PayPal not connected"),
        "detail": ("PayPal verified this account for card payouts."
                   if ready else
                   "PayPal returned this account. Run the check to confirm payouts."
                   if connected else
                   "Connect your PayPal business account for held card payments."),
        "checks": record.get("checks") if isinstance(record.get("checks"), dict) else {},
        "checked_at": str(record.get("checked_at") or ""),
    }


def start_onboarding(key: str, return_url: str) -> dict:
    """Create a one-use partner referral link and save the pending record."""
    if not profiles.valid_key(str(key or "")):
        raise ValueError("bad seller key")
    if not paypal.partner_onboarding_configured():
        raise paypal.PayPalError("PayPal partner onboarding is not set up on this server yet")
    answer = paypal.create_partner_referral(
        str(key), return_url, partner_bn_code=paypal.partner_bn_code())
    old = read(key)
    record = dict(old)
    record.update({
        "tracking_id": str(key),
        "return_url": str(return_url),
        "started_at": _stamp(),
        "status": "pending",
        "updated_at": _stamp(),
        # A new referral does not keep verification from an older account.
        "merchant_id": "",
        "ready": False,
        "checks": {},
    })
    _write(key, record)
    return answer


def handle_return(key: str, args) -> dict:
    """Save the merchant ID and flags PayPal sends to the return URL."""
    if not profiles.valid_key(str(key or "")):
        raise ValueError("bad seller key")
    params = args if hasattr(args, "get") else {}
    record = read(key)
    tracking = _clean(params.get("merchantId"), 128)
    if tracking and tracking != str(key):
        raise ValueError("tracking id does not match")
    old_merchant = str(record.get("merchant_id") or "")
    merchant_id = _clean(params.get("merchantIdInPayPal"), MERCHANT_ID_MAX)
    if merchant_id:
        record["merchant_id"] = merchant_id
    record["tracking_id"] = str(key)
    record["returned_at"] = _stamp()
    record["updated_at"] = _stamp()
    for flag in _STATUS_FLAGS:
        if params.get(flag) not in (None, ""):
            record[flag] = _clean(params.get(flag), 80)
    record["status"] = "connected" if record.get("merchant_id") else "pending"
    # A prior verification belongs to the prior merchant ID.
    if merchant_id and (merchant_id != old_merchant
                        or record.get("verified_merchant_id") != merchant_id):
        record["ready"] = False
        record["checks"] = {}
    _write(key, record)
    return record


def _scopes_from(answer: dict) -> list[str]:
    scopes = []
    integrations = answer.get("oauth_integrations")
    if not isinstance(integrations, list):
        return scopes
    for integration in integrations:
        if not isinstance(integration, dict):
            continue
        third_party = integration.get("oauth_third_party")
        if not isinstance(third_party, list):
            continue
        for entry in third_party:
            if not isinstance(entry, dict):
                continue
            raw = entry.get("scopes")
            if isinstance(raw, list):
                scopes.extend(str(scope) for scope in raw if scope)
    return scopes


def _checks_from(answer: dict) -> dict:
    scopes = _scopes_from(answer)
    text = " ".join(scopes).lower()
    return {
        "payments_receivable": answer.get("payments_receivable") is True,
        "primary_email_confirmed": answer.get("primary_email_confirmed") is True,
        "oauth_third_party": bool(scopes),
        "permission_payment": ("realtimepayment" in text
                               or "payments/payment" in text
                               or "authcapture" in text),
        "permission_refund": "payments/refund" in text,
        "permission_delayed_disbursement": "delay-funds-disbursement" in text,
        "scopes": scopes,
    }


def verify(key: str, fetch=None) -> dict:
    """Ask PayPal for the merchant integration record and save the result."""
    if not profiles.valid_key(str(key or "")):
        raise ValueError("bad seller key")
    record = read(key)
    merchant_id = str(record.get("merchant_id") or "").strip()
    if not merchant_id:
        raise ValueError("seller has not connected PayPal yet")
    partner_id = paypal.partner_merchant_id()
    if not partner_id:
        raise paypal.PayPalError("PAYPAL_PARTNER_MERCHANT_ID is not set")
    lookup = fetch or paypal.get_merchant_integration
    answer = lookup(partner_id, merchant_id)
    answer = answer if isinstance(answer, dict) else {}
    checks = _checks_from(answer)
    ready = bool(checks["payments_receivable"]
                 and checks["primary_email_confirmed"]
                 and checks["oauth_third_party"]
                 and checks["permission_payment"]
                 and checks["permission_refund"]
                 and checks["permission_delayed_disbursement"])
    record.update({
        "merchant_id": merchant_id,
        "verified_merchant_id": merchant_id,
        "checks": checks,
        "ready": ready,
        "status": "ready" if ready else "not_ready",
        "checked_at": _stamp(),
        "updated_at": _stamp(),
    })
    _write(key, record)
    return record
