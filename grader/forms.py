"""The $2 grading submission worksheet: keep the details and build the PDF.

A signed-in person types their contact details and card list for a PSA or BGS
submission. After PayPal confirms the $2 payment, the site gives them a filled
worksheet PDF to download and print. It is not an official PSA or BGS form.
Records live in ``data/forms/<token>.json``.
"""

from __future__ import annotations

import copy
import json
import math
import os
import re
import secrets
import time
from datetime import datetime, timezone
from pathlib import Path

from . import accounts

PRICE_USD = "2.00"
GRADERS = ("PSA", "BGS")
SERVICES = {
    "PSA": ("Value", "Economy", "Regular", "Express", "Super Express"),
    "BGS": ("Base", "Standard", "Express", "Priority"),
}
GRADING_TYPES = {
    "PSA": ("Grading",),
    "BGS": ("Grading", "Authentic Only"),
}
RETURN_SHIPPING = {
    "PSA": ("PSA return shipping",),
    "BGS": ("Standard Domestic", "Expedited Domestic", "International"),
}
GRADER_LABELS = {
    "PSA": "PSA (Professional Sports Authenticator)",
    "BGS": "BGS (Beckett Grading Services)",
}
MAX_CARDS = 25
MAX_QTY = 99
MAX_ROW_VALUE = 1000000.0
MAX_TOTAL_VALUE = 10000000.0
MAX_FORM_ROWS = 200
TOKEN_BYTES = 12
TOKEN_LEN = TOKEN_BYTES * 2
DRAFT_MAX_AGE = 2 * 24 * 60 * 60  # unpaid drafts older than two days are removed
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_TOKEN_RE = re.compile(r"^[0-9a-f]{%d}$" % TOKEN_LEN)
_MONTHS = ("January", "February", "March", "April", "May", "June", "July",
           "August", "September", "October", "November", "December")
ROW_FIELDS = ("year", "set_name", "number", "player", "value", "qty", "min_grade")
CONTACT_FIELDS = (
    ("name", "your name", 80, True),
    ("email", "your email", 120, True),
    ("phone", "your phone number", 30, True),
    ("account", "your account number", 40, False),
    ("address", "your street address", 120, True),
    ("city", "your city", 60, True),
    ("state", "your state or province", 40, True),
    ("zip", "your ZIP or postal code", 20, True),
    ("country", "your country", 60, True),
)


def folder() -> Path:
    path = accounts.root() / "forms"
    path.mkdir(parents=True, exist_ok=True)
    return path


def valid_token(token) -> bool:
    return bool(_TOKEN_RE.match(str(token or "")))


def _path(token: str) -> Path:
    return folder() / (token + ".json")


def _write(record: dict) -> dict:
    token = str(record.get("token") or "")
    if not valid_token(token):
        raise ValueError("bad form token")
    temp = _path(token).with_name(token + ".%d.tmp" % os.getpid())
    temp.write_text(json.dumps(record, indent=2), encoding="utf-8")
    os.replace(temp, _path(token))
    return record


def read(token) -> dict | None:
    """One saved form record, or None."""
    token = str(token or "")
    if not valid_token(token):
        return None
    try:
        data = json.loads(_path(token).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and data.get("token") == token else None


def delete(token) -> None:
    token = str(token or "")
    if not valid_token(token):
        return
    try:
        _path(token).unlink()
    except OSError:
        pass


def _cleanup_drafts() -> None:
    """Remove old unpaid drafts so the forms folder stays small."""
    cutoff = time.time() - DRAFT_MAX_AGE
    try:
        targets = list(folder().glob("*.json"))
    except OSError:
        return
    for target in targets:
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict) or data.get("paid"):
            continue
        try:
            created = float(data.get("created") or 0.0)
        except (TypeError, ValueError):
            continue
        if created < cutoff:
            try:
                target.unlink()
            except OSError:
                pass


