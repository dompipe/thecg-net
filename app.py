"""Card Grader web app: pages, JSON API, accounts, payments and store seats.

Data is stored in small files on disk so the app survives shared-hosting
restarts. Free grading time and the month pass live in ``grader.usage``.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import json
import logging
import math
import os
import re
import secrets
import time
import urllib.request
from contextlib import nullcontext
from functools import lru_cache
from urllib.parse import quote, urlencode
from xml.sax.saxutils import escape as xml_escape

from flask import (Flask, Response, abort, g, jsonify, redirect, render_template,
                   request, send_file, send_from_directory, session)
from werkzeug.exceptions import NotFound

def _load_env_file() -> str:
    """Load ``site.env`` (beside app.py or in deploy/) without overriding env vars."""
    here = os.path.dirname(os.path.abspath(__file__))
    for path in (os.path.join(here, "site.env"), os.path.join(here, "deploy", "site.env")):
        if not os.path.isfile(path):
            continue
        try:
            with open(path, encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    name, _, value = line.partition("=")
                    name = name.strip()
                    value = value.strip().strip('"').strip("'")
                    if name and value and name not in os.environ:
                        os.environ[name] = value
        except OSError:
            continue
        return path
    return ""


_load_env_file()

REQUIRED_MODULES = (
    "__init__",
    "accounts",
    "agreements",
    "analytics",
    "assistant",
    "border_id",
    "borders",
    "browse",
    "calibration",
    "card_catalog",
    "card_prices",
    "chat",
    "cleanup",
    "clock",
    "corners",
    "defects",
    "detect",
    "ebay",
    "escrow",
    "feedback",
    "forms",
    "formpdf",
    "games",
    "geometry",
    "googleauth",
    "idcheck",
    "imaging",
    "linking",
    "market_buckets",
    "member_notify",
    "moderation",
    "namecheck",
    "notify",
    "offers",
    "onboarding",
    "passkeys",
    "paths",
    "paypal",
    "photo_refs",
    "pictures",
    "pipeline",
    "postal",
    "presence",
    "profiles",
    "push",
    "qr",
    "reviews",
    "safety",
    "scales",
    "search_prefs",
    "sellers",
    "shopify_store",
    "slabs",
    "standards",
    "stores",
    "usage",
    "userreviews",
    "visitors",
    "wanted",
)


def _missing_modules():
    folder = os.path.join(os.path.dirname(os.path.abspath(__file__)), "grader")
    return [name for name in REQUIRED_MODULES if not os.path.isfile(os.path.join(folder, name + ".py"))]


_missing = _missing_modules()
if _missing:
    raise RuntimeError(
        "grader/ is incomplete - missing %s. Upload the whole carder.zip (or every "
        "file in grader/) and restart this app." % ", ".join("grader/%s.py" % n for n in _missing)
    )

from grader import (BUILD, accounts, agreements, analytics, assistant, border_id, browse, card_catalog, card_prices, chat, clock, escrow, feedback, games, geometry, googleauth,
                    idcheck, imaging, linking, market_buckets, member_notify, moderation, namecheck, notify, onboarding, passkeys, paypal,
                    pictures, pipeline, postal, presence, profiles, push, qr, reviews, safety, scales,
                    search_prefs,
                    sellers, offers, shopify_store, slabs, stores, usage, userreviews, visitors, wanted,
                    forms as grading_forms, formpdf)  # noqa: E402
from grader.detect import DetectionError  # noqa: E402

# A 24 MP lossless photo is about 30 MB before base64; keep this in step with
# the client budget in static/app.js.
MAX_PAYLOAD = 48 * 1024 * 1024  # bytes, JSON request body
SECONDS_PER_DAY = 86400
INDEXNOW_KEY = "u0c214u98n98247np2dn98"
OWNER_PRIVATE_COOKIE = "carder_owner_private"
OWNER_PRIVATE_DAYS = 400
USAGE_TICK_MAX_SECONDS = 30.0
OUTLINE_MARGIN_MAX_PX = 30.0
PHOTO_NAME_MAX = 160
PAYPAL_TITLE_MAX = 127
SLAB_CERT_MAX = 24
ANALYTICS_DAYS_DEFAULT = 30
ANALYTICS_DAYS_MIN = 7
ANALYTICS_DAYS_MAX = 90
MIN_DATA_URL_LENGTH = 64
RECENT_SALES_LIMIT = 5
RECENT_CARDS_LIMIT = 4

app = Flask(__name__, static_folder="static", template_folder="templates")
app.config["MAX_CONTENT_LENGTH"] = MAX_PAYLOAD
app.json.sort_keys = False
# Page addresses work with or without a trailing slash; no redirect is needed.
app.url_map.strict_slashes = False
app.logger.setLevel(logging.INFO)


def _session_secret() -> str:
    """Signing key from CARDER_SECRET, or a generated key kept in the data folder."""
    told = (os.environ.get("CARDER_SECRET") or "").strip()
    if told:
        return told
    try:
        folder = accounts.root()
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / "secret.key"
        if target.is_file():
            kept = target.read_text(encoding="utf-8").strip()
            if kept:
                return kept
        made = secrets.token_urlsafe(48)
        target.write_text(made, encoding="utf-8")
        return made
    except OSError as exc:
        # A folder that cannot be written is not a reason to stop: the key then
        # lasts for this run only, and every restart asks people to sign in again.
        app.logger.warning("could not keep a session key (%s); it will last for this run only", exc)
        return secrets.token_urlsafe(48)


app.secret_key = _session_secret()
app.config.update(
    SESSION_COOKIE_NAME="carder_session",
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    # The cookie is only sent over HTTPS when the site is served that way.
    SESSION_COOKIE_SECURE=bool(os.environ.get("CARDER_HTTPS")),
    PERMANENT_SESSION_LIFETIME=dt.timedelta(days=30),
    # 0 = do not let the browser keep a copy of a static file.
    SEND_FILE_MAX_AGE_DEFAULT=0,
)

# Versioned static assets may stay in the browser and a shared cache for 7 days.
PUBLIC_ASSET_CACHE = "public, max-age=604800, s-maxage=604800, stale-while-revalidate=86400"
# Start with a report-only CSP. Inline styles and some third-party scripts still report.
CSP_REPORT_ONLY = (
    "default-src 'self'; script-src 'self' https://cdn.jsdelivr.net https://a5.surf "
    "https://challenges.cloudflare.com; "
    "style-src 'self' https://cdn.jsdelivr.net; img-src 'self' data: https://a5.surf; "
    "connect-src 'self' https://a5.surf https://challenges.cloudflare.com; "
    "frame-src https://challenges.cloudflare.com; "
    "report-uri /csp-report/"
)

# Cloudflare Turnstile checks that a buyer is a person before a payment starts.
# The check is on when both keys are set in site.env.
TURNSTILE_VERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"


def _turnstile_site_key() -> str:
    return (os.environ.get("TURNSTILE_SITE_KEY") or "").strip()


def _turnstile_secret_key() -> str:
    return (os.environ.get("TURNSTILE_SECRET_KEY") or "").strip()


def _turnstile_on() -> bool:
    """True when both Cloudflare Turnstile keys are set."""
    return bool(_turnstile_site_key() and _turnstile_secret_key())


def _turnstile_token(payload=None) -> str:
    """Turnstile response token from JSON, a header, a form or the query."""
    if isinstance(payload, dict):
        for name in ("turnstile_token", "cf-turnstile-response", "cf_turnstile"):
            if payload.get(name):
                return str(payload.get(name)).strip()
    for value in (request.headers.get("CF-Turnstile-Response"),
                  request.form.get("cf-turnstile-response"),
                  request.form.get("cf_turnstile"),
                  request.args.get("cf-turnstile-response"),
                  request.args.get("cf_turnstile")):
        if value:
            return str(value).strip()
    return ""


def _turnstile_ok(payload=None) -> bool:
    """Check the visitor with Cloudflare Turnstile. No keys means the check is off."""
    if not _turnstile_on():
        return True
    token = _turnstile_token(payload)
    if not token or len(token) > 2048:
        return False
    body = urlencode({
        "secret": _turnstile_secret_key(),
        "response": token,
        "remoteip": request.remote_addr or "",
    }).encode("utf-8")
    req = urllib.request.Request(
        TURNSTILE_VERIFY_URL, data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=8) as res:
            data = json.loads(res.read().decode("utf-8", "ignore"))
    except Exception as exc:
        app.logger.warning("Cloudflare Turnstile check failed: %s", exc)
        return False
    return bool(isinstance(data, dict) and data.get("success"))
# The apex is HTTPS. mail.thecg.net has no valid HTTPS certificate yet, so HSTS
# does not include subdomains until every subdomain serves HTTPS.
HSTS_VALUE = "max-age=63072000"
# Home page: one CSS file replaces the six stylesheet requests.
CSS_BUNDLES = {
    "landing": ("fonts.css", "style.css", "makeover.css", "landing.css",
                "mobile.css", "contemporary.css", "corporate.css"),
}


def _signed_in():
    """Signed-in session profile, or None."""
    user = session.get("user")
    return user if isinstance(user, dict) and user.get("id") else None


def _visitor_hash(create=False):
    """Visitor cookie hash, creating a pending one when ``create`` is true."""
    told = request.cookies.get(visitors.COOKIE)
    if visitors.valid_hash(told):
        return told
    if not create:
        return ""
    fresh = getattr(g, "visitor_new", "")
    if not fresh:
        fresh = visitors.new_hash()
        g.visitor_new = fresh
    return fresh


def _grader_user():
    """Signed-in account, or the visitor archive of this browser."""
    user = _signed_in()
    if user:
        return user
    return visitors.guest_user(_visitor_hash(create=True))


def _remember_user(user) -> None:
    """Keep the public profile of a signed-in person up to date."""
    if not user:
        return
    try:
        profiles.save_profile(user)
    except OSError as exc:
        app.logger.warning("could not keep the profile: %s", exc)


def _page_user():
    """The signed-in person for a page, with their profile kept fresh."""
    user = _signed_in()
    if user:
        _remember_user(user)
    return user


def _stored_profile(user) -> dict:
    """The stored profile of one signed-in account, or an empty dict."""
    if not isinstance(user, dict) or not user.get("id"):
        return {}
    try:
        cache = getattr(g, "_stored_profiles", None)
        if cache is None:
            cache = {}
            g._stored_profiles = cache
        user_id = str(user.get("id"))
        if user_id not in cache:
            cache[user_id] = profiles.read(user_id) or {}
        return cache[user_id]
    except Exception:
        return {}


def _private_owner(user) -> bool:
    """True for the owner address: the site does not record its visits or actions."""
    if not isinstance(user, dict):
        return False
    email = str(user.get("email") or "").strip().lower()
    if not email:
        email = str(_stored_profile(user).get("email") or "").strip().lower()
    return bool(email) and email in usage.UNLIMITED_EMAILS


def _owner_private_token() -> str:
    """One-way value for the cookie that marks the owner's browser."""
    key = str(app.secret_key or "").encode("utf-8")
    return hmac.new(key, b"owner-private-browser", hashlib.sha256).hexdigest()[:32]


def _owner_browser() -> bool:
    """True for a browser that signed in as the owner."""
    told = str(request.cookies.get(OWNER_PRIVATE_COOKIE) or "")
    return bool(told) and hmac.compare_digest(
        told.encode("utf-8", "ignore"), _owner_private_token().encode("ascii"))


def _private_traffic(user) -> bool:
    """True when a visit, page view or action must not be counted."""
    if _private_owner(user) or _owner_browser():
        return True
    if isinstance(user, dict) and user.get("id"):
        if user.get("owner_private"):
            return True
        if _stored_profile(user).get("owner_private"):
            return True
    return False


def _owner_only(user) -> None:
    """Stop the request with 404 unless the signed-in person is the owner."""
    if not _private_owner(user):
        abort(404)


def _staff(user) -> bool:
    """True for the admin account and the moderators the admin appointed."""
    if not isinstance(user, dict) or not user.get("id"):
        return False
    if _private_owner(user):
        return True
    return moderation.is_moderator(profiles.key(user["id"]))


def _staff_only(user) -> None:
    """Stop the request with 404 unless the signed-in person is moderation staff."""
    if not _staff(user):
        abort(404)


def _scan_picture(raw, source: str, user=None, **context) -> dict:
    """Run PhotoDNA screening on one uploaded picture with request details."""
    return safety.scan(raw, source, user=user, context=context,
                       ip=request.remote_addr or "")


def _count_event(name: str, user=None) -> None:
    """Count one named action, except for the owner account or owner browser."""
    if user is None:
        user = _signed_in() or session.get("pending_user")
    if _private_traffic(user):
        return
    analytics.record_event(name)


def _site_base() -> str:
    """Public base URL of this site, without a trailing slash."""
    host = request.host.split(":")[0].lower()
    if host in ("localhost", "127.0.0.1", "[::1]"):
        return request.url_root.rstrip("/")
    told = (os.environ.get("CARDER_SITE_URL") or "").strip()
    return (told or request.url_root).rstrip("/")


def _paypal_urls() -> tuple:
    base = _site_base()
    return base + "/paypal/return", base + "/paypal/cancel"


def _month_label(month: str) -> str:
    try:
        year, number = str(month).split("-", 1)
        return "%s %s" % (MONTHS[int(number) - 1], year)
    except (ValueError, IndexError, TypeError):
        return str(month or "this month")


@app.template_filter("detroit_time")
def _detroit_time_filter(value, fmt="%Y-%m-%d %H:%M"):
    """Show a stored UTC timestamp in Detroit time."""
    return clock.text(value, fmt)


def _nav_member_flags(user) -> dict:
    """Trial and Gold Member pill state for the navigation bar."""
    if not isinstance(user, dict) or not user.get("id"):
        return {"trial_open": True, "gold_member": False, "gold_until": ""}
    try:
        status = usage.status(user)
    except Exception:
        status = {}
    reason = str(status.get("unlimited_reason") or "")
    gold_member = bool(reason in ("pass", "seller")
                       and not status.get("trial_active"))
    until = str(status.get("pass_until") or "")
    if gold_member and not until:
        try:
            until = str(sellers.status(user).get("until") or "")
        except Exception:
            until = ""
    return {
        "trial_open": bool(status.get("trial_available")),
        "gold_member": gold_member,
        "gold_until": clock.text(until, "%Y-%m-%d") if until else "",
    }


@app.context_processor
def _grading_pricing():
    """Shared price and free-card values for every template."""
    user = _signed_in()
    nav = _nav_member_flags(user)
    return {
        "free_cards": usage.FREE_CARDS,
        "grading_pass_days": usage.PASS_DAYS,
        "grading_pass_price": usage.PASS_PRICE_USD,
        "grading_trial_days": usage.TRIAL_DAYS,
        "grading_trial_price": usage.TRIAL_PRICE_USD,
        "nav_trial_open": nav["trial_open"],
        "nav_gold_member": nav["gold_member"],
        "nav_gold_until": nav["gold_until"],
        "site_owner": _private_owner(user),
        "site_staff": _staff(user),
        "site_contact": _legal()["contact"],
        "canonical_url": _canonical_url(),
        "og_image": _og_image_url(),
        "turnstile_on": _turnstile_on(),
        "turnstile_site_key": _turnstile_site_key() if _turnstile_on() else "",
    }


_PHOTO_NAME_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-")


def _photo_ok(name: str) -> bool:
    """True for a plain photo file name in the allowed character set."""
    if not name or len(name) > PHOTO_NAME_MAX or name in (".", ".."):
        return False
    return all(ch in _PHOTO_NAME_CHARS for ch in name)


def _saved_photo(user, name):
    """Bytes of one photo already kept in this user's account, or None."""
    if not isinstance(name, str) or not _photo_ok(name):
        return None
    return pictures.read(user["id"], name)


def _decorate_trade_card(profile_key: str, card: dict, is_self: bool, member: bool = False) -> dict:
    """Add the trade page URLs for one for-sale card and its merged sides."""
    owner = quote(str(profile_key))
    card_id = card.get("id") or ""
    photo = str(card.get("photo") or "")
    if photo and not pictures.exists_by_key(profile_key, photo):
        card["photo"] = ""
        photo = ""
    card["photo_url"] = ("/trade/photo/%s/%s" % (owner, quote(photo)) if photo else "")
    if photo:
        card.update(pictures.crop_urls(
            "/trade/photo/crop/%s/%s/" % (owner, quote(str(card_id))), card))
    card["detail_url"] = "/trade/card/%s/%s" % (profile_key, card_id)
    card["buy_url"] = (("/pay/card/%s/%s" % (profile_key, card_id))
                       if (member and not is_self and card.get("price") is not None) else "")
    for side_card in (card.get("sides") or {}).values():
        side_photo = str(side_card.get("photo") or "")
        if side_photo and not pictures.exists_by_key(profile_key, side_photo):
            side_card["photo"] = ""
            side_photo = ""
        side_card["photo_url"] = (("/trade/photo/%s/%s" % (owner, quote(side_photo)))
                                   if side_photo else "")
        if side_photo:
            side_card.update(pictures.crop_urls(
                "/trade/photo/crop/%s/%s/" % (owner, quote(str(side_card.get("id") or ""))),
                side_card))
        side_card["detail_url"] = "/trade/card/%s/%s" % (profile_key, side_card.get("id") or "")
    return card


def _trade_section(profile: dict, my_key: str, show_direct_pay: bool,
                   member: bool = False) -> dict | None:
    """One seller's for-sale section, or None when they have no cards for sale."""
    is_self = bool(my_key) and profile.get("key") == my_key
    show_contact = member or is_self
    cards = accounts.active_for_sale(accounts.read_by_key(profile["key"]),
                                     accounts.sold_ledger_by_key(profile["key"]))
    if not cards:
        return None
    for card in cards:
        _decorate_trade_card(profile["key"], card, is_self, member)
    cards.sort(key=lambda card: 0 if card.get("featured_active") else 1)
    paypal_email = ((profile.get("paypal_email") or "")
                    if (show_contact and show_direct_pay) else "")
    return {
        "key": profile["key"],
        "name": profile.get("name") or "User",
        "is_self": is_self,
        "email": profile.get("email") if show_contact else "",
        "contact": profile.get("contact") if show_contact else "",
        "paypal_email": paypal_email,
        "paypal_url": _trade_pay_url(paypal_email) if not is_self else "",
        "locked": not show_contact,
        "cards": cards,
        "for_sale": len(cards),
    }


def _trade_sections(user=None) -> list:
    """Cards that users marked for sale. Contacts show only to paid viewers."""
    my_key = profiles.key(user["id"]) if user else ""
    show_direct_pay = not paypal.marketplace_ready()
    if user:
        _remember_user(user)
    member = _shop_member(user)
    sections = []
    for profile in profiles.list_profiles():
        if moderation.blocked_key(str(profile.get("key") or "")):
            continue
        section = _trade_section(profile, my_key, show_direct_pay, member)
        if section:
            sections.append(section)
    sections.sort(key=lambda row: (
        not any(card.get("featured_active") for card in row["cards"]),
        not row["is_self"], (row["name"] or "").lower()))
    board = userreviews.board()
    for section in sections:
        section["rating"] = board["summaries"].get(
            section["key"], {"count": 0, "average": 0.0})
        section["reviews"] = board["reviews"].get(section["key"], [])
        section["good_standing"] = idcheck.good_standing(idcheck.get_by_key(section["key"]))
    return sections


def _card_title(card: dict) -> str:
    """Short card title for a PayPal payment or payout."""
    title = " ".join(str(card.get(key) or "") for key in
                      ("year", "set", "name", "number")).strip()
    return "Card: " + (title or str(card.get("id") or ""))


def _trade_pay_url(paypal_email: str) -> str:
    """A PayPal link for the Trade information box; the buyer enters the amount."""
    email = str(paypal_email or "").strip()
    return paypal.direct_pay_url(email, item_name="Card payment") if email else ""


def _pay_url() -> str:
    """The address of the fallback payment page for the $10 month pass."""
    return (os.environ.get("CARDER_PAY_URL")
            or "https://paypal.me/thexiv").strip()


SEAT_BLOCK_GRADE = ("Your store seat has no paid month. Pay $%d for %d days to grade and sell again."
                    % (usage.PASS_PRICE_USD, usage.PASS_DAYS))
SEAT_BLOCK_SELL = ("Your store seat has no paid month. Pay $%d for %d days to put cards up for sale."
                   % (usage.PASS_PRICE_USD, usage.PASS_DAYS))


def _unpaid_seat(user):
    """(store, seat) for an active store seat without a paid month, else (None, None)."""
    if not (isinstance(user, dict) and user.get("id")):
        return None, None
    try:
        store, seat = stores.find_for_key(profiles.key(user["id"]))
    except OSError:
        return None, None
    if not store or not seat or seat.get("status") != "active":
        return None, None
    if sellers.is_paid(user):
        return None, None
    return store, seat


def _quota(user) -> dict:
    """The grading time this account (or visitor archive) has left."""
    data = usage.status(user)
    data["pay_url"] = _pay_url()
    data["guest"] = visitors.is_guest(user)
    store, seat = _unpaid_seat(user)
    data["seat_blocked"] = bool(seat)
    data["seat_pay_url"] = ("/paypal/seat/" + seat["key"]) if seat else ""
    data["store_banner_url"] = ("/banner/" + store["invite"]) if store else ""
    if seat:
        data["cards_left"] = 0
        data["remaining_cards"] = 0
    return data


def _seat_block_reply(quota: dict, error: str):
    """A 402 answer for an unpaid store seat, or None when the seat may go on."""
    if not (quota or {}).get("seat_blocked"):
        return None
    return jsonify({
        "error": error,
        "signed_in": True,
        "seat_blocked": True,
        "quota": quota,
        "pay_url": quota["seat_pay_url"],
        "store_banner_url": quota["store_banner_url"],
    }), 402


def _cards_used_reply(user, quota: dict):
    """402 answer when the day's free cards are used; visitors must sign in."""
    values = (usage.FREE_CARDS, usage.PASS_PRICE_USD, usage.PASS_DAYS)
    if visitors.is_guest(user):
        return jsonify({
            "error": "You used your free grading for today. Join free and pay $%d for %d days "
                     "of grading and selling. Free gradings start again tomorrow at midnight "
                     "Detroit time." % (usage.PASS_PRICE_USD, usage.PASS_DAYS),
            "signed_in": False,
            "guest": True,
            "sign_in_required": True,
            "quota": quota,
            "login": "/login?next=/grader",
        }), 401
    return jsonify({
        "error": "You used your %d free gradings today. Join Gold and pay $%d for %d days "
                 "of grading and selling. Free gradings start again tomorrow at midnight "
                 "Detroit time." % values,
        "signed_in": True,
        "quota": quota,
        "pay_url": quota["pay_url"],
    }), 402


def _quota_block(user):
    """402 reply when the account may not grade now, else None."""
    quota = _quota(user)
    blocked = _seat_block_reply(quota, SEAT_BLOCK_GRADE)
    if blocked:
        return blocked
    if quota["unlimited"] or (quota["remaining_cards"] or 0) > 0:
        return None
    return _cards_used_reply(user, quota)


def _grading_refusal():
    """(user, None): grading is open to signed-in accounts and visitor archives."""
    user = _grader_user()
    if not visitors.is_guest(user):
        _remember_user(user)
    return user, None


# Routes an account without the join agreement may still open: the join page
# itself, the terms and privacy pages, sign-out, and a PayPal return so a
# payment that already started is not lost.
JOIN_OPEN_PATHS = ("/join", "/logout", "/terms", "/privacy", "/shipping-returns",
                   "/paypal/return", "/paypal/cancel")


@app.before_request
def _require_join_agreement():
    """Send signed-in accounts without the current Terms agreement to /join."""
    path = request.path or "/"
    if path.startswith(("/static/", "/assets/", "/auth/")):
        return None
    user = _signed_in()
    if not user:
        return None
    state = moderation.state_of(profiles.key(user["id"]))
    if (state.get("status") in moderation.BLOCKED_STATUSES
            and not _private_owner(user)):
        if not (path.startswith("/static/") or path.startswith("/auth/")
                or path in ("/logout", "/mod-status", "/terms", "/privacy",
                            "/shipping-returns")):
            if path.startswith("/api/") or request.method != "GET":
                return jsonify({"error": moderation.blocked_message(state),
                                "moderation": state.get("status")}), 403
            return redirect("/mod-status")
    if (path.startswith("/static/") or path.startswith("/auth/")
            or path in JOIN_OPEN_PATHS):
        return None
    if _has_agreed(user):
        if session.get("agreed") != agreements.JOIN_VERSION:
            session["agreed"] = agreements.JOIN_VERSION
        return None
    if path.startswith("/api/") or request.method != "GET":
        return jsonify({"error": "Agree to the Terms of use to keep using this account.",
                        "signed_in": True, "join": "/join"}), 403
    return redirect("/join")


# Work on a card counts as activity, so a user who grades without loading a page stays counted.
PRESENCE_POST_PATHS = ("/api/analyze", "/api/usage/time", "/api/grade")
# One browser loading the same address again inside this many seconds is a refresh.
PAGE_REFRESH_SECONDS = 1800


@app.before_request
def _count_traffic():
    """Mark grading work in the live user count; pages are counted after the answer."""
    if request.method != "POST" or request.path not in PRESENCE_POST_PATHS:
        return
    profile = session.get("user")
    pending = session.get("pending_user")
    actor = profile if isinstance(profile, dict) else pending
    if _private_traffic(actor):
        return
    try:
        user_id = profile.get("id") if isinstance(profile, dict) else None
        presence.record(user_id, request.remote_addr or "",
                        request.headers.get("User-Agent", ""))
    except Exception as exc:
        app.logger.debug("user count skipped: %s", exc)


def _page_reload_key() -> str:
    """A short key for this exact page address, without writing it in the cookie."""
    raw = request.full_path if request.query_string else request.path
    return hashlib.sha256(raw.encode("utf-8", "ignore")).hexdigest()[:16]


def _record_page_view(resp) -> None:
    """Count one successful HTML page view, except the owner or a simple refresh."""
    if request.method != "GET" or resp.status_code != 200:
        return
    if str(resp.mimetype or "").lower() != "text/html":
        return
    purpose = " ".join(str(request.headers.get(name) or "") for name in
                       ("Sec-Purpose", "Purpose", "X-Purpose", "X-Moz")).lower()
    if any(word in purpose for word in ("prefetch", "prerender", "preview")):
        return
    if not analytics.clean_path(request.path):
        return
    profile = session.get("user")
    pending = session.get("pending_user")
    actor = profile if isinstance(profile, dict) else pending
    if _private_traffic(actor):
        return
    now = time.time()
    key = _page_reload_key()
    last = session.get("_last_page")
    if isinstance(last, list) and len(last) == 2 and last[0] == key:
        try:
            last_at = float(last[1])
        except (TypeError, ValueError):
            last_at = 0.0
        if 0 <= now - last_at < PAGE_REFRESH_SECONDS:
            return
    analytics.record_page(request.path)
    user_id = profile.get("id") if isinstance(profile, dict) else None
    presence.record(user_id, request.remote_addr or "",
                    request.headers.get("User-Agent", ""))
    session["_last_page"] = [key, now]


@app.after_request
def _headers(resp):
    # Versioned static files and the CSS bundle may stay in a shared and browser
    # cache for 7 days. Pages, API answers and private pictures stay fresh.
    public_asset = (request.path.startswith("/static/")
                    or request.path.startswith("/assets/"))
    if (request.path.startswith("/my-photo/crop/")
            or request.path.startswith("/trade/photo/crop/")) and resp.status_code == 200:
        resp.headers["Cache-Control"] = "private, max-age=86400"
        resp.headers.pop("Pragma", None)
        resp.headers.pop("Expires", None)
    elif public_asset and resp.status_code in (200, 304):
        resp.headers["Cache-Control"] = PUBLIC_ASSET_CACHE
        resp.headers.pop("Pragma", None)
        resp.headers.pop("Expires", None)
    else:
        resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        resp.headers["Pragma"] = "no-cache"
        resp.headers["Expires"] = "0"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "SAMEORIGIN"
    resp.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    resp.headers["Strict-Transport-Security"] = HSTS_VALUE
    resp.headers["Content-Security-Policy-Report-Only"] = CSP_REPORT_ONLY
    if not public_asset:
        fresh = getattr(g, "visitor_new", "")
        if fresh and request.cookies.get(visitors.COOKIE) != fresh:
            resp.set_cookie(visitors.COOKIE, fresh,
                            max_age=visitors.COOKIE_DAYS * SECONDS_PER_DAY, httponly=True,
                            samesite="Lax", secure=bool(os.environ.get("CARDER_HTTPS")),
                            path="/")
        owner = _signed_in() or session.get("pending_user")
        if _private_owner(owner) and request.cookies.get(OWNER_PRIVATE_COOKIE) != _owner_private_token():
            resp.set_cookie(OWNER_PRIVATE_COOKIE, _owner_private_token(),
                            max_age=OWNER_PRIVATE_DAYS * SECONDS_PER_DAY, httponly=True,
                            samesite="Lax", secure=bool(os.environ.get("CARDER_HTTPS")),
                            path="/")
        try:
            _record_page_view(resp)
        except Exception as exc:
            app.logger.debug("page count skipped: %s", exc)
    if public_asset and resp.status_code in (200, 304):
        # Public files do not depend on the session cookie.
        resp.headers["Vary"] = "Accept-Encoding"
    return resp


def _landing_price(value):
    try:
        return "$%s" % "{:,.2f}".format(float(value))
    except (TypeError, ValueError):
        return ""


def _landing_grade(card: dict) -> str:
    bits = []
    scale = str(card.get("scale") or "").strip().upper()
    if scale:
        bits.append(scale)
    grade = card.get("grade")
    if grade is not None and str(grade).strip() != "":
        try:
            bits.append("{:g}".format(float(grade)))
        except (TypeError, ValueError):
            bits.append(str(grade))
    return " ".join(bits)


def _landing_card(row: dict, percent=None) -> dict:
    card = row.get("card") or {}
    title = str(card.get("title") or _card_title(card) or "Card")[:140]
    return {
        "title": title,
        "detail_url": row.get("detail_url") or card.get("detail_url") or "/trade",
        "image": str(card.get("crop_plain_url") or card.get("photo_url") or ""),
        "seller_name": str(row.get("name") or ""),
        "price_text": _landing_price(card.get("price")),
        "grade_text": _landing_grade(card),
        "featured_active": bool(card.get("featured_active")),
        "deal_percent": percent,
    }


@app.get("/")
@app.get("/index.html")
def landing_page():
    """Public front page: live sales, deals, wanted cards and buy requests."""
    user = _page_user()
    if user:
        _remember_user(user)
    rows = browse.listings()
    cards_by_url = {}
    deal_rows = []
    for row in rows:
        card = row.get("card") or {}
        percent = None
        if card.get("price") is not None:
            market = card_prices.for_card(card)
            if market and member_notify.is_deal(card, market):
                try:
                    listed = float(card.get("price"))
                    market_price = float(market.get("price"))
                    if market_price > 0:
                        percent = int(round((1 - listed / market_price) * 100))
                except (TypeError, ValueError):
                    percent = None
            if percent is not None:
                deal = _landing_card(row, percent=percent)
                deal["market_text"] = (market.get("price_text")
                                       or _landing_price(market.get("price")))
                deal_rows.append(deal)
        card_item = _landing_card(row, percent=percent)
        cards_by_url[card_item["detail_url"]] = card_item
    deal_rows.sort(key=lambda item: -(item.get("deal_percent") or 0))
    store_deals, store_available = _landing_store_data(limit=12)
    store_more = store_deals[8:12]
    store_deals = store_deals[:8]

    shown_cards = set()

    def take_cards(items, limit):
        """First cards not shown yet on this page, up to limit."""
        out = []
        for item in items:
            url = item.get("detail_url")
            if not url or url in shown_cards:
                continue
            shown_cards.add(url)
            out.append(item)
            if len(out) >= limit:
                break
        return out

    featured = take_cards([item for item in cards_by_url.values()
                           if item["featured_active"]], 4)
    deals = take_cards(deal_rows, 4)
    newest = sorted(rows, key=lambda row: str((row.get("card") or {}).get("added") or ""),
                    reverse=True)
    newest_items = [cards_by_url.get(row.get("detail_url") or "") or _landing_card(row)
                    for row in newest]
    new_cards = take_cards(newest_items, 6)
    recent_sales = []
    for sale in sellers.list_sales(limit=6):
        try:
            amount_text = "$%s" % "{:,.2f}".format(float(sale.get("amount") or 0))
        except (TypeError, ValueError):
            amount_text = "$%s" % str(sale.get("amount") or "0.00")
        recent_sales.append({
            "title": str(sale.get("title") or "Card")[:110],
            "amount_text": amount_text,
            "date_text": clock.date(sale.get("paid_at")),
        })
    wanted_all = wanted.summary("")
    searched_rows = []
    try:
        for search in market_buckets.top_searches(limit=6):
            matched = browse.filter_sort(rows, {"q": search["text"]})
            matched_items = [cards_by_url.get(row.get("detail_url") or "")
                             for row in matched]
            matched_items = [item for item in matched_items if item]
            items = take_cards(matched_items, 4)
            searched_rows.append({"text": search["text"], "count": search["count"],
                                  "url": search["url"], "cards": items,
                                  "hidden": bool(matched_items) and not items})
    except Exception:
        app.logger.warning("landing searched items failed", exc_info=True)
        searched_rows = []
    try:
        buy_requests = [req for req in market_buckets.build_requests(None, limit=8)["buy"]
                        if req.get("tag") != "deal"][:3]
    except Exception:
        app.logger.warning("landing buy requests failed", exc_info=True)
        buy_requests = []
    bucket_stats = market_buckets.stats()
    stats = {
        "cards_for_sale": len(rows),
        "deals": len(deal_rows),
        "wanted": sum(int(row.get("count") or 0) for row in wanted_all),
        "buckets": bucket_stats,
    }
    faqs = _home_faqs()
    return render_template("landing.html", user=user, build=BUILD,
                           featured=featured, deals=deals, store_deals=store_deals,
                           store_more=store_more,
                           store_available=store_available, new_cards=new_cards,
                           recent_sales=recent_sales, wanted_rows=wanted_all[:6],
                           searched_rows=searched_rows,
                           buy_requests=buy_requests, stats=stats, faqs=faqs,
                           jsonld=_home_jsonld() + _faq_jsonld(faqs))


def _landing_store_data(limit: int = 12) -> tuple[list, int]:
    """(deals, available) for the CG Store: items over 5% off, and the count in stock."""
    try:
        products, _error = _shopify_store_products()
    except Exception:
        app.logger.warning("landing CG Store items failed", exc_info=True)
        return [], 0
    deals = []
    seen = set()
    available = 0
    for product in products or []:
        if not product.get("available"):
            continue
        available += 1
        discount = _shopify_store_discount(product)
        if discount is None or discount <= 5:
            continue
        title = str(product.get("title") or "CG Store item")[:140]
        key = str(product.get("id") or product.get("handle") or title).strip().lower()
        if key in seen:
            continue
        seen.add(key)
        deals.append({
            "item_key": key,
            "title": title,
            "detail_url": "/cgstore#shopify-store",
            "image": str(product.get("image") or ""),
            "seller_name": "CG Store",
            "price_text": str(product.get("price_text") or ""),
            "grade_text": "",
            "featured_active": False,
            "deal_percent": discount,
        })
    deals.sort(key=lambda item: -(item.get("deal_percent") or 0))
    return deals[:limit], available


@app.get("/requests")
def requests_page():
    """Signed-in buy and sell page requests from search and grade buckets."""
    user = _page_user()
    if not user:
        return redirect("/login?next=/requests")
    _remember_user(user)
    result = market_buckets.build_requests(user)
    return render_template("requests.html", user=user, build=BUILD, result=result)


@app.get("/grader")
def grader_page():
    user = _signed_in()
    if user:
        _remember_user(user)
    notice = {
        "owner": "Your owner account has unlimited grading and selling. You do not need a month pass.",
        "pass": "Payment received. %d days of grading and selling were added to your account."
                % usage.PASS_DAYS,
        "trial": "Payment received. Your $%d %d-day trial of grading and selling is active."
                 % (usage.TRIAL_PRICE_USD, usage.TRIAL_DAYS),
        "minutes": "Payment received. Your old paid minutes were added to your account.",
        "cancel": "The PayPal payment was cancelled.",
        "error": "The PayPal payment could not be completed. Try again.",
    }.get(str(request.args.get("pay") or ""), "")
    # A visitor grades one free card each day with the visitor archive, then
    # must sign in with Google or a passkey to grade more.
    grader = _grader_user()
    return render_template("index.html", build=BUILD, user=user, user_key=grader["id"],
                           google_ready=googleauth.configured(),
                           list_count=len(accounts.merged_cards(
                               accounts.graded_cards(accounts.read(grader["id"])))),
                           quota=_quota(grader),
                           pay_url=_pay_url(), contact=_legal()["contact"],
                           paypal_ready=paypal.configured(), notice=notice)


CARD_QUERY_FIELDS = ("name", "number", "year", "maker", "set", "release")


def _card_query() -> dict:
    """Card fields from the query string, stripped to strings."""
    return {key: str(request.args.get(key) or "").strip() for key in CARD_QUERY_FIELDS}


def _card_designation() -> str:
    """BGS label tier sent by the grader, or empty for any other value."""
    designation = str(request.args.get("designation") or "").strip()
    return designation if designation in scales.BGS_DESIGNATIONS else ""


CARD_PICTURE_FOLDER = "picture_checks"
CARD_PICTURE_FILE = "known.json"
CARD_PICTURE_FIELDS = ("name", "year", "maker", "set", "number", "sport",
                       "designation")


def _card_picture_cache_path():
    return accounts.root() / CARD_PICTURE_FOLDER / CARD_PICTURE_FILE


