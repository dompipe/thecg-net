"""Refresh Sports Card Pro wanted prices through Groq browser search.

The cron job /etc/cron.d/thecg-wanted-prices runs this every Sunday:

    cd /var/www/thecg.net && .venv/bin/python tools/wanted_prices.py

Only Groq reads Sports Card Pro. Without GROQ_API_KEY the run changes no
saved price guides. Use ``--force`` to refresh cards even when fresh.
"""

from __future__ import annotations

import sys
import time
from datetime import datetime, timezone
import os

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

from grader import card_prices, wanted  # noqa: E402

FRESH_DAYS = 7


def _fresh(row: dict, now=None) -> bool:
    guide = row.get("price_guide")
    if not isinstance(guide, dict):
        return False
    stamp = str(guide.get("updated") or "")
    if not stamp:
        return False
    try:
        when = datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return False
    current = now if now is not None else time.time()
    if isinstance(current, datetime):
        current = current.timestamp()
    return (current - when.timestamp()) < FRESH_DAYS * 86400


def refresh(force: bool = False, now=None, sleep: float = 0.0) -> dict:
    """Read Sports Card Pro prices for wanted cards that need a fresh guide."""
    result = {"read": 0, "priced": 0, "skipped": 0, "without_number": 0}
    for user_key, row in wanted.price_rows():
        card = {
            "name": row.get("name") or "", "number": row.get("number") or "",
            "year": row.get("year") or "", "set": row.get("set") or "",
        }
        if not card["name"] or not card["number"]:
            result["without_number"] += 1
            continue
        if not force and _fresh(row, now=now):
            result["skipped"] += 1
            continue
        guide = card_prices.wanted_price_guide(card)
        if not (guide.get("prices") or guide.get("url")):
            continue
        if wanted.set_price_guide(user_key, str(row.get("id") or ""), guide):
            result["read"] += 1
            if guide.get("prices"):
                result["priced"] += 1
        if sleep:
            time.sleep(sleep)
    return result


def main(argv=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    force = "--force" in args
    result = refresh(force=force)
    print("wanted prices: %d card(s) read, %d with prices, %d fresh, "
          "%d without card number" % (result["read"], result["priced"],
                                      result["skipped"], result["without_number"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
