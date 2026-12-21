"""eBay listing rows for the daily ten: title, condition, price, specifics, CSV."""

from __future__ import annotations

import csv
import io
TITLE_MAX = 80              # characters; eBay's title limit
DEFAULT_LIMIT = 10          # rows on a daily sheet
CONDITION = "Ungraded"
# Measured-grade cut points for the eBay card-condition word.
NEAR_MINT_MIN = 9.0
LIGHTLY_PLAYED_MIN = 8.0
MODERATELY_PLAYED_MIN = 6.5
GAME_LABEL = {
    "pokemon": "Pokémon",
    "magic": "Magic: The Gathering",
    "onepiece": "One Piece",
    "sports": "Sports",
    "tcg": "TCG",
    "other": "Other",
}
GAME_CATEGORY = {
    "pokemon": "Pokémon TCG",
    "magic": "Magic: The Gathering",
    "onepiece": "One Piece Card Game",
    "sports": "Sports Trading Cards",
    "tcg": "Trading Card Games",
    "other": "Other",
}
CSV_FIELDS = ("title", "price", "price_basis", "condition", "grade_text", "set",
              "number", "year", "name", "game_label", "file", "price_note")
SHEET_NOTE = (
    "The ten cards this app graded, most valuable first. A price is CardSight's raw "
    "price: the median of the completed auction sales for 90 days, or the median "
    "asking price when no sale is listed. A card with no price shows why. Every card "
    "is raw, so no listing claims a grading company's grade."
)


def grade_value(row: dict) -> float | None:
    """The app's measured grade, or None when absent or not finite."""
    try:
        value = float(row.get("grade"))
    except (TypeError, ValueError):
        return None
    return None if value != value else value


def grade_text(value: float | None) -> str:
    """A grade as printed: 10, 9.5, 8."""
    if value is None:
        return ""
    return ("%.1f" % float(value)).rstrip("0").rstrip(".")


def condition_word(grade: float | None) -> str:
    """The card condition word for a raw card with this measured grade."""
    if grade is None:
        return ""
    if grade >= NEAR_MINT_MIN:
        return "Near Mint"
    if grade >= LIGHTLY_PLAYED_MIN:
        return "Lightly Played"
    if grade >= MODERATELY_PLAYED_MIN:
        return "Moderately Played"
    return "Heavily Played"


def _clip(text: str, limit: int = TITLE_MAX) -> str:
    """Trim text to the title limit at a word boundary."""
    words = " ".join(str(text or "").split())
    if len(words) <= limit:
        return words
    cut = words[:limit]
    space = cut.rfind(" ")
    return (cut[:space] if space > 0 else cut).strip()


def card_name(row: dict, ref: dict | None = None) -> str:
    """The card name from the report, else from CardSight."""
    for source in (row, (ref or {}).get("cardsight") or {}):
        name = str((source or {}).get("name") or "").strip()
        if name:
            return name
    return ""


def _title_parts(row: dict, name: str) -> list[str]:
    year = str(row.get("year") or "").strip()
    set_text = str(row.get("set") or "").strip()
    number = str(row.get("number") or "").strip()
    parts = []
    if year and year not in set_text:
        parts.append(year)
    candidates = (
        set_text,
        "#" + number if row.get("number") else "",
        name,
        GAME_LABEL.get(str(row.get("game") or ""), ""),
        "Card",
    )
    parts.extend(part for part in candidates if part)
    return parts


def _title_condition(grade: float | None) -> str:
    tail = "Ungraded"
    condition = condition_word(grade)
    return tail + " " + condition if condition else tail


def title(row: dict, ref: dict | None = None) -> str:
    """The eBay title: year, set, number, name, game, then condition when it fits."""
    name = card_name(row, ref)
    grade = grade_value(row)
    base = _clip(" ".join(_title_parts(row, name)))
    tail = _title_condition(grade)
    if len(base) + 1 + len(tail) <= TITLE_MAX:
        return base + " " + tail
    return base


def _subgrade_line(row: dict) -> str:
    subgrades = row.get("subgrades") or {}
    told = ["%s %s" % (key, grade_text(value))
            for key, value in subgrades.items() if value is not None]
    return "Subgrades: %s." % ", ".join(told) if told else ""


def _price_line(price: dict | None) -> str:
    if not price or price.get("price") is None:
        return ""
    basis = "sold" if price.get("basis") == "sold" else "asking"
    return "Recent %s prices near $%s." % (basis, _money(price["price"]))


def description(row: dict, ref: dict | None = None, price: dict | None = None) -> str:
    """The listing text: card identity, measured grade, subgrades, price."""
    grade = grade_value(row)
    name = card_name(row, ref)
    year = (" (%s)" % row["year"]) if row.get("year") else ""
    lines = ["%s %s #%s%s" % (
        str(row.get("set") or "").strip(), name,
        str(row.get("number") or "").strip(), year,
    )]
    if grade is None:
        lines.append("Ungraded raw card. The grader did not measure this card.")
    else:
        lines.append("Ungraded raw card. Condition: %s." % condition_word(grade))
        lines.append("Measured grade %s of 10 on this app's scale." % grade_text(grade))
        subgrades = _subgrade_line(row)
        if subgrades:
            lines.append(subgrades)
    if row.get("measured_grade") is not None:
        lines.append("The stock scale read %s; the pictures of the game put it at %s."
                     % (grade_text(row.get("measured_grade")), grade_text(grade)))
    lines.append("Raw card, not a graded slab: no grading company holder.")
    price_line = _price_line(price)
    if price_line:
        lines.append(price_line)
    lines.append("Shown in the photo.")
    return "\n".join(lines)


