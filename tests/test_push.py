"""Phone alerts: per-account push subscriptions, wanted cards and sale pushes."""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as web  # noqa: E402
from grader import accounts, agreements, pictures, profiles, push, wanted  # noqa: E402
from PIL import Image  # noqa: E402

OWNER = {"id": "owner-id", "email": "baboonxiv@gmail.com", "name": "Owner"}
BOB = {"id": "bob-id", "email": "bob@example.com", "name": "Bob"}
ALICE = {"id": "alice-id", "email": "alice@example.com", "name": "Alice"}
SUB = {"endpoint": "https://push.example/phone-1",
       "keys": {"p256dh": "p256dh-key", "auth": "auth-key"}}
PUSH_VARS = ("CARDER_VAPID_PUBLIC_KEY", "CARDER_VAPID_PRIVATE_KEY", "CARDER_VAPID_SUBJECT")


def small_png(color=(180, 40, 40)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (16, 20), color).save(buf, "PNG")
    return buf.getvalue()


class PushTest(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        env = {k: v for k, v in os.environ.items() if k not in PUSH_VARS}
        env.update({"CARDER_DATA": self._temp.name,
                    "CARDER_VAPID_PUBLIC_KEY": "BPubKeyTest",
                    "CARDER_VAPID_PRIVATE_KEY": "/tmp/private.pem"})
        self._env = unittest.mock.patch.dict(os.environ, env, clear=True)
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
                 set_name="Test Set", number="1", year="2000", photo="", grade=9.0):
        payload = {
            "game": "sports", "set": set_name, "number": number, "name": name,
            "year": year, "scale": "bgs", "grade": grade, "side": "front",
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

    def test_phone_alerts_page_for_members_and_owner(self):
        owner = self.client_for(OWNER)
        page = owner.get("/alerts")
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        self.assertIn("Phone alerts", html)
        self.assertIn("/manifest.webmanifest", html)
        self.assertIn("push.js", html)
        self.assertIn('data-vapid-public="BPubKeyTest"', html)
        self.assertIn("/id-checks", html)
        checks = owner.get("/id-checks").get_data(as_text=True)
        self.assertIn('href="/alerts"', checks)

        # A signed-in member can turn on phone alerts for their own phone.
        bob = self.client_for(BOB)
        page = bob.get("/alerts")
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        self.assertIn("Phone alerts", html)
        self.assertIn("Cards you want", html)
        self.assertNotIn("Card price checks", html)
        self.assertNotIn("Back to license checks", html)
        # A visitor who is not signed in goes to sign in.
        anon = self.client_for().get("/alerts")
        self.assertEqual(anon.status_code, 302)
        self.assertIn("/login", anon.headers["Location"])

        sw = self.client_for().get("/sw.js")
        self.assertEqual(sw.status_code, 200)
        self.assertIn("showNotification", sw.get_data(as_text=True))
        self.assertEqual(sw.headers.get("Service-Worker-Allowed"), "/")

        manifest = self.client_for().get("/manifest.webmanifest")
        self.assertEqual(manifest.status_code, 200)
        data = json.loads(manifest.get_data(as_text=True))
        self.assertEqual(data["start_url"], "/")
        self.assertEqual(data["display"], "standalone")
        self.assertEqual(sorted(icon["sizes"] for icon in data["icons"]),
                         ["192x192", "512x512"])
        self.assertIn('addEventListener("fetch"', sw.get_data(as_text=True))
        # Every icon in the manifest must be served, or the phone cannot install.
        for icon in data["icons"]:
            res = self.client_for().get(icon["src"])
            self.assertEqual(res.status_code, 200, icon["src"])
            self.assertEqual(res.data[:8], b"\x89PNG\r\n\x1a\n")
            res.close()
        # The home page links the manifest and registers the service worker.
        home = self.client_for().get("/").get_data(as_text=True)
        self.assertIn('rel="manifest" href="/manifest.webmanifest"', home)
        self.assertIn('name="app-build"', home)
        self.assertIn('startup.js', home)
        startup = self.client_for().get("/static/startup.js").get_data(as_text=True)
        self.assertIn('navigator.serviceWorker.register("/sw.js"', startup)
        self.assertIn('Notification.requestPermission', startup)
        key = self.client_for().get("/api/push/key")
        self.assertEqual(key.status_code, 200)
        self.assertEqual(json.loads(key.get_data(as_text=True))["public_key"], "BPubKeyTest")
        # The zip build ships the icons too.
        import pathlib
        from tools import build_zip
        self.assertTrue(build_zip.wanted(pathlib.Path(build_zip.ROOT) / "static" / "icons" / "icon-192.png"))
        self.assertTrue(build_zip.wanted(pathlib.Path(build_zip.ROOT) / "static" / "icons" / "icon-512.png"))

    def test_each_account_keeps_its_own_phones_and_test_alert(self):
        owner = self.client_for(OWNER)
        bob = self.client_for(BOB)
        self.assertEqual(bob.post("/api/push/subscribe", json=json.loads("{}")).status_code, 400)
        self.assertEqual(owner.post("/api/push/subscribe", json={"endpoint": "http://x"}).status_code, 400)
        bob_sub = dict(SUB, endpoint="https://push.example/bob")
        owner_sub = dict(SUB, endpoint="https://push.example/owner")
        res = bob.post("/api/push/subscribe", json=bob_sub)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json()["count"], 1)
        res = owner.post("/api/push/subscribe", json=owner_sub)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json()["count"], 1)
        # Subscribing the same phone again does not make a second row.
        bob.post("/api/push/subscribe", json=bob_sub)
        self.assertEqual(len(push.subscriptions(self.bob_key)), 1)
        self.assertEqual(len(push.subscriptions()), 2)
        with unittest.mock.patch.object(push, "_send_one") as send_one:
            res = bob.post("/api/push/test")
        self.assertEqual(res.get_json()["sent"], 1)
        send_one.assert_called_once()
        self.assertEqual(send_one.call_args[0][0]["endpoint"], bob_sub["endpoint"])
        payload = json.loads(send_one.call_args[0][1])
        self.assertIn("test", payload["body"].lower())
        self.assertEqual(payload["url"], "/alerts")

        # Bob cannot remove the owner's phone.
        bob.post("/api/push/remove", json={"endpoint": owner_sub["endpoint"]})
        self.assertEqual(len(push.subscriptions()), 2)

        # A phone that no longer takes push is removed on a 410 answer.
        class Gone(Exception):
            response = type("R", (), {"status_code": 410})()

        with unittest.mock.patch.object(push, "_send_one", side_effect=Gone()):
            self.assertEqual(bob.post("/api/push/test").get_json()["sent"], 0)
        self.assertEqual(push.subscriptions(self.bob_key), [])
        self.assertEqual(len(push.subscriptions(profiles.key(OWNER["id"]))), 1)

        # Turn off removes the saved phone.
        bob.post("/api/push/subscribe", json=bob_sub)
        res = bob.post("/api/push/remove", json={"endpoint": bob_sub["endpoint"]})
        self.assertEqual(res.get_json()["count"], 0)
        self.assertEqual(push.subscriptions(self.bob_key), [])

    def test_push_needs_server_keys_and_carries_an_image(self):
        with unittest.mock.patch.dict(os.environ, {k: "" for k in PUSH_VARS}):
            self.assertFalse(push.configured())
            self.assertEqual(push.send_owner_push("Hi"), 0)
        with unittest.mock.patch.dict(os.environ, {"CARDER_DATA": self._temp.name,
                                                    "CARDER_VAPID_PUBLIC_KEY": "BPub",
                                                    "CARDER_VAPID_PRIVATE_KEY": "/tmp/k.pem"}):
            # An old subscription row without a key still belongs to the owner.
            push.add_subscription(SUB)
            with unittest.mock.patch.object(push, "_send_one") as send_one:
                self.assertEqual(push.send_owner_push("New license check: Alice",
                                                      "Tap to open", "/id-checks/abc",
                                                      image="https://thecg.net/card.jpg"), 1)
            payload = json.loads(send_one.call_args[0][1])
            self.assertEqual(payload["title"], "New license check: Alice")
            self.assertEqual(payload["url"], "/id-checks/abc")
            self.assertEqual(payload["image"], "https://thecg.net/card.jpg")
            self.assertEqual(send_one.call_args[0][0]["endpoint"], SUB["endpoint"])

    def test_wanted_card_page_and_push_when_a_matching_card_is_listed(self):
        first = self.add_card(ALICE, "Michael Jordan", for_sale=True, price=100.0,
                              set_name="1986-87 Fleer", number="57", year="1986-87")
        alice = self.client_for(ALICE)
        bob = self.client_for(BOB)
        detail = "/trade/card/%s/%s" % (self.alice_key, first["id"])
        page = bob.get(detail).get_data(as_text=True)
        self.assertIn("I want this card", page)
        with unittest.mock.patch.object(web.card_prices, "wanted_price_guide",
                                        return_value={}):
            res = bob.post("/wanted/toggle", data={"owner_key": self.alice_key,
                                                   "item_id": first["id"],
                                                   "back": detail})
        self.assertEqual(res.status_code, 302)
        self.assertTrue(wanted.has(self.bob_key, first))
        self.assertIn("Remove from cards I want", bob.get(detail).get_data(as_text=True))
        page = bob.get("/alerts").get_data(as_text=True)
        self.assertIn("Michael Jordan", page)
        self.assertIn("Remove", page)

        # Bob turns on phone alerts.
        self.assertEqual(bob.post("/api/push/subscribe", json=SUB).status_code, 200)

        # Alice lists another matching card. Bob gets a push with its picture.
        photo = pictures.save(ALICE["id"], small_png(), "front")
        second = self.add_card(ALICE, "Michael Jordan", for_sale=False, price=150.0,
                               set_name="1986-87 Fleer", number="57", year="1986-87",
                               photo=photo.name)
        with unittest.mock.patch.object(push, "_send_one") as send_one, \
                unittest.mock.patch.object(web.card_prices, "start_refresh_for"):
            res = alice.post("/api/sell/%s" % second["id"], json={"for_sale": True})
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        self.assertEqual(send_one.call_count, 1)
        row = send_one.call_args[0][0]
        payload = json.loads(send_one.call_args[0][1])
        self.assertEqual(row["endpoint"], SUB["endpoint"])
        self.assertIn("A card you want is for sale", payload["title"])
        self.assertIn("Michael Jordan", payload["title"])
        self.assertIn("/trade/photo/%s/" % self.alice_key, payload["image"])
        self.assertIn("/trade/card/%s/%s" % (self.alice_key, second["id"]), payload["url"])
        self.assertEqual(payload["tag"], "cg-wanted")

        # The seller listing their own card does not push to themselves.
        other = self.add_card(ALICE, "Other Card", for_sale=False, price=20.0,
                              set_name="1986-87 Fleer", number="9", year="1986-87")
        with unittest.mock.patch.object(push, "_send_one") as send_one, \
                unittest.mock.patch.object(web.card_prices, "start_refresh_for"):
            alice.post("/api/sell/%s" % other["id"], json={"for_sale": True})
        self.assertEqual(send_one.call_count, 0)

        # Bob removes the wanted card from the alerts page.
        res = bob.post("/wanted/remove", data={"want_id": wanted.card_row(first)["id"]})
        self.assertEqual(res.status_code, 302)
        self.assertEqual(wanted.list_for(self.bob_key), [])

    def test_public_wanted_list_is_searchable(self):
        jordan = {"name": "Michael Jordan", "number": "57", "year": "1986-87",
                  "set": "1986-87 Fleer"}
        kobe = {"name": "Kobe Bryant", "number": "138", "year": "1996-97",
                "set": "1996 Topps"}
        wanted.toggle(self.alice_key, jordan)
        wanted.toggle(self.bob_key, jordan)
        wanted.toggle(self.bob_key, kobe)
        anon = self.client_for()
        page = anon.get("/wanted")
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        self.assertIn("Cards people want", html)
        self.assertIn("Michael Jordan", html)
        self.assertIn("2 wants", html)
        self.assertIn("Kobe Bryant", html)
        self.assertIn("1 want<", html)
        self.assertNotIn("Alice", html)
        self.assertNotIn("Bob", html)
        self.assertNotIn("You want this", html)

        html = anon.get("/wanted?q=jordan").get_data(as_text=True)
        self.assertIn("Michael Jordan", html)
        self.assertNotIn("Kobe Bryant", html)
        html = anon.get("/wanted?q=138").get_data(as_text=True)
        self.assertIn("Kobe Bryant", html)
        self.assertNotIn("Michael Jordan", html)
        html = anon.get("/wanted?q=nobody").get_data(as_text=True)
        self.assertIn("No wanted cards match", html)

        bob = self.client_for(BOB)
        html = bob.get("/wanted?q=jordan").get_data(as_text=True)
        self.assertIn("You want this", html)
        html = self.client_for(ALICE).get("/wanted?q=kobe").get_data(as_text=True)
        self.assertNotIn("You want this", html)
        nav = anon.get("/trade").get_data(as_text=True)
        self.assertIn('href="/wanted"', nav)

        # Bob removes his own wish from the public list.
        jordan_id = wanted.card_row(jordan)["id"]
        html = bob.get("/wanted?q=jordan").get_data(as_text=True)
        self.assertIn("Remove my wish", html)
        res = bob.post("/wanted/remove", data={"want_id": jordan_id, "back": "/wanted"})
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], "/wanted")
        self.assertFalse(wanted.has(self.bob_key, jordan))
        html = anon.get("/wanted?q=jordan").get_data(as_text=True)
        self.assertIn("1 want in all", html)
        self.assertIn("Any grade: 1 want<", html)
        self.assertNotIn("Grade 9.5+", html)

    def test_wanted_check_page_saves_scp_picture_and_min_grade_filters_push(self):
        first = self.add_card(ALICE, "Michael Jordan", for_sale=True, price=100.0,
                              set_name="1986-87 Fleer", number="57", year="1986-87")
        bob = self.client_for(BOB)
        detail = "/trade/card/%s/%s" % (self.alice_key, first["id"])
        html = bob.get(detail).get_data(as_text=True)
        self.assertIn("I want this card", html)
        self.assertIn("/wanted/new?owner_key=", html)
        ident = wanted.card_row(first)["id"]
        ref = {"product_id": "72584", "product": "Michael Jordan #57",
               "set": "Basketball Cards 1986 Fleer",
               "image": "https://storage.googleapis.com/images.pricecharting.com/x/240.jpg",
               "url": "https://www.sportscardspro.com/game/72584", "note": ""}
        check = "/wanted/new?owner_key=%s&item_id=%s" % (self.alice_key, first["id"])
        guide = {"product_id": "72584", "product": "Michael Jordan #57",
                 "set": "Basketball Cards 1986 Fleer",
                 "image": ref["image"], "url": ref["url"],
                 "prices": {"Ungraded": 50.0, "Grade 9.5": 300.0},
                 "raw": 50.0, "updated": "2026-12-25T00:00:00Z", "note": ""}
        with unittest.mock.patch.object(web.card_prices, "wanted_reference", return_value=ref), \
                unittest.mock.patch.object(web.card_prices, "wanted_image", return_value=small_png()), \
                unittest.mock.patch.object(web.card_prices, "wanted_price_guide", return_value=guide):
            page = bob.get(check)
            self.assertEqual(page.status_code, 200)
            html = page.get_data(as_text=True)
            self.assertIn("Sports Card Pro picture", html)
            self.assertIn("I double checked the picture", html)
            self.assertIn('name="min_grade"', html)
            self.assertIn('src="/wanted/image/%s.webp"' % ident, html)
            self.assertIn("Michael Jordan #57", html)

            # No confirmation tick: nothing is saved.
            res = bob.post("/wanted/add", data={"owner_key": self.alice_key,
                                                  "item_id": first["id"], "min_grade": "9.5"})
            self.assertEqual(res.status_code, 302)
            self.assertIn("error=confirm", res.headers["Location"])
            self.assertFalse(wanted.has(self.bob_key, first))

            # Bad minimum grade: nothing is saved.
            res = bob.post("/wanted/add", data={"owner_key": self.alice_key,
                                                  "item_id": first["id"], "confirm": "1",
                                                  "min_grade": "12"})
            self.assertIn("error=grade", res.headers["Location"])
            self.assertFalse(wanted.has(self.bob_key, first))

            res = bob.post("/wanted/add", data={"owner_key": self.alice_key,
                                                  "item_id": first["id"], "confirm": "1",
                                                  "min_grade": "9.5"})
            self.assertEqual(res.status_code, 302)
        self.assertTrue(wanted.has(self.bob_key, first))
        row = wanted.list_for(self.bob_key)[0]
        self.assertEqual(row["min_grade"], 9.5)
        self.assertEqual(row["scp_product"], "Michael Jordan #57")
        self.assertEqual(row["image_source"], "sportscardspro")
        decorated = wanted.decorate(row)
        self.assertTrue(decorated["has_image"])
        self.assertEqual(decorated["min_grade_text"], "9.5+")

        anon = self.client_for()
        page = anon.get("/wanted")
        html = page.get_data(as_text=True)
        self.assertIn('src="/wanted/image/%s.webp"' % ident, html)
        self.assertIn("Grade 9.5+: 1 want<", html)
        self.assertIn("Raw: $50.00", html)
        self.assertIn("Grade 9.5+: $300.00", html)
        self.assertIn("Sports Card Pro page", html)
        # A second member wants the same card with any grade.
        wanted.add(self.alice_key, first)
        html = anon.get("/wanted").get_data(as_text=True)
        self.assertIn("Any grade: 1 want<", html)
        self.assertIn("Grade 9.5+: 1 want<", html)
        self.assertIn("2 wants in all", html)
        image = anon.get("/wanted/image/%s.webp" % ident)
        self.assertEqual(image.status_code, 200)
        self.assertEqual(image.mimetype, "image/webp")
        self.assertTrue(image.get_data().startswith(b"RIFF"))
        image.close()
        self.assertEqual(anon.get("/wanted/image/nothex.webp").status_code, 404)
        self.assertEqual(anon.get("/wanted/image/%s.webp" % ("0" * 16)).status_code, 404)
        html = bob.get("/alerts").get_data(as_text=True)
        self.assertIn("Grade 9.5+", html)
        self.assertIn("/wanted/image/%s.webp" % ident, html)
        html = bob.get(detail).get_data(as_text=True)
        self.assertIn("Change grade minimum", html)

        # Bob turns on phone alerts. A listed card below his minimum does not push.
        self.assertEqual(bob.post("/api/push/subscribe", json=SUB).status_code, 200)
        low = self.add_card(ALICE, "Michael Jordan", for_sale=False, price=120.0,
                            set_name="1986-87 Fleer", number="57", year="1986-87",
                            grade=9.0)
        with unittest.mock.patch.object(push, "_send_one") as send_one, \
                unittest.mock.patch.object(web.card_prices, "start_refresh_for"):
            alice = self.client_for(ALICE)
            res = alice.post("/api/sell/%s" % low["id"], json={"for_sale": True})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(send_one.call_count, 0)

        good_photo = pictures.save(ALICE["id"], small_png(), "front")
        good = self.add_card(ALICE, "Michael Jordan", for_sale=False, price=130.0,
                             set_name="1986-87 Fleer", number="57", year="1986-87",
                             grade=9.5, photo=good_photo.name)
        with unittest.mock.patch.object(push, "_send_one") as send_one, \
                unittest.mock.patch.object(web.card_prices, "start_refresh_for"):
            res = alice.post("/api/sell/%s" % good["id"], json={"for_sale": True})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(send_one.call_count, 1)
        payload = json.loads(send_one.call_args[0][1])
        self.assertIn("A card you want is for sale", payload["title"])
        self.assertIn("/trade/photo/%s/" % self.alice_key, payload["image"])

    def test_buying_a_wanted_card_removes_the_buyers_wish(self):
        photo = pictures.save(ALICE["id"], small_png(), "front")
        card = self.add_card(ALICE, "Michael Jordan", for_sale=True, price=100.0,
                             set_name="1986-87 Fleer", number="57", year="1986-87",
                             grade=9.5, photo=photo.name)
        wanted.add(self.bob_key, card, min_grade=9.5)
        wanted.add(self.alice_key, card)
        self.assertTrue(wanted.has(self.bob_key, card))
        self.assertEqual(wanted.summary()[0]["count"], 2)
        order = {"order_id": "SALE12345", "user_key": self.bob_key, "purpose": "sale",
                 "amount": "100.00", "seller_key": self.alice_key,
                 "card_id": card["id"], "escrow": False, "payee_email": ""}
        with web.app.test_request_context("/"):
            with unittest.mock.patch.object(web.paypal, "capture_details",
                                            return_value={"capture_id": "CAP1", "status": "COMPLETED"}), \
                    unittest.mock.patch.object(web, "_push_sale_alerts", return_value=0):
                res = web._finish_sale_return(BOB, self.bob_key, order, "SALE12345",
                                              card, {"status": "COMPLETED"})
        self.assertEqual(res.status_code, 302)
        self.assertIn("pay=success", res.headers["Location"])
        # The buyer's wish is removed; the other member's wish stays.
        self.assertFalse(wanted.has(self.bob_key, card))
        self.assertTrue(wanted.has(self.alice_key, card))
        rows = wanted.summary()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["count"], 1)
        self.assertEqual([g["label"] for g in rows[0]["grades"]], ["Any grade"])

    def test_sale_push_alerts_go_to_seller_buyer_and_owner(self):
        for user, endpoint in ((ALICE, "https://push.example/alice"),
                               (BOB, "https://push.example/bob"),
                               (OWNER, "https://push.example/owner")):
            res = self.client_for(user).post(
                "/api/push/subscribe", json=dict(SUB, endpoint=endpoint))
            self.assertEqual(res.status_code, 200)
        photo = pictures.save(ALICE["id"], small_png(), "front")
        card = {"id": "front1", "name": "Michael Jordan", "number": "57",
                "year": "1986-87", "set": "1986 Fleer", "photo": photo.name}
        sale = {"title": "1986-87 Fleer Michael Jordan #57", "amount": "100.00",
                "card_id": "front1"}
        with web.app.test_request_context("/"):
            with unittest.mock.patch.object(push, "_send_one") as send_one:
                sent = web._push_sale_alerts(sale, card, self.alice_key, self.bob_key)
        self.assertEqual(sent, 3)
        by_endpoint = {call[0][0]["endpoint"]: json.loads(call[0][1])
                       for call in send_one.call_args_list}
        self.assertEqual(by_endpoint["https://push.example/alice"]["title"],
                         "Your card sold")
        self.assertIn("$100.00", by_endpoint["https://push.example/alice"]["body"])
        self.assertEqual(by_endpoint["https://push.example/bob"]["title"],
                         "Purchase complete")
        self.assertEqual(by_endpoint["https://push.example/owner"]["title"],
                         "New card sale")
        self.assertIn("/trade/card/%s/front1" % self.alice_key,
                      by_endpoint["https://push.example/alice"]["url"])

        # Seller and buyer pushes carry the uploaded card picture on a private,
        # unguessable URL; the public trade photo route stays closed after the sale.
        anon = self.client_for()
        for endpoint in ("https://push.example/alice", "https://push.example/bob"):
            image_url = by_endpoint[endpoint]["image"]
            self.assertIn("/sale-photo/", image_url)
            path = "/" + image_url.split("://", 1)[1].split("/", 1)[1]
            res = anon.get(path)
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.get_data(), photo.read_bytes())
            self.assertIn("no-store", res.headers.get("Cache-Control") or "")
            res.close()
        self.assertEqual(by_endpoint["https://push.example/alice"]["image"],
                         by_endpoint["https://push.example/bob"]["image"])
        self.assertNotIn("image", by_endpoint["https://push.example/owner"])
        self.assertEqual(anon.get("/trade/photo/%s/%s" % (self.alice_key, photo.name)).status_code, 404)
        self.assertEqual(anon.get("/sale-photo/" + "0" * 32).status_code, 404)
        self.assertEqual(anon.get("/sale-photo/not-a-token").status_code, 404)
        # An expired token no longer serves the photo.
        token = by_endpoint["https://push.example/bob"]["image"].rsplit("/", 1)[-1]
        record_path = web._sale_photo_folder() / (token + ".json")
        record = json.loads(record_path.read_text(encoding="utf-8"))
        record["expires"] = "2000-01-01T00:00:00Z"
        record_path.write_text(json.dumps(record), encoding="utf-8")
        self.assertEqual(anon.get("/sale-photo/" + token).status_code, 404)


if __name__ == "__main__":
    unittest.main()
