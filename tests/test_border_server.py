"""Server border checks and Sports Card Pro number checklists."""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as web  # noqa: E402
from grader import accounts, agreements, border_id, card_catalog, pictures, profiles  # noqa: E402
from PIL import Image  # noqa: E402


def small_png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (20, 28), (40, 90, 160)).save(buf, "PNG")
    return buf.getvalue()


class BorderServerTest(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self._env = unittest.mock.patch.dict(os.environ, {"CARDER_DATA": self._temp.name})
        self._env.start()
        self.addCleanup(self._env.stop)

    def test_identify_many_runs_four_cards_at_a_time_and_keeps_order(self):
        lock = threading.Lock()
        active = {"now": 0, "max": 0}
        seen = []

        def fake_identify(image, model=None, top=3):
            with lock:
                active["now"] += 1
                active["max"] = max(active["max"], active["now"])
                seen.append(image)
            time.sleep(0.04)
            with lock:
                active["now"] -= 1
            return {"known": True, "sport": "basketball", "year": "1986",
                    "maker": "fleer", "score": 1.0, "matches": [], "box": [],
                    "quality": 1.0, "image": image}

        with unittest.mock.patch.object(border_id, "identify", side_effect=fake_identify):
            got = border_id.identify_many(list(range(8)), workers=4, model={})
        self.assertEqual([row["image"] for row in got], list(range(8)))
        self.assertEqual(active["max"], 4)
        self.assertEqual(sorted(seen), list(range(8)))

    def test_border_check_endpoint_returns_ids_for_each_photo(self):
        fake = [
            {"known": True, "sport": "basketball", "year": "1986", "maker": "fleer",
             "score": 0.99, "matches": [], "box": [], "quality": 1.0},
            {"known": False, "sport": "", "year": "", "maker": "",
             "score": 0.2, "matches": [], "box": [], "quality": 1.0},
        ]
        client = web.app.test_client()
        with unittest.mock.patch.object(web.border_id, "identify_many", return_value=fake) as many:
            res = client.post("/api/border/check", data={
                "photos": [(io.BytesIO(small_png()), "one.png"),
                           (io.BytesIO(small_png()), "two.png")],
            }, content_type="multipart/form-data")
        self.assertEqual(res.status_code, 200)
        body = res.get_json()
        self.assertEqual(body["count"], 2)
        self.assertEqual(body["results"][0]["ids"],
                         {"sport": "basketball", "year": "1986", "maker": "fleer"})
        self.assertEqual(body["results"][0]["id"], "basketball-1986-fleer")
        self.assertEqual(body["results"][1]["ids"], {})
        self.assertEqual(many.call_args.kwargs.get("workers"), 4)
        self.assertEqual(len(many.call_args.args[0]), 2)

    def test_number_lookup_calls_sports_card_pro_and_keeps_number_name_map(self):
        search = {"products": [
            {"id": "72584", "productName": "Michael Jordan #57",
             "consoleName": "Basketball Cards 1986 Fleer", "consoleUid": "G155",
             "imageUri": "https://images.sportscardspro.com/p-72584.jpg"},
            {"id": "13720850", "productName": "Michael Jordan [20th Anniversary] #57",
             "consoleName": "Basketball Cards 1986 Fleer", "consoleUid": "G155"},
        ]}
        calls = []

        def fetch(url):
            calls.append(url)
            if "api/search" in url:
                return json.dumps(search)
            return "<html>card page</html>"

        details = {"name": "Michael Jordan", "year": "1986", "maker": "Fleer",
                   "number": "57", "set": "1986 Fleer"}
        with unittest.mock.patch.object(card_catalog.card_prices, "page_card_details",
                                        return_value=details):
            got = card_catalog.lookup_card_number("basketball", "1986", "Fleer", "#57",
                                                  fetch=fetch)
        self.assertTrue(got["ok"])
        self.assertEqual(got["card"]["name"], "Michael Jordan")
        self.assertEqual(got["card"]["number"], "57")
        self.assertEqual(got["checklist"], {"57": "Michael Jordan"})
        self.assertTrue(any("Basketball+Cards+1986+Fleer+%2357" in url or
                            "Basketball%20Cards%201986%20Fleer%20%2357" in url
                            for url in calls))
        folder = card_catalog.set_folder("basketball", "1986", "Fleer")
        files = [path for path in folder.glob("*.json") if path.name != "_sets.json"]
        self.assertEqual(len(files), 1)
        self.assertEqual(json.loads(files[0].read_text(encoding="utf-8")),
                         {"57": "Michael Jordan"})

        # A second lookup uses the kept checklist and does not call Sports Card Pro.
        calls.clear()
        got_again = card_catalog.lookup_card_number("basketball", "1986", "Fleer", "57",
                                                    fetch=fetch)
        self.assertTrue(got_again["ok"])
        self.assertTrue(got_again["cached"])
        self.assertEqual(got_again["card"]["name"], "Michael Jordan")
        self.assertEqual(calls, [])

    def test_number_lookup_without_sport_and_cache_finds_the_sport(self):
        search = {"products": [
            {"id": "72584", "productName": "Michael Jordan #57",
             "consoleName": "Basketball Cards 1986 Fleer", "consoleUid": "G155"},
        ]}
        calls = []

        def fetch(url):
            calls.append(url)
            if "api/search" in url:
                return json.dumps(search)
            return "<html>card page</html>"

        details = {"name": "Michael Jordan", "year": "1986", "maker": "Fleer",
                   "number": "57", "set": "1986 Fleer"}
        with unittest.mock.patch.object(card_catalog.card_prices, "page_card_details",
                                        return_value=details):
            got = card_catalog.lookup_card_number("", "1986", "Fleer", "57", fetch=fetch)
        self.assertTrue(got["ok"])
        self.assertEqual(got["card"]["sport"], "basketball")
        self.assertEqual(got["card"]["name"], "Michael Jordan")
        self.assertTrue(any("1986%20Fleer%20%2357" in url for url in calls))
        calls.clear()
        again = card_catalog.lookup_card_number("", "1986", "Fleer", "57", fetch=fetch)
        self.assertTrue(again["ok"])
        self.assertTrue(again["cached"])
        self.assertEqual(again["card"]["sport"], "basketball")
        self.assertEqual(calls, [])

    def test_number_lookup_with_name_finds_card_when_border_is_missing(self):
        search = {"products": [
            {"id": "72584", "productName": "Michael Jordan #57",
             "consoleName": "Basketball Cards 1986 Fleer", "consoleUid": "G155",
             "imageUri": "https://images.sportscardspro.com/p-72584.jpg"},
            {"id": "13720850", "productName": "Michael Jordan [20th Anniversary] #57",
             "consoleName": "Basketball Cards 1986 Fleer", "consoleUid": "G155"},
        ]}
        calls = []

        def fetch(url):
            calls.append(url)
            if "api/search" in url:
                return json.dumps(search)
            return "<html>card page</html>"

        details = {"name": "Michael Jordan", "year": "1986", "maker": "Fleer",
                   "number": "57", "set": "1986 Fleer"}
        with unittest.mock.patch.object(card_catalog.card_prices, "page_card_details",
                                        return_value=details):
            got = card_catalog.lookup_card_number(
                "", "", "", "57", name="Michael Jordan", fetch=fetch)
        self.assertTrue(got["ok"], got)
        self.assertFalse(got["cached"])
        card = got["card"]
        self.assertEqual(card["name"], "Michael Jordan")
        self.assertEqual(card["sport"], "basketball")
        self.assertEqual(card["year"], "1986")
        self.assertEqual(card["maker"], "Fleer")
        self.assertEqual(card["set"], "1986 Fleer")
        self.assertEqual(card["number"], "57")
        self.assertTrue(any("Michael+Jordan+57" in url or "Michael%20Jordan%2057" in url
                            for url in calls))
        calls.clear()
        again = card_catalog.lookup_card_number("", "1986", "Fleer", "57", fetch=fetch)
        self.assertTrue(again["ok"])
        self.assertTrue(again["cached"])
        self.assertEqual(again["card"]["name"], "Michael Jordan")
        self.assertEqual(calls, [])

    def test_saved_border_result_is_remembered_for_later_checks(self):
        alice = {"id": "alice-id", "email": "alice@example.com", "name": "Alice"}
        profiles.save_profile(alice)
        agreements.record(alice)
        avatar = pictures.save(alice["id"], small_png(), "front")
        card = accounts.add(alice["id"], {
            "game": "sports", "set": "", "number": "57", "name": "",
            "year": "", "maker": "", "scale": "bgs", "grade": 9.0,
            "side": "front", "photo": avatar.name,
        }, side="front")[0]
        client = web.app.test_client()
        with client.session_transaction() as sess:
            sess["user"] = alice
            sess["agreed"] = agreements.JOIN_VERSION
        fake = [{"known": True, "sport": "basketball", "year": "1986",
                 "maker": "fleer", "score": 0.99, "matches": [], "box": [],
                 "quality": 1.0}]
        with unittest.mock.patch.object(web.border_id, "identify_many", return_value=fake) as many:
            first = client.post("/api/card/border/%s" % card["id"])
        self.assertEqual(first.status_code, 200)
        self.assertFalse(first.get_json()["cached"])
        self.assertEqual(many.call_count, 1)
        cache = accounts.root() / card_catalog.BORDER_FOLDER / card_catalog.BORDER_CACHE_FILE
        self.assertTrue(cache.is_file())
        saved = json.loads(cache.read_text(encoding="utf-8"))
        key = card_catalog.photo_key(pictures.folder(alice["id"]).joinpath(avatar.name).read_bytes())
        self.assertIn(key, saved)
        with unittest.mock.patch.object(web.border_id, "identify_many",
                                        side_effect=AssertionError("border finder ran again")):
            second = client.post("/api/card/border/%s" % card["id"])
        self.assertEqual(second.status_code, 200)
        body = second.get_json()
        self.assertTrue(body["cached"])
        self.assertTrue(body["known"])
        self.assertEqual(body["ids"],
                         {"sport": "basketball", "year": "1986", "maker": "fleer"})

    def test_card_details_check_runs_value_description_photo_check_now(self):
        alice = {"id": "alice-id", "email": "alice@example.com", "name": "Alice"}
        profiles.save_profile(alice)
        agreements.record(alice)
        avatar = pictures.save(alice["id"], small_png(), "front")
        card = accounts.add(alice["id"], {
            "game": "sports", "set": "Basketball Stickers", "number": "1",
            "name": "Kareem Abdul-Jabbar", "year": "1986-87", "scale": "bgs",
            "grade": 7.5, "side": "front", "photo": avatar.name,
        }, side="front")[0]
        client = web.app.test_client()
        with client.session_transaction() as sess:
            sess["user"] = alice
            sess["agreed"] = agreements.JOIN_VERSION
        record = {
            "matched": True, "product_id": "90916",
            "product": "Kareem Abdul-Jabbar #1",
            "set_name": "Basketball Cards 1986 Fleer Sticker",
            "source": "Groq", "price_source": "Groq", "price_site": "eBay sold",
            "url": "https://www.ebay.com/itm/123",
            "scp_url": "https://www.sportscardspro.com/game/90916",
            "price": 1234.56, "grade_label": "Grade 7", "note": "",
            "info": {"checked": True, "ok": True, "mismatches": []},
            "look": {"checked": True, "ok": False,
                     "mismatches": ["look: the card picture does not look like the Sports Card Pro picture"]},
            "flags": ["look: the card picture does not look like the Sports Card Pro picture"],
        }
        fake = [{"known": True, "sport": "basketball", "year": "1986-87",
                 "maker": "fleer", "score": 0.95, "matches": [], "box": [],
                 "quality": 1.0}]
        with unittest.mock.patch.object(web.card_prices, "start_refresh_for") as bg, \
                unittest.mock.patch.object(web.card_prices, "check_saved_card",
                                           return_value=record) as check, \
                unittest.mock.patch.object(web.border_id, "identify_many",
                                           return_value=fake):
            res = client.post("/api/card/details/%s" % card["id"],
                              json={"price": "50.00", "check": True})
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        body = res.get_json()
        self.assertTrue(body["ok"])
        self.assertEqual(bg.call_count, 0)
        self.assertEqual(check.call_count, 1)
        self.assertEqual(check.call_args.args[0], alice["id"])
        got = body["check"]
        self.assertTrue(got["matched"])
        self.assertEqual(got["price_text"], "$1,234.56")
        self.assertEqual(got["grade_label"], "Grade 7")
        self.assertEqual(got["price_source"], "Groq")
        self.assertEqual(got["source_site"], "eBay sold")
        self.assertEqual(got["url"], "https://www.ebay.com/itm/123")
        self.assertEqual(got["scp_url"], "https://www.sportscardspro.com/game/90916")
        self.assertTrue(got["info"]["ok"])
        self.assertFalse(got["look"]["ok"])
        self.assertTrue(got["border"]["known"])
        cache = accounts.root() / card_catalog.BORDER_FOLDER / card_catalog.BORDER_CACHE_FILE
        self.assertTrue(cache.is_file())

    def test_card_border_endpoint_uses_own_saved_photo(self):
        alice = {"id": "alice-id", "email": "alice@example.com", "name": "Alice"}
        profiles.save_profile(alice)
        agreements.record(alice)
        avatar = pictures.save(alice["id"], small_png(), "front")
        card = accounts.add(alice["id"], {
            "game": "sports", "set": "", "number": "57", "name": "",
            "year": "", "maker": "", "scale": "bgs", "grade": 9.0,
            "side": "front", "photo": avatar.name,
        }, side="front")[0]
        client = web.app.test_client()
        with client.session_transaction() as sess:
            sess["user"] = alice
            sess["agreed"] = agreements.JOIN_VERSION
        fake = [{"known": True, "sport": "basketball", "year": "1986",
                 "maker": "fleer", "score": 0.99, "matches": [], "box": [],
                 "quality": 1.0}]
        with unittest.mock.patch.object(web.border_id, "identify_many", return_value=fake) as many:
            res = client.post("/api/card/border/%s" % card["id"])
        self.assertEqual(res.status_code, 200)
        body = res.get_json()
        self.assertTrue(body["known"])
        self.assertEqual(body["ids"],
                         {"sport": "basketball", "year": "1986", "maker": "fleer"})
        self.assertEqual(many.call_args.kwargs.get("workers"), 4)
        self.assertEqual(len(many.call_args.args[0]), 1)
        self.assertEqual(web.app.test_client().post(
            "/api/card/border/%s" % card["id"]).status_code, 401)

    def test_card_form_has_border_and_number_hooks(self):
        html = (Path(web.__file__).resolve().parent / "templates" / "_card.html").read_text(encoding="utf-8")
        self.assertIn("card-details-form", html)
        self.assertIn("card-fill-name", html)
        self.assertIn("card-check-card", html)
        self.assertIn("card-check-result", html)
        script = (Path(web.__file__).resolve().parent / "static" / "trade.js").read_text(encoding="utf-8")
        self.assertIn("/api/card/border/", script)
        self.assertIn("/api/card/number", script)
        self.assertIn("/api/card/details/", script)
        self.assertIn("card-check-card", script)

    def test_card_number_endpoint_fills_card_information(self):
        result = {"ok": True, "cached": False,
                  "card": {"name": "Michael Jordan", "sport": "basketball",
                           "year": "1986", "maker": "fleer", "set": "1986 Fleer",
                           "number": "57", "product_id": "72584",
                           "product": "Michael Jordan #57", "image": "", "url": ""},
                  "checklist": {"57": "Michael Jordan"}, "note": ""}
        client = web.app.test_client()
        with unittest.mock.patch.object(web.card_catalog, "lookup_card_number",
                                        return_value=result) as lookup:
            res = client.post("/api/card/number", json={
                "sport": "basketball", "year": "1986", "maker": "fleer", "number": "57",
                "name": "Michael Jordan"})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json()["card"]["name"], "Michael Jordan")
        self.assertEqual(lookup.call_args.args, ("basketball", "1986", "fleer", "57"))
        self.assertEqual(lookup.call_args.kwargs.get("name"), "Michael Jordan")
        missing = client.post("/api/card/number", json={
            "sport": "basketball", "year": "1986", "maker": "fleer", "number": ""})
        self.assertEqual(missing.status_code, 400)


if __name__ == "__main__":
    unittest.main()
