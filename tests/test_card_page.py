"""The card page, and the image store that is no longer there."""

import os
import sys
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as web  # noqa: E402
from grader import market  # noqa: E402


class CardPageTest(unittest.TestCase):
    def setUp(self):
        self.client = web.app.test_client()

    def test_the_page_opens_with_no_card(self):
        res = self.client.get("/card")
        self.assertEqual(res.status_code, 200)
        self.assertIn(b"No card yet", res.data)

    def test_the_page_shows_a_card_and_its_grades(self):
        answer = {"card": {"name": "Jeff Malone", "number": "127", "year": "1986"},
                  "grades": [{"company": "PSA", "grade": "9", "price": 12.0}],
                  "population": {"total": 0, "companies": {}},
                  "raw": {"sold": None, "asked": 9.0}}
        with unittest.mock.patch.object(market, "market", return_value=answer):
            res = self.client.get("/card?number=127&year=1986&set=1986-87+Fleer")
        self.assertEqual(res.status_code, 200)
        self.assertIn(b"Jeff Malone", res.data)

    def test_a_card_that_cardsight_does_not_list_says_so(self):
        boom = market.MarketError("CardSight does not list this card in that set")
        with unittest.mock.patch.object(market, "market", side_effect=boom):
            res = self.client.get("/card?number=999&year=1986")
        self.assertEqual(res.status_code, 200)
        self.assertIn(b"does not list", res.data)

    def test_the_store_routes_answer_404(self):
        for url in ("/card_images/pokemon/base-set/4.png", "/api/sets"):
            self.assertEqual(self.client.get(url).status_code, 404, url)
        self.assertEqual(self.client.post("/api/reference", json={}).status_code, 404)

    def test_health_still_answers(self):
        res = self.client.get("/api/health")
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.get_json()["ok"])


class PageTest(unittest.TestCase):
    def test_the_grader_page_does_not_ask_for_card_info(self):
        # Card info is filled in on My list, not in the grader top bar.
        res = web.app.test_client().get("/")
        self.assertEqual(res.status_code, 200)
        self.assertNotIn(b"image store", res.data)
        html = res.get_data(as_text=True)
        for token in ('id="card-set"', 'id="card-number"', 'id="card-year"',
                      'id="card-maker"', 'id="card-category"', 'id="card-sport"'):
            self.assertNotIn(token, html)


if __name__ == "__main__":
    unittest.main()
