"""Tests for the Shopify shop section: storefront, product pages and cart."""

import io
import json
import os
import re
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as web  # noqa: E402
from grader import accounts, agreements, pictures, profiles, sellers, shopify_store  # noqa: E402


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
        self._stock_patch = unittest.mock.patch.object(shopify_store, "_stock_denied_for", "")
        self._stock_patch.start()
        self.addCleanup(self._stock_patch.stop)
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

    def test_landing_page_lists_cg_store_deals_over_5_percent(self):
        products = [
            {"title": "Big Deal Box", "available": True,
             "image": "/cgstore/img/aaaaaaaaaaaaaaaa.jpg", "price_text": "$30.00",
             "variants": [{"margin_percent": 20, "discount_percent": 32}]},
            {"title": "Small Deal Box", "available": True,
             "image": "", "price_text": "$9.00",
             "variants": [{"margin_percent": 10, "discount_percent": 5}]},
            {"title": "Sold Out Box", "available": False,
             "image": "", "price_text": "$5.00",
             "variants": [{"margin_percent": 20, "discount_percent": 40}]},
        ]
        with unittest.mock.patch.object(web, "_shopify_store_products",
                                        return_value=(products, "")):
            res = self.client_for().get("/")
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)
        self.assertIn("CG Store deals over 5% off", html)
        self.assertIn("<b>2</b> CG Store items for sale now", html)
        self.assertIn("Big Deal Box", html)
        self.assertIn("-32%", html)
        self.assertIn('href="/cgstore#shopify-store"', html)
        self.assertNotIn("Small Deal Box", html)
        self.assertNotIn("Sold Out Box", html)

    def test_cg_store_grid_loads_all_items_automatically(self):
        products = [
            {"title": "Store Item %d" % index, "available": True,
             "image": "", "price_text": "$5.00", "variants": []}
            for index in range(1, 41)
        ]
        with unittest.mock.patch.object(web, "_shopify_store_products",
                                        return_value=(products, "")):
            html = self.client_for().get("/cgstore").get_data(as_text=True)
        self.assertIn('id="shop-store-load-more"', html)
        self.assertIn("data-shop-auto-load", html)
        self.assertEqual(html.count("shop-store-card"), 40)
        self.assertEqual(html.count("<b>40</b> CG Store items for sale now"), 1)
        script = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                   "static", "shop.js"), encoding="utf-8").read()
        self.assertIn("IntersectionObserver", script)
        self.assertIn("data-shop-auto-load", script)

    def test_shop_page_lists_cards_with_cart_controls_and_nav_link(self):
        jordan, front_photo, _back_photo = self.add_card(
            self.alice, "Michael Jordan", "57", "sports", "125.50")
        pika, _, _ = self.add_card(self.bob, "Pikachu", "58", "pokemon", "20.00")
        anon = self.client_for()

        res = anon.get("/cgstore")
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)
        for text in ("The CG Store", "Card shop on thecg.net", "Michael Jordan", "Pikachu",
                     "/trade/card/%s/%s" % (self.alice_key, jordan["id"]),
                     "/trade/card/%s/%s" % (self.bob_key, pika["id"]),
                     "Only signed-in site members can buy cards", "shop-member-note",
                     "Sign in to buy", "/login?next=/cgstore", "href=\"/join\"",
                     'id="shop-cart"', 'data-shop-member="0"',
                     "shop.js", "shop.css",
                     "/trade/photo/%s/%s" % (self.alice_key, front_photo)):
            self.assertIn(text, html)
        self.assertNotIn("/cgstore/card/", html)
        self.assertNotIn("data-add-cart", html)
        self.assertNotIn('data-price="125.50"', html)
        self.assertNotIn("alice@example.com", html)
        # External store links and buy controls are for members only.
        self.assertNotIn("https://thecardgrader.myshopify.com/", html)
        self.assertNotIn("shop-store-link", html)

        # A signed-in member without the $10 pass sees the cards and prices, but
        # no buy controls: only a pass note and the pass link.
        pass_link = "/paypal/pass?next=cgstore" if web.paypal.configured() else "/pay"
        bob = self.client_for(self.bob)
        bob_html = bob.get("/cgstore").get_data(as_text=True)
        for text in ("Michael Jordan", "$125.50", "shop-pass-note",
                     "needed to buy cards", "Pay $10 for 30 days",
                     'href="%s"' % pass_link,
                     "data-shop-checkout", 'data-shop-member="1"'):
            self.assertIn(text, bob_html)
        for text in ("Add to cart", "data-add-cart", 'data-price="125.50"'):
            self.assertNotIn(text, bob_html)
        self.assertNotIn("shop-member-note", bob_html)
        self.assertNotIn("to add cards to your cart and pay", bob_html)
        self.assertNotIn("https://thecardgrader.myshopify.com/", bob_html)
        self.assertNotIn("shop-store-link", bob_html)

        # After the $10 month pass is paid, the member gets the buy controls and
        # the store link.
        sellers.mark_paid_key(self.bob_key)
        bob_html = bob.get("/cgstore").get_data(as_text=True)
        for text in ("Add to cart", "data-add-cart", 'data-price="125.50"'):
            self.assertIn(text, bob_html)
        self.assertNotIn("shop-pass-note", bob_html)
        # The page has no link to the external store site.
        self.assertNotIn("https://thecardgrader.myshopify.com/", bob_html)
        self.assertNotIn("CG Store &#8599;", bob_html)
        self.assertNotIn("shop-store-link", bob_html)

        # Trade and search show Buy with PayPal only to members.
        self.assertNotIn("Buy with PayPal", anon.get("/trade").get_data(as_text=True))
        self.assertNotIn("Buy with PayPal", anon.get("/search").get_data(as_text=True))
        self.assertIn("Buy with PayPal", bob.get("/trade").get_data(as_text=True))
        self.assertIn("Buy with PayPal", bob.get("/search").get_data(as_text=True))

        # The old /shopify and /shop addresses go to /cgstore with the query.
        res = anon.get("/shopify?q=jordan")
        self.assertEqual(res.status_code, 301)
        self.assertEqual(res.headers["Location"], "/cgstore?q=jordan")
        res = anon.get("/shop")
        self.assertEqual(res.status_code, 301)
        self.assertEqual(res.headers["Location"], "/cgstore")
        # Every page has a CG Store nav link.
        nav_html = anon.get("/guide").get_data(as_text=True)
        self.assertIn('href="/cgstore"', nav_html)
        self.assertIn(">CG Store</a>", nav_html)
        self.assertNotIn(">Shopify</a>", nav_html)

        # A card taken off sale leaves the shop and its product page is gone.
        accounts.set_for_sale(self.alice["id"], jordan["id"], False)
        html = anon.get("/cgstore").get_data(as_text=True)
        self.assertNotIn("Michael Jordan", html)
        self.assertIn("Pikachu", html)
        res = anon.get("/cgstore/card/%s/%s" % (self.alice_key, jordan["id"]))
        self.assertEqual(res.status_code, 301)
        self.assertEqual(res.headers["Location"],
                         "/trade/card/%s/%s" % (self.alice_key, jordan["id"]))
        self.assertEqual(
            anon.get("/trade/card/%s/%s" % (self.alice_key, jordan["id"])).status_code, 404)

    def test_shop_card_address_redirects_to_trade_card(self):
        jordan, front_photo, back_photo = self.add_card(
            self.alice, "Michael Jordan", "57", "sports", "125.50")
        anon = self.client_for()
        trade_url = "/trade/card/%s/%s" % (self.alice_key, jordan["id"])
        bob = self.client_for(self.bob)

        # Old shop card addresses send the visitor to the Trade card page.
        for old in ("/cgstore/card/%s/%s" % (self.alice_key, jordan["id"]),
                    "/shopify/card/%s/%s" % (self.alice_key, jordan["id"]),
                    "/shop/card/%s/%s" % (self.alice_key, jordan["id"])):
            res = anon.get(old)
            self.assertEqual(res.status_code, 301, old)
            self.assertEqual(res.headers["Location"], trade_url, old)

        # A visitor sees the card and both pictures, with a sign-in link.
        with unittest.mock.patch.object(web.paypal, "marketplace_ready", return_value=True):
            html = anon.get(trade_url).get_data(as_text=True)
        for text in ("Michael Jordan", "$125.50",
                     "/trade/photo/%s/%s" % (self.alice_key, front_photo),
                     "/trade/photo/%s/%s" % (self.alice_key, back_photo),
                     "Sign in to buy with PayPal"):
            self.assertIn(text, html)
        self.assertNotIn("/pay/card/", html)

        # A signed-in member sees the buy link and the offer form.
        with unittest.mock.patch.object(web.paypal, "marketplace_ready", return_value=True):
            html = bob.get(trade_url).get_data(as_text=True)
        self.assertIn("/pay/card/%s/%s" % (self.alice_key, jordan["id"]), html)
        self.assertIn("Make offer", html)

        # The owner sees their own card marked.
        alice = self.client_for(self.alice)
        html = alice.get(trade_url).get_data(as_text=True)
        self.assertIn("This is your card", html)
        self.assertIn("/my-photo/" + front_photo, html)

        res = anon.get("/cgstore/card/%s/nope" % self.alice_key)
        self.assertEqual(res.status_code, 301)
        self.assertEqual(anon.get("/trade/card/%s/nope" % self.alice_key).status_code, 404)
        res = anon.get("/cgstore/card/not-a-key/%s" % jordan["id"])
        self.assertEqual(res.status_code, 301)
        self.assertEqual(anon.get("/trade/card/not-a-key/%s" % jordan["id"]).status_code, 404)

    def test_shop_card_page_shows_front_back_rubric_with_overall_column(self):
        front_saved = pictures.save(self.alice["id"], small_png((30, 100, 170)), "front")
        back_saved = pictures.save(self.alice["id"], small_png((170, 100, 30)), "back")
        base = {
            "game": "sports", "set": "Base Set", "number": "57", "name": "Michael Jordan",
            "year": "1999", "scale": "psa", "breakdown": {},
        }
        accounts.add(self.alice["id"], dict(
            base, side="back", photo=back_saved.name, grade=9.0,
            subgrades={"centering": 9.0, "corners": 9.5, "edges": 9.5, "surface": 9.0}),
            side="back")
        front = accounts.add(self.alice["id"], dict(
            base, side="front", photo=front_saved.name, grade=9.5,
            subgrades={"centering": 9.5, "corners": 9.5, "edges": 9.0, "surface": 9.5}),
            side="front")[0]
        accounts.set_details(self.alice["id"], front["id"], price="40.00")
        accounts.set_for_sale(self.alice["id"], front["id"], True)

        # The old shop card address sends the visitor to the Trade card page.
        res = self.client_for().get("/cgstore/card/%s/%s" % (self.alice_key, front["id"]))
        self.assertEqual(res.status_code, 301)
        self.assertEqual(res.headers["Location"],
                         "/trade/card/%s/%s" % (self.alice_key, front["id"]))
        # The shop list card uses the rubric table.
        list_html = self.client_for().get("/cgstore").get_data(as_text=True)
        self.assertIn("Front vs Back", list_html)
        self.assertIn("Overall (estimate)", list_html)
        self.assertRegex(list_html, r"<td>Edges</td>\s*<td>9</td>\s*<td>9\s*\.5</td>\s*<td>9</td>")

    def test_shop_card_mark_uses_the_worst_side_designation(self):
        front_saved = pictures.save(self.alice["id"], small_png((30, 100, 170)), "front")
        back_saved = pictures.save(self.alice["id"], small_png((170, 100, 30)), "back")
        base = {
            "game": "sports", "set": "Base Set", "number": "58", "name": "Pikachu",
            "year": "1999", "scale": "bgs", "breakdown": {},
        }
        accounts.add(self.alice["id"], dict(
            base, side="back", photo=back_saved.name, grade=9.5,
            subgrades={"centering": 10.0, "corners": 10.0, "edges": 10.0, "surface": 9.5}),
            side="back")
        front = accounts.add(self.alice["id"], dict(
            base, side="front", photo=front_saved.name, grade=10.0,
            subgrades={"centering": 10.0, "corners": 10.0, "edges": 10.0, "surface": 10.0}),
            side="front")[0]
        accounts.set_details(self.alice["id"], front["id"], price="50.00")
        accounts.set_for_sale(self.alice["id"], front["id"], True)
        anon = self.client_for()
        list_html = anon.get("/cgstore").get_data(as_text=True)
        self.assertIn("pill pristine", list_html)
        self.assertNotIn("pill black-label", list_html)
        res = anon.get("/cgstore/card/%s/%s" % (self.alice_key, front["id"]))
        self.assertEqual(res.status_code, 301)
        self.assertEqual(res.headers["Location"],
                         "/trade/card/%s/%s" % (self.alice_key, front["id"]))

    def test_shop_card_mark_follows_the_bgs_label_rules(self):
        def pair(name, number, scale, front_subs, back_subs, color):
            front_saved = pictures.save(self.alice["id"], small_png(color), "front")
            back_saved = pictures.save(self.alice["id"], small_png((color[2], color[0], color[1])), "back")
            base = {
                "game": "sports", "set": "Base Set", "number": number, "name": name,
                "year": "1999", "scale": scale, "breakdown": {},
            }
            accounts.add(self.alice["id"], dict(
                base, side="back", photo=back_saved.name, grade=10.0,
                subgrades=back_subs), side="back")
            front = accounts.add(self.alice["id"], dict(
                base, side="front", photo=front_saved.name, grade=10.0,
                subgrades=front_subs), side="front")[0]
            accounts.set_details(self.alice["id"], front["id"], price="50.00")
            accounts.set_for_sale(self.alice["id"], front["id"], True)
            return front

        all_tens = {"centering": 10.0, "corners": 10.0, "edges": 10.0, "surface": 10.0}
        three_tens = {"centering": 10.0, "corners": 10.0, "edges": 10.0, "surface": 9.5}
        low = {"centering": 9.5, "corners": 9.5, "edges": 9.5, "surface": 9.5}
        black = pair("Black Card", "61", "bgs", all_tens, all_tens, (10, 40, 90))
        pristine = pair("Pristine Card", "62", "bgs", all_tens, three_tens, (60, 90, 20))
        none = pair("Low Card", "63", "bgs", low, low, (120, 60, 30))
        psa = pair("PSA Card", "64", "psa", all_tens, all_tens, (90, 20, 120))
        anon = self.client_for()

        list_html = anon.get("/cgstore").get_data(as_text=True)
        self.assertEqual(list_html.count('pill black-label">Black Label'), 1)
        self.assertEqual(list_html.count('pill pristine">Pristine'), 1)

        for card in (black, pristine, none, psa):
            res = anon.get("/cgstore/card/%s/%s" % (self.alice_key, card["id"]))
            self.assertEqual(res.status_code, 301)
            self.assertEqual(res.headers["Location"],
                             "/trade/card/%s/%s" % (self.alice_key, card["id"]))

    def test_shop_search_game_filter_and_sort(self):
        self.add_card(self.alice, "Michael Jordan", "57", "sports", "125.50")
        self.add_card(self.bob, "Pikachu", "58", "pokemon", "20.00")
        anon = self.client_for()

        html = anon.get("/cgstore?q=jordan").get_data(as_text=True)
        self.assertIn("Michael Jordan", html)
        self.assertNotIn("Pikachu", html)

        html = anon.get("/cgstore?game=pokemon").get_data(as_text=True)
        self.assertIn("Pikachu", html)
        self.assertNotIn("Michael Jordan", html)

        low = anon.get("/cgstore?sort=price_low").get_data(as_text=True)
        self.assertLess(low.index("Pikachu"), low.index("Michael Jordan"))
        high = anon.get("/cgstore?sort=price_high").get_data(as_text=True)
        self.assertLess(high.index("Michael Jordan"), high.index("Pikachu"))

        html = anon.get("/cgstore?q=zzzz").get_data(as_text=True)
        self.assertIn("No cards match these filters", html)

    def test_paypal_wallet_checkout_flow(self):
        jordan, _front_photo, _back_photo = self.add_card(
            self.alice, "Michael Jordan", "57", "sports", "125.50")
        profiles.set_paypal_email(self.alice, "alice-pay@example.com")
        item = "%s:%s" % (self.alice_key, jordan["id"])
        url = "/cgstore/checkout?item=" + item
        anon = self.client_for()
        bob = self.client_for(self.bob)
        alice = self.client_for(self.alice)

        # Signed out: checkout sends the visitor to sign-in before any payment.
        res = anon.get("/shop/checkout?item=" + item)
        self.assertEqual(res.status_code, 301)
        self.assertEqual(res.headers["Location"], "/cgstore/checkout?item=" + item)
        for path in (url, "/cgstore/checkout?item=" + item):
            res = anon.get(path)
            self.assertEqual(res.status_code, 302)
            self.assertEqual(res.headers["Location"], "/login?next=/cgstore")
        self.assertEqual(anon.get("/pay/card/%s/%s" % (self.alice_key, jordan["id"])).headers["Location"],
                         "/login")

        # A signed-in account that has not joined is sent to the join page.
        carol = {"id": "carol-id", "email": "carol@example.com", "name": "Carol",
                 "picture": "https://example.com/c.png"}
        profiles.save_profile(carol)
        legacy = web.app.test_client()
        with legacy.session_transaction() as sess:
            sess["user"] = carol
        for path in ("/cgstore", url, "/cgstore/checkout?item=" + item):
            res = legacy.get(path)
            self.assertEqual(res.status_code, 302, path)
            self.assertEqual(res.headers["Location"], "/join", path)

        # An unpaid member cannot check out, even with card payments active.
        pass_link = '/paypal/pass?next=cgstore' if web.paypal.configured() else '/pay'
        for ready in (True, False):
            with unittest.mock.patch.object(web.paypal, "marketplace_ready", return_value=ready):
                html = bob.get(url).get_data(as_text=True)
            self.assertIn("shop-pass-gate", html)
            self.assertIn("a month membership is needed to check out", html)
            self.assertIn("Pay $10 for 30 days", html)
            self.assertIn('href="%s"' % pass_link, html)
            self.assertNotIn('/pay/card/%s/%s' % (self.alice_key, jordan["id"]), html)
            self.assertNotIn("PayPal handles the payment to the seller", html)
            self.assertNotIn("alice-pay@example.com", html)
            self.assertNotIn("business=alice-pay", html)

        # Thecg.net card buying is free for a signed-in member: /pay/card starts
        # a PayPal sale order with no pass. Only the Shopify shop needs the pass.
        with unittest.mock.patch.object(web.paypal, "marketplace_ready", return_value=True), \
                unittest.mock.patch.object(web.paypal, "create_order",
                                           return_value={"id": "CGNETSALE1",
                                                         "approve_url": "https://paypal.test/cg"}) as create:
            res = bob.get("/pay/card/%s/%s" % (self.alice_key, jordan["id"]))
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], "https://paypal.test/cg")
        create.assert_called_once()
        self.assertFalse(sellers.is_paid(self.bob))

        # After the $10 pass is paid, PayPal Wallet opens the card's checkout.
        sellers.mark_paid_key(self.bob_key)
        with unittest.mock.patch.object(web.paypal, "marketplace_ready", return_value=True):
            html = bob.get(url).get_data(as_text=True)
        self.assertIn('/pay/card/%s/%s' % (self.alice_key, jordan["id"]), html)
        self.assertIn("PayPal handles the payment to the seller", html)
        self.assertIn("PayPal Wallet", html)
        self.assertIn('data-cart-remove="%s"' % item, html)
        self.assertIn("data-checkout-remove", html)
        self.assertIn("shop.js?v=", html)
        self.assertNotIn("shop-pass-gate", html)
        self.assertNotIn("a month membership is needed to check out", html)

        # A paid member sees the seller's PayPal email, link and QR code.
        with unittest.mock.patch.object(web.paypal, "marketplace_ready", return_value=False):
            html = bob.get(url).get_data(as_text=True)
        for text in ("alice-pay@example.com", "business=alice-pay%40example.com",
                     "amount=125.50", "qr-svg", "PayPal Wallet",
                     "Goods and Services"):
            self.assertIn(text, html)
        self.assertNotIn("shop-pass-gate", html)

        # The owner sees their own card marked, with no PayPal payment link.
        with unittest.mock.patch.object(web.paypal, "marketplace_ready", return_value=False):
            html = alice.get(url).get_data(as_text=True)
        self.assertIn("This is your own card", html)
        self.assertNotIn("business=alice-pay", html)

        # Unknown cards are skipped, and an empty checkout still loads for members.
        res = bob.get("/cgstore/checkout?item=%s:nope" % self.alice_key)
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)
        self.assertIn("left out of this checkout", html)
        self.assertIn("No cards to pay for", html)
        self.assertEqual(bob.get("/cgstore/checkout?item=" + item).status_code, 200)

    def test_shop_pass_payment_returns_to_shop_and_unlocks_checkout(self):
        jordan, _front_photo, _back_photo = self.add_card(
            self.alice, "Michael Jordan", "57", "sports", "125.50")
        profiles.set_paypal_email(self.alice, "alice-pay@example.com")
        bob = self.client_for(self.bob)
        url = "/cgstore/checkout?item=%s:%s" % (self.alice_key, jordan["id"])
        with unittest.mock.patch.object(web.paypal, "configured", return_value=True), \
                unittest.mock.patch.object(web.paypal, "create_order",
                                           return_value={"id": "SHOPCANCEL1",
                                                         "approve_url": "https://paypal.test/c"}):
            res = bob.get("/paypal/pass?next=cgstore")
            self.assertEqual(res.status_code, 302)
        self.assertEqual(sellers.read_order("SHOPCANCEL1")["back"], "cgstore")
        res = bob.get("/paypal/cancel?token=SHOPCANCEL1")
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], "/cgstore?pay=cancel")
        self.assertFalse(sellers.is_paid(self.bob))

        with unittest.mock.patch.object(web.paypal, "configured", return_value=True), \
                unittest.mock.patch.object(web.paypal, "create_order",
                                           return_value={"id": "SHOPPASS123",
                                                         "approve_url": "https://paypal.test/p"}) as create, \
                unittest.mock.patch.object(web.paypal, "capture_order",
                                           return_value={"status": "COMPLETED"}), \
                unittest.mock.patch.object(web.paypal, "api_base",
                                           return_value="https://api-m.paypal.com"):
            res = bob.get("/paypal/pass?next=cgstore")
            self.assertEqual(res.status_code, 302)
            self.assertEqual(res.headers["Location"], "https://paypal.test/p")
            self.assertEqual(create.call_args[0][0], "10.00")
            res = bob.get("/paypal/return?token=SHOPPASS123")
            self.assertEqual(res.status_code, 302)
            self.assertEqual(res.headers["Location"], "/cgstore?pay=pass")
        self.assertTrue(sellers.is_paid(self.bob))
        html = bob.get("/cgstore?pay=pass").get_data(as_text=True)
        self.assertIn("Your month pass is active", html)
        with unittest.mock.patch.object(web.paypal, "marketplace_ready", return_value=True):
            html = bob.get(url).get_data(as_text=True)
        self.assertIn('/pay/card/%s/%s' % (self.alice_key, jordan["id"]), html)
        self.assertNotIn("a month membership is needed to check out", html)

    def test_shopify_admin_costs_give_discount_and_margin_percent(self):
        node = {
            "id": "gid://shopify/Product/1", "title": "Booster Pack",
            "handle": "booster-pack", "description": "Ten cards.",
            "availableForSale": True, "onlineStoreUrl": "",
            "tags": ["Pokemon Trainer Jake"],
            "priceRange": {"minVariantPrice": {"amount": "14.25", "currencyCode": "USD"}},
            "variants": {"nodes": [
                {"id": "gid://shopify/ProductVariant/111", "title": "Single Pack",
                 "availableForSale": True,
                 "price": {"amount": "14.25", "currencyCode": "USD"}},
                {"id": "gid://shopify/ProductVariant/222", "title": "Lot of 5",
                 "availableForSale": True,
                 "price": {"amount": "72.00", "currencyCode": "USD"}},
            ]},
        }
        costs = {"data": {"products": {
            "pageInfo": {"hasNextPage": False, "endCursor": ""},
            "nodes": [{"variants": {"nodes": [
                {"id": "gid://shopify/ProductVariant/111",
                 "inventoryQuantity": 5,
                 "inventoryItem": {"tracked": True, "unitCost": {"amount": "15.00"}}},
                {"id": "gid://shopify/ProductVariant/222",
                 "inventoryQuantity": 0,
                 "inventoryItem": {"tracked": True, "unitCost": {"amount": "60.00"}}},
            ]}}],
        }}}
        token = {"access_token": "shpat_test", "expires_in": 86399}

        class FakeAnswer:
            def __init__(self, payload):
                self.payload = payload

            def read(self):
                return json.dumps(self.payload).encode("utf-8")

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        calls = []

        def fake_urlopen(request, timeout=0):
            calls.append(request)
            if "admin/oauth/access_token" in request.full_url:
                return FakeAnswer(token)
            return FakeAnswer(costs)

        env = {
            "SHOPIFY_STOREFRONT_TOKEN": "tok",
            "SHOPIFY_ADMIN_CLIENT_ID": "cid",
            "SHOPIFY_ADMIN_CLIENT_SECRET": "sec",
        }
        with unittest.mock.patch.dict(os.environ, env), \
                unittest.mock.patch.object(shopify_store, "_ADMIN_TOKEN_CACHE",
                                           {"token": "", "expires": 0.0, "key": ""}), \
                unittest.mock.patch.object(shopify_store, "_COST_CACHE",
                                           {"key": "", "until": 0.0, "costs": {}}), \
                unittest.mock.patch.object(shopify_store, "_post",
                                           return_value={"data": {"products": {"nodes": [node]}}}), \
                unittest.mock.patch.object(shopify_store.urllib.request, "urlopen",
                                           side_effect=fake_urlopen):
            rows = shopify_store.products()
        self.assertEqual(len(rows), 1)
        first, second = rows[0]["variants"]
        # Pokemon Trainer Jake has a 5% supplier margin: original = cost / 0.95.
        self.assertEqual(first["original_price"], 15.79)
        self.assertEqual(first["margin_percent"], -5)
        self.assertEqual(first["discount_percent"], 10)
        self.assertEqual(first["quantity"], 5)
        self.assertEqual(second["original_price"], 63.16)
        self.assertEqual(second["margin_percent"], 17)
        self.assertEqual(second["discount_percent"], -14)
        self.assertEqual(second["quantity"], 0)
        self.assertEqual(len(calls), 2)
        token_req, graph_req = calls
        token_body = token_req.data.decode("utf-8")
        self.assertIn("grant_type=client_credentials", token_body)
        self.assertIn("client_id=cid", token_body)
        self.assertIn("shpat_test", list(graph_req.headers.values()))
        self.assertIn("unitCost", json.loads(graph_req.data.decode("utf-8"))["query"])

        # Supplier margins: BTCTC 30%, Hall of Fame 25%, Trading Card World 5%.
        sample = [
            {"tags": ["BTCTC"], "variants": [{"id": "a", "price": 980.0}]},
            {"tags": ["Hall of Fame Sports Memorabilia"],
             "variants": [{"id": "b", "price": 305.0}]},
            {"tags": ["Trading Card World"],
             "variants": [{"id": "c", "price": 55.0}]},
        ]
        shopify_store.apply_costs(sample, {"a": 837.90, "b": 299.99, "c": 33.25})
        btctc, hof, tcw = [row["variants"][0] for row in sample]
        self.assertEqual(btctc["original_price"], 1197.0)
        self.assertEqual(btctc["margin_percent"], 15)
        self.assertEqual(btctc["discount_percent"], 18)
        self.assertEqual(hof["original_price"], 399.99)
        self.assertEqual(hof["margin_percent"], 2)
        self.assertEqual(hof["discount_percent"], 24)
        self.assertEqual(tcw["original_price"], 35.0)
        self.assertEqual(tcw["margin_percent"], 40)
        self.assertEqual(tcw["discount_percent"], -57)

    def test_cgstore_card_discount_uses_market_price(self):
        self.add_card(self.alice, "Michael Jordan", "57", "sports", "250.00")
        with unittest.mock.patch.object(web.card_prices, "for_card",
                                        return_value={"price": 1000.0}):
            html = self.client_for().get("/cgstore").get_data(as_text=True)
        self.assertNotIn('class="shop-store-badges"', html)
        self.assertRegex(
            html,
            r'<div class="shop-price-line">\s*'
            r'<span class="shop-price">\$250\.00</span>\s*'
            r'<span class="pill amber shop-store-discount-pill">-75%</span>',
        )

    def test_cgstore_card_hides_discount_at_or_above_market_price(self):
        self.add_card(self.alice, "Michael Jordan", "57", "sports", "300.00")
        with unittest.mock.patch.object(web.card_prices, "for_card",
                                        return_value={"price": 199.99}):
            html = self.client_for().get("/cgstore").get_data(as_text=True)
        self.assertNotIn("shop-store-discount-pill", html)

    def test_cart_drawer_has_checkout_button(self):
        anon_html = self.client_for().get("/cgstore").get_data(as_text=True)
        self.assertIn('data-shop-checkout disabled>Sign in to checkout</button>', anon_html)
        self.assertIn('data-store-checkout disabled hidden>Checkout CG Store items</button>', anon_html)
        member_html = self.client_for(self.alice).get("/cgstore").get_data(as_text=True)
        self.assertIn('data-shop-checkout disabled>Checkout</button>', member_html)

    def test_cart_drawer_lists_available_stock(self):
        with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                               "static", "shop.js"), encoding="utf-8") as fh:
            script = fh.read()
        self.assertIn('stock.className = "shop-cart-stock";', script)
        self.assertIn('stock.textContent = entry.max + " available";', script)
        self.assertIn("if (entry.max > 0) {", script)

    def test_mixed_cart_checkout_proxy(self):
        from urllib.parse import parse_qs, urlsplit
        card, _front, _back = self.add_card(
            self.alice, "Michael Jordan", "57", "sports", "125.50")
        item = "%s:%s" % (self.alice_key, card["id"])
        line = "53682769297624:2"
        anon = self.client_for()
        res = anon.get("/cgstore/checkout/proxy?item=%s&line=%s" % (item, line))
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], "/login?next=/cgstore")
        bob = self.client_for(self.bob)
        # Store-only goes straight to the CG Store (Shopify) checkout.
        res = bob.get("/cgstore/checkout/proxy?line=" + line)
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"],
                         "/cgstore/store/cart?line=53682769297624%3A2")
        # Card-only goes to the normal CG card checkout.
        res = bob.get("/cgstore/checkout/proxy?item=" + item)
        self.assertEqual(res.status_code, 302)
        parts = urlsplit(res.headers["Location"])
        self.assertEqual(parts.path, "/cgstore/checkout")
        self.assertEqual(parse_qs(parts.query), {"item": [item]})
        # Mixed cart opens the CG card checkout first, then offers Shopify next.
        res = bob.get("/cgstore/checkout/proxy?item=%s&line=%s" % (item, line))
        self.assertEqual(res.status_code, 302)
        parts = urlsplit(res.headers["Location"])
        self.assertEqual(parts.path, "/cgstore/checkout")
        self.assertEqual(parse_qs(parts.query), {"item": [item], "line": [line]})
        html = bob.get(res.headers["Location"]).get_data(as_text=True)
        self.assertIn("CG Store items are next", html)
        self.assertIn("Continue to CG Store checkout", html)
        self.assertIn('/cgstore/store/cart?line=53682769297624%3A2', html)
        self.assertIn("1 CG Store item in your cart", html)
        # A card-only checkout does not show the CG Store next step.
        card_only = bob.get("/cgstore/checkout?item=" + item).get_data(as_text=True)
        self.assertNotIn("CG Store items are next", card_only)
        script = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                   "static", "shop.js"), encoding="utf-8").read()
        self.assertIn("/cgstore/checkout/proxy?", script)

    def test_card_detail_has_grader_link_for_buyers(self):
        card, _front, _back = self.add_card(
            self.alice, "Michael Jordan", "57", "sports", "250.00")
        url = "/trade/card/%s/%s" % (self.alice_key, card["id"])
        html = self.client_for().get(url).get_data(as_text=True)
        self.assertIn(
            '<a class="btn subtle btn-sm buyer-grader-link" '
            'href="/grader?card=%s&amp;owner=%s">Check this card in the grader</a>'
            % (card["id"], self.alice_key),
            html,
        )
        self.assertLess(html.index('id="detail-photo-frame"'),
                        html.index('class="detail-price-box"'))
        self.assertLess(html.index('class="detail-price-box"'),
                        html.index('class="detail-info-col"'))
        owner_html = self.client_for(self.alice).get(url).get_data(as_text=True)
        self.assertNotIn("Check this card in the grader", owner_html)

    def test_card_detail_shows_market_discount_next_to_price(self):
        card, _front, _back = self.add_card(
            self.alice, "Michael Jordan", "57", "sports", "250.00")
        url = "/trade/card/%s/%s" % (self.alice_key, card["id"])
        market = {"price": 1000.0, "price_text": "$1,000.00",
                  "grade_label": "Grade 9", "url": "https://example.com",
                  "source": "Sports Card Pro"}
        with unittest.mock.patch.object(web.card_prices, "for_card", return_value=market):
            html = self.client_for().get(url).get_data(as_text=True)
        self.assertRegex(
            html,
            r'<span class="detail-price-line">\s*'
            r'<span class="detail-price">\$250\.00</span>\s*'
            r'<span class="pill amber shop-store-discount-pill">-75%</span>',
        )
        with unittest.mock.patch.object(web.card_prices, "for_card",
                                        return_value={"price": 199.99}):
            html = self.client_for().get(url).get_data(as_text=True)
        self.assertNotIn("shop-store-discount-pill", html)

    def test_cgstore_shows_shopify_discount_and_margin_percent(self):
        product = self._store_product()
        product["variants"][0].update({"margin_percent": 95, "discount_percent": 5})
        product["variants"][1].update({"margin_percent": 120, "discount_percent": -14})
        product["variants"].append({
            "id": "gid://shopify/ProductVariant/333", "number": "333",
            "title": "Lot of 10", "available": True, "price": 100.0,
            "price_text": "$100.00", "margin_percent": 167, "discount_percent": 0,
        })
        env = {"SHOPIFY_STOREFRONT_TOKEN": "tok"}
        with unittest.mock.patch.dict(os.environ, env), \
                unittest.mock.patch.object(web.shopify_store, "products",
                                           return_value=[product]):
            html = self.client_for().get("/cgstore").get_data(as_text=True)
        self.assertNotIn('class="shop-store-badges"', html)
        self.assertEqual(html.count("shop-store-discount-pill"), 1)
        self.assertRegex(
            html,
            r'<div class="shop-store-price-line">\s*'
            r'<span class="shop-store-variant-price">\$305\.00</span>\s*'
            r'<span class="pill amber shop-store-discount-pill">-5%</span>',
        )
        self.assertNotIn("Margin", html)
        self.assertNotIn("shop-store-variant-metrics", html)

    def test_shopify_admin_cost_failure_keeps_store_items(self):
        node = {
            "id": "gid://shopify/Product/1", "title": "Booster Pack",
            "handle": "booster-pack", "description": "Ten cards.",
            "availableForSale": True, "onlineStoreUrl": "",
            "priceRange": {"minVariantPrice": {"amount": "14.25", "currencyCode": "USD"}},
            "variants": {"nodes": [
                {"id": "gid://shopify/ProductVariant/111", "title": "Single Pack",
                 "availableForSale": True,
                 "price": {"amount": "14.25", "currencyCode": "USD"}},
            ]},
        }
        env = {"SHOPIFY_STOREFRONT_TOKEN": "tok", "SHOPIFY_ADMIN_TOKEN": "shpat_test"}
        with unittest.mock.patch.dict(os.environ, env), \
                unittest.mock.patch.object(shopify_store, "_post",
                                           return_value={"data": {"products": {"nodes": [node]}}}), \
                unittest.mock.patch.object(shopify_store, "variant_costs",
                                           side_effect=shopify_store.ShopifyError(
                                               "Access denied for products field.")):
            rows = shopify_store.products()
        self.assertEqual(len(rows), 1)
        self.assertIsNone(rows[0]["variants"][0]["margin_percent"])

    def _store_product(self):
        return {
            "id": "gid://shopify/Product/1",
            "title": "Framed Frank Thomas Jersey",
            "handle": "frank-thomas-jersey",
            "description": "Framed jersey with COA.",
            "available": True,
            "url": "https://thecardgrader.myshopify.com/products/frank-thomas-jersey",
            "image": "https://cdn.shopify.com/frank.jpg",
            "images": ["https://cdn.shopify.com/frank.jpg"],
            "variants": [
                {"id": "gid://shopify/ProductVariant/53682769297624",
                 "number": "53682769297624", "title": "Default Title",
                 "available": True, "price": 305.0, "price_text": "$305.00"},
                {"id": "gid://shopify/ProductVariant/53682769297625",
                 "number": "53682769297625", "title": "Lot of 5",
                 "available": False, "price": 195.0, "price_text": "$195.00"},
            ],
            "price": 305.0,
            "price_text": "From $305.00",
        }

    def test_shopify_store_products_shape_and_checkout_url(self):
        node = {
            "id": "gid://shopify/Product/1", "title": "Booster Pack",
            "handle": "booster-pack", "description": "Ten cards.",
            "availableForSale": True, "onlineStoreUrl": "",
            "featuredImage": {"url": "https://cdn.shopify.com/pack.png"},
            "images": {"nodes": [{"url": "https://cdn.shopify.com/pack.png"}]},
            "priceRange": {"minVariantPrice": {"amount": "14.25", "currencyCode": "USD"}},
            "variants": {"nodes": [
                {"id": "gid://shopify/ProductVariant/111", "title": "Single Pack",
                 "availableForSale": True, "quantityAvailable": 7,
                 "price": {"amount": "14.25", "currencyCode": "USD"}},
                {"id": "gid://shopify/ProductVariant/222", "title": "Lot of 5",
                 "availableForSale": False,
                 "price": {"amount": "72.0", "currencyCode": "USD"}},
                {"id": "not-a-variant", "title": "Bad", "availableForSale": True},
            ]},
        }
        product = shopify_store._product(node)
        self.assertEqual(product["title"], "Booster Pack")
        self.assertEqual(product["url"],
                         "https://thecardgrader.myshopify.com/products/booster-pack")
        self.assertEqual(product["price_text"], "From $14.25")
        self.assertTrue(product["available"])
        self.assertEqual(len(product["variants"]), 2)
        self.assertEqual(product["variants"][0]["number"], "111")
        self.assertEqual(product["variants"][0]["price_text"], "$14.25")
        self.assertEqual(product["variants"][0]["quantity"], 7)
        self.assertFalse(product["variants"][1]["available"])
        self.assertIsNone(product["variants"][1]["quantity"])

        env = {"SHOPIFY_STOREFRONT_TOKEN": "tok"}
        # A token without the stock scope falls back to the basic query and
        # keeps working; the stock count is then None (unknown).
        denied = shopify_store.ShopifyError(
            "Access denied for quantityAvailable field. Required access: "
            "`unauthenticated_read_product_inventory` access scope.")
        empty = {"data": {"products": {"nodes": [node]}}}
        with unittest.mock.patch.dict(os.environ, env), \
                unittest.mock.patch.object(shopify_store, "_post",
                                           side_effect=[denied, empty]) as post:
            rows = shopify_store.products()
        self.assertEqual(post.call_count, 2)
        self.assertIn("quantityAvailable", post.call_args_list[0][0][0]["query"])
        self.assertNotIn("quantityAvailable", post.call_args_list[1][0][0]["query"])
        self.assertEqual(rows[0]["variants"][0]["quantity"], 7)
        # The refusal is remembered for this token, so the next call uses the
        # basic query at once.
        with unittest.mock.patch.dict(os.environ, env), \
                unittest.mock.patch.object(shopify_store, "_post",
                                           return_value=empty) as post:
            shopify_store.products()
        self.assertEqual(post.call_count, 1)
        self.assertNotIn("quantityAvailable", post.call_args[0][0]["query"])

        # variant_stock reads one variant's stock and count.
        stock_data = {"data": {"node": {
            "id": "gid://shopify/ProductVariant/111", "title": "Single Pack",
            "availableForSale": True, "quantityAvailable": 7}}}
        with unittest.mock.patch.dict(os.environ, env), \
                unittest.mock.patch.object(shopify_store, "_post",
                                           return_value=stock_data) as post:
            stock = shopify_store.variant_stock("gid://shopify/ProductVariant/111")
        self.assertEqual(stock["available"], True)
        self.assertEqual(stock["quantity"], 7)
        self.assertEqual(post.call_args[0][0]["variables"],
                         {"id": "gid://shopify/ProductVariant/111"})
        with unittest.mock.patch.dict(os.environ, env), \
                unittest.mock.patch.object(shopify_store, "_post",
                                           return_value={"data": {"node": None}}):
            self.assertIsNone(shopify_store.variant_stock(
                "gid://shopify/ProductVariant/111"))

        # When the storefront token has no stock field, use the Admin count.
        admin_env = {"SHOPIFY_STOREFRONT_TOKEN": "tok",
                     "SHOPIFY_ADMIN_TOKEN": "shpat_test"}
        no_count = {"data": {"node": {
            "id": "gid://shopify/ProductVariant/111", "title": "Single Pack",
            "availableForSale": True, "quantityAvailable": None}}}
        with unittest.mock.patch.dict(os.environ, admin_env), \
                unittest.mock.patch.object(shopify_store, "_post",
                                           return_value=no_count), \
                unittest.mock.patch.object(shopify_store, "variant_inventory",
                                           return_value={
                                               "gid://shopify/ProductVariant/111": 5}):
            stock = shopify_store.variant_stock("gid://shopify/ProductVariant/111")
        self.assertEqual(stock["quantity"], 5)

        env = {"SHOPIFY_STOREFRONT_TOKEN": "tok"}
        with unittest.mock.patch.dict(os.environ, env), \
                unittest.mock.patch.object(shopify_store, "_post",
                                           return_value={"data": {"products": {"nodes": [node]}}}) as post:
            rows = shopify_store.products()
        self.assertEqual([row["title"] for row in rows], ["Booster Pack"])
        self.assertEqual(post.call_args[0][0]["variables"], {"first": 48})

        # More than one page of products is read, so the store count includes all.
        node2 = dict(node, id="gid://shopify/Product/2", title="Second Pack")
        pages = [
            {"data": {"products": {"pageInfo": {"hasNextPage": True, "endCursor": "CUR1"},
                                      "nodes": [node]}}},
            {"data": {"products": {"pageInfo": {"hasNextPage": False, "endCursor": ""},
                                      "nodes": [node2]}}},
        ]
        with unittest.mock.patch.dict(os.environ, env), \
                unittest.mock.patch.object(shopify_store, "_post",
                                           side_effect=pages) as post:
            rows = shopify_store.products()
        self.assertEqual([row["title"] for row in rows], ["Booster Pack", "Second Pack"])
        self.assertEqual(post.call_args_list[1][0][0]["variables"],
                         {"first": 48, "after": "CUR1"})

        with unittest.mock.patch.dict(os.environ, env), \
                unittest.mock.patch.object(shopify_store, "_post", return_value={"data": {"cartCreate": {
                    "cart": {"checkoutUrl": "https://thecardgrader.myshopify.com/cart/c/abc"},
                    "userErrors": []}}}) as post:
            url = shopify_store.checkout_url("gid://shopify/ProductVariant/111")
        self.assertEqual(url, "https://thecardgrader.myshopify.com/cart/c/abc")
        self.assertEqual(post.call_args[0][0]["variables"]["lines"],
                         [{"merchandiseId": "gid://shopify/ProductVariant/111", "quantity": 1}])
        with unittest.mock.patch.dict(os.environ, env), \
                unittest.mock.patch.object(shopify_store, "_post", return_value={"data": {"cartCreate": {
                    "cart": {"checkoutUrl": "https://thecardgrader.myshopify.com/cart/c/abc"},
                    "userErrors": []}}}) as post:
            shopify_store.checkout_url("gid://shopify/ProductVariant/111", 25)
        self.assertEqual(post.call_args[0][0]["variables"]["lines"],
                         [{"merchandiseId": "gid://shopify/ProductVariant/111", "quantity": 25}])
        with self.assertRaises(shopify_store.ShopifyError):
            shopify_store.checkout_url("gid://shopify/Product/1")

    def test_shopify_store_section_and_buy_route(self):
        anon = self.client_for()
        env = {"SHOPIFY_STOREFRONT_TOKEN": "tok"}
        with unittest.mock.patch.dict(os.environ, env), \
                unittest.mock.patch.object(web.shopify_store, "products",
                                           return_value=[self._store_product()]):
            html = anon.get("/cgstore").get_data(as_text=True)
            self.assertIn("More items from the CG Store", html)
            self.assertIn("Framed Frank Thomas Jersey", html)
            self.assertIn("$305.00", html)
            self.assertIn("https://cdn.shopify.com/frank.jpg", html)
            section = html.split('id="shopify-store"', 1)[1].split("</section>", 1)[0]
            self.assertIn("Locked until the pass is paid", section)
            self.assertIn("Sign in and join, then pay $10", section)
            for text in ('href="/cgstore/store/buy/', 'href="https://thecardgrader.myshopify.com/products/',
                         'href="/login', 'href="/pay'):
                self.assertNotIn(text, section)
            self.assertIn("Lot of 5", section)
            self.assertIn("Sold out", section)
            res = anon.get("/cgstore/store/buy/53682769297624")
            self.assertEqual(res.status_code, 302)
            self.assertEqual(res.headers["Location"], "/login?next=/cgstore")

            bob = self.client_for(self.bob)
            html = bob.get("/cgstore").get_data(as_text=True)
            section = html.split('id="shopify-store"', 1)[1].split("</section>", 1)[0]
            self.assertIn("Locked until the pass is paid", section)
            self.assertIn("Pay $10 for 30 days to unlock", section)
            for text in ('href="/cgstore/store/buy/', 'href="https://thecardgrader.myshopify.com/products/',
                         '<a class="shop-thumb"', 'href="/pay'):
                self.assertNotIn(text, section)
            pass_link = "/paypal/pass?next=cgstore" if web.paypal.configured() else "/pay"
            res = bob.get("/cgstore/store/buy/53682769297624")
            self.assertEqual(res.status_code, 302)
            self.assertEqual(res.headers["Location"], pass_link)

            sellers.mark_paid_key(self.bob_key)
            html = bob.get("/cgstore").get_data(as_text=True)
            section = html.split('id="shopify-store"', 1)[1].split("</section>", 1)[0]
            self.assertIn("shop-store-buy", section)
            self.assertIn('href="/cgstore/store/buy/53682769297624"', section)
            self.assertNotIn('href="https://thecardgrader.myshopify.com/products/', section)
            self.assertNotIn("Locked until the pass is paid", section)
            self.assertNotIn("unlock the product links", section)
            res = bob.get("/cgstore/store/buy/nope")
            self.assertEqual(res.status_code, 404)
            stock = {"id": "gid://shopify/ProductVariant/53682769297624",
                     "title": "Default Title", "available": True, "quantity": None}
            with unittest.mock.patch.object(
                    web.shopify_store, "variant_stock", return_value=stock), \
                    unittest.mock.patch.object(
                        web.shopify_store, "checkout_url",
                        return_value="https://thecardgrader.myshopify.com/cart/c/abc") as checkout:
                res = bob.get("/cgstore/store/buy/53682769297624?qty=25")
            self.assertEqual(res.status_code, 302)
            self.assertEqual(res.headers["Location"],
                             "https://thecardgrader.myshopify.com/cart/c/abc")
            # Unknown stock is not cut to 10; Shopify checks the real stock
            # when the checkout starts.
            checkout.assert_called_once_with(
                "gid://shopify/ProductVariant/53682769297624", 25)
            with unittest.mock.patch.object(
                    web.shopify_store, "variant_stock", return_value=stock), \
                    unittest.mock.patch.object(
                        web.shopify_store, "checkout_url",
                        side_effect=shopify_store.ShopifyError("down")):
                res = bob.get("/cgstore/store/buy/53682769297624")
            self.assertEqual(res.status_code, 302)
            self.assertEqual(res.headers["Location"], "/cgstore?store=error#shopify-store")
            html = bob.get("/cgstore?store=error").get_data(as_text=True)
            self.assertIn("The CG Store checkout could not start", html)

        # With no token the section stays hidden and no store call is made.
        with unittest.mock.patch.dict(os.environ, {"SHOPIFY_STOREFRONT_TOKEN": ""}), \
                unittest.mock.patch.object(web.shopify_store, "products") as products:
            html = anon.get("/cgstore").get_data(as_text=True)
        products.assert_not_called()
        self.assertNotIn("More items from the CG Store", html)
        self.assertNotIn("shop-store", html)


    def test_shopify_store_stock_count_and_quantity_limit(self):
        anon = self.client_for()
        product = self._store_product()
        product["variants"][0]["quantity"] = 5
        env = {"SHOPIFY_STOREFRONT_TOKEN": "tok"}
        with unittest.mock.patch.dict(os.environ, env), \
                unittest.mock.patch.object(web.shopify_store, "products",
                                           return_value=[product]):
            html = anon.get("/cgstore").get_data(as_text=True)
        section = html.split('id="shopify-store"', 1)[1].split("</section>", 1)[0]
        self.assertIn("5 available", section)
        self.assertIn("Sign in and join", section)

        # With stock known and the pass paid, the member can pick 1 to 5.
        sellers.mark_paid_key(self.bob_key)
        bob = self.client_for(self.bob)
        with unittest.mock.patch.dict(os.environ, env), \
                unittest.mock.patch.object(web.shopify_store, "products",
                                           return_value=[product]):
            html = bob.get("/cgstore").get_data(as_text=True)
        section = html.split('id="shopify-store"', 1)[1].split("</section>", 1)[0]
        self.assertIn('action="/cgstore/store/buy/53682769297624"', section)
        self.assertIn('name="qty"', section)
        self.assertIn('max="5"', section)
        # The sold-out variant stays sold out and has no quantity form.
        self.assertNotIn('action="/cgstore/store/buy/53682769297625"', section)

        # Buy with a count above the stock is cut to the stock count.
        stock = {"id": "gid://shopify/ProductVariant/53682769297624",
                 "title": "Default Title", "available": True, "quantity": 5}
        with unittest.mock.patch.dict(os.environ, env), \
                unittest.mock.patch.object(web.shopify_store, "variant_stock",
                                           return_value=stock), \
                unittest.mock.patch.object(
                    web.shopify_store, "checkout_url",
                    return_value="https://thecardgrader.myshopify.com/cart/c/abc") as checkout:
            res = bob.get("/cgstore/store/buy/53682769297624?qty=9")
        self.assertEqual(res.status_code, 302)
        checkout.assert_called_once_with(
            "gid://shopify/ProductVariant/53682769297624", 5)

        with unittest.mock.patch.dict(os.environ, env), \
                unittest.mock.patch.object(web.shopify_store, "variant_stock",
                                           return_value=stock), \
                unittest.mock.patch.object(
                    web.shopify_store, "checkout_url",
                    return_value="https://thecardgrader.myshopify.com/cart/c/abc") as checkout:
            bob.get("/cgstore/store/buy/53682769297624?qty=3")
        checkout.assert_called_once_with(
            "gid://shopify/ProductVariant/53682769297624", 3)

        # A bad count becomes 1, and a zero count becomes 1 too.
        with unittest.mock.patch.dict(os.environ, env), \
                unittest.mock.patch.object(web.shopify_store, "variant_stock",
                                           return_value=stock), \
                unittest.mock.patch.object(
                    web.shopify_store, "checkout_url",
                    return_value="https://thecardgrader.myshopify.com/cart/c/abc") as checkout:
            bob.get("/cgstore/store/buy/53682769297624?qty=abc")
            bob.get("/cgstore/store/buy/53682769297624?qty=0")
        self.assertEqual([call[0][1] for call in checkout.call_args_list], [1, 1])

        # A sold-out variant sends the buyer back to the shop with a note.
        sold_out = dict(stock, available=False, quantity=0)
        with unittest.mock.patch.dict(os.environ, env), \
                unittest.mock.patch.object(web.shopify_store, "variant_stock",
                                           return_value=sold_out), \
                unittest.mock.patch.object(web.shopify_store, "checkout_url") as checkout:
            res = bob.get("/cgstore/store/buy/53682769297624?qty=2")
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"],
                         "/cgstore?store=soldout#shopify-store")
        checkout.assert_not_called()
        with unittest.mock.patch.dict(os.environ, env), \
                unittest.mock.patch.object(web.shopify_store, "products",
                                           return_value=[product]):
            html = bob.get("/cgstore?store=soldout").get_data(as_text=True)
        self.assertIn("That item is sold out", html)

        # An unknown variant number gives the store error note.
        with unittest.mock.patch.dict(os.environ, env), \
                unittest.mock.patch.object(web.shopify_store, "variant_stock",
                                           return_value=None), \
                unittest.mock.patch.object(web.shopify_store, "checkout_url") as checkout:
            res = bob.get("/cgstore/store/buy/53682769297624?qty=2")
        self.assertEqual(res.headers["Location"],
                         "/cgstore?store=error#shopify-store")
        checkout.assert_not_called()

    def test_shopify_store_cart_for_several_items(self):
        product = self._store_product()
        product["variants"][0]["quantity"] = 5
        env = {"SHOPIFY_STOREFRONT_TOKEN": "tok"}
        with unittest.mock.patch.dict(os.environ, env), \
                unittest.mock.patch.object(shopify_store, "_post", return_value={"data": {"cartCreate": {
                    "cart": {"checkoutUrl": "https://thecardgrader.myshopify.com/cart/c/multi"},
                    "userErrors": []}}}) as post:
            url = shopify_store.checkout_lines([
                {"merchandiseId": "gid://shopify/ProductVariant/111", "quantity": 3},
                {"merchandiseId": "gid://shopify/ProductVariant/222", "quantity": 2},
                {"merchandiseId": "bad", "quantity": 1}])
        self.assertEqual(url, "https://thecardgrader.myshopify.com/cart/c/multi")
        self.assertEqual(post.call_args[0][0]["variables"]["lines"], [
            {"merchandiseId": "gid://shopify/ProductVariant/111", "quantity": 3},
            {"merchandiseId": "gid://shopify/ProductVariant/222", "quantity": 2}])
        with self.assertRaises(shopify_store.ShopifyError):
            shopify_store.checkout_lines([])

        anon = self.client_for()
        res = anon.get("/cgstore/store/cart?line=53682769297624:2")
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], "/login?next=/cgstore")
        bob = self.client_for(self.bob)
        pass_link = "/paypal/pass?next=cgstore" if web.paypal.configured() else "/pay"
        res = bob.get("/cgstore/store/cart?line=53682769297624:2")
        self.assertEqual(res.headers["Location"], pass_link)

        # Paid member: two variants go into one Shopify checkout, cut to stock.
        sellers.mark_paid_key(self.bob_key)
        stocks = {
            "gid://shopify/ProductVariant/53682769297624": {
                "id": "gid://shopify/ProductVariant/53682769297624",
                "title": "Default Title", "available": True, "quantity": 5},
            "gid://shopify/ProductVariant/53682769297625": {
                "id": "gid://shopify/ProductVariant/53682769297625",
                "title": "Lot of 5", "available": True, "quantity": 4},
        }
        with unittest.mock.patch.dict(os.environ, env), \
                unittest.mock.patch.object(web.shopify_store, "variant_stock",
                                           side_effect=lambda vid: stocks.get(vid)), \
                unittest.mock.patch.object(
                    shopify_store, "checkout_lines",
                    return_value="https://thecardgrader.myshopify.com/cart/c/multi") as checkout:
            res = bob.get("/cgstore/store/cart?line=53682769297624:9"
                          "&line=53682769297625:2&line=53682769297625:3&line=bad")
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"],
                         "https://thecardgrader.myshopify.com/cart/c/multi")
        checkout.assert_called_once_with([
            {"merchandiseId": "gid://shopify/ProductVariant/53682769297624", "quantity": 5},
            {"merchandiseId": "gid://shopify/ProductVariant/53682769297625", "quantity": 2}])

        # Sold-out or unknown lines are left out; no lines gives a shop note.
        sold = dict(stocks["gid://shopify/ProductVariant/53682769297624"],
                    available=False, quantity=0)
        with unittest.mock.patch.dict(os.environ, env), \
                unittest.mock.patch.object(web.shopify_store, "variant_stock",
                                           return_value=sold), \
                unittest.mock.patch.object(shopify_store, "checkout_lines") as checkout:
            res = bob.get("/cgstore/store/cart?line=53682769297624:2")
        self.assertEqual(res.headers["Location"], "/cgstore?store=soldout#shopify-store")
        checkout.assert_not_called()
        with unittest.mock.patch.dict(os.environ, env), \
                unittest.mock.patch.object(web.shopify_store, "variant_stock",
                                           return_value=stocks["gid://shopify/ProductVariant/53682769297624"]), \
                unittest.mock.patch.object(
                    shopify_store, "checkout_lines",
                    side_effect=shopify_store.ShopifyError("down")):
            res = bob.get("/cgstore/store/cart?line=53682769297624:2")
        self.assertEqual(res.headers["Location"], "/cgstore?store=error#shopify-store")

        # Paid members see Add to cart buttons on the shop items.
        with unittest.mock.patch.dict(os.environ, env), \
                unittest.mock.patch.object(web.shopify_store, "products",
                                           return_value=[product]):
            html = bob.get("/cgstore").get_data(as_text=True)
        section = html.split('id="shopify-store"', 1)[1].split("</section>", 1)[0]
        self.assertIn("data-add-store", section)
        self.assertIn('data-number="53682769297624"', section)
        self.assertIn("Add to cart", section)
        self.assertIn("data-store-checkout", html)
        with unittest.mock.patch.dict(os.environ, env), \
                unittest.mock.patch.object(web.shopify_store, "products",
                                           return_value=[product]):
            anon_html = anon.get("/cgstore").get_data(as_text=True)
        anon_section = anon_html.split('id="shopify-store"', 1)[1].split("</section>", 1)[0]
        self.assertNotIn("data-add-store", anon_section)

    def test_shop_search_filters_shopify_store_products_too(self):
        anon = self.client_for()
        product = self._store_product()
        other = dict(product, id="gid://shopify/Product/2",
                     title="Booster Pack", handle="booster-pack",
                     description="Ten cards.",
                     variants=[{"id": "gid://shopify/ProductVariant/111",
                                "number": "111", "title": "Single Pack",
                                "available": True, "price": 14.25,
                                "price_text": "$14.25"}],
                     price=14.25, price_text="$14.25")
        env = {"SHOPIFY_STOREFRONT_TOKEN": "tok"}
        with unittest.mock.patch.dict(os.environ, env), \
                unittest.mock.patch.object(web.shopify_store, "products",
                                           return_value=[product, other]):
            html = anon.get("/cgstore?q=frank").get_data(as_text=True)
            section = html.split('id="shopify-store"', 1)[1].split("</section>", 1)[0]
            self.assertIn("Framed Frank Thomas Jersey", section)
            self.assertNotIn("Booster Pack", section)
            self.assertIn("Showing <b>1</b> of <b>2</b> CG Store items", section)

            html = anon.get("/cgstore?q=lot+of+5").get_data(as_text=True)
            section = html.split('id="shopify-store"', 1)[1].split("</section>", 1)[0]
            self.assertIn("Framed Frank Thomas Jersey", section)
            self.assertNotIn("Booster Pack", section)

            html = anon.get("/cgstore?q=zzzz").get_data(as_text=True)
            section = html.split('id="shopify-store"', 1)[1].split("</section>", 1)[0]
            self.assertNotIn("Framed Frank Thomas Jersey", section)
            self.assertIn("No CG Store items match these filters", section)

            html = anon.get("/cgstore").get_data(as_text=True)
            section = html.split('id="shopify-store"', 1)[1].split("</section>", 1)[0]
            self.assertIn("Framed Frank Thomas Jersey", section)
            self.assertIn("Booster Pack", section)
            self.assertNotIn("shop-store-summary", section)

            # The game filter and sort order also work on the shop items.
            html = anon.get("/cgstore?game=sports").get_data(as_text=True)
            section = html.split('id="shopify-store"', 1)[1].split("</section>", 1)[0]
            self.assertIn("Framed Frank Thomas Jersey", section)
            self.assertNotIn("Booster Pack", section)
            self.assertIn("Showing <b>1</b> of <b>2</b> CG Store items", section)

            html = anon.get("/cgstore?game=pokemon").get_data(as_text=True)
            section = html.split('id="shopify-store"', 1)[1].split("</section>", 1)[0]
            self.assertNotIn("Framed Frank Thomas Jersey", section)
            self.assertNotIn("Booster Pack", section)
            self.assertIn("No CG Store items match these filters", section)

            html = anon.get("/cgstore?sort=price_low").get_data(as_text=True)
            section = html.split('id="shopify-store"', 1)[1].split("</section>", 1)[0]
            self.assertLess(section.index("Booster Pack"),
                            section.index("Framed Frank Thomas Jersey"))
            html = anon.get("/cgstore?sort=price_high").get_data(as_text=True)
            section = html.split('id="shopify-store"', 1)[1].split("</section>", 1)[0]
            self.assertLess(section.index("Framed Frank Thomas Jersey"),
                            section.index("Booster Pack"))

        # Game words in the title give the game; unknown items match no game.
        self.assertEqual(web._shopify_product_game(
            {"title": "Graded 2026 Pokemon Mega Charizard ex PSA 10"}), "pokemon")
        self.assertEqual(web._shopify_product_game(
            {"title": "Graded 1989 Topps Ken Griffey Jr. Baseball Card"}), "sports")
        self.assertEqual(web._shopify_product_game(
            {"title": "Magic: The Gathering Booster Pack"}), "magic")
        self.assertEqual(web._shopify_product_game(
            {"title": "One Piece Card Game Booster Box"}), "onepiece")
        self.assertEqual(web._shopify_product_game(
            {"title": "Penny Sleeves (100-Pack)", "product_type": "Supplies"}), "")

    def test_shopify_store_images_are_downloaded_and_served_locally(self):
        url = "https://cdn.shopify.com/frank.jpg"
        other = "https://cdn.shopify.com/pack.png"
        self.assertFalse(shopify_store.image_ok("http://cdn.shopify.com/frank.jpg"))
        self.assertFalse(shopify_store.image_ok("https://example.com/frank.jpg"))
        self.assertEqual(shopify_store.download_image("https://example.com/frank.jpg"), "failed")
        from PIL import Image
        img_buf = io.BytesIO()
        Image.new("RGB", (12, 12), (20, 40, 60)).save(img_buf, "PNG")
        png = img_buf.getvalue()
        with unittest.mock.patch.object(
                shopify_store, "_fetch_image", return_value=png) as fetch:
            result = shopify_store.sync_images([{"images": [url, other, url]}])
        self.assertEqual(result, {"products": 1, "images": 2,
                                  "downloaded": 2, "cached": 0, "failed": 0})
        self.assertEqual(fetch.call_count, 2)
        name = shopify_store.image_name(url)
        self.assertEqual(name[-5:], ".webp")
        self.assertTrue(shopify_store.local_image_path(url).is_file())
        self.assertEqual(shopify_store.local_image_path(url).read_bytes()[:4], b"RIFF")
        self.assertEqual(shopify_store.image_url(url), "/cgstore/img/" + name)

        # A saved image is not downloaded again unless --refresh is asked.
        with unittest.mock.patch.object(shopify_store, "_fetch_image") as fetch:
            result = shopify_store.sync_images([{"images": [url, other]}])
        fetch.assert_not_called()
        self.assertEqual(result["cached"], 2)
        with unittest.mock.patch.object(
                shopify_store, "_fetch_image", return_value=png):
            result = shopify_store.sync_images([{"images": [url]}], force=True)
        self.assertEqual(result["downloaded"], 1)
        saved_bytes = shopify_store.local_image_path(url).read_bytes()

        # A product from the API uses the local picture when it was saved.
        node = {
            "id": "gid://shopify/Product/1", "title": "Framed Frank Thomas Jersey",
            "handle": "frank-thomas-jersey", "description": "Framed jersey.",
            "availableForSale": True,
            "onlineStoreUrl": "https://thecardgrader.myshopify.com/products/frank-thomas-jersey",
            "featuredImage": {"url": url},
            "images": {"nodes": [{"url": url}]},
            "priceRange": {"minVariantPrice": {"amount": "305.00", "currencyCode": "USD"}},
            "variants": {"nodes": [
                {"id": "gid://shopify/ProductVariant/53682769297624",
                 "title": "Default Title", "availableForSale": True,
                 "price": {"amount": "305.00", "currencyCode": "USD"}}]},
        }
        product = shopify_store._product(node)
        self.assertEqual(product["image"], "/cgstore/img/" + name)

        # The image route serves the saved file, and nothing else.
        anon = self.client_for()
        res = anon.get("/cgstore/img/" + name)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data, saved_bytes)
        self.assertEqual(res.mimetype, "image/webp")
        res.close()
        self.assertEqual(anon.get("/cgstore/img/not-a-name.txt").status_code, 404)
        self.assertEqual(anon.get("/cgstore/img/" + "0" * 16 + ".jpg").status_code, 404)

        # The shop page shows the local picture address, not the Shopify CDN one.
        with unittest.mock.patch.dict(os.environ, {"SHOPIFY_STOREFRONT_TOKEN": "tok"}), \
                unittest.mock.patch.object(web.shopify_store, "products",
                                           return_value=[product]):
            html = anon.get("/cgstore").get_data(as_text=True)
        self.assertIn('src="/cgstore/img/' + name + '"', html)
        self.assertNotIn('src="' + url + '"', html)


    def test_site_owner_shop_card_and_checkout_show_pay_later(self):
        owner = {"id": "owner-id", "email": "baboonxiv@gmail.com", "name": "Owner"}
        profiles.save_profile(owner)
        owner_key = profiles.key(owner["id"])
        card, _front, _back = self.add_card(owner, "Site Card", "300", "sports", "300.00")
        bob = self.client_for(self.bob)
        sellers.mark_paid_key(self.bob_key)
        env = {
            "PAYPAL_ENV": "live", "PAYPAL_API_BASE": "",
            "PAYPAL_CLIENT_ID": "test-client-id", "CARDER_PAYPAL_CLIENT_ID": "",
            "PAYPAL_CLIENT_SECRET": "test-client-secret", "CARDER_PAYPAL_CLIENT_SECRET": "",
            "PAYPAL_PARTNER_BN_CODE": "",
        }
        card_url = "/trade/card/%s/%s" % (owner_key, card["id"])
        old_card_url = "/cgstore/card/%s/%s" % (owner_key, card["id"])
        checkout_url = "/cgstore/checkout?item=%s:%s" % (owner_key, card["id"])
        with unittest.mock.patch.dict(os.environ, env), \
                unittest.mock.patch.object(web.paypal, "marketplace_ready", return_value=False):
            res = bob.get(old_card_url)
            self.assertEqual(res.status_code, 301)
            self.assertEqual(res.headers["Location"], card_url)
            html = bob.get(card_url).get_data(as_text=True)
            self.assertIn('id="paylater-card-button"', html)
            self.assertIn('id="paypal-card-message"', html)
            self.assertIn("/sdk/js?", html)
            self.assertIn("client-id=test-client-id", html)
            self.assertIn("enable-funding=paylater", html)
            self.assertIn("paypal-bnpl.js", html)
            self.assertIn("make-offer-form", html)
            self.assertIn("Make offer", html)
            self.assertIn("/pay/card/%s/%s" % (owner_key, card["id"]), html)
            self.assertNotIn("Card payments are not active yet", html)
            self.assertNotIn("test-client-secret", html)
            html = bob.get(checkout_url).get_data(as_text=True)
            self.assertIn('id="paylater-checkout-button-1"', html)
            self.assertIn('id="credit-card-checkout-button-1"', html)
            self.assertIn('id="paypal-checkout-message-1"', html)
            self.assertIn('id="checkout-card-1-details"', html)
            self.assertIn('id="checkout-card-1-form"', html)
            self.assertIn("mountCardFields", html)
            self.assertIn("credit or debit card", html)
            self.assertIn("PayPal handles the payment", html)
            self.assertIn("/pay/card/%s/%s" % (owner_key, card["id"]), html)
            self.assertIn("/sdk/js?", html)
            self.assertIn("enable-funding=paylater", html)
        # A non-owner card still shows the direct-pay fallback on CG Store checkout.
        with unittest.mock.patch.dict(os.environ, env), \
                unittest.mock.patch.object(web.paypal, "marketplace_ready", return_value=False):
            alice_card, _, _ = self.add_card(self.alice, "Other Card", "50", "sports", "50.00")
            profiles.set_paypal_email(self.alice, "alice-pay@example.com")
            html = bob.get("/cgstore/checkout?item=%s:%s" % (
                self.alice_key, alice_card["id"])).get_data(as_text=True)
            self.assertNotIn("paylater-checkout-button", html)
            self.assertIn("Card payments are not active yet", html)


if __name__ == "__main__":
    unittest.main()