def _money(value) -> str:
    """A price to the cent."""
    try:
        return "%.2f" % float(value)
    except (TypeError, ValueError):
        return ""


def _specific_pairs(row: dict, name: str, grade: float | None) -> list[tuple]:
    return [
        ("Card Name", name),
        ("Set", str(row.get("set") or "").strip()),
        ("Card Number", str(row.get("number") or "").strip()),
        ("Year Manufactured", str(row.get("year") or "").strip()),
        ("Game", GAME_CATEGORY.get(str(row.get("game") or ""), "")),
        ("Manufacturer", str(row.get("maker") or "").strip()),
        ("Condition", CONDITION),
        ("Card Condition", condition_word(grade)),
    ]


def specifics(row: dict, ref: dict | None = None) -> list:
    """Known eBay item specifics as name/value pairs."""
    name = card_name(row, ref)
    grade = grade_value(row)
    pairs = _specific_pairs(row, name, grade)
    return [{"name": label, "value": value} for label, value in pairs if value]


def _raw_entry(entry: dict) -> dict | None:
    try:
        price = float(entry.get("price"))
    except (TypeError, ValueError):
        return None
    if price <= 0:
        return None
    basis = "sold" if str(entry.get("basis") or "").lower() == "sold" else "asking"
    return {"price": round(price, 2), "basis": basis}


def raw_price(ref: dict | None) -> dict:
    """CardSight's raw (ungraded) price, with its basis."""
    found = ((ref or {}).get("cardsight") or {}).get("grades") or []
    for entry in found:
        if str(entry.get("company") or "").strip().lower() != "raw":
            continue
        priced = _raw_entry(entry)
        if priced is not None:
            return priced
    return {"price": None, "basis": "",
            "note": (ref or {}).get("note") or "no raw sale or asking price listed"}


def _lookup_card(row: dict, ref: dict | None) -> dict:
    return {"set": row.get("set") or "", "number": str(row.get("number") or ""),
            "year": str(row.get("year") or ""), "name": card_name(row, ref)}


def price_for(row: dict, ref: dict | None, lookup=None) -> dict:
    """The raw price of one card, from the report first and CardSight second."""
    seen = raw_price(ref)
    if seen.get("price") is not None or lookup is None:
        return seen
    try:
        found = lookup(_lookup_card(row, ref))
    except Exception as exc:  # a market read never stops the sheet
        return {"price": None, "basis": "", "note": str(exc)}
    return raw_price({"cardsight": {"grades": found.get("grades") or []}})


def _refs_by_key(report: dict) -> dict:
    refs = {}
    for ref in (report or {}).get("cardsight") or []:
        refs[(str(ref.get("game") or ""), str(ref.get("number") or ""))] = ref
    return refs


def _listing_row(row: dict, ref: dict | None, price: dict) -> dict:
    game = str(row.get("game") or "")
    grade = grade_value(row)
    return {
        "game": row.get("game") or "",
        "game_label": GAME_LABEL.get(game, game),
        "set": row.get("set") or "",
        "number": row.get("number") or "",
        "year": row.get("year") or "",
        "name": card_name(row, ref),
        "file": row.get("file") or "",
        "grade": grade,
        "grade_text": grade_text(grade),
        "condition": condition_word(grade),
        "title": title(row, ref),
        "description": description(row, ref, price),
        "specifics": specifics(row, ref),
        "price": price.get("price"),
        "price_basis": price.get("basis") or "",
        "price_note": price.get("note") or "",
        "note": row.get("note") or "",
    }


def _sort_rows(rows: list, limit: int) -> list:
    priced = sorted((r for r in rows if r["price"] is not None),
                    key=lambda r: r["price"], reverse=True)
    unpriced = [r for r in rows if r["price"] is None]
    return (priced + unpriced)[:max(1, int(limit or DEFAULT_LIMIT))]


def rows(report: dict, lookup=None, limit: int = DEFAULT_LIMIT) -> list:
    """The report's cards as listing rows, priced ones first, most valuable first."""
    refs = _refs_by_key(report)
    made = []
    for row in (report or {}).get("cards") or []:
        ref = refs.get((str(row.get("game") or ""), str(row.get("number") or "")))
        made.append(_listing_row(row, ref, price_for(row, ref, lookup)))
    return _sort_rows(made, limit)


def sheet(report: dict, lookup=None, limit: int = DEFAULT_LIMIT) -> dict:
    """The whole listing sheet for one day, ready to show or write as CSV."""
    made = rows(report, lookup=lookup, limit=limit)
    priced = [item for item in made if item["price"] is not None]
    return {
        "date": (report or {}).get("date") or "",
        "scale": (report or {}).get("scale") or "bgs",
        "count": len(made),
        "priced": len(priced),
        "total": round(sum(item["price"] for item in priced), 2),
        "cards": made,
        "note": SHEET_NOTE,
    }


def _csv_cell(item: dict, field: str):
    value = item.get(field)
    if value is None:
        return ""
    if field == "price":
        return _money(value)
    return value


def csv_text(made: dict) -> str:
    """The sheet as CSV; the description is the last column."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")
    header = tuple(field.replace("_", " ").title() for field in CSV_FIELDS) + ("Description",)
    writer.writerow(header)
    for item in (made or {}).get("cards") or []:
        writer.writerow(tuple(_csv_cell(item, field) for field in CSV_FIELDS)
                        + (item.get("description") or "",))
    return buffer.getvalue()
