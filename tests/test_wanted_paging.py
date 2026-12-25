"""Wanted list loads 40 cards at a time with a full-width Load more button."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as web  # noqa: E402
from grader import agreements, profiles, wanted  # noqa: E402

ALICE = {"id": "alice-id", "email": "alice@example.com", "name": "Alice"}


class WantedPagingTest(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self._env = unittest.mock.patch.dict(os.environ, {"CARDER_DATA": self._temp.name})
        self._env.start()
        self.addCleanup(self._env.stop)
        profiles.save_profile(ALICE)
        agreements.record(ALICE)
        self.alice_key = profiles.key(ALICE["id"])
        # 85 wanted cards: page 1 has 40, page 2 has 40, page 3 has 5.
        for n in range(85):
            wanted.add(self.alice_key, {
                "name": "Wanted Test Card %02d" % n, "number": str(n + 1),
                "year": "1990", "set": "Test Set",
            }, min_grade=9.5)
        self.client = web.app.test_client()

    def rows_in(self, html: str) -> int:
        return html.count("wanted-public-row")

    def test_first_page_shows_40_cards_with_load_more_at_the_bottom(self):
        res = self.client.get("/wanted")
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)
        self.assertEqual(self.rows_in(html), 40)
        self.assertIn('id="wanted-shown">40</span> of 85 cards wanted', html)
        self.assertIn('id="wanted-list"', html)
        self.assertIn('id="wanted-more-row"', html)
        self.assertIn('id="wanted-load-more"', html)
        self.assertIn('href="/wanted?page=2"', html)
        self.assertIn('data-next-url="/wanted?page=2"', html)
        self.assertIn(">Load more</a>", html)
        self.assertIn("wanted.js?v=", html)
        # The Load more row sits after the last card and before the footer.
        self.assertLess(html.index('id="wanted-more-row"'), html.index("</main>"))
        self.assertGreater(html.index('id="wanted-more-row"'),
                           html.index("Wanted Test Card 39"))

    def test_next_pages_and_last_page_hide_load_more(self):
        res = self.client.get("/wanted?page=2")
        html = res.get_data(as_text=True)
        self.assertEqual(self.rows_in(html), 40)
        self.assertIn('id="wanted-shown">40</span> of 85 cards wanted', html)
        self.assertIn('href="/wanted?page=3"', html)
        self.assertIn(">Load more</a>", html)

        res = self.client.get("/wanted?page=3")
        html = res.get_data(as_text=True)
        self.assertEqual(self.rows_in(html), 5)
        self.assertIn('id="wanted-shown">5</span> of 85 cards wanted', html)
        self.assertNotIn('id="wanted-load-more"', html)
        self.assertNotIn("Load more", html)

        # Out of range and bad page numbers stay safe.
        self.assertEqual(self.rows_in(self.client.get("/wanted?page=99").get_data(as_text=True)), 5)
        self.assertEqual(self.rows_in(self.client.get("/wanted?page=abc").get_data(as_text=True)), 40)

    def test_search_keeps_the_query_in_load_more_links(self):
        res = self.client.get("/wanted?q=Card")
        html = res.get_data(as_text=True)
        self.assertEqual(self.rows_in(html), 40)
        self.assertIn("of 85 results for “Card”", html)
        self.assertIn("q=Card&amp;page=2", html)
        res = self.client.get("/wanted?q=Card&page=2")
        self.assertEqual(self.rows_in(res.get_data(as_text=True)), 40)
        res = self.client.get("/wanted?q=Card&page=3")
        html = res.get_data(as_text=True)
        self.assertEqual(self.rows_in(html), 5)
        self.assertNotIn(">Load more</a>", html)

        res = self.client.get("/wanted?q=NothingMatches")
        html = res.get_data(as_text=True)
        self.assertEqual(self.rows_in(html), 0)
        self.assertIn("No wanted cards match", html)
        self.assertNotIn('id="wanted-load-more"', html)

    def test_load_more_script_is_served_and_appends_the_next_rows(self):
        res = self.client.get("/static/wanted.js")
        self.assertEqual(res.status_code, 200)
        script = res.get_data(as_text=True)
        res.close()
        self.assertIn("wanted-load-more", script)
        self.assertIn("appendChild", script)
        self.assertIn("DOMParser", script)
        self.assertIn("Load more", script)

        alice = web.app.test_client()
        with alice.session_transaction() as sess:
            sess["user"] = ALICE
            sess["agreed"] = agreements.JOIN_VERSION
        html = alice.get("/wanted").get_data(as_text=True)
        self.assertIn("Remove my wish", html)
        second = alice.get("/wanted?page=2").get_data(as_text=True)
        self.assertEqual(self.rows_in(second), 40)
        self.assertIn("Remove my wish", second)


if __name__ == "__main__":
    unittest.main()
