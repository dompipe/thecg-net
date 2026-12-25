"""Featured listings: paid spot at listing time, top of search, lasts until sold."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as web  # noqa: E402
from grader import accounts, agreements, browse, profiles, sellers  # noqa: E402

OWNER = {"id": "owner-id", "email": "baboonxiv@gmail.com", "name": "Owner"}
BOB = {"id": "bob-id", "email": "bob@example.com", "name": "Bob"}
ALICE = {"id": "alice-id", "email": "alice@example.com", "name": "Alice"}


class FeaturedTest(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self._env = unittest.mock.patch.dict(os.environ, {"CARDER_DATA": self._temp.name})
        self._env.start()
        self.addCleanup(self._env.stop)
        for user in (OWNER, BOB, ALICE):
            profiles.save_profile(user)
            agreements.record(user)
        self.alice_key = profiles.key(ALICE["id"])
        self.bob_key = profiles.key(BOB["id"])

    def client_for(self, user=None):
        client = web.app.test_client()
        if user:
            with client.session_transaction() as sess:
                sess["user"] = user
                sess["agreed"] = agreements.JOIN_VERSION
        return client

    def add_card(self, user, name="Asset Card", *, for_sale=False, price=None,
                 set_name="Test Set", number="1", year="2000"):
        payload = {
            "game": "sports", "set": set_name, "number": number, "name": name,
            "year": year, "scale": "bgs", "grade": 9.0, "side": "front",
            "subgrades": {"centering": 9.5, "corners": 9.0, "edges": 9.0,
                          "surface": 9.0},
            "price": price, "photo": "",
        }
        accounts.add(user["id"], dict(payload, side="back"), side="back")
        front = accounts.add(user["id"], payload, side="front")[0]
        if for_sale:
            accounts.set_for_sale(user["id"], front["id"], True)
        return next(row for row in accounts.read(user["id"])
                    if row["id"] == front["id"])

    def test_feature_flow_pay_return_and_sorting(self):
        card = self.add_card(ALICE, "Michael Jordan", for_sale=True, price=100.0,
                             set_name="1986-87 Fleer", number="57", year="1986-87")
        other = self.add_card(BOB, "Michael Jordan", for_sale=True, price=90.0,
                              set_name="1986-87 Fleer", number="58", year="1986-87")
        self.assertNotEqual(other["id"], card["id"])
        alice = self.client_for(ALICE)
        with unittest.mock.patch.object(web.paypal, "configured", return_value=True):
            page = alice.get("/feature/%s" % card["id"])
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        self.assertIn("Feature this card", html)
        self.assertIn("minimum $2.00", html)
        # Another member cannot feature Alice's card.
        res = self.client_for(BOB).get("/feature/%s" % card["id"])
        self.assertEqual(res.status_code, 302)
        self.assertIn("feature=missing", res.headers["Location"])
        # Anonymous users sign in.
        res = self.client_for().get("/feature/%s" % card["id"])
        self.assertIn("/login", res.headers["Location"])

        # The fee must be $2 or more, with at most two decimals.
        for bad in ("", "1", "1.99", "2.555", "10000.01", "abc"):
            res = alice.post("/feature/%s" % card["id"], data={"amount": bad})
            self.assertEqual(res.status_code, 302)
            self.assertIn("error=amount", res.headers["Location"], bad)

        with unittest.mock.patch.object(web.paypal, "configured", return_value=True), \
                unittest.mock.patch.object(web.paypal, "create_order",
                                           return_value={"id": "FEAT12345",
                                                         "approve_url": "https://paypal.test/approve"}) as create:
            res = alice.post("/feature/%s" % card["id"], data={"amount": "5"})
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], "https://paypal.test/approve")
        self.assertEqual(create.call_args[0][0], "5.00")
        order = sellers.read_order("FEAT12345")
        self.assertEqual(order["purpose"], "feature")
        self.assertEqual(order["amount"], "5.00")
        self.assertEqual(order["card_id"], card["id"])
        rows = browse.filter_sort(browse.listings(), {"q": "michael jordan"})
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(not row["card"]["featured_active"] for row in rows))

        # Return from PayPal: fee captured, card featured until sold.
        captured = {"status": "COMPLETED",
                    "purchase_units": [{"payments": {"captures": [{"id": "CAP9"}]}}]}
        with unittest.mock.patch.object(web.paypal, "capture_order", return_value=captured), \
                unittest.mock.patch.object(web.paypal, "capture_details",
                                           return_value={"capture_id": "CAP9"}):
            res = alice.get("/paypal/return?token=FEAT12345")
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], "/list?feature=success")
        self.assertIsNone(sellers.read_order("FEAT12345"))
        saved = accounts.get_by_key(self.alice_key, card["id"])
        self.assertTrue(saved["featured"]["active"])
        self.assertEqual(saved["featured"]["amount"], "5.00")
        self.assertEqual(saved["featured"]["capture_id"], "CAP9")

        # Featured card comes first for matching keywords, even against a newer card.
        newer = self.add_card(BOB, "Michael Jordan", for_sale=True, price=80.0,
                              set_name="1986-87 Fleer", number="59", year="1986-87")
        self.assertNotEqual(newer["id"], card["id"])
        rows = browse.filter_sort(browse.listings(), {"q": "michael jordan"})
        self.assertEqual(rows[0]["key"], self.alice_key)
        self.assertEqual(rows[0]["card"]["id"], card["id"])
        self.assertTrue(rows[0]["card"]["featured_active"])
        rows = browse.filter_sort(browse.listings(), {"q": "kobe"})
        self.assertEqual(rows, [])

        html = alice.get("/search?q=michael+jordan").get_data(as_text=True)
        self.assertIn("pill featured", html)
        self.assertIn("Featured", html)
        list_html = alice.get("/list?feature=success").get_data(as_text=True)
        self.assertIn("Featured listing paid", list_html)
        self.assertIn("Featured until sold", list_html)
        # A featured card cannot be featured again.
        res = alice.post("/feature/%s" % card["id"], data={"amount": "2"})
        self.assertIn("feature=already", res.headers["Location"])

        # Sold cards leave the featured listing and the active flag ends.
        accounts.mark_sold_direct(ALICE["id"], card["id"])
        rows = browse.filter_sort(browse.listings(), {"q": "michael jordan"})
        self.assertEqual({row["key"] for row in rows}, {self.bob_key})
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(row["card"]["id"] != card["id"] for row in rows))
        merged = accounts.merged_cards(accounts.read(ALICE["id"]))
        self.assertFalse(next(row for row in merged if row["id"] == card["id"])["featured_active"])
        self.assertIsNotNone(newer)

    def test_cancel_and_bad_return_keep_card_unchanged(self):
        card = self.add_card(ALICE, "Kobe Bryant", for_sale=True, price=50.0,
                             set_name="1996 Topps", number="138", year="1996-97")
        alice = self.client_for(ALICE)
        with unittest.mock.patch.object(web.paypal, "configured", return_value=True), \
                unittest.mock.patch.object(web.paypal, "create_order",
                                           return_value={"id": "FEAT22222",
                                                         "approve_url": "https://paypal.test/approve"}):
            res = alice.post("/feature/%s" % card["id"], data={"amount": "2"})
        self.assertEqual(res.status_code, 302)
        res = alice.get("/paypal/cancel?token=FEAT22222")
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], "/list?feature=cancel")
        self.assertIsNone(sellers.read_order("FEAT22222"))
        self.assertFalse(accounts.get_by_key(self.alice_key, card["id"]).get("featured"))

        # An order for a card that is not for sale anymore does not feature it.
        second = self.add_card(ALICE, "Kobe Bryant", for_sale=False, price=50.0,
                               set_name="1996 Topps", number="138", year="1996-97")
        sellers.save_order({"order_id": "FEAT33333", "user_key": self.alice_key,
                            "purpose": "feature", "amount": "2.00",
                            "seller_key": self.alice_key, "card_id": second["id"]})
        res = alice.get("/paypal/return?token=FEAT33333")
        self.assertEqual(res.status_code, 302)
        self.assertIn("feature=error", res.headers["Location"])
        self.assertFalse(accounts.get_by_key(self.alice_key, second["id"]).get("featured"))


if __name__ == "__main__":
    unittest.main()
