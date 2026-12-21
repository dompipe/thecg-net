"""Write the daily ten as an eBay listing sheet.

The sheet is what a seller copies into eBay: one title, one condition, one price
and the item specifics for each card, most valuable first. It is written beside
the daily report, `calibration/ebay/<date>.json` and `.csv`, and the app shows
the newest one at /daily/ebay.

Run it after the daily run, or on a report of any day:

    py -3 tools/ebay_sheet.py
    py -3 tools/ebay_sheet.py --date 2026-12-10
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from grader import ebay, market  # noqa: E402


def report_for(day: str | None, folder: Path) -> dict:
    """The report of that day, or the newest one there is."""
    if day:
        path = folder / ("%s.json" % day)
        if not path.is_file():
            raise SystemExit("no daily report for %s in %s" % (day, folder))
        with path.open(encoding="utf-8") as fh:
            return json.load(fh)
    names = sorted(path for path in folder.glob("*.json")) if folder.is_dir() else []
    for path in reversed(names):
        try:
            with path.open(encoding="utf-8") as fh:
                report = json.load(fh)
        except (OSError, ValueError):
            continue
        if isinstance(report, dict):
            return report
    raise SystemExit("no daily report in %s: run py -3 tools/daily_tens.py first" % folder)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Write the daily ten as an eBay listing sheet.")
    ap.add_argument("--date", help="the day to list, as YYYY-MM-DD (default: the newest report)")
    ap.add_argument("--no-market", action="store_true",
                    help="use only the prices the daily run already read, and ask CardSight for none")
    ap.add_argument("--root", help="the calibration folder to read and write (default: calibration/)")
    args = ap.parse_args(argv)

    root = Path(args.root) if args.root else ROOT / "calibration"
    report = report_for(args.date, root / "daily")
    made = ebay.sheet(report, lookup=None if args.no_market else market.market)

    out = root / "ebay"
    out.mkdir(parents=True, exist_ok=True)
    day = made.get("date") or "sheet"
    (out / ("%s.json" % day)).write_text(json.dumps(made, indent=2, ensure_ascii=False),
                                         encoding="utf-8")
    (out / ("%s.csv" % day)).write_text(ebay.csv_text(made), encoding="utf-8")

    print("ebay sheet for %s: %d cards, %d priced, $%.2f in all"
          % (day, made["count"], made["priced"], made["total"]))
    for item in made["cards"]:
        price = "no price" if item["price"] is None else "$%.2f %s" % (item["price"], item["price_basis"])
        print("  %-8s %-64s %s" % (item["grade_text"] or "-", item["title"][:64], price))
    for item in made["cards"]:
        if item["price"] is None and item["price_note"]:
            print("  %s #%s: %s" % (item["game"], item["number"], item["price_note"]))
    print("written: %s and %s" % (out / ("%s.json" % day), out / ("%s.csv" % day)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
