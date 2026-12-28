"""Set checklists filled from Sports Card Pro by sport, year, maker and number.

After the border checker names the sport, year and maker, the member enters
the card number. This module asks Sports Card Pro for that card name, fills
the card information, and keeps the name in the set's checklist:

    data/card_sets/<sport>/<year>/<maker>/<set>.json
    {"1": "Kareem Abdul-Jabbar", "2": "..."}

Later lookups read the kept checklist first, so the set information spreads
to each card number without another Sports Card Pro request.
"""

from __future__ import annotations

import json
import re
import urllib.parse
from pathlib import Path

from . import accounts, card_prices

SETS_FOLDER = "card_sets"
INDEX_FILE = "_sets.json"


def _slug(text) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(text or "").lower()).strip("-") or "unknown"


def clean(value, limit: int = 80) -> str:
    return " ".join(str(value or "").split())[:limit]


def clean_sport(value) -> str:
    text = clean(value, 40).lower()
    for tail in (" cards", "-cards"):
        if text.endswith(tail):
            text = text[:-len(tail)].strip()
    return text


def clean_number(value) -> str:
    text = clean(value, 30).lower().lstrip("#").strip()
    text = text.split("/", 1)[0].strip()
    if text.isdigit():
        text = str(int(text))
    return text


def set_folder(sport, year, maker) -> Path:
    return (accounts.root() / SETS_FOLDER / _slug(clean_sport(sport))
            / _slug(clean(year, 20)) / _slug(clean(maker)))


def read_checklist(path: Path) -> dict:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {clean_number(key): clean(value, 160)
            for key, value in data.items() if clean_number(key) and clean(value)}


def write_checklist(path: Path, mapping: dict) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(mapping, ensure_ascii=False, indent=2, sort_keys=True),
                   encoding="utf-8")
    tmp.replace(path)


