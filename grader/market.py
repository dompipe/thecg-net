"""CardSight market data: catalog match, prices per grade, population."""

from __future__ import annotations

import hashlib
import json
import os
import re
import statistics
import time
import urllib.error
import urllib.parse
import urllib.request

from . import identify, paths, sdk

BASE = identify.BASE
TIMEOUT = 30
PERIOD = "90d"  # price window: completed sales over 90 days
CACHE_ENV = "CARDER_MARKET_CACHE"
CACHE_FOLDER = ".market"
CACHE_SECONDS = 24 * 60 * 60  # one day
CATALOG_TAKE_PAGE = 100
CATALOG_TAKE = 50
CHOICE_LABELS_MAX = 4
RAW_VALUE = -1.0
RAW_GRADE_NAMES = ("raw", "authentic", "authentic altered")


class MarketError(Exception):
    """The market data could not be read, with a reason the page can show."""


class MarketSeveral(MarketError):
    """More than one card answers to this number, so the person must pick one."""

    def __init__(self, message: str, cards: list):
        super().__init__(message)
        self.cards = cards


# ---------------------------------------------------------------------------
# HTTP and cache
# ---------------------------------------------------------------------------

def _cache_root() -> str:
    return os.environ.get(CACHE_ENV) or os.path.join(paths.cache_root(), CACHE_FOLDER)


def _cache_tag(card: dict) -> str:
    """Cache file name for this card."""
    words = [str(card.get(key) or "").strip().lower()
             for key in ("name", "number", "year", "set", "release", "maker")]
    return hashlib.sha1("|".join(words + [PERIOD]).encode("utf-8")).hexdigest()


def _cache_read(tag: str) -> dict | None:
    """Stored answer for this card, with the time it was read, or None."""
    try:
        with open(os.path.join(_cache_root(), tag + ".json"), encoding="utf-8") as fh:
            body = json.load(fh)
    except (OSError, ValueError):
        return None
    if not isinstance(body, dict) or not isinstance(body.get("data"), dict):
        return None
    return body


def _cache_write(tag: str, data: dict) -> None:
    """Atomically store an answer; a failed cache write never stops the app."""
    root = _cache_root()
    try:
        paths.ensure_folder(root)
        path = os.path.join(root, tag + ".json")
        temp = path + ".tmp"
        with open(temp, "w", encoding="utf-8") as fh:
            json.dump({"at": time.time(), "data": data}, fh)
        os.replace(temp, path)
        paths.own(path)
    except OSError:
        pass


def _cache_day(body: dict) -> str:
    return time.strftime("%d %b %Y", time.localtime(float(body.get("at") or 0)))


def _cached(body: dict, stale: bool, note: str = "") -> dict:
    data = dict(body["data"])
    data["cached"] = True
    data["stale"] = stale
    data["read_at"] = _cache_day(body)
    if note:
        data["note"] = note
    return data


def _last_segment(path: str) -> str:
    return path.rsplit("/", 1)[-1]


def _sdk_call(path: str, key: str, timeout: int, params: dict) -> tuple:
    if path == "/v1/catalog/cards":
        return sdk.catalog_cards(key, timeout, **params)
    if path.startswith("/v1/pricing/"):
        return sdk.card_pricing(_last_segment(path), key, timeout, **params)
    if path.startswith("/v1/population/card/"):
        return sdk.card_population(_last_segment(path), key, timeout, **params)
    if path.startswith("/v1/population/set/"):
        return sdk.set_population(_last_segment(path), key, timeout, **params)
    return 0, None


def _sdk_body(status: int, body):
    if status == 401:
        raise MarketError("the CardSight API key is not valid")
    if status == 429:
        raise MarketError("the CardSight monthly limit is used up")
    if status == 404:
        return {}
    if status >= 400:
        raise MarketError("CardSight answered %d" % status)
    return body


def _get_via_sdk(path: str, key: str, timeout: int, params: dict):
    if not sdk.have():
        return None
    try:
        status, body = _sdk_call(path, key, timeout, params)
    except sdk.SdkDown as exc:
        raise MarketError("CardSight could not be reached: %s" % exc)
    return None if body is None else _sdk_body(status, body)


