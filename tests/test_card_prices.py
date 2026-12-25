"""Tests for Sports Card Pro market prices on CG Store cards."""

import io
import json
import os
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as web  # noqa: E402
from grader import accounts, agreements, card_prices, pictures, profiles, shopify_store  # noqa: E402


def small_png(color):
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (6, 8), color).save(buf, "PNG")
    return buf.getvalue()


SEARCH = json.dumps({"products": [
    {"id": "72528", "productName": "Kareem Abdul-Jabbar #1",
     "consoleName": "Basketball Cards 1986 Fleer", "category": "basketball-cards"},
    {"id": "90916", "productName": "Kareem Abdul-Jabbar #1",
     "consoleName": "Basketball Cards 1986 Fleer Sticker", "category": "basketball-cards"},
    {"id": "12345", "productName": "Kareem Abdul-Jabbar [Signature] #1",
     "consoleName": "Basketball Cards 1986 Fleer Sticker", "category": "basketball-cards"},
]})

PAGE = """<html><body><div id="full-prices"><table>
<tr><td>Ungraded</td><td class="price js-price">$31.00</td></tr>
<tr><td>Grade 6</td><td class="price js-price">$17.39</td></tr>
<tr><td>Grade 7</td><td class="price js-price">$1,234.56</td></tr>
<tr><td>PSA 10</td><td class="price js-price">$6,100.00</td></tr>
<tr><td>BGS 10 Black</td><td class="price js-price">-</td></tr>
</table></div></body></html>"""


def fake_fetch(url):
    if "/api/search" in url:
        return SEARCH
    if "/game/90916" in url:
        return PAGE
    if "/game/72528" in url:
        return PAGE.replace("$1,234.56", "$900.00")
    raise card_prices.PriceError("unexpected URL: %s" % url)


class CardPricesUnitTest(unittest.TestCase):
    def test_grade_column_follows_scale_and_label(self):
        self.assertEqual(card_prices.grade_column(10, "psa"), "PSA 10")
        self.assertEqual(card_prices.grade_column(9, "psa"), "Grade 9")
        self.assertEqual(card_prices.grade_column(6, "psa"), "Grade 6")
        self.assertEqual(card_prices.grade_column(10, "bgs"), "BGS 10")
        self.assertEqual(card_prices.grade_column(10, "bgs", "Black Label"), "BGS 10 Black")
        self.assertEqual(card_prices.grade_column(9.5, "bgs"), "Grade 9.5")
        self.assertEqual(card_prices.grade_column(7.5, "bgs"), "Grade 7")
        self.assertEqual(card_prices.grade_column(8.5, "bgs"), "Grade 8")
        self.assertEqual(card_prices.grade_column(6.5, "bgs"), "Grade 6")
        self.assertEqual(card_prices.grade_column(5.5, "bgs"), "")
        self.assertEqual(card_prices.grade_column(None, "bgs"), "")

    def test_parse_prices_reads_money_and_skips_dashes(self):
        prices = card_prices.parse_prices(PAGE)
        self.assertEqual(prices["Grade 7"], 1234.56)
        self.assertEqual(prices["PSA 10"], 6100.0)
        self.assertEqual(prices["Ungraded"], 31.0)
        self.assertNotIn("BGS 10 Black", prices)
        self.assertEqual(card_prices.parse_prices("<html>no table</html>"), {})

    def test_match_product_uses_year_and_set(self):
        card = {"name": "Kareem Abdul-Jabbar", "number": "1", "year": "1986-87",
                "set": "Basketball Stickers"}
        products = json.loads(SEARCH)["products"]
        picked = card_prices.match_product(products, card)
        self.assertEqual(picked["id"], "90916")

    def test_match_product_skips_other_year_and_variants(self):
        card = {"name": "Kareem Abdul-Jabbar", "number": "1", "year": "1990",
                "set": "Basketball"}
        products = json.loads(SEARCH)["products"]
        self.assertIsNone(card_prices.match_product(products, card))

    def test_price_record_reads_the_price_for_the_grade(self):
        card = {"name": "Kareem Abdul-Jabbar", "number": "1", "year": "1986-87",
                "set": "Basketball Stickers", "grade": 7.5, "scale": "bgs"}
        record = card_prices.price_record(card, fetch=fake_fetch)
        self.assertEqual(record["price"], 1234.56)
        self.assertEqual(record["grade_label"], "Grade 7")
        self.assertEqual(record["product_id"], "90916")
        self.assertEqual(record["url"], "https://www.sportscardspro.com/game/90916")

        psa = dict(card, grade=10, scale="psa")
        self.assertEqual(card_prices.price_record(psa, fetch=fake_fetch)["price"], 6100.0)

        black = dict(card, grade=10, scale="bgs", designation="Black Label")
        missing = card_prices.price_record(black, fetch=fake_fetch)
        self.assertIsNone(missing["price"])
        self.assertIn("no BGS 10 Black price", missing["note"])

        low = dict(card, grade=5.5)
        self.assertIn("below 6", card_prices.price_record(low, fetch=fake_fetch)["note"])


