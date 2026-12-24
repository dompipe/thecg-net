"""Owner phone alerts: push subscriptions, service worker and alerts page."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as web  # noqa: E402
from grader import agreements, profiles, push  # noqa: E402

OWNER = {"id": "owner-id", "email": "baboonxiv@gmail.com", "name": "Owner"}
BOB = {"id": "bob-id", "email": "bob@example.com", "name": "Bob"}
SUB = {"endpoint": "https://push.example/phone-1",
       "keys": {"p256dh": "p256dh-key", "auth": "auth-key"}}
PUSH_VARS = ("CARDER_VAPID_PUBLIC_KEY", "CARDER_VAPID_PRIVATE_KEY", "CARDER_VAPID_SUBJECT")


class PushTest(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        env = {k: v for k, v in os.environ.items() if k not in PUSH_VARS}
        env.update({"CARDER_DATA": self._temp.name,
                    "CARDER_VAPID_PUBLIC_KEY": "BPubKeyTest",
                    "CARDER_VAPID_PRIVATE_KEY": "/tmp/private.pem"})
        self._env = unittest.mock.patch.dict(os.environ, env, clear=True)
        self._env.start()
        self.addCleanup(self._env.stop)
        for user in (OWNER, BOB):
            profiles.save_profile(user)
            agreements.record(user)

    def client_for(self, user=None):
        client = web.app.test_client()
        if user:
            with client.session_transaction() as sess:
                sess["user"] = user
                sess["agreed"] = agreements.JOIN_VERSION
        return client

    def test_phone_alerts_page_and_app_files_for_the_owner_only(self):
        owner = self.client_for(OWNER)
        page = owner.get("/alerts")
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        self.assertIn("Phone alerts", html)
        self.assertIn("/manifest.webmanifest", html)
        self.assertIn("push.js", html)
        self.assertIn('data-vapid-public="BPubKeyTest"', html)
        checks = owner.get("/id-checks").get_data(as_text=True)
        self.assertIn('href="/alerts"', checks)
        self.assertEqual(self.client_for(BOB).get("/alerts").status_code, 404)
        self.assertEqual(self.client_for().get("/alerts").status_code, 404)

        sw = self.client_for().get("/sw.js")
        self.assertEqual(sw.status_code, 200)
        self.assertIn("showNotification", sw.get_data(as_text=True))
        self.assertEqual(sw.headers.get("Service-Worker-Allowed"), "/")

        manifest = self.client_for().get("/manifest.webmanifest")
        self.assertEqual(manifest.status_code, 200)
        data = json.loads(manifest.get_data(as_text=True))
        self.assertEqual(data["start_url"], "/alerts")
        self.assertEqual(data["display"], "standalone")
        self.assertEqual(sorted(icon["sizes"] for icon in data["icons"]),
                         ["192x192", "512x512"])

    def test_owner_subscribes_gets_a_test_alert_and_turns_off(self):
        owner = self.client_for(OWNER)
        bob = self.client_for(BOB)
        self.assertEqual(bob.post("/api/push/subscribe", json=SUB).status_code, 404)
        self.assertEqual(owner.post("/api/push/subscribe", json={"endpoint": "http://x"}).status_code, 400)
        res = owner.post("/api/push/subscribe", json=SUB)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json()["count"], 1)
        self.assertEqual(len(push.subscriptions()), 1)
        # Subscribing the same phone again does not make a second row.
        owner.post("/api/push/subscribe", json=SUB)
        self.assertEqual(len(push.subscriptions()), 1)
        with unittest.mock.patch.object(push, "_send_one") as send_one:
            res = owner.post("/api/push/test")
        self.assertEqual(res.get_json()["sent"], 1)
        send_one.assert_called_once()
        payload = json.loads(send_one.call_args[0][1])
        self.assertIn("test", payload["body"].lower())
        self.assertEqual(payload["url"], "/id-checks")

        # A phone that no longer takes push is removed on a 410 answer.
        class Gone(Exception):
            response = type("R", (), {"status_code": 410})()

        with unittest.mock.patch.object(push, "_send_one", side_effect=Gone()):
            self.assertEqual(owner.post("/api/push/test").get_json()["sent"], 0)
        self.assertEqual(push.subscriptions(), [])

        # Turn off removes the saved phone.
        owner.post("/api/push/subscribe", json=SUB)
        res = owner.post("/api/push/remove", json={"endpoint": SUB["endpoint"]})
        self.assertEqual(res.get_json()["count"], 0)
        self.assertEqual(push.subscriptions(), [])

    def test_push_needs_server_keys_and_sends_to_every_saved_phone(self):
        with unittest.mock.patch.dict(os.environ, {k: "" for k in PUSH_VARS}):
            self.assertFalse(push.configured())
            self.assertEqual(push.send_owner_push("Hi"), 0)
        with unittest.mock.patch.dict(os.environ, {"CARDER_DATA": self._temp.name,
                                                    "CARDER_VAPID_PUBLIC_KEY": "BPub",
                                                    "CARDER_VAPID_PRIVATE_KEY": "/tmp/k.pem"}):
            push.add_subscription(SUB)
            with unittest.mock.patch.object(push, "_send_one") as send_one:
                self.assertEqual(push.send_owner_push("New license check: Alice",
                                                      "Tap to open", "/id-checks/abc"), 1)
            payload = json.loads(send_one.call_args[0][1])
            self.assertEqual(payload["title"], "New license check: Alice")
            self.assertEqual(payload["url"], "/id-checks/abc")
            self.assertEqual(send_one.call_args[0][0]["endpoint"], SUB["endpoint"])


if __name__ == "__main__":
    unittest.main()
