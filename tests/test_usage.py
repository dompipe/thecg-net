"""Tests for daily grading minutes, 30-day month passes, seller grading, and photos."""

import io
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from grader import accounts, pictures, usage  # noqa: E402


class UsageTest(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        old = os.environ.get("CARDER_DATA")
        os.environ["CARDER_DATA"] = self._temp.name
        self.addCleanup(self._restore, old)

    @staticmethod
    def _restore(old):
        if old is None:
            os.environ.pop("CARDER_DATA", None)
        else:
            os.environ["CARDER_DATA"] = old

    def test_free_minutes_are_45_a_day_and_reset_the_next_day(self):
        user = {"id": "u1", "email": "u1@example.com"}
        dec = datetime(2026, 12, 10, 23, 50, tzinfo=timezone.utc)
        self.assertEqual(usage.FREE_SECONDS, 45 * 60)
        self.assertTrue(usage.allowed(user, now=dec))
        usage.charge(user, usage.FREE_SECONDS, now=dec)
        self.assertFalse(usage.allowed(user, now=dec))
        self.assertEqual(usage.status(user, now=dec)["remaining_seconds"], 0.0)

        next_day = dec + timedelta(minutes=20)
        self.assertTrue(usage.allowed(user, now=next_day))
        status = usage.status(user, now=next_day)
        self.assertEqual(status["used_seconds"], 0.0)
        self.assertEqual(status["free_left_seconds"], usage.FREE_SECONDS)
        self.assertNotEqual(status["day"], dec.strftime("%Y-%m-%d"))

    def test_15_dollars_gives_30_days_of_grading_and_selling(self):
        from grader import sellers

        user = {"id": "u1", "email": "u1@example.com"}
        dec = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
        usage.charge(user, usage.FREE_SECONDS, now=dec)
        self.assertFalse(usage.allowed(user, now=dec))
        self.assertFalse(sellers.is_paid(user, now=dec))
        self.assertEqual(usage.PASS_PRICE_USD, 15)
        self.assertEqual(usage.PASS_DAYS, 30)
        self.assertEqual(usage.credit_pass_by_email("U1@example.com", now=dec), 1)
        status = usage.status(user, now=dec)
        self.assertTrue(status["unlimited"])
        self.assertTrue(status["pass_active"])
        self.assertEqual(status["unlimited_reason"], "pass")
        self.assertEqual(status["pass_days_left"], 30)
        self.assertIsNone(status["remaining_seconds"])
        # The same pass includes selling.
        self.assertTrue(sellers.is_paid(user, now=dec))
        self.assertTrue(sellers.status(user, now=dec)["plan_active"])
        self.assertTrue(usage.allowed(user, now=dec + timedelta(days=29, hours=23)))
        usage.charge(user, 5000, now=dec + timedelta(days=1))
        self.assertEqual(usage.status(user, now=dec + timedelta(days=2))["used_seconds"], 0.0)

        after = dec + timedelta(days=30, minutes=1)
        status = usage.status(user, now=after)
        self.assertFalse(status["unlimited"])
        self.assertFalse(status["pass_active"])
        self.assertFalse(sellers.is_paid(user, now=after))
        self.assertEqual(status["unlimited_reason"], "")
        self.assertEqual(status["free_left_seconds"], usage.FREE_SECONDS)
        self.assertTrue(usage.allowed(user, now=after))

    def test_buying_again_while_a_pass_is_active_adds_30_days(self):
        user = {"id": "u2", "email": "u2@example.com"}
        start = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
        usage.credit_pass(user, now=start)
        first = usage.status(user, now=start)
        self.assertEqual(first["pass_until"], "2027-01-09T12:00:00Z")
        later = start + timedelta(days=5)
        usage.credit_pass(user, now=later)
        status = usage.status(user, now=later)
        self.assertEqual(status["pass_until"], "2027-02-08T12:00:00Z")
        self.assertEqual(status["pass_days_left"], 55)
        self.assertTrue(status["unlimited"])

        expired = start + timedelta(days=62)
        usage.credit_pass(user, now=expired)
        self.assertEqual(usage.status(user, now=expired)["pass_until"], "2027-03-12T12:00:00Z")

    def test_legacy_paid_minutes_stay_after_a_new_day(self):
        user = {"id": "u3", "email": "u3@example.com"}
        dec = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
        usage.credit_user(user, 120)
        usage.charge(user, usage.FREE_SECONDS, now=dec)
        self.assertEqual(usage.status(user, now=dec)["paid_seconds"], 120.0)
        usage.charge(user, 60, now=dec)
        self.assertEqual(usage.status(user, now=dec)["paid_seconds"], 60.0)
        jan = datetime(2027, 1, 2, 12, 0, tzinfo=timezone.utc)
        status = usage.status(user, now=jan)
        self.assertEqual(status["used_seconds"], 0.0)
        self.assertEqual(status["free_left_seconds"], usage.FREE_SECONDS)
        self.assertEqual(status["paid_seconds"], 60.0)

    def test_owner_is_unlimited(self):
        from grader import sellers

        user = {"id": "owner", "email": "baboonxiv@gmail.com"}
        self.assertTrue(usage.status(user)["unlimited"])
        usage.charge(user, 1e9)
        self.assertTrue(usage.allowed(user))
        self.assertIsNone(usage.status(user)["remaining_seconds"])
        self.assertTrue(sellers.is_paid(user))
        owner_status = sellers.status(user)
        self.assertTrue(owner_status["owner"])
        self.assertTrue(owner_status["paid"])
        self.assertFalse(owner_status["plan_active"])

    def test_paid_seller_month_includes_grading(self):
        from grader import sellers

        user = {"id": "seller1", "email": "seller1@example.com"}
        dec = datetime(2026, 12, 10, tzinfo=timezone.utc)
        usage.charge(user, usage.FREE_SECONDS, now=dec)
        self.assertFalse(usage.allowed(user, now=dec))
        status = usage.status(user, now=dec)
        self.assertFalse(status["seller_paid"])
        self.assertEqual(status["unlimited_reason"], "")

        sellers.mark_paid(user, "ORDER123", now=dec)
        status = usage.status(user, now=dec)
        self.assertTrue(status["unlimited"])
        self.assertTrue(status["seller_paid"])
        self.assertTrue(status["seller_included"])
        self.assertEqual(status["unlimited_reason"], "seller")
        self.assertIsNone(status["remaining_seconds"])
        self.assertTrue(usage.allowed(user, now=dec))
        usage.charge(user, 5000, now=dec)
        self.assertEqual(usage.status(user, now=dec)["paid_seconds"], 0.0)

        jan = datetime(2027, 1, 2, tzinfo=timezone.utc)
        status = usage.status(user, now=jan)
        self.assertFalse(status["unlimited"])
        self.assertFalse(status["seller_paid"])
        self.assertEqual(status["unlimited_reason"], "")
        self.assertEqual(status["free_left_seconds"], usage.FREE_SECONDS)
        self.assertTrue(usage.allowed(user, now=jan))

    def test_add_pass_tool_adds_days_to_the_account(self):
        user = {"id": "tool-user", "email": "tool@example.com"}
        usage.charge(user, 60)
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        result = subprocess.run(
            [sys.executable, os.path.join(root, "tools", "add_pass.py"),
             "--email", "tool@example.com"],
            capture_output=True, text=True, env=os.environ.copy(),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Added 30 days", result.stdout)
        status = usage.status(user)
        self.assertTrue(status["pass_active"])
        self.assertEqual(status["pass_days_left"], usage.PASS_DAYS)

    def test_account_counts_show_signed_in_and_paying_accounts(self):
        from grader import profiles, sellers, stores

        now = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
        profiles.save_profile({"id": "a1", "email": "a1@example.com", "name": "One"})
        profiles.save_profile({"id": "a2", "email": "a2@example.com", "name": "Two"})
        profiles.save_profile({"id": "a3", "email": "a3@example.com", "name": "Three"})
        profiles.save_profile({"id": "owner", "email": "baboonxiv@gmail.com", "name": "Owner"})
        self.assertEqual(usage.account_counts(now=now), {"accounts": 4, "paying": 0})

        usage.credit_pass({"id": "a1", "email": "a1@example.com"}, now=now)
        sellers.mark_paid({"id": "a2"}, "ORDER1", now=now)
        stores.create({"id": "a3", "email": "a3@example.com", "name": "Three"}, "Card shop")
        usage.credit_pass_by_key(usage.key("a3"), now=now)
        self.assertEqual(usage.account_counts(now=now), {"accounts": 4, "paying": 3})

        # A pass and a paid seller month on the same account count once.
        usage.credit_pass({"id": "a2", "email": "a2@example.com"}, now=now)
        self.assertEqual(usage.account_counts(now=now), {"accounts": 4, "paying": 3})

        # Next month the passes and the seller month are over.
        later = now + timedelta(days=31)
        self.assertEqual(usage.account_counts(now=later), {"accounts": 4, "paying": 0})

    def test_photo_is_kept_once_in_the_user_folder(self):
        from PIL import Image

        buf = io.BytesIO()
        Image.new("RGB", (4, 4), (10, 20, 30)).save(buf, "PNG")
        raw = buf.getvalue()
        first = pictures.save("user-a", raw, "front")
        second = pictures.save("user-a", raw, "back")
        self.assertEqual(first, second)
        self.assertEqual(first.parent.name, accounts.key("user-a"))
        self.assertEqual(first.suffix, ".png")
        self.assertEqual(first.read_bytes(), raw)
        other = pictures.save("user-b", raw, "front")
        self.assertNotEqual(first.parent, other.parent)
        found = pictures.digest(raw)
        self.assertEqual(pictures.known_hashes("user-a"), {found: first.name})
        self.assertEqual(pictures.read("user-a", first.name), raw)
        self.assertIsNone(pictures.read("user-c", first.name))
        temp = first.with_name(first.name + ".tmp")
        temp.write_bytes(b"partial")
        self.assertEqual(pictures.known_hashes("user-a"), {found: first.name})
        temp.unlink()


if __name__ == "__main__":
    unittest.main()
