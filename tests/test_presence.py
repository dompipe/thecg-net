"""Tests for live user counts that stay across a server restart."""

import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from grader import presence  # noqa: E402


class PresenceRestartTests(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        old = os.environ.get("CARDER_DATA")
        os.environ["CARDER_DATA"] = self._temp.name
        self.addCleanup(self._restore, old)
        presence._SALTS.clear()
        self.addCleanup(presence._SALTS.clear)
        self.t0 = datetime(2026, 12, 20, 12, 2, tzinfo=timezone.utc)

    @staticmethod
    def _restore(old):
        if old is None:
            os.environ.pop("CARDER_DATA", None)
        else:
            os.environ["CARDER_DATA"] = old

    @staticmethod
    def _restart():
        """Forget the process memory as a server restart does."""
        presence._SALTS.clear()

    @staticmethod
    def _slot_users(stats):
        return stats["slots"][-1]["users"]

    @staticmethod
    def _hour_users(stats):
        return stats["hours"][-1]["users"]

    def test_restart_keeps_the_live_user_counts(self):
        presence.record("u1", "1.2.3.4", "TestBrowser", now=self.t0)
        before = presence.summary(now=self.t0 + timedelta(seconds=30))
        self.assertEqual(before["concurrent"], 1)
        self.assertEqual(before["last_hour"], 1)
        self.assertEqual(self._slot_users(before), 1)
        self.assertEqual(self._hour_users(before), 1)

        self._restart()
        after = presence.summary(now=self.t0 + timedelta(minutes=2))
        self.assertEqual(after["concurrent"], 1)
        self.assertEqual(after["last_hour"], 1)
        self.assertEqual(self._slot_users(after), 1)
        self.assertEqual(self._hour_users(after), 1)

    def test_returning_visitor_is_not_counted_twice_after_restart(self):
        presence.record(None, "1.2.3.4", "TestBrowser", now=self.t0)
        self._restart()
        presence.record(None, "1.2.3.4", "TestBrowser", now=self.t0 + timedelta(minutes=1))
        stats = presence.summary(now=self.t0 + timedelta(minutes=1))
        self.assertEqual(stats["concurrent"], 1)
        self.assertEqual(self._slot_users(stats), 1)
        self.assertEqual(self._hour_users(stats), 1)

        presence.record(None, "5.6.7.8", "TestBrowser", now=self.t0 + timedelta(minutes=2))
        stats = presence.summary(now=self.t0 + timedelta(minutes=2))
        self.assertEqual(stats["concurrent"], 2)
        self.assertEqual(self._slot_users(stats), 2)
        self.assertEqual(self._hour_users(stats), 2)

        presence.record("u1", "9.9.9.9", "OtherBrowser", now=self.t0 + timedelta(minutes=3))
        since = presence.summary(now=self.t0 + timedelta(minutes=3))
        self.assertEqual(since["concurrent"], 3)
        self.assertEqual(self._slot_users(since), 3)

    def test_old_visitors_are_dropped_and_no_addresses_are_saved(self):
        presence.record(None, "1.2.3.4", "TestBrowser",
                        now=self.t0 - timedelta(hours=2))
        presence.record("u1", "1.2.3.4", "TestBrowser", now=self.t0)
        self._restart()
        stats = presence.summary(now=self.t0 + timedelta(seconds=5))
        self.assertEqual(stats["concurrent"], 1)
        self.assertEqual(stats["last_hour"], 1)

        folder = os.path.join(self._temp.name, "presence")
        with open(os.path.join(folder, "live.json"), encoding="utf-8") as handle:
            live = handle.read()
        with open(os.path.join(folder, "salt"), encoding="ascii") as handle:
            salt = handle.read().strip()
        self.assertEqual(len(salt), 32)
        self.assertNotIn("1.2.3.4", live)
        self.assertNotIn("TestBrowser", live)
        self.assertNotIn("u1", live)


if __name__ == "__main__":
    unittest.main()
