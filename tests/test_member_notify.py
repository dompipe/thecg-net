"""Sign-in gate for the grader and opt-in member messages."""

from __future__ import annotations

import io
import os
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as web  # noqa: E402
from grader import accounts, agreements, member_notify, pictures, profiles  # noqa: E402
from PIL import Image  # noqa: E402

ALICE = {"id": "alice-id", "email": "alice@example.com", "name": "Alice"}
BOB = {"id": "bob-id", "email": "bob@example.com", "name": "Bob"}
CAROL = {"id": "carol-id", "email": "carol@example.com", "name": "Carol"}
DAVE = {"id": "dave-id", "email": "dave@example.com", "name": "Dave"}
BASE = 1700000000.0


def small_png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (16, 20), (10, 80, 120)).save(buf, "PNG")
    return buf.getvalue()


class MemberNotifyTest(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self._env = unittest.mock.patch.dict(
            os.environ, {"CARDER_DATA": self._temp.name,
                         "CARDER_SITE_URL": "https://thecg.net"})
        self._env.start()
        self.addCleanup(self._env.stop)
        for user in (ALICE, BOB, CAROL, DAVE):
            profiles.save_profile(user)
            agreements.record(user)
        self.alice_key = profiles.key(ALICE["id"])
        self.bob_key = profiles.key(BOB["id"])
        self.carol_key = profiles.key(CAROL["id"])
        self.dave_key = profiles.key(DAVE["id"])

    def client_for(self, user=None):
        client = web.app.test_client()
        if user:
            with client.session_transaction() as sess:
                sess["user"] = user
                sess["agreed"] = agreements.JOIN_VERSION
        return client

    def add_card(self, user, name="Michael Jordan", *, for_sale=False, price=100.0,
                 set_name="1986-87 Fleer", number="57", year="1986-87", photo=""):
        payload = {
            "game": "sports", "set": set_name, "number": number, "name": name,
            "year": year, "scale": "bgs", "grade": 9.0, "side": "front",
            "subgrades": {"centering": 9.5, "corners": 9.0, "edges": 9.0,
                          "surface": 9.0},
            "price": price, "photo": photo,
        }
        accounts.add(user["id"], dict(payload, side="back"), side="back")
        front = accounts.add(user["id"], payload, side="front")[0]
        if for_sale:
            accounts.set_for_sale(user["id"], front["id"], True)
        return next(row for row in accounts.read(user["id"])
                    if row["id"] == front["id"])

    def test_grader_allows_one_free_card_then_needs_a_login(self):
        anon = self.client_for()
        res = anon.get("/")
        self.assertEqual(res.status_code, 200)
        landing = res.get_data(as_text=True)
        self.assertIn("The Card Game", landing)
        self.assertIn('href="/grader"', landing)
        self.assertIn("Grade one card free each day with no account", landing)
        # A visitor can open the grader and gets one free card for the day.
        res = anon.get("/grader")
        self.assertEqual(res.status_code, 200)
        self.assertIn("one card free each day", res.get_data(as_text=True))
        res = anon.get("/api/quota")
        self.assertEqual(res.status_code, 200)
        quota = res.get_json()["quota"]
        self.assertTrue(quota["guest"])
        self.assertEqual(quota["free_cards"], 1)
        self.assertEqual(quota["remaining_cards"], 1)
        # The guest grader endpoints work without a login.
        res = anon.get("/api/list")
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.get_json()["guest"])
        self.assertFalse(res.get_json()["signed_in"])
        res = anon.get("/api/photos")
        self.assertEqual(res.status_code, 200)
        res = anon.get("/my-photo/nope.png")
        self.assertEqual(res.status_code, 404)
        res = anon.get("/my-photo/crop/card1/plain")
        self.assertEqual(res.status_code, 401)
        # A malformed grade request from a visitor is still a normal 400.
        res = anon.post("/api/analyze", json={"side": "front",
                                               "image": "data:image/png;base64,AAAA"})
        self.assertEqual(res.status_code, 400)
        # The sign-in page now explains the free visitor card.
        signin = anon.get("/login").get_data(as_text=True)
        self.assertIn("one card free each day with no account", signin)
        self.assertIn("Sign in to grade more than one card each day", signin)

        alice = self.client_for(ALICE)
        self.assertEqual(alice.get("/").status_code, 200)
        grader_page = alice.get("/grader")
        self.assertEqual(grader_page.status_code, 200)
        self.assertIn("The Card Game", grader_page.get_data(as_text=True))
        res = alice.get("/api/list")
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.get_json()["signed_in"])
        self.assertFalse(res.get_json()["guest"])
        res = alice.post("/api/analyze", json={})
        self.assertEqual(res.status_code, 400)
        res = alice.get("/api/photos")
        self.assertEqual(res.status_code, 200)

    def test_notification_settings_on_alerts_page(self):
        anon = self.client_for()
        res = anon.post("/notifications", data={"grading_reminder": "1"})
        self.assertEqual(res.status_code, 302)
        self.assertIn("/login", res.headers["Location"])
        alice = self.client_for(ALICE)
        html = alice.get("/alerts").get_data(as_text=True)
        self.assertIn("Remind me to grade my cards every 3 days", html)
        self.assertIn("Tell me when new cards go up for sale", html)
        self.assertIn("Tell me about deals", html)
        self.assertIn("Save notification settings", html)
        self.assertIn("alice@example.com", html)

        res = alice.post("/notifications", data={
            "grading_reminder": "1", "new_cards": "1", "deals": "1"})
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], "/alerts?prefs=saved")
        prefs = member_notify.get_prefs(self.alice_key)
        self.assertTrue(prefs["grading_reminder"])
        self.assertTrue(prefs["new_cards"])
        self.assertTrue(prefs["deals"])
        self.assertTrue(prefs["last_reminder"])
        self.assertTrue(member_notify.get_prefs(self.bob_key)["grading_reminder"] is False)
        html = alice.get("/alerts?prefs=saved").get_data(as_text=True)
        self.assertIn("Notification settings saved", html)

        res = alice.post("/notifications", data={"new_cards": "1"})
        prefs = member_notify.get_prefs(self.alice_key)
        self.assertFalse(prefs["grading_reminder"])
        self.assertTrue(prefs["new_cards"])
        self.assertFalse(prefs["deals"])
        self.assertEqual(prefs["last_reminder"], "")

    def test_grading_reminder_goes_out_every_third_day(self):
        member_notify.save_prefs(self.alice_key, {"grading_reminder": True}, now=BASE)
        member_notify.save_prefs(self.bob_key, {"new_cards": True}, now=BASE)
        sent = []

        def deliver(user_key, email, title, body, url, tag, image=""):
            sent.append((user_key, email, title, body, url, tag))
            return 1

        self.assertEqual(member_notify.run_reminders(now=BASE, deliver=deliver), 0)
        self.assertEqual(sent, [])
        self.assertEqual(member_notify.run_reminders(now=BASE + 86400, deliver=deliver), 0)
        self.assertEqual(member_notify.run_reminders(now=BASE + 3 * 86400 - 1, deliver=deliver), 0)
        self.assertEqual(member_notify.run_reminders(now=BASE + 3 * 86400, deliver=deliver), 1)
        self.assertEqual(len(sent), 1)
        user_key, email, title, body, url, tag = sent[0]
        self.assertEqual(user_key, self.alice_key)
        self.assertEqual(email, "alice@example.com")
        self.assertIn("grade your cards", title.lower())
        self.assertIn("every 3 days", body)
        self.assertEqual(url, "/")
        self.assertEqual(tag, "cg-grade-reminder")
        # Not sent again on the same day, and not before the next 3 days pass.
        self.assertEqual(member_notify.run_reminders(now=BASE + 3 * 86400, deliver=deliver), 0)
        self.assertEqual(member_notify.run_reminders(now=BASE + 6 * 86400 - 1, deliver=deliver), 0)
        # Due again after another 3 days.
        self.assertEqual(member_notify.run_reminders(now=BASE + 6 * 86400, deliver=deliver), 1)
        self.assertEqual(sent[1][0], self.alice_key)

    def test_deliver_sends_email_and_phone_push(self):
        with unittest.mock.patch.object(member_notify.notify, "send_to_member",
                                        return_value=True) as mail, \
                unittest.mock.patch.object(member_notify.push, "send_user_push",
                                           return_value=2) as phone:
            count = member_notify._deliver(
                self.alice_key, "alice@example.com", "Time to grade your cards",
                "Open the grader.", "/", "cg-grade-reminder", "")
        self.assertEqual(count, 3)
        args = mail.call_args[0]
        self.assertEqual(args[0], "alice@example.com")
        self.assertEqual(args[1], "Time to grade your cards")
        self.assertIn("https://thecg.net/", args[2])
        self.assertIn("https://thecg.net/alerts", args[2])
        self.assertEqual(phone.call_args[0][0], self.alice_key)
        self.assertEqual(phone.call_args[1]["tag"], "cg-grade-reminder")

    def test_new_card_and_deal_notices_follow_each_member_choice(self):
        member_notify.save_prefs(self.alice_key, {"new_cards": True}, now=BASE)
        member_notify.save_prefs(self.bob_key, {"new_cards": True}, now=BASE)  # seller
        member_notify.save_prefs(self.carol_key, {"deals": True}, now=BASE)
        calls = []

        def deliver(user_key, email, title, body, url, tag, image=""):
            calls.append({"key": user_key, "email": email, "title": title,
                          "body": body, "url": url, "tag": tag, "image": image})
            return 1

        card = {"id": "card-1", "name": "Michael Jordan", "number": "57",
                "year": "1986-87", "set": "1986-87 Fleer", "price": 100.0}
        with unittest.mock.patch.object(member_notify.card_prices, "for_card",
                                        return_value={"price": 100.0}):
            sent = member_notify.announce_listing(
                self.bob_key, card, image="https://thecg.net/trade/photo/x/p.jpg",
                now=BASE, deliver=deliver)
        self.assertEqual(sent, 1)
        self.assertEqual(calls[-1]["key"], self.alice_key)
        self.assertTrue(calls[-1]["title"].startswith("New card for sale:"))
        self.assertEqual(calls[-1]["url"], "/trade/card/%s/card-1" % self.bob_key)
        self.assertEqual(calls[-1]["tag"], "cg-new-card")
        self.assertEqual(calls[-1]["image"], "https://thecg.net/trade/photo/x/p.jpg")

        # 20% below market counts as a deal. Deal-only member Carol and new-card
        # member Alice both hear about it, and the seller never hears about it.
        calls.clear()
        deal = dict(card, price=80.0)
        with unittest.mock.patch.object(member_notify.card_prices, "for_card",
                                        return_value={"price": 100.0}):
            sent = member_notify.announce_listing(self.bob_key, deal, now=BASE, deliver=deliver)
        self.assertEqual(sent, 2)
        keys = {row["key"] for row in calls}
        self.assertEqual(keys, {self.alice_key, self.carol_key})
        for row in calls:
            self.assertTrue(row["title"].startswith("Deal:"))
            self.assertIn("$80.00", row["body"])
            self.assertIn("market price $100.00", row["body"])
            self.assertEqual(row["tag"], "cg-deal")

        # 10% below market is not a deal: Carol does not get this one.
        calls.clear()
        with unittest.mock.patch.object(member_notify.card_prices, "for_card",
                                        return_value={"price": 100.0}):
            sent = member_notify.announce_listing(
                self.bob_key, dict(card, price=90.0), now=BASE, deliver=deliver)
        self.assertEqual(sent, 1)
        self.assertEqual(calls[0]["key"], self.alice_key)
        self.assertTrue(calls[0]["title"].startswith("New card for sale:"))
        self.assertFalse(member_notify.is_deal({"price": 80.0}, {"price": 100.0}) is False)
        self.assertFalse(member_notify.is_deal({"price": 90.0}, {"price": 100.0}))

    def test_listing_a_card_announces_it_to_opt_in_members(self):
        photo = pictures.save(ALICE["id"], small_png(), "front")
        card = self.add_card(ALICE, photo=photo.name)
        alice = self.client_for(ALICE)
        with unittest.mock.patch.object(web.card_prices, "start_refresh_for"), \
                unittest.mock.patch.object(web, "_push_wanted_listing"), \
                unittest.mock.patch.object(web.member_notify, "announce_listing",
                                           return_value=1) as announce:
            res = alice.post("/api/sell/%s" % card["id"], json={"for_sale": True})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(announce.call_count, 1)
        seller_key, listed = announce.call_args[0][0], announce.call_args[0][1]
        self.assertEqual(seller_key, self.alice_key)
        self.assertEqual(listed["id"], card["id"])
        self.assertIn("/trade/photo/%s/" % self.alice_key, announce.call_args[1]["image"])


if __name__ == "__main__":
    unittest.main()
