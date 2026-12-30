"""Market prices for cards, from Groq browser search only.

Only Groq browser search reads Sports Card Pro. The site makes no direct
requests to sportscardspro.com. The daily cron job tools/card_prices.py and
the save hooks call update() or refresh_card(). A card with a grade of 6 or
higher, a name and a card number is looked up: when GROQ_API_KEY is set,
Groq uses browser search to read the price from the Sports Card Pro card page
for the grade. The job saves the price in data/prices/latest.json. The CG
Store shows the price on the storefront card and on the product page, with a
link to the price source.

Wanted-card price guides also come from Groq. Direct Sports Card Pro reads and
picture copies are off.
"""

from __future__ import annotations

import base64
import datetime as dt
import html as html_lib
import io
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from . import accounts, browse, clock, notify, pictures, push, scales

SOURCE_NAME = "Sports Card Pro"
GROQ_SOURCE_NAME = "Groq"
DIRECT_READ_NOTE = "Sports Card Pro is read only by Groq"
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
GROQ_MODEL = "openai/gpt-oss-120b"
GROQ_VISION_MODEL = "qwen/qwen3.8-27b"
PICTURE_NAME_MAX = 80
PICTURE_NAME_MAX_SIDE = 1024
GROQ_TIMEOUT = 90
SPORTS_CARD_PRO_HOST = "sportscardspro.com"
PRICE_MAX = 20000000.0
SITE = "https://www.sportscardspro.com"
SEARCH_URL = SITE + "/api/search?q=%s"
GAME_URL = SITE + "/game/%s"
USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
MIN_GRADE = 6.0
# Picture fingerprint thresholds. A saved card picture and the Sports Card Pro
# picture of the same card read alike; another card's picture reads much lower.
MATCH_AHASH = 0.80
MATCH_DHASH = 0.72
MISMATCH_AHASH = 0.75
MISMATCH_DHASH = 0.65
IMAGE_MAX_BYTES = 5 * 1024 * 1024
LOOK_FRESH_DAYS = 7
SCRUB_DELAY_SECONDS = 10.0


class PriceError(Exception):
    """A price source could not be read."""


