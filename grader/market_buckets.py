"""Search and grade buckets that become buy and sell page requests.

Every card search is counted in a search bucket: the query text plus the
grade band the member asked for (for example "9.5-10"). Every saved or listed
graded card is counted in a grade bucket: the card identity plus its grade
band. ``build_requests`` compares that demand with live listings and wanted
cards, then returns page links for buying (search / card pages / deals) and
for selling (My list / wanted cards).
"""

from __future__ import annotations

import json
import math
import os
import time
import unicodedata
from pathlib import Path
from urllib.parse import urlencode

from . import accounts, browse, card_prices, member_notify, wanted

MAX_SEARCH_BUCKETS = 2000
MAX_GRADE_BUCKETS = 4000
TOP_SEARCHES = 400
_LOCK_KEY = "market_buckets"
STAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
GRADE_BANDS = ("1-6.5", "7-8", "8.5-9", "9.5-10", "any")
BAND_FLOORS = {"1-6.5": 1.0, "7-8": 7.0, "8.5-9": 8.5, "9.5-10": 9.5}
STOP_TOKENS = {
    "the", "a", "an", "and", "or", "for", "of", "to", "in", "on", "card",
    "cards", "psa", "bgs", "cgc", "graded", "grade", "grading", "sale", "sell",
    "buy", "price", "deal", "deals", "cheap", "rookie",
}
WORD_PUNCT = ".,;:!?()[]{}'\"#"


def _stamp(now=None) -> str:
    if now is None:
        return time.strftime(STAMP_FORMAT, time.gmtime())
    if isinstance(now, (int, float)):
        return time.strftime(STAMP_FORMAT, time.gmtime(now))
    return str(now)


def _fold(value) -> str:
    raw = unicodedata.normalize("NFKD", str(value or ""))
    plain = "".join(ch for ch in raw if not unicodedata.combining(ch))
    return " ".join(plain.casefold().split())


def _words(text) -> list[str]:
    words = []
    for part in _fold(text).split():
        word = part.strip(WORD_PUNCT)
        if word:
            words.append(word)
    return words


def _tokens(text) -> list[str]:
    return [word for word in _words(text) if word not in STOP_TOKENS]


def _matches(tokens, words) -> bool:
    words = list(words or [])
    if not tokens or not words:
        return False
    return all(any(token in word for word in words) for token in tokens)


def _clean_text(value, limit: int = 80) -> str:
    return " ".join(str(value or "").split())[:limit]


def _is_placeholder_query(text) -> bool:
    """True for template text that is not a real card search.

    Bots sometimes request /search?q={search_term_string} from the site schema.
    Such rows must never show on the home page or become buy requests.
    """
    low = str(text or "").casefold()
    if "search_term_string" in low or "{" in low or "}" in low:
        return True
    if "%7b" in low or "%7d" in low or "%3c" in low or "%3e" in low:
        return True
    return "<" in low or ">" in low


def _grade_value(value):
    if value is None or str(value).strip() == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _grade_text(value) -> str:
    number = _grade_value(value)
    if number is None:
        return ""
    return ("{:g}".format(number))


def grade_band(value) -> str:
    """Bucket name for one grade value."""
    number = _grade_value(value)
    if number is None:
        return "any"
    if number >= 9.5:
        return "9.5-10"
    if number >= 8.5:
        return "8.5-9"
    if number >= 7.0:
        return "7-8"
    return "1-6.5"


def _path() -> Path:
    root = accounts.root() / "buckets"
    root.mkdir(parents=True, exist_ok=True)
    return root / "search_grade.json"


def _empty() -> dict:
    return {"searches": {}, "grades": {}}


def load() -> dict:
    """All search and grade buckets on disk (empty dicts when none exist)."""
    try:
        data = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return _empty()
    if not isinstance(data, dict):
        return _empty()
    searches = data.get("searches")
    grades = data.get("grades")
    return {"searches": searches if isinstance(searches, dict) else {},
            "grades": grades if isinstance(grades, dict) else {}}


def _save(data: dict) -> None:
    target = _path()
    temp = target.with_name(target.name + ".%d.tmp" % os.getpid())
    temp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(temp, target)


def _drop_oldest(buckets: dict) -> None:
    if not buckets:
        return
    oldest = min(buckets, key=lambda key: (str((buckets.get(key) or {}).get("last") or ""), key))
    buckets.pop(oldest, None)


