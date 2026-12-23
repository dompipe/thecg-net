"""Persona ID and selfie check: start link, signed webhook and result page."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import sys
import tempfile
import unittest
import unittest.mock
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as web  # noqa: E402
from grader import accounts, agreements, persona, profiles  # noqa: E402

SECRET = "wbhsec_test_secret"
TEMPLATE = "itmpl_test123"


def event_payload(name, status, reference, inquiry_id="inq_test123", note=None):
    return {
        "data": {
            "type": "event",
            "id": "evt_test",
            "attributes": {
                "name": name,
                "payload": {
                    "data": {
                        "type": "inquiry",
                        "id": inquiry_id,
                        "attributes": {
                            "status": status,
                            "reference-id": reference,
                            "note": note,
                        },
                    }
                },
            },
        }
    }


def sign(body: bytes, secret: str = SECRET, stamp: str = "1700000000") -> str:
    text = stamp + "." + body.decode("utf-8")
    digest = hmac.new(secret.encode("utf-8"), text.encode("utf-8"), hashlib.sha256).hexdigest()
    return "t=%s,v1=%s" % (stamp, digest)


class PersonaTest(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        env = {
            "CARDER_DATA": self._temp.name,
            "PERSONA_TEMPLATE_ID": TEMPLATE,
            "PERSONA_WEBHOOK_SECRET": SECRET,
            "PERSONA_API_KEY": "persona_test_key",
            "CARDER_SITE_URL": "https://thecg.net",
        }
        self._env = unittest.mock.patch.dict(os.environ, env)
        self._env.start()
        self.addCleanup(self._env.stop)
        self.alice = {"id": "alice-id", "email": "alice@example.com", "name": "Alice"}
        self.bob = {"id": "bob-id", "email": "bob@example.com", "name": "Bob"}
        self.owner = {"id": "owner-id", "email": "baboonxiv@gmail.com", "name": "Owner"}
        for user in (self.alice, self.bob, self.owner):
            profiles.save_profile(user)
            agreements.record(user)
        self.alice_key = profiles.key(self.alice["id"])

    def client_for(self, user=None):
        client = web.app.test_client()
        if user:
            with client.session_transaction() as sess:
                sess["user"] = user
                sess["agreed"] = agreements.JOIN_VERSION
        return client

    def post_webhook(self, payload, signature=None):
        body = json.dumps(payload).encode("utf-8")
        headers = {"Persona-Signature": sign(body) if signature is None else signature}
        return web.app.test_client().post("/webhooks/persona", data=body,
                                          content_type="application/json", headers=headers)

    def start_check(self, user=None):
        client = self.client_for(user or self.alice)
        return client.post("/verify/persona/start")

    def test_verify_page_shows_persona_when_configured(self):
        html = self.client_for(self.alice).get("/verify").get_data(as_text=True)
        self.assertIn("ID and selfie check with Persona", html)
        self.assertIn("Open Persona ID and selfie check", html)
        self.assertIn("Manual license check (backup)", html)
        self.assertNotIn("Persona is not set up yet", html.split("Manual license check")[0])

    def test_verify_page_without_persona_template(self):
        with unittest.mock.patch.dict(os.environ, {"PERSONA_TEMPLATE_ID": ""}):
            client = self.client_for(self.alice)
            page = client.get("/verify")
            self.assertEqual(page.status_code, 200)
            self.assertIn("Persona is not set up yet", page.get_data(as_text=True))
            res = client.post("/verify/persona/start")
            self.assertEqual(res.status_code, 400)
            self.assertIn("Persona is not set up yet", res.get_data(as_text=True))

    def test_start_redirects_to_hosted_flow_with_reference(self):
        res = self.start_check()
        self.assertEqual(res.status_code, 302)
        location = res.headers["Location"]
        parsed = urlparse(location)
        self.assertEqual(parsed.netloc, "inquiry.withpersona.com")
        self.assertEqual(parsed.path, "/verify")
        query = parse_qs(parsed.query)
        self.assertEqual(query["inquiry-template-id"], [TEMPLATE])
        self.assertEqual(query["reference-id"], [self.alice_key])
        self.assertEqual(query["redirect-uri"], ["https://thecg.net/verify?persona=return"])
        saved = persona.get(self.alice["id"])
        self.assertEqual(saved["status"], "pending")
        self.assertEqual(saved["raw_status"], "created")

    def test_start_requires_sign_in(self):
        res = self.client_for().post("/verify/persona/start")
        self.assertEqual(res.status_code, 302)
        self.assertIn("/login", res.headers["Location"])

    def test_webhook_approves_and_rejects(self):
        self.start_check()
        res = self.post_webhook(event_payload("inquiry.approved", "approved", self.alice_key,
                                             note="Looks good"))
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json(), {"ok": True, "updated": True})
        saved = persona.get(self.alice["id"])
        self.assertEqual(saved["status"], "verified")
        self.assertEqual(saved["inquiry_id"], "inq_test123")
        self.assertEqual(saved["note"], "Looks good")
        html = self.client_for(self.alice).get("/verify").get_data(as_text=True)
        self.assertIn("Verified with Persona", html)
        dash = self.client_for(self.alice).get("/dashboard").get_data(as_text=True)
        self.assertIn("Verified with Persona", dash)

        res = self.post_webhook(event_payload("inquiry.declined", "declined", self.alice_key,
                                             note="Selfie did not match"))
        self.assertEqual(res.status_code, 200)
        self.assertEqual(persona.get(self.alice["id"])["status"], "rejected")
        html = self.client_for(self.alice).get("/verify").get_data(as_text=True)
        self.assertIn("Selfie did not match", html)

        # A later pending or completed event does not overwrite a final answer.
        res = self.post_webhook(event_payload("inquiry.approved", "approved", self.alice_key))
        self.assertEqual(persona.get(self.alice["id"])["status"], "verified")

    def test_webhook_supports_rotated_signatures(self):
        self.start_check()
        body = json.dumps(event_payload("inquiry.approved", "approved", self.alice_key)).encode()
        header = "t=1700000000,v1=badold " + sign(body, stamp="1700000000")
        res = web.app.test_client().post("/webhooks/persona", data=body,
                                          content_type="application/json",
                                          headers={"Persona-Signature": header})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(persona.get(self.alice["id"])["status"], "verified")

    def test_webhook_refuses_bad_or_missing_signature(self):
        self.start_check()
        payload = event_payload("inquiry.approved", "approved", self.alice_key)
        res = self.post_webhook(payload, signature="t=1700000000,v1=deadbeef")
        self.assertEqual(res.status_code, 400)
        res = self.post_webhook(payload, signature="")
        self.assertEqual(res.status_code, 400)
        body = json.dumps(payload).encode()
        res = web.app.test_client().post("/webhooks/persona", data=body,
                                          content_type="application/json")
        self.assertEqual(res.status_code, 400)
        self.assertEqual(persona.get(self.alice["id"])["status"], "pending")
        # Event signed with the wrong secret is refused.
        res = self.post_webhook(payload, signature=sign(body, secret="wrong"))
        self.assertEqual(res.status_code, 400)

    def test_webhook_ignores_unknown_reference_and_other_events(self):
        payload = event_payload("inquiry.approved", "approved", "f" * 32)
        res = self.post_webhook(payload)
        self.assertEqual(res.status_code, 200)
        self.assertFalse(res.get_json()["updated"])
        # A check that was never started on the site is not saved.
        bob_key = profiles.key(self.bob["id"])
        res = self.post_webhook(event_payload("inquiry.approved", "approved", bob_key))
        self.assertFalse(res.get_json()["updated"])
        self.assertEqual(persona.get(self.bob["id"])["status"], "")
        # Non-inquiry events are ignored.
        res = self.post_webhook({"data": {"attributes": {"name": "account.created", "payload": {}}}})
        self.assertEqual(res.status_code, 200)
        self.assertFalse(res.get_json()["updated"])

    def test_return_from_persona_refreshes_result_with_api_key(self):
        self.start_check()
        answer = {"data": {"type": "inquiry", "id": "inq_abc",
                           "attributes": {"status": "approved", "reference-id": self.alice_key}}}
        client = self.client_for(self.alice)
        with unittest.mock.patch("grader.persona._api_get", return_value=answer) as mock_get:
            page = client.get("/verify?persona=return&inquiry-id=inq_abc")
        self.assertEqual(page.status_code, 200)
        mock_get.assert_called_once_with("/inquiries/inq_abc")
        self.assertEqual(persona.get(self.alice["id"])["status"], "verified")
        self.assertIn("Verified with Persona", page.get_data(as_text=True))

        # Without an API key the return is harmless and the webhook stays the source.
        with unittest.mock.patch.dict(os.environ, {"PERSONA_API_KEY": ""}):
            page = client.get("/verify?persona=return&inquiry-id=inq_abc")
        self.assertEqual(page.status_code, 200)

    def test_refresh_does_not_update_another_member(self):
        self.start_check()
        answer = {"data": {"type": "inquiry", "id": "inq_abc",
                           "attributes": {"status": "approved", "reference-id": self.alice_key}}}
        bob = self.client_for(self.bob)
        with unittest.mock.patch("grader.persona._api_get", return_value=answer):
            bob.get("/verify?inquiry-id=inq_abc")
        self.assertEqual(persona.get(self.bob["id"])["status"], "")
        self.assertEqual(persona.get(self.alice["id"])["status"], "pending")

    def test_owner_page_lists_persona_checks_and_hides_from_members(self):
        self.start_check()
        self.post_webhook(event_payload("inquiry.approved", "approved", self.alice_key))
        owner = self.client_for(self.owner).get("/id-checks")
        self.assertEqual(owner.status_code, 200)
        html = owner.get_data(as_text=True)
        self.assertIn("Persona ID and selfie checks", html)
        self.assertIn("Alice", html)
        self.assertIn("Verified", html)
        self.assertEqual(self.client_for(self.alice).get("/id-checks").status_code, 404)
        rows = persona.list_records()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["email"], "alice@example.com")
        self.assertFalse(any("selfie" in key.lower() or "image" in key.lower() for key in rows[0]))


if __name__ == "__main__":
    unittest.main()
