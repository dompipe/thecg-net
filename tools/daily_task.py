"""The 02:00 entry point: the daily ten, with its output written to a log.

The Windows task runs this with `pythonw.exe`, which has no console. A console
that a task opens can be closed by the system, and the run then dies with
0xC000013A before it writes anything; a process without a console cannot lose one.
The work is exactly `daily_tens.main()`, the same call `py -3 tools/daily_tens.py`
makes by hand.

    pythonw.exe tools/daily_task.py
"""

from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

import daily_tens  # noqa: E402


def main() -> int:
    logs = ROOT / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    with open(logs / "daily.log", "a", encoding="utf-8") as log:
        log.write("\n--- %s ---\n" % dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        saved = sys.stdout, sys.stderr
        sys.stdout = sys.stderr = log
        try:
            return int(daily_tens.main([]))
        except SystemExit as stop:
            return int(stop.code or 0)
        finally:
            log.flush()
            sys.stdout, sys.stderr = saved


if __name__ == "__main__":
    raise SystemExit(main())
