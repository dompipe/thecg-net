"""XML sitemap: public pages and cards for sale."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
import unittest.mock
import xml.etree.ElementTree as ET

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as web  # noqa: E402
from grader import accounts, agreements, profiles  # noqa: E402

ALICE = {"id": "alice-id", "email": "alice@example.com", "name": "Alice"}
NS = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}


class SitemapTest(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self._env = unittest.mock.patch.dict(
            os.environ, {"CARDER_DATA": self._temp.name,
                         "CARDER_SITE_URL": "https://thecg.net"})
        self._env.start()
        self.addCleanup(self._env.stop)
        profiles.save_profile(ALICE)
        agreements.record(ALICE)
        self.alice_key = profiles.key(ALICE["id"])

    def add_card(self, name, *, for_sale=False, number="57"):
        payload = {
            "game": "sports", "set": "1986-87 Fleer", "number": number,
            "name": name, "year": "1986-87", "scale": "bgs", "grade": 9.0,
            "side": "front",
            "subgrades": {"centering": 9.5, "corners": 9.0, "edges": 9.0,
                          "surface": 9.0},
            "price": 100.0,
        }
        accounts.add(ALICE["id"], dict(payload, side="back"), side="back")
        front = accounts.add(ALICE["id"], payload, side="front")[0]
        if for_sale:
            accounts.set_for_sale(ALICE["id"], front["id"], True)
        return front

    def locs(self):
        res = web.app.test_client().get("/sitemap.xml")
        self.assertEqual(res.status_code, 200)
        self.assertIn("application/xml", res.headers["Content-Type"])
        tree = ET.fromstring(res.get_data())
        return [node.text for node in tree.findall("sm:url/sm:loc", NS)]

    def test_sitemap_lists_public_pages_and_cards_for_sale(self):
        sold = self.add_card("Michael Jordan", for_sale=True)
        private = self.add_card("Private Card", number="58")
        locs = self.locs()
        self.assertEqual(len(locs), len(set(locs)))
        for path in ("/", "/grader", "/trade", "/search", "/wanted",
                     "/cgstore", "/slab-lookup", "/guide", "/join",
                     "/terms", "/privacy", "/buyer-protection",
                     "/seller-protection"):
            self.assertIn("https://thecg.net" + path, locs)
        self.assertIn("https://thecg.net/trade/card/%s/%s" % (self.alice_key, sold["id"]), locs)
        self.assertNotIn("https://thecg.net/cgstore/card/%s/%s" % (self.alice_key, sold["id"]), locs)
        self.assertNotIn("https://thecg.net/trade/card/%s/%s" % (self.alice_key, private["id"]), locs)

    def test_sitemap_is_valid_xml_with_no_cards(self):
        locs = self.locs()
        self.assertEqual(locs[0], "https://thecg.net/")

    def test_www_and_trailing_slash_addresses_redirect_to_one_address(self):
        client = web.app.test_client()
        res = client.get("/grader", base_url="https://www.thecg.net")
        self.assertEqual(res.status_code, 301)
        self.assertEqual(res.headers["Location"], "https://thecg.net/grader")
        res = client.get("/grader/", base_url="https://thecg.net")
        self.assertEqual(res.status_code, 301)
        self.assertEqual(res.headers["Location"], "https://thecg.net/grader")
        res = client.get("/index.html", base_url="https://thecg.net")
        self.assertEqual(res.status_code, 301)
        self.assertEqual(res.headers["Location"], "https://thecg.net/")

    def test_public_pages_have_a_canonical_link(self):
        client = web.app.test_client()
        for path in ("/grader", "/terms", "/privacy", "/guide", "/join",
                     "/buyer-protection", "/seller-protection"):
            res = client.get(path, base_url="https://thecg.net")
            self.assertEqual(res.status_code, 200, path)
            html = res.get_data(as_text=True)
            self.assertIn('<link rel="canonical" href="https://thecg.net%s">' % path,
                          html, path)

    def test_public_pages_have_a_share_image(self):
        client = web.app.test_client()
        for path in ("/", "/grader", "/trade", "/search", "/wanted",
                     "/terms", "/privacy"):
            res = client.get(path, base_url="https://thecg.net")
            self.assertEqual(res.status_code, 200, path)
            html = res.get_data(as_text=True)
            self.assertIn('<meta property="og:image" content="https://thecg.net/static/og-image.png">',
                          html, path)
            self.assertIn('<meta name="twitter:card" content="summary_large_image">',
                          html, path)
        res = client.get("/static/og-image.png")
        self.assertEqual(res.status_code, 200)

    def test_robots_txt_points_to_the_sitemap(self):
        res = web.app.test_client().get("/robots.txt")
        self.assertEqual(res.status_code, 200)
        self.assertIn("text/plain", res.headers["Content-Type"])
        text = res.get_data(as_text=True)
        self.assertIn("User-agent: *", text)
        self.assertIn("Allow: /", text)
        self.assertIn("Disallow: /api/", text)
        self.assertIn("Sitemap: https://thecg.net/sitemap.xml", text)


if __name__ == "__main__":
    unittest.main()