def record_search(query, min_grade=None, max_grade=None, now=None) -> bool:
    """Add one search to its query + grade band bucket."""
    text = _clean_text(query)
    key = _fold(text)
    if len(key) < 2 or _is_placeholder_query(text):
        return False
    stamp = _stamp(now)
    band = grade_band(min_grade) if _grade_value(min_grade) is not None else "any"
    with accounts._user_lock(_LOCK_KEY):
        data = load()
        searches = data["searches"]
        bucket = searches.get(key)
        if not isinstance(bucket, dict):
            if len(searches) >= MAX_SEARCH_BUCKETS:
                _drop_oldest(searches)
            bucket = {"text": text, "count": 0, "grades": {}, "last": stamp}
            searches[key] = bucket
        bucket["text"] = text
        bucket["count"] = int(bucket.get("count") or 0) + 1
        grades = bucket.get("grades") if isinstance(bucket.get("grades"), dict) else {}
        grades[band] = int(grades.get(band) or 0) + 1
        bucket["grades"] = grades
        bucket["last"] = stamp
        _save(data)
    return True


def _card_parts(card: dict) -> dict:
    name = _clean_text(card.get("name"), 100)
    number = _clean_text(card.get("number"), 30)
    year = _clean_text(card.get("year"), 20)
    set_name = _clean_text(card.get("set"), 80)
    label = " ".join(part for part in (year, set_name, name) if part)
    if number:
        label = (label + " #" + number).strip()
    if not label:
        label = _clean_text(card.get("title") or card.get("label"), 160)
    key = _fold("|".join((year, set_name, number, name))) or _fold(label)
    return {"name": name, "number": number, "year": year, "set": set_name,
            "label": label[:160], "key": key[:240]}


def record_grade(card, now=None) -> bool:
    """Add one graded card to its card identity + grade band bucket."""
    if not isinstance(card, dict):
        return False
    parts = _card_parts(card)
    if not parts["key"] or not parts["label"]:
        return False
    stamp = _stamp(now)
    band = grade_band(card.get("grade"))
    with accounts._user_lock(_LOCK_KEY):
        data = load()
        grades = data["grades"]
        bucket = grades.get(parts["key"])
        if not isinstance(bucket, dict):
            if len(grades) >= MAX_GRADE_BUCKETS:
                _drop_oldest(grades)
            bucket = {"label": parts["label"], "name": parts["name"],
                      "number": parts["number"], "year": parts["year"],
                      "set": parts["set"], "count": 0, "bands": {}, "last": stamp}
            grades[parts["key"]] = bucket
        for field in ("label", "name", "number", "year", "set"):
            if parts[field]:
                bucket[field] = parts[field]
        bucket["count"] = int(bucket.get("count") or 0) + 1
        bands = bucket.get("bands") if isinstance(bucket.get("bands"), dict) else {}
        bands[band] = int(bands.get(band) or 0) + 1
        bucket["bands"] = bands
        bucket["last"] = stamp
        _save(data)
    return True


def stats() -> dict:
    """Small counts for the landing page and the requests page."""
    data = load()
    searches = data["searches"].values()
    grades = data["grades"].values()
    return {
        "search_buckets": len(data["searches"]),
        "grade_buckets": len(data["grades"]),
        "searches": sum(int((row or {}).get("count") or 0) for row in searches),
        "grades": sum(int((row or {}).get("count") or 0) for row in grades),
    }


def _number_key(word: str) -> str:
    """Card number or year token from a search word, or ''."""
    raw = str(word or "").strip(WORD_PUNCT)
    if raw.isdigit():
        return str(int(raw))
    parts = raw.split("-")
    if len(parts) == 2 and all(part.isdigit() for part in parts):
        return str(int(parts[0]))
    return ""


def _search_base(text) -> tuple[str, str]:
    """Base card name and one card number/year token for duplicate grouping."""
    words = _words(text)
    base = []
    numbers = []
    for word in words:
        number = _number_key(word)
        if number:
            numbers.append(number)
        else:
            base.append(word)
    return (" ".join(base) or " ".join(words), numbers[0] if numbers else "")


