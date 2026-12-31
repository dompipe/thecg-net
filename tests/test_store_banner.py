"""Tests for store banners: one store name, invite-only seats, head approval and $10 seat passes."""

import json
import os
import sys
import tempfile
import threading
import unittest
import unittest.mock
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as web  # noqa: E402
from grader import accounts, agreements, analytics, profiles, sellers, stores, usage  # noqa: E402


class StoreBannerTest(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self._patch = unittest.mock.patch.dict(os.environ, {"CARDER_DATA": self._temp.name})
        self._patch.start()
        self.addCleanup(self._patch.stop)
        self.alice = {"id": "alice-google-id", "email": "alice@example.com", "name": "Alice",
                      "picture": "https://example.com/a.png"}
        self.bob = {"id": "bob-google-id", "email": "bob@example.com", "name": "Bob",
                    "picture": "https://example.com/b.png"}
        self.carol = {"id": "carol-google-id", "email": "carol@example.com", "name": "Carol",
                      "picture": "https://example.com/c.png"}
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

    def make_store(self, user=None, name="Main Street Cards"):
        client = self.client_for(user or self.alice)
        res = client.post("/store/create", data={"name": name})
        self.assertEqual(res.status_code, 302, res.get_data(as_text=True))
        location = res.headers["Location"]
        self.assertTrue(location.startswith("/banner/"), location)
        token = location.rsplit("/", 1)[1]
        store = stores.find_by_invite(token)
        self.assertIsNotNone(store)
        return client, store, token

    def add_card(self, user, for_sale=False):
        payload = {"game": "sports", "set": "1986-87 Fleer", "number": "57",
                   "name": "Michael Jordan", "year": "1986-87", "scale": "psa",
                   "grade": 9.0, "side": "front",
                   "subgrades": {"centering": 9.5, "corners": 9.0, "edges": 9.0, "surface": 9.0}}
        accounts.add(user["id"], dict(payload, side="back"), side="back")
        front = accounts.add(user["id"], payload, side="front")[0]
        if for_sale:
            accounts.set_for_sale(user["id"], front["id"], True)
        return next(row for row in accounts.read(user["id"]) if row["id"] == front["id"])

    def test_store_page_needs_sign_in_and_a_name(self):
        anon = self.client_for()
        res = anon.get("/store")
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], "/login?next=/store")
        alice = self.client_for(self.alice)
        html = alice.get("/store").get_data(as_text=True)
        plain = " ".join(html.split())
        for text in ("Create a store banner", "Store name", "One name for payment",
                     "Invite only", "month pass"):
            self.assertIn(text, plain, text)
        self.assertIn('action="/store/create"', html)
        res = alice.post("/store/create", data={"name": " "})
        self.assertEqual(res.status_code, 400)
        self.assertIn("type the store name", res.get_data(as_text=True))
        self.assertEqual(stores.list_stores(), [])

    def test_invite_link_opens_the_banner_and_the_head_creates_the_store(self):
        alice, store, token = self.make_store()
        self.assertEqual(store["name"], "Main Street Cards")
        self.assertEqual(store["head"], self.alice_key)
        head_seat = stores.seat_of(store, self.alice_key)
        self.assertEqual(head_seat["role"], "head")
        self.assertEqual(head_seat["status"], "active")
        self.assertNotEqual(token, store["key"])
        self.assertGreaterEqual(len(token), 12)
        # Bad invite links open nothing.
        self.assertEqual(self.client_for().get("/banner/not-a-real-token-123").status_code, 404)
        self.assertEqual(self.client_for(self.alice).get("/banner/not-a-real-token-123").status_code, 404)
        html = self.client_for().get("/banner/not-a-real-token-123").get_data(as_text=True)
        self.assertIn("This invite link is not valid", html)
        # Alice opening /store again goes to her banner, and a second store is refused.
        self.assertEqual(alice.get("/store").headers["Location"], "/banner/" + token)
        res = alice.post("/store/create", data={"name": "Second Store"})
        self.assertEqual(res.status_code, 400)
        self.assertIn("already in the store Main Street Cards", res.get_data(as_text=True))
        # The store is not listed on the public pages.
        trade = self.client_for().get("/trade").get_data(as_text=True)
        self.assertNotIn(token, trade)
        self.assertNotIn("Main Street Cards", trade)
        # The nav and dashboard lead a signed-in person to /store.
        dashboard = alice.get("/dashboard").get_data(as_text=True)
        self.assertIn('href="/store"', dashboard)
        self.assertIn("Main Street Cards", dashboard)
        self.assertIn("Open store banner", dashboard)
        self.assertIn("/banner/" + token, dashboard)

    def test_store_file_holds_no_google_account_id(self):
        _, store, token = self.make_store()
        self.client_for(self.bob).post("/banner/" + token + "/join")
        raw = (stores.folder() / (store["key"] + ".json")).read_text(encoding="utf-8")
        for secret in ("alice-google-id", "bob-google-id"):
            self.assertNotIn(secret, raw)
        self.assertIn(self.alice_key, raw)
        self.assertIn(self.bob_key, raw)
        self.assertIn(usage.key(self.bob["id"]), raw)

    def test_anonymous_visitor_with_invite_is_sent_to_sign_in_with_next(self):
        _, _, token = self.make_store()
        anon = self.client_for()
        res = anon.get("/banner/" + token)
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)
        plain = " ".join(html.split())
        for text in ("Main Street Cards", "Invite only", "Sign in with Google to ask to join",
                     "Head of the store", "Alice"):
            self.assertIn(text, plain, text)
        self.assertIn('href="/login?next=/banner/' + token + '"', html)
        self.assertNotIn("alice@example.com", html)
        # Only known payment, store and banner paths are kept for the sign-in return.
        self.assertEqual(web._login_next("/banner/" + token), "/banner/" + token)
        self.assertEqual(web._login_next("/store"), "/store")
        self.assertEqual(web._login_next("/banner/../etc"), "")
        self.assertEqual(web._login_next("https://evil.example"), "")
        self.assertEqual(web._login_next("/dashboard"), "")

    def test_new_google_account_joins_from_the_invite_link_then_asks_for_a_seat(self):
        _, _, token = self.make_store()
        dave = {"id": "dave-google-id", "email": "dave@example.com", "name": "Dave"}
        client = self.client_for()
        with unittest.mock.patch.object(web.googleauth, "configured", return_value=True), \
                unittest.mock.patch.object(web.googleauth, "login_url",
                                           return_value="https://google.test/auth"):
            page = client.get("/login?next=/banner/" + token)
            self.assertEqual(page.status_code, 200)
            res = client.get("/auth/google")
        self.assertEqual(res.status_code, 302)
        with client.session_transaction() as sess:
            state = sess["oauth_state"]
            self.assertEqual(sess["login_next"], "/banner/" + token)
        with unittest.mock.patch.object(web.googleauth, "read_code", return_value=dave):
            res = client.get("/auth/google/callback?state=%s&code=CODE1" % state)
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], "/join")
        res = client.post("/join", data={"agree": "1"})
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], "/banner/" + token)
        html = client.get("/banner/" + token).get_data(as_text=True)
        plain = " ".join(html.split())
        self.assertIn("Ask to join Main Street Cards", plain)
        self.assertIn("dave@example.com", plain)
        res = client.post("/banner/" + token + "/join")
        self.assertEqual(res.status_code, 302)
        self.assertIn("join=requested", res.headers["Location"])
        html = client.get("/banner/" + token).get_data(as_text=True)
        self.assertIn("Request sent", html)
        self.assertIn("Waiting for the head", html)
        store = stores.find_by_invite(token)
        seat = stores.seat_of(store, profiles.key(dave["id"]))
        self.assertEqual(seat["status"], "pending")
        self.assertEqual(seat["name"], "Dave")
        self.assertEqual(seat["email"], "dave@example.com")
        self.assertNotIn(self.bob_key, [item["key"] for item in store["seats"]])

    def test_head_sees_who_asked_and_approves_or_removes_a_seat(self):
        alice, _, token = self.make_store()
        bob = self.client_for(self.bob)
        res = bob.post("/banner/" + token + "/join")
        self.assertEqual(res.status_code, 302)
        # Before approval, Bob cannot approve himself or see the head's tools.
        res = bob.post("/banner/" + token + "/approve", data={"seat": self.bob_key})
        self.assertEqual(res.status_code, 403)
        html = bob.get("/banner/" + token).get_data(as_text=True)
        self.assertIn("Request sent", html)
        self.assertNotIn('id="invite"', html)
        self.assertNotIn("alice@example.com", html)
        # The head sees the request with the name and Google email of who asked.
        html = alice.get("/banner/" + token).get_data(as_text=True)
        for text in ("Requests to join", "Bob", "bob@example.com", "Approve", "Decline",
                     'id="invite"'):
            self.assertIn(text, html, text)
        # The head approves the seat in another step.
        res = alice.post("/banner/" + token + "/approve", data={"seat": self.bob_key})
        self.assertEqual(res.status_code, 302)
        self.assertIn("seat=approved", res.headers["Location"])
        self.assertEqual(stores.seat_of(stores.find_by_invite(token), self.bob_key)["status"], "active")
        with unittest.mock.patch.object(web.paypal, "configured", return_value=True):
            html = bob.get("/banner/" + token).get_data(as_text=True)
        plain = " ".join(html.split())
        for text in ("Seats", "Bob", "Not paid", "Pay $10 for 30 days", "Head"):
            self.assertIn(text, plain, text)
        self.assertNotIn('id="invite"', html)
        self.assertNotIn("Requests to join", html)
        self.assertNotIn("/paypal/seat/" + self.alice_key, html)
        self.assertIn("/paypal/seat/" + self.bob_key, html)
        self.assertNotIn("alice@example.com", html)
        # The head sees the invite link and a pay button for every seat.
        with unittest.mock.patch.object(web.paypal, "configured", return_value=True):
            html = alice.get("/banner/" + token).get_data(as_text=True)
        self.assertIn('id="invite-url"', html)
        self.assertIn(web._site_base() + "/banner/" + token, html)
        self.assertIn("/paypal/seat/" + self.bob_key, html)
        self.assertIn("/paypal/seat/" + self.alice_key, html)
        # The head seat stays; another seat can be removed by the head.
        res = alice.post("/banner/" + token + "/remove", data={"seat": self.alice_key})
        self.assertEqual(res.status_code, 302)
        self.assertIn("seat=missing", res.headers["Location"])
        self.assertEqual(stores.seat_of(stores.find_by_invite(token), self.alice_key)["role"], "head")
        res = bob.post("/banner/" + token + "/remove", data={"seat": self.alice_key})
        self.assertEqual(res.status_code, 403)
        res = alice.post("/banner/" + token + "/remove", data={"seat": self.bob_key})
        self.assertEqual(res.status_code, 302)
        self.assertIsNone(stores.seat_of(stores.find_by_invite(token), self.bob_key))

    def test_separation_one_store_per_account_and_only_the_head_approves(self):
        alice, _, token = self.make_store()
        carol_client, carol_store, carol_token = self.make_store(self.carol, "Carol's Cards")
        bob = self.client_for(self.bob)
        bob.post("/banner/" + token + "/join")
        alice.post("/banner/" + token + "/approve", data={"seat": self.bob_key})
        # Bob cannot ask Carol for a seat: one account holds one seat in one store.
        res = bob.post("/banner/" + carol_token + "/join")
        self.assertEqual(res.status_code, 302)
        self.assertIn("join=other", res.headers["Location"])
        html = bob.get("/banner/" + carol_token + "?join=other").get_data(as_text=True)
        self.assertIn("already in another store", html)
        self.assertIsNone(stores.seat_of(stores.find_by_invite(carol_token), self.bob_key))
        html = bob.get("/banner/" + carol_token).get_data(as_text=True)
        self.assertIn("One store at a time", html)
        self.assertIn("Carol&#39;s Cards", html)
        self.assertNotIn("Ask to join", html)
        # Carol cannot approve, decline or remove a seat in Alice's store.
        for action in ("approve", "decline", "remove"):
            res = carol_client.post("/banner/" + token + "/" + action, data={"seat": self.bob_key})
            self.assertEqual(res.status_code, 403, action)
        self.assertEqual(stores.seat_of(stores.find_by_invite(token), self.bob_key)["status"], "active")
        # Pending requests can be declined by the head.
        erin = {"id": "erin-google-id", "email": "erin@example.com", "name": "Erin"}
        erin_client = self.client_for(erin)
        erin_client.post("/banner/" + token + "/join")
        erin_key = profiles.key(erin["id"])
        self.assertIsNotNone(stores.seat_of(stores.find_by_invite(token), erin_key))
        res = erin_client.post("/banner/" + token + "/approve", data={"seat": erin_key})
        self.assertEqual(res.status_code, 403)
        res = alice.post("/banner/" + token + "/decline", data={"seat": erin_key})
        self.assertEqual(res.status_code, 302)
        self.assertIn("seat=declined", res.headers["Location"])
        self.assertIsNone(stores.seat_of(stores.find_by_invite(token), erin_key))
        # Carol's banner does not show Alice's seats or invite link.
        html = carol_client.get("/banner/" + carol_token).get_data(as_text=True)
        self.assertNotIn(token, html)
        self.assertNotIn(self.bob_key, html)
        self.assertNotIn("Main Street Cards", html)

    def test_head_pays_15_dollars_for_a_seat_under_the_store_name(self):
        alice, _, token = self.make_store()
        bob = self.client_for(self.bob)
        bob.post("/banner/" + token + "/join")
        alice.post("/banner/" + token + "/approve", data={"seat": self.bob_key})
        self.assertFalse(usage.status(self.bob)["pass_active"])
        carol = self.client_for(self.carol)
        self.assertEqual(carol.get("/paypal/seat/" + self.bob_key).status_code, 403)
        self.assertEqual(self.client_for().get("/paypal/seat/" + self.bob_key).headers["Location"],
                         "/login?next=/store")
        # A pending seat and an unknown seat cannot be paid for.
        erin = {"id": "erin-google-id", "email": "erin@example.com", "name": "Erin"}
        self.client_for(erin).post("/banner/" + token + "/join")
        erin_key = profiles.key(erin["id"])
        self.assertEqual(alice.get("/paypal/seat/" + erin_key).status_code, 404)
        self.assertEqual(alice.get("/paypal/seat/not-a-seat").status_code, 404)
        with unittest.mock.patch.object(web.paypal, "configured", return_value=True), \
                unittest.mock.patch.object(web.paypal, "create_order",
                                           return_value={"id": "ORDERSEAT01", "approve_url": "https://paypal.test/seat"}) as create, \
                unittest.mock.patch.object(web.paypal, "capture_order",
                                           return_value={"status": "COMPLETED"}):
            res = alice.get("/paypal/seat/" + self.bob_key)
            self.assertEqual(res.status_code, 302)
            self.assertEqual(res.headers["Location"], "https://paypal.test/seat")
            self.assertEqual(create.call_args[0][0], "10.00")
            self.assertEqual(create.call_args[0][1], "Main Street Cards seat: Bob")
            order = sellers.read_order("ORDERSEAT01")
            self.assertEqual(order["purpose"], "seat")
            self.assertEqual(order["store_name"], "Main Street Cards")
            self.assertEqual(order["seat_usage"], usage.key(self.bob["id"]))
            self.assertEqual(order["user_key"], self.alice_key)
            # Another signed-in account cannot capture this order.
            res = carol.get("/paypal/return?token=ORDERSEAT01")
            self.assertEqual(res.status_code, 302)
            self.assertIn("pay=error", res.headers["Location"])
            self.assertFalse(usage.status(self.bob)["pass_active"])
            # The payer returns from PayPal: the seat's month pass gets 30 days.
            res = alice.get("/paypal/return?token=ORDERSEAT01")
            self.assertEqual(res.status_code, 302)
            self.assertEqual(res.headers["Location"], "/banner/" + token + "?pay=seat_ok")
            self.assertIsNone(sellers.read_order("ORDERSEAT01"))
        state = usage.status(self.bob)
        self.assertTrue(state["pass_active"])
        self.assertEqual(state["pass_days_left"], 30)
        self.assertFalse(usage.status(self.alice)["pass_active"])
        html = alice.get("/banner/" + token + "?pay=seat_ok").get_data(as_text=True)
        plain = " ".join(html.split())
        self.assertIn("Payment received.", plain)
        self.assertIn("Paid · until", plain)
        self.assertIn("30 days left", plain)
        # A seat can pay for itself, and a second payment adds 30 more days.
        with unittest.mock.patch.object(web.paypal, "configured", return_value=True), \
                unittest.mock.patch.object(web.paypal, "create_order",
                                           return_value={"id": "ORDERSEAT02", "approve_url": "https://paypal.test/seat2"}), \
                unittest.mock.patch.object(web.paypal, "capture_order",
                                           return_value={"status": "COMPLETED"}):
            res = bob.get("/paypal/seat/" + self.bob_key)
            self.assertEqual(res.status_code, 302)
            res = bob.get("/paypal/return?token=ORDERSEAT02")
            self.assertEqual(res.status_code, 302)
            self.assertEqual(res.headers["Location"], "/banner/" + token + "?pay=seat_ok")
        self.assertEqual(usage.status(self.bob)["pass_days_left"], 60)

    def test_seat_payment_cancel_not_ready_and_wrong_amount(self):
        alice, store, token = self.make_store()
        bob = self.client_for(self.bob)
        bob.post("/banner/" + token + "/join")
        alice.post("/banner/" + token + "/approve", data={"seat": self.bob_key})
        # PayPal not set up: the seat is sent back to the banner with a notice.
        with unittest.mock.patch.object(web.paypal, "configured", return_value=False):
            res = alice.get("/paypal/seat/" + self.bob_key)
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], "/banner/" + token + "?pay=notready")
        with unittest.mock.patch.object(web.paypal, "configured", return_value=True), \
                unittest.mock.patch.object(web.paypal, "create_order",
                                           return_value={"id": "ORDERSEATC1", "approve_url": "https://paypal.test/c"}):
            res = alice.get("/paypal/seat/" + self.bob_key)
            self.assertEqual(res.status_code, 302)
        res = alice.get("/paypal/cancel?token=ORDERSEATC1")
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], "/banner/" + token + "?pay=cancel")
        self.assertIsNone(sellers.read_order("ORDERSEATC1"))
        self.assertFalse(usage.status(self.bob)["pass_active"])
        # An order whose amount is not $10 credits nothing.
        sellers.save_order({"order_id": "ORDERSEATBAD", "user_key": self.alice_key,
                            "purpose": "seat", "amount": "5.00", "store_key": store["key"],
                            "seat_usage": usage.key(self.bob["id"])})
        with unittest.mock.patch.object(web.paypal, "configured", return_value=True), \
                unittest.mock.patch.object(web.paypal, "capture_order") as capture:
            res = alice.get("/paypal/return?token=ORDERSEATBAD")
        self.assertEqual(res.status_code, 302)
        self.assertIn("pay=error", res.headers["Location"])
        capture.assert_not_called()
        self.assertFalse(usage.status(self.bob)["pass_active"])

    def test_head_pays_for_all_seats_in_one_payment_under_the_store_name(self):
        alice, store, token = self.make_store()
        bob = self.client_for(self.bob)
        bob.post("/banner/" + token + "/join")
        alice.post("/banner/" + token + "/approve", data={"seat": self.bob_key})
        with unittest.mock.patch.object(web.paypal, "configured", return_value=True):
            html = alice.get("/banner/" + token).get_data(as_text=True)
        plain = " ".join(html.split())
        self.assertIn("Pay $20 for all 2 seats (30 days each)", plain)
        self.assertIn("/paypal/store/" + token, html)
        # Only the head can pay for the whole store.
        self.assertEqual(bob.get("/paypal/store/" + token).status_code, 403)
        self.assertEqual(self.client_for().get("/paypal/store/" + token).status_code, 302)
        with unittest.mock.patch.object(web.paypal, "configured", return_value=True), \
                unittest.mock.patch.object(web.paypal, "create_order",
                                           return_value={"id": "ORDERSTORE1", "approve_url": "https://paypal.test/store"}) as create, \
                unittest.mock.patch.object(web.paypal, "capture_order",
                                           return_value={"status": "COMPLETED"}):
            res = alice.get("/paypal/store/" + token)
            self.assertEqual(res.status_code, 302)
            self.assertEqual(res.headers["Location"], "https://paypal.test/store")
            self.assertEqual(create.call_args[0][0], "20.00")
            self.assertIn("Main Street Cards", create.call_args[0][1])
            self.assertIn("2 seats", create.call_args[0][1])
            order = sellers.read_order("ORDERSTORE1")
            self.assertEqual(order["purpose"], "store_seats")
            self.assertEqual(order["store_name"], "Main Street Cards")
            self.assertEqual(order["seat_usages"], [usage.key(self.alice["id"]), usage.key(self.bob["id"])])
            res = alice.get("/paypal/return?token=ORDERSTORE1")
            self.assertEqual(res.status_code, 302)
            self.assertEqual(res.headers["Location"], "/banner/" + token + "?pay=seats_ok")
            self.assertIsNone(sellers.read_order("ORDERSTORE1"))
        self.assertEqual(usage.status(self.alice)["pass_days_left"], 30)
        self.assertEqual(usage.status(self.bob)["pass_days_left"], 30)
        html = alice.get("/banner/" + token + "?pay=seats_ok").get_data(as_text=True)
        self.assertIn("Payment received.", html)
        self.assertIn("month pass of every seat", html)
        # A tampered amount never reaches PayPal capture and credits nothing.
        sellers.save_order({"order_id": "ORDERSTOREBAD", "user_key": self.alice_key,
                            "purpose": "store_seats", "amount": "20.00", "store_key": store["key"],
                            "seat_usages": [usage.key(self.bob["id"])]})
        usage_before = usage.status(self.bob)["pass_days_left"]
        with unittest.mock.patch.object(web.paypal, "configured", return_value=True), \
                unittest.mock.patch.object(web.paypal, "capture_order") as capture:
            res = alice.get("/paypal/return?token=ORDERSTOREBAD")
        self.assertIn("pay=error", res.headers["Location"])
        capture.assert_not_called()
        self.assertEqual(usage.status(self.bob)["pass_days_left"], usage_before)

    def test_pending_person_withdraws_and_a_seat_leaves_the_store(self):
        alice, _, token = self.make_store()
        bob = self.client_for(self.bob)
        bob.post("/banner/" + token + "/join")
        html = bob.get("/banner/" + token).get_data(as_text=True)
        self.assertIn("Withdraw my request", html)
        self.assertEqual(self.client_for().post("/banner/" + token + "/leave").status_code, 302)
        res = bob.post("/banner/" + token + "/leave")
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], "/banner/" + token + "?join=left")
        self.assertIsNone(stores.seat_of(stores.find_by_invite(token), self.bob_key))
        html = bob.get("/banner/" + token + "?join=left").get_data(as_text=True)
        self.assertIn("You are no longer in this store.", html)
        self.assertIn("Ask to join Main Street Cards", " ".join(html.split()))
        # A seat can leave too, but the head stays.
        bob.post("/banner/" + token + "/join")
        alice.post("/banner/" + token + "/approve", data={"seat": self.bob_key})
        html = bob.get("/banner/" + token).get_data(as_text=True)
        self.assertIn("Leave this store", html)
        self.assertNotIn("Leave this store", alice.get("/banner/" + token).get_data(as_text=True))
        res = alice.post("/banner/" + token + "/leave")
        self.assertIn("seat=missing", res.headers["Location"])
        self.assertEqual(stores.seat_of(stores.find_by_invite(token), self.alice_key)["role"], "head")
        res = bob.post("/banner/" + token + "/leave")
        self.assertEqual(res.status_code, 302)
        self.assertIsNone(stores.seat_of(stores.find_by_invite(token), self.bob_key))
        # After leaving, Bob can ask another store for a seat.
        carol = self.client_for(self.carol)
        carol_token = carol.post("/store/create", data={"name": "Carol's Cards"}).headers["Location"].rsplit("/", 1)[1]
        res = bob.post("/banner/" + carol_token + "/join")
        self.assertIn("join=requested", res.headers["Location"])

    def test_two_joins_at_the_same_time_keep_both_seats(self):
        _, store, _ = self.make_store()
        people = [{"id": "p%d-google-id" % i, "email": "p%d@example.com" % i, "name": "P%d" % i}
                  for i in range(4)]
        errors = []
        start = threading.Barrier(len(people))

        def ask(person):
            try:
                start.wait(timeout=5)
                stores.request_join(store["key"], person)
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=ask, args=(person,)) for person in people]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        self.assertEqual(errors, [])
        saved = stores.get(store["key"])
        keys = {seat["key"] for seat in saved["seats"]}
        for person in people:
            self.assertIn(profiles.key(person["id"]), keys)
        self.assertEqual(len(saved["seats"]), 1 + len(people))

    def test_store_text_has_no_control_characters_and_keys_are_exact(self):
        self.assertEqual(stores._clean("AB\x00CD\x07EF", 60), "AB CD EF")
        self.assertEqual(stores._clean("  Main\t\tStreet \n Cards  ", 60), "Main Street Cards")
        self.assertFalse(stores.valid_key("0123456789abcdef\n"))
        self.assertFalse(stores.invite_ok("abcdefghijkl\n"))

    def test_store_payment_return_paths_after_refresh_and_wrong_payer(self):
        alice, _, token = self.make_store()
        bob = self.client_for(self.bob)
        bob.post("/banner/" + token + "/join")
        alice.post("/banner/" + token + "/approve", data={"seat": self.bob_key})
        # A missing order with no store payment in this session goes to the trade page.
        self.assertEqual(alice.get("/paypal/return?token=NOSUCHORDER").headers["Location"],
                         "/trade?pay=error")
        with unittest.mock.patch.object(web.paypal, "configured", return_value=True), \
                unittest.mock.patch.object(web.paypal, "create_order",
                                           return_value={"id": "ORDERSEATR1", "approve_url": "https://paypal.test/r"}), \
                unittest.mock.patch.object(web.paypal, "capture_order",
                                           return_value={"status": "COMPLETED"}):
            res = alice.get("/paypal/seat/" + self.bob_key)
            self.assertEqual(res.status_code, 302)
            # A wrong payer goes back to the banner, and the order stays open.
            res = bob.get("/paypal/return?token=ORDERSEATR1")
            self.assertEqual(res.headers["Location"], "/banner/" + token + "?pay=error")
            self.assertIsNotNone(sellers.read_order("ORDERSEATR1"))
            res = alice.get("/paypal/return?token=ORDERSEATR1")
            self.assertEqual(res.headers["Location"], "/banner/" + token + "?pay=seat_ok")
            # A refresh after the payment shows a calm notice on the banner.
            res = alice.get("/paypal/return?token=ORDERSEATR1")
            self.assertEqual(res.headers["Location"], "/banner/" + token + "?pay=done")
            html = alice.get("/banner/" + token + "?pay=done").get_data(as_text=True)
            self.assertIn("No open payment was found.", html)
            self.assertIn("Paid · until", html)

    def test_unpaid_seat_cannot_grade_or_sell_until_it_pays(self):
        alice, _, token = self.make_store()
        bob = self.client_for(self.bob)
        bob.post("/banner/" + token + "/join")
        # A pending request is not a seat yet: Bob keeps the normal free tier.
        pending = bob.get("/api/quota").get_json()["quota"]
        self.assertFalse(pending["seat_blocked"])
        res = bob.post("/api/analyze", json={})
        self.assertEqual(res.status_code, 400)
        # The head is a seat too: Alice has not paid, so grading is blocked.
        alice_quota = alice.get("/api/quota").get_json()["quota"]
        self.assertTrue(alice_quota["seat_blocked"])
        self.assertEqual(alice_quota["seat_pay_url"], "/paypal/seat/" + self.alice_key)
        res = alice.post("/api/grade", json={})
        self.assertEqual(res.status_code, 402)
        self.assertIn("store seat", res.get_json()["error"])
        # The head approves Bob. Bob is now an active seat with no paid month.
        alice.post("/banner/" + token + "/approve", data={"seat": self.bob_key})
        quota = bob.get("/api/quota").get_json()["quota"]
        self.assertTrue(quota["seat_blocked"])
        self.assertEqual(quota["seat_pay_url"], "/paypal/seat/" + self.bob_key)
        self.assertEqual(quota["store_banner_url"], "/banner/" + token)
        for path in ("/api/analyze", "/api/grade", "/api/usage/time"):
            res = bob.post(path, json={})
            self.assertEqual(res.status_code, 402, path)
            body = res.get_json()
            self.assertIn("no paid month", body["error"], path)
            self.assertTrue(body["seat_blocked"], path)
            self.assertEqual(body["pay_url"], "/paypal/seat/" + self.bob_key, path)
            self.assertIn("Pay $10 for 30 days", body["error"], path)
        # No free cards and no open listing for an unpaid seat.
        card = self.add_card(self.bob)
        res = bob.post("/api/sell/%s" % card["id"], json={"for_sale": True})
        self.assertEqual(res.status_code, 402)
        self.assertIn("put cards up for sale", res.get_json()["error"])
        own = next(row for row in accounts.read(self.bob["id"]) if row["id"] == card["id"])
        self.assertFalse(own["for_sale"])
        res = bob.post("/api/sell/%s" % card["id"], json={"for_sale": False})
        self.assertEqual(res.status_code, 200)
        # Saving a card cannot put it up for sale or mark it sold for a blocked seat.
        res = bob.post("/api/list", json={"card": {"name": "Bypass", "number": "99",
                                                    "grade": 9.0, "for_sale": True,
                                                    "sold": {"buyer_key": "x"}}})
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        bypass = next(row for row in res.get_json()["cards"] if row["name"] == "Bypass")
        self.assertFalse(bypass["for_sale"])
        self.assertIsNone(bypass["sold"])
        # Every page tells the seat why grading and selling wait and links to its payment.
        with unittest.mock.patch.object(web.paypal, "configured", return_value=True):
            for path, text in (("/grader", "Your store seat has no paid month"),
                               ("/dashboard", "Seat not paid"),
                               ("/list", "Your store seat has no paid month"),
                               ("/trade", "Seat not paid"),
                               ("/pay", "Your store seat has no paid month"),
                               ("/banner/" + token, "Your seat has no paid month")):
                res = bob.get(path)
                self.assertEqual(res.status_code, 200, path)
                html = res.get_data(as_text=True)
                self.assertIn(text, html, path)
                self.assertIn("/paypal/seat/" + self.bob_key, html, path)
        # A seat's regular pay links go to the store seat payment.
        with unittest.mock.patch.object(web.paypal, "configured", return_value=True), \
                unittest.mock.patch.object(web.paypal, "create_order") as create:
            for path in ("/paypal/pass", "/paypal/seller"):
                res = bob.get(path)
                self.assertEqual(res.status_code, 302, path)
                self.assertEqual(res.headers["Location"], "/paypal/seat/" + self.bob_key, path)
            create.assert_not_called()
        # Bob pays for his seat: grading and selling work again.
        with unittest.mock.patch.object(web.paypal, "configured", return_value=True), \
                unittest.mock.patch.object(web.paypal, "create_order",
                                           return_value={"id": "ORDERSEATG1", "approve_url": "https://paypal.test/g"}), \
                unittest.mock.patch.object(web.paypal, "capture_order",
                                           return_value={"status": "COMPLETED"}):
            res = bob.get("/paypal/seat/" + self.bob_key)
            self.assertEqual(res.status_code, 302)
            res = bob.get("/paypal/return?token=ORDERSEATG1")
            self.assertEqual(res.status_code, 302)
            self.assertEqual(res.headers["Location"], "/banner/" + token + "?pay=seat_ok")
        quota = bob.get("/api/quota").get_json()["quota"]
        self.assertFalse(quota["seat_blocked"])
        self.assertTrue(quota["pass_active"])
        res = bob.post("/api/sell/%s" % card["id"], json={"for_sale": True})
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        self.assertTrue(res.get_json()["for_sale"])
        res = bob.post("/api/card/details/%s" % card["id"], json={"price": "99.00"})
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        # Saving the card again from the grader keeps its for-sale state.
        res = bob.post("/api/list", json={"card": dict(card, for_sale=False)})
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        own = next(row for row in accounts.read(self.bob["id"]) if row["id"] == card["id"])
        self.assertTrue(own["for_sale"])
        # A paid seat passes the grading gate (an empty body is a normal 400 now).
        res = bob.post("/api/analyze", json={})
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.get_json()["error"], "no image supplied")
        # When the 30 days end, the seat is blocked again until it pays.
        target = usage.folder() / (usage.key(self.bob["id"]) + ".json")
        data = json.loads(target.read_text(encoding="utf-8"))
        data["pass_until"] = (datetime.now(timezone.utc) - timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        target.write_text(json.dumps(data), encoding="utf-8")
        quota = bob.get("/api/quota").get_json()["quota"]
        self.assertTrue(quota["seat_blocked"])
        self.assertEqual(quota["remaining_cards"], 0)
        self.assertEqual(bob.post("/api/analyze", json={}).status_code, 402)
        res = bob.post("/api/card/details/%s" % card["id"], json={"price": "1.00"})
        self.assertEqual(res.status_code, 402)
        own = next(row for row in accounts.read(self.bob["id"]) if row["id"] == card["id"])
        self.assertEqual("%.2f" % float(own["price"]), "99.00")
        # Leaving the store lifts the seat rule; Bob is a normal free-tier account again.
        res = bob.post("/banner/" + token + "/leave")
        self.assertEqual(res.status_code, 302)
        quota = bob.get("/api/quota").get_json()["quota"]
        self.assertFalse(quota["seat_blocked"])
        self.assertEqual(bob.post("/api/analyze", json={}).status_code, 400)

    def test_owner_and_paid_seller_month_are_not_seat_blocked(self):
        owner = {"id": "owner-google-id", "email": "baboonxiv@gmail.com", "name": "Owner"}
        profiles.save_profile(owner)
        agreements.record(owner)
        owner_client, _, owner_token = self.make_store(owner, "Owner Cards")
        quota = owner_client.get("/api/quota").get_json()["quota"]
        self.assertFalse(quota["seat_blocked"])
        self.assertTrue(quota["unlimited"])
        self.assertEqual(owner_client.post("/api/analyze", json={}).status_code, 400)
        html = owner_client.get("/banner/" + owner_token).get_data(as_text=True)
        self.assertIn("Owner · unlimited", html)
        self.assertNotIn("Your seat has no paid month", html)
        self.assertNotIn("No grading or selling", html)
        # A legacy paid seller month also counts as paid for the seat.
        alice, _, token = self.make_store()
        self.assertTrue(alice.get("/api/quota").get_json()["quota"]["seat_blocked"])
        html = alice.get("/banner/" + token).get_data(as_text=True)
        self.assertIn("Your seat has no paid month", html)
        sellers.mark_paid(self.alice, "LEGACYPAID1")
        self.assertFalse(alice.get("/api/quota").get_json()["quota"]["seat_blocked"])
        html = alice.get("/banner/" + token).get_data(as_text=True)
        self.assertIn("Paid this month", html)
        self.assertNotIn("Your seat has no paid month", html)
        self.assertNotIn("No grading or selling", html)

    def test_usage_pass_helpers_by_key_and_invite_paths_in_analytics(self):
        key_bob = usage.key(self.bob["id"])
        self.assertIsNone(usage.pass_end_by_key(key_bob))
        end = usage.credit_pass_by_key(key_bob)
        self.assertTrue(end)
        self.assertIsNotNone(usage.pass_end_by_key(key_bob))
        self.assertTrue(usage.status(self.bob)["pass_active"])
        with self.assertRaises(ValueError):
            usage.credit_pass_by_key("not-a-key")
        self.assertFalse(stores.invite_ok("short"))
        self.assertEqual(analytics.clean_path("/banner/secretToken123"), "/banner (store banner)")
