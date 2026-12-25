"""Market prices for cards for sale, from Sports Card Pro card pages.

The hourly cron job tools/card_prices.py calls update(): it takes every card
that is for sale on the site with a grade of 6 or higher, reads the Sports Card
Pro card page for it, and saves the price for the card's grade in
data/prices/latest.json. The CG Store reads that file and shows the price on
the storefront cards and on each product page.

The price is Sports Card Pro's own current market price for that grade. It is
not the seller's asking price. A card with no price is saved with a note that
says why, and the next hourly run tries again.
"""

from __future__ import annotations

import datetime as dt
import html as html_lib
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from . import accounts, browse

SOURCE_NAME = "Sports Card Pro"
SITE = "https://www.sportscardspro.com"
SEARCH_URL = SITE + "/api/search?q=%s"
GAME_URL = SITE + "/game/%s"
USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
MIN_GRADE = 6.0


class PriceError(Exception):
    """Sports Card Pro could not be read."""


def _grade(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number else None


def grade_column(grade, scale="bgs", designation="") -> str:
    """The Sports Card Pro price column for a card's grade, or empty.

    Sports Card Pro groups grades in half points: Grade 7 is 7 or 7.5, Grade 8
    is 8 or 8.5, Grade 9 is 9, Grade 9.5 is a BGS 9.5, PSA 10 is a PSA 10 and
    BGS 10 is a BGS 10. A BGS Black Label card uses the BGS 10 Black column.
    Cards below grade 6 have no column here.
    """
    value = _grade(grade)
    if value is None or value < MIN_GRADE:
        return ""
    if str(scale or "").strip().lower() == "psa":
        if value >= 10:
            return "PSA 10"
    else:
        if value >= 10:
            if str(designation or "").strip().lower() == "black label":
                return "BGS 10 Black"
            return "BGS 10"
        if value >= 9.5:
            return "Grade 9.5"
    if value >= 9:
        return "Grade 9"
    if value >= 8:
        return "Grade 8"
    if value >= 7:
        return "Grade 7"
    return "Grade 6"


def _money(text):
    """"$1,234.50" to 1234.5; a dash or blank to None."""
    clean = str(text or "").replace("$", "").replace(",", "").strip()
    if not clean or clean in ("-", "–", "—"):
        return None
    try:
        value = float(clean)
    except ValueError:
        return None
    return round(value, 2) if value >= 0 else None


def _cells(row: str) -> list[str]:
    return [html_lib.unescape(re.sub(r"<[^>]+>", "", part)).strip()
            for part in re.findall(r"<td[^>]*>(.*?)</td>", row or "", re.S)]


def parse_prices(page: str) -> dict:
    """The full price guide of one Sports Card Pro card page, by column name."""
    text = str(page or "")
    start = text.find('id="full-prices"')
    if start < 0:
        return {}
    end = text.find("</table>", start)
    block = text[start:end if end > 0 else len(text)]
    prices = {}
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", block, re.S):
        cells = _cells(row)
        if len(cells) < 2 or not cells[0]:
            continue
        value = _money(cells[1])
        if value is not None:
            prices[cells[0]] = value
    return prices


def _norm(text) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(text or "").lower()).strip()


def match_product(products: list, card: dict) -> dict | None:
    """The Sports Card Pro product that is this printed card, or None.

    A product must carry the same name and card number. The set and year then
    pick between lines of the same player, such as the Fleer base set and the
    Fleer Sticker set. A product from another year is never used.
    """
    name = _norm(card.get("name"))
    number = _norm(card.get("number"))
    if not name or not number:
        return None
    want = _norm("%s %s" % (name, number))
    years = re.findall(r"\d{4}", str(card.get("year") or ""))
    set_words = [word.rstrip("s")
                 for word in re.findall(r"[a-z0-9]+", str(card.get("set") or "").lower())
                 if len(word) >= 3]
    best, best_score = None, 0
    for product in products or []:
        if not isinstance(product, dict):
            continue
        product_name = str(product.get("productName") or "")
        if "[" in product_name or _norm(product_name) != want:
            continue
        console = str(product.get("consoleName") or "")
        if years and not any(year in console for year in years):
            continue
        hits = sum(1 for word in set_words if word in _norm(console))
        if set_words and not years and not hits:
            continue
        score = 1 + (4 if years else 0) + hits * 2
        if score > best_score:
            best, best_score = product, score
    return best


def _fetch(url: str, timeout: int = 25) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.read().decode("utf-8", "replace")
    except (urllib.error.HTTPError, urllib.error.URLError, OSError, ValueError) as exc:
        raise PriceError("Sports Card Pro could not be read: %s" % exc) from exc


def search_products(card: dict, fetch=None) -> list:
    """The Sports Card Pro search results for this card's name and number."""
    query = "%s %s" % (card.get("name") or "", card.get("number") or "")
    reader = fetch or _fetch
    text = reader(SEARCH_URL % urllib.parse.quote(query.strip()))
    try:
        data = json.loads(text)
    except (TypeError, ValueError) as exc:
        raise PriceError("Sports Card Pro search did not return JSON") from exc
    found = data.get("products") if isinstance(data, dict) else None
    return [row for row in (found or []) if isinstance(row, dict)]