def _card_picture_cache() -> dict:
    """The remembered Groq card details of card photos, by photo file name."""
    try:
        data = json.loads(_card_picture_cache_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _remember_card_picture(photo: str, fields: dict) -> None:
    """Keep the Groq picture details of one card photo for later page views."""
    if not photo or not isinstance(fields, dict):
        return
    target = _card_picture_cache_path()
    try:
        data = _card_picture_cache()
        data[photo] = dict(fields)
        if len(data) > 2000:
            for old in sorted(data)[:len(data) - 2000]:
                data.pop(old, None)
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = target.with_name(target.name + ".tmp")
        temp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(temp, target)
    except OSError:
        pass


def _card_page_photo_bytes(grader, photo: str) -> bytes:
    """The kept photo bytes of this grader user or visitor archive, or b""""""."""
    if not photo or not _photo_ok(photo):
        return b""
    key = accounts.key(grader["id"])
    if not pictures.exists_by_key(key, photo):
        return b""
    try:
        return (pictures.folder_by_key(key) / photo).read_bytes()
    except OSError:
        return b""


def _card_page_picture_fields(photo: str, raw: bytes) -> dict:
    """Groq card details of one kept card photo, remembered after the first read."""
    if not photo or not _photo_ok(photo):
        return {}
    saved = _card_picture_cache().get(photo)
    if isinstance(saved, dict) and any(saved.get(key) for key in CARD_PICTURE_FIELDS):
        return {key: str(saved.get(key) or "") for key in CARD_PICTURE_FIELDS}
    if not raw or not card_prices.groq_configured():
        return {}
    result = card_prices.picture_check(raw)
    if not result.get("ok"):
        return {}
    fields = {key: str(result.get(key) or "").strip() for key in CARD_PICTURE_FIELDS}
    _remember_card_picture(photo, fields)
    return fields


@app.get("/card/photo/<filename>")
def card_photo(filename):
    """A kept card photo shown on a card page: anyone with its name can view it."""
    if not _photo_ok(filename):
        return jsonify({"error": "no such photo"}), 404
    root = accounts.root() / "pictures"
    try:
        folders = sorted(root.iterdir()) if root.is_dir() else []
    except OSError:
        folders = []
    for folder in folders:
        if folder.is_dir() and (folder / filename).is_file():
            return send_from_directory(str(folder), filename)
    return jsonify({"error": "no such photo"}), 404


@app.get("/card")
def card_page():
    """One card page: the card fields, the card picture and the estimated grade."""
    card = _card_query()
    grade = str(request.args.get("grade") or "").strip()
    designation = _card_designation()
    photo = str(request.args.get("photo") or "").strip()
    photo_url = ""
    if photo and _photo_ok(photo):
        grader = _grader_user()
        raw = _card_page_photo_bytes(grader, photo)
        fields = {}
        if any(not card.get(key) for key in ("name", "number", "year", "maker", "set")):
            fields = _card_page_picture_fields(photo, raw)
        for key in ("name", "year", "maker", "set", "number"):
            if fields.get(key) and not card.get(key):
                card[key] = fields[key]
        if raw or fields:
            photo_url = "/card/photo/" + quote(photo)
        if not designation and fields.get("designation") in scales.BGS_DESIGNATIONS:
            designation = fields["designation"]
    return render_template("card.html", card=card, grade=grade,
                           designation=designation, photo_url=photo_url,
                           og_image=(_absolute_url(photo_url) if photo_url
                                     else _og_image_url()),
                           build=BUILD, user=_signed_in())


def _setup_visible() -> bool:
    """True on localhost, with CARDER_SETUP=1, or with ``?setup=1``."""
    if (os.environ.get("CARDER_SETUP") or "").strip().lower() in ("1", "yes", "true"):
        return True
    if request.args.get("setup") == "1":
        return True
    return request.host.split(":")[0].lower() in ("localhost", "127.0.0.1", "[::1]")


def _signin_page(error: str = "", ready: bool | None = None, status: int = 200):
    """Render the sign-in page with Google and passkey options."""
    if ready is None:
        ready = googleauth.configured()
    return render_template("signin.html", ready=ready, setup=_setup_visible(), error=error,
                           build=BUILD, user=_signed_in(),
                           passkeys_ready=passkeys.available(),
                           redirect=googleauth.redirect_uri(request.url_root)), status


# The pages that may be opened again after sign-in: the payment flow, the store
# page and a store banner invite link.
LOGIN_NEXT_PATHS = ("/", "/grader", "/requests", "/wanted", "/paypal/pass",
                    "/paypal/trial", "/paypal/seller", "/store", "/cgstore",
                    "/shopify", "/forms")


def _login_next(value) -> str:
    """A known payment or store banner path to open after sign-in, or ''."""
    text = str(value or "").strip()
    if text in LOGIN_NEXT_PATHS:
        return text
    if text.startswith("/banner/") and stores.invite_ok(text[len("/banner/"):]):
        return text
    return ""


TICK_BOX_ERROR = "Tick the box to agree to the Terms of use before you join."
SAVE_ERROR = "The agreement could not be saved. Try again."


def _has_agreed(user) -> bool:
    """True when this signed-in account has agreed to the current join terms."""
    if not user:
        return False
    return (session.get("agreed") == agreements.JOIN_VERSION
            or agreements.accepted(user.get("id") or ""))


def _join_page(error: str = "", ready: bool | None = None, status: int = 200,
               finish: bool = False):
    """The join page: the terms agreement, then Google sign-in or My list."""
    if ready is None:
        ready = googleauth.configured()
    user = _signed_in()
    pending = session.get("pending_user")
    pending_name = ""
    if isinstance(pending, dict) and pending.get("id"):
        pending_name = str(pending.get("email") or pending.get("name") or "")
    return render_template("join.html", ready=ready, error=error, build=BUILD,
                           user=user, finish=bool(finish and user),
                           pending_name=pending_name,
                           passkeys_ready=passkeys.available()), status


def _after_join_target() -> str:
    """The saved payment or store page to open after joining, or My list."""
    return _login_next(session.pop("login_next", "")) or "/dashboard"


def _claim_archive(user) -> int:
    """Move this browser's visitor archive (photos and cards) into the account."""
    told = request.cookies.get(visitors.COOKIE, "")
    if not user or not visitors.valid_hash(told):
        return 0
    try:
        return visitors.claim(user, told)
    except OSError as exc:
        app.logger.warning("could not move the visitor archive: %s", exc)
        return 0


def _link_google_profile(profile: dict) -> dict:
    """Combine the signed-in passkey account if this Google email matches."""
    try:
        return linking.link_google_profile(profile, _signed_in())
    except OSError as exc:
        app.logger.warning("could not combine the Google account: %s", exc)
        return profile


def _finish_sign_in(profile: dict) -> None:
    """Mark one Google profile as signed in with the current join terms."""
    session.permanent = True
    session["user"] = profile
    session["agreed"] = agreements.JOIN_VERSION
    session.pop("pending_user", None)
    _remember_user(profile)
    # An account that already has an active pass (or is the owner) opens the
    # visitor archive at sign-in. Others get it when the pass is paid for.
    try:
        if usage.status(profile)["unlimited"]:
            _claim_archive(profile)
    except (OSError, ValueError) as exc:
        app.logger.warning("could not check the pass for the visitor archive: %s", exc)


def _record_join(user: dict) -> bool:
    """Keep the join agreement; True when the record was written."""
    try:
        agreements.record(user)
        return True
    except (OSError, ValueError) as exc:
        app.logger.warning("could not keep the join agreement: %s", exc)
        return False


@app.get("/join")
def join_page():
    """Join page: agree to the Terms, then sign in with Google or a passkey."""
    user = _signed_in()
    if user:
        if _has_agreed(user):
            session["agreed"] = agreements.JOIN_VERSION
            return redirect("/dashboard")
        return _join_page(finish=True)
    pending = session.get("pending_user")
    if not (isinstance(pending, dict) and pending.get("id")):
        session.pop("join_agreed", None)
    return _join_page()


@app.post("/join")
def join_submit():
    """Record the join agreement and continue sign-in."""
    user = _signed_in()
    if request.form.get("agree") != "1":
        finish = bool(user and not _has_agreed(user))
        return _join_page(TICK_BOX_ERROR, status=400, finish=finish)
    if user:
        if not _has_agreed(user) and not _record_join(user):
            return _join_page(SAVE_ERROR, status=503, finish=True)
        session["agreed"] = agreements.JOIN_VERSION
        return redirect(_after_join_target())
    pending = session.get("pending_user")
    if isinstance(pending, dict) and pending.get("id"):
        if not _record_join(pending):
            return _join_page(SAVE_ERROR, status=503)
        _finish_sign_in(pending)
        return redirect(_after_join_target())
    if not googleauth.configured():
        return _join_page("Google sign-in is not open at the moment. Use a passkey to create an account, or try Google later.",
                          ready=False)
    session["join_agreed"] = agreements.JOIN_VERSION
    session.pop("login_next", None)
    state = secrets.token_urlsafe(24)
    session["oauth_state"] = state
    return redirect(googleauth.login_url(request.url_root, state))


@app.get("/login")
def login():
    """Sign-in page; keeps a known ``next`` payment or store path in the session."""
    # A plain sign-in does not record the Join agreement. An unfinished Join
    # choice is dropped so it cannot count on a later Sign in.
    session.pop("join_agreed", None)
    target = _login_next(request.args.get("next"))
    if target:
        session["login_next"] = target
    else:
        session.pop("login_next", None)
    return _signin_page()


@app.get("/auth/google")
def auth_google():
    """Redirect to Google sign-in with a session state token."""
    if not googleauth.configured():
        return _signin_page("Google sign-in is not open at the moment. Use a passkey to sign in.",
                            ready=False)
    session.pop("join_agreed", None)
    state = secrets.token_urlsafe(24)
    session["oauth_state"] = state
    return redirect(googleauth.login_url(request.url_root, state))


@app.get("/auth/google/callback")
def google_callback():
    """Google's answer: swap the code for the profile, then open the list or a saved payment page."""
    told = session.pop("oauth_state", None)
    if not told or str(request.args.get("state") or "") != str(told):
        return _signin_page("The sign-in link was not started here, or it has expired. Try again.",
                            status=400)
    if request.args.get("error"):
        return _signin_page("Google said: %s" % request.args.get("error"), status=400)
    try:
        profile = googleauth.read_code(str(request.args.get("code") or ""), request.url_root)
    except googleauth.GoogleError as exc:
        return _signin_page(str(exc), status=422)
    profile = _link_google_profile(profile)
    agreed_now = session.pop("join_agreed", "") == agreements.JOIN_VERSION
    if agreed_now:
        agreed_now = _record_join(profile)
    target = _login_next(session.pop("login_next", ""))
    if agreed_now or agreements.accepted(profile["id"]):
        _finish_sign_in(profile)
        return redirect(target or "/dashboard")
    # Google confirmed the account, but the person has not agreed to the Terms
    # of use yet. They are not signed in until they tick the box on /join.
    session.pop("user", None)
    session.pop("agreed", None)
    session["pending_user"] = profile
    session.permanent = True
    if target:
        session["login_next"] = target
    return redirect("/join")


@app.get("/logout")
def logout():
    for name in ("user", "agreed", "pending_user", "join_agreed", "login_next",
                 "pay_back", "pay_done", "pk_reg", "pk_login"):
        session.pop(name, None)
    return redirect("/")


# ------------------------------------------------------------- passkeys

def _passkey_settings() -> tuple[str, str]:
    """(rp_id, origin) for WebAuthn checks."""
    host = request.host.split(":")[0].lower()
    rp_id = (os.environ.get("PASSKEY_RP_ID") or "").strip() or host
    origin = (os.environ.get("PASSKEY_ORIGIN") or "").strip() or _site_base()
    return rp_id, origin


def _passkey_challenge(options) -> str:
    return passkeys.b64u_encode(options.challenge)


def _passkey_credential(payload):
    """The credential object from a passkey JSON body, or None."""
    if isinstance(payload, dict):
        if isinstance(payload.get("credential"), dict):
            return payload["credential"]
        if payload.get("id") and payload.get("rawId"):
            return payload
    return None


def _passkey_new_account_options(payload: dict, rp_id: str):
    """Registration options for a new passkey account. Returns (options, error)."""
    if _signed_in():
        return None, _error_reply("You are signed in already. Add the passkey to your account.")
    if payload.get("agree") not in (1, "1", True, "true", "on"):
        return None, _error_reply(TICK_BOX_ERROR)
    uid = passkeys.new_user_id()
    try:
        options = passkeys.registration_options(
            rp_id, uid, user_name="Card grader account", display_name="Card grader account")
    except passkeys.PasskeyError as exc:
        return None, _error_reply(str(exc), 503)
    session["pk_reg"] = {"challenge": _passkey_challenge(options), "mode": "new",
                         "user_id": uid}
    return options, None


def _passkey_add_options(user: dict, rp_id: str):
    """Registration options for adding a passkey to a signed-in account."""
    if not _has_agreed(user):
        return None, jsonify({"error": "Agree to the Terms of use to keep using this account.",
                              "signed_in": True, "join": "/join"}), 403
    name = str(user.get("name") or user.get("email") or "Card grader account")
    email = str(user.get("email") or user.get("name") or "Card grader account")
    try:
        options = passkeys.registration_options(
            rp_id, user["id"], user_name=email, display_name=name,
            exclude=[item["id"] for item in passkeys.list_for(user["id"])])
    except passkeys.PasskeyError as exc:
        return None, _error_reply(str(exc), 503)
    session["pk_reg"] = {"challenge": _passkey_challenge(options), "mode": "add",
                         "user_id": user["id"]}
    return options, None


@app.post("/api/passkey/register/options")
def passkey_register_options():
    """Begin making a passkey: a new account, or a passkey on this account."""
    if not passkeys.available():
        return _error_reply("Passkeys are not open on this server yet.", 503)
    payload = _json_payload() or {}
    user = _signed_in()
    mode = str(payload.get("mode") or ("add" if user else "new"))
    rp_id, _origin = _passkey_settings()
    if mode == "new":
        options, error = _passkey_new_account_options(payload, rp_id)
    else:
        if not user:
            return jsonify({"error": "Sign in first to add a passkey.", "signed_in": False}), 401
        options, error = _passkey_add_options(user, rp_id)
    if error:
        return error
    return app.response_class(passkeys.options_json(options), mimetype="application/json")


def _passkey_transports(payload, credential) -> list:
    """Transports sent with a registration answer, or [] when absent."""
    transports = payload.get("transports") if isinstance(payload, dict) else None
    if isinstance(transports, list):
        return transports
    response = credential.get("response") if isinstance(credential, dict) else None
    return response.get("transports") if isinstance(response, dict) else []


def _save_passkey(user_id: str, verified: dict, transports: list) -> bool:
    """Keep one verified passkey; False on save or validation error."""
    try:
        passkeys.add(user_id, verified["credential_id"], verified["public_key"],
                     verified["sign_count"], transports=transports,
                     aaguid=verified.get("aaguid"), backed_up=verified.get("backed_up"))
        return True
    except (OSError, passkeys.PasskeyError) as exc:
        app.logger.warning("could not keep the passkey: %s", exc)
        return False


def _finish_new_passkey_account(user_id: str, verified: dict, transports: list):
    """Create and sign in a new passkey account after its passkey verifies."""
    if _signed_in():
        return _error_reply("You are signed in already.")
    profile = {"id": user_id, "email": "", "name": "", "picture": "", "passkey": True}
    if not _record_join(profile):
        return _error_reply(SAVE_ERROR, 503)
    _remember_user(profile)
    if not _save_passkey(user_id, verified, transports):
        return _error_reply("The passkey could not be saved. Try again.", 500)
    _finish_sign_in(profile)
    _count_event("passkey_account", profile)
    return jsonify({"ok": True, "mode": "new", "next": _after_join_target()})


@app.post("/api/passkey/register/finish")
def passkey_register_finish():
    """Check the new passkey and keep it. A new account is signed in at once."""
    pending = session.pop("pk_reg", None)
    if not isinstance(pending, dict) or not pending.get("challenge"):
        return _error_reply("Start the passkey setup again.")
    payload = _json_payload()
    credential = _passkey_credential(payload)
    if not credential:
        return _error_reply("The passkey answer was missing.")
    transports = _passkey_transports(payload, credential)
    rp_id, origin = _passkey_settings()
    try:
        verified = passkeys.verify_registration(
            credential, passkeys.b64u_decode(pending["challenge"]), rp_id, origin)
    except passkeys.PasskeyError as exc:
        return _error_reply(str(exc))
    user_id = str(pending.get("user_id") or "")
    if pending.get("mode") == "new":
        return _finish_new_passkey_account(user_id, verified, transports)
    user = _signed_in()
    if not user or str(user.get("id") or "") != user_id:
        return _error_reply("Sign in again to add a passkey.", 401)
    if not _save_passkey(user_id, verified, transports):
        return _error_reply("The passkey could not be saved. Try again.", 500)
    _count_event("passkey_added", user)
    return jsonify({"ok": True, "mode": "add", "passkeys": passkeys.list_for(user_id)})


@app.post("/api/passkey/login/options")
def passkey_login_options():
    """Begin a passkey sign-in: the browser offers the passkeys of this site."""
    if not passkeys.available():
        return jsonify({"error": "Passkeys are not open on this server yet."}), 503
    rp_id, _origin = _passkey_settings()
    try:
        options = passkeys.authentication_options(rp_id)
    except passkeys.PasskeyError as exc:
        return jsonify({"error": str(exc)}), 503
    session["pk_login"] = {"challenge": _passkey_challenge(options)}
    return app.response_class(passkeys.options_json(options), mimetype="application/json")


def _passkey_profile(record: dict) -> dict:
    """Session profile for the account that owns a passkey record."""
    user_id = str(record.get("user_id") or "")
    signed = _signed_in()
    if signed and not signed.get("passkey") and str(signed.get("id") or "") != user_id:
        try:
            target_id = linking.link_passkey_to_google(user_id, signed)
            if target_id:
                user_id = target_id
        except OSError as exc:
            app.logger.warning("could not combine the passkey account: %s", exc)
    stored = profiles.read(user_id) or {}
    profile = {
        "id": user_id,
        "email": str(stored.get("email") or ""),
        "name": str(stored.get("name") or ""),
        "picture": str(stored.get("picture") or ""),
    }
    if stored.get("passkey"):
        profile["passkey"] = True
    return profile


@app.post("/api/passkey/login/finish")
def passkey_login_finish():
    """Check a passkey sign-in and open the account."""
    pending = session.pop("pk_login", None)
    if not isinstance(pending, dict) or not pending.get("challenge"):
        return _error_reply("Start the sign-in again.")
    credential = _passkey_credential(_json_payload())
    if not credential:
        return _error_reply("The passkey answer was missing.")
    record = passkeys.find(credential.get("id"))
    if not record:
        return _error_reply("This passkey is not on this site. Try another passkey, or sign in with Google.", 404)
    rp_id, origin = _passkey_settings()
    try:
        verified = passkeys.verify_authentication(
            credential, passkeys.b64u_decode(pending["challenge"]), rp_id, origin,
            passkeys.b64u_decode(record["public_key"]), int(record.get("sign_count") or 0))
    except passkeys.PasskeyError as exc:
        return _error_reply(str(exc))
    passkeys.update_sign_count(record["credential_id"], verified.get("sign_count", 0))
    profile = _passkey_profile(record)
    if not _has_agreed(profile):
        _record_join(profile)
    target = _login_next(session.pop("login_next", ""))
    session.permanent = True
    session.pop("pending_user", None)
    _finish_sign_in(profile)
    _count_event("passkey_sign_in", profile)
    return jsonify({"ok": True, "next": target or "/dashboard"})


@app.post("/api/passkey/remove")
def passkey_remove():
    """Remove one passkey of the signed-in account."""
    user = _signed_in()
    if not user:
        return jsonify({"error": "sign in to change your passkeys", "signed_in": False}), 401
    payload = request.get_json(silent=True)
    cred_id = str(payload.get("id") or "") if isinstance(payload, dict) else ""
    stored = profiles.read(user["id"]) or {}
    if (user.get("passkey") or stored.get("passkey")) and passkeys.count_for(user["id"]) <= 1:
        return jsonify({"error": "Add another passkey before you remove this one."}), 400
    if not passkeys.remove(user["id"], cred_id):
        return jsonify({"error": "Passkey not found."}), 404
    return jsonify({"ok": True, "passkeys": passkeys.list_for(user["id"])})


@app.post("/api/account/details")
def api_account_details():
    """Save the name and email address of a passkey account."""
    user = _signed_in()
    if not user:
        return jsonify({"error": "sign in to change your details", "signed_in": False}), 401
    payload = request.get_json(silent=True)
    payload = payload if isinstance(payload, dict) else {}
    stored = profiles.read(user["id"]) or {}
    if not (user.get("passkey") or stored.get("passkey")):
        return jsonify({"error": "This account uses the email of its Google sign-in."}), 400
    try:
        profile = profiles.set_identity(user, payload.get("name"), payload.get("email"))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except OSError as exc:
        app.logger.warning("could not save account details: %s", exc)
        return jsonify({"error": "could not save your details"}), 500
    session["user"] = dict(user, name=profile.get("name") or "",
                           email=profile.get("email") or "", passkey=True)
    return jsonify({"ok": True, "name": profile.get("name") or "",
                    "email": profile.get("email") or ""})


# ------------------------------------------------------------- store banners

def _seat_month(seat: dict, now=None) -> dict:
    """Paid state of one store seat: month pass, owner, or paid seller month."""
    seat = seat or {}
    now = now or dt.datetime.now(dt.timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=dt.timezone.utc)
    end = usage.pass_end_by_key(str(seat.get("usage") or ""), now)
    if end:
        days_left = max(1, int(math.ceil((end - now).total_seconds() / float(SECONDS_PER_DAY))))
        return {"active": True, "until": end.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "days_left": days_left, "reason": "pass"}
    email = str(seat.get("email") or "").strip().lower()
    if email and email in tuple(item.strip().lower() for item in usage.UNLIMITED_EMAILS):
        return {"active": True, "until": "", "days_left": 0, "reason": "owner"}
    try:
        legacy = sellers.status_key(str(seat.get("key") or ""), now)
    except Exception:
        legacy = {}
    if legacy.get("paid"):
        return {"active": True, "until": "", "days_left": 0, "reason": "seller"}
    return {"active": False, "until": "", "days_left": 0, "reason": ""}


def _banner_url(token: str) -> str:
    """Full invite link of a store banner."""
    return _site_base() + "/banner/" + quote(str(token or ""))


def _banner_view(store: dict) -> dict:
    """Active seats and pending requests of a store, with each seat's pass."""
    seats = []
    pending = []
    for seat in store.get("seats") or []:
        row = dict(seat)
        if row.get("status") == "active":
            row["month"] = _seat_month(row)
            seats.append(row)
        else:
            pending.append(row)
    return {"seats": seats, "pending": pending}


@app.get("/store")
def store_page():
    """Store banner: make one under one store name, or open the one you are in."""
    user = _page_user()
    if not user:
        return redirect("/login?next=/store")
    store, _ = stores.find_for_key(profiles.key(user["id"]))
    if store:
        return redirect("/banner/" + store["invite"])
    return render_template("store.html", user=user, error="", build=BUILD)


@app.post("/store/create")
def store_create():
    """Make a store banner under one store name; the head is its first seat."""
    user = _page_user()
    if not user:
        return redirect("/login?next=/store")
    try:
        store = stores.create(user, request.form.get("name") or "")
    except ValueError as exc:
        return render_template("store.html", user=user, error=str(exc), build=BUILD), 400
    _count_event("store_created", user)
    return redirect("/banner/" + store["invite"])


def _banner_state(store: dict, user, my_key: str) -> dict:
    """Seat, head flag, visible seat lists and month state for one viewer."""
    seat = stores.seat_of(store, my_key) if my_key else None
    other = None
    if user and not seat:
        other, _ = stores.find_for_key(my_key)
    active = bool(seat and seat.get("status") == "active")
    is_head = bool(active and store.get("head") == my_key)
    seats, pending = [], []
    if active:
        view = _banner_view(store)
        seats = view["seats"]
        pending = view["pending"] if is_head else []
    return {"seat": seat, "other": other, "is_head": is_head, "seats": seats,
            "pending": pending, "my_month": _seat_month(seat) if active else None}


@app.get("/banner/<token>")
def banner_page(token):
    """A store banner, opened by its invite link."""
    user = _page_user()
    store = stores.find_by_invite(token)
    if not store:
        return render_template("banner.html", user=user, store=None, token="", seat=None,
                               other=None, is_head=False, seats=[], pending=[], my_key="",
                               my_month=None, invite_url="", paypal_ready=paypal.configured(),
                               pay_url=_pay_url(), build=BUILD), 404
    my_key = profiles.key(user["id"]) if user else ""
    state = _banner_state(store, user, my_key)
    return render_template(
        "banner.html", user=user, store=store, token=token, my_key=my_key,
        invite_url=_banner_url(store["invite"]) if state["is_head"] else "",
        paypal_ready=paypal.configured(), pay_url=_pay_url(), build=BUILD, **state,
    )


@app.post("/banner/<token>/join")
def banner_join(token):
    """Ask the head of a store for a seat, after signing in with Google."""
    user = _page_user()
    if not user:
        return redirect("/login?next=/banner/" + quote(token))
    store = stores.find_by_invite(token)
    if not store:
        abort(404)
    try:
        stores.request_join(store["key"], user)
    except ValueError as exc:
        if "already in the store" in str(exc):
            return redirect("/banner/" + token + "?join=other")
        return redirect("/banner/" + token + "?join=full")
    _count_event("store_join_requested", user)
    return redirect("/banner/" + token + "?join=requested")


def _banner_head_action(token: str, action: str, event: str, done: str):
    """One head-only change to a seat: approve, decline or remove."""
    user = _page_user()
    if not user:
        return redirect("/login?next=/banner/" + quote(token))
    store = stores.find_by_invite(token)
    if not store:
        abort(404)
    seat_key = str(request.form.get("seat") or "")
    try:
        change = {"approve": stores.approve, "decline": stores.decline,
                  "remove": stores.remove}[action]
        change(store["key"], profiles.key(user["id"]), seat_key)
    except PermissionError:
        abort(403)
    except ValueError:
        return redirect("/banner/" + token + "?seat=missing")
    _count_event(event, user)
    return redirect("/banner/" + token + "?seat=" + done)


@app.post("/banner/<token>/approve")
def banner_approve(token):
    """The head approves one request: the person becomes an active seat."""
    return _banner_head_action(token, "approve", "store_seat_approved", "approved")


@app.post("/banner/<token>/decline")
def banner_decline(token):
    """The head turns down one request for a seat."""
    return _banner_head_action(token, "decline", "store_seat_declined", "declined")


@app.post("/banner/<token>/remove")
def banner_remove(token):
    """The head takes an active seat out of the store."""
    return _banner_head_action(token, "remove", "store_seat_removed", "removed")


@app.post("/banner/<token>/leave")
def banner_leave(token):
    """A pending person withdraws the request, or a seat leaves the store."""
    user = _page_user()
    if not user:
        return redirect("/login?next=/banner/" + quote(token))
    store = stores.find_by_invite(token)
    if not store:
        abort(404)
    try:
        stores.leave(store["key"], profiles.key(user["id"]))
    except ValueError:
        return redirect("/banner/" + token + "?seat=missing")
    _count_event("store_seat_left", user)
    return redirect("/banner/" + token + "?join=left")


@app.get("/list")
def list_page():
    """The signed-in person's own list of saved cards."""
    user = _page_user()
    if not user:
        return redirect("/login")
    my_key = profiles.key(user["id"])
    cards = _own_cards(user)
    seller = sellers.status(user)
    return render_template("list.html", user=user, cards=cards, build=BUILD,
                           seller=seller, quota=_quota(user),
                           month_label=_month_label(seller["month"]),
                           paypal_ready=paypal.configured(), pay_url=_pay_url(),
                           my_key=my_key,
                           my_profile=profiles.read(user["id"]) or {},
                           marketplace_ready=paypal.marketplace_ready(),
                           escrow_enabled=paypal.escrow_enabled())


@app.get("/feature/<item_id>")
def feature_page(item_id):
    """Pay for a featured listing spot that lasts until the card is sold."""
    user = _page_user()
    if not user:
        return redirect("/login?next=" + quote("/feature/" + str(item_id or "")))
    my_key = profiles.key(user["id"])
    card = _feature_card(my_key, item_id)
    if not card:
        return redirect("/list?feature=missing")
    _add_crop_urls(card, my_key)
    featured = card.get("featured") if isinstance(card.get("featured"), dict) else {}
    return render_template("feature.html", user=user, build=BUILD, card=card,
                           item_id=card.get("id"), amount="%.2f" % FEATURE_MIN_USD,
                           min_usd=FEATURE_MIN_USD,
                           featured=bool(featured.get("active")),
                           paid_amount=str(featured.get("amount") or ""),
                           error=str(request.args.get("error") or ""),
                           paypal_ready=paypal.configured())


@app.post("/feature/<item_id>")
def feature_start(item_id):
    """Start the PayPal payment for a featured listing spot."""
    user = _signed_in()
    if not user:
        return redirect("/login?next=" + quote("/feature/" + str(item_id or "")))
    my_key = profiles.key(user["id"])
    card = _feature_card(my_key, item_id)
    if not card:
        return redirect("/list?feature=missing")
    existing = card.get("featured") if isinstance(card.get("featured"), dict) else {}
    if existing.get("active"):
        return redirect("/list?feature=already")
    card_id = quote(str(card.get("id") or ""))
    amount = _feature_amount(request.form.get("amount") if request.form else None)
    if amount is None:
        return redirect("/feature/%s?error=amount" % card_id)
    if not paypal.configured():
        return redirect("/feature/%s?error=paypal" % card_id)
    if not _turnstile_ok():
        return redirect("/feature/%s?error=human" % card_id)
    return_url, cancel_url = _paypal_urls()
    try:
        order = paypal.create_order(
            amount, ("Featured listing: " + _card_title(card))[:PAYPAL_TITLE_MAX],
            "feature-%s-%s" % (my_key[:12], str(card.get("id") or "")[:40]),
            return_url, cancel_url, shipping_preference="NO_SHIPPING",
            item_category="DIGITAL_GOODS")
        sellers.save_order({
            "order_id": order["id"], "user_key": my_key, "purpose": "feature",
            "amount": amount, "seller_key": my_key, "card_id": str(card.get("id") or ""),
            "title": _card_title(card), "back": "/list",
        })
    except (paypal.PayPalError, OSError, ValueError) as exc:
        app.logger.warning("could not start the featured listing payment: %s", exc)
        return redirect("/feature/%s?error=paypal" % card_id)
    return redirect(order["approve_url"])


@app.get("/api/list")
def api_list():
    """The person's list, or the visitor archive of this browser, as JSON."""
    user = _grader_user()
    guest = visitors.is_guest(user)
    return jsonify({"ok": True, "signed_in": not guest, "guest": guest,
                    "cards": _own_cards(user)})


@app.post("/api/list")
def api_list_add():
    """Save one graded card side to the account's list, deduplicated by side."""
    # A visitor who is not signed in saves into the archive of this browser;
    # the card comes with them into the account when they sign in and pay.
    user = _grader_user()
    guest = visitors.is_guest(user)
    payload = request.get_json(silent=True)
    card = payload.get("card") if isinstance(payload, dict) else None
    if not isinstance(card, dict):
        return jsonify({"error": "expected a card"}), 400
    # Saving a card never changes sale state: only /api/sell or a paid sale does.
    card = {key: value for key, value in card.items() if key not in ("for_sale", "sold")}
    for field in ("grade", "subgrades", "scale", "side"):
        if payload.get(field) is not None and card.get(field) is None:
            card[field] = payload[field]
    with accounts._user_lock(profiles.key(user["id"])):
        old_cards = accounts.read(user["id"])
        try:
            cards = accounts.add(user["id"], card, side=str(card.get("side") or ""))
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        saved = cards[0] if cards else {}
        old = next((row for row in old_cards if row.get("id") == saved.get("id")), {})
        old_photo = str(old.get("photo") or "")
        if old_photo and old_photo != str(saved.get("photo") or ""):
            if not any(row.get("photo") == old_photo for row in cards):
                pictures.delete(user["id"], old_photo)
        view_cards = _own_cards(user, cards)
    _count_event("card_saved", user)
    try:
        market_buckets.record_grade(saved or card)
    except Exception:
        app.logger.warning("grade bucket failed", exc_info=True)
    if not guest:
        card_prices.start_refresh_for(user["id"], cards, saved.get("id") or "")
    return jsonify({"ok": True, "signed_in": not guest, "guest": guest,
                    "cards": view_cards})


@app.delete("/api/list/<item_id>")
def api_list_remove(item_id):
    """Take one card off the person's list and delete its stored pictures."""
    user = _grader_user()
    guest = visitors.is_guest(user)
    with accounts._user_lock(profiles.key(user["id"])):
        existing = accounts.read(user["id"])
        card = next((row for row in existing if row.get("id") == str(item_id or "")), None)
        photos = set()
        if card is not None:
            photos.add(str(card.get("photo") or ""))
            other = accounts._other_side(existing, card)
            if other is not None:
                photos.add(str(other.get("photo") or ""))
        cards = accounts.remove(user["id"], item_id)
        kept = {str(row.get("photo") or "") for row in cards if row.get("photo")}
        photos_deleted = 0
        for name in photos:
            if name and name not in kept and pictures.delete(user["id"], name):
                photos_deleted += 1
        view_cards = _own_cards(user, cards)
    return jsonify({"ok": True, "signed_in": not guest, "guest": guest,
                    "photos_deleted": photos_deleted, "cards": view_cards})


MONTHS = ("January", "February", "March", "April", "May", "June", "July",
          "August", "September", "October", "November", "December")
# The site's own name and address, and the owner's mail address, as they read on
# the privacy page and in the terms. CARDER_SITE, CARDER_SITE_URL and
# CARDER_CONTACT on the server replace them, so they change without a code change.
SITE_FALLBACK = "thecg.net"
SITE_URL_FALLBACK = "https://thecg.net"
CONTACT_FALLBACK = "webmaster@thecg.net"


def _canonical_url() -> str:
    """The one public address of this page, for the canonical link tag."""
    base = (_legal()["site_url"] or SITE_URL_FALLBACK).rstrip("/")
    path = request.path or "/"
    if path != "/":
        path = path.rstrip("/") or "/"
    if path == "/index.html":
        path = "/"
    return base + path


def _site_base() -> str:
    """Public site address without a trailing slash."""
    return (_legal()["site_url"] or SITE_URL_FALLBACK).rstrip("/")


def _og_image_url() -> str:
    """Full public address of the image shown when a page link is shared."""
    return _site_base() + "/static/og-image.png"


def _absolute_url(url: str) -> str:
    """Turn a site path into a full public address."""
    url = str(url or "").strip()
    if not url:
        return ""
    if url.startswith(("http://", "https://")):
        return url
    return _site_base() + (url if url.startswith("/") else "/" + url)


def _home_jsonld() -> list[dict]:
    """Organization and WebSite structured data for the home page."""
    base = _site_base()
    org_id = base + "/#organization"
    website_id = base + "/#website"
    description = ("The Card Game is a home for card collectors: photo card "
                   "grading, live card search and member trading.")
    logo = {
        "@type": "ImageObject",
        "url": base + "/static/icons/icon-512.png",
        "width": 512,
        "height": 512,
    }
    organization = {
        "@type": "Organization",
        "@id": org_id,
        "name": "The Card Game",
        "alternateName": "CG",
        "url": base + "/",
        "logo": logo,
        "image": _og_image_url(),
        "description": description,
        "areaServed": {"@type": "City", "name": "Flint, Michigan"},
        "contactPoint": {
            "@type": "ContactPoint",
            "contactType": "customer service",
            "telephone": "+1-810-336-1617",
            "email": _legal()["contact"],
            "areaServed": "US",
            "availableLanguage": "English",
        },
    }
    website = {
        "@type": "WebSite",
        "@id": website_id,
        "name": "The Card Game",
        "alternateName": "CG",
        "url": base + "/",
        "description": description,
        "inLanguage": "en",
        "publisher": {"@id": org_id},
        "potentialAction": {
            "@type": "SearchAction",
            "target": {
                "@type": "EntryPoint",
                "urlTemplate": base + "/search?q={search_term_string}",
            },
            "query-input": "required name=search_term_string",
        },
    }
    return [{"@context": "https://schema.org", "@graph": [organization, website]}]


def _home_faqs() -> list[dict]:
    """Questions and answers shown on the home page and its FAQ schema."""
    return [
        {
            "q": "How does card grading work?",
            "a": ("Load a clear front photo and a clear back photo. The grader "
                  "straightens the card, measures centering and checks corners, "
                  "edges and surface. The result is an estimate on a PSA-style or "
                  "BGS-style scale, with marks on visible flaws."),
        },
        {
            "q": "What is the difference between free and paid grading?",
            "a": ("A visitor gets %d free card each day with no account. A "
                  "signed-in member gets %d free cards each day. The $%d month "
                  "pass gives %d days of unlimited grading and selling. A $%d trial "
                  "gives %d days once. Every grade uses the same photo check; a "
                  "pass removes the daily limit."
                  % (usage.GUEST_FREE_CARDS, usage.FREE_CARDS,
                     usage.PASS_PRICE_USD, usage.PASS_DAYS,
                     usage.TRIAL_PRICE_USD, usage.TRIAL_DAYS)),
        },
        {
            "q": "Is a photo grade an official PSA, BGS or CGC grade?",
            "a": ("No. Every grade on The Card Game is an estimate from photos. "
                  "It is not an official grade and not a certificate. PSA, BGS or "
                  "CGC can give a different grade or decline the card."),
        },
        {
            "q": "How do I sell a card on The Card Game?",
            "a": ("Grade a card, save it to My list, add a price and press Sell "
                  "this card. Buyers find it on Trade and Search, ask questions "
                  "in site chat and pay with PayPal Goods and Services. Selling "
                  "needs the $%d month pass." % usage.PASS_PRICE_USD),
        },
    ]


def _faq_jsonld(faqs: list[dict]) -> list[dict]:
    """FAQPage structured data for a list of question and answer pairs."""
    return [{
        "@context": "https://schema.org",
        "@type": "FAQPage",
        "mainEntity": [
            {
                "@type": "Question",
                "name": item["q"],
                "acceptedAnswer": {"@type": "Answer", "text": item["a"]},
            }
            for item in faqs
        ],
    }]


def _article_jsonld(headline: str, description: str) -> list[dict]:
    """Article structured data for a public guide or policy page."""
    base = _site_base()
    url = _canonical_url()
    logo = {
        "@type": "ImageObject",
        "url": base + "/static/icons/icon-512.png",
    }
    return [{
        "@context": "https://schema.org",
        "@type": "Article",
        "headline": headline,
        "description": description,
        "mainEntityOfPage": {"@type": "WebPage", "@id": url},
        "url": url,
        "image": [_og_image_url()],
        "inLanguage": "en",
        "author": {"@type": "Organization", "name": "The Card Game",
                   "url": base + "/"},
        "publisher": {"@type": "Organization", "name": "The Card Game",
                      "logo": logo},
    }]


CARD_GRADING_DESCRIPTION = ("Learn card grading standards, how to submit front and "
                            "back photos, and answers to common FAQ. Start free "
                            "card grading on The Card Game.")


def _card_grading_faqs() -> list[dict]:
    """Questions and answers for the Card Grading page and its FAQ schema."""
    return [
        {
            "q": "Is free card grading on The Card Game really free?",
            "a": ("Yes. A visitor gets one free card grading each day with no "
                  "account. A signed-in member gets %d free cards each day. A $%d "
                  "pass gives %d days of unlimited grading and selling."
                  % (usage.FREE_CARDS, usage.PASS_PRICE_USD, usage.PASS_DAYS)),
        },
        {
            "q": "Is The Card Game an official card grading service?",
            "a": ("No. The Card Game is a photo card grading service and measuring "
                  "aid. Every grade is an estimate, not an official grade from "
                  "PSA, BGS or CGC. An official grader can give a different grade "
                  "or decline the card."),
        },
        {
            "q": "Which photos do I need for the photo-submission workflow?",
            "a": ("Use a clear front photo and a clear back photo. Lay the card flat, "
                  "use soft even light, avoid glare and keep the whole card in the "
                  "frame. A sharp photo with all corners inside the frame gives the "
                  "best estimate."),
        },
        {
            "q": "What card grading standards does the site use?",
            "a": ("Pick PSA-style or BGS-style. Both check centering, corners, "
                  "edges and surface. PSA-style uses whole grades and follows the "
                  "lowest subgrade. BGS-style uses half grades, weights the four "
                  "areas and shows Black Label or Pristine labels for top cards."),
        },
        {
            "q": "Does card grading work for sports cards and TCG cards?",
            "a": ("Yes. The grader works with Pokemon, Magic: The Gathering, One "
                  "Piece and sports cards. Photos are measured on the same standard "
                  "card frame, so angle and distance have less effect."),
        },
        {
            "q": "How does card grading help on a card trade marketplace?",
            "a": ("An estimate and a clear flaw check help you write an honest "
                  "listing and set a price. Buyers compare grades on the card trade "
                  "marketplace. A photo estimate is only a guide, so share clear "
                  "photos and note any flaws."),
        },
        {
            "q": "How do I prepare a PSA or BGS submission?",
            "a": ("Use the submission worksheet to type your details and card list, "
                  "pay $2 and download a printable PDF. It is not an official "
                  "form. BGS accepts only its official form, and PSA submissions "
                  "are made online. Check current fees and rules with the grader."),
        },
        {
            "q": "What if the photo report shows a flaw I cannot see?",
            "a": ("Glare, dust, printed patterns or a bad outline can cause a false "
                  "mark. Check the spot by eye and retake the photo with softer "
                  "light or a better outline. Treat the photo grade as an estimate "
                  "and ask an official grader for a hand check."),
        },
    ]


def _card_grading_jsonld(faqs: list[dict]) -> list[dict]:
    """Article and FAQ structured data for the Card Grading pillar page."""
    blocks: list[dict] = _article_jsonld(
        "Card Grading: Standards, Photo Workflow and FAQ",
        CARD_GRADING_DESCRIPTION,
    )
    blocks.extend(_faq_jsonld(faqs))
    return blocks


def _product_jsonld(card: dict, photo_url: str, seller_name: str) -> list[dict]:
    """Product structured data for one card for sale."""
    url = _canonical_url()
    name = _shop_title(card)
    if card.get("grade") not in (None, ""):
        name = "%s, grade %s" % (name, card.get("grade"))
    data = {
        "@context": "https://schema.org",
        "@type": "Product",
        "name": name,
        "url": url,
        "sku": str(card.get("id") or ""),
        "category": str(card.get("game") or "Trading card"),
        "description": "%s. Card photos and price on The Card Game." % name,
    }
    image = _absolute_url(photo_url)
    if image:
        data["image"] = [image]
    if card.get("maker"):
        data["brand"] = {"@type": "Brand", "name": str(card.get("maker"))}
    price = _shop_price(card.get("price"))
    if price is not None:
        if card.get("sold"):
            availability = "https://schema.org/SoldOut"
        elif card.get("for_sale"):
            availability = "https://schema.org/InStock"
        else:
            availability = "https://schema.org/OutOfStock"
        data["offers"] = {
            "@type": "Offer",
            "url": url,
            "price": "%.2f" % price,
            "priceCurrency": "USD",
            "availability": availability,
            "itemCondition": "https://schema.org/UsedCondition",
            "seller": {"@type": "Organization",
                       "name": str(seller_name or "The Card Game")},
        }
    return [data]


def _cgstore_jsonld(items: list, store_products: list) -> list[dict]:
    """ItemList of Product entries for cards shown on the CG Store page."""
    base = _site_base()
    entries: list[dict] = []
    for item in (items or [])[:24]:
        price = _shop_price(item.get("price"))
        if price is None:
            continue
        title = str(item.get("title") or _shop_title(item))
        link = base + str(item.get("detail_url") or "/cgstore")
        product = {
            "@type": "Product",
            "name": title,
            "url": link,
            "description": "%s. Card photos, grade estimate and price on The Card Game."
                           % title,
            "offers": {
                "@type": "Offer",
                "url": link,
                "price": "%.2f" % price,
                "priceCurrency": "USD",
                "availability": "https://schema.org/InStock",
                "itemCondition": "https://schema.org/UsedCondition",
                "seller": {"@type": "Organization",
                           "name": str(item.get("owner_name") or "The Card Game")},
            },
        }
        image = _absolute_url(item.get("photo_url") or "")
        if image:
            product["image"] = [image]
        if item.get("maker"):
            product["brand"] = {"@type": "Brand", "name": str(item.get("maker"))}
        if item.get("game_label"):
            product["category"] = str(item.get("game_label"))
        entries.append({"@type": "ListItem", "position": len(entries) + 1,
                        "item": product})
    for product_row in (store_products or [])[:24]:
        title = str(product_row.get("title") or "").strip()
        if not title:
            continue
        prices = []
        for variant in product_row.get("variants") or []:
            try:
                value = round(float(variant.get("price")), 2)
            except (TypeError, ValueError):
                continue
            if value > 0:
                prices.append(value)
        product = {
            "@type": "Product",
            "name": title,
            "description": str(product_row.get("description") or title)[:200],
        }
        image = _absolute_url(product_row.get("image") or "")
        if image:
            product["image"] = [image]
        if prices:
            product["offers"] = {
                "@type": "AggregateOffer",
                "priceCurrency": "USD",
                "lowPrice": "%.2f" % min(prices),
                "highPrice": "%.2f" % max(prices),
                "offerCount": len(prices),
                "availability": ("https://schema.org/InStock"
                                 if product_row.get("available")
                                 else "https://schema.org/OutOfStock"),
            }
        entries.append({"@type": "ListItem", "position": len(entries) + 1,
                        "item": product})
    if not entries:
        return []
    return [{
        "@context": "https://schema.org",
        "@type": "ItemList",
        "name": "CG Store cards for sale",
        "url": _canonical_url(),
        "numberOfItems": len(entries),
        "itemListElement": entries,
    }]


def _legal() -> dict:
    """Shared site facts for the privacy and terms pages, from env or defaults."""
    site = (os.environ.get("CARDER_SITE") or "").strip() or SITE_FALLBACK
    today = dt.date.today()
    return {
        "site": site,
        "site_url": (os.environ.get("CARDER_SITE_URL") or "").strip() or SITE_URL_FALLBACK,
        "owner": (os.environ.get("CARDER_OWNER") or "").strip()
                 or "the operator of %s" % site,
        "contact": (os.environ.get("CARDER_CONTACT") or "").strip() or CONTACT_FALLBACK,
        "law": (os.environ.get("CARDER_LAW") or "").strip()
               or "the country where this site is operated",
        "changed": "%d %s %d" % (today.day, MONTHS[today.month - 1], today.year),
        "build": BUILD,
    }


@app.get("/pay")
def pay_page():
    """The public $10 month pass and $1 week trial page."""
    user = _page_user()
    seller = sellers.status(user) if user else None
    paypal_ready = paypal.configured()
    return render_template("pay.html", user=user,
                           quota=_quota(user) if user else None,
                           seller=seller,
                           month_label=_month_label(seller["month"]) if seller else "",
                           paypal_ready=paypal_ready,
                           paypal_sdk_url=(paypal.sdk_url() if (paypal_ready and user) else ""),
                           pay_url=_pay_url(), **_legal())


@app.get("/privacy")
def privacy():
    """What the site keeps, and what it does not: the privacy policy."""
    return render_template("privacy.html", user=_page_user(), **_legal())


@app.get("/terms")
def terms():
    """The rules of use, and what the grade is: the terms of use."""
    return render_template("terms.html", user=_page_user(), **_legal())


@app.get("/shipping-returns")
def shipping_returns():
    """Shipping, returns, refunds and cancellations. Public page."""
    return render_template("shipping_returns.html", user=_page_user(), **_legal(),
                           jsonld=_article_jsonld(
                               "Shipping, returns and refunds",
                               "How cards are shipped, and how returns, refunds "
                               "and cancellations work on The Card Game."))


@app.get("/seller-protection")
def seller_protection():
    """How PayPal Seller Protection works for card sellers. Public page."""
    policy = ((os.environ.get("PAYPAL_SELLER_PROTECTION_URL") or "").strip()
              or "https://www.paypal.com/us/legalhub/seller-protection")
    return render_template("seller_protection.html", policy_url=policy,
                           user=_page_user(), **_legal(),
                           jsonld=_article_jsonld(
                               "Seller protection with PayPal",
                               "How PayPal Seller Protection works for card "
                               "sellers on The Card Game."))


@app.get("/buyer-protection")
def buyer_protection():
    """How PayPal Purchase Protection works for card buyers. Public page."""
    policy = ((os.environ.get("PAYPAL_BUYER_PROTECTION_URL") or "").strip()
              or "https://www.paypal.com/en/legalhub/paypal/buyer-protection")
    return render_template("buyer_protection.html", policy_url=policy,
                           user=_page_user(), paypal_ready=paypal.configured(),
                           marketplace_ready=paypal.marketplace_ready(), **_legal(),
                           jsonld=_article_jsonld(
                               "Buyer protection with PayPal",
                               "How PayPal Purchase Protection works for card "
                               "buyers on The Card Game."))


@app.get("/guide")
def guide_page():
    """A plain guide to every part of the site."""
    return render_template("guide.html", user=_page_user(), build=BUILD,
                           contact=_legal()["contact"],
                           jsonld=_article_jsonld(
                               "How to use The Card Game",
                               "A step-by-step guide to grading, searching, "
                               "buying and selling cards on The Card Game."))


@app.get("/card-grading")
def card_grading_page():
    """Dedicated Card Grading pillar page: standards, photos, trading and FAQ."""
    faqs = _card_grading_faqs()
    return render_template("card_grading.html", user=_page_user(), build=BUILD,
                           contact=_legal()["contact"], faqs=faqs,
                           jsonld=_card_grading_jsonld(faqs))


@app.get("/analytics")
def analytics_page():
    """First-party aggregate counts: page views and site actions."""
    try:
        days = max(ANALYTICS_DAYS_MIN, min(ANALYTICS_DAYS_MAX,
                   int(request.args.get("days") or ANALYTICS_DAYS_DEFAULT)))
    except (TypeError, ValueError):
        days = ANALYTICS_DAYS_DEFAULT
    return render_template("analytics.html", user=_page_user(),
                           stats=analytics.summary(days),
                           review_stats=reviews.summary(), build=BUILD)


@app.get("/review")
def review_page():
    """Public page to give the site 1 to 5 stars, or nothing."""
    user = _page_user()
    return render_template("review.html", user=user, stats=reviews.summary(), build=BUILD)


@app.post("/api/review")
def api_review():
    """Count one anonymous review: 1 to 5 stars, or a skip for nothing."""
    payload = request.get_json(silent=True)
    stars = payload.get("stars") if isinstance(payload, dict) else None
    if _private_traffic(_signed_in()):
        stats = reviews.summary()
        return jsonify({"ok": True, "thank_you": True, "owner": True,
                        "average": stats["average"], "rated": stats["rated"]})
    value = reviews._stars_value(stars)
    stats = reviews.record(value)
    _count_event("review_given" if value else "review_skipped")
    return jsonify({"ok": True, "thank_you": True, "stars": value,
                    "average": stats["average"], "rated": stats["rated"],
                    "skipped": stats["skipped"]})


ID_SCAN_MAX_AGE = 30 * 60  # seconds a camera scan stays valid for one send
ID_CAMERA_ERROR = "Take the license photos with the camera. Picture files cannot be uploaded."


def _verify_render(user, *, sent=False, error="", values=None, code=200, again=False, asked=False):
    """Render the verify page with the manual license check."""
    check = idcheck.get(user["id"])
    has_check = bool(check.get("status"))
    if not has_check and check.get("submitted_at"):
        has_check = True
    paused = idcheck.paused()
    change = idcheck.can_change(check)
    # A new camera check can start right on this page when the saved check is
    # not locked: no check yet, a check waiting for review or refused, or a
    # verified check the owner allowed to change. Only a locked check hides
    # the camera. No other screen is needed to take the license again. A pause
    # hides the camera and the send forms for every member.
    camera = bool(change) and not paused
    if values is None:
        if has_check and not camera:
            values = {field: check.get(field, "") for field in idcheck.FIELDS}
        else:
            values = {field: "" for field in idcheck.FIELDS}
    html = render_template("verify.html", user=user, check=check, values=values,
                           my_key=profiles.key(user["id"]), has_check=has_check,
                           again=camera, sent=sent, error=error, build=BUILD,
                           change=check.get("change_request") or {},
                           locked=not change, asked=asked, paused=paused,
                           paused_message=idcheck.PAUSED_MESSAGE)
    return html, code


def _camera_front_ok(front_raw) -> bool:
    """True when the posted front picture is the one the camera just scanned."""
    scan = session.get("id_scan")
    if not isinstance(scan, dict):
        return False
    try:
        digest = idcheck.image_digest(front_raw)
        age = time.time() - float(scan.get("at") or 0)
    except (TypeError, ValueError):
        return False
    if not (0 <= age <= ID_SCAN_MAX_AGE):
        return False
    return digest == str(scan.get("digest") or "")


@app.get("/verify")
def verify_page():
    """Signed-in member checks their ID and address with their license pictures."""
    user = _page_user()
    if not user:
        return redirect("/login?next=/verify")
    return _verify_render(user, sent=request.args.get("sent") == "1",
                          again=request.args.get("again") == "1",
                          asked=request.args.get("change") == "1")


@app.post("/verify/change-request")
def verify_change_request():
    """Member asks the owner for a change to a verified (no error) check."""
    user = _page_user()
    if not user:
        return redirect("/login?next=/verify")
    if idcheck.paused():
        return _verify_render(user, error=idcheck.PAUSED_MESSAGE, code=503)
    key = profiles.key(user["id"])
    try:
        record = idcheck.request_change(key, request.form.get("note"))
    except ValueError as exc:
        return _verify_render(user, error=str(exc), code=400)
    _count_event("id_change_request", user)
    if not _private_owner(user):
        change = record["change_request"]
        member = str(user.get("name") or "").strip() or "A member"
        sent = notify.send_change_request(member, change["note"], change["at"])
        idcheck.mark_change_emailed(key, sent)
        if not sent:
            app.logger.warning("owner mail for the change request was not sent")
        try:
            push.send_owner_push("License check change request: " + member,
                                 change["note"], "/id-checks")
        except Exception:
            app.logger.warning("owner phone alert for the change request failed", exc_info=True)
    return redirect("/dashboard?verify=change")


@app.post("/verify")
def verify_submit():
    """Save the license pictures and typed address as a pending manual address check."""
    user = _page_user()
    if not user:
        return redirect("/login?next=/verify")
    if idcheck.paused():
        return _verify_render(user, error=idcheck.PAUSED_MESSAGE, code=503,
                              again=idcheck.can_change(idcheck.get(user["id"])))
    if not idcheck.can_change(idcheck.get(user["id"])):
        return _verify_render(user, error=idcheck.LOCKED_MESSAGE, code=403)
    values = {field: str(request.form.get(field) or "") for field in idcheck.FIELDS}
    front = request.files.get("license_front")
    back = request.files.get("license_back")
    front_raw = front.read(idcheck.MAX_IMAGE_BYTES + 1) if front else b""
    back_raw = back.read(idcheck.MAX_IMAGE_BYTES + 1) if back else b""
    try:
        idcheck.clean_fields(values)
    except ValueError as exc:
        return _verify_render(user, values=values, error=str(exc), code=400, again=True)
    if not front_raw or not back_raw:
        return _verify_render(user, values=values, code=400, again=True,
                              error="send both the front and the back of the license")
    if not _camera_front_ok(front_raw):
        return _verify_render(user, values=values, error=ID_CAMERA_ERROR, code=400, again=True)
    refused = False
    for side_name, raw in (("front", front_raw), ("back", back_raw)):
        verdict = _scan_picture(raw, "license_" + side_name, user=user, route="/verify")
        refused = refused or bool(verdict.get("blocked"))
    if refused:
        return _verify_render(user, values=values, code=400, again=True,
                              error="Those license pictures could not be accepted. Try again with clear pictures of your license.")
    address_record = postal.check_address(values.get("address"), values.get("city"),
                                           values.get("state"), values.get("zip"))
    name_record = namecheck.check_name(values.get("address"), values.get("city"),
                                       values.get("state"), values.get("zip"),
                                       values.get("last_name"), values.get("first_name"))
    try:
        idcheck.submit(user["id"], values, front_raw, back_raw,
                       postal=address_record, name_check=name_record)
    except ValueError as exc:
        return _verify_render(user, values=values, error=str(exc), code=400, again=True)
    session.pop("id_scan", None)
    _count_event("id_check_sent", user)
    if not _private_owner(user):
        try:
            key = profiles.key(user["id"])
            link = _site_base() + "/id-checks/" + key
            member = str(user.get("name") or "").strip() or "A member"
            if not notify.send_new_id_check(member, user.get("email") or "", link):
                app.logger.warning("owner mail for the license check was not sent")
            push.send_owner_push("New license check: " + member,
                                 "Tap to see the license and form fields.",
                                 "/id-checks/" + key)
        except Exception:
            app.logger.warning("owner notice for the license check failed", exc_info=True)
    return redirect("/dashboard?verify=sent")


@app.post("/verify/scan")
def verify_scan():
    """Read the printed name and address on a license front picture. The picture is not kept."""
    user = _signed_in()
    if not user:
        return jsonify({"ok": False, "error": "sign in before reading a license"}), 401
    if idcheck.paused():
        return jsonify({"ok": False, "error": idcheck.PAUSED_MESSAGE}), 503
    front = request.files.get("license_front")
    front_raw = front.read(idcheck.MAX_IMAGE_BYTES + 1) if front else b""
    verdict = _scan_picture(front_raw, "license_scan", user=user, route="/verify/scan")
    if verdict.get("blocked"):
        return jsonify({"ok": False, "error": "That picture cannot be used."}), 400
    try:
        fields, digest = idcheck.scan_license_with_digest(front_raw)
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except idcheck.OcrUnavailable:
        return jsonify({"ok": False,
                        "error": "The text reader is not ready. Type the fields by hand."}), 503
    if not fields:
        # The photo is not clear enough to read: do not keep it for a send.
        return jsonify({"ok": True, "clear": False, "fields": {},
                        "error": "The front photo is not clear enough to read."})
    session["id_scan"] = {"digest": digest, "at": time.time()}
    return jsonify({"ok": True, "clear": True, "fields": fields})


@app.get("/id-check/<user_key>/<side>")
def id_check_photo(user_key, side):
    """One license picture, shown only to its own account and the owner account."""
    user = _page_user()
    if not user or side not in ("front", "back") or not profiles.valid_key(user_key):
        abort(404)
    if not (_private_owner(user) or profiles.key(user["id"]) == user_key):
        abort(404)
    folder = idcheck.folder() / user_key
    if not (folder / (side + ".webp")).is_file():
        abort(404)
    response = send_from_directory(str(folder), side + ".webp", max_age=0)
    response.headers["Cache-Control"] = "private, no-store"
    return response


@app.get("/id-checks")
def id_checks_page():
    """Owner list of address checks with the license front and back."""
    user = _page_user()
    _owner_only(user)
    return render_template("id_checks.html", user=user, checks=idcheck.list_records(),
                           build=BUILD)


@app.get("/id-checks/<user_key>")
def id_check_detail(user_key):
    """Owner details of one address check, with paging through all checks."""
    user = _page_user()
    _owner_only(user)
    rows = idcheck.list_records()
    keys = [row["key"] for row in rows]
    if user_key not in keys:
        abort(404)
    position = keys.index(user_key)
    item = rows[position]
    if not item.get("submitted_at"):
        abort(404)
    prev_url = ("/id-checks/" + keys[position - 1]) if position > 0 else ""
    next_url = ("/id-checks/" + keys[position + 1]) if position + 1 < len(keys) else ""
    waiting = sum(1 for row in rows if row.get("status") == "pending")
    return render_template("id_check_detail.html", user=user, item=item,
                           verify=idcheck.verify_license(user_key),
                           prev_url=prev_url, next_url=next_url,
                           position=position + 1, total=len(keys), waiting=waiting,
                           build=BUILD)


@app.post("/id-checks/<user_key>")
def id_check_review(user_key):
    """Owner marks one address check verified or rejected."""
    user = _page_user()
    _owner_only(user)
    decision = str(request.form.get("decision") or "").strip().lower()
    note = str(request.form.get("note") or "")
    try:
        record = idcheck.review(user_key, decision, note)
    except ValueError:
        abort(400)
    if record is None:
        abort(404)
    idcheck.set_name_confirmed(user_key, bool(request.form.get("name_confirmed")))
    if request.form.get("next") == "1":
        # From the details page: jump to the next check that still waits for review.
        for row in idcheck.list_records():
            if row.get("status") == "pending" and row["key"] != user_key:
                return redirect("/id-checks/" + row["key"])
    return redirect("/id-checks")


@app.post("/id-checks/<user_key>/change")
def id_check_change(user_key):
    """Owner allows or denies one change request on a verified check."""
    user = _page_user()
    _owner_only(user)
    decision = str(request.form.get("decision") or "").strip().lower()
    if decision not in ("allow", "deny"):
        abort(400)
    reply = str(request.form.get("note") or "")
    if idcheck.decide_change(user_key, decision == "allow", reply) is None:
        abort(404)
    return redirect("/id-checks")


@app.post("/id-checks/<user_key>/postal")
def id_check_postal(user_key):
    """Owner checks one saved license address against US address records again."""
    user = _page_user()
    _owner_only(user)
    record = idcheck.get_by_key(user_key)
    if not record.get("submitted_at"):
        abort(404)
    result = postal.check_address(record.get("address"), record.get("city"),
                                  record.get("state"), record.get("zip"))
    name_result = namecheck.check_name(record.get("address"), record.get("city"),
                                       record.get("state"), record.get("zip"),
                                       record.get("last_name"), record.get("first_name"))
    if idcheck.set_checks(user_key, postal=result, name_check=name_result) is None:
        abort(404)
    return redirect("/id-checks")


@app.get("/sitemap.xml")
def sitemap_xml():
    """XML sitemap: public pages and every card for sale."""
    base = (_legal()["site_url"] or SITE_URL_FALLBACK).rstrip("/")
    entries = []
    for path, changefreq, priority in (
        ("/", "daily", "1.0"),
        ("/grader", "weekly", "0.9"),
        ("/card", "weekly", "0.8"),
        ("/cgstore", "daily", "0.9"),
        ("/trade", "daily", "0.9"),
        ("/search", "weekly", "0.8"),
        ("/wanted", "daily", "0.8"),
        ("/guide", "monthly", "0.7"),
        ("/card-grading", "monthly", "0.8"),
        ("/slab-lookup", "monthly", "0.6"),
        ("/forms", "monthly", "0.5"),
        ("/pay", "monthly", "0.6"),
        ("/assistant", "monthly", "0.4"),
        ("/review", "monthly", "0.3"),
        ("/users", "daily", "0.5"),
        ("/analytics", "weekly", "0.3"),
        ("/login", "monthly", "0.3"),
        ("/join", "monthly", "0.5"),
        ("/buyer-protection", "yearly", "0.4"),
        ("/seller-protection", "yearly", "0.4"),
        ("/shipping-returns", "yearly", "0.4"),
        ("/terms", "yearly", "0.3"),
        ("/privacy", "yearly", "0.3"),
    ):
        entries.append((base + path, changefreq, priority))
    seen = set()
    for row in browse.listings():
        detail_url = str(row.get("detail_url") or "")
        if detail_url.startswith("/trade/card/"):
            loc = base + detail_url
            if loc not in seen:
                seen.add(loc)
                entries.append((loc, "weekly", "0.6"))
    parts = ['<?xml version="1.0" encoding="UTF-8"?>',
             '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
    for loc, changefreq, priority in entries:
        parts.append("  <url>")
        parts.append("    <loc>%s</loc>" % xml_escape(loc))
        parts.append("    <changefreq>%s</changefreq>" % changefreq)
        parts.append("    <priority>%s</priority>" % priority)
        parts.append("  </url>")
    parts.append("</urlset>")
    return Response("\n".join(parts) + "\n", mimetype="application/xml")


def _minify_css(css):
    """Remove CSS comments and extra whitespace without changing strings."""
    out = []
    i = 0
    quote = ""
    while i < len(css):
        ch = css[i]
        if quote:
            out.append(ch)
            if ch == "\\" and i + 1 < len(css):
                out.append(css[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = ""
            i += 1
            continue
        if ch in "\"'":
            quote = ch
            out.append(ch)
            i += 1
            continue
        if ch == "/" and i + 1 < len(css) and css[i + 1] == "*":
            end = css.find("*/", i + 2)
            if end == -1:
                break
            out.append(" ")
            i = end + 2
            continue
        if ch.isspace():
            if out and not out[-1].isspace() and out[-1] not in "{;,":
                out.append(" ")
            i += 1
            continue
        if ch in "{;},":
            while out and out[-1] == " ":
                out.pop()
            out.append(ch)
            i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out).strip()


@lru_cache(maxsize=8)
def _css_bundle_text(key):
    """Join and minify the CSS files for one bundle in load order."""
    names = CSS_BUNDLES.get(key)
    if not names:
        return None
    folder = app.static_folder
    parts = []
    for name in names:
        with open(os.path.join(folder, name), encoding="utf-8") as fh:
            parts.append(fh.read())
    return _minify_css("\n".join(parts))


@app.get("/assets/<key>.css")
def css_bundle_asset(key):
    """Serve one combined, cacheable CSS file for a page bundle."""
    body = _css_bundle_text(key)
    if body is None:
        abort(404)
    resp = Response(body, mimetype="text/css")
    resp.headers["Cache-Control"] = PUBLIC_ASSET_CACHE
    return resp


@app.post("/csp-report/")
@app.post("/csp-report")
def csp_report():
    """Accept report-only CSP reports. No report body is kept."""
    return "", 204


@app.get("/robots.txt")
def robots_txt():
    """Crawler rules for public pages, with the sitemap address."""
    base = (_legal()["site_url"] or SITE_URL_FALLBACK).rstrip("/")
    lines = [
        "User-agent: *",
        "Allow: /",
        "",
        "Sitemap: %s/sitemap.xml" % base,
    ]
    return Response("\n".join(lines) + "\n", mimetype="text/plain")


@app.get("/" + INDEXNOW_KEY + ".txt")
def indexnow_key_file():
    """IndexNow key file at the site root; its name and text are the key."""
    response = send_from_directory(app.static_folder, INDEXNOW_KEY + ".txt", max_age=0)
    response.headers["Content-Type"] = "text/plain; charset=utf-8"
    return response


@app.get("/BingSiteAuth.xml")
def bing_site_auth():
    """Bing site verification file at the site root."""
    response = send_from_directory(app.static_folder, "BingSiteAuth.xml", max_age=0)
    response.headers["Content-Type"] = "application/xml; charset=utf-8"
    return response


@app.get("/sw.js")
def service_worker():
    """Phone app service worker at the site root, so it controls every page."""
    response = send_from_directory(app.static_folder, "sw.js", max_age=0)
    response.headers["Content-Type"] = "application/javascript; charset=utf-8"
    response.headers["Service-Worker-Allowed"] = "/"
    response.headers["Cache-Control"] = "no-cache"
    return response


@app.get("/manifest.webmanifest")
def web_app_manifest():
    """Web app manifest: lets the owner add the phone alert app to the home screen."""
    data = {
        "name": "The Card Game",
        "short_name": "Card Game",
        "description": "Card grading, cards for sale and phone alerts.",
        "start_url": "/",
        "scope": "/",
        "display": "standalone",
        "background_color": "#f4f6fa",
        "theme_color": "#ffffff",
        "icons": [
            {"src": "/static/icons/icon-192.png", "sizes": "192x192",
             "type": "image/png", "purpose": "any"},
            {"src": "/static/icons/icon-512.png", "sizes": "512x512",
             "type": "image/png", "purpose": "any"},
        ],
    }
    response = jsonify(data)
    response.headers["Content-Type"] = "application/manifest+json"
    return response


@app.get("/alerts")
def owner_alerts_page():
    """Phone alert setup for the signed-in member (and owner panels for the owner)."""
    user = _page_user()
    if not user:
        return redirect("/login?next=/alerts")
    my_key = profiles.key(user["id"])
    owner = _private_owner(user)
    profile = profiles.read(user["id"]) or {}
    return render_template("alerts.html", user=user, build=BUILD,
                           is_owner=owner,
                           push_ready=push.configured(),
                           push_public_key=push.public_key(),
                           push_count=len(push.subscriptions(my_key)),
                           wanted_cards=[wanted.decorate(row) for row in wanted.list_for(my_key)],
                           notify_prefs=member_notify.get_prefs(my_key),
                           notify_email=str(profile.get("email") or user.get("email") or ""),
                           member_mail_ready=notify.member_mail_ready(),
                           prefs_saved=request.args.get("prefs") == "saved",
                           price_alerts=card_prices.recent_alerts() if owner else [])


@app.post("/notifications")
def notification_prefs():
    """Save the signed-in member's opt-in email and phone notifications."""
    user = _page_user()
    if not user:
        return redirect("/login?next=/alerts")
    my_key = profiles.key(user["id"])
    member_notify.save_prefs(my_key, {
        "grading_reminder": request.form.get("grading_reminder") == "1",
        "new_cards": request.form.get("new_cards") == "1",
        "deals": request.form.get("deals") == "1",
    })
    return redirect("/alerts?prefs=saved")


def _push_account():
    """(signed-in user, profile key) for the push JSON routes, or (None, None)."""
    user = _signed_in()
    if not user:
        return None, None
    _remember_user(user)
    return user, profiles.key(user["id"])


@app.get("/api/push/key")
def push_key():
    """Public push key for the startup notification request."""
    return jsonify({"configured": push.configured(), "public_key": push.public_key()})


@app.post("/api/push/subscribe")
def push_subscribe():
    """Save the push subscription of one signed-in member's phone."""
    user, my_key = _push_account()
    if not user:
        return jsonify({"ok": False, "error": "Sign in to turn on phone alerts."}), 401
    sub = push.add_subscription(request.get_json(silent=True) or {}, my_key)
    if not sub:
        return jsonify({"ok": False, "error": "That alert setup is not valid."}), 400
    return jsonify({"ok": True, "count": len(push.subscriptions(my_key))})


@app.post("/api/push/remove")
def push_remove():
    """Forget the push subscription of one phone of the signed-in member."""
    user, my_key = _push_account()
    if not user:
        return jsonify({"ok": False, "error": "Sign in first."}), 401
    data = request.get_json(silent=True) or {}
    push.remove_subscription(data.get("endpoint") or "", my_key)
    return jsonify({"ok": True, "count": len(push.subscriptions(my_key))})


@app.post("/api/push/test")
def push_test():
    """Send one test alert to the signed-in member's saved phones."""
    user, my_key = _push_account()
    if not user:
        return jsonify({"ok": False, "error": "Sign in first."}), 401
    if _private_owner(user):
        sent = push.send_owner_push("CG owner alerts are on",
                                    "This is a test. Sales, wanted cards and owner checks will show here.",
                                    "/alerts")
    else:
        sent = push.send_user_push(my_key, "CG phone alerts are on",
                                   "This is a test. Sales and wanted cards will show here.",
                                   "/alerts", tag="cg-alert")
    return jsonify({"ok": True, "sent": sent, "configured": push.configured()})


@app.post("/wanted/toggle")
def wanted_toggle():
    """Add or remove one card from the signed-in member's wanted cards."""
    user = _page_user()
    owner_key = str(request.form.get("owner_key") or "")
    item_id = str(request.form.get("item_id") or "")
    back = str(request.form.get("back") or "/trade")
    if not back.startswith("/") or back.startswith("//"):
        back = "/trade"
    if not user:
        return redirect("/login?next=" + quote(back))
    _profile, card, _my_key, is_self = _card_for_detail_page(user, owner_key, item_id)
    if is_self:
        return redirect(back)
    added, row = wanted.toggle(profiles.key(user["id"]), card)
    if added:
        guide = _wanted_price_lookup(card)
        if guide:
            wanted.set_price_guide(profiles.key(user["id"]), str(row.get("id") or ""), guide)
    _count_event("card_wanted" if added else "card_unwanted", user)
    return redirect(back)


@app.post("/wanted/remove")
def wanted_remove():
    """Remove one card from the signed-in member's wanted list."""
    user = _page_user()
    if not user:
        return redirect("/login?next=/alerts")
    back = str(request.form.get("back") or "/alerts")
    if not back.startswith("/") or back.startswith("//"):
        back = "/alerts"
    wanted.remove(profiles.key(user["id"]), str(request.form.get("want_id") or ""))
    return redirect(back)


@app.get("/wanted/new")
def wanted_new():
    """Check the Sports Card Pro picture and grade minimum before adding a wanted card."""
    user = _page_user()
    owner_key = str(request.args.get("owner_key") or "")
    item_id = str(request.args.get("item_id") or "")
    if not user:
        return redirect("/login?next=" + quote(request.full_path.rstrip("?")))
    _profile, card, my_key, is_self = _card_for_detail_page(user, owner_key, item_id)
    if is_self:
        return redirect("/trade/card/%s/%s" % (owner_key, item_id))
    row = wanted.card_row(card)
    ref = card_prices.wanted_reference(card)
    if ref.get("image") and not wanted.has_image(row["id"]):
        raw = card_prices.wanted_image(ref["image"])
        if raw:
            wanted.save_image(row["id"], raw)
    existing = next((item for item in wanted.list_for(my_key)
                     if str(item.get("id") or "") == row["id"]), None)
    grade = existing.get("min_grade") if existing else ""
    grade = "" if wanted.clean_min_grade(grade) is None else ("%g" % wanted.clean_min_grade(grade))
    photo_url = ""
    photo_crop_url = ""
    photo = str(card.get("photo") or "")
    if photo and _photo_ok(photo):
        photo_url = "/trade/photo/%s/%s" % (owner_key, quote(photo))
    photo_crop_url = _card_crop_urls(card, owner_key, is_self).get("crop_plain_url") or ""
    image_local = ("/wanted/image/%s.webp" % row["id"]) if wanted.has_image(row["id"]) else ""
    return render_template("wanted_confirm.html", user=user, build=BUILD,
                           card=card, owner_key=owner_key, item_id=item_id,
                           row=row, ref=ref, photo_url=photo_url,
                           photo_crop_url=photo_crop_url,
                           image_local=image_local, min_grade=grade,
                           existing=bool(existing),
                           error=str(request.args.get("error") or ""),
                           back="/trade/card/%s/%s" % (owner_key, item_id))


@app.post("/wanted/add")
def wanted_add():
    """Save a wanted card after the member checks the picture and grade minimum."""
    user = _page_user()
    owner_key = str(request.form.get("owner_key") or "")
    item_id = str(request.form.get("item_id") or "")
    back = "/trade/card/%s/%s" % (owner_key, item_id)
    if not user:
        return redirect("/login?next=" + quote(back))
    _profile, card, my_key, is_self = _card_for_detail_page(user, owner_key, item_id)
    if is_self:
        return redirect(back)
    check_url = "/wanted/new?owner_key=%s&item_id=%s" % (quote(owner_key), quote(item_id))
    if str(request.form.get("confirm") or "") != "1":
        return redirect(check_url + "&error=confirm")
    raw_grade = str(request.form.get("min_grade") or "").strip()
    min_grade = wanted.clean_min_grade(raw_grade)
    if raw_grade and min_grade is None:
        return redirect(check_url + "&error=grade")
    ref = card_prices.wanted_reference(card)
    ident = wanted.card_row(card)["id"]
    image_bytes = b""
    if ref.get("image") and not wanted.has_image(ident):
        image_bytes = card_prices.wanted_image(ref["image"])
    guide = _wanted_price_lookup(card, ref=ref)
    added, _row = wanted.add(my_key, card, min_grade=min_grade, scp=ref,
                             image_bytes=image_bytes, price_guide=guide)
    if added:
        _count_event("card_wanted", user)
    return redirect(back)


@app.get("/wanted/image/<want_id>.webp")
def wanted_image_file(want_id):
    """Saved Sports Card Pro picture copy for one wanted card."""
    want_id = str(want_id or "")
    if len(want_id) != 16 or any(ch not in "0123456789abcdef" for ch in want_id):
        abort(404)
    target = wanted.image_path(want_id)
    if not target.is_file():
        abort(404)
    return send_from_directory(str(target.parent), target.name, max_age=3600)


WANTED_PAGE_SIZE = 40


def _wanted_form_default() -> dict:
    return {"name": "", "year": "", "set": "", "maker": "", "number": "", "min_grade": ""}


def _wanted_price_lookup(card, ref=None) -> dict:
    """Sports Card Pro raw and graded prices for a wanted card, or {}."""
    try:
        return card_prices.wanted_price_guide(card, ref=ref) or {}
    except Exception:
        app.logger.warning("wanted card price lookup failed", exc_info=True)
        return {}


def _wanted_render(user, query="", custom_error="", custom_form=None,
                   custom_saved=False, custom_picture=False, page=1, status=200):
    """Render the public wanted list 40 cards at a time, with Load more."""
    all_rows = wanted.summary(query)
    total = len(all_rows)
    pages = max(1, (total + WANTED_PAGE_SIZE - 1) // WANTED_PAGE_SIZE)
    try:
        page = int(page or 1)
    except (TypeError, ValueError):
        page = 1
    page = min(max(page, 1), pages)
    start = (page - 1) * WANTED_PAGE_SIZE
    rows = all_rows[start:start + WANTED_PAGE_SIZE]
    my_ids = wanted.ids_for(profiles.key(user["id"])) if user else set()
    for row in rows:
        row["mine"] = str(row.get("id") or "") in my_ids
    next_url = ""
    if page < pages:
        params = {}
        if query:
            params["q"] = query
        params["page"] = page + 1
        next_url = "/wanted?" + urlencode(params)
    return render_template("wanted.html", user=user, build=BUILD,
                           query=query, rows=rows, custom_error=custom_error,
                           custom_form=custom_form or _wanted_form_default(),
                           custom_saved=custom_saved,
                           custom_picture=custom_picture,
                           page=page, pages=pages, total=total,
                           page_size=WANTED_PAGE_SIZE, next_url=next_url), status


@app.get("/wanted")
def wanted_page():
    """Public, searchable list of cards members want, so sellers can list them."""
    user = _page_user()
    query = " ".join(str(request.args.get("q") or "").split())[:80]
    custom = str(request.args.get("custom") or "")
    try:
        page = int(request.args.get("page") or 1)
    except (TypeError, ValueError):
        page = 1
    return _wanted_render(user, query=query, page=page,
                          custom_saved=custom in ("saved", "saved_nopic"),
                          custom_picture=custom == "saved")


def _wanted_custom_card(form: dict) -> dict:
    card = {"name": form["name"], "year": form["year"], "set": form["set"],
            "number": form["number"]}
    if form.get("maker"):
        card["maker"] = form["maker"]
    return card


def _wanted_verify_items(lookup: dict) -> list:
    """Prepare up to five Sports Card Pro answers for the verify page."""
    raw = lookup.get("candidates") if isinstance(lookup, dict) else None
    if not raw and isinstance(lookup, dict) and lookup.get("product_id"):
        raw = [lookup]
    items = []
    for candidate in (raw or [])[:5]:
        if not isinstance(candidate, dict) or not candidate.get("product_id"):
            continue
        details = {
            "name": candidate.get("name") or "",
            "year": candidate.get("year") or "",
            "set": candidate.get("set") or "",
            "maker": candidate.get("maker") or "",
            "number": candidate.get("number") or "",
        }
        row = wanted.card_row(details)
        if candidate.get("image") and not wanted.has_image(row["id"]):
            try:
                raw_image = card_prices.wanted_image(candidate["image"])
            except Exception:
                raw_image = b""
            if raw_image:
                wanted.save_image(row["id"], raw_image)
        image_local = ("/wanted/image/%s.webp" % row["id"]) \
            if wanted.has_image(row["id"]) else ""
        items.append({"candidate": details, "ref": candidate,
                      "image_local": image_local})
    return items


@app.post("/wanted/custom")
def wanted_custom_add():
    """Add a wanted card by hand, even when the card has no page on this site.

    When the card number is empty, Sports Card Pro is searched by name and the
    card page is scraped for the year, maker and card number. The member checks
    those details first. A No answer sends them back to add more info.
    """
    user = _page_user()
    if not user:
        return redirect("/login?next=/wanted")
    form = {
        "name": " ".join(str(request.form.get("name") or "").split())[:100],
        "year": " ".join(str(request.form.get("year") or "").split())[:20],
        "set": " ".join(str(request.form.get("set") or "").split())[:80],
        "maker": " ".join(str(request.form.get("maker") or "").split())[:80],
        "number": " ".join(str(request.form.get("number") or "").split())[:30],
        "min_grade": str(request.form.get("min_grade") or "").strip()[:10],
    }
    if not form["name"]:
        return _wanted_render(user, custom_error="name", custom_form=form, status=400)
    min_grade = wanted.clean_min_grade(form["min_grade"])
    if form["min_grade"] and min_grade is None:
        return _wanted_render(user, custom_error="grade", custom_form=form, status=400)
    confirm = str(request.form.get("confirm") or "").strip()
    if confirm == "0":
        original = {
            "name": form["name"],
            "year": " ".join(str(request.form.get("user_year") or "").split())[:20],
            "set": " ".join(str(request.form.get("user_set") or "").split())[:80],
            "maker": " ".join(str(request.form.get("user_maker") or "").split())[:80],
            "number": " ".join(str(request.form.get("user_number") or "").split())[:30],
            "min_grade": form["min_grade"],
        }
        return _wanted_render(user, custom_error="more_info", custom_form=original,
                              status=400)
    if not confirm and not form["number"]:
        lookup = {}
        try:
            lookup = card_prices.lookup_card_by_name(_wanted_custom_card(form))
        except Exception:
            app.logger.warning("wanted card name lookup failed", exc_info=True)
            lookup = {}
        verify_items = _wanted_verify_items(lookup)
        if verify_items:
            first = verify_items[0]
            return render_template("wanted_verify.html", user=user, build=BUILD,
                                   original=form, candidates=verify_items,
                                   candidate=first["candidate"], ref=first["ref"],
                                   min_grade=form["min_grade"],
                                   image_local=first["image_local"],
                                   back="/wanted")
    card = _wanted_custom_card(form)
    guide = {}
    image_bytes = b""
    # Sports Card Pro needs a card number to find the right printed card.
    if form["number"]:
        guide = _wanted_price_lookup(card)
        if guide.get("image"):
            image_bytes = card_prices.wanted_image(guide["image"])
    scp = guide if (guide.get("product_id") or guide.get("url")
                    or guide.get("image")) else None
    added, row = wanted.add(profiles.key(user["id"]), card, min_grade=min_grade,
                            scp=scp, image_bytes=image_bytes, price_guide=guide)
    _count_event("card_wanted" if added else "card_wanted_updated", user)
    ident = str((row or {}).get("id") or wanted.card_row(card)["id"])
    return redirect("/wanted?custom=" + ("saved" if wanted.has_image(ident)
                                        else "saved_nopic"))


def _card_title(card: dict) -> str:
    """Short card title for a notification: year set name #number."""
    parts = [str(card.get("name") or "").strip(), str(card.get("number") or "").strip(),
             str(card.get("year") or "").strip(), str(card.get("set") or "").strip()]
    name = parts[0] or "Card"
    text = name + ((" #" + parts[1]) if parts[1] else "")
    extra = " ".join(part for part in (parts[2], parts[3]) if part)
    if extra:
        text += " · " + extra
    return text[:120]


SALE_PHOTO_DAYS = 14


def _sale_photo_folder():
    path = accounts.root() / "sale_photos"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _make_sale_photo_token(owner_key: str, photo: str, buyer_key: str, seller_key: str) -> str:
    """Private, expiring token URL for one sold card photo in the sale pushes."""
    if not profiles.valid_key(owner_key) or not _photo_ok(photo):
        return ""
    now = dt.datetime.now(dt.timezone.utc)
    stamp = "%Y-%m-%dT%H:%M:%SZ"
    token = os.urandom(16).hex()
    record = {
        "owner_key": owner_key, "photo": photo,
        "seller_key": seller_key, "buyer_key": buyer_key,
        "created": now.strftime(stamp),
        "expires": (now + dt.timedelta(days=SALE_PHOTO_DAYS)).strftime(stamp),
    }
    folder = _sale_photo_folder()
    target = folder / (token + ".json")
    temp = target.with_name(target.name + ".%d.tmp" % os.getpid())
    temp.write_text(json.dumps(record), encoding="utf-8")
    os.replace(temp, target)
    # Remove old expired token records so the folder does not grow.
    cutoff = now.strftime(stamp)
    for old in folder.glob("*.json"):
        try:
            row = json.loads(old.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if str(row.get("expires") or "") and str(row["expires"]) < cutoff:
            try:
                old.unlink()
            except OSError:
                pass
    return token


@app.get("/sale-photo/<token>")
def sale_photo(token):
    """One sold card photo for its private push URL (no public listing)."""
    token = str(token or "")
    if len(token) != 32 or any(ch not in "0123456789abcdef" for ch in token):
        abort(404)
    target = _sale_photo_folder() / (token + ".json")
    try:
        record = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        abort(404)
    now_text = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if not str(record.get("expires") or "") or str(record["expires"]) <= now_text:
        abort(404)
    owner_key = str(record.get("owner_key") or "")
    photo = str(record.get("photo") or "")
    if not profiles.valid_key(owner_key) or not _photo_ok(photo):
        abort(404)
    folder = pictures.folder_by_key(owner_key)
    if not os.path.isfile(os.path.join(str(folder), photo)):
        abort(404)
    response = send_from_directory(str(folder), photo, max_age=0)
    response.headers["Cache-Control"] = "private, no-store"
    return response


def _push_sale_alerts(sale: dict, card: dict, seller_key: str, buyer_key: str) -> int:
    """Phone push for a paid sale: seller, buyer (with the card picture) and the owner phones."""
    title = str(sale.get("title") or "").strip() or _card_title(card)
    amount = sale.get("amount")
    try:
        amount_text = "$%.2f" % float(amount)
    except (TypeError, ValueError):
        amount_text = ""
    card_id = str(card.get("id") or sale.get("card_id") or "")
    url = "/trade/card/%s/%s" % (seller_key, card_id)
    # The sold card photo is no longer on the public trade photo route. The
    # seller and buyer pushes get a private token URL that expires after a time.
    image = ""
    photo = str(card.get("photo") or "")
    if seller_key and photo:
        token = _make_sale_photo_token(seller_key, photo, buyer_key, seller_key)
        if token:
            image = _site_base() + "/sale-photo/" + token
    sent = 0
    if seller_key:
        sent += push.send_user_push(seller_key, "Your card sold",
                                    title + ((" for " + amount_text) if amount_text else ""),
                                    url, image=image, tag="cg-sale")
    if buyer_key and buyer_key != seller_key:
        sent += push.send_user_push(buyer_key, "Purchase complete",
                                    title + ((" for " + amount_text) if amount_text else ""),
                                    url, image=image, tag="cg-sale")
    sent += push.send_owner_push("New card sale",
                                 title + ((" for " + amount_text) if amount_text else ""),
                                 url, image="")
    return sent


def _push_wanted_listing(user, cards: list, item_id: str) -> int:
    """Phone push to every member who wants a card that just went up for sale."""
    my_key = profiles.key(user["id"])
    card = next((row for row in cards if str(row.get("id") or "") == str(item_id or "")), None)
    if card is None:
        return 0
    if not card.get("for_sale") or card.get("sold"):
        return 0
    hits = wanted.find_watchers(card, exclude_key=my_key)
    if not hits:
        return 0
    url = "/trade/card/%s/%s" % (my_key, card.get("id") or "")
    photo = str(card.get("photo") or "")
    image = ""
    if photo and _photo_ok(photo):
        image = _site_base() + "/trade/photo/%s/%s" % (my_key, quote(photo))
    price = card.get("price")
    body = "Now for sale"
    if price is not None:
        try:
            body = "For sale for $%.2f" % float(price)
        except (TypeError, ValueError):
            pass
    title = "A card you want is for sale: " + _card_title(card)
    sent = 0
    for watcher_key, _row in hits:
        sent += push.send_user_push(watcher_key, title, body, url, image=image, tag="cg-wanted")
    return sent


@app.get("/users")
def users_page():
    """Live user counts, signed-in accounts and paying accounts."""
    user = _page_user()
    return render_template("users.html", user=user, stats=presence.summary(),
                           accounts=usage.account_counts(), build=BUILD)


@app.get("/api/users")
def users_api():
    """The live user counts and account totals as JSON, for the user count page."""
    data = presence.summary()
    data.update(usage.account_counts())
    return jsonify(data)


MODERATION_NOTICES = {
    "action-saved": "Moderation action saved with its decision marker and outcome.",
    "complaint-closed": "Complaint closed with its decision marker and outcome.",
    "other-added": "Other account added to the complaint.",
    "moderator-added": "Moderator added.",
    "moderator-removed": "Moderator removed.",
}
MODERATION_ERRORS = {
    "choose-decision": "Choose a decision marker for the complaint.",
    "choose-account": "Choose a valid account.",
    "complaint-not-found": "That complaint no longer exists.",
    "already-other": "That account is already on this complaint.",
    "already-moderator": "That account is already a moderator.",
    "own-account": "Use your own account menu for your own account.",
    "not-moderator": "That account is not a moderator.",
}


def _actor_name(user, actor_key: str) -> str:
    """Display name of the signed-in staff account."""
    profile = profiles.read_by_key(actor_key) or {}
    return profile.get("name") or user.get("name") or user.get("email") or "Staff"


def _owner_target(profile) -> bool:
    """True for the admin account, which moderation cannot change."""
    email = str((profile or {}).get("email") or "").strip().lower()
    return bool(email) and email in usage.UNLIMITED_EMAILS


def _resolve_other_users(text: str, skip_keys=()) -> list:
    """Profiles named in the optional other-people field of a complaint."""
    wanted = [part.strip() for part in str(text or "").replace("\n", ",")
              .replace(";", ",").split(",")]
    wanted = [part[:120] for part in wanted if part][:20]
    if not wanted:
        return []
    by_email, by_name, by_key = {}, {}, {}
    for profile in profiles.list_profiles():
        key = str(profile.get("key") or "")
        by_key[key] = profile
        email = str(profile.get("email") or "").strip().lower()
        if email:
            by_email[email] = profile
        name = str(profile.get("name") or "").strip().lower()
        if name:
            by_name[name] = profile
    skip = {str(key or "") for key in skip_keys}
    rows, seen = [], set()
    for part in wanted:
        low = part.lower()
        found = by_email.get(low) or by_key.get(low) or by_name.get(low)
        if not found:
            continue
        key = str(found.get("key") or "")
        if key in skip or key in seen:
            continue
        seen.add(key)
        rows.append({"key": key, "name": found.get("name") or "User"})
    return rows


@app.get("/mod-status")
def moderation_status_page():
    """Page shown to a suspended or banned account."""
    user = _page_user()
    if not user:
        return redirect("/login")
    my_key = profiles.key(user["id"])
    state = moderation.state_of(my_key)
    if _private_owner(user) or state.get("status") not in moderation.BLOCKED_STATUSES:
        return redirect("/")
    return render_template("mod_status.html", user=user, state=state,
                           message=moderation.blocked_message(state), build=BUILD)


@app.route("/report", methods=["GET", "POST"])
def report_user_page():
    """Signed-in members file a complaint about another account."""
    user = _page_user()
    if not user:
        return redirect("/login")
    my_key = profiles.key(user["id"])
    my_name = _actor_name(user, my_key)
    if request.method == "POST":
        target_key = str(request.form.get("user") or "").strip()
        text = str(request.form.get("text") or "")
        other_text = str(request.form.get("others") or "")
        target = profiles.read_by_key(target_key) if profiles.valid_key(target_key) else None
        error = ""
        if not target or target_key == my_key:
            error = "Choose the account this complaint is about."
        elif _owner_target(target):
            error = "The admin account cannot be reported here."
        elif moderation.blocked_key(target_key):
            error = "This account is already blocked by moderation."
        if not error:
            others = _resolve_other_users(other_text, (my_key, target_key))
            try:
                complaint = moderation.file_complaint(
                    my_key, my_name, target_key, target.get("name") or "User",
                    text, other_text=other_text, other_users=others)
            except ValueError as exc:
                error = str(exc)
            else:
                _count_event("complaint", user)
                try:
                    push.send_owner_push(
                        "New complaint against " + (target.get("name") or "User"),
                        "%s: %s" % (my_name, complaint.get("text") or ""),
                        "/moderation")
                except Exception as exc:
                    app.logger.debug("complaint push skipped: %s", exc)
                return redirect("/report?user=%s&sent=1" % target_key)
        target = target or {}
        return render_template("report_user.html", user=user, target=target,
                               target_key=target_key, text=text, others=other_text,
                               error=error, sent=False, build=BUILD), 400
    target_key = str(request.args.get("user") or "").strip()
    target = profiles.read_by_key(target_key) if profiles.valid_key(target_key) else None
    error = ""
    if not target or target_key == my_key:
        error = "Open a card or a chat with the person and choose Report a user."
    elif _owner_target(target):
        error = "The admin account cannot be reported here."
    elif moderation.blocked_key(target_key):
        error = "This account is already blocked by moderation."
    return render_template("report_user.html", user=user, target=target or {},
                           target_key=target_key, text="", others="",
                           error=error, sent=bool(request.args.get("sent")),
                           build=BUILD)


def _transaction_view(sale: dict, my_key: str) -> dict | None:
    """Transaction details for a report page when this account is a party."""
    if not isinstance(sale, dict) or not my_key:
        return None
    side = userreviews.side_of(sale, my_key)
    if not side:
        return None
    other_key = userreviews.other_key(sale, side)
    person = profiles.read_by_key(other_key) or {}
    order_id = str(sale.get("order_id") or "")
    try:
        amount_text = "$%.2f" % float(sale.get("amount") or 0)
    except (TypeError, ValueError):
        amount_text = "$%s" % (sale.get("amount") or "0.00")
    title = str(sale.get("title") or "Card #%s" % (sale.get("card_id") or ""))
    seller_key = str(sale.get("seller_key") or "")
    card_id = str(sale.get("card_id") or "")
    return {
        "order_id": order_id,
        "title": title,
        "amount_text": amount_text,
        "date_text": clock.date(sale.get("paid_at")),
        "release": escrow.status_for(sale),
        "role": side,
        "other_key": other_key,
        "other_name": str(person.get("name") or "the other person"),
        "card_url": (("/trade/card/%s/%s" % (seller_key, card_id))
                     if seller_key and card_id else ""),
    }


@app.route("/report-transaction", methods=["GET", "POST"])
def report_transaction_page():
    """A buyer or seller reports one paid transaction to the moderation team."""
    user = _page_user()
    order_id = str(request.form.get("order") or request.args.get("order") or "").strip()
    if not user:
        here = "/report-transaction" + (("?order=" + quote(order_id, safe="")) if order_id else "")
        return redirect("/login?next=" + quote(here, safe="/?=&"))
    my_key = profiles.key(user["id"])
    sale = sellers.read_sale(order_id)
    tx = _transaction_view(sale, my_key) if sale else None
    if not tx:
        abort(404)
    tx["order_id"] = tx.get("order_id") or order_id
    sent = request.args.get("sent") == "1"
    error = ""
    text_value = ""
    if request.method == "POST":
        text_value = str(request.form.get("text") or "")
        other = profiles.read_by_key(tx["other_key"]) or {}
        if not tx.get("other_key"):
            error = "This transaction has no other account to report."
        elif _owner_target(other):
            error = "The admin account cannot be reported here."
        else:
            existing = next((row for row in moderation.list_complaints()
                             if row.get("kind") == moderation.KIND_TRANSACTION
                             and row.get("order_id") == tx["order_id"]
                             and row.get("reporter_key") == my_key
                             and row.get("status") in (moderation.COMPLAINT_OPEN,
                                                        moderation.COMPLAINT_REVIEWING)), None)
            if existing:
                error = "You already reported this transaction. The moderation team is reviewing it."
        if not error:
            try:
                complaint = moderation.file_complaint(
                    my_key, _actor_name(user, my_key), tx["other_key"],
                    other.get("name") or "User", text_value,
                    kind=moderation.KIND_TRANSACTION, order_id=tx["order_id"],
                    transaction_title=tx["title"], transaction_amount=tx["amount_text"],
                    reporter_role=tx["role"])
            except ValueError as exc:
                message = str(exc)
                error = ("Write what happened with this transaction in a few words."
                         if "write what happened" in message else message)
            else:
                if tx["role"] == "buyer":
                    try:
                        escrow.hold_for_problem(
                            tx["order_id"], complaint_id=str(complaint.get("id") or ""))
                    except (OSError, ValueError) as exc:
                        app.logger.warning("could not hold the sale release %s: %s",
                                           tx["order_id"], exc)
                _count_event("transaction_report", user)
                try:
                    push.send_owner_push(
                        "New transaction report: " + (tx["title"] or tx["order_id"]),
                        "%s (%s): %s" % (_actor_name(user, my_key), tx["role"],
                                         complaint.get("text") or ""),
                        "/moderation")
                except Exception as exc:
                    app.logger.debug("transaction report push skipped: %s", exc)
                return redirect("/report-transaction?order=%s&sent=1" % quote(tx["order_id"], safe=""))
        html = render_template("report_transaction.html", user=user, tx=tx,
                               text=text_value, error=error, sent=False, build=BUILD)
        return html, 400
    return render_template("report_transaction.html", user=user, tx=tx,
                           text="", error="", sent=sent, build=BUILD)


@app.route("/sale/<order_id>/ship", methods=["POST"])
def sale_mark_shipped(order_id):
    """The seller marks a paid card shipped and starts the 3-day wait."""
    user = _page_user()
    if not user:
        return redirect("/login?next=" + quote(request.path, safe="/"))
    sale = sellers.read_sale(order_id)
    if not sale:
        abort(404)
    my_key = profiles.key(user["id"])
    if str(sale.get("seller_key") or "") != my_key:
        abort(403)
    detail = _sale_detail_url(sale)
    if escrow.is_refunded(sale):
        dest = (detail + "?sale=alreadyrefunded") if detail else "/dashboard?sale=alreadyrefunded"
        return redirect(dest)
    if not escrow.is_held(sale):
        dest = (detail + "?sale=notheld") if detail else "/dashboard?sale=notheld"
        return redirect(dest)
    try:
        saved, changed = escrow.mark_shipped(order_id)
    except (OSError, ValueError) as exc:
        app.logger.warning("could not mark sale %s shipped: %s", order_id, exc)
        saved, changed = sale, False
        code = "bad"
    else:
        code = "shipped" if changed else "alreadyshipped"
    if not saved:
        abort(404)
    if changed:
        _count_event("sale_shipped", user)
    dest = (detail + "?sale=" + code) if detail else ("/dashboard?sale=" + code)
    return redirect(dest)


@app.route("/sale/<order_id>/refund", methods=["POST"])
def sale_refund(order_id):
    """The seller refunds one captured card sale through PayPal."""
    user = _page_user()
    if not user:
        return redirect("/login?next=" + quote(request.path, safe="/"))
    sale = sellers.read_sale(order_id)
    if not sale:
        abort(404)
    my_key = profiles.key(user["id"])
    if str(sale.get("seller_key") or "") != my_key:
        abort(403)
    detail = _sale_detail_url(sale)
    if escrow.is_refunded(sale):
        dest = (detail + "?sale=alreadyrefunded") if detail else "/dashboard?sale=alreadyrefunded"
        return redirect(dest)
    if not str(sale.get("capture_id") or "").strip():
        dest = (detail + "?sale=nocapture") if detail else "/dashboard?sale=nocapture"
        return redirect(dest)
    try:
        saved, changed = escrow.refund_sale(order_id)
    except (paypal.PayPalError, OSError, ValueError) as exc:
        app.logger.warning("could not refund sale %s: %s", order_id, exc)
        saved, changed = sale, False
        code = "refundbad"
    else:
        code = "refunded" if changed else "alreadyrefunded"
    if not saved:
        abort(404)
    if changed:
        _count_event("sale_refunded", user)
    dest = (detail + "?sale=" + code) if detail else ("/dashboard?sale=" + code)
    return redirect(dest)


@app.get("/seller/paypal/connect")
def seller_paypal_connect():
    """Start PayPal partner onboarding for the signed-in seller."""
    user = _page_user()
    if not user:
        return redirect("/login?next=" + quote(request.path, safe="/"))
    if not paypal.partner_onboarding_configured():
        return redirect("/trade?paypal=notconfigured")
    my_key = profiles.key(user["id"])
    return_url = _site_base() + "/seller/paypal/return"
    try:
        answer = onboarding.start_onboarding(my_key, return_url)
    except (paypal.PayPalError, OSError, ValueError) as exc:
        app.logger.warning("could not start PayPal onboarding for %s: %s", my_key, exc)
        return redirect("/trade?paypal=onboard_error")
    return redirect(answer["action_url"])


@app.get("/seller/paypal/return")
def seller_paypal_return():
    """PayPal sends the seller here after onboarding."""
    user = _page_user()
    if not user:
        return redirect("/login?next=" + quote(request.path, safe="/"))
    my_key = profiles.key(user["id"])
    try:
        record = onboarding.handle_return(my_key, request.args)
    except (OSError, ValueError) as exc:
        app.logger.warning("bad PayPal onboarding return for %s: %s", my_key, exc)
        return redirect("/trade?paypal=badreturn")
    if not record.get("merchant_id"):
        return redirect("/trade?paypal=notconnected")
    if not paypal.partner_onboarding_configured():
        return redirect("/trade?paypal=onboard_saved")
    try:
        record = onboarding.verify(my_key)
    except (paypal.PayPalError, OSError, ValueError) as exc:
        app.logger.warning("could not verify PayPal onboarding for %s: %s", my_key, exc)
        return redirect("/trade?paypal=onboard_saved")
    return redirect("/trade?paypal=" + ("onboard_ok" if record.get("ready") else "onboard_notready"))


@app.post("/seller/paypal/verify")
def seller_paypal_verify():
    """Check again whether PayPal verified the seller's payout account."""
    user = _page_user()
    if not user:
        return redirect("/login?next=" + quote(request.path, safe="/"))
    if not paypal.partner_onboarding_configured():
        return redirect("/trade?paypal=notconfigured")
    my_key = profiles.key(user["id"])
    if not onboarding.read(my_key).get("merchant_id"):
        return redirect("/trade?paypal=notconnected")
    try:
        record = onboarding.verify(my_key)
    except (paypal.PayPalError, OSError, ValueError) as exc:
        app.logger.warning("could not verify PayPal onboarding for %s: %s", my_key, exc)
        return redirect("/trade?paypal=verify_error")
    return redirect("/trade?paypal=" + ("verified" if record.get("ready") else "notready"))


@app.route("/feedback", methods=["GET", "POST"])
def feedback_page():
    """Signed-in feedback: stars, a note and a Positive or Negative check."""
    user = _page_user()
    if not user:
        return redirect("/login?next=/feedback")
    my_key = profiles.key(user["id"])
    sent = request.args.get("sent") == "1"
    error = ""
    values = {"stars": "", "note": "", "feeling": ""}
    if request.method == "POST":
        values = {"stars": request.form.get("stars", ""),
                  "note": request.form.get("note", ""),
                  "feeling": request.form.get("feeling", "")}
        try:
            feedback.submit(my_key, _actor_name(user, my_key), values["stars"],
                            values["note"], values["feeling"])
        except ValueError as exc:
            error = {
                "stars": "Choose 1 to 5 stars.",
                "note": "Write a note about your experience (up to 1000 characters).",
                "feeling": "Choose Positive or Negative after the stars and note.",
            }.get(str(exc), "The feedback could not be saved.")
        else:
            _count_event("feedback_given", user)
            return redirect("/feedback?sent=1")
    own = feedback.list_feedback(limit=5, user_key=my_key)
    html = render_template("feedback.html", user=user, sent=sent, error=error,
                           values=values, own_feedback=own, build=BUILD)
    return (html, 400) if error else html


@app.get("/assistant")
def assistant_page():
    """Tiny site assistant page: ask about any channel, link or action."""
    user = _page_user()
    data = assistant.guide()
    return render_template(
        "assistant.html", user=user,
        examples=list(data.get("example_questions") or [])[:12],
        channel_count=assistant.channel_count(), build=BUILD)


@app.post("/api/assistant")
def api_assistant():
    """Answer one site question with nested steps, links and short session memory."""
    payload = request.get_json(silent=True)
    message = payload.get("message") if isinstance(payload, dict) else ""
    if not isinstance(message, str) or not message.strip():
        return jsonify({"ok": False, "error": "Type a question first."}), 400
    try:
        result = assistant.answer(message[:assistant.MAX_MESSAGE], session.get("assistant_memory"))
    except ValueError:
        return jsonify({"ok": False, "error": "Type a question first."}), 400
    memory = result.pop("memory", {})
    session["assistant_memory"] = memory
    session.modified = True
    _count_event("assistant_question", _signed_in())
    return jsonify(result)


@app.get("/moderation")
def moderation_page():
    """Staff page: complaints, user selection, actions, markers and outcomes."""
    user = _page_user()
    _staff_only(user)
    my_key = profiles.key(user["id"])
    is_admin = _private_owner(user)
    actions = moderation.recent_actions(500)
    last_by_user = {}
    for row in actions:
        last_by_user.setdefault(row.get("user_key") or "", row)
    moderator_rows = moderation.moderators()
    moderator_keys = {row.get("key") for row in moderator_rows}
    complaints = moderation.list_complaints()
    for item in complaints:
        item["actions"] = moderation.actions_for_complaint(item.get("id") or "")
    safety_rows = safety.incidents(200)
    safety_status = safety.status()
    accounts_view = []
    modal_accounts = []
    for profile in profiles.list_profiles():
        key = str(profile.get("key") or "")
        admin = _owner_target(profile)
        state = moderation.state_of(key)
        row = {
            "key": key,
            "name": profile.get("name") or "User",
            "email": profile.get("email") or "",
            "admin": admin,
            "moderator": key in moderator_keys,
            "status": state.get("status") or moderation.STATUS_ACTIVE,
            "state": state,
            "last_action": last_by_user.get(key),
        }
        accounts_view.append(row)
        if not admin and key != my_key:
            modal_accounts.append({"key": key, "name": row["name"],
                                   "email": row["email"],
                                   "moderator": row["moderator"],
                                   "status": row["status"]})
    personnel = {}
    for profile in profiles.list_profiles():
        personnel[str(profile.get("key") or "")] = profile
    for row in moderator_rows:
        person = personnel.get(row.get("key") or "") or {}
        row["email"] = person.get("email") or ""
        row["name"] = person.get("name") or row.get("name") or "Moderator"
    modal_data = {
        "complaints": [{
            "id": item.get("id") or "",
            "kind": item.get("kind") or moderation.KIND_USER,
            "order_id": item.get("order_id") or "",
            "transaction_title": item.get("transaction_title") or "",
            "transaction_amount": item.get("transaction_amount") or "",
            "photo_id": item.get("photo_id") or "",
            "message_id": item.get("message_id") or "",
            "reporter_role": item.get("reporter_role") or "",
            "target_key": item.get("target_key") or "",
            "target_name": item.get("target_name") or "User",
            "reporter_key": item.get("reporter_key") or "",
            "reporter_name": item.get("reporter_name") or "Member",
            "other_users": item.get("other_users") or [],
            "text": item.get("text") or "",
            "status": item.get("status") or "",
        } for item in complaints],
        "accounts": modal_accounts,
        "myKey": my_key,
    }
    notice = MODERATION_NOTICES.get(str(request.args.get("notice") or ""), "")
    error = MODERATION_ERRORS.get(str(request.args.get("error") or ""), "")
    return render_template(
        "moderation.html", user=user, complaints=complaints, accounts=accounts_view,
        moderators=moderator_rows, history=actions, is_admin=is_admin, my_key=my_key,
        modal_data=modal_data, action_labels=moderation.ACTION_LABELS,
        decision_labels=moderation.COMPLAINT_DECISION_LABELS,
        status_labels={"active": "Active", "suspended": "Suspended", "banned": "Banned",
                       "open": "Open", "reviewing": "Reviewing", "resolved": "Resolved",
                       "dismissed": "Dismissed"},
        default_outcomes=moderation.DEFAULT_OUTCOMES,
        feedback_rows=feedback.list_feedback(limit=100),
        feedback_summary=feedback.summary(),
        safety_incidents=safety_rows, safety_status=safety_status,
        notice=notice, error=error, build=BUILD)


@app.get("/moderation/chat-photo/<complaint_id>")
def moderation_chat_photo(complaint_id):
    """The picture on a picture report, for moderation staff only."""
    user = _page_user()
    _staff_only(user)
    complaint = moderation.get_complaint(complaint_id)
    if not complaint or complaint.get("kind") != moderation.KIND_IMAGE:
        abort(404)
    target = chat.photo_path(complaint.get("reporter_key") or "",
                             complaint.get("target_key") or "",
                             complaint.get("photo_id") or "")
    if target is None or not target.is_file():
        abort(404)
    response = send_file(str(target), mimetype="image/webp", conditional=True, max_age=0)
    response.cache_control.private = True
    response.headers["Cache-Control"] = "private, no-store"
    return response


@app.get("/moderation/safety-photo/<incident_id>")
def moderation_safety_photo(incident_id):
    """The preserved upload for a PhotoDNA match, for moderation staff only."""
    user = _page_user()
    _staff_only(user)
    target = safety.quarantine_path(incident_id)
    if target is None:
        abort(404)
    response = send_file(str(target), as_attachment=True,
                         download_name="photodna-%s%s" % (incident_id, target.suffix),
                         max_age=0)
    response.headers["Cache-Control"] = "private, no-store"
    return response


@app.post("/api/moderation/action")
def api_moderation_action():
    """Apply one moderation action with its decision note and outcome."""
    user = _signed_in()
    if not user:
        return jsonify({"error": "sign in first", "signed_in": False}), 401
    if not _staff(user):
        abort(404)
    data = request.get_json(silent=True) or {}
    target_key = str(data.get("user_key") or "").strip()
    profile = profiles.read_by_key(target_key) if profiles.valid_key(target_key) else None
    if not profile:
        return jsonify({"error": "Choose a valid account."}), 404
    action = str(data.get("action") or "").strip().lower()
    if action not in moderation.ACTIONS:
        return jsonify({"error": "Choose suspend, revoke, ban or reinstate."}), 400
    actor_key = profiles.key(user["id"])
    actor_name = _actor_name(user, actor_key)
    is_admin = _private_owner(user)
    if _owner_target(profile):
        return jsonify({"error": "The admin account cannot be changed here."}), 403
    if target_key == actor_key:
        return jsonify({"error": "You cannot take moderation action on your own account."}), 400
    if moderation.is_moderator(target_key) and not is_admin:
        return jsonify({"error": "Only the admin can act on a moderator account."}), 403
    complaint_id = str(data.get("complaint_id") or "").strip()
    if complaint_id and not moderation.get_complaint(complaint_id):
        return jsonify({"error": "That complaint no longer exists."}), 404
    try:
        entry = moderation.record_action(
            target_key, profile.get("name") or "User", action, actor_key, actor_name,
            decision=str(data.get("decision") or data.get("note") or ""),
            outcome=str(data.get("outcome") or ""), complaint_id=complaint_id)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    if action in ("suspend", "ban"):
        try:
            offers.close_for_buyer(target_key)
        except Exception as exc:
            app.logger.debug("offer close skipped: %s", exc)
    if not is_admin:
        try:
            push.send_owner_push(
                "Moderation: %s %s" % (action, profile.get("name") or "User"),
                entry.get("decision") or entry.get("outcome") or "", "/moderation")
        except Exception as exc:
            app.logger.debug("moderation push skipped: %s", exc)
    return jsonify({"ok": True, "action": entry,
                    "state": moderation.state_of(target_key)})


@app.post("/moderation/complaint/<complaint_id>/close")
def moderation_complaint_close(complaint_id):
    """Close one complaint with a decision marker and outcome."""
    user = _page_user()
    _staff_only(user)
    if not moderation.get_complaint(complaint_id):
        return redirect("/moderation?error=complaint-not-found")
    actor_key = profiles.key(user["id"])
    decision = str(request.form.get("decision") or "").strip().lower()
    outcome = str(request.form.get("outcome") or "")
    try:
        moderation.close_complaint(complaint_id, decision, outcome,
                                   actor_key, _actor_name(user, actor_key))
    except ValueError:
        return redirect("/moderation?error=choose-decision")
    return redirect("/moderation?notice=complaint-closed")


@app.post("/moderation/complaint/<complaint_id>/others")
def moderation_complaint_other(complaint_id):
    """Add another account to a complaint's list of other users."""
    user = _page_user()
    _staff_only(user)
    target_key = str(request.form.get("user_key") or "").strip()
    profile = profiles.read_by_key(target_key) if profiles.valid_key(target_key) else None
    if not profile:
        return redirect("/moderation?error=choose-account")
    try:
        found = moderation.add_complaint_other(complaint_id, target_key,
                                               profile.get("name") or "User")
    except ValueError:
        return redirect("/moderation?error=already-other")
    if not found:
        return redirect("/moderation?error=complaint-not-found")
    return redirect("/moderation?notice=other-added")


@app.post("/moderation/moderators/add")
def moderation_moderator_add():
    """Admin only: make one account a moderator."""
    user = _page_user()
    _owner_only(user)
    target_key = str(request.form.get("user_key") or "").strip()
    profile = profiles.read_by_key(target_key) if profiles.valid_key(target_key) else None
    if not profile or _owner_target(profile):
        return redirect("/moderation?error=choose-account")
    actor_key = profiles.key(user["id"])
    try:
        moderation.add_moderator(target_key, profile.get("name") or "Moderator",
                                 actor_key, _actor_name(user, actor_key))
    except ValueError:
        return redirect("/moderation?error=already-moderator")
    return redirect("/moderation?notice=moderator-added")


@app.post("/moderation/moderators/remove")
def moderation_moderator_remove():
    """Admin only: remove one moderator."""
    user = _page_user()
    _owner_only(user)
    target_key = str(request.form.get("user_key") or "").strip()
    if not moderation.remove_moderator(target_key):
        return redirect("/moderation?error=not-moderator")
    return redirect("/moderation?notice=moderator-removed")


def _add_crop_urls(card: dict, my_key: str) -> None:
    """Add the two cropped picture URLs for My list to one card side."""
    name = str(card.get("photo") or "")
    card_id = str(card.get("id") or "")
    if not name or not card_id or not _photo_ok(name):
        return
    if not pictures.exists_by_key(my_key, name):
        return
    card.update(pictures.crop_urls("/my-photo/crop/%s/" % quote(card_id), card))


def _card_crop_urls(card: dict, owner_key: str, is_self: bool) -> dict:
    """Cropped picture URLs for one visible card side when its photo has an outline."""
    card_id = str(card.get("id") or "")
    photo = str(card.get("photo") or "")
    if not card_id or not photo or not _photo_ok(photo):
        return {}
    if not pictures.exists_by_key(owner_key, photo):
        return {}
    base = (("/my-photo/crop/%s/" % quote(card_id)) if is_self
            else ("/trade/photo/crop/%s/%s/" % (quote(owner_key), quote(card_id))))
    return pictures.crop_urls(base, card)


def _decorate_own_cards(cards: list, my_key: str) -> list:
    """Add photo and public detail URLs to the user's own cards and their sides."""
    for card in cards:
        photo = str(card.get("photo") or "")
        if photo and not pictures.exists_by_key(my_key, photo):
            card["photo"] = ""
            photo = ""
        card["photo_url"] = ("/my-photo/" + quote(photo)) if photo else ""
        card["detail_url"] = "/trade/card/%s/%s" % (my_key, card.get("id") or "")
        card["market"] = card_prices.for_card(card)
        _add_crop_urls(card, my_key)
        for side_card in (card.get("sides") or {}).values():
            side_photo = str(side_card.get("photo") or "")
            if side_photo and not pictures.exists_by_key(my_key, side_photo):
                side_card["photo"] = ""
                side_photo = ""
            side_card["photo_url"] = (("/my-photo/" + quote(side_photo))
                                      if side_photo else "")
            side_card["detail_url"] = "/trade/card/%s/%s" % (my_key, side_card.get("id") or "")
            _add_crop_urls(side_card, my_key)
    return cards


def _own_cards(user, raw_cards=None) -> list:
    """Graded own cards ready for My list, the dashboard and JSON responses."""
    raw = accounts.read(user["id"]) if raw_cards is None else raw_cards
    my_key = profiles.key(user["id"])
    return _decorate_own_cards(accounts.merged_cards(accounts.graded_cards(raw)), my_key)


def _escrow_notice(code: str) -> str:
    return {
        "shipped": "Card marked shipped. The money releases in 3 days if the buyer does not report a problem.",
        "alreadyshipped": "This card is already marked shipped.",
        "bad": "Could not mark this card shipped. Try again.",
        "notheld": "This sale has no held money. The seller got the payment directly.",
        "held": "Your report is sent. The held money will not release while the team reviews it.",
        "refunded": "Refund sent. PayPal returns the money to the buyer, and the site will not release this payment.",
        "alreadyrefunded": "This sale is already refunded.",
        "nocapture": "This sale has no PayPal capture to refund.",
        "refundbad": "The refund could not be sent. Try again.",
    }.get(str(code or ""), "")


def _release_due_sales() -> dict:
    """Release held sales whose 3-day wait is over. Errors do not break the page."""
    try:
        outcome = escrow.release_due()
    except Exception:
        app.logger.warning("could not scan held sales for release", exc_info=True)
        return {}
    for order_id, message in outcome.get("failed") or []:
        app.logger.warning("could not release held sale %s: %s", order_id, message)
    return outcome


def _decorate_sales(sales: list, purchases: list) -> None:
    """Add detail URL, price text and date text to sale rows in place."""
    for sale in sales + purchases:
        sale["detail_url"] = (("/trade/card/%s/%s" % (sale.get("seller_key"), sale.get("card_id")))
                              if sale.get("seller_key") and sale.get("card_id") else "")
        try:
            sale["amount_text"] = "$%.2f" % float(sale.get("amount") or 0)
        except (TypeError, ValueError):
            sale["amount_text"] = "$%s" % (sale.get("amount") or "0.00")
        sale["date_text"] = clock.date(sale.get("paid_at"))
        order_id = str(sale.get("order_id") or "")
        sale["report_url"] = (("/report-transaction?order=" + order_id) if order_id else "")
        sale["release"] = escrow.status_for(sale)
        sale["ship_url"] = (("/sale/%s/ship" % quote(order_id, safe=""))
                            if order_id and sale["release"].get("can_ship") else "")
        sale["refund_url"] = (("/sale/%s/refund" % quote(order_id, safe=""))
                              if (order_id and str(sale.get("capture_id") or "")
                                  and sale["release"].get("state") != "released"
                                  and not escrow.is_refunded(sale)) else "")


def _dashboard_notice(user) -> str:
    """Payment notice for the dashboard, with a prompt to finish a passkey account."""
    verify = request.args.get("verify")
    if verify == "sent":
        return "Your license was sent. Your address check is waiting for review."
    if verify == "change":
        return "Your change request was sent to the owner. You can send new information after the owner allows the change."
    if request.args.get("sale"):
        return _escrow_notice(request.args.get("sale"))
    if request.args.get("pay") != "pass":
        return ""
    notice = "Payment received. %d days of grading and selling were added to your account." % usage.PASS_DAYS
    if not str(user.get("email") or "").strip():
        notice += " Add your name and email below to finish your account."
    return notice


@app.get("/dashboard")
def dashboard_page():
    """The signed-in person's home: account, grading time, cards, sales and links."""
    user = _page_user()
    if not user:
        return redirect("/login")
    my_key = profiles.key(user["id"])
    _release_due_sales()
    cards = _own_cards(user)
    seller = sellers.status(user)
    prefs = search_prefs.load_for(user, session)
    store, seat = stores.find_for_key(my_key)
    sales = sellers.sales_for(seller_key=my_key, limit=RECENT_SALES_LIMIT)
    purchases = sellers.sales_for(buyer_key=my_key, limit=RECENT_SALES_LIMIT)
    _decorate_sales(sales, purchases)
    received_offers = _received_offers(my_key)
    check = idcheck.get(user["id"])
    passkey_list = passkeys.list_for(user["id"])
    # The checklist on the dashboard: one line for each way to sign in and the
    # license check. A passkey account id starts with the passkey prefix; a
    # Google account (also after a passkey account joins it) does not.
    login_google = not str(user.get("id") or "").startswith(passkeys.PASSKEY_ID_PREFIX)
    login_passkey = bool(passkey_list)
    # Once the license photos are taken and sent, the member does not verify again.
    license_taken = check.get("status") in ("pending", "verified")
    return render_template("dashboard.html", user=user, profile=profiles.read(user["id"]) or {},
                           notice=_dashboard_notice(user),
                           deal_reviews=userreviews.overview(my_key),
                           deal_notice=_deal_notice(request.args.get("deal_review")),
                           passkey_list=passkey_list,
                           webauthn_ready=passkeys.available(),
                           login_google=login_google, login_passkey=login_passkey,
                           license_taken=license_taken,
                           my_key=my_key, cards=cards, recent_cards=cards[:RECENT_CARDS_LIMIT],
                           total_cards=len(cards),
                           for_sale_count=sum(1 for c in cards if c.get("for_sale") and not c.get("sold")),
                           sold_count=sum(1 for c in cards if c.get("sold")),
                           slab_count=sum(1 for c in cards if c.get("slab_company") and c.get("cert_number")),
                           seller=seller, quota=_quota(user), prefs=prefs, sales=sales,
                           purchases=purchases, month_label=_month_label(seller["month"]),
                           store=store, seat=seat,
                           paypal_ready=paypal.configured(),
                           marketplace_ready=paypal.marketplace_ready(),
                           escrow_enabled=paypal.escrow_enabled(), pay_url=_pay_url(),
                           id_check=check,
                           verify_paused=idcheck.paused(),
                           good_standing=idcheck.good_standing(check),
                           owner=_private_owner(user),
                           received_offers=received_offers,
                           build=BUILD)


@app.get("/api/health")
def health():
    """Health check: returns the running build id."""
    return jsonify({"ok": True, "build": BUILD})


@app.get("/api/quota")
def quota_status():
    """The signed-in account's grading time now, for the live countdown."""
    user, refused = _grading_refusal()
    if refused:
        return refused
    return jsonify({"ok": True, "quota": _quota(user)})


@app.post("/api/usage/time")
def usage_time():
    """Old time counter endpoint: time is not limited now, so no card is used."""
    user, refused = _grading_refusal()
    if refused:
        return refused
    blocked = _seat_block_reply(_quota(user), SEAT_BLOCK_GRADE)
    if blocked:
        return blocked

    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "expected a JSON body"}), 400
    try:
        seconds = float(payload.get("seconds"))
    except (TypeError, ValueError):
        return jsonify({"error": "seconds must be a number"}), 400
    if not math.isfinite(seconds) or seconds < 0 or seconds > USAGE_TICK_MAX_SECONDS:
        return jsonify({"error": "seconds must be between 0 and %d" % int(USAGE_TICK_MAX_SECONDS)}), 400
    source = str(payload.get("source") or "")
    if source not in ("camera", "centering", "load"):
        return jsonify({"error": "source must be camera, centering or load"}), 400
    return jsonify({"ok": True, "quota": _quota(user)})


def _json_payload() -> dict | None:
    """The JSON object in the request body, or None."""
    payload = request.get_json(silent=True)
    return payload if isinstance(payload, dict) else None


def _error_reply(message: str, status: int = 400, **extra):
    """JSON error response with an optional extra field."""
    return jsonify({"error": message, **extra}), status


def _missing_photo_reply():
    """400 reply for a kept-photo name that is not on this server."""
    return _error_reply(
        "no image supplied: the kept photo was not found. Send the photo again.",
        missing_photo=True,
    )


def _parse_outline_margin(payload: dict):
    """(margin_px, None) or (None, error_response)."""
    try:
        margin = float(payload.get("outline_margin_px", 0.0))
    except (TypeError, ValueError):
        margin = None
    if margin is None or not 0.0 <= margin <= OUTLINE_MARGIN_MAX_PX:
        return None, _error_reply(
            "outline margin must be between 0 and %d photo pixels" % int(OUTLINE_MARGIN_MAX_PX)
        )
    return margin, None


def _parse_quad(payload: dict):
    """(four [x, y] points or None, error_response or None)."""
    quad = payload.get("quad")
    if quad is None:
        return None, None
    if not isinstance(quad, list) or len(quad) != 4:
        return None, _error_reply("quad must be four [x, y] points")
    try:
        return [[float(point[0]), float(point[1])] for point in quad], None
    except (TypeError, ValueError, IndexError):
        return None, _error_reply("quad points must be numeric")


def _parse_bow(payload: dict):
    """(four side offsets or None, error_response or None)."""
    bow = payload.get("bow")
    if bow is None:
        return None, None
    if not isinstance(bow, list) or len(bow) != 4:
        return None, _error_reply("bow must be four side offsets")
    try:
        return [float(value) for value in bow], None
    except (TypeError, ValueError):
        return None, _error_reply("bow offsets must be numeric")


def _analyze_photo_source(user, payload: dict):
    """Validate side and image source. Returns (side, raw, data_url, stored, error)."""
    side = payload.get("side", "front")
    if side not in ("front", "back"):
        return None, None, None, "", _error_reply("side must be front or back")
    photo_name = payload.get("photo")
    raw = _saved_photo(user, photo_name)
    data_url = payload.get("image")
    stored = photo_name if raw is not None else ""
    if raw is None and (not isinstance(data_url, str) or len(data_url) < MIN_DATA_URL_LENGTH):
        if isinstance(photo_name, str) and photo_name:
            return None, None, None, "", _missing_photo_reply()
        return None, None, None, "", _error_reply("no image supplied")
    return side, raw, data_url, stored, None


def _analyze_inputs(user, payload: dict):
    """Validate the photo request. Returns (inputs, error_response)."""
    side, raw, data_url, stored, error = _analyze_photo_source(user, payload)
    if error:
        return None, error
    outline_margin_px, error = _parse_outline_margin(payload)
    if error:
        return None, error
    quad, error = _parse_quad(payload)
    if error:
        return None, error
    bow, error = _parse_bow(payload)
    if error:
        return None, error
    if raw is None:
        try:
            raw = imaging.decode_data_url(data_url)
        except Exception:
            return None, _error_reply("image data could not be decoded")
    detect_mode = payload.get("detect")
    if detect_mode not in (None, "surface"):
        detect_mode = None
    corner_shape = payload.get("corner_shape")
    if corner_shape not in (None, "round", "rounded", "square"):
        return None, _error_reply("corner shape must be round or square")
    corner_shape = "rounded" if corner_shape == "round" else corner_shape
    ignore = payload.get("ignore")
    card = payload.get("card")
    return {
        "raw": raw,
        "stored_photo": stored,
        "side": side,
        "quad": quad,
        "game": str(payload.get("game") or ""),
        "outline_margin_px": outline_margin_px,
        "detect_mode": detect_mode,
        "corner_shape": corner_shape,
        "ignore": ignore if isinstance(ignore, list) else None,
        "exact_quad": bool(payload.get("exact_quad")),
        "outline_bow": bow,
        "card": card if isinstance(card, dict) else None,
    }, None


def _analyse_result(inputs: dict):
    """Run the grader. Returns (status, body)."""
    try:
        result = pipeline.analyse_photo(
            inputs["raw"],
            side=inputs["side"],
            quad=inputs["quad"],
            game=inputs["game"],
            outline_margin_px=inputs["outline_margin_px"],
            detect_mode=inputs["detect_mode"],
            corner_shape=inputs["corner_shape"],
            ignore=inputs["ignore"],
            exact_quad=inputs["exact_quad"],
            outline_bow=inputs["outline_bow"],
            card=inputs["card"],
        )
        result["ok"] = True
        result["build"] = BUILD
        return 200, result
    except imaging.ImageDecodeError as exc:
        return 400, {"error": str(exc)}
    except (ValueError, DetectionError) as exc:
        return 422, {"error": str(exc)}
    except MemoryError:
        return 413, {"error": "That photo is too large to process. Try a smaller photo."}


# The visitor sample card: the owner's BGS 10 Kareem Abdul-Jabbar sticker. It
# opens in Adjust outline mode for visitors who are not signed in. Only this
# exact photo is free of the daily count, so it never uses the visitor's one
# free card for the day.
SAMPLE_CARD_NAME = "sample-kareem-abdul-jabbar-sticker.webp"


def _sample_card_hash() -> str:
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", SAMPLE_CARD_NAME)
    try:
        with open(path, "rb") as fh:
            return pictures.digest(fh.read())
    except OSError:
        return ""


@app.post("/api/analyze")
def analyze():
    """Grade one photo. A new photo uses one free card; a repeated photo is free."""
    user, refused = _grading_refusal()
    if refused:
        return refused
    quota = _quota(user)
    blocked = _seat_block_reply(quota, SEAT_BLOCK_GRADE)
    if blocked:
        return blocked
    started = time.monotonic()
    payload = _json_payload()
    if payload is None:
        return _error_reply("expected a JSON body")
    inputs, error = _analyze_inputs(user, payload)
    if error:
        return error
    verdict = _scan_picture(inputs["raw"], "grader", user=_signed_in(),
                           route="/api/analyze", side=inputs["side"])
    if verdict.get("blocked"):
        return jsonify({"error": "That photo cannot be uploaded. Please use another photo."}), 400
    stored = inputs.get("stored_photo") or ""
    photo_hash = ((pictures._name_hash(stored) if stored else "")
                  or pictures.digest(inputs["raw"]))
    is_sample = bool(photo_hash) and photo_hash == _sample_card_hash()
    if not is_sample and not usage.photo_allowed(user, photo_hash):
        return _cards_used_reply(user, quota)
    status, body = _analyse_result(inputs)
    elapsed = max(0.0, time.monotonic() - started)
    if status == 200 and not is_sample:
        usage.charge_card(user, photo_hash)
    if is_sample:
        body["sample"] = True
    body["quota"] = _quota(user)
    body["charged_seconds"] = round(elapsed, 3)
    if status == 200 and not is_sample:
        if stored:
            body["photo"] = stored
        else:
            try:
                saved = pictures.save(user["id"], inputs["raw"], side=inputs["side"])
                body["photo"] = saved.name
            except (OSError, ValueError) as exc:
                app.logger.warning("could not keep the graded photo: %s", exc)
    return jsonify(body), status


BORDER_CHECK_MAX_FILES = 24
BORDER_CHECK_MAX_BYTES = 8 * 1024 * 1024


def _border_check_images():
    """Read up to 24 card photos from a multipart or JSON request."""
    files = []
    for key in ("photos", "images", "photo", "image"):
        files.extend(request.files.getlist(key))
    if files:
        if len(files) > BORDER_CHECK_MAX_FILES:
            return None, ("Send at most %d card photos at once." % BORDER_CHECK_MAX_FILES, 400)
        raws = []
        for item in files:
            raw = item.read(BORDER_CHECK_MAX_BYTES + 1)
            if len(raw) > BORDER_CHECK_MAX_BYTES:
                return None, ("One card photo is larger than 8 MB.", 413)
            if raw:
                raws.append(raw)
        if not raws:
            return None, ("Send at least one card photo.", 400)
        return raws, None
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        payload = {}
    items = payload.get("photos") or payload.get("images") or payload.get("image")
    if isinstance(items, (str, dict)):
        items = [items]
    if not isinstance(items, list) or not items:
        return None, ("Send at least one card photo.", 400)
    if len(items) > BORDER_CHECK_MAX_FILES:
        return None, ("Send at most %d card photos at once." % BORDER_CHECK_MAX_FILES, 400)
    import base64
    raws = []
    for item in items:
        if isinstance(item, dict):
            item = item.get("image") or item.get("photo") or item.get("data") or ""
        if not isinstance(item, str) or not item.strip():
            return None, ("Every card photo needs image data.", 400)
        text = item.strip()
        if text.startswith("data:") and "," in text:
            text = text.split(",", 1)[1]
        try:
            raw = base64.b64decode(text, validate=False)
        except Exception:
            return None, ("A card photo is not valid base64 image data.", 400)
        if len(raw) > BORDER_CHECK_MAX_BYTES:
            return None, ("One card photo is larger than 8 MB.", 413)
        if raw:
            raws.append(raw)
    if not raws:
        return None, ("Send at least one card photo.", 400)
    return raws, None


@app.post("/api/border/check")
def api_border_check():
    """Check up to 24 card photos by their inner border, four at a time."""
    raws, error = _border_check_images()
    if error:
        return jsonify({"error": error[0]}), error[1]
    results = border_id.identify_many(raws, workers=4)
    for row in results:
        if row.get("known") and row.get("sport") and row.get("year") and row.get("maker"):
            row["ids"] = {"sport": row["sport"], "year": row["year"],
                          "maker": row["maker"]}
            row["id"] = "%s-%s-%s" % (row["sport"], row["year"], row["maker"])
        else:
            row["ids"] = {}
            row["id"] = ""
    return jsonify({"ok": True, "count": len(results), "results": results})


def _card_border_photo(user, card):
    """The first saved photo of one own card, with its side record."""
    my_key = profiles.key(user["id"])
    rows = [card] + [row for row in (card.get("sides") or {}).values()
                     if isinstance(row, dict)]
    for row in rows:
        name = str(row.get("photo") or "")
        if name and _photo_ok(name) and pictures.exists_by_key(my_key, name):
            try:
                raw = (pictures.folder_by_key(my_key) / name).read_bytes()
            except OSError:
                raw = b""
            if raw:
                return row, raw
    return None, b""


def _card_border_identify(side_card, raw):
    """Border ids of one saved photo, using and keeping the remembered result."""
    digest = card_catalog.photo_key(raw)
    got = card_catalog.cached_border(digest)
    if got is None:
        inputs = [raw]
        quad = pictures.card_quad(side_card)
        if quad:
            try:
                rectified = geometry.warp_to_rect(imaging.decode_image(raw), quad, 400, 560)
                inputs = [rectified]
            except Exception:  # noqa: BLE001 - use the raw photo when the outline is bad
                inputs = [raw]
        got = dict(border_id.identify_many(inputs, workers=4)[0])
        got["cached"] = False
        if got.get("known"):
            card_catalog.remember_border(digest, got)
    if got.get("known") and got.get("sport") and got.get("year") and got.get("maker"):
        got["ids"] = {"sport": got["sport"], "year": got["year"],
                      "maker": got["maker"]}
        got["id"] = "%s-%s-%s" % (got["sport"], got["year"], got["maker"])
    else:
        got["ids"] = {}
        got["id"] = ""
    got["ok"] = True
    return got


@app.post("/api/card/border/<item_id>")
def api_card_border(item_id):
    """Check the saved photo border of one own card and return its ids."""
    user = _signed_in()
    if not user:
        return jsonify({"error": "Sign in to check your card border.", "signed_in": False}), 401
    card = next((row for row in accounts.read(user["id"])
                 if str(row.get("id") or "") == str(item_id or "")), None)
    if card is None:
        return jsonify({"error": "card not found"}), 404
    side_card, raw = _card_border_photo(user, card)
    if not raw or side_card is None:
        return jsonify({"error": "This card has no saved photo to check the border."}), 404
    return jsonify(_card_border_identify(side_card, raw))


@app.post("/api/card/picture-check/<item_id>")
def api_card_picture_check(item_id):
    """Ask Groq to read the player or character and details from one own card picture."""
    user = _signed_in()
    if not user:
        return jsonify({"error": "Sign in to check your card picture.", "signed_in": False}), 401
    cards = accounts.read(user["id"])
    card = next((row for row in cards
                 if str(row.get("id") or "") == str(item_id or "")), None)
    if card is None:
        return jsonify({"error": "card not found"}), 404
    side_card, raw = _card_border_photo(user, card)
    if not raw or side_card is None:
        return jsonify({"error": "This card has no saved picture to check."}), 404
    result = card_prices.picture_check(raw)
    if not result.get("ok"):
        note = str(result.get("note") or "Groq found no card details in the picture.")
        if note == "Groq API key is not set":
            status = 503
        elif note.startswith("the card picture"):
            status = 400
        else:
            status = 502
        return jsonify({"ok": False, "error": note}), status
    merged = card_prices._merged_for(cards, item_id) or card
    saved = {field: str(merged.get(field) or card.get(field) or "").strip()
             for field in ("name", "year", "maker", "number", "designation")}

    def compared(field, matcher):
        if not saved[field] or not result.get(field):
            return None
        return matcher(saved[field], result.get(field))

    matches = {
        "name": compared("name", card_prices.name_matches),
        "year": compared("year", card_prices.year_matches),
        "maker": compared("maker", card_prices.name_matches),
        "number": compared("number", card_prices.number_matches),
        "designation": compared("designation", card_prices.name_matches),
    }
    return jsonify({
        "ok": True,
        "name": result.get("name") or "",
        "kind": result.get("kind") or "",
        "year": result.get("year") or "",
        "maker": result.get("maker") or "",
        "set": result.get("set") or "",
        "sport": result.get("sport") or "",
        "number": result.get("number") or "",
        "designation": result.get("designation") or "",
        "confidence": result.get("confidence") or "",
        "note": result.get("note") or "",
        "saved": saved,
        "matches": matches,
    })


@app.post("/api/card/number")
def api_card_number():
    """Fill card information from the border ids and the card number."""
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        payload = request.form.to_dict()
    result = card_catalog.lookup_card_number(
        payload.get("sport") or "", payload.get("year") or "",
        payload.get("maker") or "", payload.get("number") or "",
        set_name=payload.get("set") or "",
        name=payload.get("name") or "",
    )
    if not result.get("ok"):
        message = result.get("error") or "No card was found."
        status = 400 if message.startswith(("Enter the card number", "Check the card border")) else 404
        return jsonify({"ok": False, "error": message}), status
    return jsonify(result)


@app.post("/api/grade")
def grade():
    user, refused = _grading_refusal()
    if refused:
        return refused
    blocked = _seat_block_reply(_quota(user), SEAT_BLOCK_GRADE)
    if blocked:
        return blocked

    started = time.monotonic()
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "expected a JSON body"}), 400
    status = 200
    try:
        result = pipeline.grade_request(payload)
        result["ok"] = True
    except ValueError as exc:
        status, result = 422, {"error": str(exc)}
    elapsed = max(0.0, time.monotonic() - started)
    result["quota"] = _quota(user)
    result["charged_seconds"] = round(elapsed, 3)
    return jsonify(result), status


@app.get("/api/photos")
def my_photos():
    """The hashes and names of the photos kept for this account or visitor."""
    user = _grader_user()
    guest = visitors.is_guest(user)
    photos = [{"hash": key, "name": name}
              for key, name in sorted(pictures.known_hashes(user["id"]).items())]
    return jsonify({"ok": True, "signed_in": not guest, "guest": guest, "photos": photos})


@app.get("/my-photo/<filename>")
def my_photo(filename):
    """One graded photo of the signed-in user, or of this browser's visitor archive."""
    user = _grader_user()
    if not _photo_ok(filename):
        return jsonify({"error": "no such photo"}), 404
    folder = pictures.folder(user["id"])
    if not os.path.isfile(os.path.join(str(folder), filename)):
        return jsonify({"error": "no such photo"}), 404
    return send_from_directory(str(folder), filename)


@app.get("/my-photo/crop/<card_id>/<variant>")
def my_photo_crop(card_id, variant):
    """A small cropped picture of one saved card side for My list: plain or with guides."""
    if variant not in ("plain", "guides"):
        return jsonify({"error": "no such photo"}), 404
    user = _page_user()
    if not user:
        return jsonify({"error": "Sign in to open your photos.", "signed_in": False}), 401
    card = next((row for row in accounts.read(user["id"])
                 if str(row.get("id") or "") == str(card_id or "")), None)
    if not card:
        return jsonify({"error": "no such photo"}), 404
    name = str(card.get("photo") or "")
    if not name or not _photo_ok(name) or not pictures.exists_by_key(profiles.key(user["id"]), name):
        return jsonify({"error": "no such photo"}), 404
    quad = pictures.card_quad(card)
    if not quad:
        return redirect("/my-photo/" + quote(name))
    try:
        path = pictures.crop(profiles.key(user["id"]), name, quad,
                             pictures.card_frame(card), guides=(variant == "guides"),
                             card_id=str(card.get("id") or card_id),
                             side=str(card.get("side") or "front"))
    except (ValueError, OSError):
        return redirect("/my-photo/" + quote(name))
    response = send_file(str(path), mimetype="image/webp", conditional=True, max_age=86400)
    response.cache_control.private = True
    return response


@app.get("/trade/photo/crop/<owner_key>/<card_id>/<variant>")
def trade_photo_crop(owner_key, card_id, variant):
    """A small cropped picture of one card for sale: plain or with inner guides."""
    if variant not in ("plain", "guides"):
        return jsonify({"error": "no such photo"}), 404
    if not profiles.valid_key(owner_key) or moderation.blocked_key(owner_key):
        return jsonify({"error": "no such photo"}), 404
    rows = accounts.read_by_key(owner_key)
    ledger = accounts.sold_ledger_by_key(owner_key)
    shown = set()
    for listed in accounts.active_for_sale(rows, ledger):
        shown.add(str(listed.get("id") or ""))
        for side in (listed.get("sides") or {}).values():
            shown.add(str(side.get("id") or ""))
    if str(card_id or "") not in shown:
        return jsonify({"error": "no such photo"}), 404
    card = accounts.get_by_key(owner_key, card_id)
    photo = str((card or {}).get("photo") or "")
    if not card or not photo or not _photo_ok(photo) or not pictures.exists_by_key(owner_key, photo):
        return jsonify({"error": "no such photo"}), 404
    quad = pictures.card_quad(card)
    if not quad:
        return redirect("/trade/photo/%s/%s" % (quote(owner_key), quote(photo)))
    try:
        path = pictures.crop(owner_key, photo, quad, pictures.card_frame(card),
                             guides=(variant == "guides"),
                             card_id=str(card.get("id") or card_id),
                             side=str(card.get("side") or "front"))
    except (ValueError, OSError):
        return redirect("/trade/photo/%s/%s" % (quote(owner_key), quote(photo)))
    response = send_file(str(path), mimetype="image/webp", conditional=True, max_age=86400)
    response.cache_control.private = True
    return response


@app.get("/trade/photo/<owner_key>/<filename>")
def trade_photo(owner_key, filename):
    """A photo of a card that its owner put up for sale. Anyone can view it."""
    if (not profiles.valid_key(owner_key) or not _photo_ok(filename)
            or moderation.blocked_key(owner_key)):
        return jsonify({"error": "no such photo"}), 404
    shown = False
    for card in accounts.active_for_sale(accounts.read_by_key(owner_key),
                                         accounts.sold_ledger_by_key(owner_key)):
        photos = {card.get("photo")}
        photos.update(side.get("photo") for side in (card.get("sides") or {}).values())
        if filename in photos:
            shown = True
            break
    if not shown:
        return jsonify({"error": "no such photo"}), 404
    folder = pictures.folder_by_key(owner_key)
    if not os.path.isfile(os.path.join(str(folder), filename)):
        return jsonify({"error": "no such photo"}), 404
    return send_from_directory(str(folder), filename)


@app.get("/trade")
def trade_page():
    """Public cards for sale, with score breakdowns and tools for signed-in users."""
    user = _page_user()
    seller = sellers.status(user) if user else None
    my_key = profiles.key(user["id"]) if user else ""
    chats = []
    if user:
        for row in chat.threads(my_key):
            person = profiles.read_by_key(row["key"])
            if person:
                chats.append({"key": row["key"], "name": person.get("name") or "User"})
    notice = {
        "success": "Payment received. Selling is unlocked.",
        "already": "Your selling access is already active.",
        "cancel": "The PayPal payment was cancelled.",
        "notready": "Card payments are not active yet.",
        "error": "The PayPal payment could not be completed. Try again.",
    }.get(str(request.args.get("pay") or ""), "") if user else ""
    if user and not notice:
        notice = {
            "onboard_ok": "PayPal connected and verified for card payouts.",
            "onboard_saved": "PayPal connected. Run the check to verify payouts.",
            "onboard_notready": "PayPal connected. Payout checks are not complete yet.",
            "onboard_error": "Could not start PayPal onboarding. Try again.",
            "notconfigured": "PayPal seller onboarding is not set up yet.",
            "notconnected": "Connect PayPal before you run the payout check.",
            "verified": "PayPal payouts are verified.",
            "notready": "PayPal payout checks are not complete yet.",
            "verify_error": "Could not check your PayPal account. Try again.",
            "badreturn": "The PayPal return did not match this account.",
        }.get(str(request.args.get("paypal") or ""), "")
    return render_template("trade.html", user=user, sections=_trade_sections(user),
                           seller=seller, quota=_quota(user) if user else None,
                           paypal_ready=paypal.configured(),
                           pay_url=_pay_url(), notice=notice, chats=chats,
                           month_label=_month_label(seller["month"]) if seller else "",
                           my_profile=(profiles.read(user["id"]) or {}) if user else {},
                           paypal_onboarding=onboarding.public_view(my_key) if user else {},
                           paypal_onboarding_enabled=paypal.partner_onboarding_configured(),
                           my_key=my_key, build=BUILD,
                           marketplace_ready=paypal.marketplace_ready(),
                           escrow_enabled=paypal.escrow_enabled())


SLAB_FILTER_OPTIONS = (("", "Any slab"), ("raw", "Raw card (no slab)"),
                       ("PSA", "PSA slab"), ("BGS", "BGS slab"), ("CGC", "CGC slab"))
SEARCH_PAGE_SIZE = 15


def _search_page_url(prefs: dict, page: int) -> str:
    """Card search link for one result page, with the current filters kept."""
    keys = ("q", "game", "scale", "min_grade", "max_grade", "min_price", "max_price",
            "seller", "slab", "sort", "view")
    pairs = [(key, prefs[key]) for key in keys if prefs.get(key) not in (None, "")]
    pairs.append(("page", page))
    return "/search?" + urlencode(pairs)


@app.get("/search")
def search_page():
    """Public card search with saved filters, sort orders, view modes and pages of 15."""
    user = _page_user()
    if request.args.get("reset") == "1":
        search_prefs.clear_for(user, session)
        return redirect("/search")
    filters = {key: value for key, value in request.args.items() if key != "page"}
    if filters:
        prefs = search_prefs.save_for(user, session, filters)
    else:
        prefs = search_prefs.load_for(user, session)
    if "q" in request.args and not request.args.get("page"):
        query_text = str(prefs.get("q") or "").strip()
        if query_text:
            try:
                market_buckets.record_search(query_text, prefs.get("min_grade"),
                                             prefs.get("max_grade"))
            except Exception:
                app.logger.warning("search bucket failed", exc_info=True)
    rows = browse.listings()
    trust_by_key = {}
    matched = browse.filter_sort(rows, prefs)
    pages = max(1, (len(matched) + SEARCH_PAGE_SIZE - 1) // SEARCH_PAGE_SIZE)
    try:
        page = int(request.args.get("page") or 1)
    except (TypeError, ValueError):
        page = 1
    page = min(max(page, 1), pages)
    start = (page - 1) * SEARCH_PAGE_SIZE
    results = matched[start:start + SEARCH_PAGE_SIZE]
    my_key = profiles.key(user["id"]) if user else ""
    member = _shop_member(user)
    for row in results:
        card = row["card"]
        card["is_self"] = bool(my_key) and row["key"] == my_key
        if row["key"] not in trust_by_key:
            trust_by_key[row["key"]] = idcheck.seller_trust(idcheck.get_by_key(row["key"]))
        row["trust"] = trust_by_key[row["key"]]
        card["buy_url"] = (("/pay/card/%s/%s" % (row["key"], card.get("id") or ""))
                           if (member and card.get("price") is not None
                               and not card["is_self"]) else "")
    if any(str(request.args.get(k) or "").strip() for k in ("q", "game", "slab", "seller")):
        _count_event("search", user)
    page_links = [{"number": number, "url": _search_page_url(prefs, number),
                   "current": number == page} for number in range(1, pages + 1)]
    return render_template("search.html", user=user, prefs=prefs, results=results,
                           total=len(rows), count=len(matched), page=page, pages=pages,
                           page_links=page_links, search_page_size=SEARCH_PAGE_SIZE,
                           prev_url=_search_page_url(prefs, page - 1) if page > 1 else "",
                           next_url=_search_page_url(prefs, page + 1) if page < pages else "",
                           sellers=browse.seller_options(rows),
                           sort_options=search_prefs.SORT_OPTIONS,
                           view_options=search_prefs.VIEW_OPTIONS,
                                                       game_options={key: games.LABELS[key] for key in games.FILTER_GAMES}, slab_options=SLAB_FILTER_OPTIONS,
                           marketplace_ready=paypal.marketplace_ready(), build=BUILD)


def _card_photo_url(card: dict, owner_key: str, is_self: bool) -> str:
    """Photo URL for a card page, or '' when there is no usable photo."""
    name = str(card.get("photo") or "")
    if not name or not pictures.exists_by_key(owner_key, name):
        return ""
    if is_self:
        return "/my-photo/" + quote(name)
    if card.get("for_sale"):
        return "/trade/photo/%s/%s" % (owner_key, quote(name))
    return ""


def _seller_paypal_fields(profile: dict, card: dict, contact_visible: bool,
                          marketplace_ready: bool, is_self: bool) -> dict:
    """Direct PayPal fields for the card page when marketplace checkout is off."""
    empty = {"seller_paypal_email": "", "seller_paypal_url": "",
             "seller_paypal_qr": "", "seller_paypal_price": ""}
    if not contact_visible or marketplace_ready or is_self:
        return empty
    saved = str(profile.get("paypal_email") or "").strip()
    if not saved:
        return empty
    fields = dict(empty, seller_paypal_email=saved)
    if not card.get("for_sale") or card.get("sold") or card.get("price") is None:
        return fields
    try:
        price = "%.2f" % float(card["price"])
    except (TypeError, ValueError):
        return fields
    url = paypal.direct_pay_url(saved, price, _card_title(card))
    try:
        code = qr.svg(url, label="PayPal payment QR code for this card")
    except ValueError:
        code = ""
    fields.update(seller_paypal_price=price, seller_paypal_url=url, seller_paypal_qr=code)
    return fields


def _deal_notice(code: str) -> str:
    return {
        "ok": "Thank you. Your sale review is saved.",
        "stars": "Choose 1 to 5 stars for the sale review.",
        "contact": "Do not put email, phone numbers, links or other contact details in a review.",
        "text": "The review note is too long (up to 300 characters).",
        "bad": "The sale review could not be saved.",
        "notfound": "That sale was not found.",
    }.get(str(code or ""), "")


def _deal_back(raw) -> str:
    """A safe page to return to after a sale review, or the dashboard."""
    told = str(raw or "").strip().split("#")[0]
    if told in ("/dashboard", "/trade") or told.startswith("/trade/card/"):
        if "//" not in told and "\\" not in told and ":" not in told and " " not in told:
            return told
    return "/dashboard"


def _deal_redirect(back: str, code: str) -> str:
    return back + ("&" if "?" in back else "?") + "deal_review=" + code


def _deal_view_for_card(owner_key: str, card: dict, my_key: str) -> dict | None:
    """Sale review part of a sold card page for its buyer or seller, else None."""
    if not my_key or not card or not card.get("sold"):
        return None
    deal = userreviews.for_card(owner_key, str(card.get("id") or ""))
    if not deal:
        return None
    side = userreviews.side_of(deal, my_key)
    if not side:
        return None
    other = userreviews.other_key(deal, side)
    person = profiles.read_by_key(other) or {}
    order_id = str(deal.get("order_id") or "")
    release = escrow.status_for(deal)
    return {
        "order_id": order_id,
        "side": side,
        "other_name": str(person.get("name") or "the other person"),
        "existing": userreviews.review_on(order_id, side),
        "back": request.path,
        "release": release,
        "ship_url": (("/sale/%s/ship" % quote(order_id, safe=""))
                     if order_id and release.get("can_ship") else ""),
        "refund_url": (("/sale/%s/refund" % quote(order_id, safe=""))
                       if (order_id and side == "seller"
                           and str(deal.get("capture_id") or "")
                           and release.get("state") != "released"
                           and not escrow.is_refunded(deal)) else ""),
        "report_url": (("/report-transaction?order=" + quote(order_id, safe=""))
                       if order_id else ""),
    }


def _sale_notice(code: str) -> str:
    return {
        "success": "Payment received. The card is marked as sold.",
        "cancel": "The PayPal payment was cancelled.",
        "error": "The PayPal payment could not be completed. Try again.",
        "unavailable": "Card payments are not active yet. Pay the seller directly with PayPal using the details on the card page.",
        "noprice": "The seller has not set a price for this card yet.",
        "noseller": "The seller has not added a PayPal email for payouts yet.",
        "selleronboard": "The seller must connect and verify PayPal payouts before card payments can start.",
        "declined": "Your payment method was declined. Choose another payment method and try again.",
        "own": "This is your own card.",
        "offernotopen": "This offer is not ready to pay. Wait for the seller to accept it.",
        "notfound": "That card was not found.",
        "human": "Complete the human check, then press the pay button again.",
    }.get(str(code or ""), "")


def _offer_card_title(card: dict) -> str:
    """Short card title for an offer push or a seller offer list."""
    text = " ".join(str(card.get(key) or "") for key in
                     ("year", "set", "name", "number")).strip()
    return text or str(card.get("id") or "Card")


def _offer_view(row: dict) -> dict:
    """One offer for a page: amount text, date text and card link."""
    out = dict(row or {})
    try:
        out["amount_text"] = "$%.2f" % float(out.get("amount") or 0)
    except (TypeError, ValueError):
        out["amount_text"] = "$%s" % (out.get("amount") or "0.00")
    out["date_text"] = clock.date(out.get("created"))
    out["card_url"] = "/trade/card/%s/%s" % (out.get("owner_key") or "",
                                              out.get("card_id") or "")
    return out


def _close_card_offers(owner_key: str, card_id: str, keep_id: str = "") -> None:
    """Close offers on one sold or unlisted card, on both saved sides."""
    ids = {str(card_id or "")}
    card = accounts.get_by_key(owner_key, card_id)
    if card:
        base = accounts.base_id(card)
        for row in accounts.read_by_key(owner_key):
            if accounts.base_id(row) == base:
                ids.add(str(row.get("id") or ""))
    for one_id in ids:
        if one_id:
            offers.close_for_card(owner_key, one_id, keep_id=keep_id)


def _received_offers(my_key: str) -> list:
    """Open and accepted offers on this seller's cards, newest first."""
    rows = []
    for row in offers.list_for_seller(my_key):
        if row.get("status") not in (offers.OPEN, offers.ACCEPTED):
            continue
        card = accounts.get_by_key(my_key, str(row.get("card_id") or ""))
        if not card or not card.get("for_sale") or card.get("sold"):
            continue
        view = _offer_view(row)
        view["card_title"] = _offer_card_title(card)
        rows.append(view)
        if len(rows) >= 20:
            break
    return rows


def _card_for_detail_page(user, owner_key: str, item_id: str):
    """(profile, card, my_key, is_self) for a visible card, else abort(404)."""
    if not profiles.valid_key(owner_key):
        abort(404)
    profile = profiles.read_by_key(owner_key)
    card = accounts.get_by_key(owner_key, item_id)
    if not profile or not card:
        abort(404)
    my_key = profiles.key(user["id"]) if user else ""
    is_self = bool(my_key) and my_key == owner_key
    if not is_self and moderation.blocked_key(owner_key):
        abort(404)
    sold = card.get("sold") if isinstance(card.get("sold"), dict) else None
    is_buyer = bool(my_key and sold and sold.get("buyer_key") == my_key)
    if not card.get("for_sale") and not is_self and not is_buyer:
        abort(404)
    if not is_self and card.get("for_sale"):
        ledger = accounts.sold_ledger_by_key(owner_key)
        if accounts.paired_other_for_sale(accounts.read_by_key(owner_key), card,
                                          ledger) is None:
            abort(404)
    return profile, card, my_key, is_self


def _other_side_card(card: dict, owner_key: str, is_self: bool, my_key: str) -> dict | None:
    """The saved other side of this card, when this viewer may see it."""
    side = str(card.get("side") or "front")
    if side not in ("front", "back"):
        return None
    other_side = "back" if side == "front" else "front"
    other = accounts.get_by_key(owner_key, accounts.card_id(dict(card, side=other_side)))
    if not other:
        return None
    sold = other.get("sold") if isinstance(other.get("sold"), dict) else None
    is_buyer = bool(my_key and sold and sold.get("buyer_key") == my_key)
    if not other.get("for_sale") and not is_self and not is_buyer:
        return None
    return other


@app.get("/trade/card/<owner_key>/<item_id>")
def card_detail_page(owner_key, item_id):
    """One card for sale: scrutiny, flaw outlines, slab lookup and buying."""
    user = _page_user()
    _release_due_sales()
    profile, card, my_key, is_self = _card_for_detail_page(user, owner_key, item_id)
    photo_url = _card_photo_url(card, owner_key, is_self)
    card_crops = _card_crop_urls(card, owner_key, is_self)
    detail_plain_url = card_crops.get("crop_plain_url") or ""
    detail_guides_url = card_crops.get("crop_guides_url") or ""
    other_card = _other_side_card(card, owner_key, is_self, my_key)
    other_side = "back" if str(card.get("side") or "front") == "front" else "front"
    other_photo_url = _card_photo_url(other_card, owner_key, is_self) if other_card else ""
    other_crops = _card_crop_urls(other_card, owner_key, is_self) if other_card else {}
    other_plain_url = other_crops.get("crop_plain_url") or ""
    other_guides_url = other_crops.get("crop_guides_url") or ""
    other_detail_url = (("/trade/card/%s/%s" % (owner_key, other_card.get("id") or ""))
                        if other_card else "")
    member = _shop_member(user)
    contact_visible = bool(is_self or member)
    marketplace_ready = paypal.marketplace_ready()
    site_seller = _site_card_seller(profile)
    seller_paypal_set = bool(profile.get("paypal_email"))
    seller_onboard_required = bool(not site_seller and paypal.escrow_enabled()
                                   and paypal.partner_onboarding_configured())
    seller_onboard_ok = bool(not seller_onboard_required
                             or onboarding.seller_ready(owner_key))
    card_checkout_ready = bool((marketplace_ready and seller_onboard_ok)
                               or (site_seller and paypal.configured()))
    bnpl_ready = bool(member and not is_self and card.get("for_sale")
                      and not card.get("sold") and card.get("price") is not None
                      and card_checkout_ready and paypal.configured()
                      and (site_seller or seller_paypal_set))
    paypal_fields = _seller_paypal_fields(profile, card, contact_visible,
                                          card_checkout_ready, is_self)
    graded_slab = bool(card.get("slab_company") and card.get("cert_number"))
    flaws = [] if graded_slab else (card.get("flaws") or [])
    code = str(request.args.get("pay") or "")
    notice = ((_sale_notice(code) if code else "")
              or _escrow_notice(request.args.get("sale"))
              or _deal_notice(request.args.get("deal_review")))
    card_offers = []
    my_offer = None
    offer_ready = bool(not is_self and card.get("for_sale")
                       and not card.get("sold") and card.get("price") is not None)
    if user and my_key:
        if is_self:
            card_offers = [_offer_view(row) for row in
                           offers.list_for_card(owner_key, str(card.get("id") or ""))]
        else:
            found = offers.buyer_offer(my_key, owner_key, str(card.get("id") or ""))
            my_offer = _offer_view(found) if found else None
    wanted_here = bool(user and not is_self and wanted.has(profiles.key(user["id"]), card))
    market = card_prices.for_card(card)
    discount_percent = _shop_market_discount(_shop_price(card.get("price")), market)
    _count_event("card_view", user)
    share_name = _shop_title(card)
    if card.get("grade") not in (None, ""):
        share_name += ", grade %s" % card.get("grade")
    share_price = _shop_price(card.get("price"))
    if card.get("sold"):
        share_status = "Sold on The Card Game — see the card details and photos."
    elif card.get("for_sale") and share_price is not None:
        share_status = ("For sale at $%.2f — see photos and buy it on "
                        "The Card Game." % share_price)
    elif card.get("for_sale"):
        share_status = ("For sale on The Card Game — see the photos and "
                        "message the seller.")
    else:
        share_status = "See card photos, grade details and more on The Card Game."
    # Shares of a card always preview the FRONT photo, even when someone
    # opens the saved back-side detail page.
    front_photo_url = (photo_url if str(card.get("side") or "front").lower() != "back"
                       else other_photo_url)
    share_image = (_absolute_url(front_photo_url)
                   if front_photo_url and front_photo_url.startswith("/trade/photo/")
                   else _og_image_url())
    return render_template("card_detail.html", user=user, profile=profile, card=card,
                           og_title=share_name + " — The Card Game",
                           og_description="%s. %s" % (share_name, share_status),
                           og_image=share_image, og_type="product",
                           og_image_alt=share_name,
                           owner_key=owner_key, is_self=is_self, photo_url=photo_url,
                           detail_plain_url=detail_plain_url,
                           detail_guides_url=detail_guides_url,
                           other_side=other_side, other_side_card=other_card,
                           other_photo_url=other_photo_url,
                           other_plain_url=other_plain_url,
                           other_guides_url=other_guides_url,
                           other_detail_url=other_detail_url,
                           graded_slab=graded_slab, flaws=flaws,
                           notice=notice,
                           seller_rating=userreviews.summary_for(owner_key),
                           seller_standing=idcheck.good_standing(idcheck.get_by_key(owner_key)),
                           seller_trust=idcheck.seller_trust(idcheck.get_by_key(owner_key)),
                           deal=_deal_view_for_card(owner_key, card, my_key),
                           contact_visible=contact_visible, member=member,
                           seller_email=profile.get("email") if contact_visible else "",
                           seller_contact=profile.get("contact") if contact_visible else "",
                           can_buy=bool(card.get("for_sale") and not is_self),
                           marketplace_ready=marketplace_ready,
                           card_checkout_ready=card_checkout_ready,
                           seller_onboard_required=seller_onboard_required,
                           seller_onboard_ok=seller_onboard_ok,
                           site_seller=site_seller,
                           paypal_sdk_url=paypal.sdk_url() if bnpl_ready else "",
                           escrow_enabled=paypal.escrow_enabled(),
                           seller_paypal_set=seller_paypal_set,
                           buy_url="/pay/card/%s/%s" % (owner_key, card.get("id") or ""),
                           offer_ready=offer_ready, my_offer=my_offer,
                           card_offers=card_offers,
                           market=market, discount_percent=discount_percent,
                           wanted_here=wanted_here,
                           slab_options=("PSA", "BGS", "CGC"), build=BUILD,
                           jsonld=(_product_jsonld(card, photo_url,
                                                   profile.get("name") or "User")
                                   if (card.get("for_sale") or card.get("sold"))
                                   else []),
                           **paypal_fields)


GRADER_CARD_FIELDS = ("id", "name", "number", "year", "maker", "set", "release",
                      "scale", "game", "side", "guide", "breakdown")


def _grader_card_fields(card: dict, owner_key: str, is_self: bool) -> dict:
    """Grader fields and photo URL of one saved card side."""
    out = {key: card.get(key) for key in GRADER_CARD_FIELDS}
    photo_url = _card_photo_url(card, owner_key, is_self)
    out["photo_url"] = photo_url
    # Only the owner's own stored photo can keep its file name; a seller photo
    # is copied into this account when the card is graded.
    out["reuse_photo"] = str(card.get("photo") or "") if (is_self and photo_url) else ""
    return out


@app.get("/api/trade/card/<owner_key>/<item_id>")
def trade_card_json(owner_key, item_id):
    """Grader fields of one visible card and its other saved side."""
    user = _page_user()
    try:
        _profile, card, my_key, is_self = _card_for_detail_page(user, owner_key, item_id)
    except NotFound:
        return jsonify({"error": "card not found"}), 404
    out = _grader_card_fields(card, owner_key, is_self)
    side = str(card.get("side") or "front")
    side = side if side in ("front", "back") else "front"
    sides = {side: dict(out)}
    other = _other_side_card(card, owner_key, is_self, my_key)
    if other is not None:
        other_side = "back" if side == "front" else "front"
        if str(other.get("side") or other_side) == other_side and other_side not in sides:
            sides[other_side] = _grader_card_fields(other, owner_key, is_self)
    out["sides"] = sides
    return jsonify({"ok": True, "card": out})


def _shop_member(user) -> bool:
    """True when the signed-in account joined the site (agreed to the Terms)."""
    return bool(user and user.get("id") and _has_agreed(user))

SHOP_SORTS = (("featured", "Featured"),
              ("price_low", "Price: low to high"),
              ("price_high", "Price: high to low"),
              ("grade_high", "Grade: high to low"))


def _shop_price(value):
    """A card price as a positive number, or None when there is no price."""
    if value is None or value == "":
        return None
    try:
        number = round(float(value), 2)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _shop_title(card: dict) -> str:
    """Short product title: year, set, name and card number."""
    text = " ".join(str(card.get(key) or "") for key in ("year", "set", "name")).strip()
    if card.get("number"):
        text += " #%s" % card.get("number")
    return text or "Card"


def _shop_designation(card: dict, rubric: dict, scale: str) -> str:
    """BGS label mark for a shop card: Black Label, Pristine, or empty."""
    tier = (rubric or {}).get("designation") or ""
    if tier:
        return tier
    if str(scale or "").strip().lower() != "bgs":
        return ""
    told = scales.known_designation(card.get("designation"))
    if told:
        return told
    subs = card.get("subgrades")
    if isinstance(subs, dict):
        return scales.bgs_designation(subs)
    return ""


def _shop_market_discount(price, market) -> int | None:
    """Discount percent below the saved market price, or None."""
    if price is None or price <= 0 or not isinstance(market, dict):
        return None
    try:
        market_price = float(market.get("price"))
    except (TypeError, ValueError):
        return None
    if market_price <= 0:
        return None
    percent = shopify_store._round_percent((1 - price / market_price) * 100)
    return percent if percent > 0 else None


def _shop_item(card: dict, owner_key: str, owner_name: str, is_self: bool,
               member: bool = False, paid: bool = False) -> dict:
    """One shop product built from a public card (a merged listing or one side)."""
    price = _shop_price(card.get("price"))
    card_id = str(card.get("id") or "")
    game_key = str(card.get("game") or "")
    sides = []
    for side_name in ("front", "back"):
        side_card = (card.get("sides") or {}).get(side_name)
        if isinstance(side_card, dict) and side_card.get("photo_url"):
            sides.append({"side": side_name, "photo_url": side_card["photo_url"],
                          "grade": side_card.get("grade"),
                          "subgrades": side_card.get("subgrades") or {},
                          "crop_plain_url": side_card.get("crop_plain_url") or "",
                          "crop_guides_url": side_card.get("crop_guides_url") or ""})
    if not sides and card.get("photo_url"):
        side_name = str(card.get("side") or "front")
        sides.append({"side": side_name if side_name in ("front", "back") else "front",
                      "photo_url": card["photo_url"], "grade": card.get("grade"),
                      "subgrades": card.get("subgrades") or {},
                      "crop_plain_url": card.get("crop_plain_url") or "",
                      "crop_guides_url": card.get("crop_guides_url") or ""})
    scale = card.get("scale") or "bgs"
    rubric = _shop_rubric(sides, scale)
    market = card_prices.for_card(card)
    item = {
        "key": owner_key,
        "id": card_id,
        "cart_id": "%s:%s" % (owner_key, card_id),
        "title": card.get("title") or _shop_title(card),
        "name": card.get("name") or "",
        "year": card.get("year") or "",
        "set": card.get("set") or "",
        "number": card.get("number") or "",
        "maker": card.get("maker") or "",
        "game": game_key,
        "game_label": games.LABELS.get(game_key, game_key or "Card"),
        "grade": card.get("grade"),
        "scale": scale,
        "subgrades": card.get("subgrades") or {},
        "rubric": rubric,
        "slab_company": card.get("slab_company") or "",
        "cert_number": card.get("cert_number") or "",
        "designation": _shop_designation(card, rubric, scale),
        "price": price,
        "price_text": ("$%.2f" % price) if price is not None else "",
        "market": market,
        "discount_percent": _shop_market_discount(price, market),
        "photo_url": sides[0]["photo_url"] if sides else "",
        "sides": sides,
        "owner_name": owner_name or "User",
        "is_self": bool(is_self),
        "detail_url": "/trade/card/%s/%s" % (owner_key, card_id),
        "card_url": "/trade/card/%s/%s" % (owner_key, card_id),
        "buy_url": (("/pay/card/%s/%s" % (owner_key, card_id))
                    if (member and paid and price is not None and not is_self) else ""),
    }
    return item


def _shop_listing_items(user) -> list:
    """Every public shop product, with the viewer's own cards marked."""
    my_key = profiles.key(user["id"]) if user else ""
    member = _shop_member(user)
    paid = sellers.is_paid(user) if user else False
    items = []
    for row in browse.listings():
        card = row["card"]
        is_self = bool(my_key) and row["key"] == my_key
        items.append(_shop_item(card, row["key"], row.get("name") or "User", is_self,
                                member, paid))
    return items


def _shop_game_options(items: list) -> list:
    """(game key, label) pairs for the games in the shop, by label."""
    labels = {}
    for item in items:
        if item["game"]:
            labels.setdefault(item["game"], item["game_label"])
    return sorted(labels.items(), key=lambda pair: pair[1].lower())


def _shop_filter(items: list, q: str, game: str, sort: str) -> list:
    """Filter and order shop products by words, game and sort order."""
    if game:
        items = [item for item in items if item["game"].lower() == game]
    words = [word for word in str(q or "").lower().split() if word]
    if words:
        def matches(item):
            hay = " ".join(str(part or "") for part in (
                item["title"], item["name"], item["set"], item["year"], item["number"],
                item["game"], item["game_label"], item["owner_name"],
                item["slab_company"], item["cert_number"])).lower()
            return all(word in hay for word in words)
        items = [item for item in items if matches(item)]
    if sort == "price_low":
        items.sort(key=lambda item: (item["price"] is None, item["price"] or 0,
                                     item["title"].lower()))
    elif sort == "price_high":
        items.sort(key=lambda item: (item["price"] is None, -(item["price"] or 0),
                                     item["title"].lower()))
    elif sort == "grade_high":
        items.sort(key=lambda item: (item["grade"] is None, -(item["grade"] or 0),
                                     item["title"].lower()))
    return items


def _shop_card_sides(card: dict, owner_key: str, is_self: bool, my_key: str) -> list:
    """Saved front and back pictures of one visible card for its shop page."""
    side = "back" if str(card.get("side") or "front") == "back" else "front"
    entries = [(side, card)]
    other = _other_side_card(card, owner_key, is_self, my_key)
    if other is not None:
        entries.append(("front" if side == "back" else "back", other))
    entries.sort(key=lambda pair: 0 if pair[0] == "front" else 1)
    sides = []
    for name, side_card in entries:
        url = _card_photo_url(side_card, owner_key, is_self)
        if url:
            row = {"side": name, "photo_url": url, "grade": side_card.get("grade"),
                   "subgrades": side_card.get("subgrades") or {}}
            side_id = quote(str(side_card.get("id") or ""))
            base = (("/my-photo/crop/%s/" % side_id) if is_self
                    else ("/trade/photo/crop/%s/%s/" % (quote(owner_key), side_id)))
            row.update(pictures.crop_urls(base, side_card))
            sides.append(row)
    return sides


def _shop_grade_text(value) -> str:
    """A grade as short text; a dash when the side has no value."""
    if value is None:
        return "–"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if number == int(number):
        return "%d" % int(number)
    return "%.1f" % number


def _shop_rubric(sides: list, scale: str) -> dict:
    """Front vs Back grade table for a shop card, plus the overall column."""
    front = next((row for row in sides if row.get("side") == "front"), None)
    back = next((row for row in sides if row.get("side") == "back"), None)
    if not front or not back:
        return {}
    present = {}
    for row in (front, back):
        subs = row.get("subgrades") or {}
        if subs:
            present[row["side"]] = {"subgrades": subs}
    combined = scales.combine_sides(present, scale or "bgs") if present else None
    overall_subs = (combined or {}).get("subgrades") or {}
    rows = []
    for key, label in (("centering", "Centering"), ("corners", "Corners"),
                       ("edges", "Edges"), ("surface", "Surface")):
        fv = (front.get("subgrades") or {}).get(key)
        bv = (back.get("subgrades") or {}).get(key)
        cv = overall_subs.get(key)
        if fv is None and bv is None and cv is None:
            continue
        rows.append({"label": label, "front": _shop_grade_text(fv),
                     "back": _shop_grade_text(bv), "overall": _shop_grade_text(cv)})
    overall_grade = (combined or {}).get("grade")
    if overall_grade is None:
        grades = [row.get("grade") for row in (front, back) if row.get("grade") is not None]
        overall_grade = min(grades) if grades else None
    if not rows and overall_grade is None:
        return {}
    return {"rows": rows,
            "front_grade": _shop_grade_text(front.get("grade")),
            "back_grade": _shop_grade_text(back.get("grade")),
            "overall_grade": _shop_grade_text(overall_grade),
            "designation": (combined or {}).get("designation") or ""}


def _cgstore_old_path(path: str):
    """Send an old /shopify or /shop address to the same /cgstore address."""
    query = request.query_string.decode("utf-8", "ignore")
    return redirect(path + (("?" + query) if query else ""), code=301)


@app.get("/shopify")
@app.get("/shop")
def shop_old_page():
    return _cgstore_old_path("/cgstore")


@app.get("/cgstore")
def shop_page():
    """Public card shop: cards for sale with search, filters, sort and a cart."""
    user = _page_user()
    member = _shop_member(user)
    all_items = _shop_listing_items(user)
    paid = sellers.is_paid(user) if user else False
    q = str(request.args.get("q") or "").strip()[:80]
    game = str(request.args.get("game") or "").strip().lower()[:40]
    sort = str(request.args.get("sort") or "featured").strip().lower()
    if sort not in dict(SHOP_SORTS):
        sort = "featured"
    items = _shop_filter(all_items, q, game, sort)
    pass_pay_url = ("/paypal/pass?next=cgstore" if paypal.configured() else "/pay")
    store_products, store_error = _shopify_store_products()
    store_total = len(store_products)
    store_available = sum(1 for product in store_products if product.get("available"))
    store_games = {_shopify_product_game(product) for product in store_products}
    store_game_rows = [{"game": key, "game_label": games.LABELS.get(key, key)}
                       for key in sorted(store_games) if key in games.LABELS]
    store_products = _shopify_store_filter(store_products, q, game, sort)
    for store_product in store_products:
        store_product["discount_percent"] = _shopify_store_discount(store_product)
    return render_template("shopify.html", user=user, items=items, total=len(all_items),
                           count=len(items), q=q, game=game, sort=sort,
                           sort_options=SHOP_SORTS,
                           game_options=_shop_game_options(all_items + store_game_rows),
                           store_products=store_products, store_total=store_total,
                           store_available=store_available, store_error=store_error,
                           member=member, paid=paid, pass_pay_url=pass_pay_url,
                           marketplace_ready=paypal.marketplace_ready(), build=BUILD,
                           jsonld=_cgstore_jsonld(items, store_products))


# Words that name the game of a Shopify product in its title or details.
SHOPIFY_GAME_WORDS = (
    ("magic", ("magic the gathering", "magic", "mtg", "planeswalker")),
    ("onepiece", ("one piece", "onepiece", "opp")),
    ("pokemon", ("pokemon", "pkm", "pikachu", "charizard", "eevee", "eeveelutions",
                 "mew", "mewtwo", "jolteon", "vaporeon", "dragonite", "gengar",
                 "lugia", "charmander", "scarlet and violet", "scarlet & violet",
                 "prismatic evolutions", "paldea evolved", "elite trainer box",
                 "hidden fates", "legendary collection", "play promo")),
    ("sports", ("baseball", "football", "basketball", "hockey", "soccer", "golf",
                "tennis", "boxing", "wrestling", "ufc", "jersey", "topps", "bowman",
                "panini", "donruss", "upper deck", "skybox", "fleer", "rookie rc")),
)


def _shopify_product_game(product: dict) -> str:
    """Game key for a Shopify product, read from its words. Empty when unknown."""
    title = str((product or {}).get("title") or "")
    parts = [title, product.get("product_type"), " ".join(product.get("tags") or [])]
    for variant in product.get("variants") or []:
        parts.append(variant.get("title"))
    text = " ".join(str(part or "") for part in parts).lower()
    words = set(re.findall(r"[a-z0-9]+", text))
    for game, keys in SHOPIFY_GAME_WORDS:
        for key in keys:
            if key in (words if " " not in key else ()) or (" " in key and key in text):
                return game
    return ""


def _shopify_store_filter(store_products: list, q: str, game: str, sort: str) -> list:
    """Shopify products that match the shop search, game filter and sort order."""
    words = [word for word in str(q or "").lower().split() if word]
    out = []
    for product in store_products:
        if game and _shopify_product_game(product) != game:
            continue
        parts = [product.get("title"), product.get("description"), product.get("price_text")]
        for variant in product.get("variants") or []:
            parts.append(variant.get("title"))
            parts.append(variant.get("price_text"))
        hay = " ".join(str(part or "") for part in parts).lower()
        if all(word in hay for word in words):
            out.append(product)
    if sort == "price_low":
        out.sort(key=lambda item: (item.get("price") is None, item.get("price") or 0,
                                   str(item.get("title") or "").lower()))
    elif sort == "price_high":
        out.sort(key=lambda item: (item.get("price") is None, -(item.get("price") or 0),
                                   str(item.get("title") or "").lower()))
    return out


def _shopify_store_discount(product: dict):
    """Highest variant discount percent for a store item, or None."""
    values = []
    for variant in (product or {}).get("variants") or []:
        if variant.get("margin_percent") is None:
            continue
        discount = variant.get("discount_percent")
        if discount is not None and int(discount) > 0:
            values.append(int(discount))
    return max(values) if values else None


def _shopify_store_products() -> tuple[list, str]:
    """(products, error) for the external Shopify store section of /cgstore."""
    if not shopify_store.configured():
        return [], ""
    try:
        return shopify_store.products(), ""
    except shopify_store.ShopifyError as exc:
        app.logger.warning("Shopify store products failed: %s", exc)
        return [], "The CG Store is not available right now. Try again soon."


@app.get("/shopify/img/<filename>")
@app.get("/shop/img/<filename>")
def shopify_store_image_old(filename):
    return _cgstore_old_path("/cgstore/img/" + str(filename or ""))


@app.get("/cgstore/img/<filename>")
def shopify_store_image(filename):
    """A pre-downloaded Shopify product image, served from this site."""
    name = str(filename or "")
    if not shopify_store.IMAGE_NAME_RE.match(name):
        abort(404)
    if not (shopify_store.images_folder() / name).is_file():
        abort(404)
    return send_from_directory(shopify_store.images_folder(), name, max_age=30 * 86400)


@app.get("/shopify/store/buy/<variant_number>")
@app.get("/shop/store/buy/<variant_number>")
def shopify_store_buy_old(variant_number):
    return _cgstore_old_path("/cgstore/store/buy/" + str(variant_number or ""))


def _shop_quantity(value) -> int:
    """Buy count from a query value: at least 1, at most MAX_QUANTITY."""
    try:
        count = int(str(value or "").strip())
    except (TypeError, ValueError):
        count = 1
    return min(max(count, 1), shopify_store.MAX_QUANTITY)


@app.get("/cgstore/store/buy/<variant_number>")
def shopify_store_buy(variant_number):
    """Start a Shopify checkout for one variant of an external store product."""
    user = _page_user()
    if not _shop_member(user):
        return redirect("/login?next=/cgstore")
    if not sellers.is_paid(user):
        return redirect("/paypal/pass?next=cgstore" if paypal.configured() else "/pay")
    if not _turnstile_ok():
        return redirect("/cgstore?human=1#shopify-store")
    if not shopify_store.configured():
        abort(404)
    number = str(variant_number or "")
    if not number.isdigit() or len(number) > 20:
        abort(404)
    variant_id = "gid://shopify/ProductVariant/" + number
    count = _shop_quantity(request.args.get("qty"))
    try:
        stock = shopify_store.variant_stock(variant_id)
        if stock is None:
            raise shopify_store.ShopifyError("Unknown product.")
        if not stock["available"] or stock["quantity"] == 0:
            return redirect("/cgstore?store=soldout#shopify-store")
        if stock["quantity"] is not None:
            count = min(count, stock["quantity"])
        url = shopify_store.checkout_url(variant_id, count)
    except shopify_store.StockError as exc:
        app.logger.warning("Shopify checkout stock refused: %s", exc)
        return redirect("/cgstore?store=soldout#shopify-store")
    except shopify_store.ShopifyError as exc:
        app.logger.warning("Shopify checkout failed: %s", exc)
        return redirect("/cgstore?store=error#shopify-store")
    try:
        _count_event("shopify_store_checkout")
    except Exception as exc:
        app.logger.debug("shopify checkout event skipped: %s", exc)
    return redirect(url)


STORE_CART_MAX_LINES = 20


def _shop_store_line_params(values) -> list:
    """Clean 'variant:qty' CG Store cart lines for checkout links."""
    lines = []
    seen = set()
    for value in values or []:
        number, sep, qty_text = str(value or "").strip().partition(":")
        number = number.strip()
        if not sep or not number.isdigit() or len(number) > 20 or number in seen:
            continue
        seen.add(number)
        lines.append("%s:%d" % (number, _shop_quantity(qty_text)))
        if len(lines) >= STORE_CART_MAX_LINES:
            break
    return lines


@app.get("/cgstore/store/cart")
def shopify_store_cart():
    """Send several CG Store items from the cart to one Shopify checkout."""
    user = _page_user()
    if not _shop_member(user):
        return redirect("/login?next=/cgstore")
    if not sellers.is_paid(user):
        return redirect("/paypal/pass?next=cgstore" if paypal.configured() else "/pay")
    if not _turnstile_ok():
        return redirect("/cgstore?human=1#shopify-store")
    if not shopify_store.configured():
        abort(404)
    lines = []
    seen = set()
    for value in request.args.getlist("line"):
        number, sep, qty_text = str(value or "").partition(":")
        number = number.strip()
        if not sep or not number.isdigit() or len(number) > 20 or number in seen:
            continue
        seen.add(number)
        count = _shop_quantity(qty_text)
        variant_id = "gid://shopify/ProductVariant/" + number
        try:
            stock = shopify_store.variant_stock(variant_id)
        except shopify_store.ShopifyError as exc:
            app.logger.warning("Shopify cart stock failed: %s", exc)
            return redirect("/cgstore?store=error#shopify-store")
        if stock is None or not stock["available"] or stock["quantity"] == 0:
            continue
        if stock["quantity"] is not None:
            count = min(count, stock["quantity"])
        if count < 1:
            continue
        lines.append({"merchandiseId": variant_id, "quantity": count})
        if len(lines) >= STORE_CART_MAX_LINES:
            break
    if not lines:
        return redirect("/cgstore?store=soldout#shopify-store")
    try:
        url = shopify_store.checkout_lines(lines)
    except shopify_store.StockError as exc:
        app.logger.warning("Shopify cart stock refused: %s", exc)
        return redirect("/cgstore?store=soldout#shopify-store")
    except shopify_store.ShopifyError as exc:
        app.logger.warning("Shopify cart checkout failed: %s", exc)
        return redirect("/cgstore?store=error#shopify-store")
    try:
        _count_event("shopify_store_checkout")
    except Exception as exc:
        app.logger.debug("shopify checkout event skipped: %s", exc)
    return redirect(url)


def _trade_card_old_path(owner_key, item_id):
    """Send an old /cgstore/card, /shopify/card or /shop/card address to /trade/card."""
    query = request.query_string.decode("utf-8", "ignore")
    path = "/trade/card/%s/%s" % (owner_key, item_id)
    return redirect(path + (("?" + query) if query else ""), code=301)


@app.get("/shopify/card/<owner_key>/<item_id>")
@app.get("/shop/card/<owner_key>/<item_id>")
def shopify_card_page_old(owner_key, item_id):
    return _trade_card_old_path(owner_key, item_id)


@app.get("/cgstore/card/<owner_key>/<item_id>")
def shopify_card_page(owner_key, item_id):
    """Old shop card address: the card now lives on its Trade details page."""
    return _trade_card_old_path(owner_key, item_id)


SHOP_CHECKOUT_MAX = 20


def _shop_checkout_items(values) -> tuple[list, int]:
    """(items, skipped) for 'owner:card' checkout values that are still for sale."""
    rows = []
    seen = set()
    skipped = 0
    for value in values or []:
        text = str(value or "").strip()
        owner_key, sep, item_id = text.partition(":")
        owner_key = owner_key.strip()
        item_id = item_id.strip()
        if not sep or not owner_key or not item_id:
            skipped += 1
            continue
        cart_id = "%s:%s" % (owner_key, item_id)
        if cart_id in seen:
            continue
        if len(rows) >= SHOP_CHECKOUT_MAX:
            skipped += 1
            continue
        seen.add(cart_id)
        try:
            profile, card, _my_key, _is_self = _card_for_detail_page(None, owner_key, item_id)
        except NotFound:
            skipped += 1
            continue
        item = _shop_item(card, owner_key, profile.get("name") or "User", False, True, True)
        item["title"] = _shop_title(card)
        item["sides"] = _shop_card_sides(card, owner_key, False, "")
        item["photo_url"] = item["sides"][0]["photo_url"] if item["sides"] else ""
        item["price"] = _shop_price(card.get("price"))
        item["price_text"] = ("$%.2f" % item["price"]) if item["price"] is not None else ""
        item["buy_url"] = (("/pay/card/%s/%s" % (owner_key, item["id"]))
                           if item["price"] is not None else "")
        rows.append({"owner_key": owner_key, "item": item, "card": card, "profile": profile})
    return rows, skipped


@app.get("/shopify/checkout")
@app.get("/shop/checkout")
def shopify_checkout_page_old():
    return _cgstore_old_path("/cgstore/checkout")


@app.get("/cgstore/checkout/proxy")
def shopify_checkout_proxy():
    """Mixed cart proxy: CG cards checkout first, then CG Store on Shopify."""
    user = _page_user()
    if not _shop_member(user):
        return redirect("/login?next=/cgstore")
    item_values = [str(v or "").strip() for v in request.args.getlist("item")
                   if str(v or "").strip()]
    line_values = _shop_store_line_params(request.args.getlist("line"))
    if item_values and line_values:
        query = urlencode([("item", value) for value in item_values]
                          + [("line", value) for value in line_values])
        return redirect("/cgstore/checkout?" + query)
    if item_values:
        return redirect("/cgstore/checkout?"
                        + urlencode([("item", value) for value in item_values]))
    if line_values:
        return redirect("/cgstore/store/cart?"
                        + urlencode([("line", value) for value in line_values]))
    return redirect("/cgstore")


@app.get("/cgstore/checkout")
def shopify_checkout_page():
    """Shopify checkout: pay the cart cards with PayPal Wallet or the seller's PayPal."""
    user = _page_user()
    if not _shop_member(user):
        return redirect("/login?next=/cgstore")
    rows, skipped = _shop_checkout_items(request.args.getlist("item"))
    my_key = profiles.key(user["id"]) if user else ""
    paid = sellers.is_paid(user)
    marketplace_ready = paypal.marketplace_ready()
    pass_pay_url = ("/paypal/pass?next=cgstore" if paypal.configured() else "/pay")
    items = []
    checkout_bnpl = []
    total = 0.0
    for row in rows:
        item = row["item"]
        card = row["card"]
        profile = row["profile"]
        is_self = bool(my_key) and row["owner_key"] == my_key
        site_seller = _site_card_seller(profile)
        seller_paypal_set = bool(profile.get("paypal_email"))
        card_checkout_ready = bool(marketplace_ready or (site_seller and paypal.configured()))
        item["is_self"] = is_self
        item["pay_url"] = ""
        item["seller_paypal_email"] = ""
        item["seller_paypal_qr"] = ""
        item["bnpl"] = False
        if item["price"] is not None:
            total += item["price"]
        if is_self:
            hint = "own"
        elif item["price"] is None:
            hint = "noprice"
        elif not paid:
            hint = "pass"
        elif card_checkout_ready:
            hint = "marketplace"
            item["pay_url"] = item["buy_url"]
        else:
            fields = _seller_paypal_fields(profile, card, paid, card_checkout_ready, is_self)
            if fields["seller_paypal_url"]:
                hint = "direct"
                item["pay_url"] = fields["seller_paypal_url"]
                item["seller_paypal_email"] = fields["seller_paypal_email"]
                item["seller_paypal_qr"] = fields["seller_paypal_qr"]
            else:
                hint = "noseller"
        item["pay_hint"] = hint
        item["cart_id"] = "%s:%s" % (row["owner_key"], item["id"])
        if (hint == "marketplace" and paypal.configured()
                and (site_seller or seller_paypal_set) and item["price"] is not None):
            number = len(items) + 1
            item["bnpl"] = True
            item["bnpl_message_id"] = "paypal-checkout-message-%d" % number
            item["bnpl_button_id"] = "paylater-checkout-button-%d" % number
            item["bnpl_error_id"] = "paylater-checkout-error-%d" % number
            item["card_button_id"] = "credit-card-checkout-button-%d" % number
            item["card_error_id"] = "credit-card-checkout-error-%d" % number
            item["card_fields_prefix"] = "checkout-card-%d" % number
            checkout_bnpl.append({
                "message_id": item["bnpl_message_id"],
                "button_id": item["bnpl_button_id"],
                "error_id": item["bnpl_error_id"],
                "card_button_id": item["card_button_id"],
                "card_error_id": item["card_error_id"],
                "fields_prefix": item["card_fields_prefix"],
                "amount": "%.2f" % item["price"],
                "owner_key": row["owner_key"], "card_id": item["id"],
                "cancel_url": "/cgstore/checkout?item=%s:%s" % (row["owner_key"], item["id"]),
            })
        items.append(item)
    store_lines = _shop_store_line_params(request.args.getlist("line"))
    store_checkout_url = (("/cgstore/store/cart?"
                           + urlencode([("line", value) for value in store_lines]))
                          if store_lines else "")
    if items:
        _count_event("shop_checkout")
    return render_template("shopify_checkout.html", user=user, items=items, total=total,
                           total_text="$%.2f" % total, skipped=skipped,
                           member=True, marketplace_ready=marketplace_ready, paid=paid,
                           paypal_sdk_url=(paypal.sdk_url() if checkout_bnpl else ""),
                           checkout_bnpl=checkout_bnpl,
                           store_checkout_url=store_checkout_url,
                           store_line_count=len(store_lines),
                           pass_pay_url=pass_pay_url, build=BUILD)


def _forms_prefill(user) -> dict:
    """Name and email for the grading form, from the signed-in account."""
    if not user:
        return {}
    profile = profiles.read(user["id"]) or {}
    return {"name": (user.get("name") or profile.get("name") or "").strip(),
            "email": (user.get("email") or profile.get("email") or "").strip()}


def _forms_render(user, values, errors=None, notice="", error_notice=False, status=200):
    """The grading form page with its options, notices and earlier paid forms."""
    paid_forms = (grading_forms.for_user(profiles.key(user["id"]))
                  if user else [])
    shown_grader = values.get("grader") if values.get("grader") in grading_forms.GRADERS else "PSA"
    return render_template(
        "forms.html", user=user, v=values, errors=errors or [], notice=notice,
        error_notice=bool(error_notice), graders=grading_forms.GRADERS,
        shown_grader=shown_grader,
        service_options=grading_forms.SERVICES.get(shown_grader, grading_forms.SERVICES["PSA"]),
        grader_options={"services": grading_forms.SERVICES,
                        "grading_types": grading_forms.GRADING_TYPES,
                        "return_shipping": grading_forms.RETURN_SHIPPING},
        form_price=grading_forms.PRICE_USD, paypal_ready=paypal.configured(),
        paid_forms=paid_forms, build=BUILD), status


@app.get("/forms")
def forms_page():
    """The $2 submission worksheet: type details, pay, download a worksheet PDF."""
    user = _page_user()
    notice = ""
    error_notice = False
    pay = str(request.args.get("pay") or "")
    if pay == "error":
        notice = "The payment did not complete. Try again."
        error_notice = True
    elif pay == "cancel":
        notice = "Payment cancelled. Your form was not made."
    elif pay == "pending":
        notice = "Pay with PayPal first. Then your filled form opens here."
        error_notice = True
    elif pay == "success":
        notice = "Payment received. Your form is ready."
    values = grading_forms.default_values(_forms_prefill(user))
    return _forms_render(user, values, notice=notice, error_notice=error_notice)


@app.post("/forms")
def forms_submit():
    """Check the form, save it unpaid, then start the $2 PayPal payment."""
    user = _page_user()
    if not user:
        return redirect("/login?next=/forms")
    values = grading_forms.form_values(request.form)
    submission, errors = grading_forms.validate(values)
    if errors:
        return _forms_render(user, values, errors=errors, status=400)
    if not paypal.configured():
        notice = ("PayPal checkout is not set up yet. Write to %s and we can send "
                  "you a payment link." % _legal()["contact"])
        return _forms_render(user, values, notice=notice, error_notice=True)
    if not _turnstile_ok():
        return _forms_render(user, values, error_notice=True,
                             notice="Complete the human check, then send the form again.")
    my_key = profiles.key(user["id"])
    record = grading_forms.create(my_key, submission)
    return_url, cancel_url = _paypal_urls()
    title = "%s submission worksheet PDF" % submission["grader"]
    try:
        order = paypal.create_order(
            grading_forms.PRICE_USD, title[:PAYPAL_TITLE_MAX],
            "form-%s" % record["token"][:24], return_url, cancel_url,
            shipping_preference="NO_SHIPPING", item_category="DIGITAL_GOODS")
        sellers.save_order({
            "order_id": order["id"], "user_key": my_key, "purpose": "form_fill",
            "amount": grading_forms.PRICE_USD, "form_token": record["token"],
            "grader": submission["grader"],
        })
    except (paypal.PayPalError, OSError, ValueError) as exc:
        app.logger.warning("could not start the form fill payment: %s", exc)
        grading_forms.delete(record["token"])
        return _forms_render(user, values, error_notice=True,
                             notice="PayPal could not start the payment. Try again.")
    _count_event("form_fill_started")
    return redirect(order["approve_url"])


def _owned_paid_form(token):
    """The signed-in user's paid form record, or 404."""
    user = _signed_in()
    if not user:
        return None
    record = grading_forms.read(token)
    if (not record or record.get("user_key") != profiles.key(user["id"])
            or not record.get("paid")):
        abort(404)
    return record


@app.get("/forms/sample.pdf")
def form_sample_pdf():
    """Free sample worksheet PDF, open to everyone before payment."""
    grader = str(request.args.get("grader") or "PSA").strip().upper()
    if grader not in grading_forms.GRADERS:
        abort(404)
    record = grading_forms.sample_record(grader)
    pdf_bytes = formpdf.build(record, sample=True)
    filename = "sample-%s-submission-worksheet.pdf" % grader.lower()
    return Response(pdf_bytes, mimetype="application/pdf", headers={
        "Content-Disposition": "inline; filename=\"%s\"" % filename,
        "Cache-Control": "public, max-age=300",
        "X-Content-Type-Options": "nosniff",
    })


@app.get("/forms/<token>")
def form_result_page(token):
    """The paid form page: download the PDF and open the print view."""
    user = _page_user()
    if not user:
        return redirect("/login?next=/forms")
    record = grading_forms.read(token)
    if not record or record.get("user_key") != profiles.key(user["id"]):
        abort(404)
    if not record.get("paid"):
        return redirect("/forms?pay=pending")
    return render_template("form_result.html", user=user,
                           record=grading_forms.view(record), build=BUILD)


@app.get("/forms/<token>/pdf")
def form_pdf_download(token):
    """Send the filled submission worksheet PDF of a paid form."""
    user = _page_user()
    if not user:
        return redirect("/login?next=/forms")
    record = _owned_paid_form(token)
    data = grading_forms.view(record)
    pdf_bytes = formpdf.build(record)
    filename = "%s-submission-form-%s.pdf" % (data["grader"], data["reference"])
    disposition = "inline" if str(request.args.get("inline") or "") == "1" else "attachment"
    return Response(pdf_bytes, mimetype="application/pdf", headers={
        "Content-Disposition": "%s; filename=\"%s\"" % (disposition, filename),
        "Cache-Control": "private, no-store",
        "X-Content-Type-Options": "nosniff",
    })


@app.get("/forms/<token>/print")
def form_print_page(token):
    """A clean printable copy of a paid form; the browser print dialog opens."""
    user = _page_user()
    if not user:
        return redirect("/login?next=/forms")
    record = _owned_paid_form(token)
    return render_template("form_print.html", record=grading_forms.view(record), build=BUILD)


def _card_check_view(record):
    """A small card check result for the card form: value, details, picture."""
    if not isinstance(record, dict):
        return None
    price = record.get("price")
    price_text = ""
    if isinstance(price, (int, float)) and not isinstance(price, bool):
        price_text = "$%s" % format(float(price), ",.2f")
    matched = bool(record.get("matched")) if "matched" in record else bool(
        record.get("product_id") or record.get("url") or price is not None)
    source = record.get("price_source") or record.get("source") or ""
    scp_url = record.get("scp_url") or ""
    if (record.get("product_id") or record.get("product")) and not scp_url:
        scp_url = record.get("url") or ""
    return {
        "ok": matched,
        "matched": matched,
        "price": price if isinstance(price, (int, float)) else None,
        "price_text": price_text,
        "grade_label": record.get("grade_label") or "",
        "price_source": source,
        "source_site": record.get("price_site") or "",
        "url": record.get("url") or "",
        "scp_url": scp_url,
        "scp_error": record.get("scp_error") or "",
        "product": record.get("product") or "",
        "set_name": record.get("set_name") or "",
        "note": record.get("note") or "",
        "info": record.get("info") or {},
        "look": record.get("look") or {},
        "flags": list(record.get("flags") or []),
    }


@app.post("/api/card/details/<item_id>")
def api_card_details(item_id):
    """Set the sale price and the slab grader and cert number of one own card."""
    user = _signed_in()
    if not user:
        return jsonify({"error": "sign in to change your card", "signed_in": False}), 401
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        payload = {}
    current = next((row for row in accounts.read(user["id"])
                    if row.get("id") == str(item_id or "")), None)
    if current is None:
        return jsonify({"error": "card not found"}), 404
    if current.get("for_sale") and not current.get("sold"):
        blocked = _seat_block_reply(_quota(user), SEAT_BLOCK_SELL)
        if blocked:
            return blocked
    price = payload["price"] if "price" in payload else current.get("price")
    company = payload["slab_company"] if "slab_company" in payload else current.get("slab_company")
    cert = payload["cert_number"] if "cert_number" in payload else current.get("cert_number")
    info = {field: payload[field] for field in accounts.CARD_INFO_FIELDS if field in payload}
    try:
        cards = accounts.set_details(user["id"], item_id, price=price,
                                     slab_company=company, cert_number=cert, info=info)
    except ValueError as exc:
        message = str(exc)
        return jsonify({"error": message}), (404 if message == "card not found" else 400)
    card = next((row for row in cards if row.get("id") == str(item_id)), None)
    if card is None and info:
        # The card's id changed with its new name, set or number.
        changed = accounts.clean_card_info(info)
        if current.get("photo"):
            # Match the card's own picture first: a duplicate copy may have
            # received a new copy tag and id in the same edit.
            card = next((row for row in cards
                         if row.get("side") == current.get("side")
                         and row.get("photo") == current.get("photo")
                         and all(str(row.get(field) or "") == str(
                             (changed.get(field) if field in changed else current.get(field)) or "")
                             for field in accounts.CARD_INFO_FIELDS)), None)
        if card is None:
            probe = dict(current, **changed)
            changed_id = accounts.card_id(probe)
            card = next((row for row in cards if row.get("id") == changed_id), None)
    want_check = bool(payload.get("check"))
    check = None
    if card is not None and want_check:
        border = None
        try:
            side_card, raw = _card_border_photo(user, card)
            if raw and side_card is not None:
                border = _card_border_identify(side_card, raw)
        except Exception:  # noqa: BLE001 - the card check still runs without the border
            border = None
        record = card_prices.check_saved_card(user["id"], cards,
                                              card.get("id") or item_id)
        check = _card_check_view(record)
        if check is not None and border:
            check["border"] = {
                "known": bool(border.get("known")),
                "sport": border.get("sport") or "",
                "year": border.get("year") or "",
                "maker": border.get("maker") or "",
                "id": border.get("id") or "",
            }
    elif card is not None:
        card_prices.start_refresh_for(user["id"], cards, card.get("id") or item_id)
    _count_event("card_details_saved")
    return jsonify({"ok": True, "card": card, "check": check})


@app.delete("/api/card/photo/<item_id>")
def api_card_photo_delete(item_id):
    """Delete one own card's saved picture and take that card off sale."""
    user = _signed_in()
    if not user:
        return jsonify({"error": "sign in to delete a picture", "signed_in": False}), 401
    _remember_user(user)
    try:
        cards, old_photo = accounts.delete_photo(user["id"], item_id)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 404
    photo_deleted = False
    if old_photo and not any(card.get("photo") == old_photo for card in cards):
        photo_deleted = pictures.delete(user["id"], old_photo)
    if old_photo:
        _count_event("card_photo_deleted")
    return jsonify({"ok": True, "cards": accounts.merged_cards(cards),
                    "photo_removed": bool(old_photo),
                    "photo_deleted": bool(photo_deleted)})


@app.delete("/api/photo/<filename>")
def api_photo_delete(filename):
    """Delete one stored picture that is not used by any card of the account."""
    user = _signed_in()
    if not user:
        return jsonify({"error": "sign in to delete a picture", "signed_in": False}), 401
    if not _photo_ok(filename):
        return jsonify({"error": "no such photo"}), 404
    name = os.path.basename(filename)
    folder = pictures.folder(user["id"])
    if not os.path.isfile(os.path.join(str(folder), name)):
        return jsonify({"error": "no such photo"}), 404
    cards = accounts.read(user["id"])
    if any(card.get("photo") == name for card in cards):
        return jsonify({"error": "this picture is on a card. Use Delete picture on the card."}), 409
    if not pictures.delete(user["id"], name):
        return jsonify({"error": "the picture could not be deleted"}), 500
    _count_event("photo_deleted")
    return jsonify({"ok": True, "photo": name, "photo_deleted": True})


@app.post("/api/profile/paypal")
def api_profile_paypal():
    """Save the PayPal email that receives money from this user's card sales."""
    user = _signed_in()
    if not user:
        return jsonify({"error": "sign in to change your PayPal email", "signed_in": False}), 401
    payload = request.get_json(silent=True)
    text = payload.get("paypal_email") if isinstance(payload, dict) else ""
    try:
        profile = profiles.set_paypal_email(user, text)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except OSError as exc:
        app.logger.warning("could not save PayPal email: %s", exc)
        return jsonify({"error": "could not save the PayPal email"}), 500
    _count_event("paypal_email_saved")
    return jsonify({"ok": True, "paypal_email": profile.get("paypal_email") or ""})


@app.get("/api/slab-lookup")
def api_slab_lookup():
    """Look up a PSA slab cert number with the PSA Public API."""
    _count_event("slab_lookup")
    try:
        found = slabs.lookup(request.args.get("grader") or "", request.args.get("cert") or "")
    except slabs.SlabConfigError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 503
    except slabs.SlabNotFound as exc:
        _count_event("slab_lookup_not_found")
        return jsonify({"ok": False, "error": str(exc)}), 404
    except slabs.SlabError as exc:
        message = str(exc)
        remote = ("lookup service" in message or "Could not reach" in message
                  or "API refused" in message)
        return jsonify({"ok": False, "error": message}), (502 if remote else 400)
    _count_event("slab_lookup_found")
    return jsonify(found)


@app.get("/slab-lookup")
def slab_lookup_page():
    """Public PSA slab cert lookup page."""
    user = _page_user()
    grader = "PSA"
    cert = "".join(ch for ch in str(request.args.get("cert") or "") if ch.isalnum())[:SLAB_CERT_MAX]
    return render_template("slab_lookup.html", user=user, grader=grader, cert=cert,
                           configured={"PSA": slabs.configured("PSA")},
                           build=BUILD)


@app.post("/api/sell/<item_id>")
def api_sell(item_id):
    """List or unlist a card; carries ``fee_due`` for unpaid accounts."""
    user = _signed_in()
    if not user:
        return jsonify({"error": "sign in to sell a card", "signed_in": False}), 401
    _remember_user(user)
    payload = request.get_json(silent=True)
    want = bool(payload.get("for_sale", True)) if isinstance(payload, dict) else True
    if want:
        blocked = _seat_block_reply(_quota(user), SEAT_BLOCK_SELL)
        if blocked:
            return blocked
    try:
        cards = accounts.set_for_sale(user["id"], item_id, want)
    except ValueError as exc:
        message = str(exc)
        return jsonify({"error": message}), (404 if message == "card not found" else 400)
    if want:
        # The seller's old saved search filters must not hide the new listing.
        search_prefs.reset_filters_for(user, session)
        card_prices.start_refresh_for(user["id"], cards, item_id)
        try:
            _push_wanted_listing(user, cards, item_id)
        except Exception:
            app.logger.warning("wanted card push failed", exc_info=True)
        try:
            merged = accounts.merged_cards(cards)
            listed = next((row for row in merged
                           if str(row.get("id") or "") == str(item_id or "")
                           or any(str(side.get("id") or "") == str(item_id or "")
                                  for side in (row.get("sides") or {}).values())), None)
            if listed:
                try:
                    market_buckets.record_grade(listed)
                except Exception:
                    app.logger.warning("grade bucket failed", exc_info=True)
                my_key = profiles.key(user["id"])
                photo_name = str(listed.get("photo") or "")
                image = ""
                if photo_name and _photo_ok(photo_name):
                    image = _site_base() + "/trade/photo/%s/%s" % (
                        my_key, quote(photo_name))
                member_notify.announce_listing(my_key, listed, image=image)
        except Exception:
            app.logger.warning("member listing notice failed", exc_info=True)
    seller = sellers.status(user)
    _count_event("card_listed" if want else "card_unlisted")
    return jsonify({
        "ok": True, "cards": accounts.merged_cards(cards), "for_sale": want,
        "seller": seller, "fee": seller,
        "fee_due": bool(want and not seller["paid"]),
        "paypal_ready": paypal.configured(),
        "pay_url": "/paypal/seller" if paypal.configured() else _pay_url(),
    })


@app.post("/api/card/sold/<item_id>")
def api_card_sold(item_id):
    """Mark one own card sold after a direct PayPal payment."""
    user = _signed_in()
    if not user:
        return jsonify({"error": "sign in to mark a card sold", "signed_in": False}), 401
    _remember_user(user)
    try:
        cards = accounts.mark_sold_direct(user["id"], item_id)
    except ValueError as exc:
        message = str(exc)
        return jsonify({"error": message}), (404 if message == "card not found" else 400)
    _count_event("card_marked_sold")
    try:
        _close_card_offers(profiles.key(user["id"]), str(item_id or ""))
    except (OSError, ValueError) as exc:
        app.logger.warning("could not close the card offers: %s", exc)
    try:
        sold_card = next((row for row in cards
                          if str(row.get("id") or "") == str(item_id or "")), None) or {}
        push.send_owner_push("Card marked sold",
                             _card_title(sold_card) + " (direct PayPal payment)",
                             "/trade/card/%s/%s" % (profiles.key(user["id"]), item_id))
    except Exception:
        app.logger.warning("sale owner push failed", exc_info=True)
    return jsonify({"ok": True, "cards": accounts.merged_cards(cards)})


@app.post("/api/card/offer")
def api_card_offer():
    """Save one signed-in member's offer on a card that is for sale."""
    user = _signed_in()
    if not user:
        return jsonify({"error": "sign in to make an offer", "signed_in": False}), 401
    if not _shop_member(user):
        return jsonify({"error": "Join to make an offer"}), 403
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        payload = {}
    owner_key = str(payload.get("owner_key") or "").strip()
    card_id = str(payload.get("card_id") or "").strip()
    if not profiles.valid_key(owner_key) or not card_id:
        return jsonify({"error": "card not found"}), 404
    profile = profiles.read_by_key(owner_key)
    card = accounts.get_by_key(owner_key, card_id)
    if not profile or not card or not card.get("for_sale") or card.get("sold"):
        return jsonify({"error": "card not found"}), 404
    my_key = profiles.key(user["id"])
    if owner_key == my_key:
        return jsonify({"error": "this is your own card"}), 409
    ledger = accounts.sold_ledger_by_key(owner_key)
    if accounts.is_sold(card, ledger) or accounts.paired_other_for_sale(
            accounts.read_by_key(owner_key), card, ledger) is None:
        return jsonify({"error": "card not found"}), 404
    price = card.get("price")
    if price is None:
        return jsonify({"error": "the seller has not set a price for this card yet"}), 409
    try:
        amount = round(float(payload.get("amount")), 2)
    except (TypeError, ValueError):
        return jsonify({"error": "enter an offer amount"}), 400
    if not math.isfinite(amount) or amount < accounts.PRICE_MIN:
        return jsonify({"error": "the offer must be at least $0.01"}), 400
    if amount > float(price):
        return jsonify({"error": "the offer must be at or below the asking price"}), 400
    profile_me = profiles.read(user["id"]) or {}
    buyer_name = (profile_me.get("name") or user.get("name") or user.get("email")
                  or "User")
    try:
        row = offers.create(my_key, buyer_name, owner_key, card_id, amount)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    _count_event("offer_made", user)
    try:
        push.send_owner_push(
            "New offer: $%.2f on %s" % (amount, _offer_card_title(card)),
            "%s made an offer on a card for sale." % str(buyer_name)[:80],
            "/trade/card/%s/%s#offers" % (owner_key, card_id))
    except Exception as exc:
        app.logger.warning("could not send the offer push: %s", exc)
    return jsonify({"ok": True, "offer": _offer_view(row)})


def _offer_for_seller(offer_id: str):
    """(user, offer, my_key, error_response) for a seller offer action."""
    user = _signed_in()
    if not user:
        return None, None, "", (jsonify({"error": "sign in to change an offer",
                                          "signed_in": False}), 401)
    my_key = profiles.key(user["id"])
    row = offers.get(offer_id)
    if not row:
        return None, None, my_key, (jsonify({"error": "offer not found"}), 404)
    if row.get("owner_key") != my_key:
        return None, None, my_key, (jsonify({"error": "this offer is not for your card"}), 403)
    return user, row, my_key, None


@app.post("/api/offer/<offer_id>/accept")
def api_offer_accept(offer_id):
    """Accept one open offer on a card that is still for sale."""
    user, row, my_key, error = _offer_for_seller(offer_id)
    if error:
        return error
    card = accounts.get_by_key(my_key, str(row.get("card_id") or ""))
    ledger = accounts.sold_ledger_by_key(my_key)
    if (not card or not card.get("for_sale") or accounts.is_sold(card, ledger)
            or accounts.paired_other_for_sale(accounts.read_by_key(my_key), card,
                                              ledger) is None):
        return jsonify({"error": "this card is no longer for sale"}), 409
    try:
        updated = offers.accept(offer_id, my_key)
    except (LookupError, PermissionError, ValueError) as exc:
        return jsonify({"error": str(exc)}), 400
    _count_event("offer_accepted", user)
    return jsonify({"ok": True, "offer": _offer_view(updated)})


@app.post("/api/offer/<offer_id>/decline")
def api_offer_decline(offer_id):
    """Decline one open offer."""
    user, _row, my_key, error = _offer_for_seller(offer_id)
    if error:
        return error
    try:
        updated = offers.decline(offer_id, my_key)
    except (LookupError, PermissionError, ValueError) as exc:
        return jsonify({"error": str(exc)}), 400
    _count_event("offer_declined", user)
    return jsonify({"ok": True, "offer": _offer_view(updated)})


@app.post("/deal-review/<order_id>")
def deal_review_submit(order_id):
    """Save the signed-in buyer's or seller's review of one paid card sale."""
    user = _signed_in()
    if not user:
        return redirect("/login?next=/dashboard")
    my_key = profiles.key(user["id"])
    back = _deal_back(request.form.get("back"))
    try:
        userreviews.submit(order_id, my_key, request.form.get("stars"), request.form.get("text"))
    except LookupError:
        return redirect(_deal_redirect(back, "notfound"))
    except PermissionError:
        return redirect(_deal_redirect(back, "bad"))
    except ValueError as exc:
        code = str(exc) if str(exc) in ("stars", "text", "contact") else "bad"
        return redirect(_deal_redirect(back, code))
    _count_event("sale_review_given", user)
    return redirect(_deal_redirect(back, "ok"))


@app.post("/api/profile/contact")
def api_profile_contact():
    """Save the optional contact info shown only to signed-in members."""
    user = _signed_in()
    if not user:
        return jsonify({"error": "sign in to change contact info", "signed_in": False}), 401
    payload = request.get_json(silent=True)
    text = payload.get("contact") if isinstance(payload, dict) else ""
    try:
        profile = profiles.set_contact(user, text)
    except OSError as exc:
        app.logger.warning("could not save contact info: %s", exc)
        return jsonify({"error": "could not save contact info"}), 500
    return jsonify({"ok": True, "contact": profile.get("contact") or ""})


def _start_plan_order(user, back: str) -> dict:
    """Create one PayPal order for the $10 month pass: 30 days of grading and selling."""
    return_url, cancel_url = _paypal_urls()
    my_key = profiles.key(user["id"])
    month = sellers.status(user)["month"]
    order = paypal.create_order(
        sellers.PLAN_PRICE_USD,
        "%d days of grading and selling" % sellers.PLAN_DAYS,
        "pass-%s-%s" % (my_key, month), return_url, cancel_url,
        shipping_preference="NO_SHIPPING", item_category="DIGITAL_GOODS")
    sellers.save_order({"order_id": order["id"], "user_key": my_key,
                        "purpose": "pass", "amount": sellers.PLAN_PRICE_USD,
                        "month": month, "back": back})
    return order


@app.get("/paypal/seller")
def paypal_seller():
    """Start the $10 month pass payment from Trade. The pass includes selling."""
    user = _page_user()
    if not user:
        return redirect("/login?next=/paypal/seller")
    if sellers.is_paid(user):
        return redirect("/trade?pay=already")
    store, seat = stores.find_for_key(profiles.key(user["id"]))
    if store and seat and seat.get("status") == "active":
        return redirect("/paypal/seat/" + seat["key"])
    if not paypal.configured():
        return redirect("/trade?pay=notready")
    if not _turnstile_ok():
        return redirect("/pay?human=1")
    try:
        order = _start_plan_order(user, "trade")
    except (paypal.PayPalError, OSError, ValueError) as exc:
        app.logger.warning("could not start the month pass payment: %s", exc)
        return redirect("/trade?pay=error")
    return redirect(order["approve_url"])


@app.get("/paypal/pass")
@app.get("/paypal/minutes")
def paypal_pass():
    """Start the $10 month pass payment: 30 days of grading and selling."""
    user = _page_user()
    if not user:
        return redirect("/login?next=/paypal/pass")
    if usage.is_unlimited(user):
        return redirect("/grader?pay=owner")
    store, seat = stores.find_for_key(profiles.key(user["id"]))
    if store and seat and seat.get("status") == "active":
        return redirect("/paypal/seat/" + seat["key"])
    if not _turnstile_ok():
        return redirect("/pay?human=1")
    if not paypal.configured():
        return redirect(_pay_url())
    back = "cgstore" if request.args.get("next") in ("cgstore", "shopify") else "home"
    try:
        order = _start_plan_order(user, back)
    except (paypal.PayPalError, OSError, ValueError) as exc:
        app.logger.warning("could not start the month pass payment: %s", exc)
        return redirect("/cgstore?pay=error" if back == "cgstore" else "/grader?pay=error")
    return redirect(order["approve_url"])


def _start_trial_order(user) -> dict:
    """Create one PayPal order for the one-time $1, 7-day trial pass."""
    return_url, cancel_url = _paypal_urls()
    my_key = profiles.key(user["id"])
    month = sellers.status(user)["month"]
    amount = "%.2f" % float(usage.TRIAL_PRICE_USD)
    order = paypal.create_order(
        amount,
        "$%d %d-day trial of grading and selling" % (usage.TRIAL_PRICE_USD, usage.TRIAL_DAYS),
        "trial-%s-%s" % (my_key, month), return_url, cancel_url,
        shipping_preference="NO_SHIPPING", item_category="DIGITAL_GOODS")
    sellers.save_order({"order_id": order["id"], "user_key": my_key,
                        "purpose": "trial", "amount": amount, "back": "home"})
    return order


@app.get("/paypal/trial")
def paypal_trial():
    """Start the one-time $1 week trial payment."""
    user = _page_user()
    if not user:
        return redirect("/login?next=/paypal/trial")
    if not usage.trial_available(user):
        return redirect("/pay?trial=used")
    if not paypal.configured():
        return redirect("/pay?trial=notready")
    if not _turnstile_ok():
        return redirect("/pay?human=1")
    try:
        order = _start_trial_order(user)
    except (paypal.PayPalError, OSError, ValueError) as exc:
        app.logger.warning("could not start the trial payment: %s", exc)
        return redirect("/pay?trial=error")
    return redirect(order["approve_url"])


@app.post("/api/paypal/order")
def api_paypal_order():
    """Create one PayPal order for the Pay Later button on the pay page."""
    user = _signed_in()
    if not user:
        return jsonify({"error": "sign in to pay"}), 401
    payload = request.get_json(silent=True)
    purpose = str(payload.get("purpose") or "").strip() if isinstance(payload, dict) else ""
    if purpose not in ("pass", "trial", "card"):
        return jsonify({"error": "bad payment purpose"}), 400
    if not _turnstile_ok(payload):
        return jsonify({"error": "Complete the human check above, then try again."}), 403
    if purpose == "card":
        if not _shop_member(user):
            return jsonify({"error": "Join to pay with PayPal"}), 403
        owner_key = str(payload.get("owner_key") or "").strip()
        card_id = str(payload.get("card_id") or "").strip()
        order, _detail, code = _start_card_order(user, owner_key, card_id)
        if code:
            status = 404 if code == "missing" else (502 if code == "error" else 409)
            return jsonify({"error": CARD_PAY_ERRORS.get(code, "card payment could not start")}), status
        return jsonify({"id": order["id"]})
    if not paypal.configured():
        return jsonify({"error": "PayPal is not set up yet"}), 503
    if usage.is_unlimited(user):
        return jsonify({"error": "this account does not need a pass"}), 409
    if purpose == "trial":
        if not usage.trial_available(user):
            return jsonify({"error": "the trial is not open"}), 409
        try:
            order = _start_trial_order(user)
        except (paypal.PayPalError, OSError, ValueError) as exc:
            app.logger.warning("could not start the Pay Later trial order: %s", exc)
            return jsonify({"error": "PayPal could not start the payment"}), 502
        return jsonify({"id": order["id"]})
    store, seat = stores.find_for_key(profiles.key(user["id"]))
    if store and seat and seat.get("status") == "active":
        return jsonify({"error": "pay for your store seat from the store banner"}), 409
    try:
        order = _start_plan_order(user, "home")
    except (paypal.PayPalError, OSError, ValueError) as exc:
        app.logger.warning("could not start the Pay Later pass order: %s", exc)
        return jsonify({"error": "PayPal could not start the payment"}), 502
    return jsonify({"id": order["id"]})


def _start_seat_order(user, store: dict, seat: dict) -> dict:
    """Create a PayPal order for one store seat's month pass."""
    return_url, cancel_url = _paypal_urls()
    title = "%s seat: %s" % (store.get("name") or "Store", seat.get("name") or "Seat")
    order = paypal.create_order(
        sellers.PLAN_PRICE_USD, title[:PAYPAL_TITLE_MAX],
        "seat-%s-%s" % (str(store.get("key") or "")[:8], str(seat.get("key") or "")[:20]),
        return_url, cancel_url, shipping_preference="NO_SHIPPING",
        item_category="DIGITAL_GOODS")
    sellers.save_order({
        "order_id": order["id"], "user_key": profiles.key(user["id"]),
        "purpose": "seat", "amount": sellers.PLAN_PRICE_USD, "back": "store",
        "store_key": store["key"], "store_name": store.get("name") or "",
        "seat_key": seat["key"], "seat_name": seat.get("name") or "",
        "seat_usage": seat.get("usage") or "",
    })
    return order


def _start_store_order(user, store: dict, seats: list) -> dict:
    """Create one PayPal order for every active seat's month pass."""
    return_url, cancel_url = _paypal_urls()
    count = len(seats)
    amount = "%.2f" % (float(sellers.PLAN_PRICE_USD) * count)
    title = "%s — %d seat%s, %d days of grading and selling" % (
        store.get("name") or "Store", count, "" if count == 1 else "s", sellers.PLAN_DAYS)
    order = paypal.create_order(
        amount, title[:PAYPAL_TITLE_MAX], "store-%s" % str(store.get("key") or "")[:24],
        return_url, cancel_url, shipping_preference="NO_SHIPPING",
        item_category="DIGITAL_GOODS")
    sellers.save_order({
        "order_id": order["id"], "user_key": profiles.key(user["id"]),
        "purpose": "store_seats", "amount": amount, "back": "store",
        "store_key": store["key"], "store_name": store.get("name") or "",
        "seat_usages": [seat.get("usage") or "" for seat in seats],
    })
    return order


def _store_back(order, code: str = "") -> str:
    """The store banner path of an order (with its pay notice), or of no order."""
    store = stores.get(str((order or {}).get("store_key") or ""))
    base = "/banner/" + store["invite"] if (store and stores.invite_ok(store.get("invite") or "")) else "/store"
    return (base + "?pay=" + code) if code else base


@app.get("/paypal/store/<token>")
def paypal_store_seats(token):
    """Start one PayPal payment for the $10 month pass of every active seat."""
    user = _page_user()
    if not user:
        return redirect("/login?next=/banner/" + quote(token))
    store = stores.find_by_invite(token)
    if not store:
        abort(404)
    if store.get("head") != profiles.key(user["id"]):
        abort(403)
    seats = [seat for seat in store.get("seats") or [] if seat.get("status") == "active"]
    if not seats:
        return redirect("/banner/" + token + "?pay=error")
    if not paypal.configured():
        return redirect("/banner/" + token + "?pay=notready")
    if not _turnstile_ok():
        return redirect(_store_back({"store_key": store["key"]}, "human"))
    try:
        order = _start_store_order(user, store, seats)
    except (paypal.PayPalError, OSError, ValueError) as exc:
        app.logger.warning("could not start the store seat payment: %s", exc)
        return redirect(_store_back({"store_key": store["key"]}, "error"))
    session["pay_back"] = _store_back({"store_key": store["key"]})
    session.pop("pay_done", None)
    return redirect(order["approve_url"])


@app.get("/paypal/seat/<seat_key>")
def paypal_seat(seat_key):
    """Start the $10 month pass payment for one seat of a store."""
    user = _page_user()
    if not user:
        return redirect("/login?next=/store")
    store, seat = stores.find_seat(seat_key)
    if not store or not seat:
        abort(404)
    my_key = profiles.key(user["id"])
    if my_key not in (store.get("head"), seat.get("key")):
        abort(403)
    if not paypal.configured():
        return redirect(_store_back({"store_key": store["key"]}, "notready"))
    if not _turnstile_ok():
        return redirect(_store_back({"store_key": store["key"]}, "human"))
    try:
        order = _start_seat_order(user, store, seat)
    except (paypal.PayPalError, OSError, ValueError) as exc:
        app.logger.warning("could not start the seat payment: %s", exc)
        return redirect(_store_back({"store_key": store["key"]}, "error"))
    session["pay_back"] = _store_back({"store_key": store["key"]})
    session.pop("pay_done", None)
    return redirect(order["approve_url"])


CARD_PAY_ERRORS = {
    "missing": "card not found",
    "own": "this is your own card",
    "unavailable": "card payments are not active yet",
    "noprice": "the seller has not set a price for this card yet",
    "noseller": "the seller has not added a PayPal email for payouts yet",
    "selleronboard": "the seller has not verified PayPal payouts yet",
    "error": "PayPal could not start the payment",
}


def _site_card_seller(profile) -> bool:
    """True when the seller is the site owner account: paid through the site PayPal."""
    return _private_owner(profile)


def _checkout_card(user, owner_key: str, item_id: str):
    """(profile, card, detail_url, error_code) for starting a card checkout."""
    if not profiles.valid_key(owner_key):
        return None, None, "", "missing"
    profile = profiles.read_by_key(owner_key)
    card = accounts.get_by_key(owner_key, item_id)
    if not profile or not card or not card.get("for_sale"):
        return None, None, "", "missing"
    if accounts.paired_other_for_sale(accounts.read_by_key(owner_key), card,
                                      accounts.sold_ledger_by_key(owner_key)) is None:
        return None, None, "", "missing"
    detail = "/trade/card/%s/%s" % (owner_key, item_id)
    if owner_key == profiles.key(user["id"]):
        return None, None, detail, "own"
    site_card = _site_card_seller(profile)
    if site_card:
        if not paypal.configured():
            return None, None, detail, "unavailable"
    elif not paypal.marketplace_ready():
        return None, None, detail, "unavailable"
    if card.get("price") is None:
        return None, None, detail, "noprice"
    if not site_card and not str(profile.get("paypal_email") or "").strip():
        return None, None, detail, "noseller"
    if (not site_card and paypal.escrow_enabled()
            and paypal.partner_onboarding_configured()
            and not onboarding.seller_ready(owner_key)):
        return None, None, detail, "selleronboard"
    return profile, card, detail, ""


def _start_card_order(user, owner_key: str, item_id: str):
    """Create a PayPal order for one for-sale card; returns (order, detail, error_code)."""
    profile, card, detail, code = _checkout_card(user, owner_key, item_id)
    if code:
        return None, detail, code
    seller_email = str(profile.get("paypal_email") or "").strip()
    amount = "%.2f" % float(card["price"])
    title = _card_title(card)
    return_url, cancel_url = _paypal_urls()
    site_card = _site_card_seller(profile)
    escrow = False if site_card else paypal.escrow_enabled()
    payee_email = "" if site_card else seller_email
    try:
        if site_card:
            order = paypal.create_order(
                amount, title[:PAYPAL_TITLE_MAX],
                "card-%s-%s" % (owner_key[:12], str(card.get("id"))[:40]),
                return_url, cancel_url, shipping_preference="GET_FROM_FILE",
                item_category="PHYSICAL_GOODS")
        else:
            order = paypal.create_order(
                amount, title[:PAYPAL_TITLE_MAX],
                "card-%s-%s" % (owner_key[:12], str(card.get("id"))[:40]),
                return_url, cancel_url, payee_email=payee_email, escrow=escrow,
                shipping_preference="GET_FROM_FILE", item_category="PHYSICAL_GOODS")
        sellers.save_order({
            "order_id": order["id"], "user_key": profiles.key(user["id"]),
            "purpose": "sale", "amount": amount, "seller_key": owner_key,
            "card_id": card["id"], "escrow": escrow, "payee_email": payee_email,
            "create_debug_id": paypal.last_debug_id(),
        })
    except (paypal.PayPalError, OSError, ValueError) as exc:
        app.logger.warning("could not start the card sale payment: %s", exc)
        return None, detail, "error"
    _count_event("sale_started")
    return order, detail, ""


@app.get("/pay/card/<owner_key>/<item_id>")
def pay_card(owner_key, item_id):
    """Start a PayPal payment for one card, paid to the seller or to the site."""
    user = _page_user()
    if not _shop_member(user):
        return redirect("/login")
    if not _turnstile_ok():
        return redirect("/cgstore?human=1")
    order, detail, code = _start_card_order(user, owner_key, item_id)
    if code == "missing":
        abort(404)
    if code:
        return redirect(detail + "?pay=" + code)
    return redirect(order["approve_url"])


def _start_offer_order(user, row: dict):
    """Create a PayPal order for one accepted offer; returns (order, detail, code)."""
    owner_key = str(row.get("owner_key") or "")
    card_id = str(row.get("card_id") or "")
    profile, card, detail, code = _checkout_card(user, owner_key, card_id)
    if code:
        return None, detail, code
    seller_email = str(profile.get("paypal_email") or "").strip()
    amount = "%.2f" % float(row.get("amount") or 0)
    title = _card_title(card)
    return_url, cancel_url = _paypal_urls()
    site_card = _site_card_seller(profile)
    escrow = False if site_card else paypal.escrow_enabled()
    payee_email = "" if site_card else seller_email
    ref = "offer-%s-%s" % (owner_key[:12], str(card.get("id"))[:40])
    try:
        if site_card:
            order = paypal.create_order(amount, title[:PAYPAL_TITLE_MAX], ref,
                                        return_url, cancel_url,
                                        shipping_preference="GET_FROM_FILE",
                                        item_category="PHYSICAL_GOODS")
        else:
            order = paypal.create_order(amount, title[:PAYPAL_TITLE_MAX], ref,
                                        return_url, cancel_url,
                                        payee_email=payee_email, escrow=escrow,
                                        shipping_preference="GET_FROM_FILE",
                                        item_category="PHYSICAL_GOODS")
        sellers.save_order({
            "order_id": order["id"], "user_key": profiles.key(user["id"]),
            "purpose": "offer", "amount": amount, "seller_key": owner_key,
            "card_id": card["id"], "escrow": escrow, "payee_email": payee_email,
            "offer_id": str(row.get("id") or ""),
            "create_debug_id": paypal.last_debug_id(),
        })
    except (paypal.PayPalError, OSError, ValueError) as exc:
        app.logger.warning("could not start the offer payment: %s", exc)
        return None, detail, "error"
    _count_event("offer_payment_started", user)
    return order, detail, ""


@app.get("/pay/offer/<offer_id>")
def pay_offer(offer_id):
    """Start the PayPal payment for one accepted offer."""
    user = _page_user()
    if not _shop_member(user):
        return redirect("/login")
    my_key = profiles.key(user["id"])
    row = offers.get(offer_id)
    if not row:
        return redirect("/search?pay=error")
    detail = "/trade/card/%s/%s" % (row.get("owner_key") or "",
                                    row.get("card_id") or "")
    if row.get("buyer_key") != my_key:
        return redirect("/trade?pay=error")
    if row.get("status") != offers.ACCEPTED:
        return redirect(detail + "?pay=offernotopen")
    if not _turnstile_ok():
        return redirect(detail + "?pay=human")
    order, detail, code = _start_offer_order(user, row)
    if code == "missing":
        return redirect("/search?pay=error")
    if code:
        return redirect((detail or "/search") + "?pay=" + code)
    return redirect(order["approve_url"])


RETURN_PURPOSES = ("sale", "offer", "seller", "pass", "trial", "minutes", "seat",
                   "store_seats", "form_fill", "feature")

FEATURE_MIN_USD = 2.00
FEATURE_MAX_USD = 10000.00


def _feature_amount(value):
    """A featured listing fee of $2 or more with at most two decimals, or None."""
    text = str(value if value is not None else "").strip().replace(",", ".")
    if not text:
        return None
    try:
        amount = float(text)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(amount) or amount < FEATURE_MIN_USD or amount > FEATURE_MAX_USD:
        return None
    if abs(amount * 100 - round(amount * 100)) > 1e-6:
        return None
    return "%.2f" % round(amount, 2)


def _feature_card(user_key: str, item_id: str):
    card = accounts.get_by_key(user_key, item_id)
    if not card or not card.get("for_sale") or card.get("sold"):
        return None
    if accounts.is_sold(card, accounts.sold_ledger_by_key(user_key)):
        return None
    return card


def _return_feature_card(order: dict):
    seller_key = str(order.get("seller_key") or "")
    card_id = str(order.get("card_id") or "")
    if not profiles.valid_key(seller_key) or not card_id:
        return None
    card = accounts.get_by_key(seller_key, card_id)
    if not card or not card.get("for_sale") or card.get("sold"):
        return None
    if accounts.is_sold(card, accounts.sold_ledger_by_key(seller_key)):
        return None
    return card


def _sale_detail_url(order: dict) -> str:
    """Card detail path for a sale order, or '' when its keys are invalid."""
    seller_key = str(order.get("seller_key") or "")
    card_id = str(order.get("card_id") or "")
    if profiles.valid_key(seller_key) and card_id:
        return "/trade/card/%s/%s" % (seller_key, card_id)
    return ""


def _return_fail_url(order: dict, purpose: str, sale_detail: str) -> str:
    """Where to send the buyer after a failed or invalid return."""
    if purpose == "feature":
        return "/list?feature=error"
    if purpose in ("sale", "offer"):
        return (sale_detail + "?pay=error") if sale_detail else "/search?pay=error"
    if purpose in ("seat", "store_seats"):
        return _store_back(order, "error")
    if purpose == "form_fill":
        return "/forms?pay=error"
    if purpose == "seller" or (purpose == "pass" and order.get("back") == "trade"):
        return "/trade?pay=error"
    if purpose == "pass" and order.get("back") in ("cgstore", "shopify"):
        return "/cgstore?pay=error"
    if purpose == "trial":
        return "/pay?trial=error"
    return "/grader?pay=error"


def _return_store_usages(order: dict) -> list:
    """Valid seat usage keys of a store-seat order, or [] when invalid."""
    items = order.get("seat_usages") if isinstance(order.get("seat_usages"), list) else []
    if not items or len(items) > stores.SEAT_LIMIT:
        return []
    if not all(usage.valid_key(item) for item in items):
        return []
    expected = "%.2f" % (float(sellers.PLAN_PRICE_USD) * len(items))
    return items if str(order.get("amount")) == expected else []


def _return_sale_card(order: dict, sale_detail: str):
    """The card of a valid sale order, or None when missing, unsold or mispriced."""
    if not sale_detail:
        return None
    card = accounts.get_by_key(str(order.get("seller_key") or ""),
                               str(order.get("card_id") or ""))
    if not card or not card.get("for_sale"):
        return None
    if "%.2f" % float(card.get("price") or 0) != str(order.get("amount")):
        return None
    seller_key = str(order.get("seller_key") or "")
    ledger = accounts.sold_ledger_by_key(seller_key)
    if accounts.is_sold(card, ledger):
        return None
    if accounts.paired_other_for_sale(
            accounts.read_by_key(seller_key), card, ledger) is None:
        return None
    return card


def _return_offer_card(order: dict):
    """The card of a valid accepted-offer order, or None when invalid."""
    row = offers.get(str(order.get("offer_id") or ""))
    if not row or row.get("status") != offers.ACCEPTED:
        return None
    seller_key = str(order.get("seller_key") or "")
    card_id = str(order.get("card_id") or "")
    if (seller_key != str(row.get("owner_key") or "")
            or card_id != str(row.get("card_id") or "")
            or str(row.get("buyer_key") or "") != str(order.get("user_key") or "")):
        return None
    try:
        if "%.2f" % float(row.get("amount") or 0) != str(order.get("amount")):
            return None
    except (TypeError, ValueError):
        return None
    card = accounts.get_by_key(seller_key, card_id)
    if not card or not card.get("for_sale"):
        return None
    ledger = accounts.sold_ledger_by_key(seller_key)
    if accounts.is_sold(card, ledger):
        return None
    if accounts.paired_other_for_sale(
            accounts.read_by_key(seller_key), card, ledger) is None:
        return None
    return card


def _capture_return_order(order_id: str, order: dict, purpose: str):
    """Capture a PayPal order. Returns (captured, error_response)."""
    try:
        if purpose in ("sale", "offer"):
            captured = paypal.capture_order(
                order_id, payee_email=str(order.get("payee_email") or ""),
                escrow=bool(order.get("escrow")))
        else:
            captured = paypal.capture_order(order_id)
    except paypal.PayPalError as exc:
        app.logger.warning("could not capture the PayPal order %s: %s", order_id, exc)
        return None, exc
    return captured, None


def _notify_new_membership(user, order_id: str = "", trial=False) -> None:
    """Mail both owners about a new paid membership and watch for 10 in 10 minutes."""
    try:
        member = {"id": (user or {}).get("id"), "email": (user or {}).get("email") or "",
                  "name": (user or {}).get("name") or ""}
        user_key = profiles.key(str(member["id"] or ""))
        when = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        quota = usage.status(member)
        notify.send_new_member(member["name"] or member["email"] or "A new member",
                               member["email"], quota.get("pass_until") or "", order_id, when,
                               trial_days=usage.TRIAL_DAYS if trial else 0)
        notify.note_paid_member(user_key)
        label = (("New $%d trial member: " % usage.TRIAL_PRICE_USD)
                 if trial else "New paid membership: ")
        push.send_owner_push(label + (member["name"] or member["email"] or "A new member"),
                             "Tap to open the owner dashboard.", "/dashboard")
    except Exception as exc:
        app.logger.warning("could not send the new membership mail: %s", exc)


def _finish_seller_return(user, order: dict, order_id: str):
    """Legacy seller month paid: unlock selling for the current month."""
    sellers.mark_paid(user, order_id)
    sellers.delete_order(order_id)
    _count_event("seller_fee_paid")
    _notify_new_membership(user, order_id)
    return redirect("/trade?pay=success")


def _finish_seat_return(user, order: dict, order_id: str):
    """Credit one seat's month pass and return to its store banner."""
    try:
        usage.credit_pass_by_key(str(order.get("seat_usage") or ""))
    except (OSError, ValueError) as exc:
        app.logger.warning("could not add the seat month pass %s: %s", order_id, exc)
        return None
    sellers.delete_order(order_id)
    _count_event("seat_paid")
    _notify_new_membership(user, order_id)
    session["pay_done"] = _store_back(order)
    session.pop("pay_back", None)
    return redirect(_store_back(order, "seat_ok"))


def _finish_store_seats_return(user, order: dict, order_id: str, store_usages: list):
    """Credit every active seat's month pass and return to the store banner."""
    try:
        for seat_usage in store_usages:
            usage.credit_pass_by_key(str(seat_usage))
    except (OSError, ValueError) as exc:
        app.logger.warning("could not add the store seat month passes %s: %s", order_id, exc)
        return None
    sellers.delete_order(order_id)
    _count_event("store_seats_paid")
    _notify_new_membership(user, order_id)
    session["pay_done"] = _store_back(order)
    session.pop("pay_back", None)
    return redirect(_store_back(order, "seats_ok"))


def _finish_trial_return(user, order: dict, order_id: str):
    """Credit the one-time $1 week trial, claim the archive and return home."""
    usage.credit_trial(user, order_id=order_id)
    _claim_archive(user)
    sellers.delete_order(order_id)
    _count_event("trial_paid")
    _notify_new_membership(user, order_id, trial=True)
    return redirect("/grader?pay=trial")


def _finish_pass_return(user, order: dict, order_id: str):
    """Credit the month pass, claim the visitor archive and return home."""
    usage.credit_pass(user)
    _claim_archive(user)
    sellers.delete_order(order_id)
    _count_event("pass_paid")
    _notify_new_membership(user, order_id)
    if order.get("back") == "trade":
        return redirect("/trade?pay=success")
    if order.get("back") in ("cgstore", "shopify"):
        return redirect("/cgstore?pay=pass")
    if not str(user.get("email") or "").strip():
        return redirect("/dashboard?pay=pass#account")
    return redirect("/grader?pay=pass")


def _finish_minutes_return(user, order_id: str):
    """Credit a legacy $5 minute order."""
    usage.credit_user(user, sellers.LEGACY_MINUTES_SECONDS)
    _claim_archive(user)
    sellers.delete_order(order_id)
    _count_event("minutes_paid")
    return redirect("/grader?pay=minutes")


def _finish_sale_return(user, my_key: str, order: dict, order_id: str, card: dict, captured: dict):
    """Record a paid card sale and mark the card sold."""
    info = paypal.capture_details(captured)
    paid_at = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    disbursement_mode = info.get("disbursement_mode") or ("DELAYED" if order.get("escrow") else "INSTANT")
    escrow_held = bool(order.get("escrow")) or disbursement_mode == "DELAYED"
    sale = {
        "card_id": card.get("id"),
        "title": " ".join(str(card.get(key) or "") for key in
                          ("year", "set", "name", "number")).strip(),
        "buyer_key": my_key, "seller_key": order.get("seller_key"),
        "amount": order.get("amount"), "escrow": escrow_held,
        "payee_email": order.get("payee_email"),
        "capture_id": info.get("capture_id") or "",
        "seller_protection": info.get("seller_protection") or {},
        "disbursement_mode": disbursement_mode,
        "release_status": ("waiting" if escrow_held and info.get("capture_id") else "instant"),
        "paid_at": paid_at,
        "capture_debug_id": paypal.last_debug_id(),
    }
    try:
        sellers.save_sale(order_id, sale)
        sold = accounts.mark_sold_by_key(str(order.get("seller_key") or ""),
                                         str(order.get("card_id") or ""),
                                         {"buyer_key": my_key, "amount": sale["amount"],
                                          "escrow": sale["escrow"], "paid_at": paid_at,
                                          "capture_id": sale["capture_id"]})
    except (OSError, ValueError) as exc:
        app.logger.warning("could not record the card sale %s: %s", order_id, exc)
        return None
    if sold is None:
        return None
    try:
        offer_id = str(order.get("offer_id") or "")
        if offer_id:
            offers.mark_paid(offer_id)
        _close_card_offers(str(order.get("seller_key") or ""),
                           str(order.get("card_id") or ""), keep_id=offer_id)
    except (OSError, ValueError) as exc:
        app.logger.warning("could not update the offers for sale %s: %s", order_id, exc)
    sellers.delete_order(order_id)
    _count_event("sale_paid")
    try:
        # The buyer got the card they wanted, so remove their wanted entry portion.
        removed = wanted.remove_matching(my_key, card)
        if removed:
            _count_event("card_wanted_bought", user)
    except (OSError, ValueError) as exc:
        app.logger.warning("could not remove the buyer's wanted card: %s", exc)
    try:
        _push_sale_alerts(sale, card, str(order.get("seller_key") or ""), my_key)
    except Exception:
        app.logger.warning("sale push alerts failed", exc_info=True)
    return redirect("/trade/card/%s/%s?pay=success" % (order["seller_key"], card.get("id")))


def _return_without_order(order) -> str:
    """Return path when the order is missing or belongs to someone else."""
    if order and order.get("purpose") == "feature":
        return "/list?feature=error"
    if order and order.get("purpose") == "form_fill":
        return "/forms?pay=error"
    if order and order.get("purpose") == "trial":
        return "/pay?trial=error"
    if order and order.get("store_key"):
        return _store_back(order, "error")
    if not order:
        done = str(session.pop("pay_done", "") or "")
        back = str(session.pop("pay_back", "") or "")
        if done or back:
            return (done or back) + "?pay=done"
    return "/trade?pay=error"


def _prepare_return_order(order: dict, purpose: str):
    """Validate a return order. Returns (fail_url, card, store_usages, valid)."""
    sale_detail = _sale_detail_url(order) if purpose in ("sale", "offer") else ""
    fail = _return_fail_url(order, purpose, sale_detail)
    if purpose not in RETURN_PURPOSES:
        return fail, None, [], False
    card = None
    if purpose == "sale":
        card = _return_sale_card(order, sale_detail)
    elif purpose == "offer":
        card = _return_offer_card(order)
    elif purpose == "feature":
        card = _return_feature_card(order)
        amount = _feature_amount(order.get("amount"))
        if (card is None or amount is None or str(order.get("amount")) != amount
                or str(order.get("user_key") or "") != str(order.get("seller_key") or "")):
            return fail, None, [], False
    if purpose in ("sale", "offer") and card is None:
        return fail, None, [], False
    if purpose == "minutes" and order.get("amount") != sellers.LEGACY_MINUTES_PRICE_USD:
        return fail, None, [], False
    if purpose in ("pass", "seat") and order.get("amount") != sellers.PLAN_PRICE_USD:
        return fail, None, [], False
    if (purpose == "trial"
            and order.get("amount") != "%.2f" % float(usage.TRIAL_PRICE_USD)):
        return fail, None, [], False
    store_usages = _return_store_usages(order) if purpose == "store_seats" else []
    if purpose == "store_seats" and not store_usages:
        return fail, None, [], False
    if purpose == "form_fill":
        if order.get("amount") != grading_forms.PRICE_USD:
            return fail, None, [], False
        record = grading_forms.read(order.get("form_token"))
        if not record or record.get("paid"):
            return fail, None, [], False
    return fail, card, store_usages, True


def _finish_form_return(user, order: dict, order_id: str, captured: dict):
    """Mark the $2 form fill paid, save the capture id and open the result page."""
    token = str(order.get("form_token") or "")
    record = grading_forms.read(token)
    if (not record or record.get("paid")
            or record.get("user_key") != profiles.key(user["id"])):
        return None
    info = paypal.capture_details(captured) if isinstance(captured, dict) else {}
    try:
        grading_forms.mark_paid(token, order_id, str(info.get("capture_id") or ""))
    except (OSError, ValueError) as exc:
        app.logger.warning("could not mark the form fill %s paid: %s", order_id, exc)
        return None
    sellers.delete_order(order_id)
    _count_event("form_fill_paid")
    return redirect("/forms/%s?pay=success" % token)


def _finish_feature_return(user, order: dict, order_id: str, card: dict, captured: dict):
    """Mark one for-sale listing featured until it is sold, after the fee is paid."""
    info = paypal.capture_details(captured) if isinstance(captured, dict) else {}
    paid_at = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    record = {"active": True, "amount": str(order.get("amount") or ""),
              "paid_at": paid_at, "capture_id": str(info.get("capture_id") or ""),
              "order_id": order_id}
    try:
        accounts.set_featured(user["id"], str(order.get("card_id") or ""), record)
    except (OSError, ValueError) as exc:
        app.logger.warning("could not mark the card featured %s: %s", order_id, exc)
        return None
    sellers.delete_order(order_id)
    _count_event("featured_listing_paid")
    return redirect("/list?feature=success")


def _finish_return(user, my_key: str, order: dict, order_id: str, purpose: str,
                   card, store_usages: list, captured: dict, fail: str):
    """Credit a captured order according to its purpose."""
    plan_amount = sellers.PLAN_PRICE_USD
    if purpose == "feature":
        return _finish_feature_return(user, order, order_id, card, captured) or redirect(fail)
    if purpose == "form_fill":
        return _finish_form_return(user, order, order_id, captured) or redirect(fail)
    if purpose == "seller":
        if order.get("amount") != sellers.SELLER_FEE_USD:
            return redirect(fail)
        return _finish_seller_return(user, order, order_id)
    if purpose == "seat":
        if order.get("amount") != plan_amount:
            return redirect(fail)
        return _finish_seat_return(user, order, order_id) or redirect(fail)
    if purpose == "store_seats":
        return _finish_store_seats_return(user, order, order_id, store_usages) or redirect(fail)
    if purpose == "pass":
        if order.get("amount") != plan_amount:
            return redirect(fail)
        return _finish_pass_return(user, order, order_id)
    if purpose == "trial":
        if order.get("amount") != "%.2f" % float(usage.TRIAL_PRICE_USD):
            return redirect(fail)
        return _finish_trial_return(user, order, order_id)
    if purpose == "minutes":
        return _finish_minutes_return(user, order_id)
    if purpose == "offer":
        return _finish_sale_return(user, my_key, order, order_id, card, captured) or redirect(fail)
    if purpose == "sale":
        return _finish_sale_return(user, my_key, order, order_id, card, captured) or redirect(fail)
    return redirect("/trade?pay=error")


@app.get("/paypal/return")
def paypal_return():
    """PayPal return: validate the order, capture it and credit the purchase."""
    user = _page_user()
    if not user:
        return redirect("/login")
    order_id = str(request.args.get("token") or "").strip()
    order = sellers.read_order(order_id)
    my_key = profiles.key(user["id"])
    if not order or order.get("user_key") != my_key:
        return redirect(_return_without_order(order))
    purpose = str(order.get("purpose") or "")
    if purpose not in ("seat", "store_seats"):
        session.pop("pay_done", None)
        session.pop("pay_back", None)
    lock = (accounts._user_lock(str(order.get("seller_key") or ""))
            if purpose in ("sale", "offer", "feature") else nullcontext())
    with lock:
        fail, card, store_usages, valid = _prepare_return_order(order, purpose)
        if not valid:
            return redirect(fail)
        captured, error = _capture_return_order(order_id, order, purpose)
        if error and purpose in ("sale", "offer") and paypal.is_instrument_declined(error):
            sale_detail = _sale_detail_url(order)
            dest = (sale_detail + "?pay=declined") if sale_detail else "/search?pay=declined"
            return redirect(dest)
        if error or str(captured.get("status") or "").upper() != "COMPLETED":
            return redirect(fail)
        return _finish_return(user, my_key, order, order_id, purpose, card,
                              store_usages, captured, fail)


@app.get("/paypal/cancel")
def paypal_cancel():
    """The person left PayPal without paying."""
    order_id = str(request.args.get("token") or "").strip()
    order = sellers.read_order(order_id) if order_id else None
    purpose = str((order or {}).get("purpose") or "")
    if order:
        sellers.delete_order(order_id)
    if purpose in ("sale", "offer"):
        seller_key = str((order or {}).get("seller_key") or "")
        card_id = str((order or {}).get("card_id") or "")
        if profiles.valid_key(seller_key) and card_id:
            return redirect("/trade/card/%s/%s?pay=cancel" % (seller_key, card_id))
        return redirect("/search?pay=cancel")
    if purpose in ("seat", "store_seats"):
        session.pop("pay_back", None)
        session.pop("pay_done", None)
        return redirect(_store_back(order, "cancel"))
    if purpose == "feature":
        return redirect("/list?feature=cancel")
    if purpose == "form_fill":
        token = str((order or {}).get("form_token") or "")
        record = grading_forms.read(token) if token else None
        if (record and not record.get("paid")
                and record.get("user_key") == order.get("user_key")):
            grading_forms.delete(token)
        return redirect("/forms?pay=cancel")
    if purpose == "pass" and order and order.get("back") == "trade":
        return redirect("/trade?pay=cancel")
    if purpose == "pass" and order and order.get("back") in ("cgstore", "shopify"):
        return redirect("/cgstore?pay=cancel")
    if purpose == "trial":
        return redirect("/pay?trial=cancel")
    return redirect("/grader?pay=cancel" if purpose in ("pass", "minutes") else "/trade?pay=cancel")


def _sold_to(cards: list, buyer_key: str) -> bool:
    """True when one card in the list was sold to this buyer."""
    for card in cards:
        sold = card.get("sold") if isinstance(card, dict) else None
        if isinstance(sold, dict) and str(sold.get("buyer_key") or "") == buyer_key:
            return True
    return False


def _trade_with(my_key: str, other_key: str) -> bool:
    """True when the users have a sale, an offer, a card for sale, or a chat."""
    other_cards = accounts.read_by_key(other_key)
    if accounts.active_for_sale(other_cards, accounts.sold_ledger_by_key(other_key)):
        return True
    # The buyer or the seller of a sold card can talk about that sale.
    if _sold_to(other_cards, my_key) or _sold_to(accounts.read_by_key(my_key), other_key):
        return True
    for sale in sellers.list_sales(limit=1000):
        pair = {str(sale.get("seller_key") or ""), str(sale.get("buyer_key") or "")}
        if pair == {my_key, other_key}:
            return True
    if offers.between(my_key, other_key):
        return True
    return chat.has_thread(my_key, other_key)


def _chat_partner(user, other_key: str):
    """The other person, only when both users are in a trade."""
    if not profiles.valid_key(other_key):
        return None
    my_key = profiles.key(user["id"])
    if other_key == my_key:
        return None
    partner = profiles.read_by_key(other_key)
    if not partner or not _trade_with(my_key, other_key):
        return None
    if moderation.blocked_key(other_key):
        return None
    return partner


def _chat_card_title(card: dict) -> str:
    parts = [str(card.get(key) or "").strip() for key in ("year", "set", "name")]
    title = " ".join(part for part in parts if part)
    number = str(card.get("number") or "").strip()
    if number:
        title = (title + " #" + number).strip()
    return title or "Card"


def _chat_photo_side(owner_key: str, card: dict) -> dict | None:
    """The saved side record of one card that has a photo on disk."""
    rows = []
    for side in ("front", "back"):
        row = (card.get("sides") or {}).get(side)
        if isinstance(row, dict):
            rows.append(row)
    rows.append(card)
    for row in rows:
        photo = str(row.get("photo") or "")
        if photo and _photo_ok(photo) and pictures.exists_by_key(owner_key, photo):
            return row
    return None


def _chat_card_entry(owner_key: str, card: dict, base: str) -> dict | None:
    row = _chat_photo_side(owner_key, card)
    if not row:
        return None
    card_id = str(row.get("id") or "")
    if not card_id:
        return None
    return {
        "owner": owner_key,
        "id": card_id,
        "name": _chat_card_title(row),
        "grade": row.get("grade"),
        "scale": str(row.get("scale") or "").upper(),
        "photo_url": "%s/%s/plain" % (base, card_id),
    }


def _chat_cards_at_hand(user, partner: dict) -> list[dict]:
    """Card photos each person can bring up in this chat, in two groups."""
    my_key = profiles.key(user["id"])
    partner_key = partner["key"]
    groups = []
    own = []
    for card in accounts.merged_cards(accounts.graded_cards(accounts.read(user["id"]))):
        entry = _chat_card_entry(my_key, card, "/my-photo/crop")
        if entry:
            own.append(entry)
    if own:
        groups.append({"label": "Your cards", "cards": own})
    theirs = []
    base = "/trade/photo/crop/" + quote(partner_key)
    for card in accounts.active_for_sale(accounts.read_by_key(partner_key),
                                         accounts.sold_ledger_by_key(partner_key)):
        entry = _chat_card_entry(partner_key, card, base)
        if entry:
            theirs.append(entry)
    if theirs:
        groups.append({"label": (partner.get("name") or "User") + "'s cards for sale",
                       "cards": theirs})
    return groups


def _chat_card_view(row: dict, my_key: str, other_key: str) -> dict | None:
    """The card photo in one chat message for this viewer."""
    ref = row.get("card")
    if not isinstance(ref, dict):
        return None
    owner = str(ref.get("owner") or "")
    card_id = str(ref.get("id") or "")
    if not profiles.valid_key(owner) or not card_id:
        return None
    card = accounts.get_by_key(owner, card_id)
    if not card:
        return None
    photo = str(card.get("photo") or "")
    if not photo or not _photo_ok(photo) or not pictures.exists_by_key(owner, photo):
        return None
    sold = card.get("sold") if isinstance(card.get("sold"), dict) else None
    public = bool(card.get("for_sale") and not sold) or bool(sold and sold.get("buyer_key") == my_key)
    detail = (("/trade/card/%s/%s" % (owner, card_id))
              if (owner == my_key or public) else "")
    return {
        "owner": owner,
        "id": card_id,
        "name": _chat_card_title(card),
        "grade": card.get("grade"),
        "scale": str(card.get("scale") or "").upper(),
        "side": str(card.get("side") or "front"),
        "photo_url": "/chat/photo/%s/%s/%s" % (quote(other_key), quote(owner), quote(card_id)),
        "detail_url": detail,
    }


def _chat_photo_views(row: dict, other_key: str) -> list[dict]:
    """Pictures attached to one chat message, as links for this viewer."""
    raw = row.get("photos")
    if not isinstance(raw, list):
        return []
    flags = row.get("photo_flags") if isinstance(row.get("photo_flags"), dict) else {}
    out = []
    for item in raw:
        if not chat.valid_photo_id(item):
            continue
        out.append({
            "id": item,
            "url": "/chat/attachment/%s/%s" % (quote(other_key), quote(item)),
            "flagged": bool(flags.get(item)),
        })
    return out


def _chat_message_view(row: dict, my_key: str, other_key: str) -> dict:
    return {
        "id": row.get("id") or "",
        "from": row.get("from") or "",
        "mine": row.get("from") == my_key,
        "name": row.get("name") or "User",
        "text": row.get("text") or "",
        "ts": row.get("ts") or "",
        "card": _chat_card_view(row, my_key, other_key),
        "photos": _chat_photo_views(row, other_key),
    }


def _chat_card_ref(user, partner: dict, raw) -> dict:
    """Check a card photo the sender picked and return its stored reference."""
    if not isinstance(raw, dict):
        raise ValueError("That card photo is not available.")
    my_key = profiles.key(user["id"])
    other_key = partner["key"]
    owner = str(raw.get("owner") or "").strip()
    card_id = str(raw.get("id") or "").strip()
    if owner not in (my_key, other_key) or not card_id:
        raise ValueError("That card photo is not available.")
    card = accounts.get_by_key(owner, card_id)
    photo = str((card or {}).get("photo") or "")
    if not card or not photo or not _photo_ok(photo) or not pictures.exists_by_key(owner, photo):
        raise ValueError("That card photo is not available.")
    if owner == other_key:
        shown = set()
        for row in accounts.active_for_sale(accounts.read_by_key(owner),
                                            accounts.sold_ledger_by_key(owner)):
            shown.add(str(row.get("id") or ""))
            for side in (row.get("sides") or {}).values():
                shown.add(str(side.get("id") or ""))
        if card_id not in shown:
            raise ValueError("That card photo is not available.")
    return {"owner": owner, "id": card_id}


@app.get("/chat")
def chat_page():
    """A private chat with a person you are trading with."""
    user = _page_user()
    if not user:
        return redirect("/login")
    other_key = str(request.args.get("with") or "").strip()
    if not other_key:
        return redirect("/trade")
    partner = _chat_partner(user, other_key)
    if not partner:
        abort(404)
    my_key = profiles.key(user["id"])
    chat.mark_present(my_key, other_key, my_key)
    member = _shop_member(user)
    partner_paypal = ((partner.get("paypal_email") or "")
                      if (member and not paypal.marketplace_ready()) else "")
    partner_view = {
        "key": partner["key"],
        "name": partner.get("name") or "User",
        "email": partner.get("email") if member else "",
        "contact": partner.get("contact") if member else "",
        "paypal_email": partner_paypal,
        "paypal_url": _trade_pay_url(partner_paypal),
        "locked": not member,
    }
    return render_template("chat.html", user=user, partner=partner_view,
                           my_key=my_key, seller=sellers.status(user),
                           cards_at_hand=_chat_cards_at_hand(user, partner),
                           photo_max=chat.PHOTO_MAX,
                           paypal_ready=paypal.configured(), pay_url=_pay_url(),
                           month_label=_month_label(sellers.status(user)["month"]),
                           build=BUILD)


@app.get("/chat/photo/<other_key>/<owner_key>/<card_id>")
def chat_photo(other_key, owner_key, card_id):
    """A card photo brought up in a chat, for the two people in that chat."""
    user = _signed_in()
    if not user:
        return jsonify({"error": "sign in to view chat photos", "signed_in": False}), 401
    partner = _chat_partner(user, other_key)
    if not partner:
        return jsonify({"error": "no such photo"}), 404
    my_key = profiles.key(user["id"])
    if owner_key not in (my_key, partner["key"]) or moderation.blocked_key(owner_key):
        return jsonify({"error": "no such photo"}), 404
    sent = any(isinstance(row.get("card"), dict)
               and str(row["card"].get("owner") or "") == owner_key
               and str(row["card"].get("id") or "") == card_id
               for row in chat.messages(my_key, other_key))
    if not sent:
        return jsonify({"error": "no such photo"}), 404
    card = accounts.get_by_key(owner_key, card_id)
    name = str((card or {}).get("photo") or "")
    if not card or not name or not _photo_ok(name) or not pictures.exists_by_key(owner_key, name):
        return jsonify({"error": "no such photo"}), 404
    quad = pictures.card_quad(card)
    if quad:
        try:
            path = pictures.crop(owner_key, name, quad, pictures.card_frame(card),
                                 guides=False, card_id=str(card.get("id") or card_id),
                                 side=str(card.get("side") or "front"))
            response = send_file(str(path), mimetype="image/webp", conditional=True, max_age=86400)
            response.cache_control.private = True
            return response
        except (ValueError, OSError):
            pass
    return send_from_directory(str(pictures.folder_by_key(owner_key)), name)


@app.get("/chat/attachment/<other_key>/<photo_id>")
def chat_attachment(other_key, photo_id):
    """One picture attached to a chat, for the two people in that chat."""
    user = _signed_in()
    if not user:
        return jsonify({"error": "sign in to view chat pictures", "signed_in": False}), 401
    partner = _chat_partner(user, other_key)
    if not partner or not chat.valid_photo_id(photo_id):
        return jsonify({"error": "no such picture"}), 404
    my_key = profiles.key(user["id"])
    if not chat.photo_message(my_key, partner["key"], photo_id):
        return jsonify({"error": "no such picture"}), 404
    target = chat.photo_path(my_key, partner["key"], photo_id)
    if target is None or not target.is_file():
        return jsonify({"error": "no such picture"}), 404
    response = send_file(str(target), mimetype="image/webp", conditional=True, max_age=0)
    response.cache_control.private = True
    return response


@app.get("/api/chat/<other_key>")
def api_chat_read(other_key):
    user = _signed_in()
    if not user:
        return jsonify({"error": "sign in to chat", "signed_in": False}), 401
    partner = _chat_partner(user, other_key)
    if not partner:
        return jsonify({"error": "You can only chat with people you are trading with."}), 404
    my_key = profiles.key(user["id"])
    chat.mark_present(my_key, other_key, my_key)
    rows = [_chat_message_view(row, my_key, other_key) for row in chat.messages(my_key, other_key)]
    return jsonify({"ok": True, "with": {"key": partner["key"],
                                          "name": partner.get("name") or "User"},
                    "messages": rows})


@app.post("/api/chat/<other_key>")
def api_chat_send(other_key):
    user = _signed_in()
    if not user:
        return jsonify({"error": "sign in to chat", "signed_in": False}), 401
    _remember_user(user)
    partner = _chat_partner(user, other_key)
    if not partner:
        return jsonify({"error": "You can only chat with people you are trading with."}), 404
    my_key = profiles.key(user["id"])
    if request.files:
        text = request.form.get("text") or ""
        payload = {}
    else:
        payload = request.get_json(silent=True)
        payload = payload if isinstance(payload, dict) else {}
        text = payload.get("text") or ""
    card_ref = None
    if payload.get("card") is not None:
        try:
            card_ref = _chat_card_ref(user, partner, payload.get("card"))
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
    photo_ids: list[str] = []
    if request.files:
        uploads = [item for item in request.files.getlist("photos")
                   if item and item.filename]
        if len(uploads) > chat.PHOTO_MAX:
            return jsonify({"error": "You can attach up to %d pictures in one message."
                            % chat.PHOTO_MAX}), 400
        raw_items = [(item, item.read(chat.PHOTO_MAX_BYTES + 1)) for item in uploads]
        refused = False
        for item, raw in raw_items:
            verdict = _scan_picture(raw, "chat", user=user, route="/chat",
                                    side="photo", name=str(item.filename or "")[:120])
            refused = refused or bool(verdict.get("blocked"))
        if refused:
            return jsonify({"error": "That picture cannot be sent."}), 400
        try:
            for item, raw in raw_items:
                photo_ids.append(chat.save_photo(my_key, other_key, raw))
        except ValueError as exc:
            for photo_id in photo_ids:
                chat.delete_photo(my_key, other_key, photo_id)
            return jsonify({"error": str(exc)}), 400
    name = user.get("name") or user.get("email") or "User"
    try:
        message = chat.send(my_key, other_key, my_key, name, text, card=card_ref,
                            photos=photo_ids or None)
    except ValueError as exc:
        for photo_id in photo_ids:
            chat.delete_photo(my_key, other_key, photo_id)
        return jsonify({"error": str(exc), "blocked": chat.CONTACT_ERROR in str(exc)}), 400
    chat.mark_present(my_key, other_key, my_key)
    if not chat.present(my_key, other_key, other_key):
        try:
            if message.get("text"):
                preview = message["text"][:160]
            elif message.get("photos"):
                preview = "Sent you a picture"
            else:
                preview = "Sent a photo of a card"
            push.send_user_push(
                other_key, "New chat message from " + name[:80],
                preview, "/chat?with=" + my_key, tag="cg-chat")
        except Exception:
            app.logger.warning("chat push alert failed", exc_info=True)
    return jsonify({"ok": True, "message": _chat_message_view(message, my_key, other_key)})


@app.post("/api/chat/<other_key>/photos/<photo_id>/report")
def api_chat_photo_report(other_key, photo_id):
    """Flag one picture the other person sent and report it to moderation."""
    user = _signed_in()
    if not user:
        return jsonify({"error": "sign in to chat", "signed_in": False}), 401
    _remember_user(user)
    partner = _chat_partner(user, other_key)
    if not partner:
        return jsonify({"error": "You can only chat with people you are trading with."}), 404
    my_key = profiles.key(user["id"])
    row = chat.photo_message(my_key, partner["key"], photo_id)
    if not row:
        return jsonify({"error": "That picture is not in this chat."}), 404
    if str(row.get("from") or "") != partner["key"]:
        return jsonify({"error": "You can only report a picture from the other person."}), 400
    existing = next((item for item in moderation.list_complaints()
                     if item.get("kind") == moderation.KIND_IMAGE
                     and item.get("photo_id") == photo_id
                     and item.get("reporter_key") == my_key
                     and item.get("status") in (moderation.COMPLAINT_OPEN,
                                                moderation.COMPLAINT_REVIEWING)), None)
    if existing:
        chat.flag_photo(my_key, partner["key"], photo_id, my_key)
        return jsonify({"ok": True, "flagged": True, "already": True,
                        "message": _chat_message_view(row, my_key, partner["key"])})
    my_name = _actor_name(user, my_key)
    partner_name = partner.get("name") or "User"
    try:
        complaint = moderation.file_complaint(
            my_key, my_name, partner["key"], partner_name,
            "A picture sent in chat was flagged for moderation review.",
            kind=moderation.KIND_IMAGE, photo_id=photo_id,
            message_id=str(row.get("id") or ""))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    chat.flag_photo(my_key, partner["key"], photo_id, my_key)
    _count_event("image_report", user)
    try:
        push.send_owner_push(
            "Flagged chat picture from " + partner_name,
            "%s reported a picture sent by %s." % (my_name, partner_name),
            "/moderation")
    except Exception as exc:
        app.logger.debug("picture report push skipped: %s", exc)
    return jsonify({"ok": True, "flagged": True, "complaint": complaint.get("id") or "",
                    "message": _chat_message_view(row, my_key, partner["key"])})


@app.errorhandler(413)
def too_large(_err):
    return jsonify({"error": "That upload is too large. Try a smaller file."}), 413


@app.errorhandler(500)
def server_error(err):
    app.logger.exception("unhandled error: %s", err)
    return jsonify({"error": "internal error while analysing the photo"}), 500


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=True)
