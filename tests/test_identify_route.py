"""The identify route sends the picture itself, never an address, to CardSight."""

import base64
import io
import os
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as flask_app  # noqa: E402
from grader import agreements  # noqa: E402


def small_jpeg() -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (300, 420), (40, 90, 160)).save(buf, "JPEG", quality=90)
    return buf.getvalue()


class IdentifyRouteTest(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        patcher = unittest.mock.patch.dict(os.environ, {"CARDER_DATA": self._temp.name})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = flask_app.app.test_client()
        with self.client.session_transaction() as sess:
            sess["agreed"] = agreements.JOIN_VERSION
            sess["user"] = {"id": "identify-route-user", "email": "route@example.com",
                            "name": "Route User"}
        self.jpeg = small_jpeg()
        self.data_url = "data:image/jpeg;base64," + base64.b64encode(self.jpeg).decode()

    def post(self, body):
        with unittest.mock.patch.object(flask_app.identify, "read") as read:
            read.return_value = {"name": "Kareem Abdul-Jabbar", "number": "1"}
            res = self.client.post("/api/identify", json=body)
        return res, read

    def test_the_picture_from_the_page_is_attached(self):
        res, read = self.post({"image": self.data_url})
        self.assertEqual(res.status_code, 200)
        raw = read.call_args[0][0]
        # Bytes were handed over, not a path and not an address.
        self.assertIsInstance(raw, bytes)
        self.assertTrue(raw.startswith(b"\xff\xd8"), raw[:8])

    def test_a_picture_address_downloads_nothing(self):
        # The download of pictures is gone: an address alone is not a photo, and
        # the app must not fetch it. This is the test that catches it coming back.
        self.assertFalse(hasattr(flask_app, "fetch_photo"))
        res, read = self.post({"image_url": "https://example.com/a.jpg"})
        self.assertEqual(res.status_code, 400)
        self.assertIn("no image", res.get_json()["error"])
        read.assert_not_called()

    def test_the_card_on_its_own_is_handed_over_as_the_crop(self):
        from PIL import Image

        buf = io.BytesIO()
        Image.new("RGB", (300, 420), (200, 200, 200)).save(buf, "JPEG", quality=90)
        card = buf.getvalue()
        crop_url = "data:image/png;base64," + base64.b64encode(card).decode()
        res, read = self.post({"image": self.data_url, "crop": crop_url})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(read.call_args[0][0], self.jpeg)
        self.assertEqual(read.call_args.kwargs.get("crop"), card)

    def test_the_card_on_its_own_is_enough_when_the_photo_is_left_out(self):
        crop_url = "data:image/png;base64," + base64.b64encode(self.jpeg).decode()
        res, read = self.post({"image": "", "crop": crop_url})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(read.call_args[0][0], self.jpeg)
        # It is the photo on its own, so it is not sent twice.
        self.assertIsNone(read.call_args.kwargs.get("crop"))

    def test_no_picture_at_all_is_a_400(self):
        res, read = self.post({"image": "tiny"})
        self.assertEqual(res.status_code, 400)
        read.assert_not_called()

    def test_a_kept_photo_can_be_used_by_name(self):
        from grader import pictures

        saved = pictures.save("identify-route-user", self.jpeg, "front")
        res, read = self.post({"photo": saved.name})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(read.call_args[0][0], self.jpeg)

    def test_a_kept_photo_and_crop_are_both_sent(self):
        from PIL import Image
        from grader import pictures

        saved = pictures.save("identify-route-user", self.jpeg, "front")
        buf = io.BytesIO()
        Image.new("RGB", (300, 420), (200, 200, 200)).save(buf, "JPEG", quality=90)
        card = buf.getvalue()
        crop_url = "data:image/png;base64," + base64.b64encode(card).decode()
        res, read = self.post({"photo": saved.name, "crop": crop_url})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(read.call_args[0][0], self.jpeg)
        self.assertEqual(read.call_args.kwargs.get("crop"), card)

    def test_another_users_photo_name_is_refused(self):
        from grader import pictures

        saved = pictures.save("some-other-user", self.jpeg, "front")
        res, read = self.post({"photo": saved.name})
        self.assertEqual(res.status_code, 400)
        self.assertIn("no image", res.get_json()["error"])
        read.assert_not_called()

    def test_photo_hashes_list_only_my_photos(self):
        from grader import pictures

        saved = pictures.save("identify-route-user", self.jpeg, "front")
        res = self.client.get("/api/photos")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json()["photos"],
                         [{"hash": pictures.digest(self.jpeg), "name": saved.name}])
        anon = flask_app.app.test_client()
        res = anon.get("/api/photos")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json()["photos"], [])


if __name__ == "__main__":
    unittest.main()
