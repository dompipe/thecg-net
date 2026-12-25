"""Hourly entry point: send due every-3rd-day grading reminders.

The cron job /etc/cron.d/thecg-member-notify runs this every hour:

    cd /var/www/thecg.net && .venv/bin/python tools/member_notify.py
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

from grader import member_notify  # noqa: E402


def main(argv=None) -> int:
    sent = member_notify.run_reminders()
    print("member notify: %d reminder(s) sent" % sent)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
