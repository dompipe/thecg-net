"""Groq reads the player or character name from a saved card picture."""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as web  # noqa: E402
from grader import accounts, agreements, card_prices, profiles  # noqa: E402


def make_picture():
    from PIL import Image

    image = Image.new("RGB", (64, 90), (200, 30, 30))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


class FakeAnswer:
    def __init__(self, content):
        self._body = json.dumps(
            {"choices": [{"message": {"content": content}}]}).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return self._body


class PictureNameTest(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self._patch = unittest.mock.patch.dict(os.environ, {
            "CARDER_DATA": self._temp.name,
            "GROQ_API_KEY": "",
            "CARDER_GROQ_API_KEY": "",
            "GROQ_VISION_MODEL": "",
        })
        self._patch.start()
        self.addCleanup(self._patch.stop)
        self.alice = {"id": "alice-id", "email": "alice@example.com", "name": "Alice"}
        profiles.save_profile(self.alice)
        agreements.record(self.alice)
        card = {"game": "sports", "set": "1986-87 Fleer", "number": "57",
                "name": "", "year": "1986-87", "scale": "psa", "grade": 9.0,
                "side": "front"}
        accounts.add(self.alice["id"], card, side="front")
        self.item_id = accounts.read(self.alice["id"])[0]["id"]

    def client(self, signed_in=True):
        client = web.app.test_client()
        if signed_in:
            with client.session_transaction() as sess:
                sess["user"] = self.alice
                sess["agreed"] = agreements.JOIN_VERSION
        return client

    def named_card(self, name):
        card = {"game": "games", "set": "Base Set", "number": "4",
                "name": name, "year": "1999", "scale": "psa", "grade": 9.0,
                "side": "front"}
        accounts.add(self.alice["id"], card, side="front")
        return next(row for row in accounts.read(self.alice["id"]) if row.get("name") == name)

    def test_vision_request_uses_groq_vision_model_and_image_data(self):
        sent = {}

        def fake_urlopen(req, timeout=0):
            sent["url"] = req.full_url
            sent["body"] = json.loads(req.data.decode("utf-8"))
            return FakeAnswer(json.dumps({"name": "Michael Jordan", "kind": "player",
                                          "confidence": "high", "note": "Bulls jersey"}))

        os.environ["GROQ_API_KEY"] = "g"
        with unittest.mock.patch.object(card_prices.urllib.request, "urlopen", fake_urlopen):
            answer = card_prices.groq_vision(
                card_prices._picture_name_messages("data:image/jpeg;base64,AAAA"))
        self.assertEqual(sent["url"], card_prices.GROQ_URL)
        self.assertEqual(sent["body"]["model"], "qwen/qwen3.8-27b")
        self.assertEqual(sent["body"]["response_format"], {"type": "json_object"})
        content = sent["body"]["messages"][0]["content"]
        self.assertEqual(content[1]["type"], "image_url")
        self.assertEqual(content[1]["image_url"]["url"], "data:image/jpeg;base64,AAAA")
        self.assertIn("Michael Jordan", answer)

    def test_picture_name_check_reads_json_answer(self):
        seen = {}

        def completion(messages):
            seen["messages"] = messages
            return ("```json\n" + json.dumps({
                "name": "Pikachu", "kind": "character", "confidence": "high",
                "note": "yellow card"}) + "\n```")

        out = card_prices.picture_name_check(make_picture(), completion=completion)
        self.assertTrue(out["ok"])
        self.assertEqual(out["name"], "Pikachu")
        self.assertEqual(out["kind"], "character")
        self.assertEqual(out["confidence"], "high")
        content = seen["messages"][0]["content"]
        self.assertEqual(content[0]["type"], "text")
        self.assertTrue(content[1]["image_url"]["url"].startswith("data:image/jpeg;base64,"))

    def test_picture_name_check_without_key_or_name(self):
        out = card_prices.picture_name_check(make_picture())
        self.assertFalse(out["ok"])
        self.assertIn("Groq API key is not set", out["note"])
        out = card_prices.picture_name_check(b"not an image", completion=lambda m: "{}")
        self.assertFalse(out["ok"])
        self.assertIn("picture could not be read", out["note"])
        out = card_prices.picture_name_check(
            make_picture(),
            completion=lambda m: json.dumps({"name": "", "note": "No person on the card"}))
        self.assertFalse(out["ok"])
        self.assertEqual(out["note"], "No person on the card")

    def test_name_matches(self):
        self.assertTrue(card_prices.name_matches("Michael Jordan", "michael jordan"))
        self.assertTrue(card_prices.name_matches("Jordan", "Michael Jordan"))
        self.assertFalse(card_prices.name_matches("Michael Jordan", "Scottie Pippen"))
        self.assertFalse(card_prices.name_matches("", "Michael Jordan"))

    def test_route_requires_sign_in(self):
        res = self.client(signed_in=False).post("/api/card/picture-name/" + self.item_id)
        self.assertEqual(res.status_code, 401)

    def test_route_needs_a_saved_picture(self):
        res = self.client().post("/api/card/picture-name/" + self.item_id)
        self.assertEqual(res.status_code, 404)
        self.assertIn("no saved picture", res.get_json()["error"])

    def test_route_reports_missing_groq_key(self):
        with unittest.mock.patch.object(
                web, "_card_border_photo",
                return_value=({"id": self.item_id}, make_picture())):
            res = self.client().post("/api/card/picture-name/" + self.item_id)
        self.assertEqual(res.status_code, 503)
        self.assertIn("Groq", res.get_json()["error"])

    def test_route_fills_name_when_saved_name_is_empty(self):
        os.environ["GROQ_API_KEY"] = "g"
        answer = json.dumps({"name": "Michael Jordan", "kind": "player",
                             "confidence": "high", "note": "Bulls jersey"})
        with unittest.mock.patch.object(
                web, "_card_border_photo",
                return_value=({"id": self.item_id}, make_picture())), \
                unittest.mock.patch.object(card_prices, "groq_vision", return_value=answer):
            res = self.client().post("/api/card/picture-name/" + self.item_id)
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["name"], "Michael Jordan")
        self.assertEqual(data["kind"], "player")
        self.assertEqual(data["confidence"], "high")
        self.assertEqual(data["saved_name"], "")
        self.assertIsNone(data["match"])

    def test_route_flags_a_different_saved_name(self):
        os.environ["GROQ_API_KEY"] = "g"
        card = self.named_card("Scottie Pippen")
        answer = json.dumps({"name": "Michael Jordan", "kind": "player",
                             "confidence": "high", "note": ""})
        with unittest.mock.patch.object(
                web, "_card_border_photo",
                return_value=(card, make_picture())), \
                unittest.mock.patch.object(card_prices, "groq_vision", return_value=answer):
            res = self.client().post("/api/card/picture-name/" + card["id"])
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertEqual(data["saved_name"], "Scottie Pippen")
        self.assertFalse(data["match"])

    def test_route_matches_the_saved_name(self):
        os.environ["GROQ_API_KEY"] = "g"
        card = self.named_card("Pikachu")
        answer = json.dumps({"name": "Pikachu", "kind": "character",
                             "confidence": "high", "note": ""})
        with unittest.mock.patch.object(
                web, "_card_border_photo",
                return_value=(card, make_picture())), \
                unittest.mock.patch.object(card_prices, "groq_vision", return_value=answer):
            res = self.client().post("/api/card/picture-name/" + card["id"])
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertEqual(data["kind"], "character")
        self.assertTrue(data["match"])

    def test_card_form_has_the_picture_name_button(self):
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "templates", "_card.html")
        with open(path, encoding="utf-8") as fh:
            html = fh.read()
        self.assertIn("card-picture-name", html)
        self.assertIn("Check picture name", html)


if __name__ == "__main__":
    unittest.main()