def top_searches(limit: int = 6) -> list[dict]:
    """Most searched cards from the search buckets, highest count first.

    Queries for the same card name with or without a card number or year are
    merged into one row, and their counts are added together.
    """
    data = load()
    rows = []
    for key, bucket in data["searches"].items():
        if not isinstance(bucket, dict):
            continue
        text = _clean_text(bucket.get("text") or key)
        count = int(bucket.get("count") or 0)
        if len(text) < 2 or count <= 0 or _is_placeholder_query(text):
            continue
        base, number = _search_base(text)
        rows.append({"key": key, "text": text, "count": count,
                     "base": base, "number": number})
    groups = {}
    for row in rows:
        groups.setdefault(row["base"], []).append(row)
    merged = []
    for base_rows in groups.values():
        numbers = {row["number"] for row in base_rows if row["number"]}
        if len(numbers) <= 1:
            pick = min(base_rows, key=lambda row: (len(row["text"]), row["text"].lower()))
            total = sum(row["count"] for row in base_rows)
            merged.append({"key": pick["key"], "text": pick["text"], "count": total,
                           "url": _search_url(pick["text"])})
        else:
            for row in base_rows:
                merged.append({"key": row["key"], "text": row["text"],
                               "count": row["count"], "url": _search_url(row["text"])})
    merged.sort(key=lambda row: (-row["count"], row["text"].lower()))
    return merged[:max(1, int(limit or 6))]


def _search_url(query, min_grade=None) -> str:
    params = {"q": _clean_text(query)[:80]}
    number = _grade_value(min_grade)
    if number is not None:
        params["min_grade"] = _grade_text(number)
    return "/search?" + urlencode(params)


def _count_words(count: int, one: str, many: str) -> str:
    return "%d %s" % (count, one if count == 1 else many)


def _top_band_floor(bands: dict):
    best = None
    best_count = 0
    for band, count in (bands or {}).items():
        if band not in BAND_FLOORS:
            continue
        count = int(count or 0)
        if count > best_count:
            best_count = count
            best = band
    return BAND_FLOORS.get(best) if best else None


def _wanted_query(group: dict) -> str:
    parts = []
    if group.get("name"):
        parts.append(str(group["name"]))
    if group.get("number"):
        parts.append("#" + str(group["number"]))
    if group.get("year"):
        parts.append(str(group["year"]))
    return _clean_text(" ".join(parts) or group.get("label") or "", 80)


def _card_words(card: dict) -> list[str]:
    label = card.get("title") or str(card.get("label") or "")
    if not label:
        label = _card_parts(card)["label"]
    return _words(label)


def _listing_item(row: dict) -> dict:
    card = row.get("card") or {}
    label = str(card.get("title") or _card_parts(card)["label"])
    return {"row": row, "card": card, "label": label, "words": _words(label)}


def _buy_request(kind: str, tag: str, label: str, title: str, reason: str,
                 url: str, score: float, card_id: str = "") -> dict:
    return {"kind": kind, "tag": tag, "label": label, "title": title,
            "reason": reason, "url": url, "score": round(float(score), 2),
            "card_id": card_id}


def _deal_request(item: dict) -> dict | None:
    card = item["card"]
    if card.get("price") is None:
        return None
    market = card_prices.for_card(card)
    if not market or not member_notify.is_deal(card, market):
        return None
    try:
        listed = float(card.get("price"))
        market_price = float(market.get("price"))
    except (TypeError, ValueError):
        return None
    if market_price <= 0:
        return None
    percent = int(round((1 - listed / market_price) * 100))
    price_text = "$%s" % "{:,.2f}".format(listed)
    market_text = market.get("price_text") or "$%s" % "{:,.2f}".format(market_price)
    url = item["row"].get("detail_url") or card.get("detail_url") or "/trade"
    return _buy_request(
        "buy", "deal", item["label"], "Deal: " + item["label"],
        "%s listed. %d%% below market price %s." % (price_text, percent, market_text),
        url, 80 + percent, str(card.get("id") or ""))


def _deal_cover(card: dict):
    return member_notify.is_deal(card, card_prices.for_card(card))


def _dedupe(rows: list, limit: int) -> list:
    seen = set()
    out = []
    for row in sorted(rows, key=lambda item: (-float(item.get("score") or 0),
                                              item.get("title") or "")):
        key = (row.get("url"), row.get("title"))
        if key in seen:
            continue
        seen.add(key)
        out.append(row)
        if len(out) >= limit:
            break
    return out


