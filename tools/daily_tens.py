"""Ten cards a day, graded, with one reference ten for each game.

The timer deploy/thecg-tens.timer runs this at 02:00 every day. It grades the ten
sample cards listed in samples/samples.json - three Pokémon, three Magic and four
sports - with the same pipeline the site uses. One card of each game is the
reference ten: a clean card, which must measure 10/10 in every subgrade. When it
does not, the report names the subgrade that fell short.

A card that measures below 10 is then read on CardSight, and the grades CardSight
reports for it, with the price of each grade, are kept in the report beside the
measurement. That is the reference for the lower end of the scale. The card is
also compared with pictures of the same card in a lower grade, found by a picture
search and measured by the same wear scale, so the low end is checked against real
cards and not only against CardSight's list of grades. No picture is saved.

The run writes calibration/daily/<date>.json and prints one line per card. It
does not change the grading profile: a profile is fitted from cards with a known
grade, by tools/calibrate.py.
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import json
import os
import random
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from grader import identify, imaging, market, photo_refs, pipeline  # noqa: E402

GAMES = ("pokemon", "magic", "sports")
# The ten a day: three Pokémon, three Magic and four sports.
SPLIT = {"pokemon": 3, "magic": 3, "sports": 4}
SAMPLE_FOLDER = ROOT / "samples"
SAMPLE_FILE = SAMPLE_FOLDER / "samples.json"
# CardSight reads at most this many cards a day here, one read each.
MARKET_LIMIT = 10
# Picture searches one run, and the pictures measured for one search. The free
# part of a picture search is 100 queries a day, so a run stays far inside it.
PHOTO_LIMIT = 12
PHOTO_TAKE = 3
# Two wear readings closer than this are the same wear, not a better copy.
WEAR_TOLERANCE = 0.05


def _out_root(root: str | None = None) -> Path:
    return Path(root) if root else ROOT / "calibration"


def samples(folder: Path | None = None) -> list:
    """The ten sample cards, in the order they were listed."""
    folder = Path(folder) if folder else SAMPLE_FOLDER
    rows = json.loads((folder / "samples.json").read_text(encoding="utf-8"))
    out = []
    for row in rows:
        card = dict(row)
        card["game"] = str(card.get("game") or "").strip()
        if card["game"] not in GAMES:
            continue
        card["path"] = str(folder / str(card.get("file") or ""))
        card["reference_ten"] = bool(card.get("reference_ten"))
        out.append(card)
    return out


def pick(entries: list, seed: int = 0, split: dict | None = None) -> list:
    """The day's ten: a random draw of three Pokémon, three Magic and four sports.

    The pool is every sample photo, so a day's ten are drawn at random from it, and
    one date always draws the same ten. A game's reference ten is always drawn,
    because it is the daily check on the grader, and it is the only card of that
    game marked as the reference. When a game has fewer photos than its share, all
    of them are drawn.
    """
    split = dict(split or SPLIT)
    rng = random.Random(seed)
    cards = [dict(card) for card in entries]
    drawn = []
    for game in GAMES:
        mine = [i for i, card in enumerate(cards) if card["game"] == game]
        if not mine:
            continue
        ten = [i for i in mine if cards[i].get("reference_ten")][:1]
        rest = [i for i in mine if i not in ten]
        rng.shuffle(rest)
        want = max(int(split.get(game, len(mine))), len(ten))
        drawn.extend(sorted(ten + rest[:want - len(ten)]))
    marked = {}
    for i in drawn:
        game = cards[i]["game"]
        if cards[i].get("reference_ten") and game not in marked:
            marked[game] = i
    out = []
    for i in drawn:
        card = cards[i]
        card["reference_ten"] = marked.get(card["game"]) == i
        out.append(card)
    return out


def mark_reference_tens(cards: list) -> list:
    """The card of each game that is that game's reference ten."""
    return [card for card in cards if card.get("reference_ten")]