class CardPricesShopTest(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self._patch = unittest.mock.patch.dict(os.environ, {"CARDER_DATA": self._temp.name})
        self._patch.start()
        self.addCleanup(self._patch.stop)
        self._stock_patch = unittest.mock.patch.object(shopify_store, "_stock_denied_for", "")
        self._stock_patch.start()
        self.addCleanup(self._stock_patch.stop)
        card_prices._cache.update({"mtime": None, "data": None})

    def add_card(self, user, *, name, number, year, set_name, grade, scale):
        front_saved = pictures.save(user["id"], small_png((30, 100, int(number) % 200)), "front")
        back_saved = pictures.save(user["id"], small_png((170, 100, int(number) % 200)), "back")
        base = {
            "game": "sports", "set": set_name, "number": number, "name": name,
            "year": year, "scale": scale, "grade": grade,
        }
        accounts.add(user["id"], dict(base, side="back", photo=back_saved.name), side="back")
        front = accounts.add(user["id"], dict(base, side="front", photo=front_saved.name),
                             side="front")[0]
        accounts.set_details(user["id"], front["id"], price="300.00")
        accounts.set_for_sale(user["id"], front["id"], True)
        return front

    def test_hourly_update_saves_prices_and_shop_shows_them(self):
        alice = {"id": "alice-id", "email": "alice@example.com", "name": "Alice"}
        profiles.save_profile(alice)
        agreements.record(alice)
        alice_key = profiles.key(alice["id"])
        card = self.add_card(alice, name="Kareem Abdul-Jabbar", number="1", year="1986-87",
                             set_name="Basketball Stickers", grade=7.5, scale="bgs")
        low = self.add_card(alice, name="Low Card", number="9", year="1986-87",
                            set_name="Basketball Stickers", grade=5.5, scale="bgs")
        self.assertIsNotNone(low)

        result = card_prices.update(fetch=fake_fetch)
        self.assertEqual(len(result["results"]), 1)
        expected_key = "card:" + accounts.base_id(card)
        store = json.loads(card_prices.store_path().read_text(encoding="utf-8"))
        self.assertIn(expected_key, store["cards"])
        self.assertEqual(store["cards"][expected_key]["price"], 1234.56)

        anon = web.app.test_client()
        html = anon.get("/cgstore").get_data(as_text=True)
        self.assertIn("Market price:", html)
        self.assertIn("$1,234.56", html)
        self.assertIn("Grade 7", html)
        self.assertIn("Sports Card Pro", html)

        html = anon.get("/cgstore/card/%s/%s" % (alice_key, card["id"])).get_data(as_text=True)
        self.assertIn("Market price:", html)
        self.assertIn("$1,234.56", html)
        self.assertIn("updated", html)
        self.assertIn("https://www.sportscardspro.com/game/90916", html)

        # A card below grade 6 gets no market price and is not scraped.
        low_key = "card:" + accounts.base_id(low)
        self.assertNotIn(low_key, store["cards"])
        low_html = anon.get("/cgstore/card/%s/%s" % (alice_key, low["id"])).get_data(as_text=True)
        self.assertNotIn("Market price:", low_html)


if __name__ == "__main__":
    unittest.main()
