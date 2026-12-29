"""Hourly entry point: release held PayPal funds after the 3-day wait.

The cron job /etc/cron.d/thecg-release-sales runs this every hour:

    cd /var/www/thecg.net && .venv/bin/python tools/release_sales.py
"""

from __future__ import annotations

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

from grader import escrow  # noqa: E402


def main(argv=None) -> int:
    outcome = escrow.release_due()
    released = outcome.get("released") or []
    failed = outcome.get("failed") or []
    print("release sales: %d released, %d failed" % (len(released), len(failed)))
    for order_id, message in failed:
        print("release failed for %s: %s" % (order_id, message))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
