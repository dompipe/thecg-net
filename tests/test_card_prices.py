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


def _pattern(seed):
    import numpy as np
    from PIL import Image

    rng = np.random.default_rng(seed)
    blocks = rng.integers(0, 255, size=(8, 6, 3), dtype=np.uint8)
    buf = io.BytesIO()
    Image.fromarray(blocks).resize((96, 128), Image.Resampling.NEAREST).save(buf, "PNG")
    return buf.getvalue()


SEARCH = json.dumps({"products": [
    {"id": "72528", "productName": "Kareem Abdul-Jabbar #1",
     "consoleName": "Basketball Cards 1986 Fleer", "category": "basketball-cards"},
    {"id": "90916", "productName": "Kareem Abdul-Jabbar #1",
     "consoleName": "Basketball Cards 1986 Fleer Sticker", "category": "basketball-cards"},
    {"id": "12345", "productName": "Kareem Abdul-Jabbar [Signature] #1",
     "consoleName": "Basketball Cards 1986 Fleer Sticker", "category": "basketball-cards"},
]})

PAGE = """<html><body>
<meta itemprop="name" content="Kareem Abdul-Jabbar #1" />
<meta itemprop="operatingSystem" content="Basketball Cards 1986 Fleer Sticker" />
<div id="full-prices"><h2>Full Price Guide: Kareem Abdul-Jabbar #1 (1986 Fleer Sticker)</h2><table>
<tr><td>Ungraded</td><td class="price js-price">$31.00</td></tr>
<tr><td>Grade 6</td><td class="price js-price">$17.39</td></tr>
<tr><td>Grade 7</td><td class="price js-price">$1,234.56</td></tr>
<tr><td>PSA 10</td><td class="price js-price">$6,100.00</td></tr>
<tr><td>BGS 10 Black</td><td class="price js-price">-</td></tr>
</table></div></body></html>"""

WRONG_PAGE = PAGE.replace("Kareem Abdul-Jabbar #1", "Jeff Malone #67").replace(
    "Basketball Cards 1986 Fleer Sticker", "Baseball Cards 1999 Topps")

WRONG_SEARCH = json.dumps({"products": [
    {"id": "90916", "productName": "Kareem Abdul-Jabbar #1",
     "consoleName": "Basketball Cards 1986 Fleer Sticker", "category": "basketball-cards"},
]})

ATTR_PAGE = PAGE.replace(
    '<div id="full-prices">',
    '<table id="attribute"><tr><td class="title">Base Set:</td>'
    '<td class="details"><a href="/console/x">1986 Fleer</a></td></tr>'
    '<tr><td class="title">Publisher:</td><td class="details">'
    '<a href="/brand/x">Fleer</a></td></tr>'
    '<tr><td class="title">Card Number:</td><td class="details">#1</td></tr>'
    '</table><div id="full-prices">')


def fake_fetch(url):
    if "/api/search" in url:
        return SEARCH
    if "/game/90916" in url:
        return PAGE
    if "/game/72528" in url:
        return PAGE.replace("$1,234.56", "$900.00")
    raise card_prices.PriceError("unexpected URL: %s" % url)


