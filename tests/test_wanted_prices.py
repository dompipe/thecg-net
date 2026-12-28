"""Sports Card Pro raw and graded prices for wanted cards."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
import unittest.mock
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from grader import agreements, card_prices, profiles, wanted  # noqa: E402

ALICE = {"id": "alice-id", "email": "alice@example.com", "name": "Alice"}

SEARCH = json.dumps({"products": [
    {"id": "90916", "productName": "Kareem Abdul-Jabbar #1",
     "consoleName": "Basketball Cards 1986 Fleer Sticker",
     "category": "basketball-cards", "imageUri": "https://images.sportscardspro.com/x.jpg"},
]})
PAGE = """<html><body><div id="full-prices"><table>
<tr><td>Ungraded</td><td class="price js-price">$31.00</td></tr>
<tr><td>Grade 6</td><td class="price js-price">$17.39</td></tr>
<tr><td>Grade 7</td><td class="price js-price">$1,234.56</td></tr>
<tr><td>Grade 9.5</td><td class="price js-price">$450.00</td></tr>
<tr><td>BGS 10</td><td class="price js-price">$6,100.00</td></tr>
<tr><td>BGS 10 Black</td><td class="price js-price">-</td></tr>
</table></div></body></html>"""


def fake_fetch(url):
    if "/api/search" in url:
        return SEARCH
    if "/game/90916" in url:
        return PAGE
    raise card_prices.PriceError("unexpected URL: %s" % url)


class WantedPricesTest(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self._env = unittest.mock.patch.dict(os.environ, {"CARDER_DATA": self._temp.name})
        self._env.start()
        self.addCleanup(self._env.stop)
        profiles.save_profile(ALICE)
        agreements.record(ALICE)
        self.alice_key = profiles.key(ALICE["id"])

    def test_price_guide_saves_raw_and_all_graded_columns(self):
        card = {"name": "Kareem Abdul-Jabbar", "number": "1", "year": "1986-87",
                "set": "Basketball Stickers"}
        guide = card_prices.wanted_price_guide(
            card, fetch=fake_fetch, now=datetime(2026, 12, 25, tzinfo=timezone.utc))
        self.assertEqual(guide["product_id"], "90916")
        self.assertEqual(guide["product"], "Kareem Abdul-Jabbar #1")
        self.assertEqual(guide["set"], "Basketball Cards 1986 Fleer Sticker")
        self.assertEqual(guide["url"], "https://www.sportscardspro.com/game/90916")
        self.assertEqual(guide["updated"], "2026-12-25T00:00:00Z")
        self.assertEqual(guide["raw"], 31.0)
        self.assertEqual(guide["prices"]["Ungraded"], 31.0)
        self.assertEqual(guide["prices"]["Grade 6"], 17.39)
        self.assertEqual(guide["prices"]["Grade 7"], 1234.56)
        self.assertEqual(guide["prices"]["Grade 9.5"], 450.0)
        self.assertEqual(guide["prices"]["BGS 10"], 6100.0)
        self.assertNotIn("BGS 10 Black", guide["prices"])
        self.assertEqual(guide["note"], "")

    def test_no_number_or_no_match_or_read_error_returns_a_note(self):
        guide = card_prices.wanted_price_guide({"name": "No Number"}, fetch=fake_fetch)
        self.assertEqual(guide["prices"], {})
        self.assertIsNone(guide["raw"])
        self.assertIn("no name or number", guide["note"])

        other = {"name": "Nobody Here", "number": "99", "year": "1991", "set": "Base"}
        guide = card_prices.wanted_price_guide(other, fetch=fake_fetch)
        self.assertEqual(guide["prices"], {})
        self.assertIn("No matching card", guide["note"])

        def broken(url):
            raise card_prices.PriceError("Sports Card Pro could not be read")

        card = {"name": "Kareem Abdul-Jabbar", "number": "1", "year": "1986-87",
                "set": "Basketball Stickers"}
        guide = card_prices.wanted_price_guide(card, fetch=broken)
        self.assertEqual(guide["prices"], {})
        self.assertIn("could not be read", guide["note"])

    def test_groq_reads_wanted_prices_without_direct_scp_reads(self):
        card = {"name": "Kareem Abdul-Jabbar", "number": "1", "year": "1986-87",
                "set": "Basketball Stickers"}
        answer = json.dumps({
            "product": "Kareem Abdul-Jabbar #1",
            "set": "Basketball Cards 1986 Fleer Sticker",
            "url": "https://www.sportscardspro.com/game/90916",
            "prices": {"Ungraded": "$31.00", "Grade 9.5": "$450.00",
                       "BGS 10 Black": "-"},
            "raw": "$31.00", "note": "",
        })
        env = {"GROQ_API_KEY": "g", "CARDER_GROQ_API_KEY": ""}
        with unittest.mock.patch.dict(os.environ, env), \
                unittest.mock.patch.object(
                    card_prices, "_fetch", side_effect=AssertionError("direct read")), \
                unittest.mock.patch.object(card_prices, "groq_chat",
                                           return_value=answer) as chat:
            guide = card_prices.wanted_price_guide(
                card, now=datetime(2026, 12, 25, tzinfo=timezone.utc))
        self.assertEqual(guide["product_id"], "90916")
        self.assertEqual(guide["product"], "Kareem Abdul-Jabbar #1")
        self.assertEqual(guide["url"], "https://www.sportscardspro.com/game/90916")
        self.assertEqual(guide["updated"], "2026-12-25T00:00:00Z")
        self.assertEqual(guide["raw"], 31.0)
        self.assertEqual(guide["prices"], {"Ungraded": 31.0, "Grade 9.5": 450.0})
        self.assertEqual(guide["note"], "")
        prompt = chat.call_args.args[0][0]["content"]
        self.assertIn("Kareem Abdul-Jabbar", prompt)
        self.assertIn("browser_search", prompt)
        self.assertIn("sportscardspro.com", prompt)

    def test_wanted_prices_without_groq_key_do_not_touch_scp(self):
        card = {"name": "Kareem Abdul-Jabbar", "number": "1", "year": "1986-87",
                "set": "Basketball Stickers"}
        env = {"GROQ_API_KEY": "", "CARDER_GROQ_API_KEY": ""}
        with unittest.mock.patch.dict(os.environ, env), \
                unittest.mock.patch.object(
                    card_prices, "_fetch", side_effect=AssertionError("direct read")), \
                unittest.mock.patch.object(card_prices, "groq_chat",
                                           side_effect=AssertionError("Groq was called")):
            guide = card_prices.wanted_price_guide(card)
        self.assertEqual(guide["prices"], {})
        self.assertIsNone(guide["raw"])
        self.assertEqual(guide["url"], "")
        self.assertIn("GROQ_API_KEY", guide["note"])
        self.assertIn("only by Groq", guide["note"])

    def test_saved_guide_sets_raw_and_graded_price_for_minimum_grades(self):
        card = {"name": "Kareem Abdul-Jabbar", "number": "1", "year": "1986-87",
                "set": "Basketball Stickers"}
        guide = card_prices.wanted_price_guide(card, fetch=fake_fetch)
        wanted.add(self.alice_key, card, min_grade=9.5, price_guide=guide)
        rows = wanted.summary("kareem")
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertTrue(row["has_prices"])
        self.assertEqual(row["raw_price_text"], "$31.00")
        prices = {item["label"]: item["price_text"] for item in row["min_prices"]}
        self.assertEqual(prices, {"Grade 9.5+": "$450.00"})

        # Any grade still shows the raw price and no graded minimum line.
        wanted.add(self.alice_key, card, min_grade=None, price_guide=guide)
        row = wanted.summary("kareem")[0]
        self.assertEqual(row["raw_price_text"], "$31.00")
        self.assertEqual(row["min_prices"], [])

    def test_refresh_tool_fills_missing_wanted_prices_and_skips_fresh_ones(self):
        import importlib.util

        tool_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                 "tools", "wanted_prices.py")
        spec = importlib.util.spec_from_file_location("wanted_prices_tool", tool_path)
        tool = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(tool)
        card = {"name": "Kareem Abdul-Jabbar", "number": "1", "year": "1986-87",
                "set": "Basketball Stickers"}
        wanted.add(self.alice_key, card, min_grade=9.5)
        wanted.add(self.alice_key, {"name": "No Number Card"}, min_grade=8)
        guide = {"product_id": "90916", "product": "Kareem Abdul-Jabbar #1",
                 "set": "Basketball Set", "image": "", "url": "https://www.sportscardspro.com/game/90916",
                 "prices": {"Ungraded": 31.0, "Grade 9.5": 450.0}, "raw": 31.0,
                 "updated": "2026-12-25T00:00:00Z", "note": ""}
        with unittest.mock.patch.object(tool.card_prices, "wanted_price_guide",
                                         return_value=guide) as lookup:
            result = tool.refresh(now=datetime(2026, 12, 26, tzinfo=timezone.utc))
        self.assertEqual(result, {"read": 1, "priced": 1, "skipped": 0, "without_number": 1})
        self.assertEqual(lookup.call_count, 1)
        row = next(item for item in wanted.list_for(self.alice_key)
                   if item.get("name") == "Kareem Abdul-Jabbar")
        self.assertEqual(row["price_guide"]["prices"]["Grade 9.5"], 450.0)
        summary = wanted.summary("kareem")[0]
        self.assertEqual(summary["raw_price_text"], "$31.00")
        self.assertEqual(summary["min_prices"][0]["price_text"], "$450.00")

        # A fresh guide is skipped until it is 7 days old.
        with unittest.mock.patch.object(tool.card_prices, "wanted_price_guide",
                                         return_value=guide) as lookup:
            result = tool.refresh(now=datetime(2026, 12, 28, tzinfo=timezone.utc))
        self.assertEqual(result["read"], 0)
        self.assertEqual(result["skipped"], 1)
        lookup.assert_not_called()
        with unittest.mock.patch.object(tool.card_prices, "wanted_price_guide",
                                         return_value=guide) as lookup:
            result = tool.refresh(now=datetime(2027, 1, 2, tzinfo=timezone.utc))
        self.assertEqual(result["read"], 1)
        lookup.assert_called_once()

    def test_refresh_tool_cli_prints_counts_with_no_wanted_cards(self):
        import importlib.util
        import io
        from contextlib import redirect_stdout

        tool_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                 "tools", "wanted_prices.py")
        spec = importlib.util.spec_from_file_location("wanted_prices_cli", tool_path)
        tool = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(tool)
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = tool.main([])
        self.assertEqual(code, 0)
        self.assertIn("wanted prices: 0 card(s) read", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
