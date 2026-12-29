"""PayPal Orders v2 checkout without an extra package."""

from __future__ import annotations

import base64
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

LIVE_URL = "https://api-m.paypal.com"
SANDBOX_URL = "https://api-m.sandbox.paypal.com"
WEB_LIVE = "https://www.paypal.com"
WEB_SANDBOX = "https://www.sandbox.paypal.com"
TIMEOUT = 30
USER_AGENT = "TCGCardGrader/1.0"
BRAND_NAME = "The Card Game"
CURRENCY = "USD"
DESCRIPTION_MAX = 127
REFERENCE_MAX = 256
DEFAULT_TOKEN_LIFE = 300
MIN_TOKEN_LIFE = 60
TOKEN_EARLY_SECONDS = 60
CAPTURE_ID_MAX = 80
STATUS_MAX = 30
CATEGORY_MAX = 40
MODE_MAX = 20
SHIPPING_PREFERENCES = ("GET_FROM_FILE", "NO_SHIPPING", "SET_PROVIDED_ADDRESS")
ITEM_CATEGORIES = ("PHYSICAL_GOODS", "DIGITAL_GOODS", "DONATION")
_TOKEN = {"value": "", "expires": 0.0}
_ORDER_ID = re.compile(r"^[A-Za-z0-9_-]{6,80}$")


class PayPalError(Exception):
    """PayPal did not complete the request."""


def client_id() -> str:
    return (os.environ.get("CARDER_PAYPAL_CLIENT_ID")
            or os.environ.get("PAYPAL_CLIENT_ID") or "").strip()


def client_secret() -> str:
    return (os.environ.get("CARDER_PAYPAL_CLIENT_SECRET")
            or os.environ.get("PAYPAL_CLIENT_SECRET") or "").strip()


def configured() -> bool:
    return bool(client_id() and client_secret())


def partner_bn_code() -> str:
    """The PayPal partner attribution ID (BN code) for marketplace payouts."""
    return (os.environ.get("PAYPAL_PARTNER_BN_CODE") or "").strip()


def marketplace_ready() -> bool:
    """True when PayPal can take a card payment and pay a seller: configured.

    A partner BN code is optional. It is sent for attribution when present.
    """
    return configured()


def escrow_enabled() -> bool:
    """True only when PAYPAL_ESCROW asks for delayed disbursement."""
    told = (os.environ.get("PAYPAL_ESCROW") or "").strip().lower()
    return told in ("1", "yes", "true", "on")


def _marketplace_headers(payee_email: str, escrow: bool = False, bn_code: str = "") -> dict:
    """Optional attribution header for an order paid to a seller."""
    if not payee_email:
        return {}
    bn = (bn_code or partner_bn_code()).strip()
    if bn:
        return {"PayPal-Partner-Attribution-Id": bn}
    return {}


def _is_sandbox() -> bool:
    return (os.environ.get("PAYPAL_ENV") or "").strip().lower() == "sandbox"


def api_base() -> str:
    told = (os.environ.get("PAYPAL_API_BASE") or "").strip()
    if told:
        return told.rstrip("/")
    return SANDBOX_URL if _is_sandbox() else LIVE_URL


def web_base() -> str:
    """The PayPal website for direct payment links."""
    if "sandbox" in api_base().lower() or _is_sandbox():
        return WEB_SANDBOX
    return WEB_LIVE


def _direct_pay_params(email: str, amount: str, item_name: str) -> list:
    params = [("cmd", "_xclick"), ("business", email)]
    if item_name:
        params.append(("item_name", str(item_name)[:127]))
    if amount:
        params.append(("amount", amount))
    params.extend([("currency_code", CURRENCY), ("charset", "UTF-8")])
    return params


def sdk_url(client: str = "") -> str:
    """The PayPal JS SDK URL for checkout buttons, Pay Later and card fields."""
    cid = str(client or client_id()).strip()
    if not cid:
        return ""
    params = urllib.parse.urlencode({
        "client-id": cid,
        "currency": CURRENCY,
        "intent": "capture",
        "components": "buttons,messages,funding-eligibility,card-fields",
        "enable-funding": "paylater,card",
    })
    return web_base() + "/sdk/js?" + params


def direct_pay_url(email: str, amount: str = "", item_name: str = "") -> str:
    """A PayPal Buy Now link for a Goods and Services payment to the seller."""
    email = str(email or "").strip()
    amount = str(amount or "").strip()
    if not email:
        return ""
    query = urllib.parse.urlencode(_direct_pay_params(email, amount, str(item_name or "")),
                                   quote_via=urllib.parse.quote)
    return web_base() + "/cgi-bin/webscr?" + query


