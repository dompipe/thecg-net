"""Passkey accounts and passkey sign-in (Windows Hello and other WebAuthn).

The browser calls are mocked at the server check boundary: the tests send the
same JSON shape the page sends and check the stored passkey, the account, the
session, and the claim of the visitor archive after payment.
"""

import io
import os
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as web  # noqa: E402
from grader import accounts, agreements, passkeys, pictures, profiles, usage, visitors  # noqa: E402


def small_png() -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (6, 8), (30, 100, 170)).save(buf, "PNG")
    return buf.getvalue()


def cred_key(text):
    """The browser's credential id: base64url of the raw id bytes."""
    return passkeys.b64u_encode(text.encode())


ANDROID_AAGUID = "ea9b8d66-4d01-1d21-3ce4-b6b48cb575d4"


def fake_credential(cred_id="CRED-ONE", user_handle=None, transports=None):
    kinds = ["internal"] if transports is None else list(transports)
    return {
        "id": cred_key(cred_id),
        "rawId": cred_key(cred_id),
        "type": "public-key",
        "response": {
            "clientDataJSON": "e30",
            "attestationObject": "e30",
            "authenticatorData": "e30",
            "signature": "e30",
            "transports": kinds,
        },
        "transports": kinds,
    }


class PasskeyTest(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        patcher = unittest.mock.patch.dict(os.environ, {"CARDER_DATA": self._temp.name})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.alice = {"id": "alice-google-id", "email": "alice@example.com", "name": "Alice",
                      "picture": "https://example.com/a.png"}
        profiles.save_profile(self.alice)
        agreements.record(self.alice)
        self.client = web.app.test_client()

    def signed_in(self, user=None):
        client = web.app.test_client()
        with client.session_transaction() as sess:
            sess["user"] = user or self.alice
            sess["agreed"] = agreements.JOIN_VERSION
        return client

    def register_new(self, cred_id="CRED-ONE", aaguid=None, transports=None, client=None):
        target = client or self.client
        res = target.post("/api/passkey/register/options",
                               json={"mode": "new", "agree": 1})
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        options = res.get_json()
        self.assertTrue(passkeys.b64u_decode(options["user"]["id"]).decode().startswith("pk-"))
        verified = {"credential_id": cred_id.encode(), "public_key": b"PUBLIC-KEY",
                    "sign_count": 0,
                    "aaguid": passkeys.WINDOWS_HELLO_AAGUIDS[0] if aaguid is None else aaguid,
                    "backed_up": False}
        with unittest.mock.patch.object(web.passkeys, "verify_registration",
                                        return_value=verified) as verify:
            res = target.post("/api/passkey/register/finish",
                              json={"credential": fake_credential(cred_id,
                                                                  transports=transports)})
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        return res.get_json(), verify

    def test_options_returns_json_for_the_browser(self):
        res = self.client.post("/api/passkey/register/options",
                               json={"mode": "new", "agree": 1})
        self.assertEqual(res.status_code, 200)
        options = res.get_json()
        self.assertEqual(options["rp"]["id"], "localhost")
        self.assertEqual(options["authenticatorSelection"]["residentKey"], "required")
        self.assertEqual(options["authenticatorSelection"]["userVerification"], "required")
        self.assertEqual(options["attestation"], "none")
        # ES256 and RS256 are offered, as Android and Windows passkeys use them.
        algorithms = [item["alg"] for item in options["pubKeyCredParams"]]
        self.assertIn(-7, algorithms)
        self.assertIn(-257, algorithms)
        self.assertTrue(options["challenge"])
        user_id = passkeys.b64u_decode(options["user"]["id"]).decode()
        self.assertTrue(user_id.startswith("pk-"))
        with self.client.session_transaction() as sess:
            self.assertEqual(sess["pk_reg"]["mode"], "new")
            self.assertEqual(sess["pk_reg"]["user_id"], user_id)
        # Without the ticked terms box nothing starts.
        res = self.client.post("/api/passkey/register/options", json={"mode": "new"})
        self.assertEqual(res.status_code, 400)
        self.assertIn("Tick the box", res.get_json()["error"])

    def test_a_new_account_with_a_passkey_is_signed_in_with_no_email(self):
        out, verify = self.register_new()
        self.assertEqual(out["mode"], "new")
        self.assertEqual(out["next"], "/dashboard")
        # The server checked the browser's answer with the site host and origin.
        args = verify.call_args[0]
        self.assertEqual(args[2], "localhost")
        self.assertEqual(args[3], web._site_base())
        with self.client.session_transaction() as sess:
            user = sess["user"]
            self.assertTrue(user["id"].startswith("pk-"))
            self.assertTrue(user["passkey"])
            self.assertEqual(user["email"], "")
            self.assertEqual(user["name"], "")
            self.assertEqual(sess["agreed"], agreements.JOIN_VERSION)
            self.assertNotIn("pk_reg", sess)
        self.assertTrue(agreements.accepted(user["id"]))
        stored = profiles.read(user["id"])
        self.assertTrue(stored["passkey"])
        listed = passkeys.list_for(user["id"])
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]["label"], "Windows Hello")
        self.assertEqual(passkeys.find(cred_key("CRED-ONE"))["sign_count"], 0)
        # A passkey account is not the owner address and gets the free cards.
        self.assertFalse(usage.status(user)["unlimited"])
        quota = self.client.get("/api/quota").get_json()["quota"]
        self.assertFalse(quota["unlimited"])
        self.assertFalse(quota["guest"])
        self.assertEqual(quota["remaining_cards"], usage.FREE_CARDS)

    def test_a_passkey_account_adds_name_and_email_and_pays_then_finishes(self):
        self.register_new()
        with self.client.session_transaction() as sess:
            user = dict(sess["user"])
        # Before payment the dashboard shows the name and email form.
        html = self.client.get("/dashboard").get_data(as_text=True)
        self.assertIn("Your name and email", html)
        self.assertIn("account-details-form", html)
        # Pay the month pass: no email yet, so the dashboard asks for the details.
        order = {"order_id": "ORDERPK1", "user_key": profiles.key(user["id"]),
                 "purpose": "pass", "amount": "10.00", "month": "2026-12", "back": "home"}
        from grader import sellers
        sellers.save_order(order)
        with unittest.mock.patch.object(web.paypal, "capture_order",
                                        return_value={"status": "COMPLETED"}):
            res = self.client.get("/paypal/return?token=ORDERPK1")
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], "/dashboard?pay=pass#account")
        self.assertTrue(usage.status(user)["pass_active"])
        html = self.client.get("/dashboard?pay=pass").get_data(as_text=True)
        self.assertIn("Payment received", html)
        self.assertIn("Add your name and email below to finish your account", html)
        # Save the name and email.
        res = self.client.post("/api/account/details",
                               json={"name": "Pat Passkey", "email": "pat@example.com"})
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        self.assertEqual(res.get_json()["email"], "pat@example.com")
        with self.client.session_transaction() as sess:
            self.assertEqual(sess["user"]["name"], "Pat Passkey")
            self.assertEqual(sess["user"]["email"], "pat@example.com")
            self.assertTrue(sess["user"]["passkey"])
        stored = profiles.read(user["id"])
        self.assertEqual(stored["name"], "Pat Passkey")
        self.assertEqual(stored["email"], "pat@example.com")
        self.assertTrue(stored["passkey"])
        # Bad input is refused.
        self.assertEqual(self.client.post("/api/account/details",
                                          json={"name": "Pat", "email": "not-mail"}).status_code, 400)
        self.assertEqual(self.client.post("/api/account/details",
                                          json={"name": "", "email": "pat@example.com"}).status_code, 400)
        # A Google account keeps its Google email.
        alice = self.signed_in()
        res = alice.post("/api/account/details", json={"name": "Alice",
                                                       "email": "other@example.com"})
        self.assertEqual(res.status_code, 400)

    def test_a_passkey_account_cannot_take_the_owner_address(self):
        owner = {"id": "owner-id", "email": "baboonxiv@gmail.com", "name": "Owner"}
        profiles.save_profile(owner)
        self.register_new()
        with self.client.session_transaction() as sess:
            user = dict(sess["user"])
        res = self.client.post("/api/account/details",
                               json={"name": "Owner?", "email": "baboonxiv@gmail.com"})
        self.assertEqual(res.status_code, 200)
        with self.client.session_transaction() as sess:
            who = sess["user"]
        self.assertTrue(who["passkey"])
        self.assertEqual(who["id"], user["id"])
        self.assertFalse(usage.is_unlimited(who))
        self.assertFalse(usage.status(who)["unlimited"])
        # The owner's Google account is still unlimited.
        self.assertTrue(usage.is_unlimited(owner))
        self.assertIsNotNone(profiles.read(user["id"]))

    def test_sign_in_with_a_passkey_opens_the_saved_account(self):
        self.register_new()
        with self.client.session_transaction() as sess:
            uid = sess["user"]["id"]
        self.client.post("/api/account/details",
                         json={"name": "Pat", "email": "pat@example.com"})
        passkeys.update_sign_count(cred_key("CRED-ONE"), 4)
        fresh = web.app.test_client()
        page = fresh.get("/login?next=/paypal/pass")
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        self.assertIn("Sign in with a passkey", html)
        self.assertIn("data-passkey-login", html)
        self.assertIn("passkeys.js", html)
        options = fresh.post("/api/passkey/login/options").get_json()
        self.assertEqual(options["allowCredentials"], [])
        self.assertEqual(options["userVerification"], "required")
        with unittest.mock.patch.object(web.passkeys, "verify_authentication",
                                        return_value={"sign_count": 5}) as verify:
            res = fresh.post("/api/passkey/login/finish",
                             json={"credential": fake_credential("CRED-ONE")})
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        self.assertEqual(res.get_json()["next"], "/paypal/pass")
        args = verify.call_args[0]
        self.assertEqual(args[4], b"PUBLIC-KEY")
        self.assertEqual(args[5], 4)
        self.assertEqual(passkeys.find(cred_key("CRED-ONE"))["sign_count"], 5)
        with fresh.session_transaction() as sess:
            user = sess["user"]
            self.assertEqual(user["id"], uid)
            self.assertEqual(user["email"], "pat@example.com")
            self.assertEqual(user["name"], "Pat")
            self.assertTrue(user["passkey"])
            self.assertEqual(sess["agreed"], agreements.JOIN_VERSION)
        # An unknown passkey is refused.
        fresh.post("/api/passkey/login/options")
        res = fresh.post("/api/passkey/login/finish",
                         json={"credential": fake_credential("OTHER-CRED")})
        self.assertEqual(res.status_code, 404)

    def test_sign_in_with_a_passkey_claims_the_visitor_archive(self):
        vhash = "b" * 32
        raw = small_png()
        saved = pictures.save(visitors.user_id(vhash), raw, "front")
        accounts.add(visitors.user_id(vhash), {
            "name": "Archived Card", "number": "3", "set": "Base", "year": "1999",
            "game": "pokemon", "side": "front", "photo": saved.name, "grade": 9.0,
        }, side="front")
        self.register_new()
        fresh = web.app.test_client()
        fresh.set_cookie(visitors.COOKIE, vhash)
        fresh.post("/api/passkey/login/options")
        with unittest.mock.patch.object(web.passkeys, "verify_authentication",
                                        return_value={"sign_count": 1}):
            res = fresh.post("/api/passkey/login/finish",
                             json={"credential": fake_credential("CRED-ONE")})
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        with fresh.session_transaction() as sess:
            uid = sess["user"]["id"]
        # No pass yet: the archive waits in the browser.
        self.assertTrue(visitors.has_archive(vhash))
        # Paying the pass moves the archive into the account.
        from grader import sellers
        sellers.save_order({"order_id": "ORDERPK2", "user_key": profiles.key(uid),
                            "purpose": "pass", "amount": "10.00", "month": "2026-12",
                            "back": "home"})
        with unittest.mock.patch.object(web.paypal, "capture_order",
                                        return_value={"status": "COMPLETED"}):
            res = fresh.get("/paypal/return?token=ORDERPK2")
        self.assertEqual(res.status_code, 302)
        cards = accounts.read(uid)
        self.assertEqual([card["name"] for card in cards], ["Archived Card"])
        self.assertFalse(visitors.has_archive(vhash))
        photo = fresh.get("/my-photo/" + saved.name)
        self.assertEqual(photo.status_code, 200)
        self.assertEqual(photo.data, pictures.read(uid, saved.name))
        photo.close()

    def test_a_signed_in_account_adds_and_removes_passkeys(self):
        client = self.signed_in()
        res = client.post("/api/passkey/register/options", json={"mode": "add"})
        self.assertEqual(res.status_code, 200)
        verified = {"credential_id": b"ALICE-CRED", "public_key": b"ALICE-KEY",
                    "sign_count": 0, "aaguid": "", "backed_up": True}
        with unittest.mock.patch.object(web.passkeys, "verify_registration",
                                        return_value=verified):
            res = client.post("/api/passkey/register/finish",
                              json={"credential": fake_credential("ALICE-CRED")})
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        self.assertEqual(res.get_json()["mode"], "add")
        self.assertEqual(len(passkeys.list_for(self.alice["id"])), 1)
        self.assertEqual(passkeys.list_for(self.alice["id"])[0]["label"],
                         "This device's passkey")
        html = client.get("/dashboard").get_data(as_text=True)
        self.assertIn("Passkeys", html)
        self.assertIn("btn-passkey-add", html)
        # Removing a passkey of a Google account is allowed.
        res = client.post("/api/passkey/remove", json={"id": cred_key("ALICE-CRED")})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(passkeys.list_for(self.alice["id"]), [])
        # Another account cannot remove it.
        self.register_new("PK-CRED")
        with self.client.session_transaction() as sess:
            uid = sess["user"]["id"]
        res = client.post("/api/passkey/remove", json={"id": cred_key("PK-CRED")})
        self.assertEqual(res.status_code, 404)
        # The only passkey of a passkey account stays: no lockout.
        res = self.client.post("/api/passkey/remove", json={"id": cred_key("PK-CRED")})
        self.assertEqual(res.status_code, 400)
        self.assertIn("Add another passkey", res.get_json()["error"])
        self.assertEqual(passkeys.count_for(uid), 1)
        # A visitor cannot add a passkey to an account.
        anon = web.app.test_client()
        self.assertEqual(anon.post("/api/passkey/register/options",
                                   json={"mode": "add"}).status_code, 401)

    def test_the_signin_page_offers_google_and_a_passkey(self):
        anon = web.app.test_client()
        with unittest.mock.patch.object(web.googleauth, "configured", return_value=True):
            html = anon.get("/login").get_data(as_text=True)
        self.assertIn('class="btn google-btn google-wide" id="google-signin-btn" href="/auth/google"', html)
        self.assertIn("Sign in with Google", html)
        self.assertIn("Sign in with a passkey", html)
        self.assertIn("passkeys.js", html)
        with unittest.mock.patch.object(web.googleauth, "configured", return_value=True), \
                unittest.mock.patch.object(web.googleauth, "login_url",
                                           return_value="https://google.test/auth"):
            res = anon.get("/auth/google")
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], "https://google.test/auth")
        with anon.session_transaction() as sess:
            self.assertTrue(sess["oauth_state"])

    def test_an_android_passkey_is_labelled_and_signs_in(self):
        # A passkey made on Android with Google Password Manager.
        out, verify = self.register_new("ANDROID-CRED", aaguid=ANDROID_AAGUID,
                                        transports=["internal", "hybrid"])
        uid = None
        with self.client.session_transaction() as sess:
            uid = sess["user"]["id"]
        listed = passkeys.list_for(uid)
        self.assertEqual(listed[0]["label"], "Google Password Manager (Android)")
        self.assertEqual(listed[0]["transports"], ["internal", "hybrid"])
        self.assertEqual(passkeys.find(cred_key("ANDROID-CRED"))["label"],
                         "Google Password Manager (Android)")
        # Sign in from an Android browser.
        android = web.app.test_client()
        ua = ("Mozilla/5.0 (Linux; Android 15; Pixel 9) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/159.0.0.0 Mobile Safari/537.36")
        page = android.get("/login", headers={"User-Agent": ua})
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        self.assertIn("Sign in with a passkey", html)
        self.assertIn("On Android or iPhone it uses the screen lock", html)
        self.assertIn("passkeys.js", html)
        self.assertEqual(android.post("/api/passkey/login/options",
                                      headers={"User-Agent": ua}).status_code, 200)
        with unittest.mock.patch.object(web.passkeys, "verify_authentication",
                                        return_value={"sign_count": 1}):
            res = android.post("/api/passkey/login/finish",
                               headers={"User-Agent": ua},
                               json={"credential": fake_credential(
                                   "ANDROID-CRED", transports=["internal", "hybrid"])})
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        self.assertEqual(res.get_json()["next"], "/dashboard")
        with android.session_transaction() as sess:
            self.assertEqual(sess["user"]["id"], uid)
            self.assertTrue(sess["user"]["passkey"])
        self.assertIn("Google Password Manager (Android)",
                      android.get("/dashboard").get_data(as_text=True))
        # The visitor cookie of the phone browser is used, not a new one.
        self.assertNotIn("carder_visitor", res.headers.get("Set-Cookie", ""))

    def test_passkey_labels_cover_android_phones_and_keys(self):
        self.assertEqual(passkeys.label_for(ANDROID_AAGUID, ["internal", "hybrid"]),
                         "Google Password Manager (Android)")
        self.assertEqual(passkeys.label_for("", ["internal", "hybrid"]),
                         "Phone or tablet passkey")
        self.assertEqual(passkeys.label_for("", ["internal"]), "This device's passkey")
        self.assertEqual(passkeys.label_for("", ["usb"]), "Security key")
        self.assertEqual(passkeys.label_for("fbfc3007-154e-4ecc-8c0b-6e020557d7bd", []),
                         "iPhone, iPad or Mac passkey")
        self.assertEqual(passkeys.label_for("", []), "Passkey")

    def test_a_phone_passkey_from_a_qr_code_belongs_to_the_google_account(self):
        client = self.signed_in()
        res = client.post("/api/passkey/register/options", json={"mode": "add"})
        self.assertEqual(res.status_code, 200)
        verified = {"credential_id": b"PHONE-CRED", "public_key": b"PHONE-KEY",
                    "sign_count": 0, "aaguid": "", "backed_up": True}
        with unittest.mock.patch.object(web.passkeys, "verify_registration",
                                        return_value=verified):
            res = client.post("/api/passkey/register/finish",
                              json={"credential": fake_credential(
                                  "PHONE-CRED", transports=["hybrid"])})
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        listed = passkeys.list_for(self.alice["id"])
        self.assertEqual(listed[0]["label"], "Phone or tablet passkey")
        # The phone can now sign in through the QR code.
        phone = web.app.test_client()
        phone.post("/api/passkey/login/options")
        with unittest.mock.patch.object(web.passkeys, "verify_authentication",
                                        return_value={"sign_count": 1}):
            res = phone.post("/api/passkey/login/finish",
                             json={"credential": fake_credential(
                                 "PHONE-CRED", transports=["hybrid"])})
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        with phone.session_transaction() as sess:
            self.assertEqual(sess["user"]["id"], self.alice["id"])
            self.assertEqual(sess["user"]["email"], "alice@example.com")

    def test_a_passkey_account_combines_with_a_google_account_by_email(self):
        self.register_new("MERGE-CRED")
        with self.client.session_transaction() as sess:
            pk_id = sess["user"]["id"]
        accounts.add(pk_id, {"name": "Passkey Card", "number": "9", "set": "Base",
                             "year": "1999", "game": "pokemon", "side": "front",
                             "grade": 9.0}, side="front")
        raw = small_png()
        saved = pictures.save(pk_id, raw, "front")
        profiles.set_paypal_email({"id": pk_id, "email": "pat@example.com", "name": "Pat"},
                                  "pat-pay@example.com")
        usage.credit_pass({"id": pk_id, "email": "pat@example.com"})
        # Alice already has a Google account with the same email (different case).
        res = self.client.post("/api/account/details",
                               json={"name": "Pat Passkey", "email": "ALICE@example.com"})
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        self.assertEqual(res.get_json()["email"], "alice@example.com")
        # A typed email alone does not take over the Google account.
        with self.client.session_transaction() as sess:
            who = sess["user"]
            self.assertEqual(who["id"], pk_id)
            self.assertTrue(who.get("passkey"))
        self.assertIsNotNone(profiles.read(pk_id))
        self.assertEqual(passkeys.find(cred_key("MERGE-CRED"))["user_id"], pk_id)
        # In the same browser, the passkey login plus Google login prove both.
        with self.client.session_transaction() as sess:
            sess["oauth_state"] = "STATE-MERGE"
        with unittest.mock.patch.object(web.googleauth, "read_code", return_value=self.alice):
            res = self.client.get("/auth/google/callback?state=STATE-MERGE&code=CODE")
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], "/dashboard")
        with self.client.session_transaction() as sess:
            who = sess["user"]
            self.assertEqual(who["id"], self.alice["id"])
            self.assertFalse(who.get("passkey"))
        # Both accounts' data is now in the one Google account.
        cards = accounts.read(self.alice["id"])
        self.assertIn("Passkey Card", [card["name"] for card in cards])
        self.assertEqual(accounts.read(pk_id), [])
        self.assertTrue((pictures.folder(self.alice["id"]) / saved.name).is_file())
        self.assertTrue(usage.status(self.alice)["pass_active"])
        self.assertEqual(profiles.read(self.alice["id"])["paypal_email"], "pat-pay@example.com")
        self.assertIsNone(profiles.read(pk_id))
        self.assertEqual(passkeys.list_for(pk_id), [])
        self.assertEqual(len(passkeys.list_for(self.alice["id"])), 1)
        self.assertEqual(passkeys.find(cred_key("MERGE-CRED"))["user_id"], self.alice["id"])
        self.assertTrue(agreements.accepted(self.alice["id"]))
        # Signing in with the Windows passkey now opens the same Google account.
        fresh = web.app.test_client()
        fresh.post("/api/passkey/login/options")
        with unittest.mock.patch.object(web.passkeys, "verify_authentication",
                                        return_value={"sign_count": 1}):
            res = fresh.post("/api/passkey/login/finish",
                             json={"credential": fake_credential("MERGE-CRED")})
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        with fresh.session_transaction() as sess:
            self.assertEqual(sess["user"]["id"], self.alice["id"])
            self.assertEqual(sess["user"]["email"], "alice@example.com")
            self.assertFalse(sess["user"].get("passkey"))

    def test_a_fresh_google_sign_in_does_not_merge_without_the_passkey_session(self):
        self.register_new("GOOGLE-MERGE-CRED")
        with self.client.session_transaction() as sess:
            pk_id = sess["user"]["id"]
        res = self.client.post("/api/account/details",
                               json={"name": "Pat Passkey", "email": "pat@example.com"})
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        accounts.add(pk_id, {"name": "Saved By Passkey", "number": "11", "set": "Base",
                             "year": "2000", "game": "pokemon", "side": "front",
                             "grade": 8.5}, side="front")
        google_pat = {"id": "pat-google-id", "email": "Pat@Example.com", "name": "Pat Google",
                      "picture": "https://example.com/p.png"}
        fresh = web.app.test_client()
        with fresh.session_transaction() as sess:
            sess["oauth_state"] = "STATE-PAT"
        with unittest.mock.patch.object(web.googleauth, "read_code", return_value=google_pat):
            res = fresh.get("/auth/google/callback?state=STATE-PAT&code=CODE")
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], "/join")
        with fresh.session_transaction() as sess:
            self.assertEqual(sess["pending_user"]["id"], "pat-google-id")
            self.assertEqual(sess["pending_user"]["email"], "Pat@Example.com")
        # The passkey account stays separate because Google alone does not prove it.
        self.assertEqual(accounts.read("pat-google-id"), [])
        self.assertEqual([card["name"] for card in accounts.read(pk_id)],
                         ["Saved By Passkey"])
        res = fresh.post("/join", data={"agree": "1"})
        self.assertEqual(res.status_code, 302)
        with fresh.session_transaction() as sess:
            self.assertEqual(sess["user"]["id"], "pat-google-id")
        self.assertEqual(accounts.read("pat-google-id"), [])
        self.assertEqual(passkeys.find(cred_key("GOOGLE-MERGE-CRED"))["user_id"], pk_id)
        self.assertIsNotNone(profiles.read(pk_id))

    def test_signing_in_with_google_combines_a_passkey_account_by_email(self):
        self.register_new("SAME-SESSION-CRED")
        with self.client.session_transaction() as sess:
            pk_id = sess["user"]["id"]
        self.client.post("/api/account/details",
                         json={"name": "Pat Passkey", "email": "pat@example.com"})
        accounts.add(pk_id, {"name": "Saved By Passkey", "number": "11", "set": "Base",
                             "year": "2000", "game": "pokemon", "side": "front",
                             "grade": 8.5}, side="front")
        raw = small_png()
        saved = pictures.save(pk_id, raw, "front")
        usage.credit_pass({"id": pk_id, "email": "pat@example.com"})
        google_pat = {"id": "pat-google-id", "email": "Pat@Example.com", "name": "Pat Google",
                      "picture": "https://example.com/p.png"}
        with self.client.session_transaction() as sess:
            sess["oauth_state"] = "STATE-PAT"
        with unittest.mock.patch.object(web.googleauth, "read_code", return_value=google_pat):
            res = self.client.get("/auth/google/callback?state=STATE-PAT&code=CODE")
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], "/dashboard")
        with self.client.session_transaction() as sess:
            self.assertEqual(sess["user"]["id"], "pat-google-id")
            self.assertEqual(sess["user"]["email"], "Pat@Example.com")
            self.assertFalse(sess["user"].get("passkey"))
        self.assertEqual([card["name"] for card in accounts.read("pat-google-id")],
                         ["Saved By Passkey"])
        self.assertEqual(accounts.read(pk_id), [])
        self.assertTrue((pictures.folder("pat-google-id") / saved.name).is_file())
        self.assertTrue(usage.status(google_pat)["pass_active"])
        self.assertEqual(passkeys.list_for(pk_id), [])
        self.assertEqual(len(passkeys.list_for("pat-google-id")), 1)
        self.assertIsNone(profiles.read(pk_id))
        self.assertTrue(agreements.accepted("pat-google-id"))

    def test_the_join_page_offers_a_passkey_account(self):
        anon = web.app.test_client()
        with unittest.mock.patch.object(web.googleauth, "configured", return_value=True):
            html = anon.get("/join").get_data(as_text=True)
        self.assertIn("Join with Google", html)
        self.assertIn("Create account with a passkey", html)
        self.assertIn("data-passkey-create", html)
        self.assertIn("passkeys.js", html)
        self.assertIn("Google Password Manager on Android", html)


if __name__ == "__main__":
    unittest.main()
