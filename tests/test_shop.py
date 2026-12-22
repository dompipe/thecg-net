"""Tests for the Shopify shop section: storefront, product pages and cart."""

import io
import os
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as web  # noqa: E402
from grader import accounts, agreements, pictures, profiles  # noqa: E402


def small_png(color) -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (6, 8), color).save(buf, "PNG")
    return buf.getvalue()


class ShopTest(unittest.TestCase):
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

    def add_card(self, user, name, number, game, price,
                 front_color=(30, 100, 170), back_color=(170, 100, 30)):
        front_saved = pictures.save(user["id"], small_png(front_color), "front")
        back_saved = pictures.save(user["id"], small_png(back_color), "back")
        base = {
            "game": game,
            "set": "Base Set",
            "number": number,
            "name": name,
            "year": "1999",
            "scale": "psa",
            "grade": 9.0,
            "subgrades": {"centering": 9.5, "corners": 9.0, "edges": 9.0, "surface": 9.0},
            "breakdown": {"centering": {"left_pct": 50.0, "right_pct": 50.0}},
        }
        accounts.add(user["id"], dict(base, side="back", photo=back_saved.name), side="back")
        front = accounts.add(user["id"], dict(base, side="front", photo=front_saved.name),
                             side="front")[0]
        accounts.set_details(user["id"], front["id"], price=str(price))
        accounts.set_for_sale(user["id"], front["id"], True)
        card = next(row for row in accounts.read(user["id"]) if row["id"] == front["id"])
        return card, front_saved.name, back_saved.name

    def test_shop_page_lists_cards_with_cart_controls_and_nav_link(self):
        jordan, front_photo, _back_photo = self.add_card(
            self.alice, "Michael Jordan", "57", "sports", "125.50")
        pika, _, _ = self.add_card(self.bob, "Pikachu", "58", "pokemon", "20.00")
        anon = self.client_for()

        res = anon.get("/shopify")
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)
        for text in ("Shopify store", "Card shop on thecg.net", "Michael Jordan", "Pikachu",
                     "/shopify/card/%s/%s" % (self.alice_key, jordan["id"]),
                     "/shopify/card/%s/%s" % (self.bob_key, pika["id"]),
                     "Add to cart", "data-add-cart", 'data-price="125.50"',
                     'id="shop-cart"', "shop.js", "shop.css",
                     "/trade/photo/%s/%s" % (self.alice_key, front_photo)):
            self.assertIn(text, html)
        self.assertNotIn("alice@example.com", html)

        # /shop is an alias of the same storefront.
        self.assertIn("Michael Jordan", anon.get("/shop").get_data(as_text=True))
        # Every page has a Shopify nav link.
        nav_html = anon.get("/guide").get_data(as_text=True)
        self.assertIn('href="/shopify"', nav_html)
        self.assertIn(">Shopify</a>", nav_html)

        # A card taken off sale leaves the shop and its product page is gone.
        accounts.set_for_sale(self.alice["id"], jordan["id"], False)
        html = anon.get("/shopify").get_data(as_text=True)
        self.assertNotIn("Michael Jordan", html)
        self.assertIn("Pikachu", html)
        self.assertEqual(
            anon.get("/shopify/card/%s/%s" % (self.alice_key, jordan["id"])).status_code, 404)

    def test_shop_product_page_shows_both_pictures_and_checkout_links(self):
        jordan, front_photo, back_photo = self.add_card(
            self.alice, "Michael Jordan", "57", "sports", "125.50")
        anon = self.client_for()
        url = "/shopify/card/%s/%s" % (self.alice_key, jordan["id"])

        with unittest.mock.patch.object(web.paypal, "marketplace_ready", return_value=True):
            res = anon.get(url)
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)
        for text in ("Michael Jordan", "$125.50",
                     "/trade/photo/%s/%s" % (self.alice_key, front_photo),
                     "/trade/photo/%s/%s" % (self.alice_key, back_photo),
                     "Add to cart", "Buy now with PayPal",
                     "/pay/card/%s/%s" % (self.alice_key, jordan["id"]),
                     "shop-gallery-prev", "shop-gallery-next", "shop-gallery-thumb"):
            self.assertIn(text, html)
        self.assertEqual(html.count('data-gallery-src="/trade/photo/'), 2)

        with unittest.mock.patch.object(web.paypal, "marketplace_ready", return_value=False):
            html = anon.get(url).get_data(as_text=True)
        self.assertIn("Card payments are not active yet", html)
        self.assertIn("Pay the seller directly", html)

        # The owner sees their own card marked, with no add-to-cart button.
        alice = self.client_for(self.alice)
        html = alice.get(url).get_data(as_text=True)
        self.assertIn("This is your card", html)
        self.assertNotIn("data-add-cart", html)
        self.assertIn("/my-photo/" + front_photo, html)

        self.assertEqual(anon.get("/shopify/card/%s/nope" % self.alice_key).status_code, 404)
        self.assertEqual(
            anon.get("/shopify/card/not-a-key/%s" % jordan["id"]).status_code, 404)

    def test_shop_search_game_filter_and_sort(self):
        self.add_card(self.alice, "Michael Jordan", "57", "sports", "125.50")
        self.add_card(self.bob, "Pikachu", "58", "pokemon", "20.00")
        anon = self.client_for()

        html = anon.get("/shopify?q=jordan").get_data(as_text=True)
        self.assertIn("Michael Jordan", html)
        self.assertNotIn("Pikachu", html)

        html = anon.get("/shopify?game=pokemon").get_data(as_text=True)
        self.assertIn("Pikachu", html)
        self.assertNotIn("Michael Jordan", html)

        low = anon.get("/shopify?sort=price_low").get_data(as_text=True)
        self.assertLess(low.index("Pikachu"), low.index("Michael Jordan"))
        high = anon.get("/shopify?sort=price_high").get_data(as_text=True)
        self.assertLess(high.index("Michael Jordan"), high.index("Pikachu"))

        html = anon.get("/shopify?q=zzzz").get_data(as_text=True)
        self.assertIn("No cards match these filters", html)


if __name__ == "__main__":
    unittest.main()