def _request_headers(token: str, headers: dict | None) -> dict:
    head = {"Accept": "application/json", "User-Agent": USER_AGENT}
    if token:
        head["Authorization"] = "Bearer " + token
    if headers:
        head.update(headers)
    return head


def _request_body(form: dict | None, body: dict | None) -> tuple[bytes | None, str]:
    if form is not None:
        return urllib.parse.urlencode(form).encode("utf-8"), "application/x-www-form-urlencoded"
    if body is not None:
        return json.dumps(body).encode("utf-8"), "application/json"
    return None, ""


def _http_error_detail(exc: urllib.error.HTTPError) -> str:
    try:
        raw = exc.read().decode("utf-8")
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return (parsed.get("message") or parsed.get("error_description")
                    or parsed.get("name") or raw[:240])
    except Exception:
        pass
    return str(exc)


def _request(method: str, url: str, *, token: str = "", form: dict | None = None,
             body: dict | None = None, headers: dict | None = None) -> dict:
    head = _request_headers(token, headers)
    data, content_type = _request_body(form, body)
    if content_type:
        head["Content-Type"] = content_type
    req = urllib.request.Request(url, data=data, method=method, headers=head)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as answer:
            text = answer.read().decode("utf-8") or "{}"
            parsed = json.loads(text)
            return parsed if isinstance(parsed, dict) else {}
    except urllib.error.HTTPError as exc:
        raise PayPalError("PayPal refused the request (%s): %s"
                          % (exc.code, _http_error_detail(exc)))
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise PayPalError("PayPal could not be reached: %s" % exc)


def _remember_token(answer: dict, now: float) -> str:
    value = str(answer.get("access_token") or "")
    if not value:
        raise PayPalError("PayPal did not return an access token")
    try:
        life = int(answer.get("expires_in") or DEFAULT_TOKEN_LIFE)
    except (TypeError, ValueError):
        life = DEFAULT_TOKEN_LIFE
    _TOKEN["value"] = value
    _TOKEN["expires"] = now + max(life, MIN_TOKEN_LIFE)
    return value


def token() -> str:
    """A short-lived OAuth token for the server's PayPal app."""
    now = time.time()
    if _TOKEN["value"] and now < _TOKEN["expires"] - TOKEN_EARLY_SECONDS:
        return _TOKEN["value"]
    if not configured():
        raise PayPalError("PayPal is not set up on this server yet")
    pair = ("%s:%s" % (client_id(), client_secret())).encode("utf-8")
    basic = base64.b64encode(pair).decode("ascii")
    answer = _request(
        "POST",
        api_base() + "/v1/oauth2/token",
        form={"grant_type": "client_credentials"},
        headers={"Authorization": "Basic " + basic},
    )
    return _remember_token(answer, now)


def _order_unit(amount: str, description: str, reference: str,
                payee_email: str, escrow: bool, item_category: str = "") -> dict:
    unit = {
        "reference_id": str(reference or "carder")[:REFERENCE_MAX],
        "description": str(description or BRAND_NAME)[:DESCRIPTION_MAX],
        "amount": {"currency_code": CURRENCY, "value": str(amount)},
    }
    if item_category:
        unit["items"] = [{
            "name": str(description or BRAND_NAME)[:DESCRIPTION_MAX],
            "unit_amount": {"currency_code": CURRENCY, "value": str(amount)},
            "quantity": "1",
            "category": item_category,
        }]
        unit["amount"]["breakdown"] = {
            "item_total": {"currency_code": CURRENCY, "value": str(amount)},
        }
    if payee_email:
        unit["payee"] = {"email_address": payee_email}
        unit["payment_instruction"] = {
            "disbursement_mode": "DELAYED" if escrow else "INSTANT",
        }
    return unit


def _order_body(unit: dict, return_url: str, cancel_url: str,
                shipping_preference: str = "") -> dict:
    context = {
        "brand_name": BRAND_NAME,
        "user_action": "PAY_NOW",
        "return_url": return_url,
        "cancel_url": cancel_url,
    }
    if shipping_preference:
        context["shipping_preference"] = shipping_preference
    return {
        "intent": "CAPTURE",
        "purchase_units": [unit],
        "application_context": context,
    }