def framed(raw: bytes, pad_pct: float = 0.06, value: int = 255) -> bytes:
    """The card on a plain white mat.

    A sample image is the card alone. With no mat around it the outline is the
    image edge, and the wear stage reads the printed border as damage, so a mint
    card came out at 1.5. A plain mat gives the card an outside, exactly as a
    photo of a card on a desk does.
    """
    rgb = imaging.decode_image(raw)
    pad = int(round(min(rgb.shape[:2]) * pad_pct))
    if pad < 8:
        return raw
    wide = np.pad(rgb, ((pad, pad), (pad, pad), (0, 0)), mode="constant", constant_values=value)
    url = imaging.png_data_url(wide.astype(np.uint8))
    return base64.b64decode(url.split(",", 1)[1])


def _worst(items: dict) -> float:
    return max((float(v.get("severity", 0.0)) for v in (items or {}).values() if isinstance(v, dict)),
               default=0.0)


def _graded(raw: bytes, game: str, scale: str = "bgs", card: dict | None = None) -> dict:
    """One photo, measured and graded exactly as the site grades a photo.

    `card` names the set and number, so the set's printed border from borders.csv
    places the centering frame.
    """
    named = None
    if card:
        named = {"game": game, "set": card.get("set") or "",
                 "number": str(card.get("number") or "")}
    found = pipeline.analyse_photo(raw, side="front", game=game, card=named)
    request = {"game": game, "scale": scale, "sides": {"front": {
        "metrics": found["metrics"],
        "frame": found["frame"],
        "rect": found.get("rect"),
        "measurable": found.get("measurable", True),
        "outline_reliable": found.get("outline_reliable", True),
        "centering_measured": found.get("centering_measured", True),
        "centering_reference": found.get("centering_reference"),
    }}}
    graded = pipeline.grade_request(request)
    combined = graded.get("combined") or {}
    metrics = found.get("metrics") or {}
    front = (graded.get("sides") or {}).get("front") or {}
    return {
        "grade": combined.get("grade"),
        "subgrades": combined.get("subgrades") or {},
        "severity": {
            "corners": round(_worst(metrics.get("corners") or {}), 3),
            "edges": round(_worst(metrics.get("edges") or {}), 3),
            "surface": round(float((metrics.get("surface") or {}).get("severity", 0.0)), 3),
            "centering": round(abs(float((front.get("centering") or {}).get("deviation", 0.0))), 3),
        },
        "measurable": bool(found.get("measurable", True)),
        "needs_review": bool(front.get("needs_review", False)),
    }


def grade_path(path: str, game: str, scale: str = "bgs", card: dict | None = None) -> dict:
    """One sample image on its white mat, measured and graded as the site does."""
    with open(path, "rb") as fh:
        raw = fh.read()
    return _graded(framed(raw), game, scale, card)


def ten_verdicts(rows: list) -> list:
    """Each game's reference ten: did it measure 10, and what fell short."""
    out = []
    for row in rows:
        if not row.get("reference_ten"):
            continue
        subgrades = row.get("subgrades") or {}
        short = {k: v for k, v in subgrades.items() if v is not None and float(v) < 10.0}
        out.append({"game": row["game"], "number": row["number"], "set": row.get("set"),
                    "grade": row.get("grade"), "short": short,
                    "perfect": row.get("grade") is not None and float(row["grade"]) == 10.0})
    return out


