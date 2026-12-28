"""Weekly full scrub of card prices and pictures, from Groq and Sports Card Pro.

The cron job /etc/cron.d/thecg-card-prices runs this every Sunday at 03:30,
and a card is also checked as soon as it is saved or put up for sale:

    cd /var/www/thecg.net && .venv/bin/python tools/card_prices.py

The weekly scrub takes every card for sale on the site with a grade of 6 or
higher, one card every 10 seconds. Groq finds the price for the card's grade
when GROQ_API_KEY is set; Sports Card Pro is the fallback. It reads the Sports
Card Pro card page and saves the price in data/prices/latest.json. It always
double-checks the card details. It compares the card picture with the Sports
Card Pro picture only when that picture has not already looked right this week;
a save always compares the picture again. A mismatch is sent up to the owners
and saved in data/prices/checks.json.
"""

from __future__ import annotations

import argparse
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def _load_env_file() -> str:
    """Load site.env (beside app.py or in deploy/) without overriding env vars."""
    for path in (os.path.join(ROOT, "site.env"), os.path.join(ROOT, "deploy", "site.env")):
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

from grader import card_prices  # noqa: E402


def _grade_text(value) -> str:
    if value is None:
        return "?"
    return ("%.1f" % float(value)).rstrip("0").rstrip(".")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Read card prices for cards for sale.")
    parser.add_argument("--limit", type=int, default=0,
                        help="check at most this many cards (0 means all)")
    parser.add_argument("--delay", type=float, default=card_prices.SCRUB_DELAY_SECONDS,
                        help="seconds to wait between cards (default: 10)")
    args = parser.parse_args(argv)

    rows = card_prices.for_sale_rows()
    if args.limit and args.limit > 0:
        rows = rows[:args.limit]
    if args.delay > 0 and len(rows) > 1:
        print("weekly scrub: %d cards, one card every %g seconds" % (len(rows), args.delay))
    result = card_prices.update(rows=rows, reuse_look=True, delay=args.delay)
    source = (card_prices.GROQ_SOURCE_NAME if card_prices.groq_configured()
              else card_prices.SOURCE_NAME)
    print("card prices %s: %d card(s), source %s" % (
        result["updated"], len(result["results"]), source))
    for card, record in result["results"]:
        label = "%s #%s %s" % (card.get("name") or "", card.get("number") or "",
                               _grade_text(card.get("grade")))
        if record.get("price") is not None:
            print("  %s: %s %s = $%.2f (%s)" % (
                record.get("source") or card_prices.SOURCE_NAME, label,
                record.get("grade_label") or "", record["price"],
                record.get("url") or ""))
        else:
            print("  %s: no price - %s" % (label, record.get("note") or "unknown reason"))
        if record.get("flags"):
            print("  %s: CHECK SENT UP - %s" % (label, "; ".join(record["flags"])))
        else:
            info = record.get("info") or {}
            look = record.get("look") or {}
            look_text = ("picture already right this week" if look.get("reused")
                         else (look.get("note") or ("ok" if look.get("ok") else "mismatch")))
            print("  %s: checks: info %s, look %s" % (
                label,
                "ok" if info.get("ok") else "mismatch",
                look_text))
    print("store: %s" % result["path"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
