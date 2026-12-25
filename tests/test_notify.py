"""Owner mail for license check change requests."""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
import unittest.mock
import urllib.error

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from grader import notify  # noqa: E402

MAIL_VARS = ("RESEND_API_KEY", "RESEND_FROM", "CARDER_SMTP_HOST", "CARDER_SMTP_PORT",
             "CARDER_SMTP_USER", "CARDER_SMTP_PASSWORD", "CARDER_SMTP_FROM")


def clean_env(**extra):
    env = {k: v for k, v in os.environ.items() if k not in MAIL_VARS}
    env.update(extra)
    return env


class FakeSMTP:
    def __init__(self, host, port, timeout=None):
        self.host, self.port, self.timeout = host, port, timeout
        self.logged = None
        self.sent = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def ehlo(self):
        pass

    def has_extn(self, name):
        return False

    def login(self, user, password):
        self.logged = (user, password)

    def send_message(self, msg, from_addr=None, to_addrs=None):
        self.sent = (msg, from_addr, to_addrs)


class FakeResponse:
    def __init__(self, status=200):
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class NotifyTest(unittest.TestCase):
    def test_no_key_sends_nothing(self):
        with unittest.mock.patch.dict(os.environ, clean_env(), clear=True):
            self.assertFalse(notify.configured())
            with unittest.mock.patch.object(notify.urllib.request, "urlopen") as urlopen:
                self.assertFalse(notify.send_change_request("Alice", "My last name changed"))
            urlopen.assert_not_called()

    def test_mail_goes_to_the_owner_with_name_and_note(self):
        env = clean_env(RESEND_API_KEY="re_test_key")
        with unittest.mock.patch.dict(os.environ, env, clear=True):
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
        self.assertEqual(body["from"], "The Card Game <onboarding@resend.dev>")
        self.assertIn("Alice Smith", body["subject"])
        self.assertIn("Alice Smith", body["text"])
        self.assertIn("My last name changed", body["text"])
        self.assertIn("2026-12-23T20:00:00Z", body["text"])
        self.assertIn("/id-checks", body["text"])
        self.assertEqual(set(body), {"from", "to", "subject", "text"})

    def test_from_address_can_be_set(self):
        env = clean_env(RESEND_API_KEY="re_key", RESEND_FROM="CG Store <alerts@thecg.net>")
        with unittest.mock.patch.dict(os.environ, env, clear=True):
            with unittest.mock.patch.object(notify.urllib.request, "urlopen",
                                            return_value=FakeResponse(200)) as urlopen:
                self.assertTrue(notify.send_change_request("Bob", "New address"))
        body = json.loads(urlopen.call_args[0][0].data.decode("utf-8"))
        self.assertEqual(body["from"], "CG Store <alerts@thecg.net>")
        self.assertEqual(body["to"], ["baboonxiv@gmail.com", "inland14@live.com"])

    def test_mail_errors_never_raise(self):
        env = clean_env(RESEND_API_KEY="re_key")
        with unittest.mock.patch.dict(os.environ, env, clear=True):
            with unittest.mock.patch.object(notify.urllib.request, "urlopen",
                                            side_effect=urllib.error.URLError("down")):
                self.assertFalse(notify.send_change_request("Alice", "Change"))
            with unittest.mock.patch.object(notify.urllib.request, "urlopen",
                                            side_effect=TimeoutError("slow")):
                self.assertFalse(notify.send_change_request("Alice", "Change"))
            bad = urllib.error.HTTPError(notify.RESEND_URL, 422, "bad", {}, io.BytesIO(b"{}"))
            with unittest.mock.patch.object(notify.urllib.request, "urlopen", side_effect=bad):
                self.assertFalse(notify.send_change_request("Alice", "Change"))

    def test_local_smtp_sends_from_thecg_net_with_verify_login(self):
        env = clean_env(CARDER_SMTP_USER="verify", CARDER_SMTP_PASSWORD="pw_test")
        made = []

        class Recorder(FakeSMTP):
            def __init__(self, host, port, timeout=None):
                super().__init__(host, port, timeout)
                made.append(self)

        with unittest.mock.patch.dict(os.environ, env, clear=True):
            self.assertTrue(notify.configured())
            with unittest.mock.patch.object(notify.smtplib, "SMTP", Recorder):
                sent = notify.send_change_request(
                    "Alice Smith", "My last name changed", "2026-12-23T20:00:00Z")
        self.assertTrue(sent)
        self.assertEqual(len(made), 1)
        client = made[0]
        self.assertEqual((client.host, client.port), ("127.0.0.1", 587))
        self.assertEqual(client.logged, ("verify", "pw_test"))
        msg, from_addr, to_addrs = client.sent
        self.assertEqual(from_addr, "verify@thecg.net")
        self.assertEqual(to_addrs, ["baboonxiv@gmail.com", "inland14@live.com"])
        self.assertEqual(msg["From"], "The Card Game <verify@thecg.net>")
        self.assertIn("baboonxiv@gmail.com", msg["To"])
        self.assertIn("inland14@live.com", msg["To"])
        self.assertIn("Alice Smith", msg["Subject"])
        body = msg.get_content()
        self.assertIn("Alice Smith", body)
        self.assertIn("My last name changed", body)
        self.assertIn("2026-12-23T20:00:00Z", body)
        self.assertIn("/id-checks", body)

    def test_smtp_sender_domain_is_always_thecg_net(self):
        env = clean_env(CARDER_SMTP_USER="verify", CARDER_SMTP_PASSWORD="pw_test",
                        CARDER_SMTP_FROM="Other <alerts@streetwalk.org>")
        made = []

        class Recorder(FakeSMTP):
            def __init__(self, host, port, timeout=None):
                super().__init__(host, port, timeout)
                made.append(self)

        with unittest.mock.patch.dict(os.environ, env, clear=True):
            with unittest.mock.patch.object(notify.smtplib, "SMTP", Recorder):
                self.assertTrue(notify.send_change_request("Bob", "New address"))
        msg, from_addr, _ = made[0].sent
        self.assertEqual(from_addr, "verify@thecg.net")
        self.assertEqual(msg["From"], "The Card Game <verify@thecg.net>")

    def test_smtp_errors_never_raise(self):
        env = clean_env(CARDER_SMTP_USER="verify", CARDER_SMTP_PASSWORD="pw_test")
        with unittest.mock.patch.dict(os.environ, env, clear=True):
            with unittest.mock.patch.object(notify.smtplib, "SMTP", side_effect=OSError("down")):
                self.assertFalse(notify.send_change_request("Alice", "Change"))

            class BadLogin(FakeSMTP):
                def login(self, user, password):
                    raise notify.smtplib.SMTPAuthenticationError(535, b"bad login")

            with unittest.mock.patch.object(notify.smtplib, "SMTP", BadLogin):
                self.assertFalse(notify.send_change_request("Alice", "Change"))


