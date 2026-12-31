"""Tests for search, saved search wishes, flaw outlines, slab lookup and card sales."""

import base64
import io
import json
import os
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as web  # noqa: E402
from grader import accounts, agreements, pictures, profiles, search_prefs, sellers, slabs  # noqa: E402


def small_png() -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (6, 8), (30, 100, 170)).save(buf, "PNG")
    return buf.getvalue()


class SearchSalesTest(unittest.TestCase):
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
        self.alice_key = profiles.key(self.alice["id"])
        self.bob_key = profiles.key(self.bob["id"])
        self._card_number = 0

    def client_for(self, user=None):
        client = web.app.test_client()
        if user:
            with client.session_transaction() as sess:
                sess["user"] = user
                sess["agreed"] = agreements.JOIN_VERSION
        return client

    def add_card(self, user, name="Asset Card", *, for_sale=False, price=None, grade=9.0,
                 game="sports", set_name="Test Set", number=None, year="2000",
                 scale="bgs", slab_company="", cert_number="", flaws=None, photo_name="",
                 notes=None):
        if number is None:
            self._card_number += 1
            number = "T%d" % self._card_number
        payload = {
            "game": game, "set": set_name, "number": number, "name": name,
            "year": year, "scale": scale, "grade": grade, "side": "front",
            "subgrades": {"centering": 9.5, "corners": 9.0, "edges": 9.0, "surface": 9.0},
            "photo": photo_name, "price": price,
            "slab_company": slab_company, "cert_number": cert_number,
            "flaws": flaws or [],
            "notes": notes or [],
            "breakdown": {
                "centering": {"left_pct": 48.0, "right_pct": 52.0, "top_pct": 50.0,
                              "bottom_pct": 50.0, "deviation_x": 2.0, "deviation_y": 0.0,
                              "frame_source": "photo"},
                "corners": [{"id": "tl", "grade": 9.5}, {"id": "br", "grade": 9.0}],
                "edges": [{"id": "top", "grade": 9.0}],
                "surface": {"grade": 9.0, "count": 2, "specks": 1},
                "summary": ["Report line one"],
            },
        }
        accounts.add(user["id"], dict(payload, side="back"), side="back")
        front = accounts.add(user["id"], payload, side="front")[0]
        if for_sale:
            accounts.set_for_sale(user["id"], front["id"], True)
        return next(row for row in accounts.read(user["id"]) if row["id"] == front["id"])

    def seed_cards(self):
        self.charizard = self.add_card(
            self.alice, "Asset Charizard", for_sale=True, price=100.0, grade=8.5,
            game="pokemon", set_name="Base Set", number="4/102", year="1999", scale="psa",
            slab_company="PSA", cert_number="11112222",
            flaws=[{"box": [100, 200, 300, 40], "kind": "scratch", "label": "long scratch"}])
        lotus_photo = pictures.save(self.alice["id"], small_png(), "front")
        self.lotus = self.add_card(
            self.alice, "Asset Lotus", for_sale=True, price=250.0, grade=9.5,
            game="magic", set_name="Alpha", number="232", year="1993",
            photo_name=lotus_photo.name,
            flaws=[{"box": [500, 600, 120, 120], "kind": "corner", "label": "top-left corner",
                    "grade": 8.5, "damage_pct": 2.0}])
        self.jordan = self.add_card(
            self.alice, "Asset Jordan", for_sale=False, price=50.0, grade=9.0,
            game="sports", set_name="1986-87 Fleer", number="57", year="1986-87")
        self.pikachu = self.add_card(
            self.bob, "Asset Pikachu", for_sale=True, price=25.0, grade=7.0,
            game="pokemon", set_name="Jungle", number="60/64", year="1999")
        return self

    # ---- search, filters, order and views ----

    def test_search_is_public_filters_sorts_and_has_view_modes(self):
        self.seed_cards()
        anon = self.client_for()
        res = anon.get("/search")
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        html = res.get_data(as_text=True)
        self.assertIn("Card search", html)
        self.assertIn("Asset Charizard", html)
        self.assertIn("Asset Lotus", html)
        self.assertIn("Asset Pikachu", html)
        self.assertNotIn("Asset Jordan", html)
        self.assertIn("view-overall", html)
        self.assertNotIn("card-breakdown", html)
        self.assertNotIn("daily-subs", html)
        self.assertIn("not exact", html)

        html = anon.get("/search?view=subgrades").get_data(as_text=True)
        self.assertIn("view-subgrades", html)
        self.assertIn("daily-subs", html)
        self.assertIn("centering 9.5", html)
        self.assertNotIn("card-breakdown", html)

        html = anon.get("/search?view=full").get_data(as_text=True)
        self.assertIn("view-full", html)
        self.assertIn("card-breakdown", html)
        self.assertIn("Show More", html)
        self.assertIn("Card pictures", html)
        self.assertIn("breakdown-pic", html)
        self.assertIn("data-card-photo", html)
        self.assertIn("Flaw outlines", html)
        self.assertIn("Flaw outlines are off for graded slabs (PSA #11112222).", html)
        self.assertIn("top-left corner", html)
        self.assertIn("left:46.296%", html)
        self.assertNotIn("long scratch", html)

        self.assertEqual(anon.get("/search?q=charizard").get_data(as_text=True).count("Asset Charizard"), 1)
        html = anon.get("/search?q=charizard").get_data(as_text=True)
        self.assertIn("Asset Charizard", html)
        self.assertNotIn("Asset Lotus", html)
        self.assertNotIn("Asset Pikachu", html)

        html = anon.get("/search?game=pokemon").get_data(as_text=True)
        self.assertIn("Asset Charizard", html)
        self.assertIn("Asset Pikachu", html)
        self.assertNotIn("Asset Lotus", html)

        html = anon.get("/search?slab=PSA").get_data(as_text=True)
        self.assertIn("Asset Charizard", html)
        self.assertNotIn("Asset Lotus", html)
        self.assertNotIn("Asset Pikachu", html)

        html = anon.get("/search?slab=raw").get_data(as_text=True)
        self.assertNotIn("Asset Charizard", html)
        self.assertIn("Asset Lotus", html)
        self.assertIn("Asset Pikachu", html)

        html = anon.get("/search?min_grade=9&max_grade=10").get_data(as_text=True)
        self.assertIn("Asset Lotus", html)
        self.assertNotIn("Asset Charizard", html)
        self.assertNotIn("Asset Pikachu", html)

        html = anon.get("/search?min_price=60&max_price=200").get_data(as_text=True)
        self.assertIn("Asset Charizard", html)
        self.assertNotIn("Asset Lotus", html)
        self.assertNotIn("Asset Pikachu", html)

        html = anon.get("/search?scale=psa").get_data(as_text=True)
        self.assertIn("Asset Charizard", html)
        self.assertNotIn("Asset Lotus", html)

        html = anon.get("/search?seller=" + self.bob_key).get_data(as_text=True)
        self.assertIn("Asset Pikachu", html)
        self.assertNotIn("Asset Charizard", html)

        html = anon.get("/search?sort=price_asc").get_data(as_text=True)
        self.assertLess(html.index("Asset Pikachu"), html.index("Asset Charizard"))
        self.assertLess(html.index("Asset Charizard"), html.index("Asset Lotus"))
        html = anon.get("/search?sort=price_desc").get_data(as_text=True)
        self.assertLess(html.index("Asset Lotus"), html.index("Asset Charizard"))
        self.assertLess(html.index("Asset Charizard"), html.index("Asset Pikachu"))
        html = anon.get("/search?sort=grade_desc").get_data(as_text=True)
        self.assertLess(html.index("Asset Lotus"), html.index("Asset Charizard"))
        self.assertLess(html.index("Asset Charizard"), html.index("Asset Pikachu"))
        html = anon.get("/search?sort=name_asc").get_data(as_text=True)
        self.assertLess(html.index("Asset Charizard"), html.index("Asset Lotus"))
        self.assertLess(html.index("Asset Lotus"), html.index("Asset Pikachu"))
        html = anon.get("/search?sort=seller_asc").get_data(as_text=True)
        self.assertLess(html.index("Asset Charizard"), html.index("Asset Pikachu"))

    def test_search_checks_every_word_and_every_card_stat(self):
        self.seed_cards()
        anon = self.client_for()
        names = ("Asset Charizard", "Asset Lotus", "Asset Pikachu")

        def found(query):
            html = anon.get("/search?q=" + query).get_data(as_text=True)
            return {name for name in names if name in html}

        all_cards = set(names)
        self.assertEqual(found("PSA+8.5"), {"Asset Charizard"})  # slab and grade
        self.assertEqual(found("%2311112222"), {"Asset Charizard"})  # cert with hash
        self.assertEqual(found("100"), {"Asset Charizard"})  # price
        self.assertEqual(found("%24250"), {"Asset Lotus"})  # price in dollars
        self.assertEqual(found("BGS-style"), {"Asset Lotus", "Asset Pikachu"})  # scale
        self.assertEqual(found("raw"), {"Asset Lotus", "Asset Pikachu"})  # slab state
        self.assertEqual(found("pok%C3%A9mon"), {"Asset Charizard", "Asset Pikachu"})  # accent
        self.assertEqual(found("magic+the+gathering"), {"Asset Lotus"})  # game label
        self.assertEqual(found("centering+9.5"), all_cards)  # subgrade key and value
        self.assertEqual(found("Charizard%2C+8.5"), {"Asset Charizard"})  # punctuation
        self.assertEqual(found("top-left"), {"Asset Lotus"})  # raw card flaw label
        self.assertEqual(found("long+scratch"), set())  # slab flaws are hidden
        self.assertEqual(found("charizard+lotus"), set())  # every word is required
        self.assertEqual(found("charizard+raw"), set())  # every word is required

        self.add_card(self.bob, "Asset Crease", for_sale=True, price=40.0, grade=8.0,
                      game="magic", flaws=[{"box": [10, 20, 30, 40], "kind": "scratch",
                                            "label": "deep crease", "grade": 6.5,
                                            "damage_pct": 1.25, "severity": 3.75,
                                            "length": 12.5, "thickness": 2.25, "area": 0.5}])
        names = names + ("Asset Crease",)
        self.assertEqual(found("deep+crease"), {"Asset Crease"})
        self.assertEqual(found("deep-crease"), {"Asset Crease"})  # hyphen form
        self.assertEqual(found("scratch"), {"Asset Crease"})
        self.assertEqual(found("flaw"), {"Asset Crease", "Asset Lotus"})  # raw flaws only
        self.assertEqual(found("6.5"), {"Asset Crease"})  # flaw zone grade
        self.assertEqual(found("1.25"), {"Asset Crease"})  # flaw damage percent
        self.assertEqual(found("3.75"), {"Asset Crease"})  # flaw severity
        self.assertEqual(found("Crease+40.00"), {"Asset Crease"})

        self.add_card(self.bob, "Straw Hat Card", for_sale=True, price=15.0, grade=9.0,
                      slab_company="PSA", cert_number="55556666")
        names = names + ("Straw Hat Card",)
        self.assertEqual(found("straw"), {"Straw Hat Card"})
        self.assertEqual(found("raw"), {"Asset Lotus", "Asset Pikachu", "Asset Crease"})

        self.add_card(self.bob, "Asset Eye", for_sale=True, price=30.0, grade=8.0,
                      game="sports", flaws=[{"box": [200, 300, 22, 22], "kind": "fish_eye",
                                             "label": "Fish eye · print defect · 21 px across"}])
        names = names + ("Asset Eye",)
        self.assertEqual(found("fish+eye"), {"Asset Eye"})

    def test_search_keeps_saved_wishes_for_account_and_session(self):
        self.seed_cards()
        bob = self.client_for(self.bob)
        query = "/search?q=Asset&game=pokemon&min_grade=6&slab=raw&sort=price_desc&view=subgrades"
        res = bob.get(query)
        self.assertEqual(res.status_code, 200)
        self.assertTrue(search_prefs.path(self.bob["id"]).is_file())
        saved = json.loads(search_prefs.path(self.bob["id"]).read_text(encoding="utf-8"))
        self.assertEqual(saved["game"], "pokemon")
        self.assertEqual(saved["sort"], "price_desc")
        self.assertEqual(saved["view"], "subgrades")
        self.assertEqual(saved["slab"], "raw")

        # Open /search with no query: the saved wishes are used again.
        html = bob.get("/search").get_data(as_text=True)
        self.assertIn("Asset Pikachu", html)
        self.assertNotIn("Asset Charizard", html)
        self.assertNotIn("Asset Lotus", html)
        for marker in ('value="pokemon" selected', 'value="price_desc" selected',
                       'value="subgrades" selected', 'value="raw" selected'):
            self.assertIn(marker, html)
        self.assertIn('value="6.0"', html)

        # A fresh sign-in on another browser keeps the same saved wishes.
        html = self.client_for(self.bob).get("/search").get_data(as_text=True)
        self.assertIn("Asset Pikachu", html)
        self.assertNotIn("Asset Charizard", html)

        res = bob.get("/search?reset=1")
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], "/search")
        self.assertFalse(search_prefs.path(self.bob["id"]).exists())
        html = bob.get("/search").get_data(as_text=True)
        self.assertIn("Asset Charizard", html)
        self.assertIn("Asset Lotus", html)
        self.assertIn("Asset Pikachu", html)

        # A guest keeps the wishes in the browser session only.
        anon = self.client_for()
        anon.get("/search?q=Pikachu&sort=price_desc&view=full")
        html = anon.get("/search").get_data(as_text=True)
        self.assertIn("Asset Pikachu", html)
        self.assertNotIn("Asset Lotus", html)
        self.assertIn('value="price_desc" selected', html)
        self.assertIn('value="full" selected', html)
        self.assertFalse(search_prefs.path(self.bob["id"]).exists())

    def test_new_listing_clears_saved_search_filters_and_shows_in_search(self):
        self.seed_cards()
        alice = self.client_for(self.alice)
        # Alice saved a search word that does not match her next card.
        alice.get("/search?q=charizard&sort=price_desc&view=subgrades")
        self.assertNotIn("Asset Jordan", alice.get("/search").get_data(as_text=True))
        res = alice.post("/api/sell/%s" % self.jordan["id"], json={"for_sale": True})
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        saved = json.loads(search_prefs.path(self.alice["id"]).read_text(encoding="utf-8"))
        self.assertEqual(saved["q"], "")
        self.assertEqual(saved["sort"], "price_desc")
        self.assertEqual(saved["view"], "subgrades")
        html = alice.get("/search").get_data(as_text=True)
        self.assertIn("Asset Jordan", html)
        # Pages that use trade.js have a toast, so errors are seen on screen.
        for path in ("/search", "/trade", "/list",
                     "/trade/card/%s/%s" % (self.alice_key, self.jordan["id"])):
            self.assertIn('id="toast"', alice.get(path).get_data(as_text=True), path)

    # ---- card data, price/slab details, complete scrutiny and flaws ----

    def test_card_details_card_info_fields(self):
        card = self.add_card(self.alice, "", set_name="", number="11", year="", game="")
        alice = self.client_for(self.alice)
        res = alice.post("/api/card/details/%s" % card["id"], json={
            "name": "Michael Jordan", "year": "1986-87", "maker": "Fleer",
            "set": "1986-87 Fleer", "number": "57",
        })
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        saved = res.get_json()["card"]
        self.assertNotEqual(saved["id"], card["id"])
        self.assertEqual(saved["name"], "Michael Jordan")
        self.assertEqual(saved["year"], "1986-87")
        self.assertEqual(saved["maker"], "Fleer")
        self.assertEqual(saved["set"], "1986-87 Fleer")
        self.assertEqual(saved["number"], "57")
        # Both saved sides get the new fields and ids, and stay one card.
        rows = accounts.read(self.alice["id"])
        self.assertEqual({row["side"] for row in rows if row.get("set") == "1986-87 Fleer"},
                         {"front", "back"})
        listing = alice.get("/api/list").get_json()["cards"]
        merged = next(row for row in listing if row.get("number") == "57")
        self.assertEqual(sorted(merged["sides"]), ["back", "front"])
        html = alice.get("/list").get_data(as_text=True)
        for field in ("name", "year", "maker", "set", "number"):
            self.assertIn('name="%s"' % field, html)
        # The old id no longer finds the card; clearing both name and number fails.
        self.assertEqual(alice.post("/api/card/details/%s" % card["id"],
                                    json={"name": "Guess"}).status_code, 404)
        res = alice.post("/api/card/details/%s" % saved["id"],
                         json={"name": "", "number": ""})
        self.assertEqual(res.status_code, 400)
        # Another card cannot take the same identity.
        other = self.add_card(self.alice, "Other Card", set_name="Other Set",
                              number="99", game="", year="2001")
        res = alice.post("/api/card/details/%s" % other["id"],
                         json={"set": "1986-87 Fleer", "number": "57", "year": ""})
        self.assertEqual(res.status_code, 400)

    def test_card_details_api_paypal_email_and_resave_keep_fields(self):
        card = self.add_card(self.alice, "Detail Card")
        alice = self.client_for(self.alice)
        res = alice.post("/api/card/details/%s" % card["id"],
                         json={"price": "49.99", "slab_company": "cgc", "cert_number": " cgc-12345 "})
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        body = res.get_json()
        self.assertEqual(body["card"]["price"], 49.99)
        self.assertEqual(body["card"]["slab_company"], "CGC")
        self.assertEqual(body["card"]["cert_number"], "CGC12345")

        for bad in ({"price": "-1"}, {"price": "abc"},
                    {"slab_company": "XYZ", "cert_number": "123456"},
                    {"slab_company": "PSA", "cert_number": ""}):
            res = alice.post("/api/card/details/%s" % card["id"], json=bad)
            self.assertEqual(res.status_code, 400, bad)
        res = alice.post("/api/card/details/missing", json={"price": "5"})
        self.assertEqual(res.status_code, 404)
        self.assertEqual(self.client_for().post("/api/card/details/%s" % card["id"],
                                                json={"price": "5"}).status_code, 401)

        res = alice.post("/api/card/details/%s" % card["id"],
                         json={"price": "75.5", "slab_company": "BGS", "cert_number": "bgs-77"})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json()["card"]["cert_number"], "BGS77")
        res = alice.post("/api/card/details/%s" % card["id"],
                         json={"price": "75.5", "slab_company": "", "cert_number": ""})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json()["card"]["slab_company"], "")
        self.assertEqual(res.get_json()["card"]["cert_number"], "")

        res = alice.post("/api/profile/paypal", json={"paypal_email": "Payouts@Example.com "})
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        self.assertEqual(res.get_json()["paypal_email"], "payouts@example.com")
        self.assertEqual(profiles.read(self.alice["id"])["paypal_email"], "payouts@example.com")
        self.assertEqual(alice.post("/api/profile/paypal", json={"paypal_email": "bad"}).status_code, 400)
        self.assertEqual(self.client_for().post("/api/profile/paypal",
                                                json={"paypal_email": "x@y.com"}).status_code, 401)

        # Saving the same card side again keeps price, slab and flaws from before.
        card = accounts.set_details(self.alice["id"], card["id"], price="75.5",
                                    slab_company="PSA", cert_number="12345678")[0]
        self.assertEqual(card["slab_company"], "PSA")
        flaws = [{"box": [10, 20, 30, 40], "kind": "scratch", "label": "tiny scratch"}]
        base = {
            "game": card["game"], "set": card["set"], "number": card["number"],
            "name": card["name"], "year": card["year"], "scale": "bgs", "side": "front",
            "grade": 9.0, "photo": "", "breakdown": {}, "flaws": [],
        }
        cards = accounts.add(self.alice["id"], base, side="front")
        saved = next(row for row in cards if row["id"] == card["id"])
        self.assertEqual(saved["price"], 75.5)
        self.assertEqual(saved["slab_company"], "PSA")
        self.assertEqual(saved["cert_number"], "12345678")
        accounts.set_details(self.alice["id"], card["id"], price="75.5", slab_company="", cert_number="")
        base = dict(base, flaws=flaws)
        cards = accounts.add(self.alice["id"], base, side="front")
        saved = next(row for row in cards if row["id"] == card["id"])
        self.assertEqual(saved["flaws"][0]["label"], "tiny scratch")

    def test_card_detail_shows_grader_notes(self):
        noted = self.add_card(
            self.alice, "Noted Scrutiny", for_sale=True, price=80.0, grade=8.0,
            notes=["centering is not measured on this photo: adjust the outline",
                   "the card looks bowed: lay the card flat and shoot again"])
        plain = self.add_card(self.alice, "Plain Scrutiny", for_sale=True, price=90.0, grade=9.0)
        anon = self.client_for()
        res = anon.get("/trade/card/%s/%s" % (self.alice_key, noted["id"]))
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        html = res.get_data(as_text=True)
        self.assertIn("Grader notes", html)
        self.assertIn("centering is not measured on this photo: adjust the outline", html)
        self.assertIn("the card looks bowed: lay the card flat and shoot again", html)
        html = anon.get("/trade/card/%s/%s" % (self.alice_key, plain["id"])).get_data(as_text=True)
        self.assertNotIn("Grader notes", html)

    def test_card_detail_shows_flaws_for_raw_and_hides_them_for_slabs(self):
        raw_photo = pictures.save(self.alice["id"], small_png(), "front")
        raw = self.add_card(
            self.alice, "Raw Scrutiny", for_sale=True, price=75.0, grade=8.5,
            photo_name=raw_photo.name,
            flaws=[{"box": [100, 200, 300, 40], "kind": "scratch", "label": "long scratch"},
                   {"box": [0, 0, 100, 100], "kind": "corner", "label": "top-left corner",
                    "grade": 8.5, "damage_pct": 2.0}])
        slab = self.add_card(
            self.alice, "Slab Scrutiny", for_sale=True, price=200.0, grade=9.0,
            slab_company="PSA", cert_number="12345678",
            flaws=[{"box": [100, 200, 300, 40], "kind": "scratch", "label": "hidden scratch"}])
        unsold = self.add_card(self.alice, "Private Scrutiny", grade=9.0)
        profiles.set_paypal_email(self.alice, "seller-paypal@example.com")

        anon = self.client_for()
        res = anon.get("/trade/card/%s/%s" % (self.alice_key, raw["id"]))
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        html = res.get_data(as_text=True)
        for text in ("Raw Scrutiny", "Full details", "flaw-overlay", "flaw-box",
                     "left:9.259%", "top:13.228%", "long scratch", "top-left corner",
                     "Flaw outlines", "not exact", "Sign in to buy with PayPal"):
            self.assertIn(text, html)
        self.assertNotIn("seller-paypal@example.com", html)
        self.assertEqual(anon.get("/trade/card/%s/%s" % (self.alice_key, unsold["id"])).status_code, 404)

        alice = self.client_for(self.alice)
        html = alice.get("/trade/card/%s/%s" % (self.alice_key, unsold["id"])).get_data(as_text=True)
        self.assertIn("Private Scrutiny", html)
        self.assertIn("Price and slab details", html)

        res = anon.get("/trade/card/%s/%s" % (self.alice_key, slab["id"]))
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)
        self.assertIn("PSA #12345678", html)
        self.assertIn("Flaw outlines are off for graded cards", html)
        self.assertIn("slab-lookup-form", html)
        self.assertIn('data-cert="12345678"', html)
        self.assertNotIn("flaw-overlay", html)
        self.assertNotIn("hidden scratch", html)
        self.assertNotIn("seller-paypal@example.com", html)

        # A signed-in member sees the seller's contact and direct PayPal details
        # with no pass. The Trade page also shows the seller's PayPal email.
        bob = self.client_for(self.bob)
        self.assertFalse(sellers.is_paid(self.bob))
        html = bob.get("/trade/card/%s/%s" % (self.alice_key, raw["id"])).get_data(as_text=True)
        self.assertIn("alice@example.com", html)
        self.assertIn("seller-paypal@example.com", html)
        self.assertIn("Pay the seller directly", html)
        self.assertIn("PayPal Goods and Services", html)
        self.assertIn("qr-svg", html)
        self.assertIn("PayPal payment QR code for this card", html)
        self.assertIn("business=seller-paypal%40example.com", html)
        self.assertIn("amount=75.00", html)
        self.assertIn("currency_code=USD", html)
        self.assertNotIn("Contact details are hidden", html)
        self.assertNotIn("month pass is needed", html)
        trade_html = bob.get("/trade").get_data(as_text=True)
        self.assertIn("seller-paypal@example.com", trade_html)
        self.assertIn("<b>PayPal:</b>", trade_html)
        # When card payments are active, the direct PayPal details are hidden and
        # the card page uses the Buy with PayPal button.
        with unittest.mock.patch.object(web.paypal, "marketplace_ready", return_value=True):
            html = bob.get("/trade/card/%s/%s" % (self.alice_key, raw["id"])).get_data(as_text=True)
            trade_html = bob.get("/trade").get_data(as_text=True)
        self.assertIn("/pay/card/%s/%s" % (self.alice_key, raw["id"]), html)
        self.assertNotIn("seller-paypal@example.com", html)
        self.assertNotIn("qr-svg", html)
        self.assertNotIn("Pay the seller directly", html)
        self.assertNotIn("seller-paypal@example.com", trade_html)

        # Trade page also links each card to its full details page.
        html = anon.get("/trade").get_data(as_text=True)
        self.assertIn("/trade/card/%s/%s" % (self.alice_key, raw["id"]), html)
        self.assertIn("Full details", html)

    # ---- slab lookup ----

    def test_slab_lookup_is_psa_only_and_needs_its_key(self):
        anon = self.client_for()
        res = anon.get("/slab-lookup")
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)
        for text in ("Slab cert lookup", "Look up PSA slab", "PSA lookup is not ready yet",
                     "Results come from PSA", "not exact"):
            self.assertIn(text, html)
        for text in ("PSA Public API", "PSA_API_TOKEN", "How the lookup works",
                     "GetByCertNumber", "token stays", "on the server",
                     "CGC_API_TOKEN", "CGC Dealer", "Beckett", "BGS cert API",
                     'value="CGC"', 'value="BGS"', "Dealer API"):
            self.assertNotIn(text, html)
        # An old grader query argument is ignored: the page is PSA only.
        html = anon.get("/slab-lookup?grader=CGC&cert=12345678").get_data(as_text=True)
        self.assertIn('value="12345678"', html)
        self.assertNotIn('value="CGC"', html)

        self.assertFalse(slabs.configured("CGC"))
        self.assertFalse(slabs.configured("BGS"))
        with unittest.mock.patch.dict(os.environ, {"PSA_API_TOKEN": ""}):
            self.assertFalse(slabs.configured("PSA"))
            res = anon.get("/api/slab-lookup?grader=PSA&cert=12345678")
            self.assertEqual(res.status_code, 503)
            self.assertIn("PSA lookup is not set up", res.get_json()["error"])
            for grader, cert in (("CGC", "CGC12345"), ("BGS", "987654321")):
                res = anon.get("/api/slab-lookup?grader=%s&cert=%s" % (grader, cert))
                self.assertEqual(res.status_code, 400, grader)
                self.assertIn("PSA", res.get_json()["error"])

        self.assertEqual(anon.get("/api/slab-lookup?grader=XYZ&cert=12345678").status_code, 400)
        self.assertEqual(anon.get("/api/slab-lookup?grader=PSA&cert=12").status_code, 400)
        with unittest.mock.patch.dict(os.environ, {"PSA_API_TOKEN": "psa-secret-token"}):
            self.assertTrue(slabs.configured("PSA"))
            res = anon.get("/api/slab-lookup?grader=PSA&cert=ABC12345")
            self.assertEqual(res.status_code, 400)
            self.assertIn("digits", res.get_json()["error"])
            with unittest.mock.patch.object(web.slabs, "_get_json", return_value={
                "IsValidRequest": True,
                "PSACert": {
                    "CertNumber": "12345678", "Subject": "Test Charizard",
                    "YearIssued": "1999", "Brand": "Pokemon", "Variety": "Base Set",
                    "CardNumber": "4/102", "CardGrade": "9", "AutographGrade": "",
                    "Category": "Trading Cards", "LabelType": "GEM MT",
                    "TotalPopulation": 500, "PopulationHigher": 100,
                    "ImageURL": "https://example.com/psa.jpg",
                },
            }) as get_json:
                res = anon.get("/api/slab-lookup?grader=PSA&cert=12345678")
                self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
                body = res.get_json()
                self.assertTrue(body["ok"])
                self.assertEqual(body["grader"], "PSA")
                self.assertEqual(body["name"], "Test Charizard")
                self.assertEqual(body["grade"], "9")
                self.assertEqual(body["set"], "Pokemon Base Set")
                self.assertEqual(body["population"], 500)
                self.assertEqual(body["image_url"], "https://example.com/psa.jpg")
                self.assertEqual(body["source"], "PSA")
                url, token = get_json.call_args[0]
                self.assertEqual(url, "https://api.psacard.com/publicapi/cert/GetByCertNumber/12345678")
                self.assertEqual(token, "psa-secret-token")
            with unittest.mock.patch.object(web.slabs, "_get_json",
                                            return_value={"IsValidRequest": False, "PSACert": {}}):
                res = anon.get("/api/slab-lookup?grader=PSA&cert=99999999")
                self.assertEqual(res.status_code, 404)
                self.assertIn("No PSA slab", res.get_json()["error"])

        # Cards saved with another slab label keep the label, but show no lookup form.
        bgs = self.add_card(self.alice, "Other Slab Card", for_sale=True, price=40.0,
                            slab_company="BGS", cert_number="123456789")
        html = anon.get("/trade/card/%s/%s" % (self.alice_key, bgs["id"])).get_data(as_text=True)
        self.assertIn("Slab lookup is only for PSA slabs", html)
        self.assertNotIn('data-grader="BGS"', html)
        self.assertNotIn("Look up BGS", html)
        self.assertIn("BGS #123456789", html)

        # The guide, dashboard and terms do not list CGC or BGS lookup options.
        guide = anon.get("/guide").get_data(as_text=True)
        self.assertNotIn("PSA, CGC or BGS slab", guide)
        self.assertNotIn("Beckett's official", guide)
        dash = self.client_for(self.alice).get("/dashboard").get_data(as_text=True)
        self.assertNotIn("CGC certs", dash)
        self.assertNotIn("Beckett", dash)
        terms = anon.get("/terms").get_data(as_text=True)
        self.assertNotIn("BGS lookup", terms)
        self.assertNotIn("CGC Dealer", terms)
        self.assertIn("look up PSA slab cert numbers", " ".join(terms.split()))

    # ---- PayPal direct seller payments and delayed disbursement ----

    def test_paypal_order_body_headers_and_capture_details(self):
        env = {"CARDER_PAYPAL_CLIENT_ID": "test-client-id",
               "CARDER_PAYPAL_CLIENT_SECRET": "test-secret",
               "PAYPAL_CLIENT_ID": "test-client-id", "PAYPAL_CLIENT_SECRET": "test-secret",
               "PAYPAL_PARTNER_BN_CODE": "TESTBN123", "PAYPAL_ESCROW": "1",
               "PAYPAL_API_BASE": "https://api-m.paypal.test"}
        with unittest.mock.patch.dict(os.environ, env):
            self.assertTrue(web.paypal.marketplace_ready())
            self.assertTrue(web.paypal.escrow_enabled())
            with unittest.mock.patch.object(web.paypal, "token", return_value="access-token"), \
                    unittest.mock.patch.object(web.paypal, "_request", return_value={
                        "id": "ORDERXYZ123",
                        "links": [{"rel": "approve", "href": "https://paypal.test/approve"}],
                    }) as request:
                order = web.paypal.create_order(
                    "125.50", "Card sale", "card-ref", "https://site.test/return",
                    "https://site.test/cancel", payee_email="seller@example.com", escrow=True)
                self.assertEqual(order["id"], "ORDERXYZ123")
                args, kwargs = request.call_args
                self.assertEqual(args[0], "POST")
                self.assertEqual(args[1], "https://api-m.paypal.test/v2/checkout/orders")
                unit = kwargs["body"]["purchase_units"][0]
                self.assertEqual(unit["amount"], {"currency_code": "USD", "value": "125.50"})
                self.assertEqual(unit["payee"], {"email_address": "seller@example.com"})
                self.assertEqual(unit["payment_instruction"], {"disbursement_mode": "DELAYED"})
                headers = kwargs["headers"]
                self.assertEqual(headers["PayPal-Partner-Attribution-Id"], "TESTBN123")
                self.assertNotIn("PayPal-Auth-Assertion", headers)

                request.return_value = {
                    "id": "ORDERXYZ124",
                    "links": [{"rel": "approve", "href": "https://paypal.test/approve2"}],
                }
                web.paypal.create_order("5.00", "Instant", "ref", "r", "c",
                                        payee_email="seller@example.com", escrow=False)
                args, kwargs = request.call_args
                unit = kwargs["body"]["purchase_units"][0]
                self.assertEqual(unit["payment_instruction"], {"disbursement_mode": "INSTANT"})
                self.assertEqual(kwargs["headers"]["PayPal-Partner-Attribution-Id"], "TESTBN123")
                self.assertNotIn("PayPal-Auth-Assertion", kwargs["headers"])

                request.return_value = {
                    "id": "ORDERXYZ125",
                    "links": [{"rel": "approve", "href": "https://paypal.test/approve3"}],
                }
                web.paypal.create_order("10.00", "Fee", "ref", "r", "c")
                args, kwargs = request.call_args
                unit = kwargs["body"]["purchase_units"][0]
                self.assertNotIn("payee", unit)
                self.assertNotIn("payment_instruction", unit)
                self.assertIsNone(kwargs["headers"])
                self.assertNotIn("items", unit)
                self.assertNotIn("shipping_preference", kwargs["body"]["application_context"])

                request.return_value = {
                    "id": "ORDERXYZ126",
                    "links": [{"rel": "approve", "href": "https://paypal.test/approve4"}],
                }
                web.paypal.create_order(
                    "10.00", "Card sale", "ref", "r", "c",
                    shipping_preference="GET_FROM_FILE", item_category="PHYSICAL_GOODS")
                args, kwargs = request.call_args
                unit = kwargs["body"]["purchase_units"][0]
                self.assertEqual(unit["items"], [{
                    "name": "Card sale",
                    "unit_amount": {"currency_code": "USD", "value": "10.00"},
                    "quantity": "1",
                    "category": "PHYSICAL_GOODS",
                }])
                self.assertEqual(unit["amount"]["breakdown"]["item_total"],
                                 {"currency_code": "USD", "value": "10.00"})
                self.assertEqual(kwargs["body"]["application_context"]["shipping_preference"],
                                 "GET_FROM_FILE")

                request.return_value = {
                    "status": "COMPLETED",
                    "purchase_units": [{"payments": {"captures": [{
                        "id": "CAP123", "status": "COMPLETED",
                        "disbursement_mode": "DELAYED",
                        "seller_protection": {"status": "ELIGIBLE",
                                              "dispute_categories": ["ITEM_NOT_RECEIVED"]},
                    }]}}],
                }
                captured = web.paypal.capture_order("ORDERXYZ123", payee_email="seller@example.com",
                                                    escrow=True)
                args, kwargs = request.call_args
                self.assertTrue(args[1].endswith("/v2/checkout/orders/ORDERXYZ123/capture"))
                self.assertEqual(kwargs["headers"]["PayPal-Partner-Attribution-Id"], "TESTBN123")
                self.assertNotIn("PayPal-Auth-Assertion", kwargs["headers"])
                details = web.paypal.capture_details(captured)
                self.assertEqual(details["capture_id"], "CAP123")
                self.assertEqual(details["disbursement_mode"], "DELAYED")
                self.assertEqual(details["seller_protection"]["status"], "ELIGIBLE")
                self.assertEqual(details["seller_protection"]["dispute_categories"],
                                 ["ITEM_NOT_RECEIVED"])
        with unittest.mock.patch.dict(os.environ, {"CARDER_PAYPAL_CLIENT_ID": "id",
                                                   "CARDER_PAYPAL_CLIENT_SECRET": "secret",
                                                   "PAYPAL_PARTNER_BN_CODE": "",
                                                   "PAYPAL_ESCROW": "0"}):
            self.assertTrue(web.paypal.marketplace_ready())
            self.assertFalse(web.paypal.escrow_enabled())
        with unittest.mock.patch.dict(os.environ, {
                "CARDER_PAYPAL_CLIENT_ID": "", "CARDER_PAYPAL_CLIENT_SECRET": "",
                "PAYPAL_CLIENT_ID": "", "PAYPAL_CLIENT_SECRET": "",
                "PAYPAL_PARTNER_BN_CODE": ""}):
            self.assertFalse(web.paypal.marketplace_ready())

    def test_card_sale_pays_seller_paypal_and_marks_card_sold(self):
        profiles.set_paypal_email(self.alice, "alice-pay@example.com")
        card = self.add_card(self.alice, "Sale Card", for_sale=True, price=125.50, grade=9.0)
        bob = self.client_for(self.bob)
        alice = self.client_for(self.alice)
        anon = self.client_for()
        # Buying a card on thecg.net is free for a signed-in member: no pass.
        with unittest.mock.patch.object(web.paypal, "marketplace_ready", return_value=True):
            html = bob.get("/trade/card/%s/%s" % (self.alice_key, card["id"])).get_data(as_text=True)
        self.assertIn("Pay $125.50 with PayPal", html)
        self.assertIn("/pay/card/%s/%s" % (self.alice_key, card["id"]), html)
        self.assertNotIn("month pass is needed to buy cards", html)
        self.assertFalse(sellers.is_paid(self.bob))
        captured = {
            "status": "COMPLETED",
            "purchase_units": [{"payments": {"captures": [{
                "id": "CAPTURE123", "status": "COMPLETED", "disbursement_mode": "DELAYED",
                "seller_protection": {"status": "ELIGIBLE",
                                      "dispute_categories": ["ITEM_NOT_RECEIVED",
                                                             "UNAUTHORIZED_TRANSACTION"]},
            }]}}],
        }
        with unittest.mock.patch.object(web.paypal, "marketplace_ready", return_value=True), \
                unittest.mock.patch.object(web.paypal, "escrow_enabled", return_value=True), \
                unittest.mock.patch.object(web.paypal, "create_order",
                                           side_effect=[
                                               {"id": "SALEORDER123",
                                                "approve_url": "https://paypal.test/sale"},
                                               {"id": "SALEORDER124",
                                                "approve_url": "https://paypal.test/sale2"},
                                           ]) as create, \
                unittest.mock.patch.object(web.paypal, "capture_order",
                                           return_value=captured) as capture:
            res = bob.get("/pay/card/%s/%s" % (self.alice_key, card["id"]))
            self.assertEqual(res.status_code, 302)
            self.assertEqual(res.headers["Location"], "https://paypal.test/sale")
            self.assertEqual(create.call_args[0][0], "125.50")
            self.assertEqual(create.call_args[0][1], "Sale Card #T1 · 2000 Test Set")
            self.assertEqual(create.call_args[1],
                             {"payee_email": "alice-pay@example.com", "escrow": True,
                              "shipping_preference": "GET_FROM_FILE",
                              "item_category": "PHYSICAL_GOODS"})
            order = sellers.read_order("SALEORDER123")
            self.assertEqual(order["purpose"], "sale")
            self.assertEqual(order["user_key"], self.bob_key)
            self.assertEqual(order["seller_key"], self.alice_key)
            self.assertEqual(order["card_id"], card["id"])
            self.assertEqual(order["amount"], "125.50")
            self.assertEqual(order["payee_email"], "alice-pay@example.com")
            self.assertTrue(order["escrow"])

            res = bob.get("/paypal/return?token=SALEORDER123")
            self.assertEqual(res.status_code, 302)
            self.assertEqual(res.headers["Location"],
                             "/trade/card/%s/%s?pay=success" % (self.alice_key, card["id"]))
            capture.assert_called_once_with("SALEORDER123", payee_email="alice-pay@example.com",
                                            escrow=True)
            sold = accounts.get_by_key(self.alice_key, card["id"])
            self.assertFalse(sold["for_sale"])
            self.assertIsNotNone(sold["sold"])
            self.assertEqual(sold["sold"]["buyer_key"], self.bob_key)
            self.assertEqual(sold["sold"]["amount"], "125.50")
            self.assertTrue(sold["sold"]["escrow"])
            sale = sellers.read_sale("SALEORDER123")
            self.assertEqual(sale["seller_key"], self.alice_key)
            self.assertEqual(sale["card_id"], card["id"])
            self.assertEqual(sale["capture_id"], "CAPTURE123")
            self.assertEqual(sale["disbursement_mode"], "DELAYED")
            self.assertEqual(sale["seller_protection"]["status"], "ELIGIBLE")
            self.assertIsNone(sellers.read_order("SALEORDER123"))

            # The sold card leaves public search, and the buyer sees the success note.
            html = bob.get("/trade/card/%s/%s?pay=success" % (self.alice_key, card["id"])).get_data(as_text=True)
            self.assertIn("Payment received. The card is marked as sold.", html)
            self.assertIn("Sold", html)
            self.assertNotIn("Sale Card", anon.get("/search").get_data(as_text=True))
            self.assertEqual(anon.get("/trade/card/%s/%s" % (self.alice_key, card["id"])).status_code, 404)
            self.assertEqual(anon.get("/pay/card/%s/%s" % (self.alice_key, card["id"])).status_code, 302)
            self.assertEqual(anon.get("/pay/card/%s/%s" % (self.alice_key, card["id"])).headers["Location"], "/login")

            # Guards before a sale payment starts.
            res = alice.get("/pay/card/%s/%s" % (self.alice_key, card["id"]))
            self.assertEqual(res.status_code, 404)  # no longer for sale
            card2 = self.add_card(self.alice, "Sale Card 2", for_sale=True, price=20.0)
            res = alice.get("/pay/card/%s/%s" % (self.alice_key, card2["id"]))
            self.assertIn("pay=own", res.headers["Location"])
            card3 = self.add_card(self.alice, "No Price", for_sale=True, price=None)
            res = bob.get("/pay/card/%s/%s" % (self.alice_key, card3["id"]))
            self.assertIn("pay=noprice", res.headers["Location"])
            res = bob.get("/pay/card/%s/%s" % (self.alice_key, card2["id"]))
            self.assertEqual(res.status_code, 302)
            self.assertEqual(res.headers["Location"], "https://paypal.test/sale2")
            cancel_id = "SALEORDER124"
            self.assertIsNotNone(sellers.read_order(cancel_id))
            res = anon.get("/paypal/cancel?token=" + cancel_id)
            self.assertEqual(res.status_code, 302)
            self.assertEqual(res.headers["Location"],
                             "/trade/card/%s/%s?pay=cancel" % (self.alice_key, card2["id"]))
            self.assertIsNone(sellers.read_order(cancel_id))
            self.assertTrue(accounts.get_by_key(self.alice_key, card2["id"])["for_sale"])

        # A seller without a PayPal email cannot be paid yet.
        card4 = self.add_card(self.bob, "Bob Sale", for_sale=True, price=10.0)
        with unittest.mock.patch.object(web.paypal, "marketplace_ready", return_value=True), \
                unittest.mock.patch.object(web.paypal, "escrow_enabled", return_value=True):
            res = alice.get("/pay/card/%s/%s" % (self.bob_key, card4["id"]))
        self.assertEqual(res.status_code, 302)
        self.assertIn("pay=noseller", res.headers["Location"])

        # A completed capture is required before the card is marked sold.
        card5 = self.add_card(self.alice, "Pending Sale", for_sale=True, price=30.0)
        with unittest.mock.patch.object(web.paypal, "marketplace_ready", return_value=True), \
                unittest.mock.patch.object(web.paypal, "escrow_enabled", return_value=False), \
                unittest.mock.patch.object(web.paypal, "create_order",
                                           return_value={"id": "SALEORDERPEND",
                                                         "approve_url": "https://paypal.test/pending"}), \
                unittest.mock.patch.object(web.paypal, "capture_order",
                                           return_value={"status": "PENDING"}):
            res = bob.get("/pay/card/%s/%s" % (self.alice_key, card5["id"]))
            self.assertEqual(res.status_code, 302)
            res = bob.get("/paypal/return?token=SALEORDERPEND")
            self.assertIn("pay=error", res.headers["Location"])
            self.assertTrue(accounts.get_by_key(self.alice_key, card5["id"])["for_sale"])
            self.assertIsNone(sellers.read_sale("SALEORDERPEND"))

    def test_site_owner_card_checkout_and_pay_later(self):
        owner = {"id": "owner-id", "email": "baboonxiv@gmail.com", "name": "Owner"}
        profiles.save_profile(owner)
        profiles.set_paypal_email(owner, "owner-pay@example.com")
        owner_key = profiles.key(owner["id"])
        card = self.add_card(owner, "Site Card", for_sale=True, price=300.0)
        bob = self.client_for(self.bob)
        anon = self.client_for()
        owner_client = self.client_for(owner)
        env = {
            "PAYPAL_ENV": "live", "PAYPAL_API_BASE": "",
            "PAYPAL_CLIENT_ID": "test-client-id", "CARDER_PAYPAL_CLIENT_ID": "",
            "PAYPAL_CLIENT_SECRET": "test-client-secret", "CARDER_PAYPAL_CLIENT_SECRET": "",
            "PAYPAL_PARTNER_BN_CODE": "",
        }
        # Site owner cards pay through the site PayPal account, without a BN code.
        with unittest.mock.patch.dict(os.environ, env), \
                unittest.mock.patch.object(web.paypal, "marketplace_ready", return_value=False):
            html = bob.get("/trade/card/%s/%s" % (owner_key, card["id"])).get_data(as_text=True)
            self.assertIn('id="paylater-card-button"', html)
            self.assertIn('id="paypal-card-message"', html)
            self.assertIn("/sdk/js?", html)
            self.assertIn("client-id=test-client-id", html)
            self.assertIn("enable-funding=paylater", html)
            self.assertIn("paypal-bnpl.js", html)
            self.assertIn('id="card-detail-card-details"', html)
            self.assertIn("mountCardFields", html)
            self.assertIn("components=buttons%2Cmessages%2Cfunding-eligibility%2Ccard-fields", html)
            self.assertIn("Pay $300.00 with PayPal", html)
            self.assertNotIn("Pay the seller directly", html)
            self.assertNotIn("test-client-secret", html)
            html = anon.get("/trade/card/%s/%s" % (owner_key, card["id"])).get_data(as_text=True)
            self.assertIn("Sign in to buy with PayPal", html)
            self.assertNotIn('id="paylater-card-button"', html)
            self.assertNotIn("/sdk/js", html)
            # Signed-out and own-card calls are refused; card orders use the site PayPal.
            res = anon.post("/api/paypal/order", json={
                "purpose": "card", "owner_key": owner_key, "card_id": card["id"]})
            self.assertEqual(res.status_code, 401)
            res = owner_client.post("/api/paypal/order", json={
                "purpose": "card", "owner_key": owner_key, "card_id": card["id"]})
            self.assertEqual(res.status_code, 409)
            self.assertEqual(res.get_json()["error"], "this is your own card")
            res = bob.post("/api/paypal/order", json={
                "purpose": "card", "owner_key": owner_key, "card_id": "missing"})
            self.assertEqual(res.status_code, 404)
            with unittest.mock.patch.object(
                    web.paypal, "create_order",
                    return_value={"id": "OWNERORDER1", "approve_url": "https://paypal.test/o1"}) as create:
                res = bob.post("/api/paypal/order", json={
                    "purpose": "card", "owner_key": owner_key, "card_id": card["id"]})
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.get_json()["id"], "OWNERORDER1")
            self.assertEqual(create.call_args[0][0], "300.00")
            self.assertEqual(create.call_args.kwargs,
                             {"shipping_preference": "GET_FROM_FILE",
                              "item_category": "PHYSICAL_GOODS"})
            order = sellers.read_order("OWNERORDER1")
            self.assertEqual(order["purpose"], "sale")
            self.assertEqual(order["seller_key"], owner_key)
            self.assertEqual(order["card_id"], card["id"])
            self.assertFalse(order["escrow"])
            self.assertEqual(order["payee_email"], "")
            captured = {"status": "COMPLETED", "purchase_units": [{"payments": {"captures": [{
                "id": "CAPOWNER1", "status": "COMPLETED"}]}}]}
            with unittest.mock.patch.object(
                    web.paypal, "create_order",
                    return_value={"id": "OWNERORDER2", "approve_url": "https://paypal.test/o2"}), \
                    unittest.mock.patch.object(web.paypal, "capture_order",
                                               return_value=captured) as capture:
                res = bob.get("/pay/card/%s/%s" % (owner_key, card["id"]))
                self.assertEqual(res.status_code, 302)
                self.assertEqual(res.headers["Location"], "https://paypal.test/o2")
                res = bob.get("/paypal/return?token=OWNERORDER2")
                self.assertEqual(res.status_code, 302)
                self.assertEqual(res.headers["Location"],
                                 "/trade/card/%s/%s?pay=success" % (owner_key, card["id"]))
                capture.assert_called_once_with("OWNERORDER2", payee_email="", escrow=False)
            sold = accounts.get_by_key(owner_key, card["id"])
            self.assertFalse(sold["for_sale"])
            self.assertIsNotNone(sold["sold"])
            sale = sellers.read_sale("OWNERORDER2")
            self.assertEqual(sale["seller_key"], owner_key)
            self.assertEqual(sale["capture_id"], "CAPOWNER1")
        # Other sellers' cards still need marketplace payments.
        profiles.set_paypal_email(self.alice, "alice-pay@example.com")
        alice_card = self.add_card(self.alice, "Alice Card", for_sale=True, price=75.0)
        with unittest.mock.patch.dict(os.environ, env), \
                unittest.mock.patch.object(web.paypal, "marketplace_ready", return_value=False):
            html = bob.get("/trade/card/%s/%s" % (
                self.alice_key, alice_card["id"])).get_data(as_text=True)
            self.assertNotIn('id="paylater-card-button"', html)
            self.assertNotIn("/sdk/js", html)
            self.assertIn("Pay the seller directly", html)

    def test_make_offer_accept_and_pay(self):
        owner = {"id": "owner-id", "email": "baboonxiv@gmail.com", "name": "Owner"}
        profiles.save_profile(owner)
        owner_key = profiles.key(owner["id"])
        card = self.add_card(owner, "Graded Site Card", for_sale=True, price=300.0)
        bob = self.client_for(self.bob)
        anon = self.client_for()
        owner_client = self.client_for(owner)
        url = "/trade/card/%s/%s" % (owner_key, card["id"])
        env = {
            "PAYPAL_ENV": "live", "PAYPAL_API_BASE": "",
            "PAYPAL_CLIENT_ID": "test-client-id", "CARDER_PAYPAL_CLIENT_ID": "",
            "PAYPAL_CLIENT_SECRET": "test-client-secret", "CARDER_PAYPAL_CLIENT_SECRET": "",
            "PAYPAL_PARTNER_BN_CODE": "",
        }
        # A signed-in member sees the Make Offer form on a graded card for sale.
        html = bob.get(url).get_data(as_text=True)
        self.assertIn("make-offer-form", html)
        self.assertIn("Make offer", html)
        self.assertIn("offer.js", html)
        anon_html = anon.get(url).get_data(as_text=True)
        self.assertIn("Sign in to make an offer", anon_html)
        self.assertNotIn("make-offer-form", anon_html)
        # Signed out and bad amounts are refused.
        self.assertEqual(anon.post("/api/card/offer", json={
            "owner_key": owner_key, "card_id": card["id"], "amount": "200"}).status_code, 401)
        for amount in ("0", "-5", "301", "abc"):
            res = bob.post("/api/card/offer", json={
                "owner_key": owner_key, "card_id": card["id"], "amount": amount})
            self.assertEqual(res.status_code, 400, amount)
        res = owner_client.post("/api/card/offer", json={
            "owner_key": owner_key, "card_id": card["id"], "amount": "200"})
        self.assertEqual(res.status_code, 409)
        res = bob.post("/api/card/offer", json={
            "owner_key": owner_key, "card_id": card["id"], "amount": "250"})
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        offer = res.get_json()["offer"]
        self.assertEqual(offer["status"], "open")
        self.assertEqual(offer["amount"], "250.00")
        offer_id = offer["id"]
        # The same buyer cannot stack a second open offer on the card.
        res = bob.post("/api/card/offer", json={
            "owner_key": owner_key, "card_id": card["id"], "amount": "240"})
        self.assertEqual(res.status_code, 400)
        html = bob.get(url).get_data(as_text=True)
        self.assertIn("waiting for the seller", html)
        self.assertNotIn("make-offer-form", html)
        # The seller sees the offer on the card page and the dashboard.
        owner_html = owner_client.get(url).get_data(as_text=True)
        self.assertIn("Offers on this card", owner_html)
        self.assertIn("$250.00", owner_html)
        self.assertIn("data-action=\"accept\"", owner_html)
        self.assertIn("Bob", owner_html)
        dash = owner_client.get("/dashboard").get_data(as_text=True)
        self.assertIn("Offers on your cards", dash)
        # Only the seller can accept or decline.
        self.assertEqual(bob.post("/api/offer/%s/accept" % offer_id, json={}).status_code, 403)
        res = owner_client.post("/api/offer/%s/accept" % offer_id, json={})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json()["offer"]["status"], "accepted")
        with unittest.mock.patch.dict(os.environ, env):
            html = bob.get(url).get_data(as_text=True)
        self.assertIn("Pay $250.00 with PayPal", html)
        self.assertIn("/pay/offer/" + offer_id, html)
        # The accepted offer is paid with PayPal and the card is marked sold.
        captured = {"status": "COMPLETED", "purchase_units": [{"payments": {"captures": [{
            "id": "CAPOFFER1", "status": "COMPLETED"}]}}]}
        with unittest.mock.patch.dict(os.environ, env), \
                unittest.mock.patch.object(web.paypal, "marketplace_ready", return_value=False), \
                unittest.mock.patch.object(
                    web.paypal, "create_order",
                    return_value={"id": "OFFERORDER1",
                                  "approve_url": "https://paypal.test/offer"}) as create, \
                unittest.mock.patch.object(web.paypal, "capture_order", return_value=captured):
            res = bob.get("/pay/offer/" + offer_id)
            self.assertEqual(res.status_code, 302)
            self.assertEqual(res.headers["Location"], "https://paypal.test/offer")
            self.assertEqual(create.call_args[0][0], "250.00")
            order = sellers.read_order("OFFERORDER1")
            self.assertEqual(order["purpose"], "offer")
            self.assertEqual(order["offer_id"], offer_id)
            self.assertEqual(order["amount"], "250.00")
            res = bob.get("/paypal/return?token=OFFERORDER1")
            self.assertEqual(res.status_code, 302)
            self.assertEqual(res.headers["Location"], url + "?pay=success")
        sold = accounts.get_by_key(owner_key, card["id"])
        self.assertFalse(sold["for_sale"])
        self.assertEqual(sold["sold"]["amount"], "250.00")
        self.assertEqual(sellers.read_sale("OFFERORDER1")["amount"], "250.00")
        from grader import offers as offers_mod
        self.assertEqual(offers_mod.get(offer_id)["status"], "paid")
        self.assertIsNone(sellers.read_order("OFFERORDER1"))
        # A declined offer lets the buyer offer again. A direct sale closes open offers.
        second = self.add_card(owner, "Second Site Card", for_sale=True, price=40.0)
        res = bob.post("/api/card/offer", json={
            "owner_key": owner_key, "card_id": second["id"], "amount": "30"})
        first_offer = res.get_json()["offer"]
        res = owner_client.post("/api/offer/%s/decline" % first_offer["id"], json={})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json()["offer"]["status"], "declined")
        res = bob.post("/api/card/offer", json={
            "owner_key": owner_key, "card_id": second["id"], "amount": "35"})
        self.assertEqual(res.status_code, 200)
        second_offer = res.get_json()["offer"]
        res = owner_client.post("/api/card/sold/%s" % second["id"], json={})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(offers_mod.get(second_offer["id"])["status"], "closed")

    # ---- disclaimer footer on every page ----

    def test_every_page_has_the_grade_disclaimer_footer(self):
        self.seed_cards()
        anon = self.client_for()
        alice = self.client_for(self.alice)
        public_pages = ["/", "/search", "/trade", "/slab-lookup", "/seller-protection",
                        "/privacy", "/terms", "/card", "/login", "/join", "/pay"]
        for path in public_pages:
            res = anon.get(path)
            self.assertEqual(res.status_code, 200, path)
            html = res.get_data(as_text=True)
            self.assertIn("site-footer", html, path)
            self.assertIn("not exact", html, path)
            self.assertIn("PSA, BGS or CGC can give a different grade", html, path)
        for path in ["/list", "/chat?with=%s" % self.bob_key, "/trade", "/search",
                     "/trade/card/%s/%s" % (self.alice_key, self.charizard["id"])]:
            res = alice.get(path)
            self.assertEqual(res.status_code, 200, path)
            html = res.get_data(as_text=True)
            self.assertIn("site-footer", html, path)
            self.assertIn("not exact", html, path)


if __name__ == "__main__":
    unittest.main()
