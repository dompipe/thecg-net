"""PhotoDNA screening: upload blocks, quarantine records and staff review."""

from __future__ import annotations

import base64
import io
import json
import os
import stat
import sys
import tempfile
import time
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as web  # noqa: E402
from grader import accounts, agreements, chat, idcheck, profiles, safety  # noqa: E402


def small_png(size=8, colour=(30, 100, 170)) -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (size, size), colour).save(buf, "PNG")
    return buf.getvalue()


def photo_reply(matched=True):
    return {
        "ContentId": "test",
        "IsMatch": matched,
        "MatchDetails": {
            "AdvancedInfo": [],
            "MatchFlags": [{
                "AdvancedInfo": [{"Key": "MatchId", "Value": "104149"}],
                "Source": "Test",
            }],
        },
        "Status": {"Code": 3000, "Description": "OK", "Exception": None},
        "TrackingId": "tracking-1",
    }


class FakeResponse:
    def __init__(self, data):
        self.data = json.dumps(data).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return self.data


class SafetyTest(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self._patch = unittest.mock.patch.dict(os.environ, {"CARDER_DATA": self._temp.name})
        self._patch.start()
        self.addCleanup(self._patch.stop)
        os.environ.pop("PHOTODNA_API_KEY", None)
        os.environ.pop("PHOTODNA_API_KEY_FILE", None)
        os.environ.pop("PHOTODNA_FAIL_CLOSED", None)
        self.alice = {"id": "alice-id", "email": "alice@example.com", "name": "Alice"}
        self.bob = {"id": "bob-id", "email": "bob@example.com", "name": "Bob"}
        self.owner = {"id": "owner-id", "email": "baboonxiv@gmail.com", "name": "Owner"}
        for person in (self.alice, self.bob, self.owner):
            profiles.save_profile(person)
            agreements.record(person)
        self.alice_key = profiles.key(self.alice["id"])
        self.bob_key = profiles.key(self.bob["id"])

    def client_for(self, user=None):
        client = web.app.test_client()
        if user:
            with client.session_transaction() as sess:
                sess["user"] = user
                sess["agreed"] = agreements.JOIN_VERSION
        return client

    def add_card(self, user):
        base = {
            "game": "sports", "set": "Test Set", "number": "T1", "name": "Test Card",
            "year": "2000", "scale": "psa", "grade": 9.0, "side": "front",
            "subgrades": {}, "breakdown": {},
        }
        accounts.add(user["id"], dict(base, side="back"), side="back")
        front = accounts.add(user["id"], base, side="front")[0]
        accounts.set_for_sale(user["id"], front["id"], True)
        return front

    def alerts(self):
        return (
            unittest.mock.patch.object(safety.notify, "_send_owner_mail", return_value=False),
            unittest.mock.patch.object(safety.push, "send_owner_push", return_value=0),
        )

    def test_parse_response_accepts_only_a_clean_answer(self):
        good = safety.parse_response(json.dumps(photo_reply(False)))
        self.assertEqual(good["state"], "no_match")
        matched = safety.parse_response(json.dumps(photo_reply(True)))
        self.assertEqual(matched["state"], "match")
        self.assertEqual(matched["match_id"], "104149")
        bad = safety.parse_response(json.dumps({
            "Status": {"Code": 3001}, "IsMatch": False, "TrackingId": "t"}))
        self.assertEqual(bad["state"], "error")
        self.assertEqual(safety.parse_response("not json")["state"], "error")
        self.assertEqual(safety.parse_response(json.dumps({
            "Status": {"Code": 3000}}))["state"], "error")

    def test_scan_is_off_without_a_key(self):
        with unittest.mock.patch.object(safety.urllib.request, "urlopen") as urlopen:
            verdict = safety.scan(small_png(), "grader", user=self.alice)
        urlopen.assert_not_called()
        self.assertFalse(verdict["blocked"])
        self.assertEqual(verdict["state"], "off")
        self.assertEqual(safety.incidents(), [])

    def test_a_match_is_quarantined_recorded_and_alerted(self):
        raw = small_png()
        mail, push = self.alerts()
        with unittest.mock.patch.dict(os.environ, {"PHOTODNA_API_KEY": "test-key"}), \
                unittest.mock.patch.object(safety.urllib.request, "urlopen",
                                           return_value=FakeResponse(photo_reply(True))) as urlopen, \
                mail as mail_mock, push as push_mock:
            verdict = safety.scan(raw, "grader", user=self.alice,
                                  context={"route": "/api/analyze", "side": "front"},
                                  ip="192.0.2.5")
        self.assertTrue(verdict["blocked"])
        self.assertEqual(verdict["state"], "match")
        self.assertEqual(urlopen.call_args.kwargs["timeout"], safety.TIMEOUT_SECONDS)
        request = urlopen.call_args.args[0]
        self.assertEqual(request.get_header("Ocp-apim-subscription-key"), "test-key")
        rows = safety.incidents()
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["source"], "grader")
        self.assertEqual(row["user_key"], self.alice_key)
        self.assertEqual(row["user_email"], "alice@example.com")
        self.assertEqual(row["match_id"], "104149")
        self.assertEqual(row["tracking_id"], "tracking-1")
        self.assertIn("route=/api/analyze", row["context"])
        self.assertIn("ip=192.0.2.5", row["context"])
        kept = safety.quarantine_path(row["id"])
        self.assertIsNotNone(kept)
        self.assertEqual(kept.read_bytes(), raw)
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(kept.stat().st_mode), 0o600)
        mail_mock.assert_called_once()
        self.assertIn("PhotoDNA match", mail_mock.call_args.args[0])
        push_mock.assert_called_once()
        self.assertNotIn("base64", mail_mock.call_args.args[1])

    def test_service_error_blocks_only_when_fail_closed_is_set(self):
        with unittest.mock.patch.dict(os.environ, {"PHOTODNA_API_KEY": "test-key"}), \
                unittest.mock.patch.object(safety.urllib.request, "urlopen",
                                           side_effect=OSError("no route")):
            open_verdict = safety.scan(small_png(), "chat", user=self.alice)
        self.assertEqual(open_verdict["state"], "error")
        self.assertFalse(open_verdict["blocked"])
        with unittest.mock.patch.dict(os.environ, {"PHOTODNA_API_KEY": "test-key",
                                                   "PHOTODNA_FAIL_CLOSED": "1"}), \
                unittest.mock.patch.object(safety.urllib.request, "urlopen",
                                           side_effect=OSError("no route")):
            closed_verdict = safety.scan(small_png(), "chat", user=self.alice)
        self.assertTrue(closed_verdict["blocked"])
        self.assertEqual(safety.incidents(), [])

    def test_grader_upload_is_blocked_on_a_match(self):
        raw = small_png()
        image = "data:image/png;base64," + base64.b64encode(raw).decode("ascii")
        mail, push = self.alerts()
        client = self.client_for()
        with unittest.mock.patch.dict(os.environ, {"PHOTODNA_API_KEY": "test-key"}), \
                unittest.mock.patch.object(safety.urllib.request, "urlopen",
                                           return_value=FakeResponse(photo_reply(True))), \
                mail, push:
            res = client.post("/api/analyze", json={"side": "front", "image": image})
        self.assertEqual(res.status_code, 400, res.get_data(as_text=True))
        self.assertIn("cannot be uploaded", res.get_json()["error"])
        rows = safety.incidents()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["source"], "grader")
        self.assertIn("side=front", rows[0]["context"])

    def test_chat_attachment_is_blocked_on_a_match(self):
        self.add_card(self.alice)
        bob = self.client_for(self.bob)
        mail, push = self.alerts()
        with unittest.mock.patch.dict(os.environ, {"PHOTODNA_API_KEY": "test-key"}), \
                unittest.mock.patch.object(safety.urllib.request, "urlopen",
                                           return_value=FakeResponse(photo_reply(True))), \
                mail, push:
            res = bob.post("/api/chat/%s" % self.alice_key,
                           data={"text": "look", "photos": (io.BytesIO(small_png()), "pic.png")},
                           content_type="multipart/form-data")
        self.assertEqual(res.status_code, 400, res.get_data(as_text=True))
        self.assertIn("cannot be sent", res.get_json()["error"])
        self.assertEqual(chat.messages(self.alice_key, self.bob_key), [])
        rows = safety.incidents()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["source"], "chat")
        self.assertEqual(rows[0]["user_key"], self.bob_key)
        folder = chat.folder() / "attachments" / chat.key(self.alice_key, self.bob_key)
        self.assertFalse(folder.exists() and any(folder.iterdir()))

    def test_license_pictures_are_blocked_on_a_match(self):
        raw = small_png()
        alice = self.client_for(self.alice)
        with alice.session_transaction() as sess:
            sess["id_scan"] = {"digest": idcheck.image_digest(raw), "at": time.time()}
        values = {
            "first_name": "Alice", "last_name": "Smith", "address": "123 Main St",
            "city": "Detroit", "state": "MI", "zip": "48201", "license_state": "MI",
        }
        mail, push = self.alerts()
        with unittest.mock.patch.dict(os.environ, {"PHOTODNA_API_KEY": "test-key"}), \
                unittest.mock.patch.object(safety.urllib.request, "urlopen",
                                           return_value=FakeResponse(photo_reply(True))), \
                mail, push:
            res = alice.post("/verify", data=dict(
                values, license_front=(io.BytesIO(raw), "front.png"),
                license_back=(io.BytesIO(raw), "back.png")),
                content_type="multipart/form-data")
        self.assertEqual(res.status_code, 400)
        self.assertIn("license pictures could not be accepted", res.get_data(as_text=True))
        self.assertEqual(idcheck.get(self.alice["id"]).get("status") or "", "")
        sources = sorted(row["source"] for row in safety.incidents())
        self.assertEqual(sources, ["license_back", "license_front"])

        # The quick read endpoint scans too and does not keep the picture.
        alice2 = self.client_for(self.alice)
        with unittest.mock.patch.dict(os.environ, {"PHOTODNA_API_KEY": "test-key"}), \
                unittest.mock.patch.object(safety.urllib.request, "urlopen",
                                           return_value=FakeResponse(photo_reply(True))), \
                mail, push:
            res = alice2.post("/verify/scan", data={"license_front": (io.BytesIO(raw), "front.png")},
                              content_type="multipart/form-data")
        self.assertEqual(res.status_code, 400)
        self.assertIn("cannot be used", res.get_json()["error"])
        self.assertEqual(safety.incidents()[0]["source"], "license_scan")

    def test_moderation_shows_matches_and_only_staff_can_download(self):
        raw = small_png()
        mail, push = self.alerts()
        with unittest.mock.patch.dict(os.environ, {"PHOTODNA_API_KEY": "test-key"}), \
                unittest.mock.patch.object(safety.urllib.request, "urlopen",
                                           return_value=FakeResponse(photo_reply(True))), \
                mail, push:
            safety.scan(raw, "grader", user=self.alice, context={"route": "/api/analyze"})
        owner = self.client_for(self.owner)
        with unittest.mock.patch.dict(os.environ, {"PHOTODNA_API_KEY": "test-key"}):
            html = owner.get("/moderation").get_data(as_text=True)
            self.assertIn("PhotoDNA match #s1", html)
            self.assertIn("Match ID 104149", html)
            self.assertIn("/moderation/safety-photo/s1", html)
            self.assertIn("PhotoDNA screening of uploaded pictures: <b>On</b>", html)
            self.assertEqual(owner.get("/moderation/safety-photo/s1").status_code, 200)
            self.assertEqual(self.client_for(self.alice).get("/moderation/safety-photo/s1").status_code, 404)
            self.assertEqual(self.client_for().get("/moderation/safety-photo/s1").status_code, 404)

        # With no key the page says screening is off.
        os.environ.pop("PHOTODNA_API_KEY", None)
        html = owner.get("/moderation").get_data(as_text=True)
        self.assertIn("PhotoDNA screening of uploaded pictures: <b>Off</b>", html)


if __name__ == "__main__":
    unittest.main()