def _read_index(folder: Path) -> dict:
    try:
        data = json.loads((folder / INDEX_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_index(folder: Path, index: dict) -> None:
    target = folder / INDEX_FILE
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(target)


def cached_card(sport, year, maker, number) -> dict | None:
    """A kept card name for this set group and number, or None."""
    key = clean_number(number)
    if not key:
        return None
    if clean_sport(sport):
        folders = [set_folder(sport, year, maker)]
    else:
        base = accounts.root() / SETS_FOLDER
        folders = sorted(base.glob("*/%s/%s" % (_slug(clean(year, 20)), _slug(clean(maker)))))
    for folder in folders:
        if not folder.is_dir():
            continue
        index = _read_index(folder)
        for path in sorted(folder.glob("*.json")):
            if path.name == INDEX_FILE:
                continue
            mapping = read_checklist(path)
            if key in mapping:
                meta = index.get(path.name) if isinstance(index.get(path.name), dict) else {}
                return {
                    "name": mapping[key],
                    "set": clean(meta.get("set"), 120) if meta else "",
                    "console_uid": clean(meta.get("console_uid"), 20) if meta else "",
                    "file": path.name,
                    "folder": folder,
                    "sport": clean_sport(meta.get("sport")) if meta else clean_sport(folder.parent.parent.name),
                }
    return None


def _sport_from_console(console: str) -> str:
    match = re.match(r"(.+?)\s+Cards\b", clean(console, 120), re.I)
    return clean_sport(match.group(1)) if match else ""


def _product_number(product_name: str) -> tuple[str, str]:
    """(card number, player name) from 'Kareem Abdul-Jabbar #1'."""
    match = re.search(r"#\s*([A-Za-z0-9._-]+)\s*$", str(product_name or ""))
    if not match:
        return "", ""
    return match.group(1), str(product_name)[:match.start()].strip()


def _product_matches(product: dict, sport: str, year: str, maker: str,
                     number: str, set_name: str = "") -> dict | None:
    if not isinstance(product, dict):
        return None
    product_name = str(product.get("productName") or "")
    if "[" in product_name:
        return None
    console = str(product.get("consoleName") or "")
    product_number, player = _product_number(product_name)
    if clean_number(product_number) != number or not player:
        return None
    lowered = console.lower()
    if year and year not in console:
        return None
    if maker and maker.lower() not in lowered:
        return None
    if sport and sport.lower() not in lowered:
        return None
    if set_name:
        words = [word for word in re.findall(r"[a-z0-9]+", set_name.lower()) if len(word) >= 3]
        if words and not all(word in lowered for word in words):
            return None
    return {"product": product, "name": player, "console": console}


def lookup_card_number(sport, year, maker, number, set_name: str = "",
                       fetch=None) -> dict:
    """Find the card name by sport, year, maker and number, and keep it.

    The result contains the card information to fill in, and the set
    checklist with ``number: name`` entries.
    """
    sport_c = clean_sport(sport)
    year_c = clean(year, 20)
    maker_c = clean(maker)
    number_c = clean_number(number)
    set_c = clean(set_name, 120)
    if not number_c:
        return {"ok": False, "error": "Enter the card number."}
    if not (year_c and maker_c):
        return {"ok": False, "error": "Check the card border first for the year and maker."}
    cached = cached_card(sport_c, year_c, maker_c, number_c)
    if cached:
        card_sport = cached.get("sport") or sport_c
        card = {"name": cached["name"], "sport": card_sport, "year": year_c,
                "maker": maker_c, "set": cached.get("set") or "",
                "number": number_c, "product_id": "", "product": "",
                "image": "", "url": ""}
        mapping = read_checklist(cached["folder"] / cached["file"])
        return {"ok": True, "cached": True, "card": card,
                "checklist": mapping, "note": ""}
    if sport_c:
        query = "%s Cards %s %s #%s" % (sport_c.title(), year_c, maker_c, number_c)
    else:
        query = "%s %s #%s" % (year_c, maker_c, number_c)
    reader = fetch or card_prices._fetch
    try:
        text = reader(card_prices.SEARCH_URL % urllib.parse.quote(query))
        data = json.loads(text)
    except (card_prices.PriceError, TypeError, ValueError) as exc:
        return {"ok": False, "error": "Sports Card Pro could not be read: %s" % exc}
    products = data.get("products") if isinstance(data, dict) else []
    picked = None
    for product in products or []:
        picked = _product_matches(product, sport_c, year_c, maker_c, number_c, set_c)
        if picked:
            break
    if not picked:
        return {"ok": False,
                "error": "No card was found on Sports Card Pro for this set and card number."}
    product = picked["product"]
    product_id = str(product.get("id") or "")
    url = card_prices.GAME_URL % urllib.parse.quote(product_id)
    console = picked["console"]
    out_sport = sport_c or _sport_from_console(console)
    name = picked["name"]
    image = str(product.get("imageUri") or "")
    details = {}
    if product_id:
        try:
            details = card_prices.page_card_details(reader(url))
        except card_prices.PriceError:
            details = {}
    if details.get("name"):
        name = details["name"]
    out_year = details.get("year") or year_c
    out_maker = details.get("maker") or maker_c
    out_number = clean_number(details.get("number")) or number_c
    out_set = details.get("set") or console
    folder = set_folder(out_sport, year_c, maker_c)
    file_name = _slug(out_set or console or ("%s %s %s" % (out_sport, year_c, maker_c))) + ".json"
    target = folder / file_name
    mapping = read_checklist(target)
    mapping[out_number] = clean(name, 160)
    if out_number != number_c:
        mapping[number_c] = clean(name, 160)
    write_checklist(target, mapping)
    index = _read_index(folder)
    index[file_name] = {"set": out_set or console, "console_uid": str(product.get("consoleUid") or ""),
                        "sport": out_sport, "year": year_c, "maker": maker_c}
    _write_index(folder, index)
    card = {
        "name": clean(name, 160), "sport": out_sport, "year": out_year,
        "maker": out_maker, "set": out_set or console, "number": out_number,
        "product_id": product_id, "product": str(product.get("productName") or ""),
        "image": image, "url": url,
    }
    return {"ok": True, "cached": False, "card": card, "checklist": mapping, "note": ""}
