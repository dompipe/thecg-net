"""Every-3-hours entry point: tell the owners about new signed-in accounts.

The cron job /etc/cron.d/thecg-user-counts runs this every 3 hours:

    cd /var/www/thecg.net && .venv/bin/python tools/user_counts_notify.py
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

from grader import notify  # noqa: E402


def main(argv=None) -> int:
    result = notify.run_new_user_notify()
    if result["count"]:
        print("new users: %d new, %d total, sent=%s"
              % (result["count"], result["total"], result["sent"]))
    else:
        print("new users: 0 new, %d total, no notification" % result["total"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
