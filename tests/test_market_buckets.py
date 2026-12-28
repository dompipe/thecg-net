"""Landing page, search/grade buckets and buy/sell page requests."""

from __future__ import annotations

import os
import re
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as web  # noqa: E402
from grader import accounts, agreements, market_buckets, profiles, sellers, wanted  # noqa: E402

ALICE = {"id": "alice-id", "email": "alice@example.com", "name": "Alice"}
BOB = {"id": "bob-id", "email": "bob@example.com", "name": "Bob"}
BASE = 1700000000.0


class MarketBucketsTest(unittest.TestCase):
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

    def add_card(self, user, name="Michael Jordan", *, for_sale=False, price=None,
                 set_name="1986-87 Fleer", number="57", year="1986-87", grade=9.5):
        payload = {
            "game": "sports", "set": set_name, "number": number, "name": name,
            "year": year, "scale": "bgs", "grade": grade, "side": "front",
            "subgrades": {"centering": 9.5, "corners": 9.0, "edges": 9.0,
                          "surface": 9.0},
            "price": price, "photo": "",
        }
        accounts.add(user["id"], dict(payload, side="back"), side="back")
        front = accounts.add(user["id"], payload, side="front")[0]
        if for_sale:
            accounts.set_for_sale(user["id"], front["id"], True)
        return next(row for row in accounts.read(user["id"])
                    if row["id"] == front["id"])

    def make_wanted(self, user_key, name, number, year, set_name, min_grade=None):
        added, row = wanted.add(user_key, {
            "name": name, "number": number, "year": year, "set": set_name,
            "game": "sports",
        }, min_grade=min_grade)
        self.assertTrue(added)
        return row

    def test_top_searches_merges_duplicate_card_queries(self):
        for query, times in (("Kareem Abdul-Jabbar #1 1986-87", 3),
                             ("Kareem Abdul-Jabbar 1", 2),
                             ("Kareem Abdul-Jabbar", 1)):
            for n in range(times):
                market_buckets.record_search(query, now=BASE + n)
        top = market_buckets.top_searches()
        self.assertEqual(len(top), 1)
        self.assertEqual(top[0]["text"], "Kareem Abdul-Jabbar")
        self.assertEqual(top[0]["count"], 6)
        self.assertEqual(top[0]["url"], "/search?q=Kareem+Abdul-Jabbar")

    def test_search_and_grade_buckets_count_queries_and_grade_bands(self):
        self.assertTrue(market_buckets.record_search("Michael Jordan", 9.5, None, now=BASE))
        self.assertTrue(market_buckets.record_search("  michael   jordan ", 9.5, None, now=BASE + 1))
        self.assertTrue(market_buckets.record_search("Michael Jordan", None, now=BASE + 2))
        self.assertFalse(market_buckets.record_search("", now=BASE))
        self.assertFalse(market_buckets.record_search("x", now=BASE))
        self.assertTrue(market_buckets.record_search("Kobe Bryant", 7.0, None, now=BASE))
        data = market_buckets.load()
        bucket = data["searches"]["michael jordan"]
        self.assertEqual(bucket["count"], 3)
        self.assertEqual(bucket["grades"], {"9.5-10": 2, "any": 1})
        self.assertEqual(data["searches"]["kobe bryant"]["grades"], {"7-8": 1})
        self.assertEqual(market_buckets.grade_band(9.5), "9.5-10")
        self.assertEqual(market_buckets.grade_band(8.5), "8.5-9")
        self.assertEqual(market_buckets.grade_band(7), "7-8")
        self.assertEqual(market_buckets.grade_band(6), "1-6.5")
        self.assertEqual(market_buckets.grade_band(None), "any")

        card = {"name": "Michael Jordan", "number": "57", "year": "1986-87",
                "set": "1986-87 Fleer", "grade": 9.5}
        self.assertTrue(market_buckets.record_grade(card, now=BASE))
        self.assertTrue(market_buckets.record_grade(dict(card, grade=8.5), now=BASE + 1))
        self.assertFalse(market_buckets.record_grade({}))
        data = market_buckets.load()
        entry = next(iter(data["grades"].values()))
        self.assertEqual(entry["label"], "1986-87 1986-87 Fleer Michael Jordan #57")
        self.assertEqual(entry["count"], 2)
        self.assertEqual(entry["bands"], {"9.5-10": 1, "8.5-9": 1})
        stats = market_buckets.stats()
        self.assertEqual(stats["searches"], 4)
        self.assertEqual(stats["grades"], 2)
        self.assertEqual(stats["search_buckets"], 2)
        self.assertEqual(stats["grade_buckets"], 1)

    def test_search_and_saved_card_pages_fill_the_buckets(self):
        anon = self.client_for()
        res = anon.get("/search?q=Michael+Jordan&min_grade=9.5")
        self.assertEqual(res.status_code, 200)
        searches = market_buckets.load()["searches"]
        self.assertEqual(searches["michael jordan"]["count"], 1)
        self.assertEqual(searches["michael jordan"]["grades"], {"9.5-10": 1})
        # A page 2 request does not count as another search.
        anon.get("/search?q=Michael+Jordan&min_grade=9.5&page=2")
        self.assertEqual(market_buckets.load()["searches"]["michael jordan"]["count"], 1)

        alice = self.client_for(ALICE)
        payload = {
            "side": "front", "scale": "bgs", "grade": 9.5, "photo": "",
            "subgrades": {"centering": 9.5},
            "card": {"game": "sports", "set": "Test Set", "number": "1",
                     "name": "Bucket Card", "year": "2000", "side": "front"},
        }
        with unittest.mock.patch.object(web.card_prices, "start_refresh_for"):
            res = alice.post("/api/list", json=payload)
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        grades = list(market_buckets.load()["grades"].values())
        self.assertEqual(len(grades), 1)
        self.assertIn("Bucket Card", grades[0]["label"])
        self.assertEqual(grades[0]["bands"], {"9.5-10": 1})

    def test_buy_and_sell_requests_come_from_search_grade_and_wanted_buckets(self):
        wanted_row = self.make_wanted(self.bob_key, "Michael Jordan", "57",
                                      "1986-87", "1986-87 Fleer", min_grade=9.5)
        self.assertTrue(market_buckets.record_search("Michael Jordan", 9.5, now=BASE))
        self.assertTrue(market_buckets.record_search("Michael Jordan", 9.5, now=BASE + 1))
        market_buckets.record_grade({"name": "Michael Jordan", "number": "57",
                                     "year": "1986-87", "set": "1986-87 Fleer",
                                     "grade": 9.5}, now=BASE)
        # One search is not enough for a search-only buy request.
        market_buckets.record_search("Rare Rookie", None, now=BASE)
        result = market_buckets.build_requests(None)
        self.assertFalse(any(req["label"] == "Rare Rookie" for req in result["buy"]))
        market_buckets.record_search("Rare Rookie", None, now=BASE + 1)

        result = market_buckets.build_requests(None)
        wanted_buy = next(req for req in result["buy"] if req["tag"] == "wanted")
        self.assertTrue(wanted_buy["title"].startswith("Buy: "))
        self.assertIn("Michael Jordan", wanted_buy["title"])
        self.assertEqual(wanted_buy["url"],
                         "/search?q=Michael+Jordan+%2357+1986-87&min_grade=9.5")
        self.assertIn("2 searches", wanted_buy["reason"])
        self.assertIn("1 member wants this", wanted_buy["reason"])
        self.assertIn("no cards for sale now", wanted_buy["reason"])
        search_buy = next(req for req in result["buy"] if req["label"] == "Rare Rookie")
        self.assertEqual(search_buy["tag"], "search")
        self.assertEqual(search_buy["url"], "/search?q=Rare+Rookie")
        self.assertEqual(search_buy["card_id"], "")

        # Wanted and grade buckets create sell pages even before the user has cards.
        self.assertTrue(any(req["title"].startswith("Sell: ") and req["url"] == "/list"
                            for req in result["sell"]))
        self.assertEqual(wanted_row["min_grade"], 9.5)
        self.assertEqual(result["stats"]["search_buckets"], 2)
        self.assertEqual(result["stats"]["grade_buckets"], 1)

        # The signed-in member's own unlisted card gets a personal sell request.
        self.add_card(ALICE, "Kobe Bryant", set_name="1996-97 Topps Chrome",
                      number="138", year="1996-97", grade=9.5)
        self.make_wanted(self.bob_key, "Kobe Bryant", "138", "1996-97",
                         "1996-97 Topps Chrome", min_grade=9.5)
        market_buckets.record_search("Kobe Bryant", 9.5, now=BASE)
        market_buckets.record_search("Kobe Bryant", 9.5, now=BASE + 1)
        result = market_buckets.build_requests(ALICE)
        own = next(req for req in result["sell"] if req["tag"] == "own")
        self.assertIn("Kobe Bryant", own["title"])
        self.assertIn("BGS 9.5", own["title"])
        self.assertEqual(own["url"], "/list")
        self.assertIn("1 member wants this card", own["reason"])
        self.assertIn("2 searches", own["reason"])
        self.assertIn("your card is not for sale", own["reason"])

    def test_landing_card_uses_cropped_picture(self):
        row = {"detail_url": "/trade/card/a/1", "card": {
            "title": "Card", "photo_url": "/trade/photo/a/photo.jpg",
            "crop_plain_url": "/trade/photo/crop/a/1/plain?v=abc123"}}
        self.assertEqual(web._landing_card(row)["image"],
                         "/trade/photo/crop/a/1/plain?v=abc123")
        row["card"].pop("crop_plain_url")
        self.assertEqual(web._landing_card(row)["image"], "/trade/photo/a/photo.jpg")

    def test_landing_page_shows_sales_deals_wanted_and_brand(self):
        card = self.add_card(ALICE, "Michael Jordan", for_sale=True, price=80.0)
        market_buckets.record_search("Michael Jordan", 9.5, now=BASE)
        market_buckets.record_search("Michael Jordan", 9.5, now=BASE + 1)
        self.make_wanted(self.bob_key, "Kobe Bryant", "138", "1996-97",
                         "1996-97 Topps Chrome", min_grade=9.5)
        sellers.save_sale("ORDER123", {
            "card_id": "sold-1", "title": "1996-97 Topps Chrome Kobe Bryant",
            "buyer_key": self.bob_key, "seller_key": self.alice_key,
            "amount": "150.00", "paid_at": "2026-12-01T10:00:00Z",
        })
        with unittest.mock.patch.object(market_buckets.card_prices, "for_card",
                                        return_value={"price": 100.0,
                                                      "price_text": "$100.00"}):
            anon = self.client_for()
            res = anon.get("/")
            self.assertEqual(res.status_code, 200)
            html = res.get_data(as_text=True)
            self.assertIn("The Card Game", html)
            self.assertIn("Grade your cards. Find your next card.", html)
            self.assertIn("Card Grading and Trading at The CG", html)
            self.assertIn("Explore Card Grading", html)
            self.assertIn("Discover Cards and Collector Listings", html)
            self.assertIn("webmaster@thecg.net", html)
            self.assertIn("+1 810-336-1617", html)
            self.assertIn('href="/grader"', html)
            self.assertIn("Fresh cards for sale", html)
            self.assertIn("Michael Jordan", html)
            self.assertIn("$80.00", html)
            self.assertIn("Deals below market", html)
            self.assertIn("-20%", html)
            self.assertIn("Market $100.00", html)
            self.assertIn("Recent sales", html)
            self.assertIn("1996-97 Topps Chrome Kobe Bryant", html)
            self.assertIn("$150.00", html)
            self.assertIn("2026-12-01", html)
            self.assertIn("Cards people want", html)
            self.assertIn("Kobe Bryant", html)
            self.assertIn("Buy requests from search and grade data", html)
            self.assertIn('href="/requests"', html)
            self.assertIn("Searched for items", html)
            self.assertIn('href="/search?q=Michael+Jordan"', html)
            self.assertRegex(
                html,
                r'<span class="landing-card-price-line">\s*'
                r'<span class="landing-card-price">\$80\.00</span>\s*'
                r'<span class="pill deal">-20%</span>',
            )
            media = re.findall(r'<div class="landing-card-media">(.*?)</div>', html, re.S)
            self.assertTrue(media)
            self.assertFalse(any("pill deal" in part for part in media))
            top = market_buckets.top_searches()
            self.assertEqual(top[0]["text"], "Michael Jordan")
            self.assertEqual(top[0]["count"], 2)
            self.assertEqual(top[0]["url"], "/search?q=Michael+Jordan")

            result = market_buckets.build_requests(None)
            deal = next(req for req in result["buy"] if req["tag"] == "deal")
            self.assertTrue(deal["title"].startswith("Deal: "))
            self.assertEqual(deal["url"], "/trade/card/%s/%s" % (self.alice_key, card["id"]))
            self.assertIn("$80.00 listed", deal["reason"])
            self.assertIn("20% below market price $100.00", deal["reason"])

            # Visitors can open the grader for one free card each day.
            res = anon.get("/grader")
            self.assertEqual(res.status_code, 200)
            self.assertIn("one card free each day with no account",
                          res.get_data(as_text=True))
            res = anon.get("/requests")
            self.assertEqual(res.status_code, 302)
            self.assertEqual(res.headers["Location"], "/login?next=/requests")

            alice = self.client_for(ALICE)
            res = alice.get("/requests")
            self.assertEqual(res.status_code, 200)
            page = res.get_data(as_text=True)
            self.assertIn("Buy and sell requests", page)
            self.assertIn("Deal: ", page)
            self.assertIn("Open buy page", page)
            self.assertIn('href="/list"', page)


if __name__ == "__main__":
    unittest.main()
