"""Star reviews between the buyer and the seller of one paid card sale."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as web  # noqa: E402
from grader import accounts, agreements, profiles, sellers, userreviews  # noqa: E402


class UserReviewsTest(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self._patch = unittest.mock.patch.dict(os.environ, {"CARDER_DATA": self._temp.name})
        self._patch.start()
        self.addCleanup(self._patch.stop)
        self.alice = {"id": "alice-id", "email": "alice@example.com", "name": "Alice"}
        self.bob = {"id": "bob-id", "email": "bob@example.com", "name": "Bob"}
        self.carol = {"id": "carol-id", "email": "carol@example.com", "name": "Carol"}
        for user in (self.alice, self.bob, self.carol):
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

    def add_card(self, user, for_sale=False):
        payload = {
            "game": "sports", "set": "1986-87 Fleer", "number": "57",
            "name": "Michael Jordan", "year": "1986-87", "scale": "psa",
            "grade": 9.0, "side": "front",
            "subgrades": {"centering": 9.5, "corners": 9.0, "edges": 9.0, "surface": 9.0},
        }
        accounts.add(user["id"], dict(payload, side="back"), side="back")
        front = accounts.add(user["id"], payload, side="front")[0]
        if for_sale:
            accounts.set_for_sale(user["id"], front["id"], True)
        return next(row for row in accounts.read(user["id"]) if row["id"] == front["id"])

    def save_sale(self, order_id="SALEORDER126", card_id="card-1"):
        sale = {
            "card_id": card_id, "title": "1986-87 Fleer Michael Jordan #57",
            "seller_key": self.alice_key, "buyer_key": self.bob_key,
            "amount": "150.00", "paid_at": "2026-12-20T00:00:00Z",
        }
        sellers.save_sale(order_id, sale)
        return sale

    def sell_card(self, order_id="SALEORDER126"):
        card = self.add_card(self.alice, for_sale=True)
        self.save_sale(order_id, card["id"])
        accounts.mark_sold_by_key(self.alice_key, card["id"], {
            "buyer_key": self.bob_key, "amount": "150.00",
            "paid_at": "2026-12-20T00:00:00Z"})
        return card

    def test_buyer_and_seller_review_each_other_only(self):
        self.save_sale()
        bob = self.client_for(self.bob)
        res = bob.post("/deal-review/SALEORDER126", data={
            "stars": "5", "text": "Fast shipping and safe packing.", "back": "/dashboard"})
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], "/dashboard?deal_review=ok")

        summary = userreviews.summary_for(self.alice_key)
        self.assertEqual(summary["count"], 1)
        self.assertEqual(summary["average"], 5.0)
        self.assertEqual(summary["as_seller"]["count"], 1)
        self.assertEqual(summary["as_buyer"]["count"], 0)
        bob_summary = userreviews.summary_for(self.bob_key)
        self.assertEqual(bob_summary["count"], 0)

        # The seller reviews the buyer.
        alice = self.client_for(self.alice)
        res = alice.post("/deal-review/SALEORDER126", data={
            "stars": "4", "text": "Paid right away.", "back": "/trade"})
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], "/trade?deal_review=ok")
        bob_summary = userreviews.summary_for(self.bob_key)
        self.assertEqual(bob_summary["count"], 1)
        self.assertEqual(bob_summary["average"], 4.0)
        self.assertEqual(bob_summary["as_buyer"]["count"], 1)
        self.assertEqual(userreviews.summary_for(self.alice_key)["count"], 1)

        # A third account, an unknown sale and a visitor who is not signed in are refused.
        carol = self.client_for(self.carol)
        res = carol.post("/deal-review/SALEORDER126", data={"stars": "1", "text": "Bad"})
        self.assertEqual(res.status_code, 302)
        self.assertIn("deal_review=bad", res.headers["Location"])
        self.assertEqual(userreviews.summary_for(self.alice_key)["count"], 1)
        res = bob.post("/deal-review/SALEORDER999", data={"stars": "5"})
        self.assertIn("deal_review=notfound", res.headers["Location"])
        res = self.client_for().post("/deal-review/SALEORDER126", data={"stars": "5"})
        self.assertEqual(res.status_code, 302)
        self.assertIn("/login", res.headers["Location"])

        # Bad stars and contact details are refused.
        for data, code in (({"stars": "0"}, "stars"), ({"stars": "6"}, "stars"),
                           ({"stars": "five"}, "stars"),
                           ({"stars": "5", "text": "Mail me at bob@example.com"}, "contact"),
                           ({"stars": "5", "text": "Call 555-123-4567"}, "contact")):
            res = bob.post("/deal-review/SALEORDER126", data=dict(data, back="/dashboard"))
            self.assertIn("deal_review=" + code, res.headers["Location"], data)

        # A second review from the same side replaces the first one.
        res = bob.post("/deal-review/SALEORDER126", data={"stars": "3", "text": "It was okay."})
        self.assertEqual(res.headers["Location"], "/dashboard?deal_review=ok")
        summary = userreviews.summary_for(self.alice_key)
        self.assertEqual(summary["count"], 1)
        self.assertEqual(summary["average"], 3.0)
        saved = userreviews.review_on("SALEORDER126", "buyer")
        self.assertEqual(saved["stars"], 3)
        self.assertEqual(saved["text"], "It was okay.")
        self.assertNotIn("email", saved)
        self.assertNotIn("bob@example.com", str(saved))

    def test_trade_page_shows_rating_and_recent_reviews(self):
        self.add_card(self.alice, for_sale=True)
        anon = self.client_for()
        html = anon.get("/trade").get_data(as_text=True)
        self.assertNotIn("rating-pill", html)
        self.save_sale()
        userreviews.submit("SALEORDER126", self.bob_key, 5, "Card as described.")
        html = anon.get("/trade").get_data(as_text=True)
        self.assertIn("rating-pill", html)
        self.assertIn("★ 5.0", html)
        self.assertIn("1 sale review", html)
        self.assertIn("Sale reviews (1)", html)
        self.assertIn("Card as described.", html)
        self.assertIn("Bob", html)
        self.assertNotIn("bob@example.com", html)

    def test_dashboard_lists_pending_and_received_reviews(self):
        self.save_sale()
        bob = self.client_for(self.bob)
        html = bob.get("/dashboard").get_data(as_text=True)
        self.assertIn("Sale reviews with other users", html)
        self.assertIn("/deal-review/SALEORDER126", html)
        self.assertIn("Your rating for Alice", html)
        self.assertIn("Rate your paid sales", html)
        self.assertIn("No one has reviewed you yet", html)

        bob.post("/deal-review/SALEORDER126", data={"stars": "5", "text": "Smooth sale.",
                                                    "back": "/dashboard"})
        html = bob.get("/dashboard?deal_review=ok").get_data(as_text=True)
        self.assertIn("Your sale review is saved.", html)
        self.assertNotIn("/deal-review/SALEORDER126", html)
        self.assertIn("No one has reviewed you yet", html)

        # Alice received Bob's review and can rate Bob.
        alice = self.client_for(self.alice)
        html = alice.get("/dashboard").get_data(as_text=True)
        self.assertIn("/deal-review/SALEORDER126", html)
        self.assertIn("Your rating for Bob", html)
        self.assertIn("as seller · from Bob", html)
        self.assertIn("Smooth sale.", html)
        self.assertIn("★ 5.0", html)

    def test_sold_card_page_shows_review_form(self):
        card = self.sell_card()
        bob = self.client_for(self.bob)
        url = "/trade/card/%s/%s" % (self.alice_key, card["id"])
        page = bob.get(url)
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        self.assertIn("Sale review", html)
        self.assertIn("Your rating for Alice", html)
        self.assertIn("/deal-review/SALEORDER126", html)
        self.assertIn('name="back" value="%s"' % url, html)
        self.assertNotIn("Seller rating:", html)

        res = bob.post("/deal-review/SALEORDER126", data={"stars": "4", "text": "Good card.",
                                                          "back": url})
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], url + "?deal_review=ok")
        html = bob.get(url + "?deal_review=ok").get_data(as_text=True)
        self.assertIn("Thank you. Your sale review is saved.", html)
        self.assertIn("Your review:", html)
        self.assertIn("Good card.", html)
        self.assertIn("Seller rating:", html)
        self.assertIn("Change review", html)

        # The seller sees the review form too, about the buyer.
        alice = self.client_for(self.alice)
        html = alice.get(url).get_data(as_text=True)
        self.assertIn("Your rating for Bob", html)

        # A visitor who is not part of the sale cannot open the sold card.
        self.assertEqual(self.client_for(self.carol).get(url).status_code, 404)
        self.assertEqual(self.client_for().get(url).status_code, 404)

    def test_unsafe_back_link_falls_back_to_dashboard(self):
        self.save_sale()
        bob = self.client_for(self.bob)
        for back in ("https://evil.example/x", "//evil.example", "/\\evil"):
            res = bob.post("/deal-review/SALEORDER126", data={"stars": "5", "back": back})
            self.assertEqual(res.headers["Location"], "/dashboard?deal_review=ok")

    def test_no_review_for_a_direct_sale_without_a_buyer(self):
        card = self.add_card(self.alice, for_sale=True)
        accounts.mark_sold_direct(self.alice["id"], card["id"])
        self.assertIsNone(userreviews.for_card(self.alice_key, card["id"]))
        bob = self.client_for(self.bob)
        html = bob.get("/dashboard").get_data(as_text=True)
        self.assertNotIn("/deal-review/", html)


if __name__ == "__main__":
    unittest.main()