def _approval_link(links) -> str:
    approve = ""
    for link in links or []:
        if not isinstance(link, dict) or link.get("rel") not in ("approve", "payer-action"):
            continue
        href = str(link.get("href") or "")
        if link.get("rel") == "approve":
            return href
        approve = href
    return approve


def create_order(amount: str, description: str, reference: str,
                 return_url: str, cancel_url: str, *, payee_email: str = "",
                 escrow: bool = False, partner_bn_code: str = "",
                 shipping_preference: str = "", item_category: str = "") -> dict:
    """Create a PayPal order and return its id and approval link."""
    payee_email = str(payee_email or "").strip()
    pref = str(shipping_preference or "").strip().upper()
    if pref not in SHIPPING_PREFERENCES:
        pref = ""
    category = str(item_category or "").strip().upper()
    if category not in ITEM_CATEGORIES:
        category = ""
    unit = _order_unit(amount, description, reference, payee_email,
                       bool(escrow), category)
    headers = _marketplace_headers(payee_email, bool(escrow), partner_bn_code)
    answer = _request("POST", api_base() + "/v2/checkout/orders",
                      token=token(),
                      body=_order_body(unit, return_url, cancel_url, pref),
                      headers=headers or None)
    order_id = str(answer.get("id") or "")
    approve = _approval_link(answer.get("links"))
    if not order_id or not approve:
        raise PayPalError("PayPal did not return an approval link")
    return {"id": order_id, "approve_url": approve, "status": answer.get("status") or "CREATED"}


def capture_order(order_id: str, *, payee_email: str = "", escrow: bool = False,
                  partner_bn_code: str = "") -> dict:
    """Capture an approved order; the caller checks that its status is COMPLETED."""
    order_id = str(order_id or "")
    if not _ORDER_ID.match(order_id):
        raise PayPalError("bad PayPal order id")
    headers = _marketplace_headers(str(payee_email or "").strip(), bool(escrow),
                                   partner_bn_code)
    url = api_base() + "/v2/checkout/orders/%s/capture" % urllib.parse.quote(order_id)
    return _request("POST", url, token=token(), body={}, headers=headers or None)


def _dict_at(seq, index: int = 0) -> dict:
    if isinstance(seq, list) and len(seq) > index and isinstance(seq[index], dict):
        return seq[index]
    return {}


def _capture_record(captured: dict) -> tuple[dict, dict]:
    unit = _dict_at(captured.get("purchase_units"))
    payments = unit.get("payments") if isinstance(unit.get("payments"), dict) else {}
    capture = _dict_at(payments.get("captures"))
    instruction = unit.get("payment_instruction") if isinstance(unit.get("payment_instruction"), dict) else {}
    return capture, instruction


def _protection(capture: dict) -> dict:
    protection = capture.get("seller_protection") if isinstance(capture.get("seller_protection"), dict) else {}
    categories = protection.get("dispute_categories")
    categories = categories if isinstance(categories, list) else []
    return {
        "status": str(protection.get("status") or "").upper()[:STATUS_MAX],
        "dispute_categories": [str(item)[:CATEGORY_MAX] for item in categories[:10]],
    }


def capture_details(captured: dict) -> dict:
    """Pull the capture id, seller protection and disbursement mode from a capture."""
    captured = captured if isinstance(captured, dict) else {}
    capture, instruction = _capture_record(captured)
    mode = capture.get("disbursement_mode") or instruction.get("disbursement_mode") or ""
    return {
        "capture_id": str(capture.get("id") or "")[:CAPTURE_ID_MAX],
        "status": str(capture.get("status") or captured.get("status") or "").upper()[:STATUS_MAX],
        "seller_protection": _protection(capture),
        "disbursement_mode": str(mode)[:MODE_MAX].upper(),
    }


def release_funds(capture_id: str, *, partner_bn_code: str = "") -> dict:
    """Release held money for one PayPal capture to its seller."""
    capture_id = str(capture_id or "").strip()
    if not _ORDER_ID.match(capture_id):
        raise PayPalError("bad PayPal capture id")
    headers = {}
    bn = ((partner_bn_code or "").strip()
          or (os.environ.get("PAYPAL_PARTNER_BN_CODE") or "").strip())
    if bn:
        headers["PayPal-Partner-Attribution-Id"] = bn
    answer = _request(
        "POST",
        api_base() + "/v1/payments/referenced-payouts-items",
        token=token(),
        body={"reference_id": capture_id, "reference_type": "TRANSACTION_ID"},
        headers=headers or None,
    )
    if not isinstance(answer, dict):
        raise PayPalError("PayPal did not return the release result")
    return answer
