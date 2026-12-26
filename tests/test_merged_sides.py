"""Front and back sides of one physical card show as one card and sell together."""

from __future__ import annotations

import io
import os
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


class MergedSidesTest(unittest.TestCase):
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

    def add_side(self, user, side="front", number="4", photo="", **extra):
        payload = {
            "game": "pokemon", "set": "Base Set", "number": number, "name": "Charizard",
            "year": "1999", "scale": "bgs", "grade": 9.5, "side": side,
            "subgrades": {"centering": 9.5, "corners": 9.5, "edges": 9.5, "surface": 9.5},
            "photo": photo, "flaws": [], "breakdown": {},
        }
        payload.update(extra)
        return accounts.add(user["id"], payload, side=side)[0]

    def add_pair(self, user, number="4", **extra):
        front_photo = pictures.save(user["id"], small_png((200, 30, 30)), "front")
        back_photo = pictures.save(user["id"], small_png((30, 30, 200)), "back")
        front = self.add_side(user, "front", number=number, photo=front_photo.name, **extra)
        back = self.add_side(user, "back", number=number, photo=back_photo.name, **extra)
        return front, back, front_photo, back_photo

    def test_blank_cards_save_without_info_and_stay_apart(self):
        alice = self.client_for(self.alice)

        def save_side(group, side="front"):
            return alice.post("/api/list", json={
                "card": {"game": "", "set": "", "number": "", "name": "",
                         "year": "", "side": side, "scale": "bgs", "group": group,
                         "photo": "", "flaws": [], "breakdown": {}},
                "side": side, "scale": "bgs", "grade": 9.0,
                "subgrades": {"centering": 9.0, "corners": 9.0,
                              "edges": 9.0, "surface": 9.0},
            })

        for group, side in (("g1", "front"), ("g1", "back"), ("g2", "front")):
            res = save_side(group, side)
            self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        listing = alice.get("/api/list").get_json()["cards"]
        self.assertEqual(len(listing), 2)
        first = next(row for row in listing if row.get("group") == "g1")
        self.assertEqual(sorted(first["sides"]), ["back", "front"])
        self.assertEqual(first["name"], "")
        self.assertEqual(first["number"], "")

    def test_front_and_back_are_one_card_in_list_api_dashboard_and_views(self):
        front, back, _, _ = self.add_pair(self.alice)
        alice = self.client_for(self.alice)
        merged = accounts.merged_cards(accounts.read(self.alice["id"]))
        self.assertEqual(len(merged), 1)
        self.assertTrue(merged[0]["merged"])
        self.assertEqual(set(merged[0]["sides"]), {"front", "back"})

        listing = alice.get("/api/list").get_json()["cards"]
        self.assertEqual(len(listing), 1)
        self.assertEqual(listing[0]["id"], front["id"])
        self.assertEqual(listing[0]["sides"]["back"]["id"], back["id"])

        for path in ("/list", "/dashboard"):
            html = alice.get(path).get_data(as_text=True)
            if path == "/list":
                self.assertEqual(html.count('class="ebay-card trade-card'), 1, path)
            # On My list: the check box label, the title, the two picture alts,
            # the graded preview and the card info form value show the name.
            self.assertEqual(html.count("Charizard"), 6 if path == "/list" else 1, path)
            self.assertIn("Front side", html, path)
            self.assertIn("Back side", html, path)

        accounts.set_for_sale(self.alice["id"], front["id"], True)
        anon = self.client_for()
        for path in ("/search", "/trade"):
            html = anon.get(path).get_data(as_text=True)
            self.assertEqual(html.count('class="ebay-card trade-card'), 1, path)
            self.assertIn("Charizard", html, path)
            self.assertIn("Front side", html, path)
            self.assertIn("Back side", html, path)
        search_html = anon.get("/search?q=charizard").get_data(as_text=True)
        self.assertEqual(search_html.count('class="ebay-card trade-card'), 1)

    def test_duplicate_copies_with_their_own_pictures_sell_one_by_one(self):
        made = []
        for front_color, back_color, group in (
                ((200, 30, 30), (30, 30, 200), "g1"),
                ((30, 200, 30), (200, 200, 30), "g2")):
            front_photo = pictures.save(self.alice["id"], small_png(front_color), "front")
            back_photo = pictures.save(self.alice["id"], small_png(back_color), "back")
            front = self.add_side(self.alice, "front", number="50",
                                  photo=front_photo.name, group=group)
            back = self.add_side(self.alice, "back", number="50",
                                 photo=back_photo.name, group=group)
            made.append((front, back))
        merged = accounts.merged_cards(accounts.read(self.alice["id"]))
        self.assertEqual(len(merged), 2)
        self.assertTrue(all(card["merged"] for card in merged))
        self.assertNotEqual(made[0][0]["id"], made[1][0]["id"])

        # Both duplicate copies can be listed and sold, one after the other.
        accounts.set_for_sale(self.alice["id"], made[0][0]["id"], True)
        accounts.set_for_sale(self.alice["id"], made[1][0]["id"], True)
        sold = accounts.sold_ledger(self.alice["id"])
        active = accounts.active_for_sale(accounts.read(self.alice["id"]), sold)
        self.assertEqual(len(active), 2)
        accounts.mark_sold_direct(self.alice["id"], made[0][0]["id"])
        sold = accounts.sold_ledger(self.alice["id"])
        active = accounts.active_for_sale(accounts.read(self.alice["id"]), sold)
        self.assertEqual(len(active), 1)
        accounts.mark_sold_direct(self.alice["id"], made[1][0]["id"])
        sold = accounts.sold_ledger(self.alice["id"])
        self.assertEqual(accounts.active_for_sale(accounts.read(self.alice["id"]), sold), [])

    def test_different_picture_gets_its_own_copy_and_sale_price(self):
        # Two copies of one card: the second copy has its own pictures, in
        # the same grader group or a new group, and its own sale price.
        for index, (group, label) in enumerate((("g1", "same group"), ("g2", "new group"))):
            number = "80" if group == "g1" else "81"
            shift = index * 5
            f1 = pictures.save(self.alice["id"], small_png((200, 30 + shift, 30)), "front")
            b1 = pictures.save(self.alice["id"], small_png((30, 30 + shift, 200)), "back")
            f2 = pictures.save(self.alice["id"], small_png((30, 200, 30 + shift)), "front")
            b2 = pictures.save(self.alice["id"], small_png((200, 200, 30 + shift)), "back")
            params = {"group": group} if group else {}
            self.add_side(self.alice, "front", number=number, photo=f1.name, **params)
            self.add_side(self.alice, "back", number=number, photo=b1.name, **params)
            self.add_side(self.alice, "front", number=number, photo=f2.name, **params)
            self.add_side(self.alice, "back", number=number, photo=b2.name, **params)
            merged = [card for card in accounts.merged_cards(accounts.read(self.alice["id"]))
                      if str(card.get("number") or "") == number]
            self.assertEqual(len(merged), 2, label)
            self.assertTrue(all(card["merged"] for card in merged), label)
            self.assertNotEqual(merged[0]["id"], merged[1]["id"], label)
            accounts.set_details(self.alice["id"], merged[0]["id"], price="10.00")
            accounts.set_details(self.alice["id"], merged[1]["id"], price="25.00")
            accounts.set_for_sale(self.alice["id"], merged[0]["id"], True)
            accounts.set_for_sale(self.alice["id"], merged[1]["id"], True)
            saved = accounts.merged_cards(accounts.read(self.alice["id"]))
            prices = {str(card.get("id")): card.get("price") for card in saved
                      if str(card.get("number") or "") == number}
            self.assertEqual(sorted(prices.values()), [10.0, 25.0], label)
            self.assertEqual(len(accounts.active_for_sale(
                accounts.read(self.alice["id"]), accounts.sold_ledger(self.alice["id"]))), 2 * (index + 1))

    def test_editing_a_card_to_match_another_copy_with_a_new_picture_is_allowed(self):
        first_front, _first_back, _, _ = self.add_pair(self.alice, number="90")
        f2 = pictures.save(self.alice["id"], small_png((30, 200, 30)), "front")
        b2 = pictures.save(self.alice["id"], small_png((200, 200, 30)), "back")
        second_front = self.add_side(self.alice, "front", number="91", photo=f2.name)
        self.add_side(self.alice, "back", number="91", photo=b2.name)
        alice = self.client_for(self.alice)
        res = alice.post("/api/card/details/%s" % second_front["id"], json={
            "name": "Charizard", "set": "Base Set", "number": "90", "year": "1999",
            "maker": ""})
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        saved = res.get_json()["card"]
        self.assertIsNotNone(saved)
        self.assertEqual(saved["number"], "90")
        merged = [card for card in accounts.merged_cards(accounts.read(self.alice["id"]))
                  if str(card.get("number") or "") == "90"]
        self.assertEqual(len(merged), 2)
        ids = {card["id"] for card in merged}
        self.assertEqual(len(ids), 2)
        self.assertIn(first_front["id"], ids)
        accounts.set_details(self.alice["id"], saved["id"], price="12.00")
        by_photo = {card["sides"]["front"]["photo"]: card for card in merged}
        first_id = by_photo[first_front["photo"]]["id"]
        accounts.set_details(self.alice["id"], first_id, price="34.00")
        accounts.set_for_sale(self.alice["id"], first_id, True)
        accounts.set_for_sale(self.alice["id"], saved["id"], True)
        active = [card for card in accounts.active_for_sale(
            accounts.read(self.alice["id"]), accounts.sold_ledger(self.alice["id"]))
            if str(card.get("number") or "") == "90"]
        self.assertEqual(len(active), 2)
        self.assertEqual(sorted(card["price"] for card in active), [12.0, 34.0])

    def test_same_group_with_a_new_picture_does_not_replace_the_saved_copy(self):
        f1 = pictures.save(self.alice["id"], small_png((200, 30, 30)), "front")
        b1 = pictures.save(self.alice["id"], small_png((30, 30, 200)), "back")
        f2 = pictures.save(self.alice["id"], small_png((30, 200, 30)), "front")
        b2 = pictures.save(self.alice["id"], small_png((200, 200, 30)), "back")
        self.add_side(self.alice, "front", number="82", photo=f1.name, group="same")
        self.add_side(self.alice, "back", number="82", photo=b1.name, group="same")
        self.add_side(self.alice, "front", number="82", photo=f2.name, group="same")
        self.add_side(self.alice, "back", number="82", photo=b2.name, group="same")
        merged = accounts.merged_cards(accounts.read(self.alice["id"]))
        self.assertEqual(len(merged), 2)
        photos = {card["sides"]["front"]["photo"] for card in merged}
        self.assertEqual(photos, {f1.name, f2.name})

    def test_duplicate_copy_cannot_reuse_a_picture(self):
        front_photo = pictures.save(self.alice["id"], small_png((200, 30, 30)), "front")
        back_photo = pictures.save(self.alice["id"], small_png((30, 30, 200)), "back")
        other_photo = pictures.save(self.alice["id"], small_png((30, 200, 30)), "back")
        self.add_side(self.alice, "front", number="60", photo=front_photo.name, group="g1")
        self.add_side(self.alice, "back", number="60", photo=back_photo.name, group="g1")
        # The same picture on the same side keeps the one saved copy.
        self.add_side(self.alice, "front", number="60", photo=front_photo.name, group="g2")
        self.assertEqual(len(accounts.merged_cards(accounts.read(self.alice["id"]))), 1)
        # The same picture on the other side of another copy is refused.
        with self.assertRaisesRegex(ValueError, "already used"):
            self.add_side(self.alice, "back", number="60", photo=front_photo.name, group="g3")
        # A new picture makes a second copy with both sides.
        second_front = pictures.save(self.alice["id"], small_png((120, 30, 30)), "front")
        self.add_side(self.alice, "front", number="60", photo=second_front.name, group="g3")
        self.add_side(self.alice, "back", number="60", photo=other_photo.name, group="g3")
        merged = accounts.merged_cards(accounts.read(self.alice["id"]))
        self.assertEqual(len(merged), 2)
        self.assertTrue(all(card["merged"] for card in merged))

    def test_only_both_sides_can_go_on_sale(self):
        alice = self.client_for(self.alice)
        front = self.add_side(self.alice, "front")
        res = alice.post("/api/sell/%s" % front["id"], json={"for_sale": True})
        self.assertEqual(res.status_code, 400)
        self.assertIn("front", res.get_json()["error"])
        self.assertIn("back", res.get_json()["error"])
        with self.assertRaises(ValueError):
            accounts.set_for_sale(self.alice["id"], front["id"], True)

        other = self.add_side(self.alice, "front", number="9")
        res = alice.post("/api/sell/%s" % other["id"], json={"for_sale": True})
        self.assertEqual(res.status_code, 400)

        # A back side alone is also refused.
        back_only = self.add_side(self.alice, "back", number="10")
        res = alice.post("/api/sell/%s" % back_only["id"], json={"for_sale": True})
        self.assertEqual(res.status_code, 400)
        self.assertEqual(alice.get("/search").get_data(as_text=True).count('class="ebay-card trade-card'), 0)

        # The card with both sides can go on sale, and both records are listed.
        back = self.add_side(self.alice, "back")
        res = alice.post("/api/sell/%s" % front["id"], json={"for_sale": True})
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        by_id = {card["id"]: card for card in accounts.read(self.alice["id"])}
        self.assertTrue(by_id[front["id"]]["for_sale"])
        self.assertTrue(by_id[back["id"]]["for_sale"])
        listed = [card for card in res.get_json()["cards"] if card.get("for_sale")]
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]["id"], front["id"])

        # Taking it off sale removes both sides.
        res = alice.post("/api/sell/%s" % back["id"], json={"for_sale": False})
        self.assertEqual(res.status_code, 200)
        by_id = {card["id"]: card for card in accounts.read(self.alice["id"])}
        self.assertFalse(by_id[front["id"]]["for_sale"])
        self.assertFalse(by_id[back["id"]]["for_sale"])

    def test_saving_for_sale_without_the_other_side_is_refused(self):
        with self.assertRaises(ValueError):
            self.add_side(self.alice, "front", for_sale=True)
        self.assertEqual(accounts.read(self.alice["id"]), [])
        # With the other side saved first, saving for sale admits both sides.
        back = self.add_side(self.alice, "back", number="21")
        front = self.add_side(self.alice, "front", number="21", for_sale=True)
        saved = {card["id"]: card for card in accounts.read(self.alice["id"])}
        self.assertTrue(saved[front["id"]]["for_sale"])
        self.assertTrue(saved[back["id"]]["for_sale"])

    def test_price_and_slab_details_apply_to_both_sides(self):
        front, back, _, _ = self.add_pair(self.alice)
        alice = self.client_for(self.alice)
        res = alice.post("/api/card/details/%s" % back["id"],
                         json={"price": "42.00", "slab_company": "PSA", "cert_number": "12345678"})
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        saved = {card["side"]: card for card in accounts.read(self.alice["id"])}
        for side in ("front", "back"):
            self.assertEqual("%.2f" % float(saved[side]["price"]), "42.00")
            self.assertEqual(saved[side]["slab_company"], "PSA")
            self.assertEqual(saved[side]["cert_number"], "12345678")

    def test_remove_takes_both_sides_and_mark_sold_needs_both(self):
        front, back, _, _ = self.add_pair(self.alice)
        alice = self.client_for(self.alice)
        with self.assertRaises(ValueError):
            accounts.mark_sold_direct(self.alice["id"], front["id"])
        res = alice.delete("/api/list/%s" % back["id"])
        self.assertEqual(res.status_code, 200)
        self.assertEqual(accounts.read(self.alice["id"]), [])
        self.assertEqual(res.get_json()["cards"], [])

    def test_back_only_cannot_be_marked_sold_or_bought(self):
        back = self.add_side(self.alice, "back", number="77")
        alice = self.client_for(self.alice)
        res = alice.post("/api/card/sold/%s" % back["id"])
        self.assertEqual(res.status_code, 400)
        self.assertIn("sale", res.get_json()["error"])
        res = alice.post("/api/sell/%s" % back["id"], json={"for_sale": True})
        self.assertEqual(res.status_code, 400)
        self.assertIn("front", res.get_json()["error"])


if __name__ == "__main__":
    unittest.main()