def _http_market_error(exc: urllib.error.HTTPError) -> MarketError | None:
    if exc.code == 401:
        return MarketError("the CardSight API key is not valid")
    if exc.code == 429:
        return MarketError("the CardSight monthly limit is used up")
    return None


def _get_own(path: str, key: str, timeout: int, params: dict) -> dict:
    url = BASE + path + ("?" + urllib.parse.urlencode(params) if params else "")
    req = urllib.request.Request(url, headers={"X-API-Key": key, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        known = _http_market_error(exc)
        if known:
            raise known
        if exc.code == 404:
            return {}
        raise MarketError("CardSight answered %d" % exc.code)
    except (urllib.error.URLError, OSError) as exc:
        raise MarketError("CardSight could not be reached: %s" % exc)
    except ValueError:
        raise MarketError("CardSight sent an answer the app could not read")


def _get(path: str, key: str, timeout: int = TIMEOUT, **params) -> dict:
    """GET one CardSight market path, using the SDK when installed."""
    from_sdk = _get_via_sdk(path, key, timeout, params)
    if from_sdk is not None:
        return from_sdk
    return _get_own(path, key, timeout, params)


# ---------------------------------------------------------------------------
# Catalog matching
# ---------------------------------------------------------------------------

def _words(text) -> set:
    return set(re.findall(r"[a-z0-9]+", str(text or "").lower()))


def _year(value) -> str:
    found = re.search(r"\d{4}", str(value or ""))
    return found.group(0) if found else ""


def _number(value) -> str:
    """A card number without its set size: '57/132' is 57."""
    text = str(value or "").strip().lstrip("#")
    return text.split("/")[0].strip()


def _choice(row: dict) -> dict:
    """One catalog row as a card choice the page can offer."""
    return {
        "name": str(row.get("name") or "").strip(),
        "number": _number(row.get("number")),
        "set": str(row.get("setName") or "").strip(),
        "release": str(row.get("releaseName") or "").strip(),
        "year": str(row.get("releaseYear") or "").strip(),
    }


def _by_number(number: str, year: str, key: str, timeout: int) -> tuple:
    """Every catalog card with this number, and the catalog's reported total."""
    query = {"number": number, "take": CATALOG_TAKE_PAGE}
    if year:
        query["year"] = year
    body = _get("/v1/catalog/cards", key, timeout, **query)
    rows = [r for r in (body.get("cards") or []) if isinstance(r, dict) and r.get("id")]
    try:
        total = int(body.get("total_count") or len(rows))
    except (TypeError, ValueError):
        total = len(rows)
    return rows, total


def _season(year: str) -> str:
    """The sports season a year starts: 1986 -> '1986-87'."""
    if len(year) != 4 or not year.isdigit():
        return ""
    return "%s-%02d" % (year, (int(year) + 1) % 100)


def _previous_season(year: str) -> str:
    if len(year) != 4 or not year.isdigit():
        return ""
    return "%s-%02d" % (int(year) - 1, int(year) % 100)


def _set_words(row: dict) -> set:
    return _words(row.get("releaseName")) | _words(row.get("setName"))


def _dedupe_rows(rows: list) -> list:
    return list({row.get("id"): row for row in rows if row.get("id")}.values())


def _add_season_rows(rows: list, total: int, number: str, year: str,
                     key: str, timeout: int) -> tuple:
    season = _season(year)
    if not season:
        return rows, total
    more_rows, more_total = _by_number(number, season, key, timeout)
    return _dedupe_rows(rows + more_rows), max(total, more_total)


def _narrow_by_set(rows: list, wanted: set) -> tuple:
    if not wanted:
        return rows, False, False
    scored = [(len(wanted & (_set_words(row) | _words(row.get("releaseYear")))), row)
              for row in rows]
    best = max((score for score, _row in scored), default=0)
    if best:
        return [row for score, row in scored if score == best], True, False
    return rows, False, True


def _narrow_by_maker(rows: list, maker: set, narrowed: bool) -> tuple:
    if not maker or len(rows) <= 1:
        return rows, narrowed
    picked = [row for row in rows
              if maker & (_words(row.get("setName")) | _words(row.get("releaseName")))]
    return (picked, True) if picked else (rows, narrowed)


def _unique_choices(rows: list) -> list:
    cards = {}
    for row in rows:
        one = _choice(row)
        cards[(one["name"], one["number"], one["release"], one["year"], one["set"])] = one
    return sorted(cards.values(), key=lambda c: (c["release"], c["year"], c["name"]))


def _several_number_message(number: str, year: str, missed_set: bool, narrowed: bool,
                            cut: bool, total: int, listed: int) -> str:
    year_text = " in %s" % year if year else ""
    if missed_set:
        said = "CardSight lists no card numbered %s%s in the set on this page." % (number, year_text)
    else:
        set_text = " in that set" if narrowed else ""
        said = "CardSight lists more than one card numbered %s%s%s." % (number, year_text, set_text)
    if cut:
        said += " It holds %d cards with that number, and the first %d are here." % (total, listed)
    return said + " Pick the card you have."


def _find_by_number(card: dict, number: str, year: str, key: str, timeout: int) -> dict | None:
    """Find the card by number and year; raise MarketSeveral when the set does not choose."""
    rows, total = _by_number(number, year, key, timeout)
    if not rows:
        return None
    wanted = _words(card.get("set")) | _words(card.get("release"))
    if year and wanted and not any(len(wanted & _set_words(row)) >= 2 for row in rows):
        rows, total = _add_season_rows(rows, total, number, year, key, timeout)
    listed = len(rows)
    cut = total > listed
    rows, narrowed, missed_set = _narrow_by_set(rows, wanted)
    rows, narrowed = _narrow_by_maker(rows, _words(card.get("maker")), narrowed)
    shapes = {(row.get("releaseName"), row.get("releaseYear"), row.get("name")) for row in rows}
    if len(shapes) == 1:
        return rows[0]
    choices = _unique_choices(rows)
    message = _several_number_message(number, year, missed_set, narrowed, cut, total, listed)
    raise MarketSeveral(message, choices)


def _catalog_cards(key: str, timeout: int, **query) -> list:
    query.setdefault("take", CATALOG_TAKE)
    found = _get("/v1/catalog/cards", key, timeout, **query).get("cards") or []
    return [row for row in found if isinstance(row, dict) and row.get("id")]


def _ask_cards(key: str, timeout: int, **query) -> list:
    return _catalog_cards(key, timeout, **{name: value for name, value in query.items() if value})


def _catalog_rows_by_name(card: dict, name: str, number: str, year: str,
                          key: str, timeout: int) -> list:
    wanted = _words(card.get("set")) | _words(card.get("release"))
    season = _season(year) if year else ""
    previous = _previous_season(year) if year else ""
    rows = (_ask_cards(key, timeout, name=name, number=number, year=year) if year
            else _ask_cards(key, timeout, name=name, number=number))
    if not rows:
        rows = _ask_cards(key, timeout, name=name, number=number)
        for other in (season, previous):
            rows.extend(_ask_cards(key, timeout, name=name, number=number, year=other))
    if wanted and not any(wanted & _set_words(row) for row in rows):
        for other in (season, previous):
            rows.extend(_ask_cards(key, timeout, name=name, number=number, year=other))
    rows = _dedupe_rows(rows)
    if not rows:
        return []
    same_number = [row for row in rows if _number(row.get("number")) == number]
    return same_number or rows


def _row_score(row: dict, wanted: set, maker: set, year: str, previous: str) -> int:
    got = str(row.get("releaseYear") or "")
    year_points = 0
    if year and got:
        year_points = 8 if got.split("-")[0] == year else (5 if got == previous else 0)
    have = _set_words(row)
    return (year_points + 3 * len(wanted & have)
            + 2 * len(wanted & _words(row.get("releaseYear")))
            + (1 if maker & have else 0))


def _row_label(row: dict) -> str:
    return " ".join(part for part in (row.get("releaseName"), row.get("setName"),
                                      row.get("releaseYear")) if part)


def _several_name_message(rows: list) -> str:
    names = []
    for row in rows[:CHOICE_LABELS_MAX]:
        label = _row_label(row)
        if label and label not in names:
            names.append(label)
    return ("CardSight lists more than one card with that number and year: %s. "
            "Pick the card you have." % "; ".join(names))


def _close_matches(rows: list, wanted: set, maker: set, year: str, previous: str):
    best = max(_row_score(row, wanted, maker, year, previous) for row in rows)
    close = [row for row in rows if _row_score(row, wanted, maker, year, previous) == best]
    if wanted:
        in_set = [row for row in close if wanted & _set_words(row)]
        if in_set:
            close = in_set
        elif len(close) > 1:
            return None
    if len(close) > 1:
        raise MarketSeveral(_several_name_message(close), [_choice(row) for row in close])
    return close[0]


def _find_card(card: dict, key: str, timeout: int) -> dict | None:
    """The catalog row for this card, or None when it is not listed."""
    number = _number(card.get("number"))
    if not number:
        return None
    number = re.sub(r"^0+(?=\d)", "", number)
    name = str(card.get("name") or "").strip()
    year = _year(card.get("year"))
    if not name:
        return _find_by_number(card, number, year, key, timeout)
    rows = _catalog_rows_by_name(card, name, number, year, key, timeout)
    if not rows:
        return None
    wanted = _words(card.get("set")) | _words(card.get("release"))
    maker = _words(card.get("maker"))
    previous = _previous_season(year) if year else ""
    return _close_matches(rows, wanted, maker, year, previous)


# ---------------------------------------------------------------------------
# Prices and population
# ---------------------------------------------------------------------------

def _plain(records: list, card: str) -> list:
    """Records about the plain card, not a parallel variant."""
    rows = [r for r in records if isinstance(r, dict)]
    if not rows or not _words(card):
        return rows
    plain = [r for r in rows if not str(r.get("parallel_id") or "")]
    return plain or rows


def _price_values(records: list, kind: str | None) -> list:
    prices = []
    for row in records:
        if not isinstance(row, dict) or row.get("price") is None:
            continue
        if kind is not None and row.get("listing_type") != kind:
            continue
        try:
            prices.append(float(row.get("price")))
        except (TypeError, ValueError):
            continue
    return prices


def _median(records: list, kind: str | None) -> float | None:
    prices = _price_values(records, kind)
    return round(statistics.median(prices), 2) if prices else None


def _sale_count(records: list) -> int:
    return len([r for r in records if isinstance(r, dict) and r.get("listing_type") == "auction"])


def _priced_row(company: str, grade: str, records: list) -> dict:
    sold = _median(records, "auction")
    asked = _median(records, "fixed")
    return {
        "company": company,
        "grade": grade,
        "value": _grade_value(grade),
        "sold": sold,
        "asked": asked,
        "price": sold if sold is not None else asked,
        "basis": "sold" if sold is not None else ("asked" if asked is not None else ""),
        "sales": _sale_count(records),
        "population": 0,
    }


def _raw_row(pricing: dict, card: str) -> dict:
    raw = pricing.get("raw") or {}
    records = _plain(raw.get("records") or [], card)
    row = _priced_row("Raw", "Raw", records)
    row["value"] = RAW_VALUE
    return row


def _grade_rows(pricing: dict, card: str = "") -> list:
    """One row per grade, in grade order, with its price and zero population."""
    rows = []
    for company in pricing.get("graded") or []:
        if not isinstance(company, dict):
            continue
        name = company.get("company_name") or ""
        for group in company.get("grades") or []:
            if not isinstance(group, dict):
                continue
            grade = str(group.get("grade_value") or "").strip()
            if not grade:
                continue
            records = _plain(group.get("records") or [], card)
            rows.append(_priced_row(name, grade, records))
    rows.append(_raw_row(pricing, card))
    rows = [row for row in rows if row["price"] is not None or row["company"] == "Raw"]
    rows.sort(key=lambda row: (row["company"], row["value"]))
    return rows


def _grade_value(grade: str) -> float:
    found = re.search(r"\d+(?:\.\d+)?", grade)
    return float(found.group(0)) if found else 0.0


def _as_count(value) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _grade_counts(entries) -> dict:
    grades: dict = {}
    for entry in entries or []:
        if not isinstance(entry, dict):
            continue
        grade = str(entry.get("grade") or "").strip()
        if not grade:
            continue
        count = _as_count(entry.get("population")) + _as_count(entry.get("qualified_population"))
        grades[grade] = grades.get(grade, 0) + count
    return grades


def _company_grades(company: dict) -> tuple:
    """(grade counts, include total_population field) for one company row."""
    if company.get("grades"):
        return _grade_counts(company.get("grades")), True
    grades: dict = {}
    for kind in company.get("grading_types") or []:
        if not isinstance(kind, dict):
            continue
        # An autograph count is not a card count: only the Card type counts.
        name = str(kind.get("name")).strip().lower() if kind.get("name") else ""
        if name and name != "card":
            continue
        for grade, count in _grade_counts(kind.get("grades")).items():
            grades[grade] = grades.get(grade, 0) + count
    return grades, False


def _company_rows(companies: list) -> tuple:
    """Population per company and grade, and the total, from company rows."""
    out = {}
    total = 0
    for company in companies or []:
        if not isinstance(company, dict):
            continue
        name = company.get("company_name") or company.get("name") or ""
        grades, has_total_field = _company_grades(company)
        if not grades:
            continue
        out[name] = grades
        if has_total_field:
            total += _as_count(company.get("total_population") or sum(grades.values()))
        else:
            total += sum(grades.values())
    return out, total


def _population(pop: dict, set_pop: dict) -> dict:
    """Population per company and grade from the card, else from the set."""
    base = pop.get("base") or {}
    companies, total = _company_rows(base.get("grading_companies"))
    if companies:
        return {"total": total, "companies": companies, "scope": "card"}
    companies, total = _company_rows(set_pop.get("grading_companies"))
    return {"total": total, "companies": companies,
            "scope": "set" if companies else "",
            "set_name": set_pop.get("set_name") or ""}


def _attach_population(rows: list, pop: dict) -> None:
    for entry in rows:
        entry["population"] = (pop["companies"].get(entry["company"]) or {}).get(entry["grade"], 0)
        if not entry["population"] and entry["grade"].lower() in RAW_GRADE_NAMES:
            entry["population"] = ""


def _market_card(row: dict, card: dict, card_id: str) -> dict:
    return {
        "id": card_id,
        "name": row.get("name") or card.get("name") or "",
        "number": row.get("number") or card.get("number") or "",
        "set": row.get("setName") or "",
        "release": row.get("releaseName") or "",
        "year": row.get("releaseYear") or card.get("year") or "",
        "image": "",  # the page shows its own uploaded photo
    }


def _raw_summary(rows: list) -> dict:
    raw = next((row for row in rows if row["company"] == "Raw"), {})
    return {"sold": raw.get("sold"), "asked": raw.get("asked")}


def _read_market(card: dict, key: str, timeout: int) -> dict:
    """One full CardSight read: card, prices and population."""
    row = _find_card(card, key, timeout)
    if row is None:
        raise MarketError("CardSight does not list this card in that set, so it has no price "
                          "or population. Check the set and the number.")
    card_id = row["id"]
    pricing = _get("/v1/pricing/%s" % card_id, key, timeout, period=PERIOD)
    population = _get("/v1/population/card/%s" % card_id, key, timeout)
    rows = _grade_rows(pricing, "%s %s" % (row.get("name") or "", card.get("set") or ""))
    pop = _population(population, {})
    if not pop["companies"] and row.get("setId"):
        set_population = _get("/v1/population/set/%s" % row["setId"], key, timeout)
        pop = _population(population, set_population)
    _attach_population(rows, pop)
    return {
        "card": _market_card(row, card, card_id),
        "period": PERIOD,
        "grades": rows,
        "population": pop,
        "raw": _raw_summary(rows),
    }


def _stale_answer(stored: dict, reason: str) -> dict:
    note = "%s Showing the last saved prices from %s." % (reason, _cache_day(stored))
    return _cached(stored, stale=True, note=note)


def market(card: dict, key: str | None = None, timeout: int = TIMEOUT) -> dict:
    """The picture, population and price per grade for this card, cached for a day."""
    tag = _cache_tag(card)
    stored = _cache_read(tag)
    if stored and (time.time() - float(stored.get("at") or 0)) < CACHE_SECONDS:
        return _cached(stored, stale=False)
    key = key or identify.api_key()
    if not key:
        if stored:
            return _stale_answer(stored, "CardSight is not available right now.")
        raise MarketError("no CardSight API key is set on the server")
    try:
        answer = _read_market(card, key, timeout)
    except MarketSeveral:
        raise
    except MarketError:
        if stored:
            return _stale_answer(stored, "CardSight could not be reached.")
        raise
    _cache_write(tag, answer)
    return dict(answer, cached=False, stale=False)
