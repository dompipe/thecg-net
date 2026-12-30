"""XML sitemap: public pages and cards for sale."""

from __future__ import annotations

import json
import os
import re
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

    def jsonld_blocks(self, res):
        html = res.get_data(as_text=True)
        raw = re.findall(r'<script type="application/ld\+json">(.*?)</script>',
                         html, re.S)
        return [json.loads(block) for block in raw]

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
        for path in ("/", "/grader", "/card", "/trade", "/search", "/wanted",
                     "/cgstore", "/slab-lookup", "/guide", "/join",
                     "/terms", "/privacy", "/buyer-protection",
                     "/seller-protection", "/shipping-returns", "/forms",
                     "/pay", "/assistant", "/review", "/users",
                     "/analytics", "/login"):
            self.assertIn("https://thecg.net" + path, locs)
        self.assertIn("https://thecg.net/trade/card/%s/%s" % (self.alice_key, sold["id"]), locs)
        self.assertNotIn("https://thecg.net/cgstore/card/%s/%s" % (self.alice_key, sold["id"]), locs)
        self.assertNotIn("https://thecg.net/trade/card/%s/%s" % (self.alice_key, private["id"]), locs)

    def test_sitemap_is_valid_xml_with_no_cards(self):
        locs = self.locs()
        self.assertEqual(locs[0], "https://thecg.net/")

    def test_www_and_trailing_slash_addresses_serve_the_same_page(self):
        client = web.app.test_client()
        for url, base in (("/grader", "https://www.thecg.net"),
                          ("/grader/", "https://thecg.net"),
                          ("/grader", "http://thecg.net")):
            res = client.get(url, base_url=base)
            self.assertEqual(res.status_code, 200, base + url)
            html = res.get_data(as_text=True)
            self.assertIn('<link rel="canonical" href="https://thecg.net/grader">', html)
            self.assertIn('<meta name="robots" content="index, follow">', html)
        res = client.get("/index.html", base_url="https://thecg.net")
        self.assertEqual(res.status_code, 200)
        self.assertIn('<link rel="canonical" href="https://thecg.net/">',
                      res.get_data(as_text=True))

    def test_public_pages_have_a_canonical_link(self):
        client = web.app.test_client()
        for path in ("/grader", "/terms", "/privacy", "/guide", "/join",
                     "/buyer-protection", "/seller-protection", "/shipping-returns",
                     "/card", "/analytics", "/assistant", "/forms", "/pay",
                     "/review", "/users", "/login"):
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

    def test_home_page_has_organization_and_website_jsonld(self):
        res = web.app.test_client().get("/", base_url="https://thecg.net")
        self.assertEqual(res.status_code, 200)
        types = {}
        for block in self.jsonld_blocks(res):
            self.assertEqual(block.get("@context"), "https://schema.org")
            for node in block.get("@graph", [block]):
                types[node.get("@type")] = node
        self.assertIn("Organization", types)
        self.assertIn("WebSite", types)
        self.assertEqual(types["Organization"]["url"], "https://thecg.net/")
        self.assertEqual(types["WebSite"]["url"], "https://thecg.net/")
        action = types["WebSite"]["potentialAction"]
        self.assertEqual(action["@type"], "SearchAction")
        self.assertEqual(action["target"]["urlTemplate"],
                         "https://thecg.net/search?q={search_term_string}")

    def test_article_pages_have_article_jsonld(self):
        client = web.app.test_client()
        for path in ("/guide", "/buyer-protection", "/seller-protection"):
            res = client.get(path, base_url="https://thecg.net")
            self.assertEqual(res.status_code, 200, path)
            blocks = self.jsonld_blocks(res)
            self.assertEqual(len(blocks), 1, path)
            self.assertEqual(blocks[0]["@type"], "Article")
            self.assertEqual(blocks[0]["url"], "https://thecg.net" + path)
            self.assertTrue(blocks[0]["headline"], path)

    def test_card_for_sale_page_has_product_jsonld(self):
        card = self.add_card("Michael Jordan", for_sale=True)
        client = web.app.test_client()
        res = client.get("/trade/card/%s/%s" % (self.alice_key, card["id"]),
                         base_url="https://thecg.net")
        self.assertEqual(res.status_code, 200)
        blocks = self.jsonld_blocks(res)
        self.assertEqual(len(blocks), 1)
        product = blocks[0]
        self.assertEqual(product["@type"], "Product")
        self.assertIn("Michael Jordan", product["name"])
        self.assertEqual(product["url"],
                         "https://thecg.net/trade/card/%s/%s"
                         % (self.alice_key, card["id"]))
        self.assertEqual(product["offers"]["price"], "100.00")
        self.assertEqual(product["offers"]["priceCurrency"], "USD")
        self.assertEqual(product["offers"]["availability"],
                         "https://schema.org/InStock")

    def test_share_tags_use_page_title_text_and_type(self):
        card = self.add_card("Michael Jordan", for_sale=True)
        client = web.app.test_client()
        res = client.get("/trade/card/%s/%s" % (self.alice_key, card["id"]),
                         base_url="https://thecg.net")
        html = res.get_data(as_text=True)
        self.assertIn('<meta property="og:type" content="product">', html)
        self.assertIn('<meta property="og:title" content="1986-87 1986-87 Fleer '
                      'Michael Jordan #57, grade 9.0 — The Card Game">', html)
        self.assertIn('For sale at $100.00 — see photos and buy it on The Card Game.',
                      html)
        self.assertIn('<meta property="og:image" content="https://thecg.net/static/og-image.png">',
                      html)
        res = client.get("/guide", base_url="https://thecg.net")
        html = res.get_data(as_text=True)
        self.assertIn('<meta property="og:type" content="article">', html)
        self.assertIn('<meta property="og:title" content="How to use The Card Game">', html)
        self.assertIn('<meta name="twitter:title" content="How to use The Card Game">', html)
        for path in ("/", "/grader", "/guide", "/trade", "/search", "/wanted",
                     "/cgstore", "/slab-lookup", "/join", "/buyer-protection",
                     "/seller-protection", "/terms", "/privacy"):
            page = client.get(path, base_url="https://thecg.net").get_data(as_text=True)
            match = re.search(r'<meta property="og:description" content="([^"]*)">', page)
            self.assertTrue(match, path)
            self.assertTrue(150 <= len(match.group(1)) <= 160,
                            "%s: %d characters" % (path, len(match.group(1))))

    def test_every_page_template_has_share_and_twitter_tags(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        folder = os.path.join(root, "templates")
        for name in sorted(os.listdir(folder)):
            if not name.endswith(".html"):
                continue
            with open(os.path.join(folder, name), encoding="utf-8") as handle:
                text = handle.read()
            if "<head>" not in text:
                continue
            self.assertIn('{% include "_og.html" %}', text, name)
        with open(os.path.join(folder, "_og.html"), encoding="utf-8") as handle:
            tags = handle.read()
        for tag in ('name="description"', 'property="og:type"',
                    'property="og:title"', 'property="og:description"',
                    'property="og:url"', 'property="og:image"',
                    'name="twitter:card"', 'name="twitter:title"',
                    'name="twitter:description"', 'name="twitter:image"'):
            self.assertIn(tag, tags)

    def test_public_pages_have_one_unique_meta_description(self):
        client = web.app.test_client()
        seen = {}
        for path in ("/", "/grader", "/guide", "/trade", "/search", "/wanted",
                     "/cgstore", "/slab-lookup", "/join", "/login", "/pay",
                     "/review", "/forms", "/feedback", "/assistant", "/privacy",
                     "/terms", "/buyer-protection", "/seller-protection",
                     "/users", "/card"):
            res = client.get(path, base_url="https://thecg.net")
            if res.status_code != 200:
                continue
            html = res.get_data(as_text=True)
            found = re.findall(r'<meta name="description" content="([^"]*)">', html)
            self.assertEqual(len(found), 1, "%s: %d" % (path, len(found)))
            self.assertTrue(found[0].strip(), path)
            self.assertNotIn(found[0], seen, "%s repeats %s" % (path, seen.get(found[0])))
            seen[found[0]] = path

    def test_robots_txt_points_to_the_sitemap(self):
        res = web.app.test_client().get("/robots.txt")
        self.assertEqual(res.status_code, 200)
        self.assertIn("text/plain", res.headers["Content-Type"])
        text = res.get_data(as_text=True)
        self.assertIn("User-agent: *", text)
        self.assertIn("Allow: /", text)
        self.assertNotIn("Disallow", text)
        self.assertIn("Sitemap: https://thecg.net/sitemap.xml", text)


if __name__ == "__main__":
    unittest.main()
