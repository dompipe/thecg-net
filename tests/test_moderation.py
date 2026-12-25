"""Tests for user moderation: staff roles, complaints, actions and enforcement."""

import json
import os
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as web  # noqa: E402
from grader import accounts, agreements, moderation, profiles, sellers, usage  # noqa: E402


class ModerationTest(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self._patch = unittest.mock.patch.dict(os.environ, {"CARDER_DATA": self._temp.name})
        self._patch.start()
        self.addCleanup(self._patch.stop)
        self.owner = {"id": "owner-id", "email": "baboonxiv@gmail.com", "name": "Owner"}
        self.mod = {"id": "mod-id", "email": "mod@example.com", "name": "Mod"}
        self.alice = {"id": "alice-id", "email": "alice@example.com", "name": "Alice"}
        self.bob = {"id": "bob-id", "email": "bob@example.com", "name": "Bob"}
        self.carol = {"id": "carol-id", "email": "carol@example.com", "name": "Carol"}
        for person in (self.owner, self.mod, self.alice, self.bob, self.carol):
            profiles.save_profile(person)
            agreements.record(person)
        self.owner_key = profiles.key(self.owner["id"])
        self.mod_key = profiles.key(self.mod["id"])
        self.alice_key = profiles.key(self.alice["id"])
        self.bob_key = profiles.key(self.bob["id"])
        self.carol_key = profiles.key(self.carol["id"])
        self._card_number = 0

    def client_for(self, user=None):
        client = web.app.test_client()
        if user:
            with client.session_transaction() as sess:
                sess["user"] = user
                sess["agreed"] = agreements.JOIN_VERSION
        return client

    def make_moderator(self, user):
        res = self.client_for(self.owner).post(
            "/moderation/moderators/add", data={"user_key": profiles.key(user["id"])})
        self.assertEqual(res.status_code, 302)
        self.assertTrue(moderation.is_moderator(profiles.key(user["id"])))

    def add_card(self, user, name="Bob Card", price="100.00"):
        self._card_number += 1
        base = {
            "game": "sports", "set": "Test Set", "number": "T%d" % self._card_number,
            "name": name, "year": "2000", "scale": "psa", "grade": 9.0,
            "side": "front", "subgrades": {}, "breakdown": {},
        }
        accounts.add(user["id"], dict(base, side="back"), side="back")
        front = accounts.add(user["id"], base, side="front")[0]
        accounts.set_details(user["id"], front["id"], price=str(price))
        accounts.set_for_sale(user["id"], front["id"], True)
        return next(row for row in accounts.read(user["id"]) if row["id"] == front["id"])

    def test_only_admin_and_appointed_moderators_open_moderation(self):
        self.assertEqual(self.client_for().get("/moderation").status_code, 404)
        self.assertEqual(self.client_for(self.alice).get("/moderation").status_code, 404)
        self.assertEqual(self.client_for(self.mod).get("/moderation").status_code, 404)

        owner_page = self.client_for(self.owner).get("/moderation")
        self.assertEqual(owner_page.status_code, 200)
        html = owner_page.get_data(as_text=True)
        for text in ("Moderation", "Make an account a moderator", "mod-action-modal",
                     "Select a user", "id=\"moderation-data\"", "moderation.js"):
            self.assertIn(text, html)

        self.make_moderator(self.mod)
        mod_page = self.client_for(self.mod).get("/moderation")
        self.assertEqual(mod_page.status_code, 200)
        mod_html = mod_page.get_data(as_text=True)
        self.assertIn("/moderation", mod_html)  # nav link for staff
        self.assertNotIn("Make an account a moderator", mod_html)

        # A moderator cannot appoint or remove moderators.
        res = self.client_for(self.mod).post(
            "/moderation/moderators/add", data={"user_key": self.carol_key})
        self.assertEqual(res.status_code, 404)
        self.assertFalse(moderation.is_moderator(self.carol_key))
        res = self.client_for(self.mod).post(
            "/moderation/moderators/remove", data={"user_key": self.mod_key})
        self.assertEqual(res.status_code, 404)
        self.assertTrue(moderation.is_moderator(self.mod_key))

        # Non-staff cannot call the action API.
        res = self.client_for(self.alice).post(
            "/api/moderation/action", json={"user_key": self.bob_key, "action": "suspend"})
        self.assertEqual(res.status_code, 404)
        res = self.client_for().post(
            "/api/moderation/action", json={"user_key": self.bob_key, "action": "suspend"})
        self.assertEqual(res.status_code, 401)

        # The admin removes the moderator and access ends at once.
        res = self.client_for(self.owner).post(
            "/moderation/moderators/remove", data={"user_key": self.mod_key})
        self.assertEqual(res.status_code, 302)
        self.assertFalse(moderation.is_moderator(self.mod_key))
        self.assertEqual(self.client_for(self.mod).get("/moderation").status_code, 404)

    def test_complaint_modal_actions_markers_and_outcomes(self):
        self.make_moderator(self.mod)
        alice = self.client_for(self.alice)
        res = alice.post("/report", data={
            "user": self.bob_key,
            "text": "Bob sent a fake slab and did not refund the card.",
            "others": "Carol, unknown@example.com",
        })
        self.assertEqual(res.status_code, 302)
        complaints = moderation.list_complaints()
        self.assertEqual(len(complaints), 1)
        complaint = complaints[0]
        cid = complaint["id"]
        self.assertEqual(complaint["target_key"], self.bob_key)
        self.assertEqual(complaint["reporter_key"], self.alice_key)
        self.assertEqual([row["key"] for row in complaint["other_users"]], [self.carol_key])
        self.assertEqual(complaint["status"], "open")

        mod = self.client_for(self.mod)
        page = mod.get("/moderation")
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        for text in ("Complaint #" + cid, "fake slab", "Carol", "Select user &amp; act",
                     "mod-complaint-select", "mod-complaint-users", "mod-user-select",
                     "Decision marker / note", "Outcome / result"):
            self.assertIn(text, html)

        # A moderator suspends Bob from the complaint at hand with a marker and outcome.
        res = mod.post("/api/moderation/action", json={
            "user_key": self.bob_key, "action": "suspend", "complaint_id": cid,
            "decision": "Upheld: fake slab sent", "outcome": "Suspended 14 days; buyer refunded",
        })
        self.assertEqual(res.status_code, 200)
        body = res.get_json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["state"]["status"], "suspended")
        self.assertEqual(body["action"]["marker"], "suspend")
        self.assertEqual(body["action"]["outcome"], "Suspended 14 days; buyer refunded")
        self.assertEqual(moderation.get_complaint(cid)["status"], "reviewing")

        html = mod.get("/moderation").get_data(as_text=True)
        for text in ("Upheld: fake slab sent", "Suspended 14 days; buyer refunded",
                     "Suspension", "Suspend", "Decision history and outcomes"):
            if text == "Suspension":
                continue
            self.assertIn(text, html)

        # Suspended Bob is blocked from pages and APIs, and sees the status page.
        bob = self.client_for(self.bob)
        res = bob.get("/trade")
        self.assertEqual(res.status_code, 302)
        self.assertTrue(res.headers["Location"].endswith("/mod-status"))
        status_page = bob.get("/mod-status")
        self.assertEqual(status_page.status_code, 200)
        self.assertIn("This account is suspended.", status_page.get_data(as_text=True))
        res = bob.get("/api/users")
        self.assertEqual(res.status_code, 403)
        self.assertEqual(res.get_json()["moderation"], "suspended")

        # The admin account cannot be changed.
        res = mod.post("/api/moderation/action", json={
            "user_key": self.owner_key, "action": "ban", "decision": "no"})
        self.assertEqual(res.status_code, 403)
        self.assertEqual(moderation.status_of(self.owner_key), "active")

        # A moderator cannot act on another moderator; the admin can.
        self.make_moderator(self.carol)
        res = mod.post("/api/moderation/action", json={
            "user_key": self.carol_key, "action": "suspend", "decision": "test"})
        self.assertEqual(res.status_code, 403)
        self.assertEqual(moderation.status_of(self.carol_key), "active")
        res = self.client_for(self.owner).post("/api/moderation/action", json={
            "user_key": self.carol_key, "action": "suspend", "decision": "Moderator review"})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(moderation.status_of(self.carol_key), "suspended")

        # Reinstate lifts the block and records its own marker and outcome.
        res = mod.post("/api/moderation/action", json={
            "user_key": self.bob_key, "action": "reinstate",
            "decision": "Appeal accepted", "outcome": "Reinstated after review"})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(moderation.status_of(self.bob_key), "active")
        self.assertEqual(self.client_for(self.bob).get("/trade").status_code, 200)
        self.assertEqual(self.client_for(self.bob).get("/mod-status").status_code, 302)

        # Close the complaint with a decision marker and outcome.
        res = mod.post("/moderation/complaint/%s/close" % cid, data={
            "decision": "upheld", "outcome": "Buyer refunded and seller warned"})
        self.assertEqual(res.status_code, 302)
        closed = moderation.get_complaint(cid)
        self.assertEqual(closed["status"], "resolved")
        self.assertEqual(closed["decision"], "upheld")
        self.assertEqual(closed["outcome"], "Buyer refunded and seller warned")
        self.assertEqual(closed["decided_by_name"], "Mod")
        html = mod.get("/moderation").get_data(as_text=True)
        self.assertIn("Decision: Upheld", html)
        self.assertIn("Buyer refunded and seller warned", html)

        entries = moderation.actions_for_user(self.bob_key)
        self.assertEqual([row["action"] for row in entries], ["reinstate", "suspend"])
        linked = moderation.actions_for_complaint(cid)
        self.assertEqual(len(linked), 1)
        self.assertEqual(linked[0]["action"], "suspend")

    def test_ban_hides_public_listing_card_and_chat_until_reinstate(self):
        card = self.add_card(self.bob, "Bob Hidden Card")
        anon = self.client_for()
        self.assertIn("Bob Hidden Card", anon.get("/trade").get_data(as_text=True))
        card_url = "/trade/card/%s/%s" % (self.bob_key, card["id"])
        self.assertEqual(anon.get(card_url).status_code, 200)
        self.assertEqual(self.client_for(self.alice).get("/chat?with=%s" % self.bob_key).status_code, 200)
        self.assertEqual(self.client_for(self.alice).get("/report?user=%s" % self.bob_key).status_code, 200)

        self.make_moderator(self.mod)
        res = self.client_for(self.mod).post("/api/moderation/action", json={
            "user_key": self.bob_key, "action": "ban",
            "decision": "Repeat fraud after suspension", "outcome": "Permanent ban"})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(moderation.status_of(self.bob_key), "banned")
        self.assertNotIn("Bob Hidden Card", anon.get("/trade").get_data(as_text=True))
        self.assertEqual(anon.get(card_url).status_code, 404)
        self.assertEqual(self.client_for(self.alice).get("/chat?with=%s" % self.bob_key).status_code, 404)
        bob = self.client_for(self.bob)
        status_page = bob.get("/mod-status")
        self.assertEqual(status_page.status_code, 200)
        self.assertIn("This account is banned.", status_page.get_data(as_text=True))
        res = bob.post("/api/card/offer", json={"owner_key": self.bob_key, "card_id": card["id"],
                                                "amount": "10"})
        self.assertEqual(res.status_code, 403)

        # Complaint about an already blocked user is refused.
        res = self.client_for(self.alice).post("/report", data={
            "user": self.bob_key, "text": "Another complaint after the ban."})
        self.assertEqual(res.status_code, 400)
        self.assertIn("already blocked", res.get_data(as_text=True))

        res = self.client_for(self.owner).post("/api/moderation/action", json={
            "user_key": self.bob_key, "action": "reinstate", "decision": "Ban lifted on appeal"})
        self.assertEqual(res.status_code, 200)
        self.assertIn("Bob Hidden Card", anon.get("/trade").get_data(as_text=True))
        self.assertEqual(anon.get(card_url).status_code, 200)

    def test_revoke_clears_pass_trial_and_seller_month(self):
        self.make_moderator(self.mod)
        usage.credit_pass(self.bob)
        usage.credit_trial(self.bob, "trial-order-1")
        sellers.mark_paid_key(self.bob_key, "seller-order-1")
        self.assertTrue(usage.pass_active(self.bob))
        self.assertTrue(sellers.month_paid(self.bob))
        raw = json.loads(usage.path(self.bob["id"]).read_text(encoding="utf-8"))
        self.assertTrue(raw.get("pass_until"))
        self.assertTrue(raw.get("trial_until"))
        trial_used = raw.get("trial_used")
        self.assertTrue(trial_used)

        res = self.client_for(self.mod).post("/api/moderation/action", json={
            "user_key": self.bob_key, "action": "revoke",
            "decision": "Chargeback on membership", "outcome": "Pass and seller month removed"})
        self.assertEqual(res.status_code, 200)
        body = res.get_json()
        self.assertEqual(body["state"]["status"], "active")
        self.assertEqual(body["action"]["outcome"], "Pass and seller month removed")
        self.assertFalse(usage.pass_active(self.bob))
        self.assertFalse(sellers.month_paid(self.bob))
        raw = json.loads(usage.path(self.bob["id"]).read_text(encoding="utf-8"))
        self.assertEqual(raw.get("pass_until"), "")
        self.assertEqual(raw.get("trial_until"), "")
        self.assertEqual(raw.get("trial_used"), trial_used)  # paid trial stays used
        self.assertEqual(self.client_for(self.bob).get("/trade").status_code, 200)

        # Reinstate on an active account is refused, not silently recorded.
        res = self.client_for(self.mod).post("/api/moderation/action", json={
            "user_key": self.bob_key, "action": "reinstate"})
        self.assertEqual(res.status_code, 400)
        self.assertIn("not suspended or banned", res.get_json()["error"])

    def test_report_validation_and_other_user_fields(self):
        alice = self.client_for(self.alice)
        self.assertEqual(self.client_for().get("/report").status_code, 302)
        res = alice.post("/report", data={"user": self.alice_key, "text": "My own account did this."})
        self.assertEqual(res.status_code, 400)
        res = alice.post("/report", data={"user": self.owner_key, "text": "The admin did this."})
        self.assertEqual(res.status_code, 400)
        self.assertEqual(moderation.list_complaints(), [])

        self.make_moderator(self.mod)
        res = alice.post("/report", data={
            "user": self.bob_key, "text": "Bob did not send the card after payment."})
        self.assertEqual(res.status_code, 302)
        cid = moderation.list_complaints()[0]["id"]
        mod = self.client_for(self.mod)
        res = mod.post("/moderation/complaint/%s/others" % cid, data={"user_key": self.carol_key})
        self.assertEqual(res.status_code, 302)
        complaint = moderation.get_complaint(cid)
        self.assertEqual([row["key"] for row in complaint["other_users"]], [self.carol_key])
        html = mod.get("/moderation").get_data(as_text=True)
        self.assertIn("Carol", html)

        # Action on another user from the complaint modal is linked to the complaint.
        res = mod.post("/api/moderation/action", json={
            "user_key": self.carol_key, "action": "suspend", "complaint_id": cid,
            "decision": "Helped with the fake slab"})
        self.assertEqual(res.status_code, 200)
        linked = moderation.actions_for_complaint(cid)
        self.assertEqual(len(linked), 1)
        self.assertEqual(linked[0]["user_key"], self.carol_key)
        self.assertEqual(linked[0]["outcome"], "Account suspended.")


if __name__ == "__main__":
    unittest.main()