def cardsight_refs(rows: list, key: str | None = None, limit: int = MARKET_LIMIT) -> list:
    """CardSight's own grades for each card below ten - the lower-end reference.

    A card that measured below 10 is read on CardSight, and the grades it reports
    for that card are kept with their price. A read that fails is written down
    with its reason; it never stops the run.
    """
    out = []
    for row in rows:
        if len(out) >= limit:
            break
        grade = row.get("grade")
        if grade is None or float(grade) >= 10.0:
            continue
        card = {"set": row.get("set") or "", "number": str(row.get("number") or ""),
                "year": str(row.get("year") or "")}
        item = {"game": row["game"], "number": row["number"], "measured": grade}
        try:
            found = market.market(card, key=key)
        except market.MarketError as exc:
            item["note"] = str(exc)
            out.append(item)
            continue
        card_info = found.get("card") or {}
        counted = found.get("population") or {}
        companies = counted.get("companies") or {}

        def in_grade(company, grade):
            """How many of this card CardSight has seen in that grade."""
            for name, grades in companies.items():
                if str(name).strip().lower() == str(company).strip().lower():
                    return grades.get(str(grade).strip())
            return None

        item["cardsight"] = {
            "name": card_info.get("name") or "",
            "release": card_info.get("release") or "",
            "year": card_info.get("year") or "",
            # A zero here means CardSight lists no graded population, not that no
            # copy was ever graded, so it is left empty instead of saying zero.
            "population": int(counted.get("total") or 0) or None,
            "grades": [{"company": g.get("company"), "grade": g.get("grade"),
                        "price": g.get("price"), "basis": g.get("basis"),
                        "population": in_grade(g.get("company"), g.get("grade"))}
                       for g in (found.get("grades") or [])],
        }
        out.append(item)
    return out


def _wear(severity: dict) -> float:
    """One number for the wear of a card: the mean of corners, edges and surface.

    The centering is graded apart, so it is not part of this number.
    """
    values = [float((severity or {}).get(key) or 0.0) for key in ("corners", "edges", "surface")]
    return round(sum(values) / len(values), 3)


def nearest_grade(grades: list, ours: float) -> dict | None:
    """The grade CardSight lists that is nearest to the measurement, below it first.

    The pictures of a copy in that grade are the ones this card is set against.
    """
    listed = []
    for item in grades or []:
        if not isinstance(item, dict):
            continue
        try:
            listed.append((float(item.get("grade")), item))
        except (TypeError, ValueError):
            continue
    if not listed:
        return None
    below = [pair for pair in listed if pair[0] <= float(ours)]
    return min(below or listed, key=lambda pair: abs(pair[0] - float(ours)))[1]


def _wears(pictures: list, take: int, download, measure, game: str) -> list:
    """The wear of each picture that could be measured, worst reading first."""
    wears = []
    for picture in (pictures or [])[:take]:
        try:
            wear = _wear(measure(download(picture.get("url") or ""), game).get("severity") or {})
        except (photo_refs.PhotoRefsError, ValueError, OSError):
            continue
        wears.append(wear)
    wears.sort()
    return wears


