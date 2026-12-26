"""Tests for Detroit time display and the Detroit day key."""

import os
import sys
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from grader import clock  # noqa: E402


class DetroitClockTests(unittest.TestCase):
    def test_detroit_time_is_utc_minus_5_in_winter_and_minus_4_in_summer(self):
        winter = datetime(2026, 12, 26, 15, 30, tzinfo=timezone.utc)
        summer = datetime(2026, 7, 26, 15, 30, tzinfo=timezone.utc)
        self.assertEqual(clock.text(winter), "2026-12-26 10:30")
        self.assertEqual(clock.text(summer), "2026-07-26 11:30")
        self.assertEqual(clock.text("2026-12-26T03:00:00Z"), "2026-12-25 22:00")

    def test_day_key_uses_detroit_midnight(self):
        before = datetime(2026, 12, 10, 4, 59, tzinfo=timezone.utc)
        after = datetime(2026, 12, 10, 5, 0, tzinfo=timezone.utc)
        self.assertEqual(clock.day(before), "2026-12-09")
        self.assertEqual(clock.day(after), "2026-12-10")
        self.assertEqual(clock.date(before), "2026-12-09")
        self.assertEqual(clock.date(""), "")


if __name__ == "__main__":
    unittest.main()
