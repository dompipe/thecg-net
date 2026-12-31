"""Tests for daily free cards, 30-day month passes, seller grading, and photos."""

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

    def test_free_cards_are_4_a_day_and_reset_the_next_day(self):
        user = {"id": "u1", "email": "u1@example.com"}
        # 23:50 on 9 December in Detroit (UTC-5) is 04:50 UTC on 10 December.
        dec = datetime(2026, 12, 10, 4, 50, tzinfo=timezone.utc)
        self.assertEqual(usage._day(dec), "2026-12-09")
        # 1 free card for a visitor plus 3 more for being signed in, once a day.
        self.assertEqual(usage.GUEST_FREE_CARDS, 1)
        self.assertEqual(usage.SIGNED_IN_BONUS, 3)
        self.assertEqual(usage.FREE_CARDS, 4)
        self.assertTrue(usage.allowed(user, now=dec))
        self.assertEqual(usage.status(user, now=dec)["remaining_cards"], 4)
        for n in range(usage.FREE_CARDS):
            usage.charge_card(user, "photo%d" % n, now=dec)
        self.assertFalse(usage.allowed(user, now=dec))
        self.assertEqual(usage.status(user, now=dec)["remaining_cards"], 0)
        self.assertEqual(usage.status(user, now=dec)["cards_used"], 4)
        # A fifth new photo is refused; the same photo again is free.
        self.assertFalse(usage.photo_allowed(user, "photo-new", now=dec))
        self.assertTrue(usage.photo_allowed(user, "photo3", now=dec))
        usage.charge_card(user, "photo3", now=dec)
        self.assertEqual(usage.status(user, now=dec)["cards_used"], 4)

        next_day = dec + timedelta(minutes=20)
        self.assertTrue(usage.allowed(user, now=next_day))
        status = usage.status(user, now=next_day)
        self.assertEqual(status["cards_used"], 0)
        self.assertEqual(status["remaining_cards"], usage.FREE_CARDS)
        self.assertEqual(status["day"], "2026-12-10")
        self.assertNotEqual(status["day"], usage._day(dec))

    def test_visitor_gets_one_free_card_a_day_then_must_sign_in(self):
        guest = {"id": "visitor:" + "a" * 32, "email": "", "name": "", "guest": True}
        dec = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
        self.assertEqual(usage.GUEST_FREE_CARDS, 1)
        status = usage.status(guest, now=dec)
        self.assertEqual(status["free_cards"], 1)
        self.assertEqual(status["remaining_cards"], 1)
        self.assertTrue(usage.allowed(guest, now=dec))
        self.assertTrue(usage.photo_allowed(guest, "guest-photo", now=dec))
        usage.charge_card(guest, "guest-photo", now=dec)
        self.assertEqual(usage.status(guest, now=dec)["remaining_cards"], 0)
        self.assertFalse(usage.allowed(guest, now=dec))
        self.assertFalse(usage.photo_allowed(guest, "guest-photo-2", now=dec))
        self.assertTrue(usage.photo_allowed(guest, "guest-photo", now=dec))
        next_day = dec + timedelta(days=1)
        self.assertTrue(usage.allowed(guest, now=next_day))
        self.assertEqual(usage.status(guest, now=next_day)["remaining_cards"], 1)

    def test_15_dollars_gives_30_days_of_unlimited_grading_and_selling(self):
        from grader import sellers

        user = {"id": "u1", "email": "u1@example.com"}
        dec = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
        for n in range(usage.FREE_CARDS):
            usage.charge_card(user, "photo%d" % n, now=dec)
        self.assertFalse(usage.allowed(user, now=dec))
        self.assertFalse(sellers.is_paid(user, now=dec))
        self.assertEqual(usage.PASS_PRICE_USD, 10)
        self.assertEqual(usage.PASS_DAYS, 30)
        self.assertEqual(usage.credit_pass_by_email("U1@example.com", now=dec), 1)
        status = usage.status(user, now=dec)
        self.assertTrue(status["unlimited"])
        self.assertTrue(status["pass_active"])
        self.assertEqual(status["unlimited_reason"], "pass")
        self.assertEqual(status["pass_days_left"], 30)
        self.assertIsNone(status["remaining_cards"])
        # The same pass includes selling.
        self.assertTrue(sellers.is_paid(user, now=dec))
        self.assertTrue(sellers.status(user, now=dec)["plan_active"])
        self.assertTrue(usage.allowed(user, now=dec + timedelta(days=29, hours=23)))
        self.assertTrue(usage.photo_allowed(user, "new-photo", now=dec + timedelta(days=1)))

        after = dec + timedelta(days=30, minutes=1)
        status = usage.status(user, now=after)
        self.assertFalse(status["unlimited"])
        self.assertFalse(status["pass_active"])
        self.assertFalse(sellers.is_paid(user, now=after))
        self.assertEqual(status["unlimited_reason"], "")
        self.assertEqual(status["free_cards"], usage.FREE_CARDS)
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

    def test_legacy_paid_minutes_stay_without_a_card_limit_change(self):
        user = {"id": "u3", "email": "u3@example.com"}
        dec = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
        usage.credit_user(user, 120)
        self.assertEqual(usage.status(user, now=dec)["paid_seconds"], 120.0)
        jan = datetime(2027, 1, 2, 12, 0, tzinfo=timezone.utc)
        status = usage.status(user, now=jan)
        self.assertEqual(status["cards_used"], 0)
        self.assertEqual(status["remaining_cards"], usage.FREE_CARDS)
        self.assertEqual(status["paid_seconds"], 120.0)

    def test_owner_is_unlimited(self):
        from grader import sellers

        user = {"id": "owner", "email": "baboonxiv@gmail.com"}
        self.assertTrue(usage.status(user)["unlimited"])
        for n in range(20):
            usage.charge_card(user, "photo%d" % n)
        self.assertTrue(usage.allowed(user))
        self.assertTrue(usage.photo_allowed(user, "another-photo"))
        self.assertIsNone(usage.status(user)["remaining_cards"])
        self.assertTrue(sellers.is_paid(user))
        owner_status = sellers.status(user)
        self.assertTrue(owner_status["owner"])
        self.assertTrue(owner_status["paid"])
        self.assertFalse(owner_status["plan_active"])

    def test_paid_seller_month_includes_grading(self):
        from grader import sellers

        user = {"id": "seller1", "email": "seller1@example.com"}
        dec = datetime(2026, 12, 10, tzinfo=timezone.utc)
        for n in range(usage.FREE_CARDS):
            usage.charge_card(user, "photo%d" % n, now=dec)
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
        self.assertIsNone(status["remaining_cards"])
        self.assertTrue(usage.allowed(user, now=dec))
        self.assertTrue(usage.photo_allowed(user, "extra-photo", now=dec))

        jan = datetime(2027, 1, 2, tzinfo=timezone.utc)
        status = usage.status(user, now=jan)
        self.assertFalse(status["unlimited"])
        self.assertFalse(status["seller_paid"])
        self.assertEqual(status["unlimited_reason"], "")
        self.assertEqual(status["remaining_cards"], usage.FREE_CARDS)
        self.assertTrue(usage.allowed(user, now=jan))

    def test_add_pass_tool_adds_days_to_the_account(self):
        user = {"id": "tool-user", "email": "tool@example.com"}
        usage.charge_card(user, "photo1")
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

    def test_one_dollar_trial_gives_7_days_once(self):
        user = {"id": "trial-user", "email": "trial@example.com"}
        dec = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
        self.assertEqual(usage.TRIAL_PRICE_USD, 1)
        self.assertEqual(usage.TRIAL_DAYS, 7)
        before = usage.status(user, now=dec)
        self.assertTrue(before["trial_available"])
        self.assertFalse(before["trial_used"])
        status = usage.credit_trial(user, now=dec)
        self.assertTrue(status["unlimited"])
        self.assertTrue(status["pass_active"])
        self.assertEqual(status["unlimited_reason"], "pass")
        self.assertEqual(status["pass_days_left"], 7)
        self.assertTrue(status["trial_used"])
        self.assertTrue(status["trial_active"])
        self.assertEqual(status["trial_paid"], 1)
        self.assertTrue(status["trial_until"])
        # The trial ends after exactly 7 days (168 hours), not a second more.
        self.assertEqual(status["pass_until"], "2026-12-17T12:00:00Z")
        self.assertEqual(status["trial_until"], status["pass_until"])
        almost = dec + timedelta(hours=7 * 24) - timedelta(seconds=1)
        self.assertTrue(usage.pass_active(user, now=almost))
        self.assertTrue(usage.status(user, now=almost)["trial_active"])
        exactly = dec + timedelta(hours=7 * 24)
        self.assertFalse(usage.pass_active(user, now=exactly))
        self.assertFalse(usage.status(user, now=exactly)["trial_active"])
        self.assertFalse(status["trial_available"])
        self.assertFalse(usage.trial_available(user, now=dec))
        # After the trial ends, the trial stays used and cannot run again.
        after = dec + timedelta(days=7, minutes=1)
        ended = usage.status(user, now=after)
        self.assertFalse(ended["unlimited"])
        self.assertFalse(ended["pass_active"])
        self.assertTrue(ended["trial_used"])
        self.assertFalse(ended["trial_active"])
        self.assertFalse(ended["trial_available"])
        # An account that has had a pass cannot take the trial.
        other = {"id": "trial-user2", "email": "t2@example.com"}
        usage.credit_pass(other, now=dec - timedelta(days=60))
        self.assertFalse(usage.trial_available(other, now=dec))

    def test_add_pass_tool_adds_the_trial_once_and_marks_it_used(self):
        user = {"id": "tool-trial", "email": "trial-tool@example.com"}
        usage.charge_card(user, "photo1")
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        env = os.environ.copy()
        result = subprocess.run(
            [sys.executable, os.path.join(root, "tools", "add_pass.py"),
             "--trial", "--email", "trial-tool@example.com"],
            capture_output=True, text=True, env=env,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("$1 7-day trial", result.stdout)
        self.assertIn("$1 paid trial", result.stdout)
        status = usage.status(user)
        self.assertTrue(status["pass_active"])
        self.assertEqual(status["pass_days_left"], usage.TRIAL_DAYS)
        self.assertTrue(status["trial_used"])
        self.assertTrue(status["trial_active"])
        self.assertEqual(status["trial_paid"], 1)
        again = subprocess.run(
            [sys.executable, os.path.join(root, "tools", "add_pass.py"),
             "--trial", "--email", "trial-tool@example.com"],
            capture_output=True, text=True, env=env,
        )
        self.assertEqual(again.returncode, 1)
        self.assertIn("No trial was added", again.stdout)

    def test_account_counts_show_signed_in_and_paying_accounts(self):
        from grader import profiles, sellers, stores

        now = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
        profiles.save_profile({"id": "a1", "email": "a1@example.com", "name": "One"})
        profiles.save_profile({"id": "a2", "email": "a2@example.com", "name": "Two"})
        profiles.save_profile({"id": "a3", "email": "a3@example.com", "name": "Three"})
        profiles.save_profile({"id": "owner", "email": "baboonxiv@gmail.com", "name": "Owner"})
        self.assertEqual(usage.account_counts(now=now), {"accounts": 3, "paying": 0})

        usage.credit_pass({"id": "a1", "email": "a1@example.com"}, now=now)
        sellers.mark_paid({"id": "a2"}, "ORDER1", now=now)
        stores.create({"id": "a3", "email": "a3@example.com", "name": "Three"}, "Card shop")
        usage.credit_pass_by_key(usage.key("a3"), now=now)
        self.assertEqual(usage.account_counts(now=now), {"accounts": 3, "paying": 3})

        # A pass and a paid seller month on the same account count once.
        usage.credit_pass({"id": "a2", "email": "a2@example.com"}, now=now)
        self.assertEqual(usage.account_counts(now=now), {"accounts": 3, "paying": 3})

        # Next month the passes and the seller month are over.
        later = now + timedelta(days=31)
        self.assertEqual(usage.account_counts(now=later), {"accounts": 3, "paying": 0})

    def test_photo_is_kept_once_in_the_user_folder(self):
        from PIL import Image

        buf = io.BytesIO()
        Image.new("RGB", (4, 4), (10, 20, 30)).save(buf, "PNG")
        raw = buf.getvalue()
        first = pictures.save("user-a", raw, "front")
        second = pictures.save("user-a", raw, "back")
        self.assertEqual(first, second)
        self.assertEqual(first.parent.name, accounts.key("user-a"))
        self.assertEqual(first.suffix, ".webp")
        self.assertNotEqual(first.read_bytes(), raw)
        self.assertTrue(first.read_bytes().startswith(b"RIFF"))
        self.assertEqual(first.read_bytes()[8:12], b"WEBP")
        other = pictures.save("user-b", raw, "front")
        self.assertNotEqual(first.parent, other.parent)
        found = pictures.digest(raw)
        self.assertEqual(pictures.known_hashes("user-a"), {found: first.name})
        self.assertEqual(pictures.read("user-a", first.name), first.read_bytes())
        self.assertIsNone(pictures.read("user-c", first.name))
        temp = first.with_name(first.name + ".tmp")
        temp.write_bytes(b"partial")
        self.assertEqual(pictures.known_hashes("user-a"), {found: first.name})
        temp.unlink()

    def test_card_crop_keeps_5_pixels_outside_the_card_edge_from_the_original(self):
        from PIL import Image

        picture = Image.new("RGB", (100, 140), (200, 0, 0))
        picture.paste((0, 0, 200), (20, 30, 80, 110))
        buf = io.BytesIO()
        picture.save(buf, "PNG")
        raw = buf.getvalue()
        photo = pictures.save("user-a", raw, "front")
        key = accounts.key("user-a")
        quad = [[20, 30], [80, 30], [80, 110], [20, 110]]
        plain = pictures.crop(key, photo.name, quad, None, guides=False,
                              card_id="card-margin", side="front")
        with Image.open(plain) as opened:
            rgba = opened.convert("RGBA")
            # The crop adds 5 pixels on every side: 60x80 becomes 70x90.
            self.assertEqual(rgba.size, (70, 90))
            # A pixel in that outer strip shows the original background.
            r, g, b, a = rgba.getpixel((2, 40))
            self.assertEqual(a, 255)
            self.assertGreater(r, 150)
            self.assertLess(b, 50)
        self.assertEqual(pictures.read("user-a", photo.name), photo.read_bytes())

    def test_card_crops_use_same_name_in_variant_directories(self):
        from PIL import Image

        buf = io.BytesIO()
        Image.new("RGB", (40, 60), (200, 180, 60)).save(buf, "PNG")
        raw = buf.getvalue()
        photo = pictures.save("user-a", raw, "front")
        key = accounts.key("user-a")
        quad = [[0, 0], [40, 0], [40, 60], [0, 60]]
        plain = pictures.crop(key, photo.name, quad, None, guides=False,
                              card_id="card-123", side="front")
        guides = pictures.crop(key, photo.name, quad, None, guides=True,
                               card_id="card-123", side="front")
        self.assertEqual(plain.relative_to(pictures.folder("user-a")).parts[-3:],
                         ("cards", "wo", "card-123.frontwo.webp"))
        self.assertEqual(guides.relative_to(pictures.folder("user-a")).parts[-3:],
                         ("cards", "w", "card-123.frontw.webp"))
        self.assertEqual(pictures.crop_file_name("card-123", "back", False),
                         "card-123.backwo.webp")
        self.assertEqual(pictures.crop_file_name("card-123", "back", True),
                         "card-123.backw.webp")
        self.assertEqual(pictures.crop_path(key, "card-123", "back", True),
                         pictures.folder("user-a") / "cards" / "w" / "card-123.backw.webp")


if __name__ == "__main__":
    unittest.main()
