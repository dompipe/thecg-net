"""Owner mail for license check change requests."""

from __future__ import annotations

import io
import json
import os
import sys
import unittest
import unittest.mock
import urllib.error

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from grader import notify  # noqa: E402


class FakeResponse:
    def __init__(self, status=200):
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class NotifyTest(unittest.TestCase):
    def test_no_key_sends_nothing(self):
        env = {k: v for k, v in os.environ.items()
               if k not in ("RESEND_API_KEY", "RESEND_FROM")}
        with unittest.mock.patch.dict(os.environ, env, clear=True):
            self.assertFalse(notify.configured())
            with unittest.mock.patch.object(notify.urllib.request, "urlopen") as urlopen:
                self.assertFalse(notify.send_change_request("Alice", "My last name changed"))
            urlopen.assert_not_called()

    def test_mail_goes_to_the_owner_with_name_and_note(self):
        env = dict(os.environ, RESEND_API_KEY="re_test_key")
        with unittest.mock.patch.dict(os.environ, env, clear=False):
            self.assertTrue(notify.configured())
            with unittest.mock.patch.object(notify.urllib.request, "urlopen",
                                            return_value=FakeResponse(200)) as urlopen:
                sent = notify.send_change_request(
                    "Alice Smith", "My last name changed", "2026-12-23T20:00:00Z")
        self.assertTrue(sent)
        urlopen.assert_called_once()
        request = urlopen.call_args[0][0]
        self.assertEqual(request.full_url, "https://api.resend.com/emails")
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.get_header("Authorization"), "Bearer re_test_key")
        self.assertEqual(request.get_header("Content-type"), "application/json")
        body = json.loads(request.data.decode("utf-8"))
        self.assertEqual(body["to"], ["baboonxiv@gmail.com", "inland14@live.com"])
        self.assertEqual(body["from"], "CG Store <onboarding@resend.dev>")
        self.assertIn("Alice Smith", body["subject"])
        self.assertIn("Alice Smith", body["text"])
        self.assertIn("My last name changed", body["text"])
        self.assertIn("2026-12-23T20:00:00Z", body["text"])
        self.assertIn("/id-checks", body["text"])
        self.assertEqual(set(body), {"from", "to", "subject", "text"})

    def test_from_address_can_be_set(self):
        env = dict(os.environ, RESEND_API_KEY="re_key", RESEND_FROM="CG Store <alerts@thecg.net>")
        with unittest.mock.patch.dict(os.environ, env, clear=False):
            with unittest.mock.patch.object(notify.urllib.request, "urlopen",
                                            return_value=FakeResponse(200)) as urlopen:
                self.assertTrue(notify.send_change_request("Bob", "New address"))
        body = json.loads(urlopen.call_args[0][0].data.decode("utf-8"))
        self.assertEqual(body["from"], "CG Store <alerts@thecg.net>")
        self.assertEqual(body["to"], ["baboonxiv@gmail.com", "inland14@live.com"])

    def test_mail_errors_never_raise(self):
        env = dict(os.environ, RESEND_API_KEY="re_key")
        with unittest.mock.patch.dict(os.environ, env, clear=False):
            with unittest.mock.patch.object(notify.urllib.request, "urlopen",
                                            side_effect=urllib.error.URLError("down")):
                self.assertFalse(notify.send_change_request("Alice", "Change"))
            with unittest.mock.patch.object(notify.urllib.request, "urlopen",
                                            side_effect=TimeoutError("slow")):
                self.assertFalse(notify.send_change_request("Alice", "Change"))
            bad = urllib.error.HTTPError(notify.RESEND_URL, 422, "bad", {}, io.BytesIO(b"{}"))
            with unittest.mock.patch.object(notify.urllib.request, "urlopen", side_effect=bad):
                self.assertFalse(notify.send_change_request("Alice", "Change"))


if __name__ == "__main__":
    unittest.main()
