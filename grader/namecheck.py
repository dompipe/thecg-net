"""Check that the license name fits the owner record at the address.

Looks up the owner of record for the license address in public property
(assessor) records through the PropRaven API. The check passes when the
last name on the license is part of an owner name at the address (a
resident) or when the owner of record at the address is a business name.
The typed address and last name go to the service; license pictures never
do. A passing check gives the member a good standing mark once the owner
verifies the license check.

Result dict:

    {"checked": bool, "matched": bool, "kind": "resident" | "business" | "",
     "owner": str, "note": str, "at": UTC stamp}
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.request

PROPRAVEN_DEFAULT_BASE = "https://propraven.com"
TIMEOUT = 8
STAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
BUSINESS_WORDS = frozenset("""
LLC INC INCORPORATED CORP CORPORATION CO COMPANY COMPANIES LLC LLP LTD LIMITED
TRUST TRUSTEE ESTATE HOLDINGS HOLDING PROPERTIES PROPERTY ENTERPRISES ENTERPRISE
PARTNERSHIP PARTNERS BANK CHURCH MINISTRIES ASSOCIATION FOUNDATION MANAGEMENT
REALTY GROUP INVESTMENTS INVESTMENT CAPITAL VENTURES SERVICES SOLUTIONS SYSTEMS
INDUSTRIES INTERNATIONAL GLOBAL
""".split())
TINY_WORDS = frozenset(("VAN", "DER", "DEN", "DE", "DEL", "LA", "LE", "DI", "DA", "MC", "MAC"))


def _stamp() -> str:
    return time.strftime(STAMP_FORMAT, time.gmtime())


def _base() -> str:
    return ((os.environ.get("PROPRAVEN_API_BASE") or PROPRAVEN_DEFAULT_BASE).strip().rstrip("/")
            or PROPRAVEN_DEFAULT_BASE)


def configured() -> bool:
    """True when the PropRaven API key is set on this server."""
    return bool((os.environ.get("PROPRAVEN_API_KEY") or "").strip())


def parse_lookup(data) -> list:
    """Owner names from one PropRaven /api/v1/lookup/batch answer."""
    items = data.get("items") if isinstance(data, dict) else []
    owners = []
    if not isinstance(items, list):
        return owners
    for item in items:
        if not isinstance(item, dict):
            continue
        parcel = item.get("parcel")
        if not isinstance(parcel, dict):
            continue
        name = " ".join(str(parcel.get("owner_name") or "").split())
        if name and name not in owners:
            owners.append(name[:160])
    return owners


def _owner_names(query: str) -> list:
    api_key = (os.environ.get("PROPRAVEN_API_KEY") or "").strip()
    if not api_key:
        raise ValueError("PropRaven is not set up")
    payload = json.dumps({"queries": [query]}).encode("utf-8")
    request = urllib.request.Request(
        _base() + "/api/v1/lookup/batch", data=payload, method="POST",
        headers={"Authorization": "Bearer " + api_key,
                 "Content-Type": "application/json", "Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
        body = response.read(300000)
    return parse_lookup(json.loads(body.decode("utf-8", "replace")))


def _tokens(text: str) -> list:
    return [word for word in re.split(r"[^A-Z]+", str(text or "").upper()) if word]


def _is_business(owner: str) -> bool:
    return bool(set(_tokens(owner)) & BUSINESS_WORDS)


def _surname_tokens(last_name: str) -> list:
    words = _tokens(last_name)
    strong = [word for word in words if len(word) >= 3 and word not in TINY_WORDS]
    return strong or [word for word in words if len(word) >= 2]


def _surname_fits(owner: str, last_name: str) -> bool:
    wanted = _surname_tokens(last_name)
    if not wanted:
        return False
    owner_tokens = set(_tokens(owner))
    if any(word in owner_tokens for word in wanted):
        return True
    flat = " ".join(_tokens(owner))
    whole = " ".join(_tokens(last_name))
    return bool(whole) and (" " + whole + " ") in (" " + flat + " ")


def match_owner(owners: list, last_name: str) -> dict:
    """(matched, kind, owner, note) from the owner names found at the address."""
    for owner in owners:
        if _surname_fits(owner, last_name):
            kind = "business" if _is_business(owner) else "resident"
            return {"matched": True, "kind": kind, "owner": owner, "note": ""}
    for owner in owners:
        if _is_business(owner):
            return {"matched": True, "kind": "business", "owner": owner, "note": ""}
    if owners:
        shown = "; ".join(owners)[:180]
        return {"matched": False, "kind": "", "owner": owners[0],
                "note": "Owner of record at the address: " + shown}
    return {"matched": False, "kind": "", "owner": "",
            "note": "No owner record was found at this address."}


def check_name(address, city, state, zip_code, last_name, first_name="") -> dict:
    """Check the license name against the owner record at the address. Never raises."""
    out = {"checked": False, "matched": False, "kind": "", "owner": "", "note": "",
           "at": _stamp()}
    street = " ".join(str(address or "").split())[:120]
    city = " ".join(str(city or "").split())[:120]
    state = str(state or "").strip().upper()[:2]
    zip5 = str(zip_code or "").strip()[:5]
    surname = " ".join(str(last_name or "").split())[:80]
    if not (street and city and state and zip5 and surname):
        out["note"] = "The address or last name is not complete enough to check."
        return out
    if not configured():
        out["note"] = "The name lookup is not set up."
        return out
    query = "%s, %s %s %s" % (street, city, state, zip5)
    try:
        owners = _owner_names(query)
    except Exception:
        out["note"] = "The property record service did not answer."
        return out
    result = match_owner(owners, surname)
    out.update(checked=True, matched=bool(result["matched"]), kind=str(result["kind"] or ""),
               owner=str(result["owner"] or "")[:160], note=str(result["note"] or "")[:200])
    return out
