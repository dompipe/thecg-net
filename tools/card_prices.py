"""Hourly market prices for cards for sale, from Sports Card Pro.

The cron job /etc/cron.d/thecg-card-prices runs this every hour:

    cd /var/www/thecg.net && .venv/bin/python tools/card_prices.py

It takes every card for sale on the site with a grade of 6 or higher, reads
the Sports Card Pro card page for it, and saves the price for the card's grade
in data/prices/latest.json. The CG Store shows that price on the site.
"""

from __future__ import annotations

import argparse
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from grader import card_prices  # noqa: E402


def _grade_text(value) -> str:
    if value is None:
        return "?"
    return ("%.1f" % float(value)).rstrip("0").rstrip(".")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Read Sports Card Pro prices for cards for sale.")
    parser.add_argument("--limit", type=int, default=0,
                        help="check at most this many cards (0 means all)")
    args = parser.parse_args(argv)

    cards = card_prices.for_sale_cards()
    if args.limit and args.limit > 0:
        cards = cards[:args.limit]
    result = card_prices.update(cards=cards)
    print("card prices %s: %d card(s), source %s" % (
        result["updated"], len(result["results"]), card_prices.SOURCE_NAME))
    for card, record in result["results"]:
        label = "%s #%s %s" % (card.get("name") or "", card.get("number") or "",
                               _grade_text(card.get("grade")))
        if record.get("price") is not None:
            print("  %s: %s %s = $%.2f (%s)" % (
                card_prices.SOURCE_NAME, label, record.get("grade_label") or "",
                record["price"], record.get("url") or ""))
        else:
            print("  %s: no price - %s" % (label, record.get("note") or "unknown reason"))
    print("store: %s" % result["path"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
