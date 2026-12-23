"""Tests for the Join button, the mandatory join agreement and the deal terms."""

import os
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as web  # noqa: E402
from grader import agreements, profiles  # noqa: E402


class JoinTest(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self._patch = unittest.mock.patch.dict(os.environ, {"CARDER_DATA": self._temp.name})
        self._patch.start()
        self.addCleanup(self._patch.stop)
        self.alice = {"id": "alice-google-id", "email": "alice@example.com", "name": "Alice",
                      "picture": "https://example.com/a.png"}
        self.bob = {"id": "bob-google-id", "email": "bob@example.com", "name": "Bob",
                    "picture": "https://example.com/b.png"}
        profiles.save_profile(self.alice)
        profiles.save_profile(self.bob)

    def client_for(self, user=None, agreed=True):
        client = web.app.test_client()
        if user:
            with client.session_transaction() as sess:
                sess["user"] = user
                if agreed:
                    sess["agreed"] = agreements.JOIN_VERSION
        return client

    def sign_in_with_google(self, client, path="/login"):
        """Open the sign-in page, start Google sign-in and return the state word."""
        page = client.get(path)
        self.assertEqual(page.status_code, 200)
        with unittest.mock.patch.object(web.googleauth, "configured", return_value=True), \
                unittest.mock.patch.object(web.googleauth, "login_url",
                                           return_value="https://google.test/auth"):
            res = client.get("/auth/google")
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], "https://google.test/auth")
        with client.session_transaction() as sess:
            return sess["oauth_state"]

    def google_returns(self, client, state, profile, code="CODE1"):
        with unittest.mock.patch.object(web.googleauth, "read_code", return_value=profile):
            return client.get("/auth/google/callback?state=%s&code=%s" % (state, code))

    def test_join_page_shows_the_agreement_and_the_nav_has_a_join_button(self):
        anon = self.client_for()
        with unittest.mock.patch.object(web.googleauth, "configured", return_value=True):
            res = anon.get("/join")
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        html = res.get_data(as_text=True)
        plain = " ".join(html.split())
        for text in ("Join TCG Card Grader", "Terms agreement", "Terms of use",
                     "deal between the buyer and the seller", "not a party",
                     "not ours to require or enforce", "not responsible",
                     "outside the site's jurisdiction",
                     "settle it between themselves", "Join with Google",
                     "site-footer", "not exact"):
            self.assertIn(text, plain, text)
        self.assertIn('name="agree"', html)
        self.assertIn("required", html)
        self.assertIn('action="/join"', html)
        self.assertIn('href="/terms"', html)
        guide = anon.get("/guide").get_data(as_text=True)
        self.assertIn('href="/join"', guide)
        self.assertIn(">Join</a>", guide)
        self.assertIn('href="/login"', guide)
        mine = self.client_for(self.alice).get("/guide").get_data(as_text=True)
        self.assertNotIn("site-nav-join", mine)
        self.assertNotIn('href="/join"', mine)

    def test_join_needs_the_ticked_agreement_box(self):
        anon = self.client_for()
        with unittest.mock.patch.object(web.googleauth, "configured", return_value=True), \
                unittest.mock.patch.object(web.googleauth, "login_url",
                                           return_value="https://google.test/auth"):
            res = anon.post("/join", data={})
            self.assertEqual(res.status_code, 400)
            self.assertIn("Tick the box to agree to the Terms of use",
                          res.get_data(as_text=True))
            with anon.session_transaction() as sess:
                self.assertNotIn("oauth_state", sess)
                self.assertNotIn("join_agreed", sess)
            res = anon.post("/join", data={"agree": "1"})
            self.assertEqual(res.status_code, 302)
            self.assertEqual(res.headers["Location"], "https://google.test/auth")
            with anon.session_transaction() as sess:
                self.assertEqual(sess["join_agreed"], agreements.JOIN_VERSION)
                self.assertTrue(sess["oauth_state"])

    def test_join_agreement_is_recorded_only_after_google_confirms(self):
        anon = self.client_for()
        with unittest.mock.patch.object(web.googleauth, "configured", return_value=True), \
                unittest.mock.patch.object(web.googleauth, "login_url",
                                           return_value="https://google.test/auth"):
            anon.post("/join", data={"agree": "1"})
            with anon.session_transaction() as sess:
                state = sess["oauth_state"]
        target = agreements.folder() / (agreements.key(self.bob["id"]) + ".json")
        self.assertFalse(target.exists())
        res = self.google_returns(anon, state, self.bob)
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], "/dashboard")
        record = agreements.read(self.bob["id"])
        self.assertEqual(record["version"], agreements.JOIN_VERSION)
        self.assertEqual(record["terms"], "/terms")
        self.assertTrue(record["accepted_at"].endswith("Z"))
        self.assertTrue(agreements.accepted(self.bob["id"]))
        raw = target.read_text(encoding="utf-8")
        self.assertNotIn("bob-google-id", raw)
        self.assertNotIn("bob@example.com", raw)
        self.assertIsNone(agreements.read(self.alice["id"]))
        with anon.session_transaction() as sess:
            self.assertNotIn("join_agreed", sess)
            self.assertEqual(sess["user"]["id"], "bob-google-id")
            self.assertEqual(sess["agreed"], agreements.JOIN_VERSION)

    def test_sign_in_without_agreement_must_finish_joining_first(self):
        anon = self.client_for()
        state = self.sign_in_with_google(anon)
        res = self.google_returns(anon, state, self.bob)
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], "/join")
        with anon.session_transaction() as sess:
            self.assertEqual(sess["pending_user"]["id"], "bob-google-id")
            self.assertNotIn("user", sess)
            self.assertNotIn("agreed", sess)
        self.assertIsNone(agreements.read(self.bob["id"]))
        # A pending account is not signed in yet.
        res = anon.get("/dashboard")
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], "/login")
        page = anon.get("/join")
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        self.assertIn("Google confirmed your account", html)
        self.assertIn("bob@example.com", html)
        self.assertIn("Agree and finish joining", html)
        res = anon.post("/join", data={})
        self.assertEqual(res.status_code, 400)
        with anon.session_transaction() as sess:
            self.assertNotIn("user", sess)
            self.assertEqual(sess["pending_user"]["id"], "bob-google-id")
        self.assertIsNone(agreements.read(self.bob["id"]))
        res = anon.post("/join", data={"agree": "1"})
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], "/dashboard")
        self.assertTrue(agreements.accepted(self.bob["id"]))
        with anon.session_transaction() as sess:
            self.assertEqual(sess["user"]["id"], "bob-google-id")
            self.assertEqual(sess["agreed"], agreements.JOIN_VERSION)
            self.assertNotIn("pending_user", sess)
        self.assertEqual(anon.get("/dashboard").status_code, 200)

    def test_sign_in_for_an_account_that_already_agreed_is_direct(self):
        agreements.record(self.bob)
        anon = self.client_for()
        state = self.sign_in_with_google(anon, "/login")
        res = self.google_returns(anon, state, self.bob)
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], "/dashboard")
        with anon.session_transaction() as sess:
            self.assertEqual(sess["user"]["id"], "bob-google-id")
            self.assertEqual(sess["agreed"], agreements.JOIN_VERSION)
            self.assertNotIn("pending_user", sess)
        self.assertEqual(anon.get("/dashboard").status_code, 200)

    def test_join_choice_is_cleared_when_sign_in_is_used(self):
        anon = self.client_for()
        with unittest.mock.patch.object(web.googleauth, "configured", return_value=True), \
                unittest.mock.patch.object(web.googleauth, "login_url",
                                           return_value="https://google.test/auth"):
            anon.post("/join", data={"agree": "1"})
            state = self.sign_in_with_google(anon, "/login")
            with anon.session_transaction() as sess:
                self.assertNotIn("join_agreed", sess)
        # Alice has no agreement, so the plain Sign in still stops at /join.
        res = self.google_returns(anon, state, self.alice, code="CODE2")
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], "/join")
        self.assertIsNone(agreements.read(self.alice["id"]))

    def test_sign_in_next_path_survives_the_join_step(self):
        anon = self.client_for()
        state = self.sign_in_with_google(anon, "/login?next=/paypal/seller")
        res = self.google_returns(anon, state, self.alice)
        self.assertEqual(res.headers["Location"], "/join")
        with anon.session_transaction() as sess:
            self.assertEqual(sess.get("login_next"), "/paypal/seller")
        res = anon.post("/join", data={"agree": "1"})
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], "/paypal/seller")
        self.assertTrue(agreements.accepted(self.alice["id"]))
        with anon.session_transaction() as sess:
            self.assertNotIn("login_next", sess)
            self.assertEqual(sess["user"]["id"], "alice-google-id")

    def test_old_signed_in_session_must_agree_before_using_the_site(self):
        legacy = self.client_for(self.alice, agreed=False)
        res = legacy.get("/dashboard")
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], "/join")
        res = legacy.get("/api/list")
        self.assertEqual(res.status_code, 403)
        self.assertEqual(res.get_json()["join"], "/join")
        self.assertEqual(legacy.post("/api/sell/x", json={"for_sale": True}).status_code, 403)
        self.assertEqual(legacy.get("/terms").status_code, 200)
        self.assertEqual(legacy.get("/privacy").status_code, 200)
        html = legacy.get("/join").get_data(as_text=True)
        self.assertIn("You are signed in as", html)
        self.assertIn("alice@example.com", html)
        self.assertIn("Agree and continue", html)
        res = legacy.post("/join", data={})
        self.assertEqual(res.status_code, 400)
        self.assertIsNone(agreements.read(self.alice["id"]))
        res = legacy.post("/join", data={"agree": "1"})
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], "/dashboard")
        self.assertTrue(agreements.accepted(self.alice["id"]))
        with legacy.session_transaction() as sess:
            self.assertEqual(sess["agreed"], agreements.JOIN_VERSION)
        self.assertEqual(legacy.get("/dashboard").status_code, 200)
        self.assertEqual(legacy.get("/api/list").status_code, 200)
        self.assertEqual(legacy.get("/logout").status_code, 302)

    def test_accepted_account_without_session_flag_is_let_in(self):
        agreements.record(self.alice)
        client = self.client_for(self.alice, agreed=False)
        res = client.get("/dashboard")
        self.assertEqual(res.status_code, 200)
        with client.session_transaction() as sess:
            self.assertEqual(sess["agreed"], agreements.JOIN_VERSION)

    def test_save_failure_keeps_the_person_out_and_shows_an_error(self):
        anon = self.client_for()
        state = self.sign_in_with_google(anon)
        self.google_returns(anon, state, self.bob)
        with unittest.mock.patch.object(web.agreements, "record", side_effect=OSError("disk full")):
            res = anon.post("/join", data={"agree": "1"})
        self.assertEqual(res.status_code, 503)
        self.assertIn("The agreement could not be saved", res.get_data(as_text=True))
        with anon.session_transaction() as sess:
            self.assertNotIn("user", sess)
            self.assertEqual(sess["pending_user"]["id"], "bob-google-id")
        self.assertIsNone(agreements.read(self.bob["id"]))
        legacy = self.client_for(self.alice, agreed=False)
        with unittest.mock.patch.object(web.agreements, "record", side_effect=OSError("disk full")):
            res = legacy.post("/join", data={"agree": "1"})
        self.assertEqual(res.status_code, 503)
        self.assertIn("The agreement could not be saved", res.get_data(as_text=True))
        self.assertEqual(legacy.get("/dashboard").status_code, 302)
        self.assertIsNone(agreements.read(self.alice["id"]))
        # Once the disk works again, the join finishes.
        res = legacy.post("/join", data={"agree": "1"})
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], "/dashboard")
        self.assertTrue(agreements.accepted(self.alice["id"]))

    def test_join_offers_a_passkey_when_google_is_off(self):
        anon = self.client_for()
        with unittest.mock.patch.object(web.googleauth, "configured", return_value=False):
            res = anon.get("/join")
            self.assertEqual(res.status_code, 200)
            html = res.get_data(as_text=True)
            self.assertIn('name="agree"', html)
            self.assertIn("data-passkey-create", html)
            self.assertIn("Create account with a passkey", html)
            res = anon.post("/join", data={"agree": "1"})
            self.assertEqual(res.status_code, 200)
            self.assertIn("Google sign-in is not open at the moment",
                          res.get_data(as_text=True))
            with anon.session_transaction() as sess:
                self.assertNotIn("oauth_state", sess)
            with unittest.mock.patch.object(web.passkeys, "available", return_value=False):
                res = anon.get("/join")
                self.assertEqual(res.status_code, 200)
                self.assertIn("Joining is not open yet", res.get_data(as_text=True))

    def test_signed_in_user_with_the_agreement_goes_from_join_to_my_list(self):
        alice = self.client_for(self.alice)
        res = alice.get("/join")
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], "/dashboard")
        res = alice.post("/join", data={"agree": "1"})
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], "/dashboard")
        self.assertIsNone(agreements.read(self.alice["id"]))

    def test_terms_and_privacy_state_the_deal_rules_and_legal_limits(self):
        anon = self.client_for()
        html = anon.get("/terms").get_data(as_text=True)
        plain = " ".join(html.split())
        for text in ("Deals between users are your own",
                     "agreement between the buyer and the seller only",
                     "The site is not a party to a deal",
                     "does not make, require, enforce or guarantee a deal",
                     "outside the site's jurisdiction",
                     "not responsible for what users agree",
                     "must settle it between themselves",
                     "fraud", "gross negligence", "death or personal injury",
                     "right that the law gives you as a consumer",
                     "rest still applies",
                     "does not decide a deal between users"):
            self.assertIn(text, plain, text)
        privacy = " ".join(anon.get("/privacy").get_data(as_text=True).split())
        self.assertIn("Your join agreement", privacy)
        self.assertIn("join agreement", privacy)

    def test_join_page_has_the_disclaimer_footer(self):
        anon = self.client_for()
        res = anon.get("/join")
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)
        self.assertIn("site-footer", html)
        self.assertIn("PSA, BGS or CGC can give a different grade", html)


if __name__ == "__main__":
    unittest.main()