class MembershipNotifyTest(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        old = os.environ.get("CARDER_DATA")
        os.environ["CARDER_DATA"] = self._temp.name

        def restore():
            if old is None:
                os.environ.pop("CARDER_DATA", None)
            else:
                os.environ["CARDER_DATA"] = old
        self.addCleanup(restore)

    def test_new_member_mail_goes_to_both_owners(self):
        env = clean_env(RESEND_API_KEY="re_key")
        with unittest.mock.patch.dict(os.environ, env, clear=True):
            with unittest.mock.patch.object(notify.urllib.request, "urlopen",
                                            return_value=FakeResponse(200)) as urlopen:
                sent = notify.send_new_member(
                    "Alice Smith", "alice@example.com", "2027-01-23T12:00:00Z",
                    "ORDERABC123", "2026-12-24T10:00:00Z")
        self.assertTrue(sent)
        body = json.loads(urlopen.call_args[0][0].data.decode("utf-8"))
        self.assertEqual(body["to"], ["baboonxiv@gmail.com", "inland14@live.com"])
        self.assertIn("Alice Smith", body["subject"])
        self.assertIn("Alice Smith", body["text"])
        self.assertIn("alice@example.com", body["text"])
        self.assertIn("2027-01-23T12:00:00Z", body["text"])
        self.assertIn("ORDERABC123", body["text"])
        self.assertIn("2026-12-24T10:00:00Z", body["text"])

    def test_new_license_check_mail_has_details_link(self):
        env = clean_env(RESEND_API_KEY="re_key")
        with unittest.mock.patch.dict(os.environ, env, clear=True):
            with unittest.mock.patch.object(notify.urllib.request, "urlopen",
                                            return_value=FakeResponse(200)) as urlopen:
                sent = notify.send_new_id_check(
                    "Alice Smith", "alice@example.com",
                    "https://thecg.net/id-checks/abc123", "2026-12-24T11:00:00Z")
        self.assertTrue(sent)
        body = json.loads(urlopen.call_args[0][0].data.decode("utf-8"))
        self.assertEqual(body["to"], ["baboonxiv@gmail.com", "inland14@live.com"])
        self.assertIn("Alice Smith", body["subject"])
        self.assertIn("alice@example.com", body["text"])
        self.assertIn("https://thecg.net/id-checks/abc123", body["text"])
        self.assertIn("2026-12-24T11:00:00Z", body["text"])

    def test_burst_mail_gives_the_number_to_both_owners(self):
        env = clean_env(RESEND_API_KEY="re_key")
        with unittest.mock.patch.dict(os.environ, env, clear=True):
            with unittest.mock.patch.object(notify.urllib.request, "urlopen",
                                            return_value=FakeResponse(200)) as urlopen:
                sent = notify.send_member_burst(12, 10, "2026-12-24T10:10:00Z")
        self.assertTrue(sent)
        body = json.loads(urlopen.call_args[0][0].data.decode("utf-8"))
        self.assertEqual(body["to"], ["baboonxiv@gmail.com", "inland14@live.com"])
        self.assertIn("12", body["subject"])
        self.assertIn("12 different members", body["text"])
        self.assertIn("10 minutes", body["text"])

    def test_ten_members_in_ten_minutes_sends_one_number_mail(self):
        env = clean_env(CARDER_SMTP_USER="verify", CARDER_SMTP_PASSWORD="pw_test")
        made = []

        class Recorder(FakeSMTP):
            def __init__(self, host, port, timeout=None):
                super().__init__(host, port, timeout)
                made.append(self)

        with unittest.mock.patch.dict(os.environ, env, clear=True):
            with unittest.mock.patch.object(notify.smtplib, "SMTP", Recorder):
                for n in range(9):
                    self.assertEqual(notify.note_paid_member("member%02d" % n, now=1000 + n), n + 1)
                self.assertEqual(len(made), 0)
                self.assertEqual(notify.note_paid_member("member09", now=1010), 10)
                self.assertEqual(len(made), 1)
                msg, from_addr, to_addrs = made[0].sent
                self.assertEqual(from_addr, "verify@thecg.net")
                self.assertEqual(to_addrs, ["baboonxiv@gmail.com", "inland14@live.com"])
                self.assertIn("10 new paid memberships in 10 minutes", msg["Subject"])
                self.assertIn("10 different members", msg.get_content())
                # The same member paying again does not count twice or mail again.
                self.assertEqual(notify.note_paid_member("member09", now=1015), 10)
                self.assertEqual(len(made), 1)
                # One more new member in the same burst does not send a second mail.
                self.assertEqual(notify.note_paid_member("member10", now=1020), 11)
                self.assertEqual(len(made), 1)
                # After 10 quiet minutes the old members drop out of the count.
                self.assertEqual(notify.note_paid_member("member11", now=1700), 1)
                self.assertEqual(len(made), 1)
                # A new burst of 10 in 10 minutes sends one more mail.
                for n in range(9):
                    notify.note_paid_member("burst2-%02d" % n, now=1701 + n)
                self.assertEqual(len(made), 2)

    def test_burst_tracking_without_mail_still_counts(self):
        with unittest.mock.patch.dict(os.environ, clean_env(), clear=True):
            for n in range(9):
                self.assertEqual(notify.note_paid_member("member%02d" % n, now=2000 + n), n + 1)
            self.assertEqual(notify.note_paid_member("member09", now=2010), 10)


if __name__ == "__main__":
    unittest.main()