def reference_check(rows: list, refs: list, limit: int = PHOTO_LIMIT,
                    take: int = PHOTO_TAKE, search=None, download=None,
                    measure=None) -> list:
    """How each card below ten stands against pictures of it in a lower grade.

    One picture search for each card, up to `take` pictures measured with the same
    wear scale, and the card's own wear set against the middle of theirs. A search
    that fails is a note, and the run goes on.
    """
    search = search or photo_refs.photos
    download = download or photo_refs.image_bytes
    measure = measure or _graded
    named = {}
    for ref in refs or []:
        named[(ref.get("game"), str(ref.get("number")))] = ref.get("cardsight") or {}
    out = []
    for row in rows:
        if len(out) >= limit:
            break
        grade = row.get("grade")
        if grade is None or float(grade) >= 10.0:
            continue
        found = named.get((row.get("game"), str(row.get("number")))) or {}
        against = nearest_grade(found.get("grades"), float(grade))
        card = {"name": found.get("name") or "",
                "set": found.get("set") or row.get("set") or "",
                "release": found.get("release") or "",
                "number": row.get("number") or "",
                "year": found.get("year") or row.get("year") or ""}
        query = photo_refs.query_of(card, against)
        item = {"game": row["game"], "number": row["number"], "measured": grade,
                "query": query, "photos": 0}
        try:
            pictures = search(query, take)
        except photo_refs.PhotoRefsError as exc:
            item["note"] = str(exc)
            out.append(item)
            continue
        wears = _wears(pictures, take, download, measure, row["game"])
        if not wears:
            item["note"] = "no picture of this card could be measured"
            out.append(item)
            continue
        middle = wears[len(wears) // 2]
        here = _wear(row.get("severity") or {})
        item["photos"] = len(wears)
        item["against"] = {"company": (against or {}).get("company"),
                           "grade": (against or {}).get("grade"),
                           "wear": middle, "wear_here": here}
        if here > middle + WEAR_TOLERANCE:
            item["reads"] = "worse"
        elif here < middle - WEAR_TOLERANCE:
            item["reads"] = "better"
        else:
            item["reads"] = "same"
        out.append(item)
    return out


def _low_grade(grades: list, fallback: str = "7") -> str:
    """The lower grade whose pictures show the bottom end of the scale.

    The grade nearest a 7 is used: it is a grade both a graded card and a picture
    of one are common at, so the bottom end is a real reading and not one heavy
    wear the measuring cannot tell apart from a damaged card.
    """
    listed = []
    for item in grades or []:
        if not isinstance(item, dict):
            continue
        try:
            value = float(item.get("grade"))
        except (TypeError, ValueError):
            continue
        if value < 10.0:
            listed.append((value, item))
    if not listed:
        return str(fallback)
    return str(min(listed, key=lambda pair: abs(pair[0] - 7.0))[1].get("grade"))


def photo_anchors(rows: list, refs: list, search=None, download=None, measure=None,
                  take: int = PHOTO_TAKE, fallback_grade: str = "7") -> dict:
    """The two ends of each game's scale, read from pictures of its ten card.

    The ten card of a game is the card the scale is held against. Pictures of the
    same card in a high grade and in a lower grade give the ends: the wear of the
    high copies is the 10, and the wear of the lower copies is the grade printed on
    their labels. A game whose two ends were not both measured has no entry with
    both `wear` values, so `calibrated_grade` refuses it and the stock scale is
    used - a scale that was not measured is never invented.
    """
    search = search or photo_refs.photos
    download = download or photo_refs.image_bytes
    measure = measure or _graded
    named = {}
    for ref in refs or []:
        named[(ref.get("game"), str(ref.get("number")))] = ref.get("cardsight") or {}
    out = {}
    for row in rows:
        if not row.get("reference_ten") or row.get("grade") is None:
            continue
        game = row["game"]
        found = named.get((game, str(row.get("number")))) or {}
        card = {"name": found.get("name") or "", "set": row.get("set") or "",
                "release": found.get("release") or "",
                "number": row.get("number") or "",
                "year": found.get("year") or row.get("year") or ""}
        low = _low_grade(found.get("grades"), fallback_grade)
        ends = {"grade": low}
        for end, grade in (("high", {"company": "BGS", "grade": "10"}),
                           ("low", {"company": "BGS", "grade": low})):
            query = photo_refs.query_of(card, grade)
            item = {"query": query, "photos": 0, "grade": grade["grade"]}
            try:
                pictures = search(query, take)
            except photo_refs.PhotoRefsError as exc:
                item["note"] = str(exc)
                ends[end] = item
                continue
            wears = _wears(pictures, take, download, measure, game)
            if not wears:
                item["note"] = "no picture of this card could be measured"
            else:
                item["photos"] = len(wears)
                item["wear"] = wears[len(wears) // 2]
            ends[end] = item
        out[game] = ends
    return out


def calibrated_grade(wear: float, anchors: dict | None) -> float | None:
    """A wear reading placed between the two ends of its game's scale.

    None when the two ends are missing or the wrong way round. The grade is kept to
    the half point the scale is printed in, and never above 10 or below 1.
    """
    if not isinstance(anchors, dict):
        return None
    high = anchors.get("high") or {}
    low = anchors.get("low") or {}
    if high.get("wear") is None or low.get("wear") is None:
        return None
    try:
        top_wear = float(high["wear"])
        bottom_wear = float(low["wear"])
        bottom_grade = float(low.get("grade") or anchors.get("grade") or 7.0)
    except (TypeError, ValueError):
        return None
    if bottom_wear <= top_wear or bottom_grade >= 10.0:
        return None
    where = (float(wear) - top_wear) / (bottom_wear - top_wear)
    where = min(1.0, max(0.0, where))
    grade = 10.0 - where * (10.0 - bottom_grade)
    return round(min(10.0, max(1.0, grade)) * 2) / 2.0


def run(day: dt.date | None = None, count: int | None = None, seed: int | None = None,
        root: str | None = None, with_market: bool = True, scale: str = "bgs",
        folder: Path | None = None, with_photos: bool = True) -> dict:
    """One day's ten cards, graded, and the report they make."""
    day = day or dt.date.today()
    rows = []
    if seed is None:
        # The date draws the ten, so a day can be graded again and give the same ten.
        seed = int(day.strftime("%Y%m%d"))
    for card in pick(samples(folder), seed=seed):
        row = dict(card)
        row.pop("path", None)
        path = card.get("path") or ""
        if not path or not os.path.isfile(path):
            row["note"] = "the sample photo is missing from samples/"
            rows.append(row)
            continue
        row["file"] = os.path.basename(path)
        try:
            row.update(grade_path(path, card["game"], scale, card))
        except (ValueError, OSError) as exc:
            row["note"] = "the image could not be measured: %s" % exc
        rows.append(row)
    if count:
        rows = rows[:count]

    refs = []
    if with_market:
        refs = cardsight_refs(rows, key=identify.api_key() or None)

    photo_rows = []
    photo_note = ""
    if with_photos:
        if photo_refs.provider():
            photo_rows = reference_check(rows, refs)
        else:
            photo_note = ("no picture search key: set %s and %s, or %s, and a low card "
                          "is set against pictures of it in a lower grade"
                          % (photo_refs.GOOGLE_KEY, photo_refs.GOOGLE_CX, photo_refs.BRAVE_KEY))

    anchors = {}
    anchors_note = ""
    if with_photos:
        if photo_refs.provider():
            anchors = photo_anchors(rows, refs)
            if not any((a.get("high") or {}).get("wear") is not None
                       and (a.get("low") or {}).get("wear") is not None
                       for a in anchors.values()):
                anchors_note = ("no game gave both ends of the scale from pictures, so "
                                "every card is graded on the stock scale")
            for row in rows:
                if row.get("reference_ten") or row.get("grade") is None:
                    continue
                placed = calibrated_grade(_wear(row.get("severity") or {}),
                                          anchors.get(row["game"]))
                if placed is None:
                    continue
                row["measured_grade"] = row["grade"]
                row["grade"] = placed
        else:
            anchors_note = photo_note

    report = {
        "date": day.isoformat(),
        "scale": scale,
        "count": len(rows),
        "split": {game: len([r for r in rows if r["game"] == game]) for game in GAMES},
        "reference_tens": [{"game": t["game"], "number": t["number"], "set": t.get("set")}
                           for t in mark_reference_tens(rows)],
        "tens": ten_verdicts(rows),
        "cards": rows,
        "cardsight": refs,
        "photo_refs": photo_rows,
        "photo_refs_note": photo_note,
        "anchors": anchors,
        "anchors_note": anchors_note,
        "note": "The ten sample cards are graded every day. One of each game is the "
                "reference ten: a clean card, which must measure 10 in every subgrade. A "
                "card below 10 is read on CardSight, and its grades are kept as the "
                "lower-end reference. It is also set against pictures of the same card in "
                "a lower grade, measured by the same wear scale, so the low end is "
                "checked against real cards. No picture is saved. The run does not change "
                "the grading profile; that is fitted by tools/calibrate.py.",
    }
    out = _out_root(root) / "daily"
    out.mkdir(parents=True, exist_ok=True)
    target = out / ("%s.json" % day.isoformat())
    target.write_text(json.dumps(report, indent=2), encoding="utf-8")
    report["report"] = str(target)
    return report


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Grade the ten sample cards, one reference ten per game.")
    ap.add_argument("--date", help="the day to report, as YYYY-MM-DD (default: today)")
    ap.add_argument("--scale", default="bgs", choices=("bgs", "psa"))
    ap.add_argument("--no-market", action="store_true",
                    help="do not read the cards below ten on CardSight")
    ap.add_argument("--no-photos", action="store_true",
                    help="do not compare a low card with pictures of it in a lower grade")
    args = ap.parse_args(argv)

    day = dt.date.fromisoformat(args.date) if args.date else None
    report = run(day=day, with_market=not args.no_market, scale=args.scale,
                 with_photos=not args.no_photos)
    print("daily tens for %s: %d cards, %s" % (
        report["date"], report["count"],
        ", ".join("%s %d" % (game, report["split"][game]) for game in GAMES)))
    for row in report["cards"]:
        label = "reference ten" if row.get("reference_ten") else ""
        grade = row.get("grade")
        shown = "not measured" if grade is None else ("%.1f" % float(grade)).rstrip("0").rstrip(".")
        # The card type is spelled out on the line that carries the overall
        # grade: 'magic' and 'sports' are not what a reader calls the card.
        print("  %-22s #%-5s %-22s grade %-4s %s" % (
            pipeline.TCG_GAMES.get(row["game"], row["game"]), row["number"],
            (row.get("set") or "")[:22], shown, row.get("note") or label))
    for ten in report["tens"]:
        state = "10/10" if ten["perfect"] else "short: %s" % ", ".join(
            "%s %s" % (k, ("%.1f" % float(v)).rstrip("0").rstrip("."))
            for k, v in sorted(ten["short"].items()))
        print("  ten (%s) #%s: %s" % (
            pipeline.TCG_GAMES.get(ten["game"], ten["game"]), ten["number"], state))
    for ref in report["cardsight"]:
        seen = ref.get("cardsight") or {}
        print("  cardsight (%s) #%s: %s" % (
            ref["game"], ref["number"],
            ref.get("note") or "%d grades, population %s" % (
                len(seen.get("grades") or []),
                seen.get("population") or "not listed")))
    for game, ends in (report.get("anchors") or {}).items():
        high = ends.get("high") or {}
        low = ends.get("low") or {}
        print("  scale (%s): 10 wears %s, %s wears %s" % (
            pipeline.TCG_GAMES.get(game, game),
            "not measured" if high.get("wear") is None else "%.3f (%d photos)" % (
                float(high["wear"]), int(high.get("photos") or 0)),
            low.get("grade") or "7",
            "not measured" if low.get("wear") is None else "%.3f (%d photos)" % (
                float(low["wear"]), int(low.get("photos") or 0))))
        for end in (high, low):
            if end.get("note"):
                print("    %s" % end["note"])
    if report.get("anchors_note"):
        print("  scale: %s" % report["anchors_note"])
    for ref in report["photo_refs"]:
        against = ref.get("against") or {}
        label = "%s %s" % (against.get("company") or "", against.get("grade") or "")
        print("  picture (%s) #%s: %s" % (
            ref["game"], ref["number"],
            ref.get("note") or "measured %.2f, %d photos of %s measured in %.2f: this copy wears %s" % (
                float(ref["measured"]), ref["photos"], label.strip() or "that grade",
                float(against.get("wear") or 0.0), ref.get("reads") or "?")))
    if report.get("photo_refs_note"):
        print("  picture search: %s" % report["photo_refs_note"])
    print("report: %s" % report["report"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
