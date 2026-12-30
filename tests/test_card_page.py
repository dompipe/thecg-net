"""The card page, and the image store that is no longer there."""

import io
import json
import os
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as web  # noqa: E402
from grader import agreements, card_prices, pictures, profiles  # noqa: E402


class CardPageTest(unittest.TestCase):
    def setUp(self):
        self.client = web.app.test_client()

    def test_the_page_opens_with_no_card(self):
        res = self.client.get("/card")
        self.assertEqual(res.status_code, 200)
        self.assertIn(b"No card yet", res.data)

    def test_the_page_shows_a_card_and_its_estimate(self):
        res = self.client.get("/card?number=127&year=1986&set=1986-87+Fleer&grade=9.5")
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)
        self.assertIn("127", html)
        self.assertIn("This card (estimate)", html)
        self.assertIn("9.5", html)

    def test_the_cardsight_routes_are_gone(self):
        for url in ("/api/identify", "/api/market"):
            self.assertEqual(self.client.post(url, json={}).status_code, 404, url)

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

    def test_the_grader_page_has_no_cardsight_controls(self):
        html = web.app.test_client().get("/").get_data(as_text=True)
        self.assertNotIn('id="btn-identify"', html)
        self.assertNotIn("CardSight", html)
        self.assertNotIn("card-chart.js", html)


def small_picture():
    from PIL import Image

    image = Image.new("RGB", (32, 45), (200, 30, 30))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


GROQ_CARD = {"ok": True, "name": "Kareem Abdul-Jabbar", "kind": "player",
             "year": "1986-87", "maker": "Fleer",
             "set": "Basketball Stickers", "sport": "basketball",
             "number": "1", "designation": "", "confidence": "high",
             "note": ""}


class CardPagePhotoTest(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self._env = unittest.mock.patch.dict(os.environ, {
            "CARDER_DATA": self._temp.name,
            "CARDER_SITE_URL": "https://thecg.net",
            "GROQ_API_KEY": "",
            "CARDER_GROQ_API_KEY": "",
        })
        self._env.start()
        self.addCleanup(self._env.stop)
        self.alice = {"id": "alice-id", "email": "alice@example.com",
                      "name": "Alice"}
        profiles.save_profile(self.alice)
        agreements.record(self.alice)
        self.photo = pictures.save(self.alice["id"], small_picture(), "front").name

    def client(self, signed_in=True):
        client = web.app.test_client()
        if signed_in:
            with client.session_transaction() as sess:
                sess["user"] = self.alice
                sess["agreed"] = agreements.JOIN_VERSION
        return client

    def test_groq_fills_the_card_page_and_sets_the_meta_and_og_image(self):
        os.environ["GROQ_API_KEY"] = "g"
        with unittest.mock.patch.object(card_prices, "picture_check",
                                        return_value=dict(GROQ_CARD)) as check:
            res = self.client().get("/card?grade=6&photo=" + self.photo)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(check.call_count, 1)
        html = res.get_data(as_text=True)
        self.assertIn("Kareem Abdul-Jabbar", html)
        self.assertIn("1986-87", html)
        self.assertIn("Basketball Stickers", html)
        self.assertIn("Fleer", html)
        self.assertIn('<meta name="description" content="1986-87 Basketball Stickers '
                      'Fleer Kareem Abdul-Jabbar #1 trading card and estimated grade 6 '
                      'from photos on The Card Game.', html)
        self.assertIn('<meta property="og:image" content="https://thecg.net/card/photo/%s">'
                      % self.photo, html)
        self.assertIn('class="cp-photo"', html)
        self.assertIn("https://thecg.net/card/photo/" + self.photo, html)

    def test_the_picture_check_is_remembered_for_other_viewers(self):
        os.environ["GROQ_API_KEY"] = "g"
        with unittest.mock.patch.object(card_prices, "picture_check",
                                        return_value=dict(GROQ_CARD)):
            self.client().get("/card?grade=6&photo=" + self.photo)
        anon = self.client(signed_in=False)
        with unittest.mock.patch.object(card_prices, "picture_check",
                                        side_effect=AssertionError("called again")):
            res = anon.get("/card?grade=6&photo=" + self.photo)
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)
        self.assertIn("Kareem Abdul-Jabbar", html)
        self.assertIn('<meta property="og:image" content="https://thecg.net/card/photo/%s">'
                      % self.photo, html)

    def test_the_card_page_keeps_typed_fields_over_the_picture_check(self):
        os.environ["GROQ_API_KEY"] = "g"
        with unittest.mock.patch.object(card_prices, "picture_check",
                                        return_value=dict(GROQ_CARD)) as check:
            res = self.client().get("/card?name=Pikachu&number=58&grade=9.5")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(check.call_count, 0)
        self.assertIn("Pikachu", res.get_data(as_text=True))
        self.assertIn('<meta property="og:image" content="https://thecg.net/static/og-image.png">',
                      res.get_data(as_text=True))

    def test_card_photo_serves_a_kept_photo_and_404s_otherwise(self):
        anon = self.client(signed_in=False)
        self.assertEqual(anon.get("/card/photo/" + self.photo).status_code, 200)
        self.assertEqual(anon.get("/card/photo/nope.png").status_code, 404)
        self.assertEqual(anon.get("/card/photo/..%2Fsecret.png").status_code, 404)

    def test_the_grader_card_page_button_sends_the_kept_photo(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "static", "app.js"), encoding="utf-8") as fh:
            script = fh.read()
        self.assertIn("photo: photoName", script)


if __name__ == "__main__":
    unittest.main()
