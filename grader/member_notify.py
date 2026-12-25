"""Opt-in member messages: a 3-day grading reminder, new cards and deals.

Each account keeps its choices under ``data/notify_prefs/<user_key>.json``.
Messages go to the member's email through the local SMTP server and, when the
member has phone alerts on, to their subscribed phones too. All choices start
off. A grading reminder is sent at most once every 3 days. A new for-sale card
is announced once to members who asked for new cards or deals; a deal is a card
listed at least 15% below its saved Sports Card Pro market price.
"""

from __future__ import annotations

import calendar
import hashlib
import json
import os
import time

from . import accounts, card_prices, notify, profiles, push

STAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
REMINDER_DAYS = 3
DEAL_DISCOUNT = 0.85
PREFS_KEYS = ("grading_reminder", "new_cards", "deals")
_LOCK_KEY = hashlib.sha256(b"carder-member-notify").hexdigest()[:32]


def folder():
    path = accounts.root() / "notify_prefs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _path(user_key: str):
    return folder() / (str(user_key or "") + ".json")


def _valid(user_key) -> bool:
    return profiles.valid_key(str(user_key or ""))


def _stamp(now=None) -> str:
    current = time.time() if now is None else float(now)
    return time.strftime(STAMP_FORMAT, time.gmtime(current))


def _moment(value) -> float:
    try:
        return float(calendar.timegm(time.strptime(str(value or ""), STAMP_FORMAT)))
    except (TypeError, ValueError, OverflowError):
        return 0.0


def _clean(data) -> dict:
    source = data if isinstance(data, dict) else {}
    out = {name: bool(source.get(name)) for name in PREFS_KEYS}
    for name in ("updated", "last_reminder", "last_cards"):
        out[name] = str(source.get(name) or "")[:32]
    return out


