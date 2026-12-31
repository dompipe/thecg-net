"""Tests for the trade page, score breakdowns, chat filter, seller fee and PayPal."""

import base64
import io
import json
import os
import re
from datetime import datetime, timedelta, timezone
import sys
import tempfile
import time
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as web  # noqa: E402
from grader import accounts, agreements, chat, moderation, offers, pictures, profiles, sellers, usage  # noqa: E402


def small_png() -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (6, 8), (30, 100, 170)).save(buf, "PNG")
    return buf.getvalue()


class TradeTest(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self._patch = unittest.mock.patch.dict(os.environ, {"CARDER_DATA": self._temp.name})
        self._patch.start()
        self.addCleanup(self._patch.stop)
        self.alice = {"id": "alice-id", "email": "alice@example.com", "name": "Alice",
                      "picture": "https://example.com/a.png"}
        self.bob = {"id": "bob-id", "email": "bob@example.com", "name": "Bob",
                    "picture": "https://example.com/b.png"}
        profiles.save_profile(self.alice)
        profiles.save_profile(self.bob)
        agreements.record(self.alice)
        agreements.record(self.bob)
        self.alice_key = profiles.key(self.alice["id"])
        self.bob_key = profiles.key(self.bob["id"])

    def client_for(self, user=None):
        client = web.app.test_client()
        if user:
            with client.session_transaction() as sess:
                sess["user"] = user
                sess["agreed"] = agreements.JOIN_VERSION
        return client

    def add_card(self, user, photo_name="", for_sale=False, name="Michael Jordan", number="57"):
        payload = {
            "game": "sports",
            "set": "1986-87 Fleer",
            "number": number,
            "name": name,
            "year": "1986-87",
            "scale": "psa",
            "grade": 9.0,
            "side": "front",
            "subgrades": {"centering": 9.5, "corners": 9.0, "edges": 9.0, "surface": 9.0},
            "photo": photo_name,
            "breakdown": {
                "centering": {"left_pct": 48.0, "right_pct": 52.0, "top_pct": 50.0,
                              "bottom_pct": 50.0, "deviation_x": 2.0, "deviation_y": 0.0,
                              "frame_source": "photo"},
                "corners": [{"id": "tl", "grade": 9.5}, {"id": "br", "grade": 9.0}],
                "edges": [{"id": "top", "grade": 9.0}],
                "surface": {"grade": 9.0, "count": 2, "specks": 1},
                "summary": ["PSA-style report", "Corners TL 9.5"],
            },
        }
        accounts.add(user["id"], dict(payload, side="back"), side="back")
        front = accounts.add(user["id"], payload, side="front")[0]
        if for_sale:
            accounts.set_for_sale(user["id"], front["id"], True)
        return next(row for row in accounts.read(user["id"]) if row["id"] == front["id"])

    def test_chat_blocks_contact_details_and_allows_card_talk(self):
        for good in ("Is the 1986-87 Fleer #57 still for sale?",
                     "PSA 9 cert 12345678 looks good.",
                     "What price do you want for this card?"):
            self.assertEqual(chat.contact_reason(good), "", good)
        for bad in ("email me at seller@example.com",
                    "call me on 555-123-4567",
                    "my number is 5551234567",
                    "add me on discord",
                    "whatsapp me",
                    "name at gmail dot com",
                    "see https://example.com/card",
                    "follow @cardtrader",
                    "send me your phone number"):
            self.assertEqual(chat.contact_reason(bad), chat.CONTACT_ERROR, bad)
            with self.assertRaises(ValueError):
                chat.clean_text(bad)

    def test_chat_routes_store_clean_messages_and_refuse_contact(self):
        bob = self.client_for(self.bob)
        alice = self.client_for(self.alice)
        # No trade link yet: chat is refused, and /chat goes back to Trade.
        self.assertEqual(bob.get("/chat?with=%s" % self.alice_key).status_code, 404)
        self.assertEqual(bob.get("/api/chat/%s" % self.alice_key).status_code, 404)
        self.assertEqual(bob.post("/api/chat/%s" % self.alice_key,
                                  json={"text": "Hello"}).status_code, 404)
        res = alice.get("/chat")
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], "/trade")

        # Alice has a card for sale, so Bob can talk to her about the trade.
        self.add_card(self.alice, for_sale=True)
        res = bob.get("/chat?with=%s" % self.alice_key)
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)
        self.assertIn("Back to Trade", html)
        self.assertNotIn("Choose a person to chat with", html)
        res = bob.post("/api/chat/%s" % self.alice_key, json={"text": "Hello about card #57"})
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        body = res.get_json()
        self.assertEqual(body["message"]["text"], "Hello about card #57")
        self.assertTrue(body["message"]["mine"])

        res = alice.get("/api/chat/%s" % self.bob_key)
        self.assertEqual(res.status_code, 200)
        messages = res.get_json()["messages"]
        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0]["name"], "Bob")
        self.assertNotIn("email", messages[0])

        res = bob.post("/api/chat/%s" % self.alice_key,
                       json={"text": "Mail me at bob@example.com"})
        self.assertEqual(res.status_code, 400)
        self.assertIn("Do not share email", res.get_json()["error"])
        self.assertEqual(len(alice.get("/api/chat/%s" % self.bob_key).get_json()["messages"]), 1)
        self.assertEqual(self.client_for().get("/api/chat/%s" % self.bob_key).status_code, 401)

        # Alice sees the chat on the Trade page and can reply.
        html = alice.get("/trade").get_data(as_text=True)
        self.assertIn("Your chats", html)
        self.assertIn("/chat?with=%s" % self.bob_key, html)

        # The chat stays open after Alice takes the card off sale.
        card = accounts.read(self.alice["id"])[0]
        accounts.set_for_sale(self.alice["id"], card["id"], False)
        self.assertEqual(bob.get("/api/chat/%s" % self.alice_key).status_code, 200)

    def test_chat_is_allowed_between_buyer_and_seller_after_a_sale(self):
        sellers.save_sale("SALEORDER123", {
            "seller_key": self.alice_key, "buyer_key": self.bob_key,
            "amount": "10.00", "paid_at": "2026-12-16T00:00:00Z"})
        bob = self.client_for(self.bob)
        self.assertEqual(bob.get("/chat?with=%s" % self.alice_key).status_code, 200)
        self.assertEqual(bob.get("/api/chat/%s" % self.alice_key).status_code, 200)
        html = bob.get("/dashboard").get_data(as_text=True)
        self.assertIn("Chat with seller", html)
        self.assertIn("/chat?with=%s" % self.alice_key, html)

    def test_buyer_can_chat_seller_after_a_sold_card_or_an_offer(self):
        card = self.add_card(self.alice, for_sale=True)
        offers.create(self.bob_key, "Bob", self.alice_key, card["id"], "50.00")
        accounts.set_for_sale(self.alice["id"], card["id"], False)
        bob = self.client_for(self.bob)
        self.assertEqual(bob.get("/chat?with=%s" % self.alice_key).status_code, 200)

    def test_chat_brings_up_card_photos_at_hand(self):
        photo = pictures.save(self.alice["id"], small_png(), "front")
        listed = self.add_card(self.alice, photo_name=photo.name, for_sale=True)
        private_photo = pictures.save(self.alice["id"], small_png(), "front")
        private = self.add_card(self.alice, name="Unlisted Card", photo_name=private_photo.name,
                                number="58")
        alice = self.client_for(self.alice)
        bob = self.client_for(self.bob)
        # Before any trade link, the chat photo route is closed.
        early = "/chat/photo/%s/%s/%s" % (self.alice_key, self.alice_key, listed["id"])
        self.assertEqual(bob.get(early).status_code, 404)
        # Bob sees Alice's card for sale in the picker at hand, but cannot open
        # the chat photo until it is brought up in the chat.
        html = bob.get("/chat?with=%s" % self.alice_key).get_data(as_text=True)
        self.assertIn("Card photos at hand", html)
        self.assertIn("Alice&#39;s cards for sale", html)
        self.assertIn("Michael Jordan", html)
        self.assertIn("/trade/photo/crop/%s/%s/plain" % (self.alice_key, listed["id"]), html)
        photo_url = "/chat/photo/%s/%s/%s" % (self.alice_key, self.alice_key, listed["id"])
        self.assertEqual(bob.get(photo_url).status_code, 404)
        # Bob brings up Alice's card photo with a caption.
        res = bob.post("/api/chat/%s" % self.alice_key,
                       json={"text": "Is this the one?",
                             "card": {"owner": self.alice_key, "id": listed["id"]}})
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        message = res.get_json()["message"]
        self.assertEqual(message["text"], "Is this the one?")
        self.assertEqual(message["card"]["photo_url"], photo_url)
        self.assertIn("Michael Jordan", message["card"]["name"])
        self.assertEqual(message["card"]["detail_url"],
                         "/trade/card/%s/%s" % (self.alice_key, listed["id"]))
        self.assertEqual(bob.get(photo_url).status_code, 200)
        # Alice sees the card photo message and can open the same photo.
        rows = alice.get("/api/chat/%s" % self.bob_key).get_json()["messages"]
        self.assertEqual(len(rows), 1)
        alice_url = "/chat/photo/%s/%s/%s" % (self.bob_key, self.alice_key, listed["id"])
        self.assertEqual(rows[0]["card"]["photo_url"], alice_url)
        self.assertEqual(alice.get(alice_url).status_code, 200)
        # Alice's chat brings up her own cards at hand, listed or not.
        html = alice.get("/chat?with=%s" % self.bob_key).get_data(as_text=True)
        self.assertIn("Your cards", html)
        self.assertIn("Unlisted Card", html)
        self.assertIn("/my-photo/crop/%s/plain" % private["id"], html)
        # Bob cannot bring up Alice's private card himself.
        res = bob.post("/api/chat/%s" % self.alice_key,
                       json={"card": {"owner": self.alice_key, "id": private["id"]}})
        self.assertEqual(res.status_code, 400)
        # Alice brings up her private card with no caption; Bob can see it.
        res = alice.post("/api/chat/%s" % self.bob_key,
                         json={"card": {"owner": self.alice_key, "id": private["id"]}})
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        sent = res.get_json()["message"]
        self.assertEqual(sent["text"], "")
        self.assertEqual(sent["card"]["detail_url"],
                         "/trade/card/%s/%s" % (self.alice_key, private["id"]))
        rows = bob.get("/api/chat/%s" % self.alice_key).get_json()["messages"]
        card_rows = [row for row in rows if row.get("card")]
        self.assertEqual(len(card_rows), 2)
        self.assertEqual(card_rows[1]["card"]["detail_url"], "")
        self.assertEqual(bob.get(card_rows[1]["card"]["photo_url"]).status_code, 200)
        # The contact filter still checks a card caption.
        res = bob.post("/api/chat/%s" % self.alice_key,
                       json={"text": "mail me at bob@example.com",
                             "card": {"owner": self.alice_key, "id": listed["id"]}})
        self.assertEqual(res.status_code, 400)

    def test_chat_picture_attachments_and_reporting_a_flagged_picture(self):
        self.add_card(self.alice, for_sale=True)
        owner = {"id": "owner-id", "email": "baboonxiv@gmail.com", "name": "Owner"}
        profiles.save_profile(owner)
        agreements.record(owner)
        alice = self.client_for(self.alice)
        bob = self.client_for(self.bob)
        owner_client = self.client_for(owner)
        png = small_png()

        # Bob attaches a picture to a message with a caption.
        res = bob.post("/api/chat/%s" % self.alice_key,
                       data={"text": "Here is a picture",
                             "photos": (io.BytesIO(png), "card.png")},
                       content_type="multipart/form-data")
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        message = res.get_json()["message"]
        self.assertEqual(message["text"], "Here is a picture")
        self.assertEqual(len(message["photos"]), 1)
        photo = message["photos"][0]
        photo_id = photo["id"]
        self.assertTrue(chat.valid_photo_id(photo_id))
        self.assertFalse(photo["flagged"])
        self.assertEqual(photo["url"], "/chat/attachment/%s/%s" % (self.alice_key, photo_id))
        stored = chat.photo_path(self.alice_key, self.bob_key, photo_id)
        self.assertTrue(stored.is_file())
        self.assertEqual(stored.suffix, ".webp")
        from PIL import Image
        with Image.open(stored) as picture:
            self.assertEqual(picture.format, "WEBP")

        # Both people in the chat can open the picture. Others cannot.
        self.assertEqual(bob.get(photo["url"]).status_code, 200)
        self.assertEqual(bob.get(photo["url"]).mimetype, "image/webp")
        alice_url = "/chat/attachment/%s/%s" % (self.bob_key, photo_id)
        self.assertEqual(alice.get(alice_url).status_code, 200)
        self.assertEqual(self.client_for().get(photo["url"]).status_code, 401)
        self.assertEqual(owner_client.get(photo["url"]).status_code, 404)
        rows = alice.get("/api/chat/%s" % self.bob_key).get_json()["messages"]
        self.assertEqual(rows[0]["photos"][0]["url"], alice_url)

        # A picture with no caption is a complete message.
        res = alice.post("/api/chat/%s" % self.bob_key,
                         data={"photos": (io.BytesIO(png), "reply.png")},
                         content_type="multipart/form-data")
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        reply = res.get_json()["message"]
        self.assertEqual(reply["text"], "")
        self.assertEqual(len(reply["photos"]), 1)

        # A bad file, too many files and a contact caption are refused with no leftover.
        res = bob.post("/api/chat/%s" % self.alice_key,
                       data={"photos": (io.BytesIO(b"not an image"), "bad.png")},
                       content_type="multipart/form-data")
        self.assertEqual(res.status_code, 400)
        before = set(stored.parent.iterdir())
        res = bob.post("/api/chat/%s" % self.alice_key,
                       data={"text": "mail me at bob@example.com",
                             "photos": (io.BytesIO(png), "card.png")},
                       content_type="multipart/form-data")
        self.assertEqual(res.status_code, 400)
        self.assertEqual(set(stored.parent.iterdir()), before)
        from werkzeug.datastructures import MultiDict
        too_many = MultiDict([("photos", (io.BytesIO(png), "p%d.png" % i)) for i in range(5)])
        res = bob.post("/api/chat/%s" % self.alice_key, data=too_many,
                       content_type="multipart/form-data")
        self.assertEqual(res.status_code, 400)

        # Alice flags Bob's picture. A picture report goes to moderation.
        res = alice.post("/api/chat/%s/photos/%s/report" % (self.bob_key, photo_id))
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        self.assertTrue(res.get_json()["flagged"])
        flagged_rows = [row for row in moderation.list_complaints()
                        if row.get("kind") == moderation.KIND_IMAGE]
        self.assertEqual(len(flagged_rows), 1)
        complaint = flagged_rows[0]
        self.assertEqual(complaint["reporter_key"], self.alice_key)
        self.assertEqual(complaint["target_key"], self.bob_key)
        self.assertEqual(complaint["photo_id"], photo_id)
        self.assertEqual(complaint["message_id"], message["id"])
        rows_bob = bob.get("/api/chat/%s" % self.alice_key).get_json()["messages"]
        self.assertTrue(rows_bob[0]["photos"][0]["flagged"])

        # The same person cannot flag the same picture twice.
        res = alice.post("/api/chat/%s/photos/%s/report" % (self.bob_key, photo_id))
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.get_json().get("already"))
        self.assertEqual(len([row for row in moderation.list_complaints()
                              if row.get("kind") == moderation.KIND_IMAGE]), 1)
        # Nobody reports their own picture, or a picture that is not there.
        res = bob.post("/api/chat/%s/photos/%s/report" % (self.alice_key, photo_id))
        self.assertEqual(res.status_code, 400)
        reply_id = reply["photos"][0]["id"]
        res = alice.post("/api/chat/%s/photos/%s/report" % (self.bob_key, reply_id))
        self.assertEqual(res.status_code, 400)
        res = alice.post("/api/chat/%s/photos/%s/report" % (self.bob_key, "0" * 16))
        self.assertEqual(res.status_code, 404)

        # Only moderation staff can see the flagged picture on the report.
        mod_url = "/moderation/chat-photo/%s" % complaint["id"]
        self.assertEqual(self.client_for().get(mod_url).status_code, 404)
        self.assertEqual(self.client_for(self.alice).get(mod_url).status_code, 404)
        self.assertEqual(owner_client.get(mod_url).status_code, 200)
        self.assertEqual(owner_client.get(mod_url).mimetype, "image/webp")
        html = owner_client.get("/moderation").get_data(as_text=True)
        self.assertIn("Picture report #", html)
        self.assertIn(mod_url, html)

    def test_chat_pushes_only_when_the_other_person_is_not_in_the_chat(self):
        self.add_card(self.alice, for_sale=True)
        alice = self.client_for(self.alice)
        bob = self.client_for(self.bob)
        with unittest.mock.patch.object(web.push, "send_user_push", return_value=1) as push_alert:
            res = bob.post("/api/chat/%s" % self.alice_key,
                           json={"text": "Is the card still for sale?"})
            self.assertEqual(res.status_code, 200)
            push_alert.assert_called_once()
            args, kwargs = push_alert.call_args
            self.assertEqual(args[0], self.alice_key)
            self.assertIn("New chat message from Bob", args[1])
            self.assertEqual(args[3], "/chat?with=" + self.bob_key)
            self.assertEqual(kwargs.get("tag"), "cg-chat")

            # Alice opens the chat page, so she sees new messages there. No push.
            push_alert.reset_mock()
            self.assertEqual(alice.get("/chat?with=%s" % self.bob_key).status_code, 200)
            self.assertEqual(bob.post("/api/chat/%s" % self.alice_key,
                                      json={"text": "Hello Alice"}).status_code, 200)
            push_alert.assert_not_called()

            # After Alice leaves the chat page, a new message sends a push again.
            chat.mark_present(self.alice_key, self.bob_key, self.alice_key,
                              now=time.time() - chat.PRESENT_SECONDS - 1)
            self.assertEqual(bob.post("/api/chat/%s" % self.alice_key,
                                      json={"text": "Are you still there?"}).status_code, 200)
            push_alert.assert_called_once()

    def test_buyer_can_chat_seller_after_card_is_marked_sold_to_buyer(self):
        card = self.add_card(self.alice, for_sale=True)
        accounts.mark_sold_by_key(self.alice_key, card["id"], {
            "buyer_key": self.bob_key, "amount": "75.00",
            "paid_at": "2026-12-20T00:00:00Z"})
        bob = self.client_for(self.bob)
        self.assertEqual(bob.get("/chat?with=%s" % self.alice_key).status_code, 200)
        self.assertEqual(bob.post("/api/chat/%s" % self.alice_key,
                                  json={"text": "I got the card, thank you"}).status_code, 200)

    def test_trade_page_is_public_and_shows_only_for_sale_cards(self):
        raw = small_png()
        saved = pictures.save(self.alice["id"], raw, "front")
        card = self.add_card(self.alice, photo_name=saved.name)
        alice = self.client_for(self.alice)
        bob = self.client_for(self.bob)
        anon = self.client_for()

        # Unsold cards stay private, even from signed-in users.
        res = anon.get("/trade")
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)
        self.assertNotIn("Michael Jordan", html)
        self.assertIn("No cards are for sale yet", html)
        self.assertNotIn("alice@example.com", html)
        self.assertNotIn("Michael Jordan", alice.get("/trade").get_data(as_text=True))
        self.assertEqual(bob.get("/trade/photo/%s/%s" % (self.alice_key, saved.name)).status_code, 404)

        # Alice can mark a card for sale before she pays the seller fee.
        with unittest.mock.patch.object(web.paypal, "configured", return_value=True):
            res = alice.post("/api/sell/%s" % card["id"], json={"for_sale": True})
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        body = res.get_json()
        self.assertTrue(body["for_sale"])
        self.assertTrue(body["fee_due"])
        self.assertEqual(body["fee"]["fee_usd"], "10.00")
        self.assertEqual(body["pay_url"], "/paypal/seller")
        self.assertTrue(accounts.read(self.alice["id"])[0]["for_sale"])
        self.assertFalse(sellers.is_paid(self.alice))

        # Anyone can browse the for-sale card, without signing in.
        res = anon.get("/trade")
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)
        for text in ("Show More", "Show graded version", "Sign in to chat", "Michael Jordan",
                     "1986-87 Fleer", "card for sale", "Put in grader",
                     "/grader?card=%s&amp;owner=%s" % (card["id"], self.alice_key)):
            self.assertIn(text, html)
        self.assertNotIn("alice@example.com", html)
        self.assertNotIn("Remove from sale", html)
        self.assertIn("Contact details are hidden", html)

        # The photo is public only while that card is for sale.
        res = anon.get("/trade/photo/%s/%s" % (self.alice_key, saved.name))
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data, saved.read_bytes())
        res.close()
        self.assertEqual(anon.get("/trade/photo/%s/other.png" % self.alice_key).status_code, 404)

        # Bob signed in sees the card and Alice's contact details with no pass.
        bob_html = bob.get("/trade").get_data(as_text=True)
        self.assertIn("Michael Jordan", bob_html)
        self.assertIn("bob@example.com", bob_html)       # own address is always visible
        self.assertIn("alice@example.com", bob_html)      # members see seller contact
        self.assertNotIn("Contact details are hidden", bob_html)

        # Alice sees her own listing with owner tools.
        alice_html = alice.get("/trade").get_data(as_text=True)
        self.assertIn("Remove from sale", alice_html)
        self.assertIn("Put in grader", alice_html)
        self.assertIn("alice@example.com", alice_html)
        self.assertNotIn("bob@example.com", alice_html)

        # After payment the fee is skipped, and an unsold card leaves public view.
        sellers.mark_paid(self.alice, "ORDER12345")
        res = alice.post("/api/sell/%s" % card["id"], json={"for_sale": False})
        self.assertEqual(res.status_code, 200)
        self.assertFalse(res.get_json()["fee_due"])
        self.assertFalse(accounts.read(self.alice["id"])[0]["for_sale"])
        self.assertNotIn("Michael Jordan", anon.get("/trade").get_data(as_text=True))
        self.assertEqual(anon.get("/trade/photo/%s/%s" % (self.alice_key, saved.name)).status_code, 404)

        res = alice.post("/api/sell/%s" % card["id"], json={"for_sale": True})
        self.assertEqual(res.status_code, 200)
        self.assertFalse(res.get_json()["fee_due"])
        self.assertIn("Paid this month", alice.get("/trade").get_data(as_text=True))

    def test_seller_card_can_go_back_to_grader_from_trade_search_and_detail(self):
        raw = small_png()
        saved = pictures.save(self.alice["id"], raw, "front")
        back_saved = pictures.save(self.alice["id"], raw, "back")
        payload = {
            "game": "sports", "set": "1986-87 Fleer", "number": "57",
            "name": "Michael Jordan", "year": "1986-87", "scale": "psa",
            "grade": 9.0, "side": "front", "photo": saved.name,
            "subgrades": {"centering": 9.5, "corners": 9.0, "edges": 9.0, "surface": 9.0},
            "guide": {"frame": {"left": 10, "right": 20, "top": 30, "bottom": 40}},
            "breakdown": {},
        }
        back_guide = {"frame": {"left": 11, "right": 21, "top": 31, "bottom": 41}}
        accounts.add(self.alice["id"],
                     dict(payload, side="back", photo=back_saved.name, guide=back_guide),
                     side="back")
        accounts.add(self.alice["id"], payload, side="front")
        card = next(row for row in accounts.read(self.alice["id"]) if row["side"] == "front")
        back_card = next(row for row in accounts.read(self.alice["id"]) if row["side"] == "back")
        accounts.set_for_sale(self.alice["id"], card["id"], True)
        link = "/grader?card=%s&amp;owner=%s" % (card["id"], self.alice_key)
        anon = self.client_for()
        bob = self.client_for(self.bob)
        for client, path in ((anon, "/trade"), (anon, "/search"), (bob, "/trade"),
                             (anon, "/trade/card/%s/%s" % (self.alice_key, card["id"]))):
            html = client.get(path).get_data(as_text=True)
            self.assertIn(link, html, path)
            self.assertIn("Put in grader", html, path)

        # The grader is open to a visitor too (one free card each day) and
        # shows the front and back thumbnail carousel.
        self.assertEqual(anon.get("/grader").status_code, 200)
        grader_html = bob.get("/grader").get_data(as_text=True)
        self.assertIn("side-carousel", grader_html)
        self.assertIn("side-prev", grader_html)
        self.assertIn("side-next", grader_html)

        # Show More keeps both real pictures, and each opens full page.
        trade_html = anon.get("/trade").get_data(as_text=True)
        self.assertIn("Card pictures", trade_html)
        self.assertIn('class="breakdown-pic" type="button" data-card-photo="/trade/photo/%s/%s" data-side="front"'
                      % (self.alice_key, saved.name), trade_html)
        self.assertIn('class="breakdown-pic" type="button" data-card-photo="/trade/photo/%s/%s" data-side="back"'
                      % (self.alice_key, back_saved.name), trade_html)

        # The public card endpoint gives the grader its fields, guide and photo.
        res = anon.get("/api/trade/card/%s/%s" % (self.alice_key, card["id"]))
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        body = res.get_json()
        self.assertTrue(body["ok"])
        out = body["card"]
        self.assertEqual(out["id"], card["id"])
        self.assertEqual(out["name"], "Michael Jordan")
        self.assertEqual(out["number"], "57")
        self.assertEqual(out["set"], "1986-87 Fleer")
        self.assertEqual(out["side"], "front")
        self.assertEqual(out["reuse_photo"], "")
        self.assertNotIn("photo", out)
        self.assertEqual(out["guide"],
                         {"frame": {"left": 10.0, "right": 20.0, "top": 30.0, "bottom": 40.0}})
        self.assertEqual(out["photo_url"],
                         "/trade/photo/%s/%s" % (self.alice_key, saved.name))
        # Both saved sides come back, so the back side also goes in the grader.
        self.assertEqual(sorted(out["sides"]), ["back", "front"])
        self.assertEqual(out["sides"]["front"]["photo_url"], out["photo_url"])
        self.assertEqual(out["sides"]["back"]["id"], back_card["id"])
        self.assertNotEqual(back_card["id"], card["id"])
        self.assertEqual(out["sides"]["back"]["side"], "back")
        self.assertEqual(out["sides"]["back"]["photo_url"],
                         "/trade/photo/%s/%s" % (self.alice_key, back_saved.name))
        self.assertEqual(out["sides"]["back"]["guide"]["frame"],
                         {"left": 11.0, "right": 21.0, "top": 31.0, "bottom": 41.0})
        self.assertNotEqual(out["sides"]["back"]["guide"], out["guide"])
        self.assertNotIn("photo", out["sides"]["back"])
        self.assertNotIn("alice@example.com", res.get_data(as_text=True))
        # Opening the back side returns both sides with the back side on top.
        back_res = anon.get("/api/trade/card/%s/%s" % (self.alice_key, back_card["id"]))
        self.assertEqual(back_res.status_code, 200)
        back_out = back_res.get_json()["card"]
        self.assertEqual(back_out["id"], back_card["id"])
        self.assertEqual(back_out["side"], "back")
        self.assertEqual(sorted(back_out["sides"]), ["back", "front"])
        self.assertEqual(back_out["sides"]["front"]["guide"], out["guide"])
        self.assertEqual(back_out["sides"]["front"]["photo_url"], out["photo_url"])

        # A card off sale is private, and the owner link stays on My list.
        accounts.set_for_sale(self.alice["id"], card["id"], False)
        self.assertEqual(anon.get("/api/trade/card/%s/%s" % (self.alice_key, card["id"])).status_code, 404)
        self.assertEqual(bob.get("/api/trade/card/%s/%s" % (self.alice_key, card["id"])).status_code, 404)
        self.assertEqual(anon.get("/api/trade/card/%s/%s" % (self.bob_key, card["id"])).status_code, 404)
        self.assertEqual(anon.get("/api/trade/card/not-a-key/%s" % card["id"]).status_code, 404)
        # An owner using the same endpoint keeps the stored photo name.
        alice = self.client_for(self.alice)
        own = alice.get("/api/trade/card/%s/%s" % (self.alice_key, card["id"]))
        self.assertEqual(own.status_code, 200)
        self.assertEqual(own.get_json()["card"]["reuse_photo"], saved.name)
        self.assertEqual(own.get_json()["card"]["photo_url"], "/my-photo/" + saved.name)
        own_sides = own.get_json()["card"]["sides"]
        self.assertEqual(own_sides["front"]["reuse_photo"], saved.name)
        self.assertEqual(own_sides["back"]["reuse_photo"], back_saved.name)
        self.assertEqual(own_sides["back"]["photo_url"], "/my-photo/" + back_saved.name)
        list_html = alice.get("/list").get_data(as_text=True)
        self.assertIn("/grader?card=%s" % card["id"], list_html)
        self.assertNotIn("/grader?card=%s&amp;owner=" % card["id"], list_html)

    def test_contact_info_shows_to_signed_in_members_only(self):
        bob = self.client_for(self.bob)
        alice = self.client_for(self.alice)
        anon = self.client_for()
        self.add_card(self.bob, for_sale=True)
        res = bob.post("/api/profile/contact", json={"contact": "Telegram: bobcard / 555-111-2222"})
        self.assertEqual(res.status_code, 200)
        self.assertIn("Telegram: bobcard", profiles.read(self.bob["id"])["contact"])
        profiles.set_paypal_email(self.bob, "bob-pay@example.com")

        # A signed-in member sees the contact details with no pass.
        html = alice.get("/trade").get_data(as_text=True)
        self.assertIn("Bob", html)
        self.assertIn("bob@example.com", html)
        self.assertIn("Telegram: bobcard", html)
        self.assertIn("bob-pay@example.com", html)
        self.assertIn("<b>PayPal:</b>", html)
        self.assertFalse(sellers.is_paid(self.alice))
        # Visitors who are not signed in do not see contact details.
        anon_html = anon.get("/trade").get_data(as_text=True)
        self.assertIn("Michael Jordan", anon_html)
        self.assertNotIn("bob@example.com", anon_html)
        self.assertNotIn("Telegram: bobcard", anon_html)
        self.assertNotIn("bob-pay@example.com", anon_html)
        self.assertIn("Contact details are hidden", anon_html)
        # The owner always sees their own contact info.
        html = bob.get("/trade").get_data(as_text=True)
        self.assertIn("Telegram: bobcard", html)
        # Paying the pass changes nothing for contact details.
        sellers.mark_paid(self.alice, "ORDER12345")
        html = alice.get("/trade").get_data(as_text=True)
        self.assertIn("bob@example.com", html)
        self.assertIn("Telegram: bobcard", html)
        self.assertIn("bob-pay@example.com", html)

    def test_member_chat_shows_paypal_email_until_card_payments_open(self):
        card = self.add_card(self.alice, for_sale=True)
        accounts.set_details(self.alice["id"], card["id"], price="125.50")
        profiles.set_paypal_email(self.alice, "alice-pay@example.com")
        bob = self.client_for(self.bob)
        anon = self.client_for()
        # A signed-in member sees the other person's PayPal email with no pass.
        self.assertFalse(sellers.is_paid(self.bob))
        html = bob.get("/chat?with=%s" % self.alice_key).get_data(as_text=True)
        self.assertIn("alice-pay@example.com", html)
        html = bob.get("/trade/card/%s/%s" % (self.alice_key, card["id"])).get_data(as_text=True)
        self.assertIn("Pay the seller directly", html)
        self.assertIn("alice-pay@example.com", html)
        self.assertIn("business=alice-pay%40example.com", html)
        self.assertIn("amount=125.50", html)
        self.assertIn("qr-svg", html)
        # Visitors who are not signed in do not see it.
        self.assertNotIn("alice-pay@example.com", anon.get("/trade").get_data(as_text=True))
        self.assertNotIn("alice-pay@example.com",
                         anon.get("/trade/card/%s/%s" % (self.alice_key, card["id"])).get_data(as_text=True))

        # When card payments are active, the PayPal email is hidden in chat.
        with unittest.mock.patch.object(web.paypal, "marketplace_ready", return_value=True):
            html = bob.get("/chat?with=%s" % self.alice_key).get_data(as_text=True)
        self.assertNotIn("alice-pay@example.com", html)

    def test_paypal_direct_link_and_qr_code(self):
        with unittest.mock.patch.dict(os.environ, {"PAYPAL_ENV": "live", "PAYPAL_API_BASE": ""}):
            url = web.paypal.direct_pay_url("alice-pay@example.com", "125.50", "Card: Test #57")
        self.assertTrue(url.startswith("https://www.paypal.com/cgi-bin/webscr?"))
        for part in ("cmd=_xclick", "business=alice-pay%40example.com", "amount=125.50",
                     "currency_code=USD", "item_name=Card%3A%20Test%20%2357"):
            self.assertIn(part, url)
        from grader import qr
        svg = qr.svg(url, label="PayPal payment QR code for this card")
        self.assertTrue(svg.startswith("<svg"))
        self.assertIn('aria-label="PayPal payment QR code for this card"', svg)
        self.assertIn('<path d="M', svg)
        self.assertNotEqual(qr.svg("https://example.test/a"), qr.svg("https://example.test/b"))
        with self.assertRaises(ValueError):
            qr.svg("x" * 500)

    def test_list_page_has_show_more_and_graded_preview(self):
        raw = small_png()
        saved = pictures.save(self.alice["id"], raw, "front")
        card = self.add_card(self.alice, photo_name=saved.name)
        alice = self.client_for(self.alice)
        res = alice.get("/list")
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)
        for text in ("Show More", "Show graded version", "Put in grader", "Sell this card",
                     "id=\"fee-modal\"", "/grader?card=%s" % card["id"], "Michael Jordan",
                     "48.0% / 52.0%"):
            self.assertIn(text, html)
        res = alice.get("/my-photo/%s" % saved.name)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data, saved.read_bytes())
        res.close()
        self.assertEqual(self.client_for(self.bob).get("/my-photo/%s" % saved.name).status_code, 404)

    def test_saved_card_route_keeps_photo_and_breakdown(self):
        alice = self.client_for(self.alice)
        raw = small_png()
        saved = pictures.save(self.alice["id"], raw, "front")
        res = alice.post("/api/list", json={"card": {
            "name": "Test Card", "number": "1", "set": "Base", "year": "1990",
            "game": "pokemon", "side": "front", "scale": "bgs", "grade": 9.5,
            "subgrades": {"centering": 9.5}, "photo": saved.name,
            "breakdown": {"centering": {"left_pct": 50.0, "right_pct": 50.0}},
        }, "side": "front", "scale": "bgs", "grade": 9.5,
            "subgrades": {"centering": 9.5}})
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        card = res.get_json()["cards"][0]
        self.assertEqual(card["photo"], saved.name)
        self.assertEqual(card["breakdown"]["centering"]["left_pct"], 50.0)
        self.assertFalse(card["for_sale"])
        # A visitor who is not signed in uses the browser archive for one free card.
        guest = self.client_for().get("/api/list")
        self.assertEqual(guest.status_code, 200)
        self.assertTrue(guest.get_json()["guest"])
        self.assertFalse(guest.get_json()["signed_in"])
        self.assertNotIn("sign_in_required", guest.get_json())
        self.assertEqual(guest.get_json()["cards"], [])

    def test_saved_card_keeps_its_guide_for_grading_again(self):
        alice = self.client_for(self.alice)
        guide = {
            "quad": [[10.5, 20.25], [300.5, 21], [299.75, 420.5], [11, 419.5]],
            "exact": True,
            "bow": [0.0, 1.5, -2.0, 0.5],
            "margin": 6,
            "frame": {"left": 62.5, "right": 74.0, "top": 70.25, "bottom": 88.0},
        }
        res = alice.post("/api/list", json={"card": {
            "name": "Test Card", "number": "7", "set": "Base", "year": "1999",
            "game": "pokemon", "side": "front", "scale": "bgs", "grade": 9.0,
            "subgrades": {"centering": 9.0}, "guide": guide,
        }, "side": "front", "scale": "bgs", "grade": 9.0,
            "subgrades": {"centering": 9.0}})
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        card = res.get_json()["cards"][0]
        self.assertEqual(card["guide"]["quad"][1], [300.5, 21.0])
        self.assertEqual(card["guide"]["exact"], True)
        self.assertEqual(card["guide"]["margin"], 6.0)
        self.assertEqual(card["guide"]["bow"], [0.0, 1.5, -2.0, 0.5])
        self.assertEqual(card["guide"]["frame"],
                         {"left": 62.5, "right": 74.0, "top": 70.25, "bottom": 88.0})
        again = alice.get("/api/list").get_json()["cards"][0]
        self.assertEqual(again["guide"], card["guide"])

    def test_saved_guide_keeps_the_automatic_outline_and_drops_bad_values(self):
        base = {"name": "Guide Card", "set": "Base", "game": "pokemon",
                "side": "front", "grade": 9.0}
        auto = accounts.add(self.alice["id"], dict(base, number="8", guide={
            "frame": {"left": 10, "right": 900, "top": 20, "bottom": 1400},
        }), side="front")[0]
        self.assertEqual(auto["guide"],
                         {"frame": {"left": 10.0, "right": 900.0, "top": 20.0, "bottom": 1400.0}})
        bad = accounts.add(self.alice["id"], dict(base, number="9",
                                                  guide={"quad": [[1, 2], [3, 4]]}), side="front")[0]
        self.assertIsNone(bad["guide"])
        partial = accounts.add(self.alice["id"], dict(base, number="10", guide={
            "quad": [[1, 2], [3, 4], [5, 6], [7, 8]], "exact": True, "detect": "surface",
            "margin": 99, "bow": ["x", 0, 0, 0],
            "frame": {"left": 10, "right": -5, "top": 20, "bottom": 30},
        }), side="front")[0]
        self.assertEqual(partial["guide"],
                         {"quad": [[1.0, 2.0], [3.0, 4.0], [5.0, 6.0], [7.0, 8.0]],
                          "exact": True, "detect": "surface"})
        kept = accounts.add(self.alice["id"], dict(base, number="10"), side="front")[0]
        self.assertEqual(kept["guide"], partial["guide"])

    def test_paypal_seller_route_starts_the_month_pass_and_unlocks_selling(self):
        bob = self.client_for(self.bob)
        with unittest.mock.patch.object(web.paypal, "configured", return_value=True), \
                unittest.mock.patch.object(web.paypal, "create_order",
                                          return_value={"id": "ORDERPAY123", "approve_url": "https://paypal.test/approve"}) as create, \
                unittest.mock.patch.object(web.paypal, "capture_order",
                                          return_value={"status": "COMPLETED"}) as capture:
            res = bob.get("/paypal/seller")
            self.assertEqual(res.status_code, 302)
            self.assertEqual(res.headers["Location"], "https://paypal.test/approve")
            self.assertEqual(create.call_args[0][0], "10.00")
            self.assertEqual(create.call_args[0][1], "30 days of grading and selling")
            order = sellers.read_order("ORDERPAY123")
            self.assertEqual(order["purpose"], "pass")
            self.assertEqual(order["back"], "trade")
            self.assertEqual(order["user_key"], self.bob_key)

            res = bob.get("/paypal/return?token=ORDERPAY123")
            self.assertEqual(res.status_code, 302)
            self.assertIn("/trade?pay=success", res.headers["Location"])
            capture.assert_called_once_with("ORDERPAY123")
            self.assertTrue(sellers.is_paid(self.bob))
            status = usage.status(self.bob)
            self.assertTrue(status["pass_active"])
            self.assertEqual(status["pass_days_left"], 30)
            self.assertIsNone(sellers.read_order("ORDERPAY123"))

            res = bob.get("/paypal/seller")
            self.assertIn("/trade?pay=already", res.headers["Location"])
            html = bob.get("/trade?pay=success").get_data(as_text=True)
            self.assertIn("Payment received. Selling is unlocked.", html)

    def test_old_pending_seller_order_still_marks_legacy_month_paid(self):
        bob = self.client_for(self.bob)
        sellers.save_order({"order_id": "ORDERLEGAL1", "user_key": self.bob_key,
                            "purpose": "seller", "amount": "10.00", "month": "2026-12"})
        with unittest.mock.patch.object(web.paypal, "configured", return_value=True), \
                unittest.mock.patch.object(web.paypal, "capture_order",
                                          return_value={"status": "COMPLETED"}):
            res = bob.get("/paypal/return?token=ORDERLEGAL1")
        self.assertEqual(res.status_code, 302)
        self.assertIn("/trade?pay=success", res.headers["Location"])
        self.assertTrue(sellers.month_paid(self.bob))
        self.assertTrue(sellers.is_paid(self.bob))
        self.assertFalse(usage.status(self.bob)["pass_active"])

    def test_paypal_cancel_for_trade_pass_returns_to_trade(self):
        bob = self.client_for(self.bob)
        with unittest.mock.patch.object(web.paypal, "configured", return_value=True), \
                unittest.mock.patch.object(web.paypal, "create_order",
                                          return_value={"id": "ORDERCAN1", "approve_url": "https://paypal.test/c"}):
            res = bob.get("/paypal/seller")
            self.assertEqual(res.status_code, 302)
        res = bob.get("/paypal/cancel?token=ORDERCAN1")
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], "/trade?pay=cancel")
        self.assertIsNone(sellers.read_order("ORDERCAN1"))
        self.assertFalse(sellers.is_paid(self.bob))

    def test_paypal_return_refuses_another_users_order(self):
        bob = self.client_for(self.bob)
        alice = self.client_for(self.alice)
        sellers.save_order({"order_id": "ORDEROTHER1", "user_key": self.bob_key,
                            "purpose": "seller", "amount": "10.00", "month": "2026-12"})
        with unittest.mock.patch.object(web.paypal, "configured", return_value=True), \
                unittest.mock.patch.object(web.paypal, "capture_order") as capture:
            res = alice.get("/paypal/return?token=ORDEROTHER1")
        self.assertEqual(res.status_code, 302)
        self.assertIn("pay=error", res.headers["Location"])
        capture.assert_not_called()
        self.assertFalse(sellers.is_paid(self.alice))

    def test_paypal_pass_payment_credits_30_days_and_selling(self):
        bob = self.client_for(self.bob)
        with unittest.mock.patch.object(web.paypal, "configured", return_value=True), \
                unittest.mock.patch.object(web.paypal, "create_order",
                                          return_value={"id": "ORDERPASS123", "approve_url": "https://paypal.test/pass"}) as create, \
                unittest.mock.patch.object(web.paypal, "capture_order",
                                          return_value={"status": "COMPLETED"}), \
                unittest.mock.patch.object(web.paypal, "api_base", return_value="https://api-m.paypal.com"):
            res = bob.get("/paypal/pass")
            self.assertEqual(res.status_code, 302)
            self.assertEqual(create.call_args[0][0], "10.00")
            self.assertEqual(create.call_args[0][1], "30 days of grading and selling")
            order = sellers.read_order("ORDERPASS123")
            self.assertEqual(order["purpose"], "pass")
            res = bob.get("/paypal/return?token=ORDERPASS123")
            self.assertEqual(res.status_code, 302)
            self.assertIn("pay=pass", res.headers["Location"])
            self.assertIsNone(sellers.read_order("ORDERPASS123"))
        status = usage.status(self.bob)
        self.assertTrue(status["unlimited"])
        self.assertTrue(status["pass_active"])
        self.assertEqual(status["unlimited_reason"], "pass")
        self.assertEqual(status["pass_days_left"], usage.PASS_DAYS)
        self.assertEqual(usage.PASS_DAYS, 30)
        self.assertIsNone(status["remaining_cards"])
        # The same payment unlocks selling.
        self.assertTrue(sellers.is_paid(self.bob))
        self.assertTrue(sellers.status(self.bob)["plan_active"])

    def test_paypal_minutes_path_is_alias_for_grading_pass(self):
        bob = self.client_for(self.bob)
        with unittest.mock.patch.object(web.paypal, "configured", return_value=True), \
                unittest.mock.patch.object(web.paypal, "create_order",
                                          return_value={"id": "ORDERALIAS123", "approve_url": "https://paypal.test/pass"}) as create:
            res = bob.get("/paypal/minutes")
            self.assertEqual(res.status_code, 302)
            self.assertEqual(res.headers["Location"], "https://paypal.test/pass")
            self.assertEqual(create.call_args[0][0], "10.00")
            self.assertEqual(sellers.read_order("ORDERALIAS123")["purpose"], "pass")

    def test_paypal_pass_without_paypal_uses_pay_url(self):
        bob = self.client_for(self.bob)
        with unittest.mock.patch.object(web.paypal, "configured", return_value=False), \
                unittest.mock.patch.dict(os.environ, {"CARDER_PAY_URL": "https://pay.example/15days"}):
            res = bob.get("/paypal/pass")
            self.assertEqual(res.status_code, 302)
            self.assertEqual(res.headers["Location"], "https://pay.example/15days")

    def test_paypal_sdk_url_has_paylater_and_messages(self):
        with unittest.mock.patch.dict(os.environ, {
                "PAYPAL_ENV": "live", "PAYPAL_API_BASE": "",
                "PAYPAL_CLIENT_ID": "test-client-id", "CARDER_PAYPAL_CLIENT_ID": ""}):
            url = web.paypal.sdk_url()
        self.assertTrue(url.startswith("https://www.paypal.com/sdk/js?"))
        self.assertIn("client-id=test-client-id", url)
        self.assertIn("enable-funding=paylater%2Ccard", url)
        self.assertIn("components=buttons%2Cmessages%2Cfunding-eligibility%2Ccard-fields", url)
        self.assertIn("intent=capture", url)
        self.assertIn("currency=USD", url)
        with unittest.mock.patch.dict(os.environ, {
                "PAYPAL_ENV": "sandbox", "PAYPAL_API_BASE": "",
                "PAYPAL_CLIENT_ID": "test-client-id", "CARDER_PAYPAL_CLIENT_ID": ""}):
            self.assertTrue(web.paypal.sdk_url().startswith(
                "https://www.sandbox.paypal.com/sdk/js?"))
        with unittest.mock.patch.dict(os.environ, {
                "PAYPAL_CLIENT_ID": "", "CARDER_PAYPAL_CLIENT_ID": ""}):
            self.assertEqual(web.paypal.sdk_url(), "")

    def test_pay_page_shows_paypal_pay_later_button_for_signed_in_user(self):
        bob = self.client_for(self.bob)
        env = {
            "PAYPAL_ENV": "live", "PAYPAL_API_BASE": "",
            "PAYPAL_CLIENT_ID": "test-client-id", "CARDER_PAYPAL_CLIENT_ID": "",
            "PAYPAL_CLIENT_SECRET": "test-secret", "CARDER_PAYPAL_CLIENT_SECRET": "",
        }
        with unittest.mock.patch.dict(os.environ, env), \
                unittest.mock.patch.object(web.paypal, "configured", return_value=True):
            html = bob.get("/pay").get_data(as_text=True)
            self.assertIn('id="paylater-pass-button"', html)
            self.assertIn('id="card-pass-button"', html)
            self.assertIn('id="paylater-trial-button"', html)
            self.assertIn('id="card-trial-button"', html)
            self.assertIn('id="paypal-pass-message"', html)
            self.assertIn('id="pay-pass-card-details"', html)
            self.assertIn('id="pay-trial-card-details"', html)
            self.assertIn("mountCardFields", html)
            self.assertIn("/api/paypal/order", html)
            self.assertIn("client-id=test-client-id", html)
            self.assertIn("enable-funding=paylater%2Ccard", html)
            self.assertIn("Pay in 4 with PayPal Pay Later", html)
            self.assertIn("credit or debit card", html)
            self.assertNotIn("test-secret", html)
            anon = self.client_for().get("/pay").get_data(as_text=True)
            self.assertNotIn('id="paylater-pass-button"', anon)
            self.assertNotIn("/sdk/js", anon)

    def test_paypal_paylater_api_creates_orders_and_checks_sign_in(self):
        bob = self.client_for(self.bob)
        with unittest.mock.patch.object(web.paypal, "configured", return_value=True), \
                unittest.mock.patch.object(web.paypal, "create_order", side_effect=[
                    {"id": "ORDERBNPLPASS", "approve_url": "https://paypal.test/pass"},
                    {"id": "ORDERBNPLTRIAL", "approve_url": "https://paypal.test/trial"}]) as create:
            res = bob.post("/api/paypal/order", json={"purpose": "pass"})
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.get_json()["id"], "ORDERBNPLPASS")
            self.assertEqual(create.call_args_list[0][0][0], "10.00")
            order = sellers.read_order("ORDERBNPLPASS")
            self.assertEqual(order["purpose"], "pass")
            self.assertEqual(order["amount"], "10.00")
            res = bob.post("/api/paypal/order", json={"purpose": "trial"})
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.get_json()["id"], "ORDERBNPLTRIAL")
            self.assertEqual(create.call_args_list[1][0][0], "1.00")
            order = sellers.read_order("ORDERBNPLTRIAL")
            self.assertEqual(order["purpose"], "trial")
            self.assertEqual(order["amount"], "1.00")
        res = self.client_for().post("/api/paypal/order", json={"purpose": "pass"})
        self.assertEqual(res.status_code, 401)
        res = bob.post("/api/paypal/order", json={"purpose": "other"})
        self.assertEqual(res.status_code, 400)

    def test_paypal_trial_charges_1_dollar_for_7_days_once(self):
        bob = self.client_for(self.bob)
        anon = self.client_for()
        res = anon.get("/paypal/trial")
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], "/login?next=/paypal/trial")
        with unittest.mock.patch.object(web.paypal, "configured", return_value=True):
            html = bob.get("/pay").get_data(as_text=True)
            self.assertIn('id="pay-trial"', html)
            self.assertIn("Start the $1 7-day trial", html)
            html = anon.get("/pay").get_data(as_text=True)
            self.assertIn("/login?next=/paypal/trial", html)
            self.assertIn("Sign in to start the $1 trial", html)
            self.assertNotIn('href="/paypal/trial"', html)
        with unittest.mock.patch.object(web.paypal, "configured", return_value=True), \
                unittest.mock.patch.object(web.paypal, "create_order",
                                          return_value={"id": "ORDERTRIAL1", "approve_url": "https://paypal.test/trial"}) as create, \
                unittest.mock.patch.object(web.paypal, "capture_order",
                                          return_value={"status": "COMPLETED"}), \
                unittest.mock.patch.object(web.paypal, "api_base",
                                          return_value="https://api-m.paypal.com"):
            res = bob.get("/paypal/trial")
            self.assertEqual(res.status_code, 302)
            self.assertEqual(res.headers["Location"], "https://paypal.test/trial")
            self.assertEqual(create.call_args[0][0], "1.00")
            order = sellers.read_order("ORDERTRIAL1")
            self.assertEqual(order["purpose"], "trial")
            self.assertEqual(order["amount"], "1.00")
            res = bob.get("/paypal/return?token=ORDERTRIAL1")
            self.assertEqual(res.status_code, 302)
            self.assertEqual(res.headers["Location"], "/grader?pay=trial")
            self.assertIsNone(sellers.read_order("ORDERTRIAL1"))
        status = usage.status(self.bob)
        self.assertTrue(status["pass_active"])
        self.assertEqual(status["pass_days_left"], usage.TRIAL_DAYS)
        self.assertTrue(status["trial_used"])
        self.assertTrue(status["trial_active"])
        self.assertEqual(status["trial_paid"], 1)
        self.assertFalse(status["trial_available"])
        self.assertTrue(sellers.is_paid(self.bob))
        html = bob.get("/dashboard").get_data(as_text=True)
        self.assertIn("$1 trial", html)
        html = bob.get("/pay").get_data(as_text=True)
        self.assertIn("Active $1 trial", html)
        # The account cannot start a second trial.
        with unittest.mock.patch.object(web.paypal, "configured", return_value=True):
            res = bob.get("/paypal/trial")
            self.assertEqual(res.status_code, 302)
            self.assertEqual(res.headers["Location"], "/pay?trial=used")
        html = bob.get("/grader?pay=trial").get_data(as_text=True)
        self.assertIn("$1 7-day trial", html)
        html = bob.get("/pay?trial=used").get_data(as_text=True)
        self.assertIn("trial is not open", html)

    def test_nav_pills_follow_trial_and_paid_month(self):
        anon = self.client_for()
        bob = self.client_for(self.bob)
        html = anon.get("/pay").get_data(as_text=True)
        self.assertIn("nav-trial-pill", html)
        self.assertIn("Members have unlimited access", html)
        self.assertNotIn("Gold Level Grading for $10", html)
        self.assertNotIn("nav-member-pill", html)
        # The $10 checkout is on the join page while the $1 trial is open.
        html = anon.get("/join").get_data(as_text=True)
        self.assertIn("Gold Level Grading for $10 — Checkout", html)
        self.assertIn('href="/paypal/pass"', html)
        # A new account sees the unlimited access pill.
        html = bob.get("/pay").get_data(as_text=True)
        self.assertIn("nav-trial-pill", html)
        self.assertIn("Members have unlimited access", html)
        self.assertNotIn("Gold Level Grading for $10", html)
        # After the $1 trial starts, the unlimited access pill stays.
        usage.credit_trial(self.bob)
        html = bob.get("/pay").get_data(as_text=True)
        self.assertIn("Members have unlimited access", html)
        self.assertNotIn("Gold Level Grading for $10", html)
        self.assertNotIn("nav-member-pill", html)
        # After the $10 pass is paid, the pill becomes the Gold Member pill.
        usage.credit_pass(self.bob)
        html = bob.get("/pay").get_data(as_text=True)
        self.assertNotIn("nav-trial-pill", html)
        self.assertNotIn("Members have unlimited access", html)
        self.assertIn("nav-member-pill", html)
        self.assertIn("Gold Member", html)
        # When the paid month ends, the unlimited access pill returns.
        target = usage.path(self.bob["id"])
        raw = json.loads(target.read_text(encoding="utf-8"))
        raw["pass_until"] = "2020-01-01T00:00:00Z"
        target.write_text(json.dumps(raw), encoding="utf-8")
        html = bob.get("/pay").get_data(as_text=True)
        self.assertIn("nav-trial-pill", html)
        self.assertIn("Members have unlimited access", html)
        self.assertNotIn("nav-member-pill", html)
        self.assertNotIn("Gold Level Grading for $10", html)

    def test_paypal_trial_cancel_and_wrong_amount(self):
        bob = self.client_for(self.bob)
        with unittest.mock.patch.object(web.paypal, "configured", return_value=True), \
                unittest.mock.patch.object(web.paypal, "create_order",
                                          return_value={"id": "ORDERTRIALC", "approve_url": "https://paypal.test/t"}):
            res = bob.get("/paypal/trial")
            self.assertEqual(res.status_code, 302)
        res = bob.get("/paypal/cancel?token=ORDERTRIALC")
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], "/pay?trial=cancel")
        self.assertFalse(usage.status(self.bob)["pass_active"])
        sellers.save_order({"order_id": "ORDERTRIALBAD", "user_key": self.bob_key,
                            "purpose": "trial", "amount": "10.00"})
        with unittest.mock.patch.object(web.paypal, "configured", return_value=True), \
                unittest.mock.patch.object(web.paypal, "capture_order") as capture:
            res = bob.get("/paypal/return?token=ORDERTRIALBAD")
        self.assertEqual(res.status_code, 302)
        self.assertIn("trial=error", res.headers["Location"])
        capture.assert_not_called()
        self.assertFalse(usage.status(self.bob)["pass_active"])
        self.assertFalse(usage.status(self.bob)["trial_used"])

    def test_pay_page_shows_one_15_dollar_month_pass_with_selling(self):
        anon = self.client_for()
        bob = self.client_for(self.bob)
        alice = self.client_for(self.alice)
        with unittest.mock.patch.object(web.paypal, "configured", return_value=True):
            res = anon.get("/pay")
            self.assertEqual(res.status_code, 200)
            html = res.get_data(as_text=True)
            plain = " ".join(html.split())
            for text in ("Pay $10 for one month of grading, selling and the shop",
                         "unlimited grading, selling on Trade and buying in The CG Store",
                         "After you pay $10 for the month, use is unlimited. There is no daily card limit.",
                         "one pass for all of them, not separate fees",
                         "No tokens. For $10 you get unlimited cards every day, for 30 days.",
                         "Included in the month pass",
                         "site-footer", "/login?next=/paypal/pass",
                         "Sign in with Google first"):
                self.assertIn(text, plain)
            self.assertIn("/login?next=/paypal/pass", html)
            self.assertIn('id="pay-pass"', html)
            self.assertNotIn("Seller fee", plain)
            self.assertNotIn("next=/paypal/seller", html)
            self.assertEqual(html.count('id="pay-pass"'), 1)
            html = bob.get("/pay").get_data(as_text=True)
            self.assertIn('href="/paypal/pass"', html)
            self.assertNotIn('href="/paypal/seller"', html)
        with unittest.mock.patch.object(web.paypal, "configured", return_value=False), \
                unittest.mock.patch.dict(os.environ, {"CARDER_PAY_URL": "https://pay.example/15"}):
            html = anon.get("/pay").get_data(as_text=True)
            self.assertEqual(html.count('href="https://pay.example/15"'), 1)
            self.assertIn("/login?next=/paypal/trial", html)
            self.assertIn("Sign in to start the $1 trial", html)
            self.assertNotIn("Pay $1 for the 7-day trial", html)
            self.assertNotIn("Sign in with Google first", html)
            html = bob.get("/pay").get_data(as_text=True)
            self.assertIn("Pay $1 for the 7-day trial", html)
        usage.credit_pass(self.bob)
        html = bob.get("/pay").get_data(as_text=True)
        self.assertIn("Your pass is active until", html)
        self.assertNotIn("Your seller month is paid for", html)
        sellers.mark_paid(self.alice, "ORDERPAID1")
        html = alice.get("/pay").get_data(as_text=True)
        self.assertIn("Your seller month is paid for", html)
        self.assertIn("Grading and selling are unlocked until the month ends", html)

    def test_signed_out_payment_returns_to_paypal_after_sign_in(self):
        anon = self.client_for()
        with unittest.mock.patch.object(web.paypal, "configured", return_value=True):
            self.assertEqual(anon.get("/paypal/pass").headers["Location"],
                             "/login?next=/paypal/pass")
            self.assertEqual(anon.get("/paypal/seller").headers["Location"],
                             "/login?next=/paypal/seller")
        with unittest.mock.patch.object(web.googleauth, "configured", return_value=True), \
                unittest.mock.patch.object(web.googleauth, "login_url",
                                           return_value="https://google.test/auth"):
            page = anon.get("/login?next=/paypal/seller")
            self.assertEqual(page.status_code, 200)
            self.assertIn("Sign in with Google", page.get_data(as_text=True))
            res = anon.get("/auth/google")
            self.assertEqual(res.status_code, 302)
            self.assertEqual(res.headers["Location"], "https://google.test/auth")
            with anon.session_transaction() as sess:
                state = sess["oauth_state"]
            with unittest.mock.patch.object(web.googleauth, "read_code",
                                            return_value=self.bob):
                res = anon.get("/auth/google/callback?state=%s&code=CODE1" % state)
        self.assertEqual(res.headers["Location"], "/paypal/seller")
        other = self.client_for()
        with unittest.mock.patch.object(web.googleauth, "configured", return_value=True), \
                unittest.mock.patch.object(web.googleauth, "login_url",
                                           return_value="https://google.test/auth"):
            other.get("/login?next=//evil.test")
            other.get("/auth/google")
            with other.session_transaction() as sess:
                state = sess["oauth_state"]
            with unittest.mock.patch.object(web.googleauth, "read_code",
                                            return_value=self.alice):
                res = other.get("/auth/google/callback?state=%s&code=CODE2" % state)
        self.assertEqual(res.headers["Location"], "/dashboard")

    def test_old_pending_minute_order_still_credits_legacy_minutes(self):
        bob = self.client_for(self.bob)
        sellers.save_order({"order_id": "ORDEROLD123", "user_key": self.bob_key,
                            "purpose": "minutes", "amount": "5.00", "month": "2026-12"})
        with unittest.mock.patch.object(web.paypal, "configured", return_value=True), \
                unittest.mock.patch.object(web.paypal, "capture_order",
                                          return_value={"status": "COMPLETED"}), \
                unittest.mock.patch.object(web.paypal, "api_base", return_value="https://api-m.paypal.com"):
            res = bob.get("/paypal/return?token=ORDEROLD123")
            self.assertEqual(res.status_code, 302)
            self.assertIn("pay=minutes", res.headers["Location"])
        self.assertGreaterEqual(usage.status(self.bob)["paid_seconds"], 6000.0)

    def test_unknown_or_wrong_pass_order_is_refused_before_capture(self):
        bob = self.client_for(self.bob)
        for order_id, purpose, amount in (
            ("ORDERWEIRD1", "weird", "10.00"),
            ("ORDERPASSBAD", "pass", "14.00"),
        ):
            sellers.save_order({"order_id": order_id, "user_key": self.bob_key,
                                "purpose": purpose, "amount": amount, "month": "2026-12"})
            with unittest.mock.patch.object(web.paypal, "configured", return_value=True), \
                    unittest.mock.patch.object(web.paypal, "capture_order") as capture:
                res = bob.get("/paypal/return?token=" + order_id)
                self.assertEqual(res.status_code, 302)
                self.assertIn("pay=error", res.headers["Location"])
                capture.assert_not_called()

    def test_seller_protection_page_is_public(self):
        anon = self.client_for()
        res = anon.get("/seller-protection")
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)
        for text in ("Seller protection with PayPal", "Goods and Services",
                     "Friends and Family", "Resolution Center", "not as described",
                     "paypal.com/us/legalhub/seller-protection", "not a switch"):
            self.assertIn(text, html)
        self.assertIn("/seller-protection", anon.get("/trade").get_data(as_text=True))
        self.assertIn("/seller-protection", self.client_for(self.alice).get("/list").get_data(as_text=True))
        self.assertIn("/seller-protection", anon.get("/terms").get_data(as_text=True))

    def test_public_trade_and_private_chat(self):
        anon = self.client_for()
        res = anon.get("/trade")
        self.assertEqual(res.status_code, 200)
        self.assertIn("Trade and chat", res.get_data(as_text=True))
        self.assertEqual(anon.get("/chat").status_code, 302)
        self.assertIn("/login", anon.get("/chat").headers["Location"])
        alice = self.client_for(self.alice)
        res = alice.get("/chat")
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], "/trade")
        self.assertNotIn('href="/chat"', alice.get("/guide").get_data(as_text=True))
        self.assertEqual(anon.post("/api/sell/abc", json={"for_sale": True}).status_code, 401)
        self.assertEqual(anon.post("/api/profile/contact", json={"contact": "x"}).status_code, 401)
        self.assertEqual(anon.get("/api/chat/%s" % self.alice_key).status_code, 401)

    def test_seller_can_mark_card_sold_after_direct_paypal_payment(self):
        card = self.add_card(self.alice, for_sale=True)
        accounts.set_details(self.alice["id"], card["id"], price="125.50")
        alice = self.client_for(self.alice)
        bob = self.client_for(self.bob)
        anon = self.client_for()

        # The owner sees the control on My list, Trade and the card page.
        for path in ("/list", "/trade",
                     "/trade/card/%s/%s" % (self.alice_key, card["id"])):
            html = alice.get(path).get_data(as_text=True)
            self.assertIn("Mark as sold", html, path)
            self.assertIn("mark-sold-btn", html, path)

        # Signed-out visitors and other users cannot mark it sold.
        self.assertEqual(anon.post("/api/card/sold/%s" % card["id"]).status_code, 401)
        self.assertEqual(bob.post("/api/card/sold/%s" % card["id"]).status_code, 404)
        self.assertTrue(accounts.get_by_key(self.alice_key, card["id"])["for_sale"])

        # The seller marks it sold after a direct PayPal payment.
        res = alice.post("/api/card/sold/%s" % card["id"], json={})
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        self.assertTrue(res.get_json()["ok"])
        saved = accounts.get_by_key(self.alice_key, card["id"])
        self.assertFalse(saved["for_sale"])
        self.assertEqual(saved["sold"]["method"], "direct")
        self.assertEqual(saved["sold"]["amount"], "125.50")
        self.assertTrue(saved["sold"]["paid_at"])

        # It leaves public Trade and Search, and the public card page.
        self.assertNotIn("Michael Jordan", anon.get("/trade").get_data(as_text=True))
        self.assertNotIn("Michael Jordan", anon.get("/search").get_data(as_text=True))
        self.assertEqual(anon.get("/trade/card/%s/%s" % (self.alice_key, card["id"])).status_code, 404)

        # The seller sees the sold state, and the control is gone.
        html = alice.get("/list").get_data(as_text=True)
        self.assertIn("Sold", html)
        self.assertNotIn("mark-sold-btn", html)
        html = alice.get("/trade/card/%s/%s" % (self.alice_key, card["id"])).get_data(as_text=True)
        self.assertIn("Sold", html)
        self.assertIn("for $125.50", html)
        self.assertIn("Marked sold by the seller after a direct PayPal payment.", html)
        self.assertNotIn("mark-sold-btn", html)

        # A second request does not overwrite the sale record.
        res = alice.post("/api/card/sold/%s" % card["id"], json={})
        self.assertEqual(res.status_code, 400)
        self.assertIn("already marked sold", res.get_json()["error"])

        # A card with no price can be marked sold too, with no bad amount.
        bare = self.add_card(self.bob, for_sale=True)
        res = bob.post("/api/card/sold/%s" % bare["id"], json={})
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        saved_bare = accounts.get_by_key(self.bob_key, bare["id"])
        self.assertEqual(saved_bare["sold"]["amount"], "")
        html = bob.get("/trade/card/%s/%s" % (self.bob_key, bare["id"])).get_data(as_text=True)
        self.assertIn("Sold on", html)
        self.assertNotIn("for $0.00", html)
        self.assertIn("Marked sold by the seller after a direct PayPal payment.", html)

        # A card that is not for sale cannot be marked sold this way.
        hidden = accounts.add(self.alice["id"], {
            "game": "sports", "set": "1986-87 Fleer", "number": "999",
            "name": "Hidden Card", "year": "1986-87", "scale": "psa",
            "grade": 9.0, "side": "front", "for_sale": False,
        }, side="front")[0]
        res = alice.post("/api/card/sold/%s" % hidden["id"], json={})
        self.assertEqual(res.status_code, 400)
        self.assertIn("put the card up for sale", res.get_json()["error"])

    def test_trade_information_email_button_shows_to_signed_in_members(self):
        card = self.add_card(self.alice, for_sale=True)
        profiles.set_paypal_email(self.alice, "alice-pay@example.com")
        bob = self.client_for(self.bob)
        alice = self.client_for(self.alice)
        anon = self.client_for()
        card_url = "/trade/card/%s/%s" % (self.alice_key, card["id"])
        chat_url = "/chat?with=%s" % self.alice_key
        mail_link = 'href="mailto:alice@example.com"'

        # A signed-in member sees Trade information with the email button, with
        # or without the $10 month pass.
        self.assertFalse(sellers.is_paid(self.bob))
        for path in ("/trade", card_url, chat_url):
            html = bob.get(path).get_data(as_text=True)
            self.assertIn("Trade information", html, path)
            self.assertIn("trade-info-box", html, path)
            self.assertIn(mail_link, html, path)
            self.assertIn("trade-email-btn", html, path)
            self.assertIn("Email Alice", html, path)
            self.assertNotIn("The $10 month pass includes Trade information", html, path)
            self.assertNotIn("Contact details are hidden", html, path)

        # Visitors who are not signed in cannot see the email or the button.
        for path in ("/trade", card_url):
            html = anon.get(path).get_data(as_text=True)
            self.assertIn("Trade information", html, path)
            self.assertIn("Contact details are hidden", html, path)
            self.assertNotIn(mail_link, html, path)
            self.assertNotIn("trade-email-btn", html, path)
        self.assertEqual(anon.get(chat_url).status_code, 302)

        # The owner does not get an Email button for their own card or listing.
        html = alice.get(card_url).get_data(as_text=True)
        self.assertNotIn("trade-email-btn", html)
        self.assertIn("alice@example.com", html)
        html = alice.get("/trade").get_data(as_text=True)
        self.assertNotIn("trade-email-btn", html)

        # A seller fee paid for an earlier month still shows the member details.
        last_month = datetime.now(timezone.utc).replace(day=1) - timedelta(days=1)
        sellers.mark_paid_key(self.bob_key, "OLDORDER", now=last_month)
        for path in ("/trade", card_url, chat_url):
            html = bob.get(path).get_data(as_text=True)
            self.assertIn(mail_link, html, path)
            self.assertIn("trade-email-btn", html, path)

        # The email button stays when card payments go live, but the seller's
        # PayPal email is hidden on all three pages.
        with unittest.mock.patch.object(web.paypal, "marketplace_ready", return_value=True):
            for path in ("/trade", card_url, chat_url):
                html = bob.get(path).get_data(as_text=True)
                self.assertIn("Trade information", html, path)
                self.assertIn(mail_link, html, path)
                self.assertIn("trade-email-btn", html, path)
                self.assertNotIn("alice-pay@example.com", html, path)

        # Visitors still get nothing.
        for path in ("/trade", card_url):
            html = anon.get(path).get_data(as_text=True)
            self.assertNotIn(mail_link, html, path)
            self.assertNotIn("trade-email-btn", html, path)

    def test_owner_has_unlimited_selling(self):
        owner = {"id": "owner-id", "email": "baboonxiv@gmail.com", "name": "Owner"}
        profiles.save_profile(owner)
        card = self.add_card(self.alice, for_sale=True)
        profiles.set_paypal_email(self.alice, "alice-pay@example.com")
        client = self.client_for(owner)
        self.assertTrue(sellers.is_paid(owner))
        status = sellers.status(owner)
        self.assertTrue(status["paid"])
        self.assertTrue(status["owner"])
        self.assertFalse(status["plan_active"])
        # Contact details are visible on Trade, the card page and chat.
        for path in ("/trade", "/trade/card/%s/%s" % (self.alice_key, card["id"]),
                     "/chat?with=%s" % self.alice_key):
            html = client.get(path).get_data(as_text=True)
            self.assertIn("alice@example.com", html, path)
        html = client.get("/trade").get_data(as_text=True)
        self.assertIn("trade-email-btn", html)
        self.assertIn("Owner · unlimited", html)
        html = client.get("/dashboard").get_data(as_text=True)
        self.assertIn("Your owner account has unlimited grading and selling", html)
        self.assertIn("Owner · unlimited", html)
        # Listing a card skips the pass popup.
        own = self.add_card(owner)
        res = client.post("/api/sell/%s" % own["id"], json={"for_sale": True})
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        self.assertFalse(res.get_json()["fee_due"])
        self.assertTrue(res.get_json()["seller"]["owner"])
        # The Pay page shows the owner status and no pay button.
        with unittest.mock.patch.object(web.paypal, "configured", return_value=True):
            html = client.get("/pay").get_data(as_text=True)
        plain = " ".join(html.split())
        self.assertIn("Your owner account has unlimited grading and selling", plain)
        self.assertNotIn("Press the button to open PayPal", plain)
        self.assertNotIn('id="pay-pass"', html)
        # The payment routes do not charge the owner or start an order.
        with unittest.mock.patch.object(web.paypal, "configured", return_value=True), \
                unittest.mock.patch.object(web.paypal, "create_order") as create:
            res = client.get("/paypal/seller")
            self.assertEqual(res.status_code, 302)
            self.assertIn("/trade?pay=already", res.headers["Location"])
            res = client.get("/paypal/pass")
            self.assertEqual(res.status_code, 302)
            self.assertEqual(res.headers["Location"], "/grader?pay=owner")
            create.assert_not_called()
        html = client.get("/grader?pay=owner").get_data(as_text=True)
        self.assertIn("Your owner account has unlimited grading and selling", html)

    def test_month_pass_includes_selling(self):
        card = self.add_card(self.alice, for_sale=True)
        profiles.set_paypal_email(self.alice, "alice-pay@example.com")
        bob = self.client_for(self.bob)
        # Contact details are free for a signed-in member, with no pass.
        html = bob.get("/trade").get_data(as_text=True)
        self.assertIn("alice@example.com", html)
        self.assertIn("trade-email-btn", html)
        self.assertFalse(sellers.is_paid(self.bob))
        # The pass skips the popup when Bob lists a card.
        usage.credit_pass(self.bob)
        html = bob.get("/trade").get_data(as_text=True)
        self.assertIn("alice@example.com", html)
        self.assertIn("trade-email-btn", html)
        html = bob.get("/trade/card/%s/%s" % (self.alice_key, card["id"])).get_data(as_text=True)
        self.assertIn("alice-pay@example.com", html)
        html = bob.get("/chat?with=%s" % self.alice_key).get_data(as_text=True)
        self.assertIn("alice@example.com", html)
        # Listing a card skips the pass popup while the pass is active.
        own = self.add_card(self.bob)
        res = bob.post("/api/sell/%s" % own["id"], json={"for_sale": True})
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        body = res.get_json()
        self.assertFalse(body["fee_due"])
        self.assertTrue(body["seller"]["plan_active"])
        self.assertTrue(body["seller"]["paid"])

    def test_trade_info_paypal_button_uses_seller_paypal_email_until_payments_open(self):
        card = self.add_card(self.alice, for_sale=True)
        accounts.set_details(self.alice["id"], card["id"], price="125.50")
        profiles.set_paypal_email(self.alice, "alice-pay@example.com")
        bob = self.client_for(self.bob)
        alice = self.client_for(self.alice)
        anon = self.client_for()
        card_url = "/trade/card/%s/%s" % (self.alice_key, card["id"])
        chat_url = "/chat?with=%s" % self.alice_key

        # With no amount, the PayPal link lets the buyer enter the amount.
        with unittest.mock.patch.dict(os.environ, {"PAYPAL_ENV": "live", "PAYPAL_API_BASE": ""}):
            url = web.paypal.direct_pay_url("alice-pay@example.com")
            url_price = web.paypal.direct_pay_url("alice-pay@example.com", "125.50", "Card: Test")
        self.assertTrue(url.startswith("https://www.paypal.com/cgi-bin/webscr?"))
        for part in ("cmd=_xclick", "business=alice-pay%40example.com", "currency_code=USD"):
            self.assertIn(part, url)
        self.assertNotIn("amount=", url)
        self.assertIn("amount=125.50", url_price)
        self.assertEqual(web.paypal.direct_pay_url("", "10.00"), "")

        def paypal_href(html):
            match = re.search(r'class="[^"]*trade-paypal-btn[^"]*"[^>]*href="([^"]+)"', html)
            self.assertIsNotNone(match)
            return match.group(1).replace("&amp;", "&")

        # A signed-in member sees the PayPal button on Trade and in chat with no
        # pass. It uses the seller's PayPal email and lets the buyer enter the amount.
        self.assertFalse(sellers.is_paid(self.bob))
        for path in ("/trade", chat_url):
            html = bob.get(path).get_data(as_text=True)
            self.assertIn("Trade information", html, path)
            self.assertIn("trade-paypal-btn", html, path)
            self.assertIn("Pay with PayPal", html, path)
            self.assertIn("PayPal Goods and Services, not Friends and Family", html, path)
            href = paypal_href(html)
            self.assertTrue(href.startswith("https://www.paypal.com/cgi-bin/webscr?"), path)
            for part in ("cmd=_xclick", "business=alice-pay%40example.com", "currency_code=USD"):
                self.assertIn(part, href, path)
            self.assertNotIn("amount=", href, path)
            self.assertIn('target="_blank"', html, path)
            self.assertIn('rel="noopener"', html, path)
        self.assertIn('aria-label="Pay Alice with PayPal"', bob.get("/trade").get_data(as_text=True))

        # The card page keeps its card-price link and QR, with no generic button.
        html = bob.get(card_url).get_data(as_text=True)
        self.assertNotIn("trade-paypal-btn", html)
        self.assertIn("business=alice-pay%40example.com", html)
        self.assertIn("amount=125.50", html)

        # The owner and visitors do not get a PayPal button.
        for client, path in ((alice, "/trade"), (anon, "/trade"), (anon, card_url)):
            html = client.get(path).get_data(as_text=True)
            self.assertNotIn("trade-paypal-btn", html, path)

        # With no PayPal email saved, no PayPal button shows; Email stays.
        profiles.set_paypal_email(self.alice, "")
        for path in ("/trade", chat_url):
            html = bob.get(path).get_data(as_text=True)
            self.assertNotIn("trade-paypal-btn", html, path)
            self.assertNotIn("Pay with PayPal", html, path)
            self.assertIn("trade-email-btn", html, path)

        # When card payments go live, the PayPal email and button are hidden.
        profiles.set_paypal_email(self.alice, "alice-pay@example.com")
        with unittest.mock.patch.object(web.paypal, "marketplace_ready", return_value=True):
            for path in ("/trade", chat_url):
                html = bob.get(path).get_data(as_text=True)
                self.assertNotIn("trade-paypal-btn", html, path)
                self.assertNotIn("Pay with PayPal", html, path)
                self.assertNotIn("alice-pay@example.com", html, path)
                self.assertNotIn("business=alice-pay", html, path)
                self.assertIn("trade-email-btn", html, path)

    def test_terms_and_privacy_give_limited_photo_display_permission(self):
        anon = self.client_for()
        terms = " ".join(anon.get("/terms").get_data(as_text=True).split())
        self.assertIn('id="photo-permission"', terms)
        self.assertIn("4 free cards", terms)
        self.assertIn("$10 and gives 30 days of unlimited grading and selling", terms)
        self.assertIn('href="/pay"', terms)
        self.assertIn("opens a PayPal payment page", terms)
        self.assertIn("A live counter in the top bar shows the cards left today", terms)
        self.assertIn("Each new photo you grade uses one free card", terms)
        self.assertIn("If you send the same photo again, it does not use another free card", terms)
        for text in ("Your photo permission", "You keep whatever ownership and copyright you have",
                     "does not transfer ownership of your photo",
                     "limited, non-exclusive, royalty-free, worldwide license",
                     "store, copy, resize, crop and display",
                     "public <a href=\"/trade\">Trade page</a>",
                     "in <a href=\"/search\">card search</a> results",
                     "card's own full details page", "to show the card for sale",
                     "promote this site and its Trade page",
                     "ads, social media posts, banners, emails and previews",
                     "We keep a record of the date and the terms version of this permission",
                     "We do not sell the photo, license it to anyone else as a separate product, or use it for an unrelated product or service",
                     "Anyone can view, screenshot, download or copy a public photo",
                     "Ends when the listing ends",
                     "take the card off sale, mark it sold, remove the card from your list",
                     "We also stop using the photo in new promotion",
                     "Copies already published or shared may stay online or in archives",
                     "Removing a card from your list stops its public display, but does not delete the stored photo",
                     "The stored photo stays with your account until you ask us to delete it",
                     "You can withdraw this permission at any time",
                     "you took the photo yourself",
                     "legal right and permission from its owner",
                     "You are responsible for a claim",
                     "before this permission included promotion, we will ask you to confirm this wider permission"):
            self.assertIn(text, terms)

        privacy = " ".join(anon.get("/privacy").get_data(as_text=True).split())
        self.assertIn("4 free cards each day", privacy)
        self.assertIn("$10 for 30 days of grading and selling", privacy)
        self.assertIn("Month pass and payment records", privacy)
        self.assertIn("content hashes of the photos you graded that day", privacy)
        self.assertIn("you go to PayPal's payment page", privacy)
        self.assertIn('id="photo-permission"', privacy)
        for text in ("Your photo and permission",
                     "You keep whatever ownership and copyright you have in your card photos",
                     "limited, non-exclusive, royalty-free, worldwide permission",
                     "store, copy, resize, crop and display",
                     "to show the card for sale", "promote this site and its Trade page",
                     "ads, social media posts, banners, emails and previews",
                     "We do not sell the photo, license it to anyone else as a separate product, or use it for an unrelated product or service",
                     "we keep a record of the date and terms version of your photo permission",
                     "visitors can screenshot, download or copy a public photo",
                     "We then stop showing the photo on the public pages and stop using it in new promotion",
                     "Copies already published or shared may stay online or in archives",
                     "social media or ad platform",
                     "Removing a card from your list stops its public display, but does not delete the stored photo",
                     "You can withdraw it at any time", "marking it sold",
                     "/terms#photo-permission"):
            self.assertIn(text, privacy)

        # My list shows the notice with links to both pages before a card is listed.
        card = self.add_card(self.alice)
        alice = self.client_for(self.alice)
        listing = " ".join(alice.get("/list").get_data(as_text=True).split())
        self.assertIn("/terms#photo-permission", listing)
        self.assertIn("/privacy#photo-permission", listing)
        self.assertIn("to promote this site and its Trade page", listing)
        self.assertIn("you confirm that you took the photo or have the right to share it", listing)
        self.assertIn("You keep whatever ownership and copyright you have in your photo", listing)

        # Listing a card records the photo permission; taking it off sale ends it
        # but keeps the record.
        self.assertNotIn("photo_permission", accounts.read(self.alice["id"])[0])
        res = alice.post("/api/sell/%s" % card["id"], json={"for_sale": True})
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        saved = accounts.read(self.alice["id"])[0]
        self.assertTrue(saved["for_sale"])
        self.assertEqual(saved["photo_permission"]["version"], accounts.PHOTO_PERMISSION_VERSION)
        self.assertTrue(saved["photo_permission"]["accepted_at"])
        self.assertTrue(saved["photo_permission"]["active"])
        self.assertTrue(accounts.promotion_allowed(saved))

        # Re-saving the card keeps the listing and its photo permission record.
        self.add_card(self.alice)
        saved = accounts.read(self.alice["id"])[0]
        self.assertTrue(saved["for_sale"])
        self.assertTrue(saved["photo_permission"]["active"])
        self.assertTrue(accounts.promotion_allowed(saved))

        # An older permission version does not allow promotion.
        old = dict(saved)
        old["photo_permission"] = dict(saved["photo_permission"], version="2026-12-16")
        self.assertFalse(accounts.promotion_allowed(old))

        res = alice.post("/api/sell/%s" % card["id"], json={"for_sale": False})
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        saved = accounts.read(self.alice["id"])[0]
        self.assertFalse(saved["for_sale"])
        self.assertFalse(saved["photo_permission"]["active"])
        self.assertTrue(saved["photo_permission"]["accepted_at"])
        self.assertFalse(accounts.promotion_allowed(saved))


if __name__ == "__main__":
    unittest.main()
