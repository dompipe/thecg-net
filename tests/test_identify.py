"""Check the CardSight reader: the key, the answer, and the grade on the label."""

import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from grader import agreements, identify

ANSWER = {
    "success": True,
    "detections": [
        {"confidence": "High", "zIndex": -1,
         "card": {"name": "Background card", "number": "9", "setName": "Other"}},
        {"confidence": "High", "zIndex": 0,
         "card": {"name": "Michael Jordan", "number": "57", "setName": "Fleer",
                  "releaseName": "Fleer", "year": "1986-87", "manufacturer": "Fleer",
                  "attributes": ["NBA-CHI"]},
         "grading": {"confidence": "High", "company": {"name": "PSA"},
                     "grade": {"value": "9", "condition": "MINT"},
                     "certNumber": "12345678",
                     "subgrades": {"centering": "9.5", "corners": "9"}}},
    ],
    "detectedCount": 2,
    "identifiedCount": 2,
}


class IdentifyTest(unittest.TestCase):
    def test_the_key_comes_from_the_environment_first(self):
        with mock.patch.dict(os.environ, {"CARDSIGHT_API_KEY": "abc"}):
            self.assertEqual(identify.api_key(), "abc")

    def test_no_key_is_an_error_with_a_clear_message(self):
        with mock.patch.object(identify, "api_key", return_value=""):
            with self.assertRaises(identify.IdentifyError) as caught:
                identify.read(b"x" * 100)
        self.assertIn("API key", str(caught.exception))

    def test_the_card_nearest_the_camera_is_the_one_read(self):
        with mock.patch.object(identify, "_post", return_value=ANSWER):
            found = identify.read(b"x" * 100, key="k")
        self.assertEqual(found["card"]["name"], "Michael Jordan")
        self.assertEqual(found["card"]["number"], "57")
        self.assertEqual(found["card"]["year"], "1986-87")

    def test_the_label_grade_is_read_in_the_words_on_the_label(self):
        with mock.patch.object(identify, "_post", return_value=ANSWER):
            found = identify.read(b"x" * 100, key="k")
        slab = found["grading"]
        self.assertEqual(slab["label"], "PSA 9 MINT")
        self.assertEqual(slab["company"], "PSA")
        self.assertEqual(slab["grade"], "9")
        self.assertEqual(slab["cert"], "12345678")
        self.assertEqual(slab["subgrades"], {"centering": "9.5", "corners": "9"})

    def test_a_bgs_label_tier_becomes_a_designation(self):
        def designation_for(grading):
            answer = {"success": True, "detections": [
                {"confidence": "High", "zIndex": 0, "card": {"name": "Card", "number": "1"},
                 "grading": grading}]}
            with mock.patch.object(identify, "_post", return_value=answer):
                return identify.read(b"x" * 100, key="k")["grading"]["designation"]

        base = {"company": {"name": "BGS"}, "grade": {"value": "10", "condition": "PRISTINE"}}
        self.assertEqual(designation_for(dict(base, labelTier="black")), "Black Label")
        self.assertEqual(designation_for(dict(base, labelTier="gold")), "Pristine")
        self.assertEqual(designation_for(dict(base, labelTier="new")), "")
        self.assertEqual(designation_for(dict(base, subgrades={
            "centering": "10", "corners": "10", "edges": "10", "surface": "9.5"})), "Pristine")
        self.assertEqual(designation_for(dict(base, subgrades={
            "centering": "10", "corners": "10", "edges": "10", "surface": "10"})), "Black Label")
        self.assertEqual(designation_for(dict(base, grade={"value": "9.5"}, subgrades={
            "centering": "10", "corners": "10", "edges": "10", "surface": "10"})), "")
        self.assertEqual(designation_for({"company": {"name": "PSA"}, "grade": {"value": "10"},
                                          "labelTier": "black"}), "")

    def test_a_card_with_no_slab_has_no_grade(self):
        answer = {"success": True, "detections": [{"confidence": "High", "zIndex": 0,
                                                   "card": {"name": "Pikachu", "number": "58"}}]}
        with mock.patch.object(identify, "_post", return_value=answer):
            found = identify.read(b"x" * 100, key="k")
        self.assertIsNone(found["grading"])

    def test_a_card_that_was_found_but_not_named_says_so(self):
        answer = {"success": False, "detectedCount": 1, "identifiedCount": 0}
        with mock.patch.object(identify, "_post", return_value=answer):
            with self.assertRaises(identify.IdentifyError) as caught:
                identify.read(b"x" * 100, key="k")
        self.assertIn("could not name it", str(caught.exception))

    def test_no_card_in_the_photo_says_so(self):
        with mock.patch.object(identify, "_post", return_value={"success": False, "detectedCount": 0}):
            with self.assertRaises(identify.IdentifyError) as caught:
                identify.read(b"x" * 100, key="k")
        self.assertIn("no card", str(caught.exception))

    def test_a_big_photo_is_refused_before_it_is_sent(self):
        with mock.patch.object(identify, "_post") as post:
            with self.assertRaises(identify.IdentifyError) as caught:
                identify.read(b"x" * (identify.MAX_BYTES + 1), key="k")
        self.assertIn("20 MB", str(caught.exception))
        post.assert_not_called()

    def test_the_route_answers_with_the_card_and_the_label_grade(self):
        import app as flask_app

        client = flask_app.app.test_client()
        with client.session_transaction() as sess:
            sess["agreed"] = agreements.JOIN_VERSION
            sess["user"] = {"id": "identify-user", "email": "identify@example.com",
                            "name": "Identify User"}
        with tempfile.TemporaryDirectory() as data_dir, \
                mock.patch.dict(os.environ, {"CARDER_DATA": data_dir}), \
                mock.patch.object(identify, "_post", return_value=ANSWER):
            res = client.post("/api/identify", json={"image": "data:image/png;base64," + "A" * 100})
        self.assertEqual(res.status_code, 200)
        body = res.get_json()
        self.assertEqual(body["card"]["number"], "57")
        self.assertEqual(body["grading"]["label"], "PSA 9 MINT")

    def test_the_card_data_comes_from_the_photo_answer(self):
        with mock.patch.object(identify, "_post", return_value=ANSWER):
            found = identify.read(b"x" * 100, key="k")
        self.assertEqual(found["card"]["set"], "Fleer")
        self.assertEqual(found["card"]["release"], "Fleer")
        self.assertEqual(found["card"]["maker"], "Fleer")

    def test_no_catalog_request_is_made(self):
        # The app reads one photo and nothing else: no catalog, no release read.
        with mock.patch.object(identify, "_post", return_value=ANSWER) as post, \
                mock.patch("urllib.request.urlopen") as urlopen:
            identify.read(b"x" * 100, key="k")
        self.assertEqual(post.call_count, 1)
        self.assertEqual(urlopen.call_count, 0)

    def test_a_small_photo_is_sent_larger(self):
        import io

        from PIL import Image

        buf = io.BytesIO()
        Image.new("RGB", (400, 560), (200, 200, 200)).save(buf, "JPEG")
        out = identify.prepare(buf.getvalue())
        picture = Image.open(io.BytesIO(out))
        self.assertGreaterEqual(max(picture.size), identify.MIN_SIDE)
        self.assertEqual(picture.format, "JPEG")

    def test_a_large_photo_is_sent_smaller(self):
        import io

        from PIL import Image

        buf = io.BytesIO()
        Image.new("RGB", (4000, 5600), (200, 200, 200)).save(buf, "JPEG")
        out = identify.prepare(buf.getvalue())
        picture = Image.open(io.BytesIO(out))
        self.assertLessEqual(max(picture.size), identify.MAX_SIDE)

    def test_a_photo_that_is_not_named_is_sent_again_half_again_as_large(self):
        import io

        from PIL import Image

        buf = io.BytesIO()
        Image.new("RGB", (400, 560), (180, 180, 180)).save(buf, "JPEG")
        sent = []
        nothing = {"success": False, "detectedCount": 1, "detections": []}
        named = {"success": True, "detections": [
            {"confidence": "High", "zIndex": 0, "card": {"name": "A Card", "number": "1"}}]}

        def post(image, key, timeout=identify.TIMEOUT):
            sent.append(Image.open(io.BytesIO(image)).size)
            return named if len(sent) == 2 else nothing

        with mock.patch.object(identify, "_post", side_effect=post):
            found = identify.read(buf.getvalue(), key="k")
        self.assertEqual(found["card"]["name"], "A Card")
        self.assertEqual(len(sent), 2)
        first, second = sent
        self.assertAlmostEqual(second[0] / first[0], identify.RETRY_SCALE, places=2)
        self.assertAlmostEqual(second[1] / first[1], identify.RETRY_SCALE, places=2)
        self.assertEqual(identify.RETRY_SCALE, 1.5)

    def test_the_photo_that_is_graded_is_never_resized(self):
        import io

        from PIL import Image

        buf = io.BytesIO()
        Image.new("RGB", (600, 840), (90, 90, 90)).save(buf, "JPEG")
        original = buf.getvalue()
        before = len(original)
        with mock.patch.object(identify, "_post", return_value=ANSWER):
            identify.read(original, key="k")
        self.assertEqual(len(original), before)  # the caller's bytes are untouched
        self.assertEqual(Image.open(io.BytesIO(original)).size, (600, 840))

    def test_the_retry_copy_is_a_canvas_half_again_as_large(self):
        import io

        from PIL import Image

        buf = io.BytesIO()
        Image.new("RGB", (400, 560), (200, 30, 30)).save(buf, "JPEG", quality=95)
        out = identify.spread(buf.getvalue())
        picture = Image.open(io.BytesIO(out))
        self.assertEqual(picture.size, (600, 840))          # 1.5x the photo
        self.assertAlmostEqual(picture.width / picture.height, 400 / 560, places=3)
        # The photo layer reaches the corners: the corner is the photo's own red,
        # not the dark backing colour of the canvas.
        corner = picture.getpixel((2, 2))
        self.assertTrue(all(abs(a - b) < 40 for a, b in zip(corner, (200, 30, 30))), corner)

    def test_spread_leaves_a_photo_it_cannot_read_alone(self):
        self.assertIsNone(identify.spread(b"not a picture at all"))

    def test_the_card_on_its_own_is_sent_before_the_whole_photo(self):
        import io

        from PIL import Image

        dark = io.BytesIO()
        Image.new("RGB", (400, 560), (30, 30, 30)).save(dark, "JPEG")
        light = io.BytesIO()
        Image.new("RGB", (300, 420), (210, 210, 210)).save(light, "JPEG")
        sent = []
        named = {"success": True, "detections": [
            {"confidence": "High", "zIndex": 0, "card": {"name": "A Card", "number": "1"}}]}

        def post(image, key, timeout=identify.TIMEOUT):
            picture = Image.open(io.BytesIO(image)).convert("RGB")
            sent.append(picture.getpixel((picture.width // 2, picture.height // 2))[0])
            return named

        with mock.patch.object(identify, "_post", side_effect=post):
            found = identify.read(dark.getvalue(), key="k", crop=light.getvalue())
        self.assertEqual(found["card"]["name"], "A Card")
        # The crop answered, so the whole photo was never sent: one call, and the
        # card on its own went first.
        self.assertEqual(len(sent), 1)
        self.assertGreater(sent[0], 128)

    def test_the_whole_photo_is_a_second_chance_when_the_crop_names_nothing(self):
        import io

        from PIL import Image

        dark = io.BytesIO()
        Image.new("RGB", (400, 560), (30, 30, 30)).save(dark, "JPEG")
        light = io.BytesIO()
        Image.new("RGB", (300, 420), (210, 210, 210)).save(light, "JPEG")
        nothing = {"success": False, "detectedCount": 1, "detections": []}
        named = {"success": True, "detections": [
            {"confidence": "High", "zIndex": 0, "card": {"name": "A Card", "number": "1"}}]}
        calls = []

        def post(image, key, timeout=identify.TIMEOUT):
            calls.append(image)
            return nothing if len(calls) == 1 else named

        with mock.patch.object(identify, "_post", side_effect=post):
            found = identify.read(dark.getvalue(), key="k", crop=light.getvalue())
        self.assertEqual(found["card"]["name"], "A Card")
        self.assertEqual(len(calls), 2)

    def test_the_route_needs_an_image(self):
        import app as flask_app

        client = flask_app.app.test_client()
        with client.session_transaction() as sess:
            sess["agreed"] = agreements.JOIN_VERSION
            sess["user"] = {"id": "identify-image-user", "email": "identify2@example.com",
                            "name": "Identify User"}
        with tempfile.TemporaryDirectory() as data_dir, \
                mock.patch.dict(os.environ, {"CARDER_DATA": data_dir}):
            res = client.post("/api/identify", json={})
        self.assertEqual(res.status_code, 400)


if __name__ == "__main__":
    unittest.main()