def _grade(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number else None


def _company(scale) -> str:
    """Sports Card Pro grader name for a card scale."""
    scale = str(scale or "bgs").strip().lower()
    if scale == "psa":
        return "PSA"
    if scale == "cgc":
        return "CGC"
    if scale == "sgc":
        return "SGC"
    return "BGS"


def special_columns(scale="bgs", designation="") -> list:
    """Sports Card Pro columns for a Black Label or Pristine card."""
    tier = str(designation or "").strip().lower()
    company = _company(scale)
    if tier == "black label":
        return ["%s 10 Black" % company]
    if tier == "pristine":
        return ["%s 10 Pristine" % company, "%s Pristine 10" % company]
    return []


def grade_column(grade, scale="bgs", designation="") -> str:
    """The Sports Card Pro price column for a card's grade, or empty.

    Sports Card Pro groups grades in half points: Grade 7 is 7 or 7.5, Grade 8
    is 8 or 8.5, Grade 9 is 9, Grade 9.5 is a BGS 9.5, PSA 10 is a PSA 10 and
    BGS 10 is a BGS 10. A BGS Black Label card uses the BGS 10 Black column.
    Cards below grade 6 have no column here. A Pristine card uses its Pristine
    column first when Sports Card Pro has one (see special_columns).
    """
    value = _grade(grade)
    if value is None or value < MIN_GRADE:
        return ""
    company = _company(scale)
    if value >= 10:
        if company == "BGS" and str(designation or "").strip().lower() == "black label":
            return "BGS 10 Black"
        return "%s 10" % company
    if company == "BGS" and value >= 9.5:
        return "Grade 9.5"
    if value >= 9:
        return "Grade 9"
    if value >= 8:
        return "Grade 8"
    if value >= 7:
        return "Grade 7"
    return "Grade 6"


def _groq_key() -> str:
    return (os.environ.get("GROQ_API_KEY") or os.environ.get("CARDER_GROQ_API_KEY") or "").strip()


def groq_configured() -> bool:
    """True when a Groq API key is set for card prices."""
    return bool(_groq_key())


def groq_model() -> str:
    """The Groq model name, with an optional GROQ_MODEL setting."""
    return (os.environ.get("GROQ_MODEL") or GROQ_MODEL).strip() or GROQ_MODEL


def groq_vision_model() -> str:
    """The Groq vision model name, with an optional GROQ_VISION_MODEL setting."""
    return (os.environ.get("GROQ_VISION_MODEL") or GROQ_VISION_MODEL).strip() or GROQ_VISION_MODEL


def _safe_url(value) -> str:
    text = str(value or "").strip()
    if not text or len(text) > 500:
        return ""
    try:
        parsed = urllib.parse.urlparse(text)
    except ValueError:
        return ""
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return ""
    return text


def _clip(value, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit]


def _is_scp_url(url: str) -> bool:
    """True when the address is a Sports Card Pro page."""
    try:
        host = (urllib.parse.urlparse(str(url or "")).hostname or "").lower()
    except ValueError:
        return False
    return host == SPORTS_CARD_PRO_HOST or host.endswith("." + SPORTS_CARD_PRO_HOST)


def _groq_reply(payload: dict, timeout: int = GROQ_TIMEOUT) -> str:
    """Send one chat completion request to Groq and return its answer text."""
    key = _groq_key()
    if not key:
        raise PriceError("Groq API key is not set")
    request = urllib.request.Request(
        GROQ_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": "Bearer " + key,
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise PriceError("Groq API key is not valid") from exc
        if exc.code == 429:
            raise PriceError("Groq rate limit reached") from exc
        raise PriceError("Groq could not be read (HTTP %s)" % exc.code) from exc
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise PriceError("Groq could not be read: %s" % exc) from exc
    try:
        data = json.loads(raw)
        content = data["choices"][0]["message"]["content"]
    except (TypeError, ValueError, KeyError, IndexError) as exc:
        raise PriceError("Groq did not return an answer") from exc
    if isinstance(content, list):
        content = "".join(str(part.get("text") or "") if isinstance(part, dict)
                          else str(part) for part in content)
    return str(content or "")


def groq_chat(messages: list, timeout: int = GROQ_TIMEOUT) -> str:
    """Ask Groq for one answer with browser search turned on."""
    payload = {
        "model": groq_model(),
        "messages": messages,
        "temperature": 0.2,
        "max_completion_tokens": 2048,
        "reasoning_effort": "low",
        "tool_choice": "required",
        "tools": [{"type": "browser_search"}],
        "stream": False,
    }
    return _groq_reply(payload, timeout)


def groq_vision(messages: list, timeout: int = GROQ_TIMEOUT) -> str:
    """Ask a Groq vision model about a picture and return its JSON answer."""
    payload = {
        "model": groq_vision_model(),
        "messages": messages,
        "temperature": 0.1,
        "max_completion_tokens": 1024,
        "response_format": {"type": "json_object"},
        "stream": False,
    }
    return _groq_reply(payload, timeout)


def groq_json(text, key: str = "price"):
    """The JSON object with the wanted key in a model answer, or the last one."""
    raw = str(text or "").strip()
    if not raw:
        return None
    blocks = []
    fenced = re.search(r"```(?:json)?\s*(.*?)```", raw, re.S | re.I)
    if fenced:
        blocks.append(fenced.group(1).strip())
    blocks.append(raw)
    decoder = json.JSONDecoder()
    found = []
    for block in blocks:
        for match in re.finditer(r"\{", block):
            try:
                value, _end = decoder.raw_decode(block[match.start():])
            except ValueError:
                continue
            if isinstance(value, dict):
                found.append(value)
    preferred = [value for value in found if key and key in value]
    if preferred:
        return preferred[-1]
    return found[-1] if found else None


PICTURE_PROMPT = (
    "You look at a trading card picture and read its card details. Use the card "
    "front. Return one JSON object only, with no markdown, with keys: name (the "
    "player or character name as printed on the card, without a card number), "
    "kind (player or character), year (the year or season printed on the card, "
    "such as 1986-87 or 2025), maker (the card maker or brand, such as Topps, "
    "Fleer, Panini, Upper Deck, Pokemon or Wizards of the Coast), set (the card set "
    "or series printed on the card, such as Base Set or 1986-87 Fleer), sport (baseball, "
    "basketball, football, hockey, soccer, golf, racing, wrestling, boxing or "
    "games), number (the card number printed on the card, without the #), "
    "designation (the slab label mark: Black Label or Pristine), "
    "confidence (high, medium or low), note (a short reason). Read the slab label "
    "mark carefully: use Black Label only for a BGS 10 Black Label slab, and "
    "Pristine only for a BGS 10 Pristine slab. For a raw card or another slab, "
    "set designation to an empty string. If any other value is not visible, set "
    "it to an empty string."
)


def picture_data_url(raw: bytes, max_side: int = PICTURE_NAME_MAX_SIDE) -> str:
    """A JPEG data URL of one card photo, small enough for Groq vision."""
    from PIL import Image

    try:
        with Image.open(io.BytesIO(bytes(raw or b""))) as opened:
            image = opened.convert("RGB")
    except Exception:
        return ""
    image.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
    buffer = io.BytesIO()
    try:
        image.save(buffer, format="JPEG", quality=85)
    except Exception:
        return ""
    return "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")


def _picture_messages(data_url: str) -> list:
    return [{"role": "user", "content": [
        {"type": "text", "text": PICTURE_PROMPT},
        {"type": "image_url", "image_url": {"url": data_url}},
    ]}]


def _picture_number(value) -> str:
    """A card number from a model answer, without a leading #."""
    return _clip(value, 30).lstrip("#").strip()


def picture_check(raw: bytes, completion=None, now=None) -> dict:
    """Ask Groq vision for the player or character and card details in one picture."""
    out = {"ok": False, "name": "", "kind": "", "year": "", "maker": "",
           "set": "", "sport": "", "number": "", "designation": "", "confidence": "",
           "note": "", "model": groq_vision_model(), "checked_at": _stamp(now)}
    if completion is None and not groq_configured():
        out["note"] = "Groq API key is not set"
        return out
    data_url = picture_data_url(raw)
    if not data_url:
        out["note"] = "the card picture could not be read"
        return out
    reader = completion or groq_vision
    try:
        content = reader(_picture_messages(data_url))
    except PriceError as exc:
        out["note"] = str(exc)
        return out
    except Exception as exc:  # noqa: BLE001 - a picture check never stops the card check
        out["note"] = "Groq could not be read: %s" % exc
        return out
    data = groq_json(content, key="name")
    if not isinstance(data, dict):
        out["note"] = "Groq did not return a card answer"
        return out
    name = _clip(data.get("name"), PICTURE_NAME_MAX)
    if name.lower() in ("unknown", "none", "n/a", "null", "no name"):
        name = ""
    kind = _clip(data.get("kind"), 20).lower()
    if kind not in ("player", "character"):
        kind = ""
    out["name"] = name
    out["kind"] = kind if name else ""
    out["year"] = _clip(data.get("year"), 20)
    out["maker"] = _clip(data.get("maker"), PICTURE_NAME_MAX)
    out["set"] = _clip(data.get("set"), PICTURE_NAME_MAX)
    out["sport"] = _clip(data.get("sport"), 30).lower()
    out["number"] = _picture_number(data.get("number"))
    mark = _clip(data.get("designation"), 40).lower()
    if "black label" in mark or mark == "black":
        out["designation"] = scales.BGS_BLACK_LABEL
    elif "pristine" in mark or "gold label" in mark or mark == "gold":
        out["designation"] = scales.BGS_PRISTINE
    out["confidence"] = _clip(data.get("confidence"), 20).lower()
    out["note"] = _clip(data.get("note"), 240)
    out["ok"] = any(out[key] for key in ("name", "year", "maker", "set", "sport",
                                         "number", "designation"))
    if not out["ok"] and not out["note"]:
        out["note"] = "Groq found no card details in the picture"
    return out


def name_matches(saved, found) -> bool:
    """True when a saved card name and a picture name are the same name."""
    first = " ".join(re.findall(r"[a-z0-9]+", str(saved or "").lower()))
    second = " ".join(re.findall(r"[a-z0-9]+", str(found or "").lower()))
    if not first or not second:
        return False
    if first == second:
        return True
    return (" %s " % first) in (" %s " % second) or (" %s " % second) in (" %s " % first)


def _year_numbers(text) -> list:
    """The 4-digit years in a card year such as 1986-87, 2025-26 or 1999."""
    found = []
    for match in re.finditer(r"(\d{4})(?:\s*[-/]\s*(\d{2}|\d{4}))?", str(text or "")):
        start = int(match.group(1))
        found.append(str(start))
        end = match.group(2)
        if end:
            if len(end) == 2:
                found.append(str(start // 100 * 100 + int(end)))
            else:
                found.append(str(int(end)))
    return found


def year_matches(saved, found) -> bool:
    """True when a saved card year and a picture year share a year."""
    first = _year_numbers(saved)
    second = _year_numbers(found)
    if first and second:
        return any(year in second for year in first)
    return name_matches(saved, found)


def number_matches(saved, found) -> bool:
    """True when a saved card number and a picture number are the same number."""
    def clean(value):
        text = str(value or "").split("/")[0]
        text = re.sub(r"[^A-Za-z0-9]", "", text).upper()
        return re.sub(r"^0+(?=\d)", "", text)

    first, second = clean(saved), clean(found)
    return bool(first) and first == second


def _groq_messages(card: dict, candidates: list) -> list:
    """Chat messages that ask Groq for the exact card and grade price."""
    grade = _grade(card.get("grade"))
    grade_text = ("%s %g" % (_company(card.get("scale")), grade)) if grade is not None else ""
    designation = _clip(card.get("designation"), 40)
    if designation:
        grade_text += " " + designation
    card_text = "%s %s %s %s #%s" % (
        _clip(card.get("year"), 20), _clip(card.get("set"), 80),
        _clip(card.get("maker"), 80), _clip(card.get("name"), 100),
        _clip(card.get("number"), 30))
    user = "\n".join([
        "You find current trading card market prices on Sports Card Pro. Use "
        "browser_search to open Sports Card Pro (sportscardspro.com) and read "
        "the exact card price page. Return one JSON object only, with no markdown.",
        "Find the Sports Card Pro page for this exact card, then read its Full Price "
        "Guide and use the price for the exact grade.",
        "Card: %s" % " ".join(card_text.split()),
        "Grade: %s" % grade_text,
        "Price column: %s" % (" or ".join(candidates) or grade_text),
        "Use only a price from Sports Card Pro for this exact card and grade. Do not "
        "use a raw price, another grade, or a price from another website.",
        "source_name must be Sports Card Pro. source_url must be the "
        "sportscardspro.com game page you used.",
        "If the Sports Card Pro page has no price for this exact grade, set price to null.",
        "Return JSON with keys: price (number or null), source_name, source_url, "
        "card_name, year, set, number, grade, confidence (high, medium or low), note.",
    ])
    return [{"role": "user", "content": user}]


def groq_price(card: dict, candidates=None, completion=None, now=None) -> dict:
    """Ask Groq for one card grade price and keep the source details."""
    labels = [str(label) for label in (candidates or []) if str(label).strip()]
    out = {"price": None, "source_name": "", "source_url": "", "note": "",
           "model": groq_model(), "checked_at": _stamp(now)}
    if completion is None and not groq_configured():
        out["note"] = "Groq API key is not set"
        return out
    reader = completion or groq_chat
    try:
        content = reader(_groq_messages(card, labels))
    except PriceError as exc:
        out["note"] = str(exc)
        return out
    except Exception as exc:  # noqa: BLE001 - a price check never stops the card check
        out["note"] = "Groq could not be read: %s" % exc
        return out
    data = groq_json(content)
    if not isinstance(data, dict):
        out["note"] = "Groq did not return a price answer"
        return out
    price = _money(data.get("price"))
    if price is not None and (price <= 0 or price > PRICE_MAX):
        price = None
    source_url = _safe_url(data.get("source_url") or data.get("url"))
    site_name = _clip(data.get("source_name") or data.get("source"), 80)
    out["note"] = _clip(data.get("note"), 240)
    if price is not None and not _is_scp_url(source_url):
        price = None
        if not out["note"]:
            out["note"] = "Groq did not return a Sports Card Pro price page"
    out["price"] = round(price, 2) if price is not None else None
    out["source_url"] = source_url if _is_scp_url(source_url) else ""
    out["source_name"] = (SOURCE_NAME if out["price"] is not None else site_name)
    confidence = _clip(data.get("confidence"), 20)
    if confidence:
        out["confidence"] = confidence
    if out["price"] is None and not out["note"]:
        out["note"] = "Groq found no Sports Card Pro price for this grade"
    return out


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
    """Direct Sports Card Pro reads are off. Only Groq may read that site."""
    if _is_scp_url(url):
        raise PriceError(DIRECT_READ_NOTE)
    raise PriceError("only Sports Card Pro pages are read here")


def _fetch_image(url: str, timeout: int = 25) -> bytes:
    """Bytes of a non-Sports-Card-Pro picture, or a PriceError.

    Sports Card Pro pictures are never fetched directly. Only Groq may read
    Sports Card Pro.
    """
    if _is_scp_url(url):
        raise PriceError(DIRECT_READ_NOTE)
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read(IMAGE_MAX_BYTES + 1)
    except (urllib.error.HTTPError, urllib.error.URLError, OSError, ValueError) as exc:
        raise PriceError("card picture could not be read: %s" % exc) from exc
    if len(raw) > IMAGE_MAX_BYTES:
        raise PriceError("card picture is too large")
    return raw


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


def wanted_reference(card: dict, fetch=None) -> dict:
    """Sports Card Pro product picture and page for one wanted card.

    Returns card details and an empty ``note`` on success, or a note that says
    why no Sports Card Pro card was found.
    """
    ref = {"product_id": "", "product": "", "set": "", "image": "", "url": "", "note": ""}
    name = str(card.get("name") or "").strip()
    number = str(card.get("number") or "").strip()
    if not name or not number:
        ref["note"] = "This card has no name or number to search Sports Card Pro."
        return ref
    try:
        products = search_products(card, fetch=fetch)
    except PriceError as exc:
        ref["note"] = "Sports Card Pro could not be searched: %s" % exc
        return ref
    product = match_product(products, card)
    if not product:
        ref["note"] = "No matching card was found on Sports Card Pro."
        return ref
    product_id = str(product.get("id") or "")
    ref.update({
        "product_id": product_id,
        "product": str(product.get("productName") or ""),
        "set": str(product.get("consoleName") or ""),
        "image": str(product.get("imageUri") or ""),
        "url": GAME_URL % urllib.parse.quote(product_id) if product_id else "",
    })
    return ref


_IMAGE_HOSTS = ("googleapis.com", "pricecharting.com")


def wanted_image(url: str, image_fetch=None) -> bytes:
    """Bytes of an allowed card picture, or b'' when it cannot be read.

    Sports Card Pro picture links are refused, because the site does not read
    Sports Card Pro directly.
    """
    text = str(url or "")
    try:
        host = urllib.parse.urlparse(text).hostname or ""
    except ValueError:
        return b""
    if not text.startswith("https://") or not any(
            host == name or host.endswith("." + name) for name in _IMAGE_HOSTS):
        return b""
    try:
        return (image_fetch or _fetch_image)(text)
    except PriceError:
        return b""


def groq_wanted_price_guide(card: dict, completion=None, now=None) -> dict:
    """Ask Groq for one wanted card's Sports Card Pro raw and graded prices."""
    result = {"product_id": "", "product": "", "set": "", "image": "",
              "url": "", "prices": {}, "raw": None,
              "updated": _stamp(now), "note": ""}
    name = _clip(card.get("name"), 100)
    number = _clip(card.get("number"), 30)
    if not name or not number:
        result["note"] = "This card has no name or number to search Sports Card Pro."
        return result
    if completion is None and not groq_configured():
        result["note"] = "GROQ_API_KEY is not set; Sports Card Pro is read only by Groq"
        return result
    card_text = "%s %s %s %s #%s" % (
        _clip(card.get("year"), 20), _clip(card.get("set"), 80),
        _clip(card.get("maker"), 80), name, number)
    prompt = "\n".join([
        "You find current trading card market prices on Sports Card Pro. Use "
        "browser_search to open Sports Card Pro (sportscardspro.com) and read "
        "the exact card page. Return one JSON object only, with no markdown.",
        "Find the Sports Card Pro page for this exact card and read its Full Price "
        "Guide. Copy every price column name and value.",
        "Card: %s" % " ".join(card_text.split()),
        "Use only prices from Sports Card Pro for this exact card.",
        "url must be the sportscardspro.com game page you used.",
        "Return JSON with keys: product (name on the page), set, url, prices "
        "(object of column name to number), raw (Ungraded price or null), note.",
    ])
    reader = completion or groq_chat
    try:
        content = reader([{"role": "user", "content": prompt}])
    except PriceError as exc:
        result["note"] = str(exc)
        return result
    except Exception as exc:  # noqa: BLE001 - a price check never stops the card check
        result["note"] = "Groq could not be read: %s" % exc
        return result
    data = groq_json(content, key="prices")
    if not isinstance(data, dict):
        result["note"] = "Groq did not return a price guide"
        return result
    url = _safe_url(data.get("url") or data.get("source_url"))
    if url and not _is_scp_url(url):
        url = ""
    result["url"] = url
    result["product"] = _clip(data.get("product") or data.get("card_name"), 160)
    result["set"] = _clip(data.get("set"), 160)
    found = re.search(r"/game/([^/?#]+)", url)
    if found:
        result["product_id"] = urllib.parse.unquote(found.group(1))[:40]
    image = _safe_url(data.get("image") or data.get("image_url"))
    if image and not _is_scp_url(image):
        result["image"] = image
    raw_prices = data.get("prices")
    prices = {}
    if isinstance(raw_prices, dict):
        for label, value in raw_prices.items():
            key = _clip(label, 60)
            number_value = _money(value) if isinstance(value, str) else _grade(value)
            if key and number_value is not None and number_value >= 0:
                prices[key] = round(number_value, 2)
    result["prices"] = prices
    raw = data.get("raw")
    raw_value = _money(raw) if isinstance(raw, str) else _grade(raw)
    result["raw"] = raw_value if raw_value is not None else prices.get("Ungraded")
    result["note"] = _clip(data.get("note"), 240)
    if not url and not result["note"]:
        result["note"] = "Groq did not return a Sports Card Pro price page"
    elif not prices and not result["note"]:
        result["note"] = "Groq found no Sports Card Pro prices for this card"
    return result


def wanted_price_guide(card: dict, fetch=None, ref=None, now=None,
                       groq=None) -> dict:
    """Sports Card Pro raw and graded price table for one wanted card.

    With no injected ``fetch``, Groq browser search reads the Sports Card Pro
    page. The site makes no direct Sports Card Pro request. ``fetch`` is kept
    for offline parsing tests.
    """
    if fetch is None:
        return groq_wanted_price_guide(card, completion=groq, now=now)
    result = {"product_id": "", "product": "", "set": "", "image": "",
              "url": "", "prices": {}, "raw": None,
              "updated": _stamp(now), "note": ""}
    base = ref if isinstance(ref, dict) else wanted_reference(card, fetch=fetch)
    for field in ("product_id", "product", "set", "image", "url"):
        result[field] = str(base.get(field) or "")
    if not result["product_id"] or not result["url"]:
        result["note"] = str(base.get("note")
                              or "No matching card was found on Sports Card Pro.")
        return result
    try:
        page = (fetch or _fetch)(result["url"])
    except PriceError as exc:
        result["note"] = str(exc)
        return result
    prices = {}
    for label, value in parse_prices(page).items():
        number = _grade(value)
        if number is not None and number >= 0:
            prices[str(label)[:60]] = round(number, 2)
    result["prices"] = prices
    raw = prices.get("Ungraded")
    result["raw"] = raw if raw is not None else None
    if not prices:
        result["note"] = "Sports Card Pro has no prices on this card page."
    elif raw is None:
        result["note"] = "Sports Card Pro has no raw price on this card page."
    return result


def _stamp(now=None) -> str:
    moment = now or dt.datetime.now(dt.timezone.utc)
    if isinstance(moment, dt.datetime) and moment.tzinfo is None:
        moment = moment.replace(tzinfo=dt.timezone.utc)
    return moment.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_product_info(page: str) -> dict:
    """The card details printed on a Sports Card Pro card page."""
    text = str(page or "")
    found = {"name": "", "set": "", "heading": ""}

    def meta(prop):
        for tag in re.findall(r"<meta\b[^>]*>", text):
            if ('itemprop="%s"' % prop) not in tag and ("itemprop='%s'" % prop) not in tag:
                continue
            match = re.search(r'content="([^"]*)"', tag) or re.search(r"content='([^']*)'", tag)
            if match:
                return html_lib.unescape(match.group(1)).strip()
        return ""

    heading = ""
    match = re.search(r"Full Price Guide:\s*(.*?)</h2>", text, re.S)
    if match:
        heading = html_lib.unescape(re.sub(r"<[^>]+>", "", match.group(1))).strip()
    found["heading"] = heading
    found["name"] = meta("name") or heading
    found["set"] = meta("operatingSystem")
    return found


def page_card_details(page: str) -> dict:
    """Year, maker and card number scraped from a Sports Card Pro card page."""
    text = str(page or "")
    info = parse_product_info(text)
    attrs = {}
    start = text.find('id="attribute"')
    if start >= 0:
        end = text.find("</table>", start)
        block = text[start:end if end > 0 else len(text)]
        for row in re.findall(r"<tr[^>]*>(.*?)</tr>", block, re.S):
            cells = _cells(row)
            if len(cells) >= 2 and cells[0]:
                attrs[cells[0].strip().rstrip(":").lower()] = cells[1].strip()
    name = info["name"]
    player = name
    number = attrs.get("card number", "").lstrip("#").strip()
    match = re.search(r"#\s*([A-Za-z0-9._-]+)\s*$", name)
    if match:
        if not number:
            number = match.group(1)
        player = name[:match.start()].strip()
    base_set = attrs.get("base set", "")
    maker = attrs.get("publisher", "") or attrs.get("manufacturer", "")
    heading = info["heading"]
    paren = re.search(r"\(([^()]*)\)", heading)
    display_set = paren.group(1).strip() if paren else info["set"]
    year = ""
    for source in (base_set, display_set, info["set"], heading):
        found = re.search(r"\b(?:19|20)\d{2}(?:-\d{2,4})?\b", source or "")
        if found:
            year = found.group(0)
            break
    if not maker and base_set:
        maker = re.sub(r"\b(?:19|20)\d{2}(?:-\d{2,4})?\b", "", base_set).strip()
    set_name = display_set or base_set or info["set"]
    if year:
        set_name = re.sub(r"^\s*" + re.escape(year) + r"\s*", "", set_name).strip()
    return {"name": player, "year": year, "maker": maker, "number": number,
            "set": set_name, "product": info["name"], "heading": heading,
            "base_set": base_set}


def _empty_lookup() -> dict:
    return {"product_id": "", "product": "", "set": "", "image": "",
            "url": "", "name": "", "year": "", "maker": "",
            "number": "", "note": "", "candidates": []}


def _read_candidate(reader, product: dict, name: str) -> dict | None:
    """One Sports Card Pro search result, with its scraped card page details."""
    product_id = str(product.get("id") or "")
    if not product_id:
        return None
    url = GAME_URL % urllib.parse.quote(product_id)
    page = reader(url)
    details = page_card_details(page)
    product_name = str(product.get("productName") or "")
    console = str(product.get("consoleName") or "")
    fallback_num = re.search(r"#\s*([A-Za-z0-9._-]+)\s*$", product_name)
    number = details["number"] or (fallback_num.group(1) if fallback_num else "")
    player = details["name"] or re.sub(
        r"#\s*[A-Za-z0-9._-]+\s*$", "", product_name).strip() or name
    year = details["year"]
    if not year:
        found = re.search(r"\b(?:19|20)\d{2}(?:-\d{2,4})?\b", console)
        year = found.group(0) if found else ""
    return {
        "product_id": product_id,
        "product": product_name,
        "set": details["set"] or console,
        "image": str(product.get("imageUri") or ""),
        "url": url,
        "name": player,
        "year": year,
        "maker": details["maker"],
        "number": number,
        "note": "" if number else "Sports Card Pro page has no card number to check.",
    }


def lookup_cards_by_name(card: dict, limit: int = 5, fetch=None) -> dict:
    """Find the top Sports Card Pro answers by name and scrape each card page.

    Returns a list of up to ``limit`` candidates. Each candidate has year,
    maker, card number, name, set, picture and a link to its Sports Card Pro
    page. A missing match or read error returns a note instead of raising.
    """
    out = {"candidates": [], "note": ""}
    raw_name = card.get("name") if isinstance(card, dict) else ""
    name = " ".join(str(raw_name or "").split())[:100]
    if len(_norm(name)) < 2:
        out["note"] = "Enter a card name to search Sports Card Pro."
        return out
    reader = fetch or _fetch
    try:
        text = reader(SEARCH_URL % urllib.parse.quote(name))
        data = json.loads(text)
    except (PriceError, TypeError, ValueError) as exc:
        out["note"] = "Sports Card Pro could not be read: %s" % exc
        return out
    products = data.get("products") if isinstance(data, dict) else []
    name_words = _norm(name).split()
    years = re.findall(r"\d{4}", str(card.get("year") or ""))
    set_words = [word.rstrip("s") for word in
                 re.findall(r"[a-z0-9]+", str(card.get("set") or "").lower())
                 if len(word) >= 3]
    choices = []
    for index, product in enumerate(products or []):
        if not isinstance(product, dict):
            continue
        product_name = str(product.get("productName") or "")
        if "[" in product_name:
            continue
        console = str(product.get("consoleName") or "")
        player_name = re.sub(r"#\s*[A-Za-z0-9._-]+\s*$", "", product_name).strip()
        words = _norm(player_name).split()
        if not words or not all(word in words for word in name_words):
            continue
        if years and not any(year in console for year in years):
            continue
        hits = sum(1 for word in set_words if word in _norm(console))
        if set_words and not years and not hits:
            continue
        score = (4 if years else 0) + hits * 2
        choices.append((score, index, product))
    if not choices:
        out["note"] = "No matching card was found on Sports Card Pro."
        return out
    choices.sort(key=lambda item: (-item[0], item[1]))
    first_error = ""
    for _score, _index, product in choices[:max(1, int(limit))]:
        try:
            candidate = _read_candidate(reader, product, name)
        except PriceError as exc:
            first_error = first_error or str(exc)
            continue
        except TypeError as exc:
            first_error = first_error or str(exc)
            continue
        if candidate is not None:
            out["candidates"].append(candidate)
    if not out["candidates"]:
        out["note"] = first_error or "No matching card was found on Sports Card Pro."
    return out


def lookup_card_by_name(card: dict, fetch=None, now=None) -> dict:
    """Find the top answers on Sports Card Pro by name and scrape their pages.

    The first candidate fills the top-level fields for callers that need one
    card; the full top list is in ``candidates`` for the verify page.
    """
    result = _empty_lookup()
    found = lookup_cards_by_name(card, limit=5, fetch=fetch)
    result["note"] = found.get("note") or ""
    candidates = found.get("candidates") or []
    result["candidates"] = candidates
    if candidates:
        result.update({key: candidates[0].get(key, "")
                       for key in ("product_id", "product", "set", "image", "url",
                                   "name", "year", "maker", "number", "note")})
    return result


def info_check(card: dict, page: str) -> dict:
    """Double-check the Sports Card Pro page against the saved card details."""
    found = parse_product_info(page)
    out = {"checked": False, "ok": True, "mismatches": [],
           "page_name": found["name"], "page_set": found["set"]}
    if not found["name"] and not found["set"]:
        out["note"] = "Sports Card Pro page has no card details to check"
        return out
    mismatches = []
    if found["name"]:
        want = _norm("%s %s" % (card.get("name") or "", card.get("number") or ""))
        got = _norm(found["name"])
        if got != want and not got.startswith(want + " "):
            mismatches.append("name/number: Sports Card Pro says %s" % found["name"])
    page_set = found["set"] or found["heading"]
    years = re.findall(r"\d{4}", str(card.get("year") or ""))
    if years and page_set and not any(year in page_set for year in years):
        mismatches.append("year: Sports Card Pro says %s" % page_set)
    set_words = [word.rstrip("s")
                 for word in re.findall(r"[a-z0-9]+", str(card.get("set") or "").lower())
                 if len(word) >= 3]
    if set_words and page_set and not any(word in _norm(page_set) for word in set_words):
        mismatches.append("set: Sports Card Pro says %s" % page_set)
    out["checked"] = True
    out["ok"] = not mismatches
    out["mismatches"] = mismatches
    return out


def _fingerprint(image):
    """Small grey fingerprints: which half is brighter, and where edges fall."""
    from PIL import Image

    gray = image.convert("L")
    area = gray.resize((16, 16), Image.Resampling.LANCZOS)
    grid = _array(area)
    ahash = grid > (grid.mean() if grid.size else 0)
    edges = _array(gray.resize((17, 16), Image.Resampling.LANCZOS))
    dhash = edges[:, 1:] > edges[:, :-1]
    return ahash, dhash


def _array(image):
    import numpy as np

    return np.asarray(image, dtype=float)


def _similarity(first, second) -> tuple:
    a1, d1 = _fingerprint(first)
    a2, d2 = _fingerprint(second)
    return (round(float((a1 == a2).mean()), 3), round(float((d1 == d2).mean()), 3))


def _front_side(card: dict):
    """(name, side) of the front saved side of a card, or None."""
    sides = card.get("sides") if isinstance(card.get("sides"), dict) else {}
    entries = []
    if sides:
        entries = [(str(name), side) for name, side in sides.items()
                   if isinstance(side, dict)]
    else:
        entries = [(str(card.get("side") or "front"), card)]
    for name, side in entries:
        if name != "back":
            return name, side
    return None


def _front_photo_name(card: dict) -> str:
    """The saved photo name of the front side, or empty."""
    found = _front_side(card)
    if not found:
        return ""
    return str(found[1].get("photo") or "")


def _card_front_image(card: dict, owner_key: str):
    """The plain cropped front picture of a saved card, ready to compare."""
    from PIL import Image

    owner_key = str(owner_key or "")
    if not owner_key:
        return None
    found = _front_side(card)
    if not found:
        return None
    _name, side = found
    photo = str(side.get("photo") or "")
    quad = pictures.card_quad(side)
    if not photo or not quad:
        return None
    try:
        path = pictures.crop(owner_key, photo, quad, pictures.card_frame(side),
                             guides=False,
                             card_id=str(side.get("id") or card.get("id") or ""),
                             side=_name)
        with Image.open(path) as opened:
            rgba = opened.convert("RGBA")
    except (OSError, ValueError):
        return None
    background = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
    background.alpha_composite(rgba)
    return background.convert("RGB")


def look_check(card: dict, owner_key: str, image_url: str, image_fetch=None,
               now=None) -> dict:
    """Compare the saved front card picture with the Sports Card Pro picture.

    The check is made only when both pictures are there. A clear difference is
    a mismatch. A picture check that cannot be made or is not clear is noted
    and is not a mismatch.
    """
    from PIL import Image

    out = {"checked": False, "ok": True, "mismatches": [], "note": "",
           "score": None, "photo": _front_photo_name(card), "checked_at": ""}
    if not str(image_url or "").strip():
        out["note"] = "Sports Card Pro has no card picture"
        return out
    picture = _card_front_image(card, owner_key)
    if picture is None:
        out["note"] = "no saved front card picture to compare"
        return out
    try:
        raw = (image_fetch or _fetch_image)(str(image_url))
        with Image.open(io.BytesIO(raw)) as opened:
            product = opened.convert("RGB")
    except Exception:
        out["note"] = "the Sports Card Pro picture could not be read"
        return out
    ahash, dhash = _similarity(picture, product)
    out["score"] = {"ahash": ahash, "dhash": dhash}
    if ahash >= MATCH_AHASH or dhash >= MATCH_DHASH:
        out["checked"] = True
        out["checked_at"] = _stamp(now)
        out["note"] = "the card picture looks like the Sports Card Pro picture"
        return out
    if ahash < MISMATCH_AHASH and dhash < MISMATCH_DHASH:
        out["checked"] = True
        out["checked_at"] = _stamp(now)
        out["ok"] = False
        out["mismatches"] = ["look: the card picture does not look like the Sports Card Pro picture"]
        return out
    out["note"] = "the card picture is not a clear match or mismatch"
    return out


def _moment(now=None):
    """A UTC datetime for a stamp or the current time."""
    moment = now or dt.datetime.now(dt.timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=dt.timezone.utc)
    return moment.astimezone(dt.timezone.utc)


def _look_fresh(previous: dict | None, card: dict, now=None) -> bool:
    """True when the front picture was checked and looked right this week."""
    if not isinstance(previous, dict):
        return False
    look = previous.get("look")
    if not isinstance(look, dict) or not look.get("checked") or not look.get("ok"):
        return False
    photo = _front_photo_name(card)
    if not photo or str(look.get("photo") or "") != photo:
        return False
    try:
        when = dt.datetime.strptime(str(look.get("checked_at") or ""), "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return False
    then = when.replace(tzinfo=dt.timezone.utc)
    return _moment(now) - then < dt.timedelta(days=LOOK_FRESH_DAYS)


def price_record(card: dict, fetch=None, now=None, owner_key: str = "",
                 image_fetch=None, previous: dict | None = None,
                 reuse_look: bool = False, groq=None) -> dict:
    """Market price for one card's grade, with the checks and a note.

    Groq finds the price when GROQ_API_KEY is set. Sports Card Pro is the
    fallback price source and always supplies the card details and picture for
    the checks. With ``reuse_look`` the picture check is skipped when the saved
    record shows the same front picture was checked and looked right within
    the last week. The details check always runs.
    """
    grade = _grade(card.get("grade"))
    scale = str(card.get("scale") or "bgs")
    designation = str(card.get("designation") or "")
    base = grade_column(grade, scale)
    special = special_columns(scale, designation) if base else []
    candidates = [label for label in special if label != base] + ([base] if base else [])
    record = {
        "name": card.get("name") or "",
        "year": card.get("year") or "",
        "set": card.get("set") or "",
        "number": card.get("number") or "",
        "grade": grade,
        "scale": scale,
        "designation": designation,
        "grade_label": candidates[0] if candidates else "",
        "price": None,
        "source": SOURCE_NAME,
        "price_source": SOURCE_NAME,
        "price_site": "",
        "updated": _stamp(now),
        "note": "",
        "image": "",
        "url": "",
        "scp_url": "",
        "scp_error": "",
        "groq": None,
        "info": {"checked": False, "ok": True, "mismatches": [], "note": ""},
        "look": {"checked": False, "ok": True, "mismatches": [], "note": ""},
        "flags": [],
    }
    if not candidates:
        record["note"] = "grade is below %g" % MIN_GRADE
        return record
    if not str(card.get("name") or "").strip() or not str(card.get("number") or "").strip():
        record["note"] = "the card has no name or number"
        return record

    # Direct Sports Card Pro reads are off. Only an injected test fetch or
    # Groq browser search can supply Sports Card Pro data.
    scp_error = ""
    scp_chosen, scp_value = "", None
    page = None
    if fetch is not None:
        try:
            products = search_products(card, fetch=fetch)
        except PriceError as exc:
            products = []
            scp_error = str(exc)
        product = None
        if not scp_error:
            product = match_product(products, card)
            if not product:
                scp_error = "no matching card on Sports Card Pro"
        if product:
            product_id = str(product.get("id") or "")
            scp_url = GAME_URL % urllib.parse.quote(product_id)
            try:
                page = fetch(scp_url)
            except PriceError as exc:
                scp_error = str(exc)
                page = None
            if page is not None:
                prices = parse_prices(page)
                for label in candidates:
                    if prices.get(label) is not None:
                        scp_chosen, scp_value = label, prices[label]
                        break
                image_url = str(product.get("imageUri") or "")
                info = info_check(card, page)
                if reuse_look and _look_fresh(previous, card, now):
                    look = dict((previous or {}).get("look") or {})
                    look["reused"] = True
                else:
                    look = look_check(card, owner_key, image_url, image_fetch=image_fetch, now=now)
                    look["reused"] = False
                record.update({
                    "product": str(product.get("productName") or ""),
                    "set_name": str(product.get("consoleName") or ""),
                    "product_id": product_id,
                    "scp_url": scp_url,
                    "url": scp_url,
                    "image": image_url,
                    "info": info,
                    "look": look,
                    "flags": list(info.get("mismatches") or []) + list(look.get("mismatches") or []),
                })
    record["scp_error"] = scp_error

    quoted = None
    if groq is not None or groq_configured():
        quoted = groq_price(card, candidates, completion=groq, now=now)
        record["groq"] = quoted
    groq_value = quoted.get("price") if isinstance(quoted, dict) else None
    if groq_value is not None:
        record["price"] = float(groq_value)
        record["grade_label"] = candidates[0]
        record["source"] = GROQ_SOURCE_NAME
        record["price_source"] = GROQ_SOURCE_NAME
        record["price_site"] = str(quoted.get("source_name") or "")
        source_url = str(quoted.get("source_url") or "")
        if source_url:
            record["url"] = source_url
        record["note"] = str(quoted.get("note") or "")
        return record

    if fetch is None:
        note = str((quoted or {}).get("note") or "")
        if not quoted:
            note = "GROQ_API_KEY is not set; Sports Card Pro is read only by Groq"
        record["note"] = note
        return record

    if scp_value is not None:
        record["price"] = scp_value
        record["grade_label"] = scp_chosen
        record["source"] = SOURCE_NAME
        record["price_source"] = SOURCE_NAME
        record["price_site"] = SOURCE_NAME
        note = ("Sports Card Pro has no %s price; the %s price is shown"
                % (candidates[0], scp_chosen)) if scp_chosen != candidates[0] else ""
        if quoted is not None and quoted.get("note"):
            extra = "Groq: %s" % quoted["note"]
            note = (note + "; " if note else "") + extra
        record["note"] = note
        return record

    if not scp_error and page is not None:
        scp_error = "Sports Card Pro has no %s price" % " or ".join(candidates)
    note = scp_error
    if quoted is not None and quoted.get("note"):
        extra = "Groq: %s" % quoted["note"]
        note = (note + "; " if note else "") + extra
    record["note"] = note
    return record


def store_path() -> Path:
    return accounts.root() / "prices" / "latest.json"


def alerts_path() -> Path:
    return accounts.root() / "prices" / "checks.json"


_write_lock = threading.Lock()
_alerts_lock = threading.Lock()


def _write_json(target: Path, data) -> None:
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


def _write_store(data: dict) -> Path:
    target = store_path()
    _write_json(target, data)
    return target


def _read_store_raw() -> dict:
    try:
        data = json.loads(store_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    if not isinstance(data.get("cards"), dict):
        data["cards"] = {}
    return data


def _merge_records(pairs: list, now=None) -> dict:
    """Save one or more records in the store, keeping the other saved cards."""
    stamp = _stamp(now)
    with _write_lock:
        store = _read_store_raw()
        cards = store["cards"]
        for keys, record in pairs:
            for key in keys:
                cards[key] = record
        store["updated"] = stamp
        store["source"] = SOURCE_NAME
        _write_store(store)
    return store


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


def qualifies(card: dict) -> bool:
    """True when a card has the grade and details the price lookup needs."""
    if not isinstance(card, dict):
        return False
    grade = _grade(card.get("grade"))
    return bool(grade is not None and grade >= MIN_GRADE
                and str(card.get("name") or "").strip()
                and str(card.get("number") or "").strip())


def for_sale_cards(min_grade: float = MIN_GRADE) -> list:
    """Every card for sale on the site with a grade of min_grade or higher."""
    return [row["card"] for row in for_sale_rows(min_grade)]


def for_sale_rows(min_grade: float = MIN_GRADE) -> list:
    """Every card for sale on the site with a grade of min_grade or higher."""
    out = []
    for row in browse.listings():
        card = row.get("card") or {}
        grade = _grade(card.get("grade"))
        if grade is None or grade < min_grade:
            continue
        out.append({"card": card, "key": row.get("key") or ""})
    return out


def _site_base() -> str:
    return (os.environ.get("CARDER_SITE_URL") or "https://thecg.net").rstrip("/")


def card_path(card: dict, owner_key: str) -> str:
    """The site path of one card: its Trade details page when for sale."""
    owner_key = str(owner_key or "")
    card_id = str(card.get("id") or "")
    if card.get("for_sale") and owner_key and card_id:
        return "/trade/card/%s/%s" % (owner_key, card_id)
    return "/alerts"


def _read_alerts() -> list:
    try:
        data = json.loads(alerts_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    return [row for row in data if isinstance(row, dict)]


def recent_alerts(limit: int = 20) -> list:
    """Saved mismatch alerts for a card price check, newest first."""
    rows = _read_alerts()
    rows.sort(key=lambda row: str(row.get("time") or ""), reverse=True)
    out = []
    for row in rows[:max(1, int(limit or 20))]:
        item = dict(row)
        item["time_text"] = _time_text(row.get("time"))
        item["reason_text"] = "; ".join(str(part) for part in (row.get("reasons") or []))
        out.append(item)
    return out


def _append_alert(entry: dict) -> None:
    with _alerts_lock:
        rows = _read_alerts()
        rows.append(entry)
        _write_json(alerts_path(), rows[-100:])


def send_up(card: dict, record: dict, owner_key: str, now=None) -> bool:
    """Send a mismatch up: save the alert, mail the owners and push their phones.

    This is always done when a check does not match. A mail or push that
    cannot be sent does not stop the other alert, and the alert is saved in
    every case.
    """
    reasons = [str(part) for part in (record.get("flags") or []) if str(part).strip()]
    if not reasons:
        return False
    stamp = _stamp(now)
    name = str(card.get("name") or "Card").strip()
    number = str(card.get("number") or "").strip()
    label = "%s #%s" % (name, number) if number else name
    path = card_path(card, owner_key)
    link = _site_base() + path if path.startswith("/") else path
    url = str(record.get("url") or "")
    entry = {
        "time": stamp,
        "title": label,
        "owner": str(owner_key or ""),
        "card": str(card.get("id") or ""),
        "path": path,
        "url": url,
        "reasons": reasons,
        "price": record.get("price"),
        "grade_label": record.get("grade_label") or "",
    }
    try:
        _append_alert(entry)
    except OSError:
        pass
    lines = ["The card price check found a mismatch for %s." % label, "",
             "Card on the site: %s" % link]
    if url:
        lines.append("Sports Card Pro page: %s" % url)
    lines.extend(["", "Reasons:"] + ["- %s" % reason for reason in reasons])
    if record.get("price") is not None:
        lines.extend(["", "Saved price: $%.2f (%s)" % (
            float(record["price"]), record.get("grade_label") or "")])
    try:
        notify._send_owner_mail("Card price check mismatch: %s" % label,
                                "\n".join(lines), timeout=10)
    except Exception:
        pass
    try:
        push.send_owner_push(
            "Card price check mismatch: %s" % label,
            "The card details on theCG.net do not match Sports Card Pro. Tap to see.",
            path or "/alerts", timeout=8)
    except Exception:
        pass
    return True


def _after_record(card: dict, record: dict, owner_key: str, now=None) -> None:
    if record.get("flags"):
        send_up(card, record, owner_key, now=now)


def _previous_record(card: dict, store_cards: dict) -> dict | None:
    for key in card_keys(card):
        row = (store_cards or {}).get(key)
        if isinstance(row, dict):
            return row
    return None


def update(fetch=None, now=None, cards=None, image_fetch=None, rows=None,
           reuse_look: bool = False, delay: float = 0.0, groq=None) -> dict:
    """Read the price of every qualifying for-sale card and save the store.

    ``rows`` is a list of {"card", "key"} for given cards; ``cards`` is a
    list of cards without an owner (used in tests). With neither, every card
    for sale on the site with grade 6 or higher is checked. ``reuse_look``
    skips the picture check for a picture that already looked right this week,
    and ``delay`` waits that many seconds between cards (the weekly scrub).
    """
    if rows is None:
        if cards is None:
            rows = for_sale_rows()
        else:
            rows = [{"card": card, "key": ""} for card in cards]
    stamp = _stamp(now)
    before = _read_store_raw().get("cards") or {}
    pairs = []
    results = []
    for index, row in enumerate(rows):
        card = row.get("card") or {}
        owner_key = row.get("key") or ""
        previous = _previous_record(card, before)
        record = price_record(card, fetch=fetch, now=now, owner_key=owner_key,
                              image_fetch=image_fetch, previous=previous,
                              reuse_look=reuse_look, groq=groq)
        keys = card_keys(card)
        record["key"] = keys[0] if keys else ""
        pairs.append((keys, record))
        results.append((card, record))
        _after_record(card, record, owner_key, now=now)
        if delay and delay > 0 and index < len(rows) - 1:
            time.sleep(float(delay))
    store = _merge_records(pairs, now=now)
    return {"updated": stamp, "store": store, "results": results,
            "path": str(store_path())}


def refresh_card(user_id: str, card: dict, fetch=None, now=None, image_fetch=None,
                 reuse_look: bool = False, groq=None) -> dict:
    """Check one saved card now and save its price record.

    A save always checks the picture again; the weekly scrub passes
    ``reuse_look`` to skip a picture that already looked right this week.
    """
    owner_key = accounts.key(user_id) if user_id else ""
    before = _read_store_raw().get("cards") or {}
    previous = _previous_record(card, before)
    record = price_record(card, fetch=fetch, now=now, owner_key=owner_key,
                          image_fetch=image_fetch, previous=previous,
                          reuse_look=reuse_look, groq=groq)
    keys = card_keys(card)
    record["key"] = keys[0] if keys else ""
    _merge_records([(keys, record)], now=now)
    _after_record(card, record, owner_key, now=now)
    return record


def _merged_for(cards: list, item_id: str) -> dict | None:
    """The merged card that holds the item id, with its saved details filled in."""
    wanted = str(item_id or "")
    if not wanted:
        return None
    for merged in accounts.merged_cards(cards or []):
        ids = {str(merged.get("id") or "")}
        for side in (merged.get("sides") or {}).values():
            if isinstance(side, dict):
                ids.add(str(side.get("id") or ""))
        if wanted not in ids:
            continue
        card = dict(merged)
        sides = [side for side in (card.get("sides") or {}).values()
                 if isinstance(side, dict)]
        for field in ("name", "year", "set", "number", "game"):
            if str(card.get(field) or "").strip():
                continue
            for side in sides:
                if str(side.get(field) or "").strip():
                    card[field] = side.get(field)
                    break
        return card
    return None


def check_saved_card(user_id: str, cards: list, item_id: str, fetch=None,
                     now=None, image_fetch=None, reuse_look: bool = False,
                     groq=None) -> dict | None:
    """Check one saved card now. Only Groq reads Sports Card Pro.

    Returns the same record as ``refresh_card``, with ``matched`` set when a
    value or a Sports Card Pro card page is found. A card that is not ready
    for a price lookup gets the record note and makes no call.
    """
    card = _merged_for(cards, item_id)
    if not isinstance(card, dict):
        return None
    if not qualifies(card):
        record = price_record(card, fetch=fetch, now=now, owner_key="",
                              image_fetch=image_fetch, previous=None,
                              reuse_look=False, groq=groq)
        record["matched"] = False
        return record
    record = refresh_card(user_id, card, fetch=fetch, now=now,
                          image_fetch=image_fetch, reuse_look=reuse_look, groq=groq)
    record["matched"] = bool(record.get("product_id") or record.get("url")
                             or record.get("price") is not None)
    return record


def start_refresh_for(user_id: str, cards: list, item_id: str, background: bool = True) -> bool:
    """Check one saved card now when it qualifies; in the background by default."""
    if not user_id:
        return False
    card = _merged_for(cards, item_id)
    if not qualifies(card):
        return False
    if background:
        try:
            threading.Thread(target=refresh_card, args=(user_id, card), daemon=True).start()
        except RuntimeError:
            return False
    else:
        refresh_card(user_id, card)
    return True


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
    return clock.text(stamp, "%d %b %Y, %H:%M Detroit time").lstrip("0")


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
    out["price_source"] = out.get("price_source") or out["source"]
    return out
