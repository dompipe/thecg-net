"""Visitors who are not signed in keep a card and photo archive in their browser.

A visitor gets one free card each day, then must sign in to grade more. Their
cookie holds a random hash that names the archive. When they sign in with
Google and pay, the photos and cards of the archive move into the account.
"""

import base64
import io
import os
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as web  # noqa: E402
from grader import accounts, agreements, pictures, profiles, usage, visitors  # noqa: E402


def small_png() -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (6, 8), (30, 100, 170)).save(buf, "PNG")
    return buf.getvalue()


class VisitorArchiveTest(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        patcher = unittest.mock.patch.dict(os.environ, {"CARDER_DATA": self._temp.name})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.hash = "a1b2c3d4e5f60718293a4b5c6d7e8f90"
        self.guest = visitors.guest_user(self.hash)
        self.user = {"id": "payer-id", "email": "payer@example.com", "name": "Payer"}
        profiles.save_profile(self.user)
        agreements.record(self.user)
        self.client = web.app.test_client()
        self.client.set_cookie(visitors.COOKIE, self.hash)

    def add_guest_card(self, raw=None):
        raw = small_png() if raw is None else raw
        saved = pictures.save(self.guest["id"], raw, "front")
        res = self.client.post("/api/list", json={
            "side": "front",
            "card": {"name": "Visitor Card", "number": "7", "set": "Base", "year": "1990",
                     "game": "pokemon", "side": "front", "scale": "bgs", "grade": 9.5,
                     "subgrades": {"centering": 9.5}, "photo": saved.name},
        })
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        return raw, saved

    def test_a_visitor_gets_free_cards_and_keeps_cards_and_photos(self):
        res = self.client.get("/api/quota")
        self.assertEqual(res.status_code, 200)
        quota = res.get_json()["quota"]
        self.assertTrue(quota["guest"])
        self.assertEqual(quota["free_cards"], usage.GUEST_FREE_CARDS)
        self.assertEqual(quota["remaining_cards"], usage.GUEST_FREE_CARDS)

        raw, saved = self.add_guest_card()
        self.assertTrue(visitors.has_archive(self.hash))
        res = self.client.get("/api/list")
        body = res.get_json()
        self.assertFalse(body["signed_in"])
        self.assertTrue(body["guest"])
        self.assertEqual([card["name"] for card in body["cards"]], ["Visitor Card"])
        self.assertEqual(body["cards"][0]["photo"], saved.name)

        res = self.client.get("/api/photos")
        self.assertEqual(res.status_code, 200)
        self.assertIn(saved.name, [photo["name"] for photo in res.get_json()["photos"]])
        res = self.client.get("/my-photo/" + saved.name)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data, saved.read_bytes())
        res.close()

        # A browser with another hash does not see the archive.
        other = web.app.test_client()
        other.set_cookie(visitors.COOKIE, "0" * 32)
        self.assertEqual(other.get("/api/list").get_json()["cards"], [])
        self.assertEqual(other.get("/my-photo/" + saved.name).status_code, 404)

    def test_when_the_free_card_is_used_the_visitor_must_sign_in(self):
        self.add_guest_card()
        for n in range(usage.GUEST_FREE_CARDS):
            usage.charge_card(self.guest, "guest-photo-%d" % n)
        image = "data:image/png;base64," + base64.b64encode(small_png()).decode("ascii")
        res = self.client.post("/api/analyze", json={"side": "front", "image": image})
        self.assertEqual(res.status_code, 401)
        body = res.get_json()
        self.assertTrue(body["guest"])
        self.assertTrue(body["sign_in_required"])
        self.assertFalse(body["signed_in"])
        self.assertEqual(body["login"], "/login?next=/grader")
        self.assertIn("Join free", body["error"])
        # The photos and the card are still there after the free card is used.
        self.assertTrue(visitors.has_archive(self.hash))
        self.assertEqual(len(self.client.get("/api/list").get_json()["cards"]), 1)

    def test_payment_after_sign_in_moves_the_archive_into_the_account(self):
        raw, saved = self.add_guest_card()
        with self.client.session_transaction() as sess:
            sess["user"] = self.user
            sess["agreed"] = agreements.JOIN_VERSION
        with unittest.mock.patch.object(web.paypal, "configured", return_value=True), \
                unittest.mock.patch.object(web.paypal, "create_order",
                                          return_value={"id": "ORDERARC123",
                                                        "approve_url": "https://paypal.test/pass"}), \
                unittest.mock.patch.object(web.paypal, "capture_order",
                                          return_value={"status": "COMPLETED"}), \
                unittest.mock.patch.object(web.paypal, "api_base",
                                          return_value="https://api-m.paypal.com"):
            res = self.client.get("/paypal/pass")
            self.assertEqual(res.status_code, 302)
            res = self.client.get("/paypal/return?token=ORDERARC123")
            self.assertEqual(res.status_code, 302)
            self.assertIn("pay=pass", res.headers["Location"])
        self.assertTrue(usage.status(self.user)["pass_active"])
        # The card and the photo are now in the account.
        cards = accounts.read(self.user["id"])
        self.assertEqual([card["name"] for card in cards], ["Visitor Card"])
        self.assertEqual(cards[0]["photo"], saved.name)
        photo = self.client.get("/my-photo/" + saved.name)
        self.assertEqual(photo.status_code, 200)
        self.assertEqual(photo.data, pictures.read(self.user["id"], saved.name))
        photo.close()
        self.assertEqual(len(self.client.get("/api/list").get_json()["cards"]), 1)
        # The visitor archive is gone.
        self.assertFalse(visitors.has_archive(self.hash))

    def test_signing_in_with_an_active_pass_opens_the_archive(self):
        raw, saved = self.add_guest_card()
        usage.credit_pass(self.user)
        with self.client.session_transaction() as sess:
            sess["pending_user"] = self.user
        res = self.client.post("/join", data={"agree": "1"})
        self.assertEqual(res.status_code, 302)
        cards = accounts.read(self.user["id"])
        self.assertEqual(cards[0]["photo"], saved.name)
        photo = self.client.get("/my-photo/" + saved.name)
        self.assertEqual(photo.status_code, 200)
        self.assertEqual(photo.data, pictures.read(self.user["id"], saved.name))
        photo.close()
        self.assertFalse(visitors.has_archive(self.hash))

    def test_plain_sign_in_before_payment_keeps_the_archive_for_later(self):
        self.add_guest_card()
        with self.client.session_transaction() as sess:
            sess["pending_user"] = self.user
        res = self.client.post("/join", data={"agree": "1"})
        self.assertEqual(res.status_code, 302)
        self.assertFalse(usage.status(self.user)["pass_active"])
        # No pass yet: the archive waits in the browser.
        self.assertTrue(visitors.has_archive(self.hash))
        self.assertEqual(accounts.read(self.user["id"]), [])

    def test_the_archive_needs_the_cookie_hash_of_the_same_browser(self):
        raw, saved = self.add_guest_card()
        other_hash = "f" * 32
        self.assertEqual(visitors.claim(self.user, other_hash), 0)
        self.assertEqual(visitors.claim(self.user, "../bad"), 0)
        self.assertTrue(visitors.has_archive(self.hash))
        self.assertEqual(accounts.read(self.user["id"]), [])
        # The matching hash moves one photo and one card and removes the archive.
        self.assertEqual(visitors.claim(self.user, self.hash), 2)
        self.assertFalse(visitors.has_archive(self.hash))
        self.assertTrue((pictures.folder(self.user["id"]) / saved.name).is_file())


if __name__ == "__main__":
    unittest.main()
