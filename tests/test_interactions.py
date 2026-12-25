"""Tests for Report Transaction and member feedback (stars, note, Positive/Negative)."""

import os
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as web  # noqa: E402
from grader import accounts, agreements, feedback, moderation, profiles, sellers  # noqa: E402


class InteractionsTest(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self._patch = unittest.mock.patch.dict(os.environ, {"CARDER_DATA": self._temp.name})
        self._patch.start()
        self.addCleanup(self._patch.stop)
        self.owner = {"id": "owner-id", "email": "baboonxiv@gmail.com", "name": "Owner"}
        self.alice = {"id": "alice-id", "email": "alice@example.com", "name": "Alice"}
        self.bob = {"id": "bob-id", "email": "bob@example.com", "name": "Bob"}
        self.carol = {"id": "carol-id", "email": "carol@example.com", "name": "Carol"}
        for person in (self.owner, self.alice, self.bob, self.carol):
            profiles.save_profile(person)
            agreements.record(person)
        self.alice_key = profiles.key(self.alice["id"])
        self.bob_key = profiles.key(self.bob["id"])
        self.carol_key = profiles.key(self.carol["id"])

    def client_for(self, user=None):
        client = web.app.test_client()
        if user:
            with client.session_transaction() as sess:
                sess["user"] = user
                sess["agreed"] = agreements.JOIN_VERSION
        return client

    def save_sale(self, order_id="SALEORDER500", card_id="card-1"):
        sale = {
            "card_id": card_id, "title": "1986-87 Fleer Michael Jordan #57",
            "seller_key": self.alice_key, "buyer_key": self.bob_key,
            "amount": "150.00", "paid_at": "2026-12-20T00:00:00Z",
        }
        sellers.save_sale(order_id, sale)
        return sale

    def add_card(self, user):
        payload = {
            "game": "sports", "set": "1986-87 Fleer", "number": "57",
            "name": "Michael Jordan", "year": "1986-87", "scale": "psa",
            "grade": 9.0, "side": "front",
            "subgrades": {"centering": 9.5, "corners": 9.0, "edges": 9.0, "surface": 9.0},
        }
        accounts.add(user["id"], dict(payload, side="back"), side="back")
        front = accounts.add(user["id"], payload, side="front")[0]
        return next(row for row in accounts.read(user["id"]) if row["id"] == front["id"])

    def test_dashboard_and_card_show_report_transaction_and_only_parties_open_it(self):
        self.save_sale()
        bob = self.client_for(self.bob)
        html = bob.get("/dashboard").get_data(as_text=True)
        self.assertIn("Report Transaction", html)
        self.assertIn("/report-transaction?order=SALEORDER500", html)
        alice = self.client_for(self.alice)
        self.assertIn("/report-transaction?order=SALEORDER500",
                      alice.get("/dashboard").get_data(as_text=True))

        self.assertEqual(self.client_for().get(
            "/report-transaction?order=SALEORDER500").status_code, 302)
        self.assertEqual(self.client_for(self.carol).get(
            "/report-transaction?order=SALEORDER500").status_code, 404)
        self.assertEqual(bob.get("/report-transaction?order=SALEORDER999").status_code, 404)

        page = bob.get("/report-transaction?order=SALEORDER500")
        self.assertEqual(page.status_code, 200)
        tx_html = page.get_data(as_text=True)
        for text in ("Report Transaction", "SALEORDER500", "Michael Jordan", "$150.00",
                     "Alice", "Buyer", "Send transaction report"):
            self.assertIn(text, tx_html)

        # The sold card page also links to Report Transaction for both parties.
        card = self.add_card(self.alice)
        accounts.set_for_sale(self.alice["id"], card["id"], True)
        self.save_sale("SALEORDER501", card["id"])
        accounts.mark_sold_by_key(self.alice_key, card["id"], {
            "buyer_key": self.bob_key, "amount": "150.00",
            "paid_at": "2026-12-20T00:00:00Z"})
        url = "/trade/card/%s/%s" % (self.alice_key, card["id"])
        self.assertIn("/report-transaction?order=SALEORDER501",
                      bob.get(url).get_data(as_text=True))

    def test_transaction_report_creates_moderation_complaint_with_decision_and_outcome(self):
        self.save_sale()
        bob = self.client_for(self.bob)
        res = bob.post("/report-transaction", data={
            "order": "SALEORDER500",
            "text": "The card arrived with a bent corner and the seller stopped replying.",
        })
        self.assertEqual(res.status_code, 302)
        self.assertIn("/report-transaction?order=SALEORDER500&sent=1", res.headers["Location"])
        complaints = moderation.list_complaints()
        self.assertEqual(len(complaints), 1)
        complaint = complaints[0]
        self.assertEqual(complaint["kind"], "transaction")
        self.assertEqual(complaint["order_id"], "SALEORDER500")
        self.assertEqual(complaint["target_key"], self.alice_key)
        self.assertEqual(complaint["reporter_key"], self.bob_key)
        self.assertEqual(complaint["reporter_role"], "buyer")
        self.assertEqual(complaint["transaction_title"], "1986-87 Fleer Michael Jordan #57")
        self.assertEqual(complaint["transaction_amount"], "$150.00")
        self.assertIn("bent corner", complaint["text"])

        # A second open report from the same buyer on the same order is refused.
        res = bob.post("/report-transaction", data={
            "order": "SALEORDER500", "text": "Reporting the same sale again."})
        self.assertEqual(res.status_code, 400)
        self.assertIn("already reported this transaction", res.get_data(as_text=True))
        self.assertEqual(len(moderation.list_complaints()), 1)

        # The seller can report the buyer for the same transaction.
        res = self.client_for(self.alice).post("/report-transaction", data={
            "order": "SALEORDER500", "text": "The buyer filed a false card damage claim."})
        self.assertEqual(res.status_code, 302)
        self.assertEqual(len(moderation.list_complaints()), 2)
        last = moderation.list_complaints()[0]
        self.assertEqual(last["target_key"], self.bob_key)
        self.assertEqual(last["reporter_role"], "seller")

        # Staff see the transaction details on the moderation page and in the modal data.
        owner = self.client_for(self.owner)
        html = owner.get("/moderation").get_data(as_text=True)
        for text in ("Transaction report #", "SALEORDER500", "Michael Jordan",
                     "$150.00", "bent corner", '"kind": "transaction"'):
            self.assertIn(text, html)
        self.assertIn("/moderation", html)

        # A non-party, a bad order and a too-short report are refused.
        carol = self.client_for(self.carol)
        res = carol.post("/report-transaction", data={
            "order": "SALEORDER500", "text": "Carol was not in this sale at all."})
        self.assertEqual(res.status_code, 404)
        res = self.client_for(self.alice).post("/report-transaction", data={
            "order": "SALEORDER501", "text": "Wrong transaction for this account."})
        self.assertEqual(res.status_code, 404)
        res = bob.post("/report-transaction", data={
            "order": "SALEORDER500", "text": "no"})
        self.assertEqual(res.status_code, 400)

        # The transaction complaint works with the existing moderation action flow.
        cid = complaint["id"]
        res = owner.post("/api/moderation/action", json={
            "user_key": self.alice_key, "action": "suspend", "complaint_id": cid,
            "decision": "Upheld transaction report", "outcome": "Seller suspended; buyer refunded"})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(moderation.get_complaint(cid)["status"], "reviewing")
        linked = moderation.actions_for_complaint(cid)
        self.assertEqual(len(linked), 1)
        self.assertEqual(linked[0]["outcome"], "Seller suspended; buyer refunded")
        html = owner.get("/moderation").get_data(as_text=True)
        self.assertIn("Upheld transaction report", html)
        self.assertIn("Seller suspended; buyer refunded", html)

    def test_feedback_stars_note_and_positive_negative_feeling_check(self):
        anon = self.client_for()
        res = anon.get("/feedback")
        self.assertEqual(res.status_code, 302)
        self.assertIn("/login?next=/feedback", res.headers["Location"])

        alice = self.client_for(self.alice)
        page = alice.get("/feedback")
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        for text in ("1. Stars", "2. Note", "3. After the stars and note: Positive or Negative",
                     "Did the stars and note get your feelings correctly?",
                     'value="positive"', 'value="negative"', "Send feedback"):
            self.assertIn(text, html)

        # Bad or missing fields are refused and nothing is saved.
        for data, message in (
            ({"stars": "", "note": "Good site.", "feeling": "positive"}, "Choose 1 to 5 stars"),
            ({"stars": "6", "note": "Good site.", "feeling": "positive"}, "Choose 1 to 5 stars"),
            ({"stars": "5", "note": "", "feeling": "positive"}, "Write a note"),
            ({"stars": "5", "note": "x" * 1001, "feeling": "positive"}, "Write a note"),
            ({"stars": "5", "note": "Good site.", "feeling": ""}, "Choose Positive or Negative"),
            ({"stars": "5", "note": "Good site.", "feeling": "maybe"}, "Choose Positive or Negative"),
        ):
            res = alice.post("/feedback", data=data)
            self.assertEqual(res.status_code, 400, data)
            self.assertIn(message, res.get_data(as_text=True))
        self.assertEqual(feedback.list_feedback(), [])

        res = alice.post("/feedback", data={
            "stars": "5", "note": "Fast grading and clear card reports.",
            "feeling": "positive"})
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], "/feedback?sent=1")
        rows = feedback.list_feedback()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["user_name"], "Alice")
        self.assertEqual(rows[0]["stars"], 5)
        self.assertEqual(rows[0]["note"], "Fast grading and clear card reports.")
        self.assertEqual(rows[0]["feeling"], "positive")
        html = alice.get("/feedback?sent=1").get_data(as_text=True)
        self.assertIn("Thank you. Your feedback is saved.", html)
        self.assertIn("Fast grading and clear card reports.", html)
        self.assertIn("Positive", html)

        # Bob sends a negative feeling check. Alice does not see Bob's feedback on her page.
        bob = self.client_for(self.bob)
        res = bob.post("/feedback", data={
            "stars": "2", "note": "Checkout was slow and hard to follow.",
            "feeling": "negative"})
        self.assertEqual(res.status_code, 302)
        self.assertEqual(len(feedback.list_feedback()), 2)
        self.assertEqual(feedback.summary(), {"total": 2, "positive": 1, "negative": 1,
                                              "average": 3.5})
        alice_html = alice.get("/feedback").get_data(as_text=True)
        self.assertIn("Fast grading and clear card reports.", alice_html)
        self.assertNotIn("Checkout was slow", alice_html)

        # Staff see the feedback, note and Positive/Negative markers on the moderation page.
        owner_html = self.client_for(self.owner).get("/moderation").get_data(as_text=True)
        for text in ("User feedback", "Fast grading and clear card reports.",
                     "Checkout was slow and hard to follow.",
                     "Positive 1", "Negative 1", "★ 3.50 average",
                     "Stars and note got their feelings correctly",
                     "Stars and note did not get their feelings correctly"):
            self.assertIn(text, owner_html)
        self.assertEqual(alice.get("/moderation").status_code, 404)


if __name__ == "__main__":
    unittest.main()