class CardPricesUnitTest(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self._patch = unittest.mock.patch.dict(os.environ, {"CARDER_DATA": self._temp.name})
        self._patch.start()
        self.addCleanup(self._patch.stop)
        card_prices._cache.update({"mtime": None, "data": None})

    def test_direct_sports_card_pro_reads_are_blocked(self):
        with self.assertRaises(card_prices.PriceError) as fetch_error:
            card_prices._fetch("https://www.sportscardspro.com/api/search?q=x")
        self.assertIn("only by Groq", str(fetch_error.exception))
        with self.assertRaises(card_prices.PriceError) as image_error:
            card_prices._fetch_image("https://images.sportscardspro.com/a.jpg")
        self.assertIn("only by Groq", str(image_error.exception))
        self.assertEqual(
            card_prices.wanted_image("https://images.sportscardspro.com/a.jpg"), b"")

    def test_grade_column_follows_scale_and_label(self):
        self.assertEqual(card_prices.grade_column(10, "psa"), "PSA 10")
        self.assertEqual(card_prices.grade_column(9, "psa"), "Grade 9")
        self.assertEqual(card_prices.grade_column(6, "psa"), "Grade 6")
        self.assertEqual(card_prices.grade_column(10, "bgs"), "BGS 10")
        self.assertEqual(card_prices.grade_column(10, "bgs", "Black Label"), "BGS 10 Black")
        self.assertEqual(card_prices.grade_column(10, "bgs", "Pristine"), "BGS 10")
        self.assertEqual(card_prices.grade_column(10, "cgc"), "CGC 10")
        self.assertEqual(card_prices.special_columns("bgs", "Black Label"), ["BGS 10 Black"])
        self.assertEqual(card_prices.special_columns("cgc", "Pristine"),
                         ["CGC 10 Pristine", "CGC Pristine 10"])
        self.assertEqual(card_prices.special_columns("psa", ""), [])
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
        self.assertIn("no BGS 10 Black", missing["note"])

        low = dict(card, grade=5.5)
        self.assertIn("below 6", card_prices.price_record(low, fetch=fake_fetch)["note"])

    def test_black_label_and_pristine_columns_apply_by_card(self):
        card = {"name": "Kareem Abdul-Jabbar", "number": "1", "year": "1986-87",
                "set": "Basketball Stickers", "grade": 10, "scale": "bgs"}
        extra = PAGE.replace(
            "<tr><td>BGS 10 Black</td><td class=\"price js-price\">-</td></tr>",
            "<tr><td>BGS 10</td><td class=\"price js-price\">$9,999.00</td></tr>\n"
            "<tr><td>BGS 10 Black</td><td class=\"price js-price\">$144,950.00</td></tr>\n"
            "<tr><td>BGS 10 Pristine</td><td class=\"price js-price\">$120,000.00</td></tr>\n"
            "<tr><td>CGC 10 Pristine</td><td class=\"price js-price\">$70,000.00</td></tr>")

        def fetch(url):
            if "/api/search" in url:
                return SEARCH
            return extra

        black = dict(card, designation="Black Label")
        record = card_prices.price_record(black, fetch=fetch)
        self.assertEqual(record["grade_label"], "BGS 10 Black")
        self.assertEqual(record["price"], 144950.0)
        self.assertEqual(record["note"], "")

        pristine = dict(card, designation="Pristine")
        record = card_prices.price_record(pristine, fetch=fetch)
        self.assertEqual(record["grade_label"], "BGS 10 Pristine")
        self.assertEqual(record["price"], 120000.0)

        cgc = dict(card, scale="cgc", designation="Pristine")
        record = card_prices.price_record(cgc, fetch=fetch)
        self.assertEqual(record["grade_label"], "CGC 10 Pristine")
        self.assertEqual(record["price"], 70000.0)

        # Without a special column on the page, the BGS 10 price is the fallback.
        plain = PAGE.replace(
            "<tr><td>BGS 10 Black</td><td class=\"price js-price\">-</td></tr>",
            "<tr><td>BGS 10</td><td class=\"price js-price\">$9,999.00</td></tr>\n"
            "<tr><td>BGS 10 Black</td><td class=\"price js-price\">-</td></tr>\n"
            "<tr><td>CGC 10 Pristine</td><td class=\"price js-price\">$70,000.00</td></tr>")

        def fetch_plain(url):
            if "/api/search" in url:
                return SEARCH
            return plain

        record = card_prices.price_record(pristine, fetch=fetch_plain)
        self.assertEqual(record["grade_label"], "BGS 10")
        self.assertEqual(record["price"], 9999.0)
        self.assertIn("no BGS 10 Pristine price", record["note"])
        record = card_prices.price_record(black, fetch=fetch_plain)
        self.assertEqual(record["grade_label"], "BGS 10")
        self.assertEqual(record["price"], 9999.0)

    def test_weekly_scrub_reuses_a_right_picture_for_seven_days(self):
        import datetime as dt

        user = {"id": "alice-id", "email": "alice@example.com", "name": "Alice"}
        profiles.save_profile(user)
        owner_key = accounts.key(user["id"])
        saved = pictures.save(user["id"], _pattern(1), "front")
        base = dt.datetime(2027, 1, 3, 3, 30, tzinfo=dt.timezone.utc)
        card = {"name": "Kareem Abdul-Jabbar", "number": "1", "year": "1986-87",
                "set": "Basketball Stickers", "grade": 7.5, "scale": "bgs",
                "side": "front", "id": "abc",
                "sides": {"front": {"photo": saved.name,
                                     "photo_quad": [[0, 0], [96, 0], [96, 128], [0, 128]]}}}

        def search(url):
            if "/api/search" in url:
                return json.dumps({"products": [{
                    "id": "90916", "productName": "Kareem Abdul-Jabbar #1",
                    "consoleName": "Basketball Cards 1986 Fleer Sticker",
                    "imageUri": "https://img.example/1.png"}]})
            return fake_fetch(url)

        # A save always checks the picture.
        first = card_prices.refresh_card(user["id"], card, fetch=search,
                                         image_fetch=lambda url: _pattern(1), now=base)
        self.assertTrue(first["look"]["checked"])
        self.assertTrue(first["look"]["ok"])
        self.assertFalse(first["look"]["reused"])
        self.assertEqual(first["look"]["photo"], saved.name)
        self.assertEqual(first["look"]["checked_at"], "2027-01-03T03:30:00Z")

        # The weekly scrub skips the picture when it looked right this week.
        skipped = unittest.mock.Mock(side_effect=AssertionError("picture must not be read"))
        rows = [{"card": card, "key": owner_key}]
        result = card_prices.update(rows=rows, fetch=search, image_fetch=skipped,
                                    now=base + dt.timedelta(days=3), reuse_look=True)
        record = result["results"][0][1]
        self.assertEqual(skipped.call_count, 0)
        self.assertTrue(record["look"]["reused"])
        self.assertTrue(record["look"]["ok"])
        self.assertEqual(record["price"], 1234.56)

        # After seven days the picture is checked again.
        reread = unittest.mock.Mock(return_value=_pattern(1))
        result = card_prices.update(rows=rows, fetch=search, image_fetch=reread,
                                    now=base + dt.timedelta(days=8), reuse_look=True)
        record = result["results"][0][1]
        self.assertEqual(reread.call_count, 1)
        self.assertFalse(record["look"]["reused"])
        self.assertEqual(record["look"]["checked_at"], "2027-01-11T03:30:00Z")

        # A new front picture is checked again even inside the week.
        fresh = pictures.save(user["id"], _pattern(3), "front")
        self.assertNotEqual(fresh.name, saved.name)
        changed = dict(card, sides={"front": {
            "photo": fresh.name,
            "photo_quad": [[0, 0], [96, 0], [96, 128], [0, 128]]}})
        reread2 = unittest.mock.Mock(return_value=_pattern(3))
        result = card_prices.update(rows=[{"card": changed, "key": owner_key}],
                                    fetch=search, image_fetch=reread2,
                                    now=base + dt.timedelta(days=1), reuse_look=True)
        self.assertEqual(reread2.call_count, 1)
        self.assertFalse(result["results"][0][1]["look"]["reused"])
        self.assertTrue(result["results"][0][1]["look"]["ok"])

    def test_scrub_waits_between_cards(self):
        card = {"name": "Kareem Abdul-Jabbar", "number": "1", "year": "1986-87",
                "set": "Basketball Stickers", "grade": 7.5, "scale": "bgs"}
        sleep = unittest.mock.Mock()
        rows = [{"card": card, "key": ""}, {"card": card, "key": ""},
                {"card": card, "key": ""}]
        with unittest.mock.patch.object(card_prices.time, "sleep", sleep):
            card_prices.update(rows=rows, fetch=fake_fetch, delay=10)
        self.assertEqual(sleep.call_count, 2)
        sleep.assert_called_with(10.0)

    def test_page_card_details_and_name_lookup_scrape_year_maker_number(self):
        details = card_prices.page_card_details(ATTR_PAGE)
        self.assertEqual(details["name"], "Kareem Abdul-Jabbar")
        self.assertEqual(details["year"], "1986")
        self.assertEqual(details["maker"], "Fleer")
        self.assertEqual(details["number"], "1")
        self.assertEqual(details["set"], "Fleer Sticker")

        search = json.dumps({"products": [
            {"id": "90916", "productName": "Kareem Abdul-Jabbar #1",
             "consoleName": "Basketball Cards 1986 Fleer Sticker",
             "imageUri": "https://images.sportscardspro.com/a.jpg"},
        ]})

        def fetch(url):
            if "/api/search" in url:
                return search
            if "/game/" in url:
                return ATTR_PAGE
            raise card_prices.PriceError("unexpected URL: %s" % url)

        found = card_prices.lookup_card_by_name({"name": "Kareem Abdul-Jabbar"}, fetch=fetch)
        self.assertEqual(found["product_id"], "90916")
        self.assertEqual(found["name"], "Kareem Abdul-Jabbar")
        self.assertEqual(found["year"], "1986")
        self.assertEqual(found["maker"], "Fleer")
        self.assertEqual(found["number"], "1")
        self.assertEqual(found["set"], "Fleer Sticker")
        self.assertEqual(found["url"], "https://www.sportscardspro.com/game/90916")
        self.assertEqual(found["note"], "")

        unrelated = json.dumps({"products": [
            {"id": "1", "productName": "Grant Hill #M2",
             "consoleName": "Basketball Cards 1995 Finest Mystery"},
        ]})
        missing = card_prices.lookup_card_by_name(
            {"name": "Mystery Promo"}, fetch=lambda url: unrelated)
        self.assertEqual(missing["product_id"], "")
        self.assertIn("No matching card", missing["note"])

    def test_name_lookup_returns_top_five_with_their_page_links(self):
        products = [
            {"id": str(100 + i), "productName": "Kareem Abdul-Jabbar #%d" % (i + 1),
             "consoleName": "Basketball Cards 198%d Fleer" % i,
             "imageUri": "https://images.sportscardspro.com/%d.jpg" % i}
            for i in range(7)
        ]
        search = json.dumps({"products": products})
        pages = []

        def fetch(url):
            if "/api/search" in url:
                return search
            if "/game/" in url:
                pages.append(url)
                pid = url.rsplit("/", 1)[-1]
                page = ATTR_PAGE.replace("Kareem Abdul-Jabbar #1",
                                         "Kareem Abdul-Jabbar #%s" % pid)
                return page.replace("1986 Fleer", "198%d Fleer" % (int(pid) - 100))
            raise card_prices.PriceError("unexpected URL: %s" % url)

        found = card_prices.lookup_card_by_name(
            {"name": "Kareem Abdul-Jabbar"}, fetch=fetch)
        self.assertEqual(len(found["candidates"]), 5)
        self.assertEqual(len(pages), 5)
        for i, candidate in enumerate(found["candidates"]):
            self.assertEqual(candidate["product_id"], str(100 + i))
            self.assertEqual(candidate["url"],
                             "https://www.sportscardspro.com/game/%d" % (100 + i))
            self.assertEqual(candidate["year"], "198%d" % i)
            self.assertEqual(candidate["maker"], "Fleer")

    def test_info_check_reads_and_compares_page_details(self):
        card = {"name": "Kareem Abdul-Jabbar", "number": "1", "year": "1986-87",
                "set": "Basketball Stickers"}
        good = card_prices.info_check(card, PAGE)
        self.assertTrue(good["checked"])
        self.assertTrue(good["ok"])
        self.assertEqual(good["mismatches"], [])
        bad = card_prices.info_check(card, WRONG_PAGE)
        self.assertTrue(bad["checked"])
        self.assertFalse(bad["ok"])
        joined = " ".join(bad["mismatches"])
        self.assertIn("name/number", joined)
        self.assertIn("year", joined)
        self.assertIn("set", joined)
        self.assertFalse(card_prices.info_check(card, "<html>no details</html>")["checked"])

    def test_picture_check_matches_and_finds_a_different_card(self):
        import numpy as np
        from PIL import Image

        def pattern(seed):
            rng = np.random.default_rng(seed)
            blocks = rng.integers(0, 255, size=(8, 6, 3), dtype=np.uint8)
            image = Image.fromarray(blocks).resize((96, 128), Image.Resampling.NEAREST)
            buf = io.BytesIO()
            image.save(buf, "PNG")
            return buf.getvalue()

        user = {"id": "alice-id", "email": "alice@example.com", "name": "Alice"}
        profiles.save_profile(user)
        saved = pictures.save(user["id"], pattern(1), "front")
        owner_key = accounts.key(user["id"])
        card = {"sides": {"front": {"photo": saved.name,
                                   "photo_quad": [[0, 0], [96, 0], [96, 128], [0, 128]]}}}
        good = card_prices.look_check(card, owner_key, "https://img/1.png",
                                      image_fetch=lambda url: pattern(1))
        self.assertTrue(good["checked"])
        self.assertTrue(good["ok"])
        bad = card_prices.look_check(card, owner_key, "https://img/2.png",
                                     image_fetch=lambda url: pattern(2))
        self.assertTrue(bad["checked"])
        self.assertFalse(bad["ok"])
        self.assertIn("look:", " ".join(bad["mismatches"]))
        missing = card_prices.look_check(card, owner_key, "", image_fetch=None)
        self.assertFalse(missing["checked"])
        self.assertTrue(missing["ok"])

    def test_mismatch_is_sent_up_mandatory(self):
        card = {"name": "Kareem Abdul-Jabbar", "number": "1", "year": "1986-87",
                "set": "Basketball Stickers", "grade": 7.5, "scale": "bgs"}

        def bad_fetch(url):
            if "/api/search" in url:
                return WRONG_SEARCH
            if "/game/90916" in url:
                return WRONG_PAGE.replace("$1,234.56", "$12.34")
            raise card_prices.PriceError("unexpected URL: %s" % url)

        mail = unittest.mock.Mock(return_value=True)
        push = unittest.mock.Mock(return_value=1)
        with unittest.mock.patch.object(card_prices.notify, "_send_owner_mail", mail), \
                unittest.mock.patch.object(card_prices.push, "send_owner_push", push):
            result = card_prices.update(cards=[card], fetch=bad_fetch)
        record = result["results"][0][1]
        self.assertTrue(record["flags"])
        self.assertEqual(record["price"], 12.34)
        self.assertEqual(mail.call_count, 1)
        self.assertEqual(push.call_count, 1)
        subject = mail.call_args[0][0]
        self.assertIn("Card price check mismatch: Kareem Abdul-Jabbar #1", subject)
        text = mail.call_args[0][1]
        self.assertIn("https://www.sportscardspro.com/game/90916", text)
        alerts = card_prices.recent_alerts()
        self.assertEqual(alerts[0]["title"], "Kareem Abdul-Jabbar #1")
        self.assertIn("name/number", alerts[0]["reason_text"])

        # A matching card sends nothing up.
        mail2 = unittest.mock.Mock(return_value=True)
        with unittest.mock.patch.object(card_prices.notify, "_send_owner_mail", mail2), \
                unittest.mock.patch.object(card_prices.push, "send_owner_push", push):
            ok = card_prices.update(cards=[card], fetch=fake_fetch)
        self.assertEqual(ok["results"][0][1]["flags"], [])
        self.assertEqual(mail2.call_count, 0)


class GroqCardPricesTest(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self._patch = unittest.mock.patch.dict(os.environ, {
            "CARDER_DATA": self._temp.name,
            "GROQ_API_KEY": "",
            "CARDER_GROQ_API_KEY": "",
        })
        self._patch.start()
        self.addCleanup(self._patch.stop)
        card_prices._cache.update({"mtime": None, "data": None})

    def test_groq_price_is_used_without_direct_scp_reads(self):
        card = {"name": "Kareem Abdul-Jabbar", "number": "1", "year": "1986-87",
                "set": "Basketball Stickers", "grade": 7.5, "scale": "bgs"}
        prompts = []

        def answer(messages):
            prompts.append(messages)
            return "```json\n" + json.dumps({
                "price": 999.5, "source_name": "Sports Card Pro",
                "source_url": "https://www.sportscardspro.com/game/90916",
                "card_name": "Kareem Abdul-Jabbar", "grade": "BGS 7.5",
                "confidence": "high", "note": "",
            }) + "\n```"

        with unittest.mock.patch.object(
                card_prices, "_fetch", side_effect=AssertionError("direct read")), \
                unittest.mock.patch.object(
                    card_prices, "_fetch_image", side_effect=AssertionError("direct read")):
            record = card_prices.price_record(card, groq=answer)
        self.assertEqual(record["price"], 999.5)
        self.assertEqual(record["source"], "Groq")
        self.assertEqual(record["price_source"], "Groq")
        self.assertEqual(record["price_site"], "Sports Card Pro")
        self.assertEqual(record["url"], "https://www.sportscardspro.com/game/90916")
        self.assertEqual(record["scp_url"], "")
        self.assertEqual(record.get("product_id", ""), "")
        self.assertEqual(record["scp_error"], "")
        self.assertFalse(record["info"]["checked"])
        self.assertFalse(record["look"]["checked"])
        self.assertIn("Kareem Abdul-Jabbar", prompts[0][0]["content"])
        self.assertIn("Grade 7", prompts[0][0]["content"])
        self.assertIn("Sports Card Pro", prompts[0][0]["content"])
        self.assertIn("sportscardspro.com", prompts[0][0]["content"])
        self.assertEqual(record["groq"]["confidence"], "high")

    def test_groq_without_price_or_with_error_has_no_direct_scp_fallback(self):
        card = {"name": "Kareem Abdul-Jabbar", "number": "1", "year": "1986-87",
                "set": "Basketball Stickers", "grade": 7.5, "scale": "bgs"}

        def no_price(messages):
            return json.dumps({"price": None, "note": "No exact grade sale"})

        with unittest.mock.patch.object(
                card_prices, "_fetch", side_effect=AssertionError("direct read")):
            record = card_prices.price_record(card, groq=no_price)
        self.assertIsNone(record["price"])
        self.assertEqual(record["url"], "")
        self.assertIn("No exact grade sale", record["note"])

        def broken(messages):
            raise card_prices.PriceError("Groq rate limit reached")

        with unittest.mock.patch.object(
                card_prices, "_fetch", side_effect=AssertionError("direct read")):
            record = card_prices.price_record(card, groq=broken)
        self.assertIsNone(record["price"])
        self.assertIn("Groq rate limit reached", record["note"])

    def test_groq_price_works_without_scp_search(self):
        card = {"name": "Kareem Abdul-Jabbar", "number": "1", "year": "1986-87",
                "set": "Basketball Stickers", "grade": 7.5, "scale": "bgs"}

        def answer(messages):
            return json.dumps({"price": "$250.00", "source_name": "Sports Card Pro",
                               "source_url": "https://www.sportscardspro.com/game/55555",
                               "note": ""})

        with unittest.mock.patch.object(
                card_prices, "_fetch", side_effect=AssertionError("direct read")):
            record = card_prices.price_record(card, groq=answer)
        self.assertEqual(record["price"], 250.0)
        self.assertEqual(record["source"], "Groq")
        self.assertEqual(record["url"], "https://www.sportscardspro.com/game/55555")
        self.assertEqual(record["scp_url"], "")
        self.assertEqual(record["scp_error"], "")
        self.assertFalse(record["info"]["checked"])
        self.assertFalse(record["look"]["checked"])

    def test_groq_rejects_a_price_not_from_sports_card_pro(self):
        card = {"name": "Kareem Abdul-Jabbar", "number": "1", "year": "1986-87",
                "set": "Basketball Stickers", "grade": 7.5, "scale": "bgs"}

        def answer(messages):
            return ('Here is the answer: {"price": "$1,050.25", "source_name": "eBay sold", '
                    '"source_url": "https://www.ebay.com/itm/999", "note": ""}')

        record = card_prices.price_record(card, groq=answer)
        self.assertIsNone(record["price"])
        self.assertEqual(record["url"], "")
        self.assertIn("Sports Card Pro price page", record["note"])

        def unsafe(messages):
            return ('{"price": "$1,050.25", "source_name": "Sports Card Pro", '
                    '"source_url": "javascript:alert(1)", "note": ""}')

        record = card_prices.price_record(card, groq=unsafe)
        self.assertIsNone(record["price"])
        self.assertEqual(record["url"], "")
        self.assertEqual(record["groq"]["source_url"], "")

    def test_no_groq_key_does_not_touch_scp(self):
        card = {"name": "Kareem Abdul-Jabbar", "number": "1", "year": "1986-87",
                "set": "Basketball Stickers", "grade": 7.5, "scale": "bgs"}
        with unittest.mock.patch.object(
                card_prices, "_fetch", side_effect=AssertionError("direct read")), \
                unittest.mock.patch.object(
                    card_prices, "_fetch_image", side_effect=AssertionError("direct read")), \
                unittest.mock.patch.object(
                    card_prices, "groq_price", side_effect=AssertionError("Groq was called")):
            record = card_prices.price_record(card)
        self.assertIsNone(record["price"])
        self.assertEqual(record["source"], "Sports Card Pro")
        self.assertIn("GROQ_API_KEY", record["note"])
        self.assertIn("only by Groq", record["note"])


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
        # The shop list does not show the market price.
        html = anon.get("/cgstore").get_data(as_text=True)
        self.assertNotIn("Market price", html)
        self.assertNotIn("$1,234.56", html)
        # The old shop card address goes to the Trade card details page.
        res = anon.get("/cgstore/card/%s/%s" % (alice_key, card["id"]))
        self.assertEqual(res.status_code, 301)
        self.assertEqual(res.headers["Location"], "/trade/card/%s/%s" % (alice_key, card["id"]))

        # The card details page shows it, with the link to Sports Card Pro.
        detail_url = "/trade/card/%s/%s" % (alice_key, card["id"])
        html = anon.get(detail_url).get_data(as_text=True)
        self.assertIn("Market price", html)
        self.assertIn("$1,234.56", html)
        self.assertIn("Grade 7", html)
        self.assertIn("Sports Card Pro", html)
        self.assertIn("Updated", html)
        self.assertIn("https://www.sportscardspro.com/game/90916", html)

        # The My list card details panel shows it too for the owner.
        owner = web.app.test_client()
        with owner.session_transaction() as sess:
            sess["user"] = alice
            sess["agreed"] = agreements.JOIN_VERSION
        html = owner.get("/list").get_data(as_text=True)
        self.assertIn("Market price", html)
        self.assertIn("$1,234.56", html)
        self.assertIn("https://www.sportscardspro.com/game/90916", html)

        # A card below grade 6 gets no market price and is not scraped.
        low_key = "card:" + accounts.base_id(low)
        self.assertNotIn(low_key, store["cards"])
        low_html = anon.get("/trade/card/%s/%s" % (alice_key, low["id"])).get_data(as_text=True)
        self.assertNotIn("Market price", low_html)

    def test_save_and_listing_requests_start_a_price_refresh(self):
        alice = {"id": "alice-id", "email": "alice@example.com", "name": "Alice"}
        profiles.save_profile(alice)
        agreements.record(alice)
        client = web.app.test_client()
        with client.session_transaction() as sess:
            sess["user"] = alice
            sess["agreed"] = agreements.JOIN_VERSION
        started = unittest.mock.Mock(return_value=True)
        front = pictures.save(alice["id"], small_png((10, 20, 30)), "front")
        base = {"game": "sports", "set": "Basketball Stickers", "number": "1",
                "name": "Kareem Abdul-Jabbar", "year": "1986-87", "scale": "bgs",
                "grade": 7.5}
        payload = {"card": dict(base, side="front", photo=front.name)}
        with unittest.mock.patch.object(web.card_prices, "start_refresh_for", started):
            res = client.post("/api/list", json=payload)
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        self.assertEqual(started.call_count, 1)
        self.assertEqual(started.call_args[0][0], alice["id"])
        card = accounts.read(alice["id"])[0]
        with unittest.mock.patch.object(web.card_prices, "start_refresh_for", started):
            res = client.post("/api/card/details/%s" % card["id"], json={"price": "50.00"})
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        self.assertEqual(started.call_count, 2)

    def test_picture_mismatch_is_sent_up(self):
        user = {"id": "alice-id", "email": "alice@example.com", "name": "Alice"}
        profiles.save_profile(user)
        saved = pictures.save(user["id"], _pattern(1), "front")
        sides = {"front": {"photo": saved.name,
                           "photo_quad": [[0, 0], [96, 0], [96, 128], [0, 128]]}}
        look_card = {"name": "Kareem Abdul-Jabbar", "number": "1", "year": "1986-87",
                     "set": "Basketball Stickers", "grade": 7.5, "scale": "bgs",
                     "side": "front", "sides": sides}

        def search_with_image(url):
            if "/api/search" in url:
                return json.dumps({"products": [{
                    "id": "90916", "productName": "Kareem Abdul-Jabbar #1",
                    "consoleName": "Basketball Cards 1986 Fleer Sticker",
                    "imageUri": "https://img.example/1.png"}]})
            return fake_fetch(url)

        mail = unittest.mock.Mock(return_value=True)
        push = unittest.mock.Mock(return_value=1)
        with unittest.mock.patch.object(card_prices.notify, "_send_owner_mail", mail), \
                unittest.mock.patch.object(card_prices.push, "send_owner_push", push):
            record = card_prices.refresh_card(user["id"], look_card, fetch=search_with_image,
                                              image_fetch=lambda url: _pattern(2))
        self.assertTrue(record["look"]["checked"], record["look"])
        self.assertFalse(record["look"]["ok"])
        self.assertTrue(any("look:" in flag for flag in record["flags"]))
        self.assertEqual(mail.call_count, 1)
        self.assertEqual(push.call_count, 1)

        # The same picture passes the look check and sends nothing up.
        mail2 = unittest.mock.Mock(return_value=True)
        with unittest.mock.patch.object(card_prices.notify, "_send_owner_mail", mail2), \
                unittest.mock.patch.object(card_prices.push, "send_owner_push", push):
            ok = card_prices.refresh_card(user["id"], look_card, fetch=search_with_image,
                                          image_fetch=lambda url: _pattern(1))
        self.assertTrue(ok["look"]["checked"], ok["look"])
        self.assertTrue(ok["look"]["ok"])
        self.assertEqual(ok["flags"], [])
        self.assertEqual(mail2.call_count, 0)

    def test_start_refresh_for_checks_qualifying_cards_only(self):
        alice = {"id": "alice-id", "email": "alice@example.com", "name": "Alice"}
        profiles.save_profile(alice)
        good = accounts.add(alice["id"], {
            "game": "sports", "set": "Basketball Stickers", "number": "1",
            "name": "Kareem Abdul-Jabbar", "year": "1986-87", "scale": "bgs",
            "grade": 7.5, "side": "front"})[0]
        low = accounts.add(alice["id"], {
            "game": "sports", "set": "Basketball Stickers", "number": "9",
            "name": "Low Card", "year": "1986-87", "scale": "bgs",
            "grade": 5.5, "side": "front"})[0]
        cards = accounts.read(alice["id"])
        refresh = unittest.mock.Mock(return_value={"flags": []})
        with unittest.mock.patch.object(card_prices, "refresh_card", refresh):
            self.assertTrue(card_prices.start_refresh_for(alice["id"], cards, good["id"],
                                                          background=False))
            self.assertFalse(card_prices.start_refresh_for(alice["id"], cards, low["id"],
                                                           background=False))
        self.assertEqual(refresh.call_count, 1)
        self.assertEqual(refresh.call_args[0][0], alice["id"])
        self.assertEqual(refresh.call_args[0][1]["name"], "Kareem Abdul-Jabbar")


if __name__ == "__main__":
    unittest.main()
