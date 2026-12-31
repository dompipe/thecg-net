"""My list controls: check boxes, sale action buttons and picture deletion."""

from __future__ import annotations

import io
import os
import re
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as web  # noqa: E402
from grader import accounts, agreements, pictures, profiles  # noqa: E402
from PIL import Image  # noqa: E402


def small_png(color) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (12, 16), color).save(buf, "PNG")
    return buf.getvalue()


class ListControlsTest(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self._env = unittest.mock.patch.dict(os.environ, {"CARDER_DATA": self._temp.name})
        self._env.start()
        self.addCleanup(self._env.stop)
        self.alice = {"id": "alice-id", "email": "alice@example.com", "name": "Alice"}
        self.bob = {"id": "bob-id", "email": "bob@example.com", "name": "Bob"}
        for user in (self.alice, self.bob):
            profiles.save_profile(user)
            agreements.record(user)
        self.alice_key = profiles.key(self.alice["id"])

    def client_for(self, user=None):
        client = web.app.test_client()
        if user:
            with client.session_transaction() as sess:
                sess["user"] = user
                sess["agreed"] = agreements.JOIN_VERSION
        return client

    def add_card(self, user, *, side="front", number="4", name="Charizard",
                 photo="", for_sale=False, price=None, flaws=None):
        payload = {
            "game": "pokemon", "set": "Base Set", "number": number, "name": name,
            "year": "1999", "scale": "bgs", "grade": 9.5, "side": side,
            "subgrades": {"centering": 9.5, "corners": 9.5, "edges": 9.5, "surface": 9.5},
            "photo": photo, "flaws": flaws or [], "breakdown": {},
        }
        card = accounts.add(user["id"], payload, side=side)[0]
        if price is not None:
            accounts.set_details(user["id"], card["id"], price=price)
        if for_sale:
            accounts.set_for_sale(user["id"], card["id"], True)
        return next(row for row in accounts.read(user["id"]) if row["id"] == card["id"])

    def test_list_page_has_check_boxes_and_bulk_photo_and_sale_buttons(self):
        photo = pictures.save(self.alice["id"], small_png((200, 30, 30)), "front")
        front = self.add_card(self.alice, photo=photo.name, price="120.00")
        plain = self.add_card(self.alice, side="back", photo="")
        alice = self.client_for(self.alice)
        res = alice.get("/list")
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)
        # The front and the saved back show as one merged card.
        self.assertEqual(html.count('class="ebay-card trade-card'), 1)
        self.assertIn("Back side", html)
        for token in ('class="card-select"', 'id="list-select-all"', 'id="bulk-sell-btn"',
                      'id="bulk-unsell-btn"', 'id="bulk-photo-delete-btn"',
                      "Put selected for sale", "Take selected off sale",
                      "Delete selected pictures", "Delete picture",
                      'value="%s"' % front["id"], 'data-has-photo="1"'):
            self.assertIn(token, html)
        self.assertNotIn('value="%s"' % plain["id"], html)
        # Only the card with a picture has a per-card Delete picture button.
        self.assertEqual(html.count('class="btn btn-sm photo-delete-btn"'), 1)
        self.assertIn('class="btn btn-sm photo-delete-btn" type="button" data-id="%s"'
                      % front["id"], html)
        # Bulk delete buttons must not use the card remove handler class.
        self.assertNotIn('list-remove" type="button" id="bulk-photo-delete-btn"', html)
        # Public pages never show selection boxes or delete buttons.
        accounts.set_for_sale(self.alice["id"], front["id"], True)
        anon = self.client_for()
        for path in ("/trade", "/search"):
            public = anon.get(path).get_data(as_text=True)
            self.assertNotIn("card-select", public, path)
            self.assertNotIn("bulk-sell-btn", public, path)
            self.assertNotIn("photo-delete-btn", public, path)
        other = self.client_for(self.bob).get("/trade").get_data(as_text=True)
        self.assertNotIn("photo-delete-btn", other)
        self.assertNotIn("card-select", other)
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "static", "trade.js"), encoding="utf-8") as fh:
            js = fh.read()
        for token in ("/api/card/photo/", "bulk-sell-btn", "bulk-unsell-btn",
                      "bulk-photo-delete-btn", "photo-delete-btn",
                      "list-select-all", "method: \"DELETE\"", "reloadAfterFee"):
            self.assertIn(token, js)

    def test_list_photo_view_uses_saved_outline_without_cropping_the_file(self):
        raw = small_png((200, 30, 30))
        photo = pictures.save(self.alice["id"], raw, "front")
        quad = [[1.5, 2.0], [11.5, 2.0], [11.0, 15.5], [1.0, 15.0]]
        payload = {
            "game": "pokemon", "set": "Base Set", "number": "4", "name": "Charizard",
            "year": "1999", "scale": "bgs", "grade": 9.5, "side": "front",
            "subgrades": {"centering": 9.5, "corners": 9.5, "edges": 9.5, "surface": 9.5},
            "photo": photo.name, "flaws": [], "breakdown": {},
            "guide": {"frame": {"left": 10, "right": 20, "top": 30, "bottom": 40}},
            "photo_quad": quad,
        }
        accounts.add(self.alice["id"], payload, side="front")
        stored = next(row for row in accounts.read(self.alice["id"]) if row.get("photo"))
        self.assertEqual(stored["photo_quad"], quad)
        alice = self.client_for(self.alice)
        html = alice.get("/list").get_data(as_text=True)
        # My list uses small cropped picture files: one with guides and one
        # without, for each side. The guide frame rides on the picture.
        self.assertIn("card-crop-file", html)
        self.assertIn("data-crop-guides=\"/my-photo/crop/", html)
        self.assertIn("data-crop-plain=\"/my-photo/crop/", html)
        self.assertIn("inner-guides-toggle", html)
        self.assertIn("Hide inner guides", html)
        front_urls = sorted(set(re.findall(
            r'/my-photo/crop/%s/(?:plain|guides)\?v=[0-9a-f]+' % stored["id"], html)))
        self.assertEqual(len(front_urls), 2, front_urls)
        images = []
        for url in front_urls:
            res = alice.get(url)
            self.assertEqual(res.status_code, 200, url)
            self.assertEqual(res.mimetype, "image/webp")
            images.append(res.get_data())
        self.assertNotEqual(images[0], images[1])
        # An older card with no saved frame falls back to its centering widths
        # and to its guide outline.
        guide_quad = [[2.0, 2.0], [10.0, 2.0], [10.0, 14.0], [2.0, 14.0]]
        old_photo = pictures.save(self.alice["id"], small_png((20, 200, 30)), "back")
        old_payload = dict(payload, side="back", photo=old_photo.name,
                           guide={"quad": guide_quad}, photo_quad=None,
                           breakdown={"centering": {"left_px": 100, "right_px": 80,
                                                   "top_px": 120, "bottom_px": 60}})
        accounts.add(self.alice["id"], old_payload, side="back")
        html = alice.get("/list").get_data(as_text=True)
        old = next(row for row in accounts.read(self.alice["id"])
                   if row.get("photo") == old_photo.name)
        old_urls = sorted(set(re.findall(
            r'/my-photo/crop/%s/(?:plain|guides)\?v=[0-9a-f]+' % old["id"], html)))
        self.assertEqual(len(old_urls), 2, old_urls)
        for url in old_urls:
            res = alice.get(url)
            self.assertEqual(res.status_code, 200, url)
            self.assertEqual(res.mimetype, "image/webp")
        self.assertIn('"left": 100.0', html)
        self.assertIn('"right": 1000.0', html)
        # Another account cannot get the cropped file.
        self.assertEqual(self.client_for(self.bob).get(old_urls[0]).status_code, 404)
        # The card page shows the same cropped photo and guide switch as the
        # other non-grader pages.
        detail = alice.get("/trade/card/%s/%s" % (self.alice_key, stored["id"]))
        self.assertEqual(detail.status_code, 200)
        detail_html = detail.get_data(as_text=True)
        self.assertIn("data-crop-plain=\"/my-photo/crop/", detail_html)
        self.assertIn("data-crop-guides=\"/my-photo/crop/", detail_html)
        self.assertIn("inner-guides-toggle", detail_html)
        # Trade and Search have the switch too, and the public card photo
        # carries its guide frame.
        accounts.set_for_sale(self.alice["id"], stored["id"], True)
        anon = self.client_for()
        for path in ("/trade", "/search"):
            public = anon.get(path).get_data(as_text=True)
            self.assertIn("inner-guides-toggle", public, path)
            self.assertIn("card-crop-file", public, path)
            self.assertIn("data-crop-guides=\"/trade/photo/crop/", public, path)
            public_urls = sorted(set(re.findall(
                r'/trade/photo/crop/[0-9a-f]+/[0-9a-f]+/(?:plain|guides)\?v=[0-9a-f]+',
                public)))
            self.assertEqual(len(public_urls), 4, public_urls)
            for url in public_urls:
                res = anon.get(url)
                self.assertEqual(res.status_code, 200, url)
                self.assertEqual(res.mimetype, "image/webp")
                res.close()
        # The kept photo is not cropped or changed.
        self.assertEqual(pictures.read(self.alice["id"], photo.name), photo.read_bytes())
        self.assertEqual(pictures.read(self.alice["id"], old_photo.name),
                         old_photo.read_bytes())

    def test_single_side_card_cannot_be_listed_and_says_why(self):
        front = self.add_card(self.alice, photo="", price="600.00")
        alice = self.client_for(self.alice)
        html = alice.get("/list").get_data(as_text=True)
        self.assertIn('id="toast"', html)
        self.assertIn("Add the back side to sell", html)
        self.assertNotIn('class="btn btn-sm sell-btn" type="button" data-id=', html)
        res = alice.post("/api/sell/%s" % front["id"], json={"for_sale": True})
        self.assertEqual(res.status_code, 400)
        self.assertIn("front", res.get_json()["error"])
        self.assertIn("back", res.get_json()["error"])
        # With the other side saved, the Sell button comes back.
        self.add_card(self.alice, side="back", photo="")
        html = alice.get("/list").get_data(as_text=True)
        self.assertIn(">Sell this card</button>", html)
        self.assertNotIn("Add the back side to sell", html)

    def test_list_page_has_search_and_20_card_pagination(self):
        for index in range(45):
            self.add_card(self.alice, number=str(index + 1), name="List Card %02d" % index)
        alice = self.client_for(self.alice)
        res = alice.get("/list")
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)
        self.assertEqual(html.count('class="ebay-card trade-card'), 45)
        for token in ('id="list-search"', 'id="list-load-more"', 'Show next 20',
                      'id="list-pager"', 'id="list-page-status"', 'data-search="'):
            self.assertIn(token, html)
        # The first 20 cards show; cards after 20 start hidden for paging.
        self.assertRegex(html, r'data-id="[^"]+"[^>]*data-search="[^"]*"[^>]*hidden>')
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "static", "trade.js"), encoding="utf-8") as fh:
            js = fh.read()
        for token in ("PAGE_SIZE = 20", "Show next 20", "list-search", "list-pager",
                      "list-load-more", "aria-current", "dataset.page"):
            self.assertIn(token, js)

    def test_owner_deletes_card_picture_and_card_comes_off_sale(self):
        front_photo = pictures.save(self.alice["id"], small_png((200, 30, 30)), "front")
        back_photo = pictures.save(self.alice["id"], small_png((30, 30, 200)), "back")
        front = self.add_card(self.alice, side="front", photo=front_photo.name, price="120.00")
        back = self.add_card(self.alice, side="back", photo=back_photo.name)
        accounts.set_for_sale(self.alice["id"], front["id"], True)
        before = {c["side"]: c for c in accounts.read(self.alice["id"])}
        self.assertTrue(before["front"]["for_sale"])
        self.assertTrue(before["back"]["for_sale"])
        self.assertTrue(accounts.promotion_allowed(before["front"]))
        alice = self.client_for(self.alice)
        bob = self.client_for(self.bob)
        anon = self.client_for()
        # Signed-out and other users cannot delete the picture.
        self.assertEqual(anon.delete("/api/card/photo/%s" % front["id"]).status_code, 401)
        self.assertEqual(bob.delete("/api/card/photo/%s" % front["id"]).status_code, 404)
        self.assertTrue(front_photo.is_file())
        res = alice.delete("/api/card/photo/%s" % front["id"])
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        body = res.get_json()
        self.assertTrue(body["ok"])
        self.assertTrue(body["photo_removed"])
        self.assertTrue(body["photo_deleted"])
        saved = {c["side"]: c for c in accounts.read(self.alice["id"])}
        self.assertEqual(saved["front"]["photo"], "")
        self.assertEqual(saved["front"]["grade"], 9.5)
        self.assertEqual("%.2f" % float(saved["front"]["price"]), "120.00")
        self.assertFalse(saved["front"]["for_sale"])
        self.assertFalse(saved["front"]["photo_permission"]["active"])
        # The saved other side is off sale too, and keeps its own picture.
        self.assertFalse(saved["back"]["for_sale"])
        self.assertFalse(saved["back"]["photo_permission"]["active"])
        self.assertEqual(saved["back"]["photo"], back_photo.name)
        self.assertTrue(back_photo.is_file())
        self.assertFalse(front_photo.is_file())
        self.assertEqual(alice.get("/my-photo/" + front_photo.name).status_code, 404)
        photo = alice.get("/my-photo/" + back_photo.name)
        self.assertEqual(photo.status_code, 200)
        photo.close()
        # Public views lose the card; the owner still sees it, now without a picture.
        self.assertEqual(anon.get("/trade/card/%s/%s" % (self.alice_key, front["id"])).status_code, 404)
        self.assertNotIn("Charizard", anon.get("/trade").get_data(as_text=True))
        owner_html = alice.get("/trade/card/%s/%s"
                               % (self.alice_key, front["id"])).get_data(as_text=True)
        self.assertIn("No saved photo for this card.", owner_html)
        self.assertNotIn("photo-delete-btn", owner_html)
        list_html = alice.get("/list").get_data(as_text=True)
        self.assertIn("Back side", list_html)
        self.assertEqual(list_html.count('class="btn btn-sm photo-delete-btn"'), 1)
        # A card with no picture is a harmless no-op, and an unknown card is 404.
        res = alice.delete("/api/card/photo/%s" % front["id"])
        self.assertEqual(res.status_code, 200)
        self.assertFalse(res.get_json()["photo_removed"])
        self.assertEqual(alice.delete("/api/card/photo/not-a-card").status_code, 404)

    def test_shared_photo_stays_until_the_last_card_lets_it_go(self):
        photo = pictures.save(self.alice["id"], small_png((90, 90, 20)), "front")
        front = self.add_card(self.alice, side="front", photo=photo.name)
        back = self.add_card(self.alice, side="back", photo=photo.name)
        alice = self.client_for(self.alice)
        first = alice.delete("/api/card/photo/%s" % front["id"])
        self.assertEqual(first.status_code, 200)
        self.assertTrue(first.get_json()["photo_removed"])
        self.assertFalse(first.get_json()["photo_deleted"])
        self.assertTrue(photo.is_file())
        saved = {c["side"]: c for c in accounts.read(self.alice["id"])}
        self.assertEqual(saved["front"]["photo"], "")
        self.assertEqual(saved["back"]["photo"], photo.name)
        second = alice.delete("/api/card/photo/%s" % back["id"])
        self.assertEqual(second.status_code, 200)
        self.assertTrue(second.get_json()["photo_deleted"])
        self.assertFalse(photo.is_file())

    def test_removing_a_card_deletes_its_pictures_and_unused_pictures_are_not_listed(self):
        front_photo = pictures.save(self.alice["id"], small_png((10, 150, 40)), "front")
        back_photo = pictures.save(self.alice["id"], small_png((40, 150, 10)), "back")
        front = self.add_card(self.alice, side="front", photo=front_photo.name)
        back = self.add_card(self.alice, side="back", photo=back_photo.name)
        alice = self.client_for(self.alice)
        bob = self.client_for(self.bob)
        anon = self.client_for()
        res = alice.delete("/api/list/%s" % back["id"])
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json()["photos_deleted"], 2)
        self.assertFalse(front_photo.is_file())
        self.assertFalse(back_photo.is_file())
        self.assertEqual(accounts.read(self.alice["id"]), [])
        html = alice.get("/list").get_data(as_text=True)
        self.assertNotIn("unused-pictures", html)
        self.assertNotIn("Saved pictures not on a card", html)
        self.assertNotIn(front_photo.name, html)
        self.assertNotIn(back_photo.name, html)
        # A legacy unused picture is not listed on the page either.
        photo = pictures.save(self.alice["id"], small_png((150, 40, 10)), "front")
        html = alice.get("/list").get_data(as_text=True)
        self.assertNotIn("/my-photo/" + photo.name, html)
        self.assertNotIn("unused-pictures", anon.get("/trade").get_data(as_text=True))
        # Only the owner can delete the stored picture.
        self.assertEqual(anon.delete("/api/photo/" + photo.name).status_code, 401)
        self.assertEqual(bob.delete("/api/photo/" + photo.name).status_code, 404)
        self.assertTrue(photo.is_file())
        res = alice.delete("/api/photo/" + photo.name)
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        self.assertTrue(res.get_json()["photo_deleted"])
        self.assertFalse(photo.is_file())
        # A picture used by a card is not deleted through the unused-picture route.
        used = pictures.save(self.alice["id"], small_png((40, 10, 150)), "back")
        self.add_card(self.alice, side="back", photo=used.name)
        res = alice.delete("/api/photo/" + used.name)
        self.assertEqual(res.status_code, 409)
        self.assertTrue(used.is_file())
        # Missing and malformed names are refused.
        self.assertEqual(alice.delete("/api/photo/not-there.png").status_code, 404)
        self.assertEqual(alice.delete("/api/photo/bad%20name.png").status_code, 404)

    def test_saving_a_new_photo_for_a_card_deletes_the_old_photo(self):
        old_photo = pictures.save(self.alice["id"], small_png((12, 80, 120)), "front")
        card = self.add_card(self.alice, photo=old_photo.name)
        new_photo = pictures.save(self.alice["id"], small_png((120, 80, 12)), "front")
        alice = self.client_for(self.alice)
        res = alice.post("/api/list", json={"card": {
            "game": "pokemon", "set": "Base Set", "number": "4", "name": "Charizard",
            "year": "1999", "scale": "bgs", "grade": 9.0, "side": "front",
            "subgrades": {"centering": 9.0, "corners": 9.0, "edges": 9.0, "surface": 9.0},
            "photo": new_photo.name, "flaws": [], "breakdown": {},
        }})
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        self.assertFalse(old_photo.is_file())
        self.assertTrue(new_photo.is_file())
        saved = accounts.read(self.alice["id"])[0]
        self.assertEqual(saved["id"], card["id"])
        self.assertEqual(saved["photo"], new_photo.name)

    def test_ungraded_cards_cannot_be_saved_or_shown_in_my_list(self):
        alice = self.client_for(self.alice)
        res = alice.post("/api/list", json={"card": {
            "game": "pokemon", "set": "Base Set", "number": "4", "name": "Charizard",
            "year": "1999", "scale": "bgs", "side": "front", "subgrades": {},
        }})
        self.assertEqual(res.status_code, 400)
        self.assertIn("grade", res.get_json()["error"])
        self.assertEqual(accounts.read(self.alice["id"]), [])
        # An old ungraded record is hidden from My list and its JSON API.
        raw = accounts.card_of({
            "game": "pokemon", "set": "Base Set", "number": "4", "name": "Hidden Ungraded",
            "year": "1999", "scale": "bgs", "side": "front",
        }, "front")
        list_path = accounts.folder() / (self.alice_key + ".json")
        list_path.write_text(__import__("json").dumps({"cards": [raw]}), encoding="utf-8")
        html = alice.get("/list").get_data(as_text=True)
        self.assertNotIn("Hidden Ungraded", html)
        self.assertEqual(alice.get("/api/list").get_json()["cards"], [])

    def test_deleted_picture_file_is_not_rendered_on_list_or_public_pages(self):
        photo = pictures.save(self.alice["id"], small_png((90, 20, 140)), "front")
        front = self.add_card(self.alice, side="front", photo=photo.name)
        self.add_card(self.alice, side="back", photo="")
        accounts.set_for_sale(self.alice["id"], front["id"], True)
        photo.unlink()
        alice = self.client_for(self.alice)
        anon = self.client_for()
        listing = alice.get("/api/list").get_json()["cards"]
        self.assertTrue(listing)
        self.assertNotIn(photo.name, __import__("json").dumps(listing))
        for card in listing:
            self.assertEqual(card["photo"], "")
            for side_card in (card.get("sides") or {}).values():
                self.assertEqual(side_card["photo"], "")
        for client, path in ((alice, "/list"), (anon, "/trade"), (anon, "/search")):
            html = client.get(path).get_data(as_text=True)
            self.assertNotIn(photo.name, html, path)
            self.assertNotIn("/my-photo/" + photo.name, html, path)
            self.assertNotIn("/trade/photo/", html, path)

    def test_picture_delete_refuses_paths_temporary_files_and_other_users(self):
        photo = pictures.save(self.alice["id"], small_png((1, 2, 3)), "front")
        self.assertFalse(pictures.delete(self.alice["id"], "../" + photo.name))
        self.assertFalse(pictures.delete(self.alice["id"], ""))
        self.assertFalse(pictures.delete(self.alice["id"], "other.png"))
        self.assertFalse(pictures.delete(self.bob["id"], photo.name))
        tmp = photo.with_name(photo.name + ".tmp")
        tmp.write_bytes(b"partial")
        self.assertFalse(pictures.delete(self.alice["id"], tmp.name))
        self.assertTrue(tmp.is_file())
        self.assertTrue(photo.is_file())

    def test_deleted_picture_hides_zoom_buttons_and_flaw_legend(self):
        photo = pictures.save(self.alice["id"], small_png((80, 120, 40)), "front")
        card = self.add_card(self.alice, photo=photo.name, flaws=[
            {"box": [100, 200, 300, 40], "kind": "scratch", "label": "long scratch"}])
        alice = self.client_for(self.alice)
        url = "/trade/card/%s/%s" % (self.alice_key, card["id"])
        before = alice.get(url).get_data(as_text=True)
        self.assertIn("data-detail-zoom", before)
        self.assertIn("flaw-legend", before)
        self.assertIn("marked on the photo", before)
        res = alice.delete("/api/card/photo/%s" % card["id"])
        self.assertEqual(res.status_code, 200)
        after = alice.get(url).get_data(as_text=True)
        self.assertIn("No saved photo for this card.", after)
        for token in ("data-detail-zoom", "flaw-legend", "flaw-toggle", "marked on the photo",
                      "photo-delete-btn"):
            self.assertNotIn(token, after)

    def test_detail_page_offers_delete_picture_only_to_the_owner(self):
        photo = pictures.save(self.alice["id"], small_png((160, 60, 90)), "front")
        card = self.add_card(self.alice, photo=photo.name)
        self.add_card(self.alice, side="back", photo="")
        accounts.set_for_sale(self.alice["id"], card["id"], True)
        url = "/trade/card/%s/%s" % (self.alice_key, card["id"])
        owner = self.client_for(self.alice).get(url).get_data(as_text=True)
        self.assertIn('class="btn btn-sm photo-delete-btn" type="button" data-id="%s"'
                      % card["id"], owner)
        visitor = self.client_for().get(url).get_data(as_text=True)
        self.assertNotIn("photo-delete-btn", visitor)
        self.assertIn("Front side", visitor)


if __name__ == "__main__":
    unittest.main()
