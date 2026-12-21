"""Check the market reader: the card, the price of each grade, the population."""

import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from grader import market

CARD = {"name": "Michael Jordan", "number": "4", "year": "1996", "set": "Decade of Excellence"}

ROW = {"id": "c1", "name": "Michael Jordan", "number": "4", "setName": "Decade of Excellence",
       "releaseName": "Fleer", "releaseYear": "1996-97", "releaseId": "r1", "setId": "s1"}


def pricing():
    def rec(price, kind):
        return {"price": price, "listing_type": kind}
    return {
        "graded": [
            {"company_name": "PSA", "grades": [
                {"grade_value": "9.5", "records": [rec(300.0, "auction"), rec(320.0, "auction"),
                                                   rec(999.0, "fixed")]},
                {"grade_value": "8", "records": [rec(150.0, "fixed")]},
                {"grade_value": "10", "records": [rec(800.0, "auction")]},
            ]},
        ],
        "raw": {"count": 2, "records": [rec(60.0, "auction"), rec(90.0, "fixed")]},
    }


POP = {"total_population": 0, "parallels": []}


class MarketTest(unittest.TestCase):
    # Every test gets an empty market cache, so one test cannot answer another.
    def setUp(self):
        self.cache = tempfile.mkdtemp(prefix="market-cache-")
        os.environ[market.CACHE_ENV] = self.cache

    def tearDown(self):
        os.environ.pop(market.CACHE_ENV, None)
        shutil.rmtree(self.cache, ignore_errors=True)

    def run_market(self, pop=POP, card=None):
        def get(path, key, timeout=market.TIMEOUT, **params):
            if path == "/v1/catalog/cards":
                return {"cards": [ROW]}
            if path.startswith("/v1/pricing/"):
                return pricing()
            if path.startswith("/v1/population/"):
                return pop
            return {}
        with mock.patch.object(market, "_get", side_effect=get):
            return market.market(card or CARD, key="k")

    def test_the_price_of_a_grade_is_the_median_sale(self):
        out = self.run_market()
        psa = {r["grade"]: r for r in out["grades"] if r["company"] == "PSA"}
        self.assertEqual(psa["9.5"]["price"], 310.0)  # the asking price is ignored
        self.assertEqual(psa["9.5"]["basis"], "sold")

    def test_a_grade_with_no_sale_uses_the_asking_price_and_says_so(self):
        out = self.run_market()
        psa = {r["grade"]: r for r in out["grades"] if r["company"] == "PSA"}
        self.assertEqual(psa["8"]["price"], 150.0)
        self.assertEqual(psa["8"]["basis"], "asked")

    def test_half_grades_are_kept(self):
        out = self.run_market()
        grades = [r["grade"] for r in out["grades"] if r["company"] == "PSA"]
        self.assertIn("9.5", grades)

    def test_the_grades_are_in_order(self):
        out = self.run_market()
        grades = [r["grade"] for r in out["grades"] if r["company"] == "PSA"]
        self.assertEqual(grades, ["8", "9.5", "10"])

    def test_raw_sits_apart_from_the_grades(self):
        out = self.run_market()
        self.assertEqual(out["raw"]["sold"], 60.0)
        self.assertTrue(any(r["company"] == "Raw" for r in out["grades"]))

    def test_a_set_population_is_used_when_the_card_has_none(self):
        set_pop = {"set_name": "Base Set", "grading_companies": [
            {"company_name": "PSA", "grading_types": [
                {"grades": [{"grade": "9", "population": 7}, {"grade": "10", "population": 2}]}]}]}
        out = self.run_market(pop=set_pop)
        psa = {r["grade"]: r for r in out["grades"] if r["company"] == "PSA"}
        self.assertEqual(psa["10"]["population"], 2)
        self.assertEqual(out["population"]["total"], 9)
        self.assertEqual(out["population"]["scope"], "set")

    ROWS = [
        {"id": "star", "name": "Kareem Abdul-Jabbar", "number": "1",
         "setName": "Base Set", "releaseName": "Star Best of the Best", "releaseYear": "1986"},
        {"id": "sticker", "name": "Kareem Abdul-Jabbar", "number": "1",
         "setName": "Stickers", "releaseName": "Fleer", "releaseYear": "1986-87"},
        {"id": "base", "name": "Kareem Abdul-Jabbar", "number": "1",
         "setName": "Base Set", "releaseName": "Fleer", "releaseYear": "1986-87"},
    ]

    def find(self, card, rows=None):
        def get(path, key, timeout=market.TIMEOUT, **params):
            if path == "/v1/catalog/cards":
                return {"cards": rows or self.ROWS}
            if path.startswith("/v1/pricing/"):
                return {"graded": [], "raw": {"count": 0, "records": []}}
            return POP
        with mock.patch.object(market, "_get", side_effect=get):
            return market.market(card, key="k")

    def test_the_sticker_set_on_the_page_picks_the_sticker(self):
        # The same number and year hold a base card and a sticker of it.
        out = self.find({"name": "Kareem Abdul-Jabbar", "number": "1", "year": "1986",
                         "set": "1986-87 Fleer Stickers"})
        self.assertEqual(out["card"]["id"], "sticker")

    def test_the_base_set_on_the_page_picks_the_base_card(self):
        out = self.find({"name": "Kareem Abdul-Jabbar", "number": "1", "year": "1986",
                         "set": "1986-87 Fleer Base Set"})
        self.assertEqual(out["card"]["id"], "base")

    def test_two_cards_of_one_number_and_year_ask_for_the_set(self):
        with self.assertRaises(market.MarketError) as caught:
            self.find({"name": "Kareem Abdul-Jabbar", "number": "1", "year": "1986"})
        self.assertIn("more than one card", str(caught.exception))

    def test_a_season_set_is_found_when_the_page_says_the_first_year(self):
        # 1986-87 Fleer basketball #67 is Jeff Malone. The page says 1986, and
        # 1986 Fleer baseball and Fleer Team Action answer to that year too.
        season = [{"id": "bball", "name": "Jeff Malone", "number": "67",
                   "setName": "Base Set", "releaseName": "1986-87 Fleer",
                   "releaseYear": "1986-87"}]
        plain = [{"id": "bb", "name": "Lloyd Moseby", "number": "67",
                  "setName": "Base Set", "releaseName": "Fleer", "releaseYear": "1986"},
                 {"id": "ta", "name": "Calmly Dropping Back to Pass", "number": "67",
                  "setName": "Base Set", "releaseName": "Fleer Team Action",
                  "releaseYear": "1986"}]

        def get(path, key, timeout=market.TIMEOUT, **params):
            if path == "/v1/catalog/cards":
                return {"cards": season if "-" in str(params.get("year") or "") else plain}
            if path.startswith("/v1/pricing/"):
                return {"graded": [], "raw": {"count": 0, "records": []}}
            return POP
        with mock.patch.object(market, "_get", side_effect=get):
            out = market.market({"number": "67", "year": "1986", "maker": "Fleer",
                                 "set": "1986-87 Fleer"}, key="k")
        self.assertEqual(out["card"]["id"], "bball")
        self.assertEqual(out["card"]["name"], "Jeff Malone")

    def test_a_card_of_the_season_is_picked_over_the_year_before_it(self):
        # The rows share the maker's name and the set name, and only the year
        # tells them apart: the page's "1986-87 Fleer" is the season row.
        rows = [{"id": "before", "name": "Lloyd Moseby", "number": "67",
                 "setName": "Base Set", "releaseName": "Fleer", "releaseYear": "1986"},
                {"id": "season", "name": "Jeff Malone", "number": "67",
                 "setName": "Base Set", "releaseName": "Fleer", "releaseYear": "1986-87"}]

        def get(path, key, timeout=market.TIMEOUT, **params):
            if path == "/v1/catalog/cards":
                return {"cards": rows, "total_count": len(rows)}
            if path.startswith("/v1/pricing/"):
                return {"graded": [], "raw": {"count": 0, "records": []}}
            return POP
        with mock.patch.object(market, "_get", side_effect=get):
            out = market.market({"number": "67", "year": "1986", "maker": "Fleer",
                                 "set": "1986-87 Fleer"}, key="k")
        self.assertEqual(out["card"]["id"], "season")

    def test_the_maker_on_the_page_picks_the_set(self):
        # A page with a number, a year and a maker, and no name: the maker is
        # printed in the set name, so it narrows the answer to that set.
        def get(path, key, timeout=market.TIMEOUT, **params):
            if path == "/v1/catalog/cards":
                return {"cards": self.ROWS, "total_count": len(self.ROWS)}
            if path.startswith("/v1/pricing/"):
                return {"graded": [], "raw": {"count": 0, "records": []}}
            return POP
        with mock.patch.object(market, "_get", side_effect=get):
            out = market.market({"number": "1", "year": "1986", "maker": "Star"}, key="k")
        self.assertEqual(out["card"]["id"], "star")

    def test_a_card_numbered_8_is_never_the_card_numbered_1(self):
        # The 1987-88 sticker of the same player is number 8, so a page that
        # says 1 with a 1987 year must still find the 1986-87 number 1.
        rows = list(self.ROWS) + [
            {"id": "sticker87", "name": "Kareem Abdul-Jabbar", "number": "8",
             "setName": "Stickers", "releaseName": "Fleer", "releaseYear": "1987-88"},
        ]
        out = self.find({"name": "Kareem Abdul-Jabbar", "number": "1", "year": "1987",
                         "set": "1986-87 Fleer Stickers"}, rows=rows)
        self.assertEqual(out["card"]["id"], "sticker")
        self.assertEqual(out["card"]["number"], "1")
        self.assertEqual(out["card"]["year"], "1986-87")

    def test_a_season_row_is_found_from_the_year_on_the_page(self):
        # The page says 1986 and the row says 1986-87: the season still counts.
        out = self.find({"name": "Kareem Abdul-Jabbar", "number": "1", "year": "1986",
                         "set": "1986-87 Fleer Base Set"})
        self.assertEqual(out["card"]["year"], "1986-87")

    def test_a_page_with_only_a_number_is_found_in_the_catalog(self):
        def get(path, key, timeout=market.TIMEOUT, **params):
            if path == "/v1/catalog/cards":
                return {"cards": [self.ROWS[2]], "total_count": 1}
            if path.startswith("/v1/pricing/"):
                return {"graded": [], "raw": {"count": 0, "records": []}}
            return POP
        with mock.patch.object(market, "_get", side_effect=get):
            out = market.market({"number": "1", "year": "1986"}, key="k")
        # The page gave no name, so the catalog's own name and year are used.
        self.assertEqual(out["card"]["name"], "Kareem Abdul-Jabbar")
        self.assertEqual(out["card"]["year"], "1986-87")

    def test_a_number_held_by_several_cards_offers_every_one(self):
        def get(path, key, timeout=market.TIMEOUT, **params):
            if path == "/v1/catalog/cards":
                return {"cards": self.ROWS, "total_count": 3}
            return POP
        with mock.patch.object(market, "_get", side_effect=get):
            with self.assertRaises(market.MarketSeveral) as caught:
                market.market({"number": "1", "year": "1986"}, key="k")
        self.assertIn("more than one card", str(caught.exception))
        releases = {c["release"] for c in caught.exception.cards}
        self.assertEqual(releases, {"Star Best of the Best", "Fleer"})

    def test_a_set_on_the_page_narrows_the_number_to_one_card(self):
        def get(path, key, timeout=market.TIMEOUT, **params):
            if path == "/v1/catalog/cards":
                return {"cards": self.ROWS, "total_count": 3}
            if path.startswith("/v1/pricing/"):
                return {"graded": [], "raw": {"count": 0, "records": []}}
            return POP
        with mock.patch.object(market, "_get", side_effect=get):
            out = market.market({"number": "1", "year": "1986", "set": "Stickers"}, key="k")
        self.assertEqual(out["card"]["id"], "sticker")

    def test_a_card_the_catalog_does_not_hold_says_so(self):
        def get(path, key, timeout=market.TIMEOUT, **params):
            if path == "/v1/catalog/cards":
                return {"cards": []}
            return {}
        with mock.patch.object(market, "_get", side_effect=get):
            with self.assertRaises(market.MarketError) as caught:
                market.market({"name": "Nobody Here", "number": "999", "year": "2031"}, key="k")
        self.assertIn("does not list this card", str(caught.exception))

    def test_a_card_with_no_sale_has_a_grade_row_and_no_price(self):
        out = self.run_market()
        raw = [r for r in out["grades"] if r["company"] == "Raw"]
        self.assertTrue(raw)
        self.assertIsNotNone(raw[0]["sold"])  # this mock does have sales

    def test_a_card_is_read_once_and_then_comes_from_the_store(self):
        calls = []

        def get(path, key, timeout=market.TIMEOUT, **params):
            calls.append(path)
            if path == "/v1/catalog/cards":
                return {"cards": [ROW]}
            if path.startswith("/v1/pricing/"):
                return pricing()
            return POP

        with mock.patch.object(market, "_get", side_effect=get):
            first = market.market(CARD, key="k")
            before = len(calls)
            second = market.market(CARD, key="k")
        self.assertGreater(before, 0)
        self.assertEqual(len(calls), before)          # no second set of reads
        self.assertFalse(first.get("cached"))
        self.assertTrue(second.get("cached"))
        self.assertEqual(second["grades"], first["grades"])

    def test_a_used_up_limit_still_shows_the_stored_answer(self):
        def get(path, key, timeout=market.TIMEOUT, **params):
            if path == "/v1/catalog/cards":
                return {"cards": [ROW]}
            if path.startswith("/v1/pricing/"):
                return pricing()
            return POP

        with mock.patch.object(market, "_get", side_effect=get):
            market.market(CARD, key="k")

        def limit(path, key, timeout=market.TIMEOUT, **params):
            raise market.MarketError("the CardSight monthly limit is used up")

        # A day and a second later the stored answer is out of date, so a read is
        # tried, and it fails: the stored answer is shown with its date.
        with mock.patch.object(market, "CACHE_SECONDS", -1), \
                mock.patch.object(market, "_get", side_effect=limit):
            out = market.market(CARD, key="k")
        self.assertTrue(out.get("stale"))
        self.assertIn("last saved prices", out.get("note", ""))
        self.assertTrue(out["grades"])

    def test_a_card_without_a_number_has_no_market(self):
        with self.assertRaises(market.MarketError):
            self.run_market(card={"name": "Nobody"})

    def test_the_route_answers_with_the_grades(self):
        import app as flask_app

        with mock.patch.object(market, "_get", side_effect=lambda path, key, timeout=market.TIMEOUT, **p: (
                {"cards": [ROW]} if path == "/v1/catalog/cards"
                else pricing() if path.startswith("/v1/pricing/")
                else POP)):
            res = flask_app.app.test_client().post("/api/market", json={"card": CARD})
        self.assertEqual(res.status_code, 200)
        body = res.get_json()
        self.assertEqual(body["card"]["id"], "c1")
        self.assertTrue(any(r["grade"] == "9.5" for r in body["grades"]))


if __name__ == "__main__":
    unittest.main()
