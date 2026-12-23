"""Check a license address against US national address records.

USPS is the national address source: the Addresses API v3 returns the
standardized address and DPVConfirmation. A DPV value of Y, D or S means
USPS delivers to that exact address. USPS needs an app key and a signed
Addresses API license. While USPS is not set up (or does not answer), the
free US Census Geocoder checks the address against the Census address
records instead.

Only the typed street, city, state and ZIP go to that service. The license
pictures never leave this server. Every check result is one small dict:

    {"checked": bool, "matched": bool, "source": "USPS" | "US Census",
     "standardized": str, "note": str, "at": UTC stamp}
"""

from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

USPS_DEFAULT_BASE = "https://apis.usps.com"
CENSUS_URL = "https://geocoding.geo.census.gov/geocoder/locations/address"
TIMEOUT = 6
STAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
_LOCK = threading.Lock()
_TOKEN = {"value": "", "until": 0.0}


def _stamp() -> str:
    return time.strftime(STAMP_FORMAT, time.gmtime())


def _usps_base() -> str:
    return ((os.environ.get("USPS_API_BASE") or USPS_DEFAULT_BASE).strip().rstrip("/")
            or USPS_DEFAULT_BASE)


def usps_configured() -> bool:
    """True when the USPS client id and secret are set on this server."""
    return bool((os.environ.get("USPS_CLIENT_ID") or "").strip()
                and (os.environ.get("USPS_CLIENT_SECRET") or "").strip())


def configured() -> bool:
    """True when the USPS national address check can run."""
    return usps_configured()


def _request_json(url: str, *, headers=None, data=None, method: str = "GET"):
    request = urllib.request.Request(url, data=data, headers=dict(headers or {}), method=method)
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
        body = response.read(200000)
    return json.loads(body.decode("utf-8", "replace"))


def _usps_token() -> str:
    """OAuth token for the USPS API, kept in memory until near its end."""
    client_id = (os.environ.get("USPS_CLIENT_ID") or "").strip()
    client_secret = (os.environ.get("USPS_CLIENT_SECRET") or "").strip()
    if not client_id or not client_secret:
        raise ValueError("USPS is not set up")
    with _LOCK:
        if _TOKEN["value"] and float(_TOKEN["until"] or 0) > time.time():
            return str(_TOKEN["value"])
    payload = json.dumps({"grant_type": "client_credentials",
                          "client_id": client_id,
                          "client_secret": client_secret}).encode("utf-8")
    data = _request_json(_usps_base() + "/oauth2/v3/token", method="POST", data=payload,
                         headers={"Content-Type": "application/json",
                                  "Accept": "application/json"})
    token = str((data or {}).get("access_token") or "") if isinstance(data, dict) else ""
    if not token:
        raise ValueError("USPS did not give a token")
    try:
        expires = float((data or {}).get("expires_in") or 0)
    except (TypeError, ValueError):
        expires = 0.0
    with _LOCK:
        _TOKEN["value"] = token
        _TOKEN["until"] = time.time() + max(60.0, min(expires, 28800.0) - 60.0)
    return token


def parse_usps(data) -> dict:
    """(matched, standardized address, note) from one USPS Addresses API answer."""
    empty = {"matched": False, "standardized": "", "note": "USPS did not find this address."}
    if not isinstance(data, dict):
        return empty
    addr = data.get("address") if isinstance(data.get("address"), dict) else {}
    info = data.get("additionalInfo") if isinstance(data.get("additionalInfo"), dict) else {}
    street = str(addr.get("streetAddress") or "").strip()
    secondary = str(addr.get("secondaryAddress") or "").strip()
    city = str(addr.get("city") or "").strip()
    state = str(addr.get("state") or "").strip().upper()
    zip5 = str(addr.get("ZIPCode") or "").strip()
    if not (street and city and state and zip5):
        return empty
    zip4 = str(addr.get("ZIPPlus4") or "").strip()
    dpv = str(info.get("DPVConfirmation") or "").strip().upper()
    line = street + ((" " + secondary) if secondary else "")
    standard = "%s, %s, %s %s%s" % (line, city, state, zip5, ("-" + zip4) if zip4 else "")
    matched = dpv in ("Y", "D", "S") if dpv else True
    note = ""
    if not matched:
        note = "USPS does not deliver to this exact address (DPV %s)." % (dpv or "?")
    return {"matched": matched, "standardized": standard[:200], "note": note}


def parse_census(data) -> dict:
    """(matched, standardized address, note) from one US Census Geocoder answer."""
    empty = {"matched": False, "standardized": "",
             "note": "The US Census address records did not find this address."}
    result = data.get("result") if isinstance(data, dict) else {}
    matches = result.get("addressMatches") if isinstance(result, dict) else []
    if not isinstance(matches, list) or not matches or not isinstance(matches[0], dict):
        return empty
    standard = str(matches[0].get("matchedAddress") or "").strip()
    if not standard:
        return empty
    return {"matched": True, "standardized": standard[:200], "note": ""}


def _usps_check(address: str, city: str, state: str, zip5: str) -> dict:
    token = _usps_token()
    query = urllib.parse.urlencode({"streetAddress": address, "city": city,
                                    "state": state, "ZIPCode": zip5})
    url = _usps_base() + "/addresses/v3/address?" + query
    try:
        data = _request_json(url, headers={"Authorization": "Bearer " + token,
                                           "Accept": "application/json"})
    except urllib.error.HTTPError as exc:
        if exc.code in (400, 404, 422):
            return {"matched": False, "standardized": "",
                    "note": "USPS did not find this address."}
        raise ValueError("USPS did not answer") from None
    return parse_usps(data)


def _census_check(address: str, city: str, state: str, zip5: str) -> dict:
    query = urllib.parse.urlencode({"street": address, "city": city, "state": state,
                                    "zip": zip5, "benchmark": "Public_AR_Current",
                                    "format": "json"})
    data = _request_json(CENSUS_URL + "?" + query, headers={"Accept": "application/json"})
    return parse_census(data)


def check_address(address, city, state, zip_code) -> dict:
    """Check one typed address against US address records. Never raises."""
    clean = {
        "address": " ".join(str(address or "").split())[:120],
        "city": " ".join(str(city or "").split())[:120],
        "state": str(state or "").strip().upper()[:2],
        "zip": str(zip_code or "").strip()[:5],
    }
    out = {"checked": False, "matched": False, "source": "", "standardized": "",
           "note": "", "at": _stamp()}
    if not (clean["address"] and clean["city"] and clean["state"] and clean["zip"]):
        out["note"] = "The address is not complete enough to check."
        return out
    notes = []
    if usps_configured():
        try:
            result = _usps_check(clean["address"], clean["city"], clean["state"], clean["zip"])
            out.update(checked=True, matched=bool(result.get("matched")), source="USPS",
                       standardized=str(result.get("standardized") or "")[:200],
                       note=str(result.get("note") or "")[:200])
            return out
        except Exception:
            notes.append("USPS did not answer")
    try:
        result = _census_check(clean["address"], clean["city"], clean["state"], clean["zip"])
        out.update(checked=True, matched=bool(result.get("matched")), source="US Census",
                   standardized=str(result.get("standardized") or "")[:200],
                   note=str(result.get("note") or "")[:200])
        return out
    except Exception:
        notes.append("the US Census address check did not answer")
    out["note"] = (" and ".join(notes) + ".")[:200]
    return out
