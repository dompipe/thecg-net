"""The wanted page accepts cards with no page on the site and a minimum grade."""

from __future__ import annotations

import io
import os
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as web  # noqa: E402
from grader import agreements, profiles, wanted  # noqa: E402
from PIL import Image  # noqa: E402


def small_png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (20, 28), (40, 90, 160)).save(buf, "PNG")
    return buf.getvalue()

ALICE = {"id": "alice-id", "email": "alice@example.com", "name": "Alice"}
BOB = {"id": "bob-id", "email": "bob@example.com", "name": "Bob"}


class WantedCustomTest(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self._env = unittest.mock.patch.dict(os.environ, {"CARDER_DATA": self._temp.name})
        self._env.start()
        self.addCleanup(self._env.stop)
        for user in (ALICE, BOB):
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

    def test_anonymous_visitors_see_the_form_but_must_sign_in_to_add(self):
        anon = self.client_for()
        res = anon.get("/wanted")
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)
        self.assertIn("Want a card that is not on the site?", html)
        self.assertIn("does not need a card page on The Card Game", html)
        self.assertIn('href="/login?next=/wanted"', html)
        self.assertNotIn('action="/wanted/custom"', html)
        res = anon.post("/wanted/custom", data={"name": "Hidden Card"})
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], "/login?next=/wanted")
        self.assertEqual(wanted.list_for(self.alice_key), [])

    def test_member_adds_an_unregistered_card_with_a_minimum_grade(self):
        alice = self.client_for(ALICE)
        html = alice.get("/wanted").get_data(as_text=True)
        self.assertIn('action="/wanted/custom"', html)
        self.assertIn("Add to wanted cards", html)
        guide = {"product_id": "999001", "product": "Prototype Test Card",
                 "set": "2024 Promo Set", "image": "https://images.sportscardspro.com/p-999001.jpg",
                 "url": "https://www.sportscardspro.com/game/x/prototype-test-card-999001",
                 "prices": {"Ungraded": 12.5, "Grade 9": 45.0, "Grade 9.5": 100.0},
                 "raw": 12.5, "updated": "2026-12-25T00:00:00Z", "note": ""}
        with unittest.mock.patch.object(web.card_prices, "wanted_price_guide",
                                        return_value=guide) as guide_lookup, \
                unittest.mock.patch.object(web.card_prices, "wanted_image",
                                           return_value=small_png()) as image_lookup:
            res = alice.post("/wanted/custom", data={
                "name": "  Prototype Test Card  ", "year": " 2024 ",
                "set": " Promo Set ", "number": " P-07 ", "min_grade": "9.5",
            })
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], "/wanted?custom=saved")
        self.assertEqual(guide_lookup.call_args[0][0], {
            "name": "Prototype Test Card", "year": "2024",
            "set": "Promo Set", "number": "P-07",
        })
        self.assertEqual(image_lookup.call_args[0][0], guide["image"])
        rows = wanted.list_for(self.alice_key)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["name"], "Prototype Test Card")
        self.assertEqual(row["year"], "2024")
        self.assertEqual(row["set"], "Promo Set")
        self.assertEqual(row["number"], "P-07")
        self.assertEqual(row["min_grade"], 9.5)
        self.assertEqual(row["label"], "2024 Promo Set Prototype Test Card #P-07")
        self.assertEqual(row["image_source"], "sportscardspro")
        self.assertEqual(row["scp_product"], "Prototype Test Card")
        self.assertEqual(row["scp_url"], guide["url"])
        self.assertTrue(wanted.has_image(row["id"]))
        self.assertEqual(row["price_guide"]["prices"]["Ungraded"], 12.5)
        self.assertEqual(row["price_guide"]["prices"]["Grade 9.5"], 100.0)
        # The card matches a later card with the same details.
        self.assertTrue(wanted.matches({
            "name": "Prototype Test Card", "year": "2024",
            "set": "Promo Set", "number": "P-07",
        }, row))

        self.assertEqual(alice.get("/wanted/image/%s.webp" % row["id"]).status_code, 200)
        page = alice.get("/wanted?custom=saved").get_data(as_text=True)
        self.assertIn("Your wanted card was added to the list with the Sports Card Pro picture.", page)
        self.assertIn("Prototype Test Card", page)
        self.assertIn("Promo Set", page)
        self.assertIn("Grade 9.5+: 1 want", page)
        self.assertIn("Raw: $12.50", page)
        self.assertIn("Grade 9.5+: $100.00", page)
        self.assertIn("You want this", page)
        self.assertIn('src="/wanted/image/%s.webp"' % row["id"], page)
        public = self.client_for().get("/wanted").get_data(as_text=True)
        self.assertIn("Prototype Test Card", public)
        self.assertIn("Grade 9.5+: 1 want", public)
        self.assertNotIn("alice@example.com", public)

    def test_name_only_card_shows_any_grade_and_updates_keep_one_wish(self):
        lookup = unittest.mock.patch.object(
            web.card_prices, "lookup_card_by_name",
            return_value={"note": "No matching card was found on Sports Card Pro."})
        lookup.start()
        self.addCleanup(lookup.stop)
        alice = self.client_for(ALICE)
        res = alice.post("/wanted/custom", data={"name": "Mystery Promo"})
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], "/wanted?custom=saved_nopic")
        page = alice.get("/wanted?custom=saved_nopic").get_data(as_text=True)
        self.assertIn("Your wanted card was added to the list. No Sports Card Pro picture was saved.", page)
        page = self.client_for().get("/wanted").get_data(as_text=True)
        self.assertIn("Mystery Promo", page)
        self.assertIn("Any grade: 1 want", page)

        # The same card again updates the minimum grade and does not make a duplicate.
        res = alice.post("/wanted/custom", data={
            "name": "Mystery Promo", "min_grade": "10",
        })
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], "/wanted?custom=saved_nopic")
        rows = wanted.list_for(self.alice_key)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["min_grade"], 10.0)
        page = self.client_for().get("/wanted").get_data(as_text=True)
        self.assertIn("Grade 10+: 1 want", page)
        self.assertNotIn("Any grade: 1 want", page)

        # Another member adds the same card: the public list counts two people.
        bob = self.client_for(BOB)
        bob.post("/wanted/custom", data={"name": "Mystery Promo"})
        rows = wanted.list_for(self.bob_key)
        self.assertEqual(len(rows), 1)
        page = self.client_for().get("/wanted").get_data(as_text=True)
        self.assertIn("2 wants in all", page)

    def test_name_lookup_scraped_details_are_verified_before_adding(self):
        alice = self.client_for(ALICE)
        candidate = {
            "product_id": "90916", "product": "Kareem Abdul-Jabbar #1",
            "set": "Fleer Sticker", "image": "https://images.sportscardspro.com/k.jpg",
            "url": "https://www.sportscardspro.com/game/90916",
            "name": "Kareem Abdul-Jabbar", "year": "1986", "maker": "Fleer",
            "number": "1", "note": "",
        }
        guide = {"product_id": "90916", "product": "Kareem Abdul-Jabbar #1",
                 "set": "Fleer Sticker", "image": candidate["image"],
                 "url": candidate["url"], "prices": {"Ungraded": 31.0},
                 "raw": 31.0, "updated": "2026-12-25T00:00:00Z", "note": ""}
        with unittest.mock.patch.object(web.card_prices, "lookup_card_by_name",
                                        return_value=candidate) as lookup, \
                unittest.mock.patch.object(web.card_prices, "wanted_image",
                                           return_value=small_png()):
            res = alice.post("/wanted/custom", data={
                "name": "Kareem Abdul-Jabbar", "min_grade": "9",
            })
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)
        self.assertIn("Is this the right card?", html)
        self.assertIn("<b>Year:</b> 1986", html)
        self.assertIn("<b>Maker:</b> Fleer", html)
        self.assertIn("<b>Card number:</b> 1", html)
        self.assertIn('name="confirm" value="1"', html)
        self.assertIn('name="confirm" value="0"', html)
        self.assertIn('src="/wanted/image/', html)
        self.assertEqual(wanted.list_for(self.alice_key), [])
        lookup.assert_called_once()

        with unittest.mock.patch.object(web, "_wanted_price_lookup", return_value=guide):
            res = alice.post("/wanted/custom", data={
                "name": "Kareem Abdul-Jabbar", "year": "1986",
                "set": "Fleer Sticker", "maker": "Fleer", "number": "1",
                "min_grade": "9", "confirm": "1",
            })
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], "/wanted?custom=saved")
        rows = wanted.list_for(self.alice_key)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["year"], "1986")
        self.assertEqual(row["maker"], "Fleer")
        self.assertEqual(row["number"], "1")
        self.assertEqual(row["name"], "Kareem Abdul-Jabbar")
        self.assertTrue(wanted.has_image(row["id"]))

    def test_verify_no_response_tells_member_to_add_more_info(self):
        bob = self.client_for(BOB)
        candidate = {
            "product_id": "90916", "product": "Kareem Abdul-Jabbar #1",
            "set": "Fleer Sticker", "image": "",
            "url": "https://www.sportscardspro.com/game/90916",
            "name": "Kareem Abdul-Jabbar", "year": "1986", "maker": "Fleer",
            "number": "1", "note": "",
        }
        with unittest.mock.patch.object(web.card_prices, "lookup_card_by_name",
                                        return_value=candidate):
            res = bob.post("/wanted/custom", data={"name": "Kareem Abdul-Jabbar"})
        self.assertEqual(res.status_code, 200)
        self.assertIn("Is this the right card?", res.get_data(as_text=True))
        res = bob.post("/wanted/custom", data={
            "name": "Kareem Abdul-Jabbar", "confirm": "0",
            "user_year": "1986-87", "user_set": "Fleer", "user_number": "1",
            "min_grade": "",
        })
        self.assertEqual(res.status_code, 400)
        html = res.get_data(as_text=True)
        self.assertIn("That is not the right card. Add more info", html)
        self.assertIn('value="1986-87"', html)
        self.assertEqual(wanted.list_for(self.bob_key), [])

    def test_verify_page_shows_top_five_answers_with_a_link_on_each_row(self):
        alice = self.client_for(ALICE)
        candidates = [
            {"product_id": str(9091 + i),
             "product": "Kareem Abdul-Jabbar #%d" % (i + 1),
             "set": "Fleer Sticker", "image": "https://images.sportscardspro.com/%d.jpg" % i,
             "url": "https://www.sportscardspro.com/game/%d" % (9091 + i),
             "name": "Kareem Abdul-Jabbar", "year": "198%d" % i,
             "maker": "Fleer", "number": str(i + 1), "note": ""}
            for i in range(5)
        ]
        lookup = {"note": "", "candidates": candidates, **candidates[0]}
        with unittest.mock.patch.object(web.card_prices, "lookup_card_by_name",
                                        return_value=lookup), \
                unittest.mock.patch.object(web.card_prices, "wanted_image",
                                           return_value=small_png()):
            res = alice.post("/wanted/custom", data={
                "name": "Kareem Abdul-Jabbar", "min_grade": "9",
            })
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)
        self.assertEqual(html.count('class="wanted-verify-row"'), 5)
        self.assertEqual(html.count("Open on Sports Card Pro"), 5)
        for candidate in candidates:
            self.assertIn('href="%s"' % candidate["url"], html)
            self.assertIn(candidate["url"], html)
        self.assertEqual(html.count('name="confirm" value="1"'), 5)
        self.assertIn('name="confirm" value="0"', html)
        self.assertIn("<b>Year:</b> 1980", html)
        self.assertIn("<b>Year:</b> 1984", html)
        self.assertEqual(wanted.list_for(self.alice_key), [])

        with unittest.mock.patch.object(web, "_wanted_price_lookup", return_value={}):
            res = alice.post("/wanted/custom", data={
                "name": "Kareem Abdul-Jabbar", "year": "1982",
                "set": "Fleer Sticker", "maker": "Fleer", "number": "3",
                "min_grade": "9", "confirm": "1",
            })
        self.assertEqual(res.status_code, 302)
        rows = wanted.list_for(self.alice_key)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["number"], "3")
        self.assertEqual(rows[0]["year"], "1982")

    def test_wanted_list_shows_raw_and_graded_price_for_each_minimum(self):
        card_a = {"name": "Price Test Card", "number": "77", "year": "1990",
                  "set": "Base Set"}
        card_b = {"name": "Nine Price Card", "number": "8", "year": "1991",
                  "set": "Base Set"}
        guide_a = {"url": "https://www.sportscardspro.com/game/77",
                   "product": "Price Test Card", "updated": "2026-12-25T00:00:00Z",
                   "note": "",
                   "prices": {"Ungraded": 31.0, "Grade 9.5": 120.0,
                              "BGS 10": 500.0}}
        guide_b = {"url": "https://www.sportscardspro.com/game/8",
                   "product": "Nine Price Card", "updated": "2026-12-25T00:00:00Z",
                   "note": "", "prices": {"Ungraded": 5.0, "Grade 9": 22.5}}
        wanted.add(self.alice_key, card_a, min_grade=9.5, price_guide=guide_a)
        wanted.add(self.bob_key, card_a, min_grade=10, price_guide=guide_a)
        wanted.add(self.alice_key, card_b, min_grade=9, price_guide=guide_b)
        page = self.client_for().get("/wanted").get_data(as_text=True)
        self.assertIn("Raw: $31.00", page)
        self.assertIn("Grade 9.5+: $120.00", page)
        self.assertIn("Grade 10+: $500.00", page)
        self.assertIn("Raw: $5.00", page)
        self.assertIn("Grade 9+: $22.50", page)
        self.assertNotIn("alice@example.com", page)
        self.assertNotIn("No Sports Card Pro prices saved", page)

        # Updating only the minimum grade keeps the saved price guide.
        wanted.add(self.alice_key, card_a, min_grade=10)
        rows = [row for row in wanted.list_for(self.alice_key)
                if row.get("name") == "Price Test Card"]
        self.assertEqual(rows[0]["min_grade"], 10.0)
        self.assertEqual(rows[0]["price_guide"]["prices"]["Ungraded"], 31.0)

    def test_no_sports_card_pro_match_still_adds_the_card_without_a_picture(self):
        alice = self.client_for(ALICE)
        guide = {"product_id": "", "product": "", "set": "", "image": "",
                 "url": "", "prices": {}, "raw": None,
                 "updated": "2026-12-25T00:00:00Z",
                 "note": "No matching card was found on Sports Card Pro."}
        with unittest.mock.patch.object(web.card_prices, "wanted_price_guide",
                                        return_value=guide), \
                unittest.mock.patch.object(web.card_prices, "wanted_image") as image_lookup:
            res = alice.post("/wanted/custom", data={
                "name": "Unknown Proof Card", "number": "ZZ-99", "min_grade": "8",
            })
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], "/wanted?custom=saved_nopic")
        image_lookup.assert_not_called()
        rows = wanted.list_for(self.alice_key)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["name"], "Unknown Proof Card")
        self.assertEqual(rows[0]["min_grade"], 8.0)
        self.assertFalse(wanted.has_image(rows[0]["id"]))
        self.assertEqual(rows[0]["image_source"], "")
        page = alice.get("/wanted?custom=saved_nopic").get_data(as_text=True)
        self.assertIn("No Sports Card Pro picture was saved.", page)
        self.assertIn("Unknown Proof Card", page)

    def test_sports_card_pro_network_failure_still_adds_the_card(self):
        alice = self.client_for(ALICE)
        with unittest.mock.patch.object(web.card_prices, "wanted_price_guide",
                                        side_effect=RuntimeError("network down")):
            res = alice.post("/wanted/custom", data={
                "name": "Offline Card", "number": "OFF-1",
            })
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], "/wanted?custom=saved_nopic")
        rows = wanted.list_for(self.alice_key)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["name"], "Offline Card")
        self.assertFalse(wanted.has_image(rows[0]["id"]))

    def test_bad_min_grade_and_missing_name_show_errors_without_saving(self):
        alice = self.client_for(ALICE)
        res = alice.post("/wanted/custom", data={
            "name": "", "year": "2024", "min_grade": "9",
        })
        self.assertEqual(res.status_code, 400)
        html = res.get_data(as_text=True)
        self.assertIn("Enter the card name.", html)
        self.assertIn('value="2024"', html)
        self.assertEqual(wanted.list_for(self.alice_key), [])

        for bad in ("9.3", "0", "11", "abc"):
            res = alice.post("/wanted/custom", data={
                "name": "Bad Grade Card", "min_grade": bad,
            })
            self.assertEqual(res.status_code, 400, bad)
            html = res.get_data(as_text=True)
            self.assertIn("The minimum grade must be a number from 1 to 10 in steps of 0.5.", html)
            self.assertIn('value="Bad Grade Card"', html)
            self.assertEqual(wanted.list_for(self.alice_key), [], bad)


if __name__ == "__main__":
    unittest.main()
