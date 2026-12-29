"""Held PayPal funds: ship, wait 3 days, release, or hold on a buyer report."""

from __future__ import annotations

import datetime as dt
import os
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as web  # noqa: E402
from grader import accounts, agreements, escrow, paypal, profiles, sellers  # noqa: E402

NOW = dt.datetime(2026, 12, 29, 12, 0, tzinfo=dt.timezone.utc)


class EscrowTest(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self._patch = unittest.mock.patch.dict(os.environ, {"CARDER_DATA": self._temp.name})
        self._patch.start()
        self.addCleanup(self._patch.stop)
        self.alice = {"id": "alice-id", "email": "alice@example.com", "name": "Alice"}
        self.bob = {"id": "bob-id", "email": "bob@example.com", "name": "Bob"}
        for user in (self.alice, self.bob):
            profiles.save_profile(user)
            agreements.record(user)
        self.alice_key = profiles.key(self.alice["id"])
        self.bob_key = profiles.key(self.bob["id"])

    def client_for(self, user=None):
        client = web.app.test_client()
        if user:
            with client.session_transaction() as sess:
                sess["user"] = user
                sess["agreed"] = agreements.JOIN_VERSION
        return client

    def add_card(self, user):
        payload = {
            "game": "sports", "set": "1986-87 Fleer", "number": "57",
            "name": "Michael Jordan", "year": "1986-87", "scale": "psa",
            "grade": 9.0, "side": "front",
        }
        accounts.add(user["id"], dict(payload, side="back"), side="back")
        front = accounts.add(user["id"], payload, side="front")[0]
        accounts.set_for_sale(user["id"], front["id"], True)
        return front

    def save_held_sale(self, order_id="SALEHOLD1", card_id="card-1"):
        sale = {
            "card_id": card_id, "title": "1986-87 Fleer Michael Jordan #57",
            "seller_key": self.alice_key, "buyer_key": self.bob_key,
            "amount": "150.00", "escrow": True, "capture_id": "CAP123456",
            "disbursement_mode": "DELAYED", "release_status": "waiting",
            "paid_at": "2026-12-20T00:00:00Z",
        }
        sellers.save_sale(order_id, sale)
        return sale

    def sell_card(self, order_id="SALEHOLD1"):
        card = self.add_card(self.alice)
        self.save_held_sale(order_id, card["id"])
        accounts.mark_sold_by_key(self.alice_key, card["id"], {
            "buyer_key": self.bob_key, "amount": "150.00", "escrow": True,
            "capture_id": "CAP123456", "paid_at": "2026-12-20T00:00:00Z"})
        return card

    def test_ship_starts_three_day_wait_then_releases_once(self):
        self.save_held_sale()
        before = escrow.status_for(sellers.read_sale("SALEHOLD1"), NOW)
        self.assertEqual(before["label"], "Held")
        self.assertTrue(before["can_ship"])

        saved, changed = escrow.mark_shipped("SALEHOLD1", now=NOW)
        self.assertTrue(changed)
        self.assertEqual(saved["shipped_at"], "2026-12-29T12:00:00Z")
        self.assertEqual(saved["release_due_at"], "2027-01-01T12:00:00Z")
        self.assertEqual(saved["release_status"], "waiting")

        calls = []
        def fake_release(capture_id):
            calls.append(capture_id)
            return {"payout_item_id": "PAYOUT123"}

        early = NOW + dt.timedelta(days=2, hours=23)
        self.assertEqual(escrow.release_due(now=early, release_func=fake_release)["released"], [])
        self.assertEqual(calls, [])

        due = NOW + dt.timedelta(days=3)
        outcome = escrow.release_due(now=due, release_func=fake_release)
        self.assertEqual(outcome["released"], ["SALEHOLD1"])
        self.assertEqual(calls, ["CAP123456"])
        released = sellers.read_sale("SALEHOLD1")
        self.assertEqual(released["release_status"], "released")
        self.assertEqual(released["released_at"], "2027-01-01T12:00:00Z")
        self.assertEqual(released["release_payout_id"], "PAYOUT123")

        again = escrow.release_due(now=due + dt.timedelta(days=1), release_func=fake_release)
        self.assertEqual(again["released"], [])
        self.assertEqual(calls, ["CAP123456"])

    def test_buyer_problem_hold_stops_release(self):
        self.save_held_sale()
        escrow.mark_shipped("SALEHOLD1", now=NOW)
        held = escrow.hold_for_problem("SALEHOLD1", complaint_id="C1", now=NOW)
        self.assertEqual(held["release_status"], "held")
        self.assertEqual(held["problem_at"], "2026-12-29T12:00:00Z")
        calls = []
        outcome = escrow.release_due(now=NOW + dt.timedelta(days=10),
                                     release_func=lambda cid: calls.append(cid) or {})
        self.assertEqual(outcome["released"], [])
        self.assertEqual(calls, [])
        status = escrow.status_for(sellers.read_sale("SALEHOLD1"), NOW)
        self.assertEqual(status["label"], "On hold")
        self.assertFalse(status["can_ship"])

    def test_card_page_ship_button_and_buyer_report_hold(self):
        card = self.sell_card()
        url = "/trade/card/%s/%s" % (self.alice_key, card["id"])
        alice = self.client_for(self.alice)
        bob = self.client_for(self.bob)
        html = alice.get(url).get_data(as_text=True)
        self.assertIn("Held payment", html)
        self.assertIn("Mark as shipped", html)
        self.assertIn("/sale/SALEHOLD1/ship", html)
        self.assertNotIn("Report a problem", html)

        # The buyer cannot press the seller's ship action.
        res = bob.post("/sale/SALEHOLD1/ship")
        self.assertEqual(res.status_code, 403)
        res = self.client_for().post("/sale/SALEHOLD1/ship")
        self.assertEqual(res.status_code, 302)
        self.assertIn("/login", res.headers["Location"])

        res = alice.post("/sale/SALEHOLD1/ship")
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], url + "?sale=shipped")
        saved = sellers.read_sale("SALEHOLD1")
        self.assertTrue(saved.get("shipped_at"))
        self.assertTrue(saved.get("release_due_at"))
        html = alice.get(url + "?sale=shipped").get_data(as_text=True)
        self.assertIn("Card marked shipped", html)
        self.assertNotIn("/sale/SALEHOLD1/ship", html)
        self.assertIn("Held until delivery", html)

        html = bob.get(url).get_data(as_text=True)
        self.assertIn("Report a problem", html)
        self.assertIn("/report-transaction?order=SALEHOLD1", html)
        self.assertNotIn("/sale/SALEHOLD1/ship", html)

        res = bob.post("/report-transaction", data={
            "order": "SALEHOLD1", "text": "The card never arrived after shipping."})
        self.assertEqual(res.status_code, 302)
        self.assertEqual(sellers.read_sale("SALEHOLD1")["release_status"], "held")
        page = bob.get("/report-transaction?order=SALEHOLD1&sent=1").get_data(as_text=True)
        self.assertIn("The held money is now on hold", page)
        self.assertIn("Held payment", page)
        self.assertIn("On hold", page)

    def test_paypal_release_funds_request(self):
        with unittest.mock.patch.dict(os.environ, {
                "PAYPAL_PARTNER_BN_CODE": "BNTEST", "PAYPAL_API_BASE": "https://api-m.paypal.test"}), \
                unittest.mock.patch.object(paypal, "token", return_value="access-token"), \
                unittest.mock.patch.object(paypal, "_request", return_value={
                    "payout_item_id": "PAYOUT123"}) as request:
            answer = paypal.release_funds("CAP123456")
            self.assertEqual(answer["payout_item_id"], "PAYOUT123")
            args, kwargs = request.call_args
            self.assertEqual(args[0], "POST")
            self.assertEqual(args[1], "https://api-m.paypal.test/v1/payments/referenced-payouts-items")
            self.assertEqual(kwargs["token"], "access-token")
            self.assertEqual(kwargs["body"], {
                "reference_id": "CAP123456", "reference_type": "TRANSACTION_ID"})
            self.assertEqual(kwargs["headers"]["PayPal-Partner-Attribution-Id"], "BNTEST")
        with self.assertRaises(paypal.PayPalError):
            paypal.release_funds("bad id")


if __name__ == "__main__":
    unittest.main()