def build_requests(user=None, limit: int = 6) -> dict:
    """Buy and sell page requests from search/grade buckets and live cards."""
    limit = max(1, min(int(limit or 6), 20))
    data = load()
    search_items = []
    for key, bucket in data["searches"].items():
        if not isinstance(bucket, dict):
            continue
        text = str(bucket.get("text") or key)
        if _is_placeholder_query(text):
            continue
        tokens = _tokens(text)
        if not tokens:
            continue
        search_items.append({
            "key": key, "text": text, "tokens": tokens,
            "count": int(bucket.get("count") or 0),
            "grades": bucket.get("grades") if isinstance(bucket.get("grades"), dict) else {},
        })
    search_items.sort(key=lambda item: -item["count"])
    search_items = search_items[:TOP_SEARCHES]

    wanted_items = []
    for group in wanted.summary(""):
        label = str(group.get("label") or _card_parts(group)["label"])
        tokens = _tokens(label)
        if tokens:
            wanted_items.append({"group": group, "label": label, "tokens": tokens,
                                 "words": _words(label)})

    listings = [_listing_item(row) for row in browse.listings()]

    buy = []
    seen_search_keys = set()
    for item in wanted_items:
        group = item["group"]
        matched = [search for search in search_items
                   if _matches(search["tokens"], item["words"])]
        for search in matched:
            seen_search_keys.add(search["key"])
        search_count = sum(search["count"] for search in matched)
        wanted_count = int(group.get("count") or 0)
        supply = [listing for listing in listings
                  if _matches(item["tokens"], listing["words"])]
        supply_count = len(supply)
        demand = search_count + 3 * wanted_count
        if not (supply_count == 0 or demand > supply_count * 3):
            continue
        parts = []
        if search_count:
            parts.append(_count_words(search_count, "search", "searches"))
        if wanted_count:
            parts.append("%d member%s want%s this" % (
                wanted_count, "" if wanted_count == 1 else "s",
                "s" if wanted_count == 1 else ""))
        parts.append("no cards for sale now" if supply_count == 0
                     else _count_words(supply_count, "card for sale", "cards for sale"))
        url = _search_url(_wanted_query(group), group.get("min_grade"))
        buy.append(_buy_request(
            "buy", "wanted", item["label"], "Buy: " + item["label"],
            "; ".join(parts) + ".", url, demand - 2 * supply_count,
            str(group.get("id") or "")))

    for search in search_items:
        if search["key"] in seen_search_keys:
            continue
        supply_count = sum(1 for listing in listings
                           if _matches(search["tokens"], listing["words"]))
        count = search["count"]
        if supply_count == 0:
            if count < 2:
                continue
        elif count < supply_count * 3 + 2:
            continue
        reason = "%s; %s." % (
            _count_words(count, "search", "searches"),
            "no cards for sale now" if supply_count == 0
            else _count_words(supply_count, "card for sale", "cards for sale"))
        floor = _top_band_floor(search["grades"])
        buy.append(_buy_request(
            "buy", "search", search["text"], "Buy: " + search["text"], reason,
            _search_url(search["text"], floor), count - 2 * supply_count))

    for item in listings:
        deal = _deal_request(item)
        if deal:
            buy.append(deal)

    # Selling suggestions for the signed-in member's own graded cards.
    sell = []
    own_labels = set()
    if isinstance(user, dict) and user.get("id"):
        raw = accounts.read(user["id"])
        cards = accounts.merged_cards(accounts.graded_cards(raw))
        for card in cards:
            if card.get("sold") or card.get("for_sale"):
                continue
            parts = _card_parts(card)
            if not parts["label"]:
                continue
            words = _words(parts["label"])
            wanted_hits = 0
            for item in wanted_items:
                if not _matches(item["tokens"], words):
                    continue
                min_grade = _grade_value(item["group"].get("min_grade"))
                if min_grade is not None:
                    own_grade = _grade_value(card.get("grade"))
                    if own_grade is None or own_grade < min_grade:
                        continue
                wanted_hits += int(item["group"].get("count") or 0)
            search_hits = sum(search["count"] for search in search_items
                              if _matches(search["tokens"], words))
            if not (wanted_hits or search_hits >= 2):
                continue
            own_labels.add(_fold(parts["label"]))
            grade_bits = []
            if card.get("scale"):
                grade_bits.append(str(card.get("scale")).upper())
            if _grade_text(card.get("grade")):
                grade_bits.append(_grade_text(card.get("grade")))
            grade_text = " ".join(grade_bits)
            title = "Sell: " + parts["label"]
            if grade_text:
                title += " (%s)" % grade_text
            reasons = []
            if wanted_hits:
                reasons.append("%d member%s want%s this card" % (
                    wanted_hits, "" if wanted_hits == 1 else "s",
                    "s" if wanted_hits == 1 else ""))
            if search_hits:
                reasons.append(_count_words(search_hits, "search", "searches"))
            reasons.append("your card is not for sale")
            sell.append(_buy_request(
                "sell", "own", parts["label"], title, "; ".join(reasons) + ".",
                "/list", 3 * wanted_hits + search_hits, str(card.get("id") or "")))

    # General sell requests: cards people want, grade buckets and no supply.
    seen_labels = set(own_labels)
    supply_cache = {}
    for item in wanted_items:
        label_key = _fold(item["label"])
        if label_key in seen_labels:
            continue
        supply_count = sum(1 for listing in listings
                           if _matches(item["tokens"], listing["words"]))
        wanted_count = int(item["group"].get("count") or 0)
        if supply_count != 0 and supply_count >= wanted_count:
            continue
        search_count = sum(search["count"] for search in search_items
                           if _matches(search["tokens"], item["words"]))
        reasons = []
        if wanted_count:
            reasons.append("%d member%s want%s this card" % (
                wanted_count, "" if wanted_count == 1 else "s",
                "s" if wanted_count == 1 else ""))
        if search_count:
            reasons.append(_count_words(search_count, "search", "searches"))
        reasons.append("no cards for sale now" if supply_count == 0
                       else _count_words(supply_count, "card for sale", "cards for sale"))
        seen_labels.add(label_key)
        sell.append(_buy_request(
            "sell", "wanted", item["label"], "Sell: " + item["label"],
            "; ".join(reasons) + ".", "/list",
            search_count + 3 * wanted_count - supply_count,
            str(item["group"].get("id") or "")))

    for bucket in data["grades"].values():
        if not isinstance(bucket, dict):
            continue
        label = str(bucket.get("label") or "")
        label_key = _fold(label)
        if not label or label_key in seen_labels:
            continue
        words = _words(label)
        tokens = _tokens(label)
        if not tokens:
            continue
        if label_key not in supply_cache:
            supply_cache[label_key] = sum(
                1 for listing in listings if _matches(tokens, listing["words"]))
        supply_count = supply_cache[label_key]
        wanted_hits = sum(int(item["group"].get("count") or 0)
                          for item in wanted_items if _matches(tokens, item["words"]))
        search_hits = sum(search["count"] for search in search_items
                          if _matches(search["tokens"], words))
        if supply_count or not (wanted_hits or search_hits >= 2):
            continue
        bands = bucket.get("bands") if isinstance(bucket.get("bands"), dict) else {}
        top_band = None
        top_count = 0
        for band, count in bands.items():
            count = int(count or 0)
            if count > top_count:
                top_count, top_band = count, band
        reasons = []
        if int(bucket.get("count") or 0):
            graded_text = _count_words(int(bucket.get("count") or 0), "graded card", "graded cards")
            if top_band and top_band != "any":
                graded_text += " (grade %s most)" % top_band
            reasons.append(graded_text)
        if wanted_hits:
            reasons.append("%d member%s want%s this card" % (
                wanted_hits, "" if wanted_hits == 1 else "s",
                "s" if wanted_hits == 1 else ""))
        if search_hits:
            reasons.append(_count_words(search_hits, "search", "searches"))
        reasons.append("no cards for sale now")
        seen_labels.add(label_key)
        sell.append(_buy_request(
            "sell", "grade", label, "Sell: " + label, "; ".join(reasons) + ".",
            "/list", search_hits + 3 * wanted_hits + 1))

    return {
        "buy": _dedupe(buy, limit),
        "sell": _dedupe(sell, limit),
        "stats": {
            "search_buckets": len(data["searches"]),
            "grade_buckets": len(data["grades"]),
            "searches": sum(item["count"] for item in search_items),
            "wanted": len(wanted_items),
            "listings": len(listings),
        },
    }