def create(user_key: str, submission: dict) -> dict:
    """Save one unpaid form record for a user hash and return it."""
    _cleanup_drafts()
    token = secrets.token_hex(TOKEN_BYTES)
    while _path(token).exists():
        token = secrets.token_hex(TOKEN_BYTES)
    now = time.time()
    record = copy.deepcopy(submission)
    record.update({
        "token": token,
        "user_key": str(user_key or ""),
        "created": now,
        "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "paid": False,
        "paid_at": "",
        "order_id": "",
        "capture_id": "",
    })
    return _write(record)


def mark_paid(token: str, order_id: str = "", capture_id: str = "") -> dict | None:
    """Mark a form record paid and keep the PayPal references."""
    record = read(token)
    if not record or record.get("paid"):
        return None
    record["paid"] = True
    record["paid_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    record["order_id"] = str(order_id or "")[:80]
    record["capture_id"] = str(capture_id or "")[:80]
    return _write(record)


def money(value) -> str:
    try:
        return "$%s" % format(float(value or 0), ",.2f")
    except (TypeError, ValueError):
        return "$0.00"


def date_text(value) -> str:
    """'22 December 2026' from an ISO timestamp, or today when missing."""
    when = None
    try:
        when = datetime.strptime(str(value or ""), "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        when = datetime.now(timezone.utc)
    return "%d %s %d" % (when.day, _MONTHS[when.month - 1], when.year)


def empty_card() -> dict:
    return {name: "" for name in ROW_FIELDS}


def default_values(prefill: dict | None = None) -> dict:
    """Starting form values, with the account name and email when known."""
    prefill = prefill or {}
    contact = {name: "" for name, _label, _limit, _required in CONTACT_FIELDS}
    contact["name"] = str(prefill.get("name") or "")
    contact["email"] = str(prefill.get("email") or "")
    return {
        "grader": "PSA",
        "service": SERVICES["PSA"][0],
        "grading_type": "Grading",
        "return_shipping": RETURN_SHIPPING["BGS"][0],
        "contact": contact,
        "cards": [empty_card(), empty_card(), empty_card()],
    }


def sample_record(grader: str = "PSA") -> dict:
    """A made-up example record for the free sample worksheet PDF."""
    grader = str(grader or "").strip().upper()
    if grader not in GRADERS:
        raise ValueError("grader must be PSA or BGS")
    bgs = grader == "BGS"
    values = {
        "grader": grader,
        "service": "Standard" if bgs else "Regular",
        "grading_type": "Grading",
        "return_shipping": RETURN_SHIPPING[grader][0],
        "contact": {
            "name": "Sample Collector", "email": "sample@example.com",
            "phone": "555-0100", "account": "",
            "address": "123 Sample Street", "city": "Sample City",
            "state": "TX", "zip": "75001", "country": "United States",
        },
        "cards": [
            {"year": "1999", "set_name": "Pok\u00e9mon Base Set", "number": "4",
             "player": "Charizard Holo", "qty": "1", "min_grade": "9.5" if bgs else "",
             "value": "1250.00"},
            {"year": "2020", "set_name": "Pok\u00e9mon Sword & Shield", "number": "SV107",
             "player": "Charizard VMAX", "qty": "1",
             "min_grade": "No Minimum Grade" if bgs else "", "value": "50.50"},
        ],
    }
    submission, errors = validate(values)
    if errors:
        raise ValueError("; ".join(errors))
    record = dict(submission)
    record.update({
        "token": "sample", "user_key": "", "created": time.time(),
        "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "paid": False, "paid_at": "", "order_id": "", "capture_id": "",
    })
    return record


def _text(value, limit: int = 300) -> str:
    text = "".join(ch for ch in str(value or "") if ch >= " " or ch == "\t")
    text = " ".join(text.split())
    return text[:max(1, int(limit))]


def form_values(form) -> dict:
    """Raw strings from a submitted form, ready to show again on an error."""
    values = {
        "grader": _text(form.get("grader"), 10).upper(),
        "service": _text(form.get("service"), 40),
        "grading_type": _text(form.get("grading_type"), 30),
        "return_shipping": _text(form.get("return_shipping"), 40),
        "contact": {},
        "cards": [],
    }
    for name, _label, limit, _required in CONTACT_FIELDS:
        values["contact"][name] = _text(form.get(name), limit + 40)
    columns = {name: form.getlist(name) for name in ROW_FIELDS}
    count = min(max((len(items) for items in columns.values()), default=0), MAX_FORM_ROWS)
    for index in range(count):
        row = {}
        for name in ROW_FIELDS:
            items = columns[name]
            row[name] = _text(items[index] if index < len(items) else "", 200)
        if any(row.values()):
            values["cards"].append(row)
    if not values["cards"]:
        values["cards"] = [empty_card()]
    return values


def _parse_money(raw):
    text = str(raw or "").strip().replace("$", "").replace(",", "").replace(" ", "")
    if not text:
        return None
    try:
        number = float(text)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or number < 0 or number > MAX_ROW_VALUE:
        return None
    return round(number, 2)


def _parse_qty(raw):
    text = str(raw or "").strip()
    if not text:
        return 1
    if not text.isdigit():
        return None
    number = int(text)
    if number < 1 or number > MAX_QTY:
        return None
    return number


def validate(values: dict) -> tuple[dict, list]:
    """Check the form values and return (submission, errors)."""
    errors: list[str] = []
    grader = str(values.get("grader") or "").strip().upper()
    if grader not in GRADERS:
        errors.append("Choose PSA or BGS.")
    contact_in = values.get("contact") if isinstance(values.get("contact"), dict) else {}
    contact = {}
    for name, label, limit, required in CONTACT_FIELDS:
        text = _text(contact_in.get(name), 500)
        if required and not text:
            errors.append("Enter %s." % label)
        elif len(text) > limit:
            errors.append("Your %s is too long (limit %d characters)." % (label.replace("your ", ""), limit))
        contact[name] = text
    if contact["email"] and not _EMAIL_RE.match(contact["email"]):
        errors.append("Enter a valid email address.")
    service = str(values.get("service") or "").strip()
    if grader in GRADERS:
        if service not in SERVICES[grader]:
            errors.append("Choose a %s service level." % grader)
    elif service not in SERVICES["PSA"] + SERVICES["BGS"]:
        errors.append("Choose a service level.")
    grading_type = str(values.get("grading_type") or "").strip()
    return_shipping = str(values.get("return_shipping") or "").strip()
    if grader == "BGS":
        if grading_type not in GRADING_TYPES["BGS"]:
            errors.append("Choose Grading or Authentic Only for BGS.")
        if return_shipping not in RETURN_SHIPPING["BGS"]:
            errors.append("Choose a BGS return shipping method.")
    else:
        grading_type = "Grading"
        return_shipping = RETURN_SHIPPING["PSA"][0]

    cards = []
    raw_cards = values.get("cards") if isinstance(values.get("cards"), list) else []
    for index, raw in enumerate(raw_cards[:MAX_FORM_ROWS], start=1):
        if not isinstance(raw, dict):
            continue
        row = {
            "year": _text(raw.get("year"), 500),
            "set": _text(raw.get("set_name"), 500),
            "number": _text(raw.get("number"), 500),
            "player": _text(raw.get("player"), 500),
            "min_grade": _text(raw.get("min_grade"), 500),
        }
        row["value"] = str(raw.get("value") or "").strip()
        row["qty"] = str(raw.get("qty") or "").strip()
        if not any(row.get(key) for key in ("year", "set", "number", "player", "value", "qty", "min_grade")):
            continue
        label = "Card %d" % (len(cards) + 1)
        if len(row["year"]) > 12:
            errors.append("%s: the year is too long." % label)
        if not row["year"]:
            errors.append("%s: enter the year." % label)
        if not row["set"]:
            errors.append("%s: enter the set or brand." % label)
        elif len(row["set"]) > 80:
            errors.append("%s: the set name is too long (limit 80 characters)." % label)
        if not row["number"]:
            errors.append("%s: enter the card number (use N/A if it has none)." % label)
        elif len(row["number"]) > 30:
            errors.append("%s: the card number is too long." % label)
        if not row["player"]:
            errors.append("%s: enter the player or character name." % label)
        elif len(row["player"]) > 80:
            errors.append("%s: the player or character name is too long." % label)
        if not row["value"]:
            errors.append("%s: enter the declared value in dollars." % label)
        value = _parse_money(row["value"])
        if row["value"] and value is None:
            errors.append("%s: declared value must be a dollar amount from 0 to 1,000,000." % label)
        qty = _parse_qty(row["qty"])
        if qty is None:
            errors.append("%s: quantity must be a whole number from 1 to %d." % (label, MAX_QTY))
        min_grade = row["min_grade"] if grader == "BGS" else ""
        if len(min_grade) > 24:
            errors.append("%s: the minimum grade is too long." % label)
        if value is not None and qty is not None:
            cards.append({
                "year": row["year"], "set": row["set"], "number": row["number"],
                "player": row["player"], "value": value, "qty": qty,
                "min_grade": min_grade,
            })
    if not cards and not any(err.startswith("Card ") for err in errors):
        errors.append("Add at least one card.")
    card_lines = len([row for row in raw_cards if isinstance(row, dict) and any(
        str(row.get(key) or "").strip() for key in ROW_FIELDS)])
    if card_lines > MAX_CARDS:
        errors.append("One form can hold up to %d card lines." % MAX_CARDS)
    total = sum(row["value"] * row["qty"] for row in cards)
    if total > MAX_TOTAL_VALUE:
        errors.append("The total declared value is too high for one form.")
    if errors:
        return {}, errors
    return {
        "grader": grader, "service": service, "grading_type": grading_type,
        "return_shipping": return_shipping, "contact": contact, "cards": cards,
    }, []


def view(record: dict) -> dict:
    """Display values for the result page, print page and PDF."""
    raw_cards = record.get("cards") if isinstance(record.get("cards"), list) else []
    cards = []
    total = 0.0
    quantity = 0
    for row in raw_cards:
        try:
            value = round(float(row.get("value") or 0), 2)
        except (TypeError, ValueError):
            value = 0.0
        try:
            qty = max(1, int(row.get("qty") or 1))
        except (TypeError, ValueError):
            qty = 1
        line = round(value * qty, 2)
        total = round(total + line, 2)
        quantity += qty
        cards.append({
            "year": str(row.get("year") or ""),
            "set": str(row.get("set") or ""),
            "number": str(row.get("number") or ""),
            "player": str(row.get("player") or ""),
            "min_grade": str(row.get("min_grade") or ""),
            "value": value,
            "value_text": money(value),
            "qty": qty,
            "line_total": line,
            "line_total_text": money(line),
        })
    token = str(record.get("token") or "")
    grader = str(record.get("grader") or "PSA").upper()
    contact_in = record.get("contact") if isinstance(record.get("contact"), dict) else {}
    contact = {name: str(contact_in.get(name) or "") for name, _label, _limit, _required in CONTACT_FIELDS}
    return {
        "token": token,
        "reference": token[:8].upper(),
        "grader": grader if grader in GRADERS else "PSA",
        "grader_label": GRADER_LABELS.get(grader, GRADER_LABELS["PSA"]),
        "service": str(record.get("service") or ""),
        "grading_type": str(record.get("grading_type") or "Grading"),
        "return_shipping": str(record.get("return_shipping") or ""),
        "contact": contact,
        "cards": cards,
        "totals": {
            "lines": len(cards),
            "quantity": quantity,
            "declared": total,
            "declared_text": money(total),
        },
        "created_text": date_text(record.get("created_at")),
        "paid": bool(record.get("paid")),
    }


def for_user(user_key: str, limit: int = 10) -> list:
    """Paid forms of one user hash, newest first."""
    user_key = str(user_key or "")
    rows = []
    try:
        targets = list(folder().glob("*.json"))
    except OSError:
        return []
    for target in targets:
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict) or not data.get("paid") or data.get("user_key") != user_key:
            continue
        rows.append(data)
    rows.sort(key=lambda row: str(row.get("paid_at") or row.get("created_at") or ""), reverse=True)
    return [view(row) for row in rows[:max(1, int(limit or 10))]]