def get_prefs(user_key: str) -> dict:
    """One account's notification choices and saved timestamps."""
    if not _valid(user_key):
        return _clean({})
    try:
        data = json.loads(_path(user_key).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    return _clean(data)


def _write(user_key: str, prefs: dict) -> None:
    target = _path(user_key)
    temp = target.with_name(target.name + ".%d.tmp" % os.getpid())
    temp.write_text(json.dumps(_clean(prefs), indent=2), encoding="utf-8")
    os.replace(temp, target)


def save_prefs(user_key: str, data: dict, now=None) -> dict:
    """Save the three opt-in choices. Turning the reminder on starts a 3-day clock."""
    user_key = str(user_key or "")
    if not _valid(user_key):
        raise ValueError("bad account key")
    incoming = data if isinstance(data, dict) else {}
    current = time.time() if now is None else float(now)
    now_text = _stamp(current)
    with accounts._user_lock(_LOCK_KEY):
        old = get_prefs(user_key)
        prefs = _clean(old)
        for name in PREFS_KEYS:
            prefs[name] = bool(incoming.get(name))
        if prefs["grading_reminder"] and not old.get("grading_reminder"):
            prefs["last_reminder"] = now_text
        if not prefs["grading_reminder"]:
            prefs["last_reminder"] = ""
        prefs["updated"] = now_text
        _write(user_key, prefs)
    return prefs


def _set_stamp(user_key: str, field: str, when: str) -> None:
    with accounts._user_lock(_LOCK_KEY):
        prefs = get_prefs(user_key)
        prefs[field] = when
        _write(user_key, prefs)


def _all_prefs() -> list:
    rows = []
    try:
        files = sorted(folder().glob("*.json"))
    except OSError:
        return rows
    for target in files:
        if not _valid(target.stem):
            continue
        rows.append((target.stem, get_prefs(target.stem)))
    return rows


def _site_url() -> str:
    return (os.environ.get("CARDER_SITE_URL") or "https://thecg.net").strip().rstrip("/")


def _deliver(user_key, email, title, body, url, tag, image="") -> int:
    """Send one message by email and to the account's phones. Returns deliveries."""
    sent = 0
    title = " ".join(str(title or "").split())[:120]
    body = " ".join(str(body or "").split())[:240]
    path = str(url or "/")
    if not path.startswith("/") or path.startswith("//"):
        path = "/"
    address = " ".join(str(email or "").split())[:120]
    if address:
        text = "\n".join([
            body,
            "",
            "Open: %s%s" % (_site_url(), path),
            "",
            "You get this message because you turned it on at %s/alerts." % _site_url(),
        ])
        try:
            if notify.send_to_member(address, title, text, timeout=10):
                sent += 1
        except Exception:
            pass
    try:
        sent += int(push.send_user_push(user_key, title, body, path, image=image,
                                        tag=tag, timeout=8) or 0)
    except Exception:
        pass
    return sent


def _card_label(card: dict) -> str:
    parts = [str(card.get("year") or "").strip(), str(card.get("set") or "").strip(),
             str(card.get("name") or "").strip()]
    label = " ".join(part for part in parts if part).strip() or "Card"
    number = str(card.get("number") or "").strip()
    return (label + " #" + number) if number else label


def _price_text(value) -> str:
    try:
        return "$%.2f" % float(value)
    except (TypeError, ValueError):
        return ""


def is_deal(card: dict, market=None) -> bool:
    """True when the listed price is at least 15% below the saved market price."""
    if not isinstance(card, dict):
        return False
    try:
        price = float(card.get("price"))
    except (TypeError, ValueError):
        return False
    record = market if isinstance(market, dict) else card_prices.for_card(card)
    if not isinstance(record, dict) or record.get("price") in (None, ""):
        return False
    try:
        value = float(record.get("price"))
    except (TypeError, ValueError):
        return False
    return price > 0 and value > 0 and price <= value * DEAL_DISCOUNT


def run_reminders(now=None, deliver=None) -> int:
    """Send the every-3rd-day grading reminder to members who turned it on."""
    current = time.time() if now is None else float(now)
    when = _stamp(current)
    sender = deliver or _deliver
    sent = 0
    for user_key, prefs in _all_prefs():
        if not prefs.get("grading_reminder"):
            continue
        last = _moment(prefs.get("last_reminder"))
        if last and current - last < REMINDER_DAYS * 86400:
            continue
        profile = profiles.read_by_key(user_key) or {}
        email = str(profile.get("email") or "").strip()
        name = str(profile.get("name") or "").strip()
        title = "Time to grade your cards"
        body = ("%s, this is your card grading reminder every %d days. "
                "Open the grader to grade your cards." % (name, REMINDER_DAYS)) if name else (
                "This is your card grading reminder every %d days. "
                "Open the grader to grade your cards." % REMINDER_DAYS)
        try:
            count = int(sender(user_key, email, title, body, "/", "cg-grade-reminder", "") or 0)
        except Exception:
            count = 0
        if count > 0:
            _set_stamp(user_key, "last_reminder", when)
            sent += 1
    return sent


def announce_listing(seller_key: str, card: dict, image: str = "", now=None,
                     deliver=None) -> int:
    """Tell members who opted in about a new for-sale card, or a deal."""
    seller_key = str(seller_key or "")
    if not isinstance(card, dict):
        return 0
    card_id = str(card.get("id") or "")
    if not card_id:
        return 0
    sender = deliver or _deliver
    market = card_prices.for_card(card)
    deal = is_deal(card, market)
    label = _card_label(card)
    price_text = _price_text(card.get("price"))
    body = label + ((" for " + price_text) if price_text else "")
    if deal and isinstance(market, dict):
        market_text = _price_text(market.get("price"))
        if market_text:
            body += " (market price %s)" % market_text
    title = ("Deal: " + label) if deal else ("New card for sale: " + label)
    path = "/trade/card/%s/%s" % (seller_key, card_id)
    when = _stamp(now)
    sent = 0
    for user_key, prefs in _all_prefs():
        if user_key == seller_key:
            continue
        if deal:
            if not (prefs.get("deals") or prefs.get("new_cards")):
                continue
        elif not prefs.get("new_cards"):
            continue
        profile = profiles.read_by_key(user_key) or {}
        email = str(profile.get("email") or "").strip()
        tag = "cg-deal" if deal else "cg-new-card"
        try:
            count = int(sender(user_key, email, title, body, path, tag, image) or 0)
        except Exception:
            count = 0
        if count > 0:
            _set_stamp(user_key, "last_cards", when)
            sent += 1
    return sent
