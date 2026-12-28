"""Every-3-hours notification with the count of new signed-in accounts."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from grader import notify, profiles  # noqa: E402

BASE = 1700000000.0


class NewUserCountNotifyTest(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self._env = unittest.mock.patch.dict(
            os.environ, {"CARDER_DATA": self._temp.name,
                         "CARDER_SITE_URL": "https://thecg.net"})
        self._env.start()
        self.addCleanup(self._env.stop)

    def test_new_profile_records_one_event_and_updates_do_not_add_more(self):
        user = {"id": "alice-id", "email": "alice@example.com", "name": "Alice"}
        profiles.save_profile(user)
        profiles.save_profile(user)
        state = notify._read_new_users(notify._new_users_path())
        self.assertEqual(len(state["events"]), 1)

    def test_owner_account_is_not_a_new_user_or_in_the_total(self):
        owner = {"id": "owner-id", "email": "baboonxiv@gmail.com", "name": "Owner"}
        profiles.save_profile(owner)
        state = notify._read_new_users(notify._new_users_path())
        self.assertEqual(state["events"], [])
        result = notify.run_new_user_notify(now=BASE, deliver=lambda *a, **k: True)
        self.assertEqual(result["count"], 0)
        self.assertEqual(result["total"], 0)

    def test_no_new_users_sends_nothing_and_moves_check_time(self):
        calls = []
        result = notify.run_new_user_notify(
            now=BASE, deliver=lambda *a, **k: calls.append((a, k)) or True)
        self.assertEqual(result["count"], 0)
        self.assertFalse(result["sent"])
        self.assertEqual(calls, [])
        state = notify._read_new_users(notify._new_users_path())
        self.assertEqual(state["last_check"], BASE)
        # A second check a little later still sends nothing.
        result = notify.run_new_user_notify(
            now=BASE + 1800, deliver=lambda *a, **k: calls.append((a, k)) or True)
        self.assertEqual(result["count"], 0)
        self.assertEqual(calls, [])

    def test_new_users_send_one_count_and_do_not_count_twice(self):
        notify.note_new_user("alice-key", now=BASE - 200)
        notify.note_new_user("bob-key", now=BASE - 100)
        calls = []

        def deliver(count, **kwargs):
            calls.append((count, kwargs))
            return True

        result = notify.run_new_user_notify(now=BASE, deliver=deliver)
        self.assertEqual(result["count"], 2)
        self.assertEqual(result["total"], 0)
        self.assertTrue(result["sent"])
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], 2)
        self.assertEqual(calls[0][1]["hours"], 3)
        # The same two are not sent again at the next check.
        result = notify.run_new_user_notify(now=BASE + 10800, deliver=deliver)
        self.assertEqual(result["count"], 0)
        self.assertEqual(len(calls), 1)

    def test_failed_send_keeps_the_new_user_for_the_next_check(self):
        notify.note_new_user("alice-key", now=BASE - 50)
        first = notify.run_new_user_notify(now=BASE, deliver=lambda *a, **k: False)
        self.assertEqual(first["count"], 1)
        self.assertFalse(first["sent"])
        state = notify._read_new_users(notify._new_users_path())
        self.assertEqual(len(state["events"]), 1)
        calls = []

        def deliver(count, **kwargs):
            calls.append((count, kwargs))
            return True

        second = notify.run_new_user_notify(now=BASE + 10800, deliver=deliver)
        self.assertEqual(second["count"], 1)
        self.assertTrue(second["sent"])
        self.assertEqual(len(calls), 1)

    def test_count_message_has_the_number_total_and_user_page(self):
        profiles.save_profile({"id": "alice-id", "email": "alice@example.com",
                               "name": "Alice"})
        with unittest.mock.patch.dict(
                os.environ, {"CARDER_SMTP_USER": "verify",
                             "CARDER_SMTP_PASSWORD": "pw_test"}):
            with unittest.mock.patch.object(notify, "_send_owner_mail",
                                            return_value=True) as mail:
                with unittest.mock.patch.object(notify, "_stamp",
                                                return_value="2026-12-26T03:00:00Z"):
                    sent = notify.send_new_user_count(1, total=3, hours=3)
        self.assertTrue(sent)
        subject, text = mail.call_args[0]
        self.assertEqual(subject, "1 new user in the last 3 hours")
        self.assertIn("1 new user joined", text)
        self.assertIn("Signed-in accounts total: 3", text)
        self.assertIn("/users", text)
        self.assertIn("2026-12-26T03:00:00Z", text)


if __name__ == "__main__":
    unittest.main()