def _stamp(now=None) -> str:
    moment = now or dt.datetime.now(dt.timezone.utc)
    if isinstance(moment, dt.datetime) and moment.tzinfo is None:
        moment = moment.replace(tzinfo=dt.timezone.utc)
    return moment.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def price_record(card: dict, fetch=None, now=None) -> dict:
    """Sports Card Pro price for one card's grade, with a note when absent."""
    grade = _grade(card.get("grade"))
    scale = str(card.get("scale") or "bgs")
    designation = str(card.get("designation") or "")
    column = grade_column(grade, scale, designation)
    record = {
        "name": card.get("name") or "",
        "year": card.get("year") or "",
        "set": card.get("set") or "",
        "number": card.get("number") or "",
        "grade": grade,
        "scale": scale,
        "designation": designation,
        "grade_label": column,
        "price": None,
        "source": SOURCE_NAME,
        "updated": _stamp(now),
        "note": "",
    }
    if not column:
        record["note"] = "grade is below %g" % MIN_GRADE
        return record
    if not str(card.get("name") or "").strip() or not str(card.get("number") or "").strip():
        record["note"] = "the card has no name or number"
        return record
    try:
        products = search_products(card, fetch=fetch)
    except PriceError as exc:
        record["note"] = str(exc)
        return record
    product = match_product(products, card)
    if not product:
        record["note"] = "no matching card on Sports Card Pro"
        return record
    product_id = str(product.get("id") or "")
    url = GAME_URL % urllib.parse.quote(product_id)
    try:
        page = (fetch or _fetch)(url)
    except PriceError as exc:
        record["note"] = str(exc)
        return record
    prices = parse_prices(page)
    value = prices.get(column)
    record.update({
        "product": str(product.get("productName") or ""),
        "set_name": str(product.get("consoleName") or ""),
        "product_id": product_id,
        "url": url,
    })
    if value is None:
        record["note"] = "Sports Card Pro has no %s price" % column
        return record
    record["price"] = value
    return record


def store_path() -> Path:
    return accounts.root() / "prices" / "latest.json"


def _write_store(data: dict) -> Path:
    target = store_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(target.parent, 0o755)
    except OSError:
        pass
    temp = target.with_name(target.name + ".tmp")
    temp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    try:
        os.chmod(temp, 0o644)
    except OSError:
        pass
    os.replace(temp, target)
    return target


def card_keys(card: dict) -> list[str]:
    """Lookup keys of one card: its physical card id and its printed details."""
    keys = []
    try:
        keys.append("card:" + accounts.base_id(card))
    except Exception:
        pass
    details = "|".join(_norm(card.get(field)) for field in ("name", "year", "set", "number"))
    grade = _grade(card.get("grade"))
    if details.strip("|"):
        keys.append("details:%s|%s|%s" % (
            details, "" if grade is None else ("%g" % grade),
            str(card.get("scale") or "bgs").lower()))
    return keys


def for_sale_cards(min_grade: float = MIN_GRADE) -> list:
    """Every card for sale on the site with a grade of min_grade or higher."""
    out = []
    for row in browse.listings():
        card = row.get("card") or {}
        grade = _grade(card.get("grade"))
        if grade is None or grade < min_grade:
            continue
        out.append(card)
    return out


def update(fetch=None, now=None, cards=None) -> dict:
    """Read the price of every qualifying for-sale card and save the store."""
    listed = for_sale_cards() if cards is None else list(cards)
    stamp = _stamp(now)
    saved = {}
    results = []
    for card in listed:
        record = price_record(card, fetch=fetch, now=now)
        record["key"] = card_keys(card)[0] if card_keys(card) else ""
        for key in card_keys(card):
            saved[key] = record
        results.append((card, record))
    store = {"updated": stamp, "source": SOURCE_NAME, "cards": saved}
    _write_store(store)
    return {"updated": stamp, "store": store, "results": results, "path": str(store_path())}


_cache = {"mtime": None, "data": None}


def load() -> dict:
    """The saved price store, or an empty store when none was written yet."""
    target = store_path()
    try:
        mtime = target.stat().st_mtime_ns
    except OSError:
        return {"cards": {}}
    if _cache["mtime"] == mtime and isinstance(_cache["data"], dict):
        return _cache["data"]
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"cards": {}}
    if not isinstance(data, dict):
        data = {"cards": {}}
    _cache["mtime"] = mtime
    _cache["data"] = data
    return data


def _time_text(stamp) -> str:
    try:
        moment = dt.datetime.strptime(str(stamp or ""), "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return ""
    return moment.strftime("%d %b %Y, %H:%M UTC").lstrip("0")


def for_card(card: dict, data: dict | None = None) -> dict | None:
    """The saved market price for one card, ready to show, or None."""
    if not isinstance(card, dict):
        return None
    store = data if isinstance(data, dict) else load()
    entries = store.get("cards") if isinstance(store, dict) else None
    if not isinstance(entries, dict):
        return None
    found = None
    for key in card_keys(card):
        if isinstance(entries.get(key), dict):
            found = entries[key]
            break
    if not found or found.get("price") is None:
        return None
    value = _grade(found.get("price"))
    if value is None:
        return None
    out = dict(found)
    out["price"] = value
    out["price_text"] = "$%s" % ("{:,.2f}".format(value))
    out["updated_text"] = _time_text(out.get("updated"))
    out["source"] = out.get("source") or SOURCE_NAME
    return out
