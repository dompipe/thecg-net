"""The app asks CardSight through the cardsightai package, and falls back when it is missing."""

import io
import json
import os
import sys
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from grader import identify, market, sdk  # noqa: E402

CARD = {"detections": [{"confidence": "High", "card": {"name": "Alakazam", "number": "1",
                                                       "set": "Base", "year": "1999"}}],
        "detectedCount": 1}


class FakeAnswer:
    def __init__(self, payload):
        self.body = json.dumps(payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return self.body


class IdentifyThroughSdkTest(unittest.TestCase):
    def test_the_package_makes_the_call(self):
        with unittest.mock.patch.object(sdk, "have", return_value=True), \
                unittest.mock.patch.object(sdk, "identify_card", return_value=(200, CARD)) as call:
            got = identify._post(b"jpeg bytes", "key")
        self.assertEqual(got, CARD)
        self.assertEqual(call.call_args[0][0], b"jpeg bytes")

    def test_a_used_up_limit_is_a_plain_message(self):
        with unittest.mock.patch.object(sdk, "have", return_value=True), \
                unittest.mock.patch.object(sdk, "identify_card", return_value=(429, {})):
            with self.assertRaises(identify.IdentifyError) as got:
                identify._post(b"jpeg bytes", "key")
        self.assertIn("monthly limit", str(got.exception))

    def test_a_bad_key_is_a_plain_message(self):
        with unittest.mock.patch.object(sdk, "have", return_value=True), \
                unittest.mock.patch.object(sdk, "identify_card", return_value=(401, {})):
            with self.assertRaises(identify.IdentifyError) as got:
                identify._post(b"jpeg bytes", "key")
        self.assertIn("not valid", str(got.exception))

    def test_an_answer_the_api_refused_keeps_its_words(self):
        body = {"error": "No image file provided"}
        with unittest.mock.patch.object(sdk, "have", return_value=True), \
                unittest.mock.patch.object(sdk, "identify_card", return_value=(400, body)):
            with self.assertRaises(identify.IdentifyError) as got:
                identify._post(b"jpeg bytes", "key")
        self.assertIn("400", str(got.exception))
        self.assertIn("No image file provided", str(got.exception))

    def test_no_answer_says_so(self):
        def down(*args, **kwargs):
            raise sdk.SdkDown("timed out")

        with unittest.mock.patch.object(sdk, "have", return_value=True), \
                unittest.mock.patch.object(sdk, "identify_card", side_effect=down):
            with self.assertRaises(identify.IdentifyError) as got:
                identify._post(b"jpeg bytes", "key")
        self.assertIn("could not be reached", str(got.exception))

    def test_without_the_package_the_app_makes_the_call_itself(self):
        with unittest.mock.patch.object(sdk, "have", return_value=False), \
                unittest.mock.patch("urllib.request.urlopen", return_value=FakeAnswer(CARD)):
            got = identify._post(b"jpeg bytes", "key")
        self.assertEqual(got, CARD)


class MarketThroughSdkTest(unittest.TestCase):
    def test_the_catalog_read_goes_through_the_package(self):
        rows = {"cards": [{"id": "abc", "name": "Alakazam"}]}
        with unittest.mock.patch.object(sdk, "have", return_value=True), \
                unittest.mock.patch.object(sdk, "catalog_cards", return_value=(200, rows)) as call:
            got = market._get("/v1/catalog/cards", "key", 30, name="Alakazam", number="1")
        self.assertEqual(got, rows)
        self.assertEqual(call.call_args[1]["name"], "Alakazam")

    def test_a_card_that_is_not_listed_is_an_empty_answer(self):
        with unittest.mock.patch.object(sdk, "have", return_value=True), \
                unittest.mock.patch.object(sdk, "card_pricing", return_value=(404, {})):
            got = market._get("/v1/pricing/abc", "key", 30, period="90d")
        self.assertEqual(got, {})

    def test_no_answer_is_a_market_error(self):
        def down(*args, **kwargs):
            raise sdk.SdkDown("timed out")

        with unittest.mock.patch.object(sdk, "have", return_value=True), \
                unittest.mock.patch.object(sdk, "card_population", side_effect=down):
            with self.assertRaises(market.MarketError) as got:
                market._get("/v1/population/card/abc", "key", 30)
        self.assertIn("could not be reached", str(got.exception))

    def test_without_the_package_the_app_makes_the_call_itself(self):
        with unittest.mock.patch.object(sdk, "have", return_value=False), \
                unittest.mock.patch("urllib.request.urlopen",
                                    return_value=FakeAnswer({"cardId": "abc"})):
            got = market._get("/v1/population/card/abc", "key", 30)
        self.assertEqual(got, {"cardId": "abc"})


class UploadShapeTest(unittest.TestCase):
    def test_the_picture_is_sent_as_a_named_jpeg_file(self):
        # Without the name and the type CardSight answers 400, "No image file
        # provided", so the body must carry both.
        body = sdk._upload(b"jpeg bytes")
        self.assertEqual(body.image.file_name, "card.jpg")
        self.assertEqual(body.image.mime_type, "image/jpeg")
        self.assertEqual(body.image.payload.read(), b"jpeg bytes")


if __name__ == "__main__":
    unittest.main()
