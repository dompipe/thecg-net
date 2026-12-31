"""Anonymous site reviews and private license address checks."""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as web  # noqa: E402
from grader import accounts, agreements, idcheck, profiles, reviews  # noqa: E402
from PIL import Image  # noqa: E402


SAMPLE_LICENSE = """
CALIFORNIA
DRIVER LICENSE
DL 1234567
LN SMITH
FN ALICE M
12 MAIN ST
LOS ANGELES CA 90001
DOB 01/01/1990
EXP 01/01/2030
"""

SAMPLE_COMMA = """
TEXAS
DRIVER LICENSE
SMITH, ALICE
12 MAIN ST
AUSTIN TX 78701
"""


def small_png(color=(180, 40, 40), size=(40, 30)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "PNG")
    return buf.getvalue()


class BaseCase(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self._env = unittest.mock.patch.dict(os.environ, {"CARDER_DATA": self._temp.name})
        self._env.start()
        self.addCleanup(self._env.stop)
        self.alice = {"id": "alice-id", "email": "alice@example.com", "name": "Alice"}
        self.bob = {"id": "bob-id", "email": "bob@example.com", "name": "Bob"}
        self.owner = {"id": "owner-id", "email": "baboonxiv@gmail.com", "name": "Owner"}
        for user in (self.alice, self.bob, self.owner):
            profiles.save_profile(user)
            agreements.record(user)
        self.postal_result = {
            "checked": True, "matched": True, "source": "USPS",
            "standardized": "12 MAIN ST, AUSTIN, TX 78701-1234", "note": "",
            "at": "2026-12-23T00:00:00Z",
        }
        self._postal = unittest.mock.patch.object(
            web.postal, "check_address",
            side_effect=lambda *args, **kwargs: dict(self.postal_result))
        self._postal.start()
        self.addCleanup(self._postal.stop)
        self.name_result = {
            "checked": True, "matched": True, "kind": "resident",
            "owner": "SMITH JOHN", "note": "", "at": "2026-12-23T00:00:00Z",
        }
        self._name = unittest.mock.patch.object(
            web.namecheck, "check_name",
            side_effect=lambda *args, **kwargs: dict(self.name_result))
        self._name.start()
        self.addCleanup(self._name.stop)

    def client_for(self, user=None):
        client = web.app.test_client()
        if user:
            with client.session_transaction() as sess:
                sess["user"] = user
                sess["agreed"] = agreements.JOIN_VERSION
        return client

    def scan_front(self, client, front_bytes):
        """The camera scan step: /verify/scan reads the front picture and marks it scanned."""
        with unittest.mock.patch.object(idcheck, "_ocr_text", return_value="12 MAIN ST"):
            res = client.post("/verify/scan",
                              data={"license_front": (io.BytesIO(front_bytes), "front.png")},
                              content_type="multipart/form-data")
        self.assertEqual(res.status_code, 200)
        return res

    def add_card_for_sale(self, user):
        payload = {
            "game": "sports", "set": "1986-87 Fleer", "number": "57",
            "name": "Michael Jordan", "year": "1986-87", "scale": "psa",
            "grade": 9.0, "side": "front",
            "subgrades": {"centering": 9.5, "corners": 9.0, "edges": 9.0, "surface": 9.0},
        }
        accounts.add(user["id"], dict(payload, side="back"), side="back")
        front = accounts.add(user["id"], payload, side="front")[0]
        accounts.set_for_sale(user["id"], front["id"], True)
        return front

    def license_form(self, **overrides):
        data = {
            "first_name": "Alice", "last_name": "Smith", "address": "12 Main St",
            "city": "Austin", "state": "tx", "zip": "78701", "license_state": "TX",
            "license_front": (io.BytesIO(small_png()), "front.png"),
            "license_back": (io.BytesIO(small_png((40, 80, 180))), "back.png"),
        }
        data.update(overrides)
        return data


class ReviewsTest(BaseCase):
    def test_review_page_and_anonymous_counts(self):
        client = self.client_for()
        page = client.get("/review")
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        self.assertIn("How is the site?", html)
        for star in range(1, 6):
            self.assertIn('data-review-star="%d"' % star, html)
        self.assertIn("data-review-skip", html)

        res = client.post("/api/review", json={"stars": 5})
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.get_json()["ok"])
        client.post("/api/review", json={"stars": 4})
        client.post("/api/review", json={"stars": 0})
        client.post("/api/review", json={"stars": 99})  # not 1-5 counts as skip

        saved = json.loads((accounts.root() / "reviews.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["stars"], {"1": 0, "2": 0, "3": 0, "4": 1, "5": 1})
        self.assertEqual(saved["skipped"], 2)
        text = json.dumps(saved)
        self.assertNotIn("alice", text.lower())
        self.assertNotIn("email", text.lower())
        for field in ("user", "ip", "id", "email", "name"):
            self.assertNotIn(field, saved)

        stats = reviews.summary()
        self.assertEqual(stats["rated"], 2)
        self.assertEqual(stats["total"], 4)
        self.assertEqual(stats["average"], 4.5)

    def test_owner_review_is_not_counted(self):
        stats = reviews.summary()
        self.assertEqual(stats["total"], 0)
        res = self.client_for(self.owner).post("/api/review", json={"stars": 5})
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.get_json().get("owner"))
        self.assertEqual(reviews.summary()["total"], 0)

    def test_index_has_review_prompt_and_script(self):
        html = self.client_for().get("/grader").get_data(as_text=True)
        self.assertIn('id="review-prompt"', html)
        self.assertIn("review.js", html)
        self.assertIn("window.USER_KEY", html)
        with open("static/app.js", encoding="utf-8") as fh:
            self.assertIn("cgNoteGradedCard", fh.read())

    def test_analytics_shows_review_panel(self):
        reviews.record(5)
        reviews.record(0)
        html = self.client_for(self.alice).get("/analytics").get_data(as_text=True)
        self.assertIn("Site reviews", html)
        self.assertIn("Give a review", html)


class IdCheckTest(BaseCase):
    def test_paused_license_verification_blocks_verify(self):
        idcheck.pause_path().write_text("mailbridge down", encoding="utf-8")
        alice = self.client_for(self.alice)
        page = alice.get("/verify").get_data(as_text=True)
        self.assertIn("paused for now", page)
        self.assertNotIn('id="id-cam"', page)
        self.assertNotIn('id="id-submit"', page)
        self.assertNotIn("idcamera.js", page)
        dash = alice.get("/dashboard").get_data(as_text=True)
        self.assertIn("paused for now", dash)
        res = alice.post("/verify", data=self.license_form(),
                         content_type="multipart/form-data")
        self.assertEqual(res.status_code, 503)
        res = alice.post("/verify/change-request", data={"note": "new name"})
        self.assertEqual(res.status_code, 503)
        res = alice.post("/verify/scan",
                         data={"license_front": (io.BytesIO(small_png()), "front.png")},
                         content_type="multipart/form-data")
        self.assertEqual(res.status_code, 503)
        owner = self.client_for(self.owner)
        self.assertEqual(owner.get("/id-checks").status_code, 200)
        idcheck.pause_path().unlink()
        page = alice.get("/verify").get_data(as_text=True)
        self.assertNotIn("paused for now", page)
        self.assertIn('id="id-cam"', page)

    def test_verification_page_compares_license_with_saved_fields(self):
        saved = {"first_name": "Anthony", "last_name": "Pulse",
                 "address": "3017 Fenton Road", "city": "FLINT", "state": "MI",
                 "zip": "48507", "license_state": "MI"}
        read = {"first_name": "ANTHONY DAVID", "last_name": "PULSE",
                "address": "3017 FENTON RD", "city": "FLINT", "state": "MI",
                "zip": "48507", "license_state": "MI"}
        rows = idcheck.compare_license_fields(saved, read)
        self.assertEqual([row["result"] for row in rows], ["match"] * len(rows))
        self.assertEqual(rows[2]["label"], "Street address")
        self.assertEqual(rows[2]["read"], "3017 FENTON RD")
        rows = {row["field"]: row["result"] for row in idcheck.compare_license_fields(saved, {})}
        self.assertEqual(set(rows.values()), {"not_read"})
        rows = {row["field"]: row["result"]
                for row in idcheck.compare_license_fields(saved, dict(read, zip="48508"))}
        self.assertEqual(rows["zip"], "different")
        self.assertEqual(rows["city"], "match")

        # The word check against the text read on the license front.
        good = ["ANTHONY DAVID, JR PULSE 3017 FENTON RD FLINT, MI 48507-1574"]
        rows = idcheck.compare_license_text(saved, good)
        self.assertEqual([row["result"] for row in rows], ["match"] * len(rows))
        partly = ["ANTHONY DAVID PULSE FENTON RD FLINT MI 48507-1574"]
        rows = {row["field"]: row for row in idcheck.compare_license_text(saved, partly)}
        self.assertEqual(rows["address"]["result"], "partly")
        self.assertEqual(rows["address"]["read"], "FENTON RD")
        self.assertEqual(rows["first_name"]["result"], "match")
        rows = {row["field"]: row["result"] for row in idcheck.compare_license_text(saved, [])}
        self.assertEqual(set(rows.values()), {"not_read"})
        # A state code can be found by the printed state name.
        named = ["ANTHONY PULSE FENTON RD FLINT MICHIGAN 48507"]
        rows = {row["field"]: row for row in idcheck.compare_license_text(saved, named)}
        self.assertEqual(rows["state"]["result"], "match")
        self.assertEqual(rows["state"]["read"], "MICHIGAN")
        self.assertEqual(rows["license_state"]["result"], "match")

        # The owner verification page shows the photo, saved fields, found words and result.
        key = profiles.key(self.alice["id"])
        folder = idcheck.folder()
        (folder / (key + ".json")).write_text(json.dumps(dict(
            saved, status="pending", submitted_at="2026-12-24T00:00:00Z")), encoding="utf-8")
        (folder / key).mkdir(exist_ok=True)
        (folder / key / "front.webp").write_bytes(small_png())
        with unittest.mock.patch.object(idcheck, "_ocr_verify_texts", return_value=good):
            result = idcheck.verify_license(key)
        self.assertTrue(result["checked"])
        self.assertTrue(result["ok"])
        self.assertIn("Every saved field was found", result["note"])
        with unittest.mock.patch.object(idcheck, "_ocr_verify_texts", return_value=partly):
            result = idcheck.verify_license(key)
        self.assertFalse(result["ok"])
        self.assertIn("Street address (partly found)", result["note"])
        with unittest.mock.patch.object(idcheck, "_ocr_verify_texts", return_value=[]):
            result = idcheck.verify_license(key)
        self.assertFalse(result["checked"])
        self.assertIn("No printed text", result["note"])

        owner = self.client_for(self.owner)
        with unittest.mock.patch.object(idcheck, "_ocr_verify_texts", return_value=good):
            page = owner.get("/id-checks/" + key)
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        for text in ("License verification", "Matches", "Saved field", "Found on license",
                     "3017 Fenton Road", "3017 FENTON RD", "Match", "Accept", "Revoke"):
            self.assertIn(text, html)
        anon = self.client_for()
        self.assertNotEqual(anon.get("/id-checks/" + key).status_code, 200)

    def test_verify_requires_sign_in(self):
        client = self.client_for()
        res = client.get("/verify")
        self.assertEqual(res.status_code, 302)
        self.assertIn("/login", res.headers["Location"])

    def test_member_sends_license_and_owner_reviews(self):
        alice = self.client_for(self.alice)
        page = alice.get("/verify")
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        self.assertIn("Send your license check", html)
        self.assertIn('id="id-cam"', html)
        self.assertIn("idcamera.js", html)
        self.assertIn("Take picture of front", html)
        self.assertNotIn("Verify again with my ID", html)
        self.assertNotIn("Send picture files instead", html)
        self.assertNotIn("image/png", html)

        # A posted picture file without the camera scan is refused.
        res = alice.post("/verify", data=self.license_form(), content_type="multipart/form-data")
        self.assertEqual(res.status_code, 400)
        self.assertIn("Take the license photos with the camera", res.get_data(as_text=True))
        self.assertEqual(idcheck.get(self.alice["id"])["status"], "")

        front = small_png()
        self.scan_front(alice, front)
        res = alice.post("/verify", data=self.license_form(license_front=(io.BytesIO(front), "front.png")),
                         content_type="multipart/form-data")
        self.assertEqual(res.status_code, 302)
        # The camera check ends on the dashboard with a notice.
        self.assertEqual(res.headers["Location"], "/dashboard?verify=sent")
        dash = alice.get("/dashboard?verify=sent").get_data(as_text=True)
        self.assertIn("Your license was sent. Your address check is waiting for review.", dash)
        key = profiles.key(self.alice["id"])
        record = json.loads((accounts.root() / "id_checks" / (key + ".json")).read_text(encoding="utf-8"))
        self.assertEqual(record["status"], "pending")
        self.assertEqual(record["state"], "TX")
        self.assertEqual(record["city"], "Austin")
        front = accounts.root() / "id_checks" / key / "front.webp"
        back = accounts.root() / "id_checks" / key / "back.webp"
        self.assertTrue(front.is_file() and back.is_file())
        # Re-saved as clean WebP, not the PNG bytes sent.
        with Image.open(front) as img:
            self.assertEqual(img.format, "WEBP")

        # Member sees the check on the page and can open only their own pictures.
        page = alice.get("/verify?sent=1").get_data(as_text=True)
        self.assertIn("Waiting for review", page)
        self.assertIn("12 Main St", page)
        # The saved check is read-only. The camera is right on this page, so a
        # new check starts here without another screen.
        self.assertIn("Take picture of front", page)
        self.assertIn('id="id-cam"', page)
        self.assertNotIn("Verify again with my ID", page)
        self.assertNotIn("id-verify-again", page)
        self.assertNotIn('value="Alice"', page)
        again_page = alice.get("/verify?again=1").get_data(as_text=True)
        self.assertIn("Take picture of front", again_page)
        self.assertNotIn('value="Alice"', again_page)
        self.assertNotIn('value="12 Main St"', again_page)
        self.assertEqual(alice.get("/id-check/%s/front" % key).status_code, 200)
        self.assertEqual(alice.get("/id-check/%s/back" % key).status_code, 200)

        # Another member gets 404 for the pictures, the review page and the review POST.
        bob = self.client_for(self.bob)
        bob_key = profiles.key(self.bob["id"])
        self.assertEqual(bob.get("/id-check/%s/front" % key).status_code, 404)
        self.assertEqual(bob.get("/id-check/%s/front" % bob_key).status_code, 404)
        self.assertEqual(bob.get("/id-checks").status_code, 404)
        self.assertEqual(bob.post("/id-checks/%s" % key, data={"decision": "verified"}).status_code, 404)

        # Owner opens the list and both pictures, then verifies.
        owner = self.client_for(self.owner)
        listing = owner.get("/id-checks")
        self.assertEqual(listing.status_code, 200)
        self.assertIn("Alice Smith", listing.get_data(as_text=True))
        self.assertEqual(owner.get("/id-check/%s/front" % key).status_code, 200)
        self.assertEqual(owner.get("/id-check/%s/back" % key).status_code, 200)
        res = owner.post("/id-checks/%s" % key, data={"decision": "verified", "note": "Address matches"})
        self.assertEqual(res.status_code, 302)
        self.assertEqual(idcheck.get(self.alice["id"])["status"], "verified")
        self.assertIn("Verified", alice.get("/verify").get_data(as_text=True))

        owner.post("/id-checks/%s" % key, data={"decision": "rejected", "note": "Picture is blurry"})
        page = alice.get("/verify").get_data(as_text=True)
        self.assertIn("Not verified", page)
        self.assertIn("Picture is blurry", page)
        dash = alice.get("/dashboard").get_data(as_text=True)
        self.assertIn("Not verified", dash)
        self.assertIn("/verify", dash)
        self.assertNotIn("/id-checks", dash)
        self.assertIn("/id-checks", owner.get("/dashboard").get_data(as_text=True))

    def test_owner_gets_mail_and_details_page_for_a_new_license_check(self):
        alice = self.client_for(self.alice)
        front = small_png()
        self.scan_front(alice, front)
        with unittest.mock.patch.object(web.notify, "send_new_id_check", return_value=True) as mail, \
                unittest.mock.patch.object(web.push, "send_owner_push", return_value=1) as alert:
            res = alice.post("/verify", data=self.license_form(
                license_front=(io.BytesIO(front), "front.png")),
                content_type="multipart/form-data")
        self.assertEqual(res.status_code, 302)
        key = profiles.key(self.alice["id"])
        mail.assert_called_once()
        member, email, link = mail.call_args[0][:3]
        self.assertEqual(member, "Alice")
        self.assertEqual(email, "alice@example.com")
        self.assertTrue(link.endswith("/id-checks/" + key), link)
        alert.assert_called_once()
        self.assertIn("New license check: Alice", alert.call_args[0][0])
        self.assertEqual(alert.call_args[0][2], "/id-checks/" + key)

        # The owner account does not mail itself, and a mail error never stops the send.
        owner = self.client_for(self.owner)
        front = small_png()
        self.scan_front(owner, front)
        with unittest.mock.patch.object(web.notify, "send_new_id_check", return_value=True) as mail, \
                unittest.mock.patch.object(web.push, "send_owner_push", return_value=1) as alert:
            res = owner.post("/verify", data=self.license_form(
                license_front=(io.BytesIO(front), "front.png")),
                content_type="multipart/form-data")
        self.assertEqual(res.status_code, 302)
        mail.assert_not_called()
        alert.assert_not_called()
        bob = self.client_for(self.bob)
        front = small_png()
        self.scan_front(bob, front)
        with unittest.mock.patch.object(web.notify, "send_new_id_check", side_effect=OSError("down")), \
                unittest.mock.patch.object(web.push, "send_owner_push", side_effect=OSError("down")):
            res = bob.post("/verify", data=self.license_form(
                license_front=(io.BytesIO(front), "front.png")),
                content_type="multipart/form-data")
        self.assertEqual(res.status_code, 302)
        self.assertEqual(idcheck.get(self.bob["id"])["status"], "pending")

        # Only the owner opens the details page with the license and the filled fields.
        page = owner.get("/id-checks/" + key)
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        for text in ("Alice", "Smith", "12 Main St", "Austin", "TX", "78701",
                     "/id-check/%s/front" % key, "/id-check/%s/back" % key,
                     ">Accept</button>", ">Revoke</button>",
                     "Form fields filled by the member"):
            self.assertIn(text, html)
        self.assertIn("/id-checks/" + key, owner.get("/id-checks").get_data(as_text=True))
        self.assertEqual(self.client_for(self.bob).get("/id-checks/" + key).status_code, 404)
        self.assertEqual(self.client_for().get("/id-checks/" + key).status_code, 404)
        self.assertEqual(owner.get("/id-checks/not-a-key").status_code, 404)

    def test_owner_pages_through_checks_and_accepts_or_revokes_in_one_click(self):
        for user, color in ((self.alice, (180, 40, 40)), (self.bob, (40, 80, 180))):
            client = self.client_for(user)
            front = small_png(color)
            self.scan_front(client, front)
            with unittest.mock.patch.object(web.notify, "send_new_id_check", return_value=True):
                res = client.post("/verify", data=self.license_form(
                    license_front=(io.BytesIO(front), "front.png"),
                    license_back=(io.BytesIO(small_png((40, 80, 180))), "back.png")),
                    content_type="multipart/form-data")
            self.assertEqual(res.status_code, 302)
        alice_key = profiles.key(self.alice["id"])
        bob_key = profiles.key(self.bob["id"])
        owner = self.client_for(self.owner)
        page_a = owner.get("/id-checks/" + alice_key).get_data(as_text=True)
        page_b = owner.get("/id-checks/" + bob_key).get_data(as_text=True)
        self.assertIn("of <b>2</b>", page_a)
        self.assertIn("of <b>2</b>", page_b)
        if "Check <b>1</b> of <b>2</b>" in page_a:
            first_key, second_key = alice_key, bob_key
            first_page, second_page = page_a, page_b
        else:
            first_key, second_key = bob_key, alice_key
            first_page, second_page = page_b, page_a
        self.assertIn("Check <b>1</b> of <b>2</b>", first_page)
        self.assertIn("Next", first_page)
        self.assertNotIn("Previous", first_page)
        self.assertIn("Check <b>2</b> of <b>2</b>", second_page)
        self.assertIn("Previous", second_page)
        self.assertNotIn("Next", second_page)
        # Accept the first one: the page moves on to the next waiting check.
        res = owner.post("/id-checks/" + first_key, data={"decision": "verified", "next": "1"})
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], "/id-checks/" + second_key)
        # Revoke the second one: no check waits, so back to the list.
        res = owner.post("/id-checks/" + second_key, data={"decision": "rejected", "next": "1"})
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], "/id-checks")

    def _check_item(self, html, step):
        return html.split('data-step="%s"' % step, 1)[1].split("</li>", 1)[0]

    def test_dashboard_checklist_one_green_check_for_each_done_step(self):
        from grader import passkeys
        alice = self.client_for(self.alice)
        dash = alice.get("/dashboard").get_data(as_text=True)
        self.assertIn('id="checklist"', dash)
        self.assertIn("1 of 3 done", dash)
        # A Google account: Google sign-in is done, the others are not yet.
        self.assertIn("✅", self._check_item(dash, "google"))
        self.assertNotIn("✅", self._check_item(dash, "passkey"))
        self.assertNotIn("✅", self._check_item(dash, "license"))
        self.assertIn("Verify your ID", self._check_item(dash, "license"))
        self.assertIn("Add a passkey", self._check_item(dash, "passkey"))
        self.assertIn("Verify ID", dash)

        # Take the license photos and send: the license text was taken, so the
        # license line is done and the dashboard does not ask to verify again.
        front = small_png()
        self.scan_front(alice, front)
        res = alice.post("/verify", data=self.license_form(
            license_front=(io.BytesIO(front), "front.png"),
            license_back=(io.BytesIO(small_png((40, 80, 180))), "back.png")),
            content_type="multipart/form-data")
        self.assertEqual(res.status_code, 302)
        dash = alice.get("/dashboard").get_data(as_text=True)
        self.assertIn("2 of 3 done", dash)
        lic = self._check_item(dash, "license")
        self.assertIn("✅", lic)
        self.assertIn("waiting for owner review", lic)
        self.assertNotIn("Verify your ID", lic)
        self.assertNotIn("Verify your ID", dash)
        # The owner verifies: the line stays done and shows Verified.
        owner = self.client_for(self.owner)
        owner.post("/id-checks/%s" % profiles.key(self.alice["id"]),
                   data={"decision": "verified", "note": "Looks right"})
        dash = alice.get("/dashboard").get_data(as_text=True)
        lic = self._check_item(dash, "license")
        self.assertIn("✅", lic)
        self.assertIn("Verified", lic)
        self.assertNotIn("Verify your ID", dash)

        # Add a passkey to the Google account: two checks on one line each.
        profiles.save_profile(dict(self.alice, passkey=True))
        passkeys.add(self.alice["id"], "cred-alice-1", "public-key-alice-1")
        dash = alice.get("/dashboard").get_data(as_text=True)
        self.assertIn("All done", dash)
        self.assertIn("✅", self._check_item(dash, "google"))
        self.assertIn("✅", self._check_item(dash, "passkey"))

        # A passkey account: the passkey line is done, Google is not.
        pat = {"id": passkeys.new_user_id(), "email": "pat@example.com",
               "name": "Pat Passkey", "passkey": True}
        profiles.save_profile(pat)
        agreements.record(pat)
        passkeys.add(pat["id"], "cred-pat-1", "public-key-pat-1")
        pat_dash = self.client_for(pat).get("/dashboard").get_data(as_text=True)
        self.assertIn("✅", self._check_item(pat_dash, "passkey"))
        google_item = self._check_item(pat_dash, "google")
        self.assertNotIn("✅", google_item)
        self.assertIn("Sign in with Google", google_item)
        self.assertNotIn("✅", self._check_item(pat_dash, "license"))
        self.assertIn("1 of 3 done", pat_dash)

        # A refused license is not done: the verify link comes back.
        alice2 = self.client_for(self.bob)
        front = small_png()
        self.scan_front(alice2, front)
        res = alice2.post("/verify", data=self.license_form(
            license_front=(io.BytesIO(front), "front.png"),
            license_back=(io.BytesIO(small_png((40, 80, 180))), "back.png")),
            content_type="multipart/form-data")
        self.assertEqual(res.status_code, 302)
        owner.post("/id-checks/%s" % profiles.key(self.bob["id"]),
                   data={"decision": "rejected", "note": "Picture is blurry"})
        dash = alice2.get("/dashboard").get_data(as_text=True)
        lic = self._check_item(dash, "license")
        self.assertNotIn("✅", lic)
        self.assertIn("Verify your ID again", lic)

    def test_bad_license_data_is_refused(self):
        alice = self.client_for(self.alice)
        # Missing back picture.
        res = alice.post("/verify", data=self.license_form(license_back=(io.BytesIO(b""), "")),
                         content_type="multipart/form-data")
        self.assertEqual(res.status_code, 400)
        self.assertIn("front and the back", res.get_data(as_text=True))
        # Not an image.
        res = alice.post("/verify", data=self.license_form(license_front=(io.BytesIO(b"hello"), "x.txt")),
                         content_type="multipart/form-data")
        self.assertEqual(res.status_code, 400)
        # Bad ZIP and state.
        res = alice.post("/verify", data=self.license_form(zip="abc", state="ZZ"),
                         content_type="multipart/form-data")
        self.assertEqual(res.status_code, 400)
        self.assertIn("ZIP code", res.get_data(as_text=True))
        self.assertEqual(idcheck.get(self.alice["id"])["status"], "")

    def test_parse_license_text_reads_name_and_address(self):
        fields = idcheck.parse_license_text(SAMPLE_LICENSE)
        self.assertEqual(fields.get("first_name"), "ALICE")
        self.assertEqual(fields.get("last_name"), "SMITH")
        self.assertEqual(fields.get("address"), "12 MAIN ST")
        self.assertEqual(fields.get("city"), "LOS ANGELES")
        self.assertEqual(fields.get("state"), "CA")
        self.assertEqual(fields.get("zip"), "90001")
        self.assertEqual(fields.get("license_state"), "CA")

        comma = idcheck.parse_license_text(SAMPLE_COMMA)
        self.assertEqual(comma.get("last_name"), "SMITH")
        self.assertEqual(comma.get("first_name"), "ALICE")
        self.assertEqual(comma.get("address"), "12 MAIN ST")
        self.assertEqual(comma.get("city"), "AUSTIN")
        self.assertEqual(comma.get("state"), "TX")
        self.assertEqual(comma.get("zip"), "78701")
        self.assertEqual(comma.get("license_state"), "TX")

        self.assertEqual(idcheck.parse_license_text(""), {})
        self.assertEqual(idcheck.parse_license_text("hello world"), {})

    def test_parse_license_text_cleans_ocr_noise(self):
        fields = idcheck.parse_license_text(
            "8 123 NORTH STREET\nA CE SACRAMENTO, CA 00000-1234")
        self.assertEqual(fields.get("address"), "123 NORTH STREET")
        self.assertEqual(fields.get("city"), "SACRAMENTO")
        self.assertEqual(fields.get("state"), "CA")
        self.assertEqual(fields.get("zip"), "00000")
        fields = idcheck.parse_license_text("E- Y TALLAHASSEE, FL. 32317\n921 GETAWAY LANE")
        self.assertEqual(fields.get("city"), "TALLAHASSEE")
        self.assertEqual(fields.get("state"), "FL")
        self.assertEqual(fields.get("address"), "921 GETAWAY LANE")
        # A document number line is not a street address.
        fields = idcheck.parse_license_text("5 DD 20160210993DT0328\nSPRINGFIELD, IL 62723")
        self.assertNotIn("address", fields)
        self.assertEqual(fields.get("city"), "SPRINGFIELD")

    def test_parse_license_text_reads_michigan_id(self):
        # Real OCR text of a Michigan identification card: first name (and
        # middle) with a comma and suffix, last name on the next line, and
        # the state code read as Ml (M + l).
        full = """ichi IDENTIFICATION

Michigan... nee
1+ P 420 067 135 475 iss 04/22/2024

vos 06/21/1981 em 06/21/2028
H F9 ANTHONY DAVID, JR
» PULSE
1 3017 FENTON RD
‘ : FLINT, Ml 48507-1574
| sox M 4006-03" eyes HAZ
| bag 4 wat 215 Ib DONOR #
| bly G~ Sat
| te 06/21/81
"""
        crop = """H H IDENTIFICATION

Michigan... Fee

a iis ge i# P 420 067 135 475 is 04/22/2024
i 4 vos 06/21/1981 exp 06/21/2028
= é ms THe DAVID, JR . |
BD sorrrentonrn

| th FLINT, Ml 48507-1574

se M gt 6-03" ees HAZ

| bia = Wet 215 Ib DONOR
1 i ' “ic a a
| thy b~ 06/21/81
"""
        merged = idcheck._merge_fields(
            idcheck.parse_license_text(crop), idcheck.parse_license_text(full))
        self.assertEqual(merged.get("first_name"), "ANTHONY")
        self.assertEqual(merged.get("last_name"), "PULSE")
        self.assertEqual(merged.get("address"), "3017 FENTON RD")
        self.assertEqual(merged.get("city"), "FLINT")
        self.assertEqual(merged.get("state"), "MI")
        self.assertEqual(merged.get("zip"), "48507")
        self.assertEqual(merged.get("license_state"), "MI")
        # Without the suffix comma: two names on the first line, one below.
        plain = idcheck.parse_license_text("ANTHONY DAVID\nPULSE\n12 MAIN ST\nFLINT, MI 48507")
        self.assertEqual(plain.get("first_name"), "ANTHONY")
        self.assertEqual(plain.get("last_name"), "PULSE")
        # The word CARD from IDENTIFICATION CARD is not a last name.
        card = idcheck.parse_license_text("MICHIGAN\nIDENTIFICATION\nCARD\nPULSE")
        self.assertNotEqual(card.get("last_name"), "CARD")

    def test_merge_fields_joins_two_ocr_passes(self):
        crop = idcheck.parse_license_text(
            "SACRAMENTO, CA 95818\n123 NORTH STREET\nFRANYTOWN, CA 95818")
        full = idcheck.parse_license_text(
            "CALIFORNIA DRIVER LICENSE\nLN SMITH\nFN ALICE\n2570 24TH STREET\nANYTOWN, CA 95818")
        merged = idcheck._merge_fields(crop, full)
        self.assertEqual(merged.get("first_name"), "ALICE")
        self.assertEqual(merged.get("last_name"), "SMITH")
        self.assertEqual(merged.get("address"), "123 NORTH STREET")
        self.assertEqual(merged.get("city"), "SACRAMENTO")
        self.assertEqual(merged.get("zip"), "95818")
        self.assertEqual(merged.get("license_state"), "CA")
        # The shorter city wins when one city carries noise in front.
        noisy = idcheck.parse_license_text("ANYTOWN, CA 95818")
        wrong = {"city": "FRANYTOWN", "state": "CA", "zip": "95818"}
        self.assertEqual(idcheck._merge_fields(wrong, noisy).get("city"), "ANYTOWN")

    def test_text_reader_is_found_when_the_service_path_is_bare(self):
        real_isfile = os.path.isfile
        with unittest.mock.patch.dict(os.environ, {"PATH": "/var/www/thecg.net/.venv/bin"}, clear=False):
            os.environ.pop("CARDER_TESSERACT", None)
            with unittest.mock.patch.object(idcheck.shutil, "which", return_value=None):
                with unittest.mock.patch.object(
                        idcheck.os.path, "isfile", side_effect=lambda p: p == "/usr/bin/tesseract" or real_isfile(p)):
                    with unittest.mock.patch.object(idcheck.os, "access", return_value=True):
                        self.assertEqual(idcheck._tesseract_binary(), "/usr/bin/tesseract")
            # A missing tesseract everywhere still gives "", not a crash.
            with unittest.mock.patch.object(idcheck.shutil, "which", return_value=None):
                with unittest.mock.patch.object(idcheck.os.path, "isfile", return_value=False):
                    self.assertEqual(idcheck._tesseract_binary(), "")

    def test_scan_route_reads_front_and_keeps_no_picture(self):
        anon = self.client_for()
        res = anon.post("/verify/scan", data={"license_front": (io.BytesIO(small_png()), "front.png")},
                        content_type="multipart/form-data")
        self.assertEqual(res.status_code, 401)

        alice = self.client_for(self.alice)
        with unittest.mock.patch.object(idcheck, "_ocr_text", return_value=SAMPLE_LICENSE):
            res = alice.post("/verify/scan", data={"license_front": (io.BytesIO(small_png()), "front.png")},
                             content_type="multipart/form-data")
        self.assertEqual(res.status_code, 200)
        payload = res.get_json()
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["fields"]["first_name"], "ALICE")
        self.assertEqual(payload["fields"]["last_name"], "SMITH")
        self.assertEqual(payload["fields"]["address"], "12 MAIN ST")
        self.assertEqual(payload["fields"]["zip"], "90001")
        self.assertNotIn("12 Main St", json.dumps(payload))
        self.assertFalse(idcheck.get(self.alice["id"])["has_front"])

        with unittest.mock.patch.object(idcheck, "_tesseract_binary", return_value=""):
            res = alice.post("/verify/scan", data={"license_front": (io.BytesIO(small_png()), "front.png")},
                             content_type="multipart/form-data")
        self.assertEqual(res.status_code, 503)
        self.assertFalse(res.get_json()["ok"])

        res = alice.post("/verify/scan", data={"license_front": (io.BytesIO(b"hello"), "x.txt")},
                         content_type="multipart/form-data")
        self.assertEqual(res.status_code, 400)

        # Without a text reader the verify page still works by hand.
        self.assertTrue(alice.get("/verify").status_code == 200)

    def test_edit_needs_a_new_camera_check(self):
        alice = self.client_for(self.alice)
        first = small_png()
        self.scan_front(alice, first)
        res = alice.post("/verify", data=self.license_form(license_front=(io.BytesIO(first), "front.png")),
                         content_type="multipart/form-data")
        self.assertEqual(res.status_code, 302)
        key = profiles.key(self.alice["id"])
        record_path = accounts.root() / "id_checks" / (key + ".json")
        saved = json.loads(record_path.read_text(encoding="utf-8"))
        self.assertEqual(saved["address"], "12 Main St")

        # The old scan is used up, so a changed address without a new scan is refused.
        res = alice.post("/verify", data=self.license_form(
            address="99 Oak Ave", zip="75201",
            license_front=(io.BytesIO(first), "front.png")),
            content_type="multipart/form-data")
        self.assertEqual(res.status_code, 400)
        self.assertIn("Take the license photos with the camera", res.get_data(as_text=True))
        unchanged = json.loads(record_path.read_text(encoding="utf-8"))
        self.assertEqual(unchanged["address"], "12 Main St")
        self.assertEqual(unchanged["status"], "pending")

        # A new camera scan of the new license photo allows the new information.
        second = small_png((20, 90, 60))
        with unittest.mock.patch.object(idcheck, "_ocr_text", return_value=SAMPLE_COMMA):
            res = alice.post("/verify/scan",
                             data={"license_front": (io.BytesIO(second), "front.jpeg")},
                             content_type="multipart/form-data")
        self.assertEqual(res.status_code, 200)
        fields = res.get_json()["fields"]
        res = alice.post("/verify", data=self.license_form(
            first_name=fields["first_name"], last_name=fields["last_name"],
            address="99 OAK AVE", city="DALLAS", state=fields["state"],
            zip="75201", license_state=fields["license_state"],
            license_front=(io.BytesIO(second), "front.jpeg")),
            content_type="multipart/form-data")
        self.assertEqual(res.status_code, 302)
        updated = json.loads(record_path.read_text(encoding="utf-8"))
        self.assertEqual(updated["address"], "99 OAK AVE")
        self.assertEqual(updated["city"], "DALLAS")
        self.assertEqual(updated["status"], "pending")

        # The saved check is read-only, the camera is on the same page again,
        # and the used scan cannot be sent twice.
        html = alice.get("/verify").get_data(as_text=True)
        self.assertIn("Take picture of front", html)
        self.assertNotIn("Verify again with my ID", html)
        res = alice.post("/verify", data=self.license_form(
            license_front=(io.BytesIO(second), "front.jpeg")),
            content_type="multipart/form-data")
        self.assertEqual(res.status_code, 400)

    def test_verified_check_is_locked_and_owner_reviews_each_change(self):
        alice = self.client_for(self.alice)
        owner = self.client_for(self.owner)
        key = profiles.key(self.alice["id"])
        front = small_png()
        self.scan_front(alice, front)
        res = alice.post("/verify", data=self.license_form(license_front=(io.BytesIO(front), "front.png")),
                         content_type="multipart/form-data")
        self.assertEqual(res.status_code, 302)
        # No error yet? A pending check may still be replaced without a request,
        # right on the verify page.
        self.assertIn("Take picture of front", alice.get("/verify").get_data(as_text=True))
        res = owner.post("/id-checks/%s" % key, data={"decision": "verified", "note": "Looks right"})
        self.assertEqual(res.status_code, 302)
        self.assertEqual(idcheck.get(self.alice["id"])["status"], "verified")

        # Verified (no error) is locked: no new ID check, no camera, no change form yet.
        page = alice.get("/verify").get_data(as_text=True)
        self.assertIn("verified and has no error", page)
        self.assertIn("Ask the owner for a change", page)
        self.assertNotIn("Verify again with my ID", page)
        self.assertNotIn("Take picture of front", page)
        again = alice.get("/verify?again=1").get_data(as_text=True)
        self.assertNotIn("Take picture of front", again)
        self.assertNotIn('id="id-cam"', again)

        # A posted camera check is refused and the saved record does not change.
        second = small_png((20, 90, 60))
        self.scan_front(alice, second)
        res = alice.post("/verify", data=self.license_form(
            address="99 Oak Ave", city="Dallas", state="tx", zip="75201",
            license_front=(io.BytesIO(second), "front.png")), content_type="multipart/form-data")
        self.assertEqual(res.status_code, 403)
        self.assertIn("Ask the owner for a change first", res.get_data(as_text=True))
        saved = idcheck.get(self.alice["id"])
        self.assertEqual(saved["status"], "verified")
        self.assertEqual(saved["address"], "12 Main St")

        # The member asks for a change; a note is needed.
        res = alice.post("/verify/change-request", data={"note": ""})
        self.assertEqual(res.status_code, 400)
        self.assertIn("say what should change", res.get_data(as_text=True))
        res = alice.post("/verify/change-request", data={"note": "My last name changed"})
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], "/dashboard?verify=change")
        dash = alice.get("/dashboard?verify=change").get_data(as_text=True)
        self.assertIn("Your change request was sent to the owner.", dash)
        check = idcheck.get(self.alice["id"])
        self.assertEqual(check["status"], "verified")
        self.assertEqual(check["change_request"]["state"], "pending")
        self.assertEqual(check["change_request"]["note"], "My last name changed")
        self.assertFalse(idcheck.can_change(check))
        page = alice.get("/verify?change=1").get_data(as_text=True)
        self.assertIn("Your change request was sent to the owner", page)
        self.assertIn("Change request waiting", page)
        self.assertIn("My last name changed", page)
        self.assertNotIn("Take picture of front", page)
        # A second ask while one waits is refused.
        res = alice.post("/verify/change-request", data={"note": "Another change"})
        self.assertEqual(res.status_code, 400)
        self.assertIn("already asked for a change", res.get_data(as_text=True))

        # The owner sees the request, and only the owner can decide it.
        listing = owner.get("/id-checks").get_data(as_text=True)
        self.assertIn("Change request", listing)
        self.assertIn("My last name changed", listing)
        self.assertIn("/id-checks/%s/change" % key, listing)
        self.assertIn("Allow a change", listing)
        self.assertIn("Deny the change", listing)
        bob = self.client_for(self.bob)
        self.assertEqual(bob.post("/id-checks/%s/change" % key, data={"decision": "allow"}).status_code, 404)

        # Owner denies: the check stays locked, and the member can ask again.
        res = owner.post("/id-checks/%s/change" % key,
                         data={"decision": "deny", "note": "The pictures do not match"})
        self.assertEqual(res.status_code, 302)
        check = idcheck.get(self.alice["id"])
        self.assertEqual(check["change_request"]["state"], "denied")
        self.assertFalse(idcheck.can_change(check))
        page = alice.get("/verify").get_data(as_text=True)
        self.assertIn("Change not allowed", page)
        self.assertIn("The pictures do not match", page)
        self.assertNotIn("Take picture of front", page)
        self.assertIn("Change denied", owner.get("/id-checks").get_data(as_text=True))
        res = owner.post("/id-checks/%s/change" % key, data={"decision": "allow"})
        self.assertEqual(res.status_code, 404)

        res = alice.post("/verify/change-request", data={"note": "New address on my license"})
        self.assertEqual(res.status_code, 302)
        res = owner.post("/id-checks/%s/change" % key,
                         data={"decision": "allow", "note": "Send the new license"})
        self.assertEqual(res.status_code, 302)
        check = idcheck.get(self.alice["id"])
        self.assertEqual(check["change_request"]["state"], "allowed")
        self.assertTrue(idcheck.can_change(check))
        self.assertEqual(check["status"], "verified")
        page = alice.get("/verify").get_data(as_text=True)
        self.assertIn("Change allowed", page)
        self.assertIn("Send the new license", page)
        self.assertIn("Take picture of front", page)
        self.assertNotIn("Verify again with my ID", page)
        self.assertIn("Take picture of front", alice.get("/verify?again=1").get_data(as_text=True))

        # After the allowed change, a new camera check replaces the record and waits for review.
        self.scan_front(alice, second)
        res = alice.post("/verify", data=self.license_form(
            address="99 Oak Ave", city="Dallas", state="tx", zip="75201",
            license_front=(io.BytesIO(second), "front.png")), content_type="multipart/form-data")
        self.assertEqual(res.status_code, 302)
        new = idcheck.get(self.alice["id"])
        self.assertEqual(new["status"], "pending")
        self.assertEqual(new["address"], "99 Oak Ave")
        self.assertEqual(new["change_request"]["state"], "")
        # It is pending again, so no owner review is needed for the next change.
        self.assertTrue(idcheck.can_change(new))

    def test_change_request_emails_the_owner_and_keeps_owner_out_of_records(self):
        alice = self.client_for(self.alice)
        owner = self.client_for(self.owner)
        key = profiles.key(self.alice["id"])
        front = small_png()
        self.scan_front(alice, front)
        res = alice.post("/verify", data=self.license_form(license_front=(io.BytesIO(front), "front.png")),
                         content_type="multipart/form-data")
        self.assertEqual(res.status_code, 302)
        owner.post("/id-checks/%s" % key, data={"decision": "verified", "note": "ok"})

        # The owner gets one mail with the member name and note.
        with unittest.mock.patch.object(web.notify, "send_change_request", return_value=True) as mail:
            res = alice.post("/verify/change-request", data={"note": "My last name changed"})
        self.assertEqual(res.status_code, 302)
        mail.assert_called_once()
        self.assertEqual(mail.call_args[0][0], "Alice")
        self.assertEqual(mail.call_args[0][1], "My last name changed")
        check = idcheck.get(self.alice["id"])
        self.assertTrue(check["change_request"]["emailed"])
        listing_sent = owner.get("/id-checks").get_data(as_text=True)
        self.assertIn("Email sent to baboonxiv@gmail.com and inland14@live.com", listing_sent)

        # A mail failure keeps the request but marks the mail as not sent.
        owner.post("/id-checks/%s/change" % key, data={"decision": "deny"})
        with unittest.mock.patch.object(web.notify, "send_change_request", return_value=False):
            res = alice.post("/verify/change-request", data={"note": "New address"})
        self.assertEqual(res.status_code, 302)
        check = idcheck.get(self.alice["id"])
        self.assertEqual(check["change_request"]["state"], "pending")
        self.assertFalse(check["change_request"]["emailed"])
        listing = owner.get("/id-checks").get_data(as_text=True)
        self.assertIn("Email not sent", listing)
        owner.post("/id-checks/%s/change" % key, data={"decision": "deny"})

        # The owner address stays out of visit and action records.
        folder = accounts.root() / "analytics"
        text = "".join(path.read_text(encoding="utf-8")
                       for path in folder.glob("*.json")) if folder.is_dir() else ""
        self.assertNotIn("baboonxiv", text.lower())
        self.assertNotIn("id-checks", text)
        # But the member's own action is still counted.
        self.assertIn("id_change_request", text)

    def test_address_record_check_is_saved_and_owner_can_recheck(self):
        alice = self.client_for(self.alice)
        front = small_png()
        self.scan_front(alice, front)
        res = alice.post("/verify", data=self.license_form(license_front=(io.BytesIO(front), "front.png")),
                         content_type="multipart/form-data")
        self.assertEqual(res.status_code, 302)
        check = idcheck.get(self.alice["id"])
        self.assertTrue(check["postal"]["checked"])
        self.assertTrue(check["postal"]["matched"])
        self.assertEqual(check["postal"]["source"], "USPS")
        self.assertEqual(check["postal"]["standardized"], "12 MAIN ST, AUSTIN, TX 78701-1234")

        page = alice.get("/verify").get_data(as_text=True)
        self.assertIn("Address record", page)
        self.assertIn("Matched", page)
        self.assertIn("12 MAIN ST, AUSTIN, TX 78701-1234", page)
        self.assertIn("USPS address records", page)
        self.assertIn("Address matched", alice.get("/dashboard").get_data(as_text=True))

        key = profiles.key(self.alice["id"])
        owner = self.client_for(self.owner)
        listing = owner.get("/id-checks").get_data(as_text=True)
        self.assertIn("Address record", listing)
        self.assertIn("12 MAIN ST, AUSTIN, TX 78701-1234", listing)
        self.assertIn("/id-checks/%s/postal" % key, listing)

        # A member who is not the owner cannot run the check.
        bob = self.client_for(self.bob)
        self.assertEqual(bob.post("/id-checks/%s/postal" % key).status_code, 404)

        # The owner checks again; the new result is saved and shown.
        self.postal_result = {
            "checked": True, "matched": False, "source": "USPS", "standardized": "",
            "note": "USPS does not deliver to this exact address (DPV N).",
            "at": "2026-12-23T01:00:00Z",
        }
        res = owner.post("/id-checks/%s/postal" % key)
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], "/id-checks")
        check = idcheck.get(self.alice["id"])
        self.assertFalse(check["postal"]["matched"])
        self.assertIn("DPV N", check["postal"]["note"])
        listing = owner.get("/id-checks").get_data(as_text=True)
        self.assertIn("No match", listing)
        self.assertIn("DPV N", listing)
        self.assertEqual(owner.post("/id-checks/%s/postal" % ("0" * 32)).status_code, 404)

    def test_name_at_address_and_good_standing(self):
        alice = self.client_for(self.alice)
        front = small_png()
        self.scan_front(alice, front)
        res = alice.post("/verify", data=self.license_form(license_front=(io.BytesIO(front), "front.png")),
                         content_type="multipart/form-data")
        self.assertEqual(res.status_code, 302)
        check = idcheck.get(self.alice["id"])
        self.assertTrue(check["name_check"]["checked"])
        self.assertTrue(check["name_check"]["matched"])
        self.assertEqual(check["name_check"]["kind"], "resident")
        self.assertEqual(check["name_check"]["owner"], "SMITH JOHN")
        page = alice.get("/verify").get_data(as_text=True)
        self.assertIn("Name at address", page)
        self.assertIn("SMITH JOHN", page)
        self.assertIn("last name at the address", page)
        self.assertFalse(idcheck.good_standing(check))
        self.assertNotIn("Good standing", page)

        key = profiles.key(self.alice["id"])
        owner = self.client_for(self.owner)
        listing = owner.get("/id-checks").get_data(as_text=True)
        self.assertIn("Name at address", listing)
        self.assertIn("SMITH JOHN", listing)
        self.assertIn("Check address and name again", listing)

        # Good standing starts only after the owner verifies the license check.
        self.add_card_for_sale(self.alice)
        res = owner.post("/id-checks/%s" % key, data={"decision": "verified", "note": "ok"})
        self.assertEqual(res.status_code, 302)
        self.assertTrue(idcheck.good_standing(idcheck.get(self.alice["id"])))
        self.assertIn("Good standing", alice.get("/verify").get_data(as_text=True))
        self.assertIn("Good standing", alice.get("/dashboard").get_data(as_text=True))
        self.assertIn("Good standing", owner.get("/id-checks").get_data(as_text=True))
        trade_html = self.client_for().get("/trade").get_data(as_text=True)
        self.assertIn("Good standing", trade_html)
        bob = self.client_for(self.bob)
        cards = [row for row in accounts.read(self.alice["id"]) if row.get("for_sale")]
        card_page = bob.get("/trade/card/%s/%s" % (key, cards[0]["id"]))
        self.assertEqual(card_page.status_code, 200)
        self.assertIn("Good standing", card_page.get_data(as_text=True))

        # The owner checks again: a different owner name removes the match and the mark.
        self.name_result = {
            "checked": True, "matched": False, "kind": "", "owner": "JONES CARL",
            "note": "Owner of record at the address: JONES CARL",
            "at": "2026-12-23T02:00:00Z",
        }
        res = owner.post("/id-checks/%s/postal" % key)
        self.assertEqual(res.status_code, 302)
        check = idcheck.get(self.alice["id"])
        self.assertFalse(check["name_check"]["matched"])
        self.assertEqual(check["name_check"]["owner"], "JONES CARL")
        self.assertFalse(idcheck.good_standing(check))
        self.assertIn("No match", owner.get("/id-checks").get_data(as_text=True))
        self.assertNotIn("Good standing", alice.get("/dashboard").get_data(as_text=True))
        self.assertNotIn("Good standing", self.client_for().get("/trade").get_data(as_text=True))

        # A business name at the address also counts.
        self.name_result = {
            "checked": True, "matched": True, "kind": "business",
            "owner": "ACME HOLDINGS LLC", "note": "", "at": "2026-12-23T03:00:00Z",
        }
        owner.post("/id-checks/%s/postal" % key)
        check = idcheck.get(self.alice["id"])
        self.assertEqual(check["name_check"]["kind"], "business")
        self.assertTrue(idcheck.good_standing(check))

    def test_search_and_card_page_show_seller_verification_spectrum(self):
        alice = self.client_for(self.alice)
        anon = self.client_for()
        card = self.add_card_for_sale(self.alice)
        key = profiles.key(self.alice["id"])
        detail_url = "/trade/card/%s/%s" % (key, card["id"])

        # No license check: red end of the scale (0).
        search = anon.get("/search").get_data(as_text=True)
        self.assertIn("trust-meter", search)
        self.assertIn("trust-red", search)
        self.assertIn("Not verified", search)
        self.assertIn('style="left: 0%"', search)
        detail = anon.get(detail_url).get_data(as_text=True)
        self.assertIn('id="seller-trust"', detail)
        self.assertIn("trust-red", detail)
        self.assertIn("Not verified", detail)
        self.assertIn('style="left: 0%"', detail)

        # License sent, waiting for the owner: orange (33).
        front = small_png()
        self.scan_front(alice, front)
        res = alice.post("/verify", data=self.license_form(
            license_front=(io.BytesIO(front), "front.png"),
            license_back=(io.BytesIO(small_png((40, 80, 180))), "back.png")),
            content_type="multipart/form-data")
        self.assertEqual(res.status_code, 302)
        detail = anon.get(detail_url).get_data(as_text=True)
        self.assertIn("trust-orange", detail)
        self.assertIn("Check sent", detail)
        self.assertIn('style="left: 33%"', detail)
        self.assertIn("trust-orange", anon.get("/search").get_data(as_text=True))

        # The owner verifies the check and the name fits the address record:
        # green end, fully verified (100).
        owner = self.client_for(self.owner)
        owner.post("/id-checks/%s" % key, data={"decision": "verified", "note": "ok"})
        detail = anon.get(detail_url).get_data(as_text=True)
        self.assertIn("trust-green", detail)
        self.assertIn("Fully verified", detail)
        self.assertIn("Good standing", detail)
        self.assertIn('style="left: 100%"', detail)
        search = anon.get("/search").get_data(as_text=True)
        self.assertIn("trust-green", search)
        self.assertIn("Fully verified", search)
        self.assertIn('style="left: 100%"', search)

        # The name at the address no longer matches: amber (66), ID still verified.
        self.name_result = {"checked": True, "matched": False, "kind": "", "owner": "JONES CARL",
                            "note": "Owner of record at the address: JONES CARL",
                            "at": "2026-12-23T02:00:00Z"}
        owner.post("/id-checks/%s/postal" % key)
        detail = anon.get(detail_url).get_data(as_text=True)
        self.assertIn("trust-amber", detail)
        self.assertIn("ID verified", detail)
        self.assertIn('style="left: 66%"', detail)
        search = anon.get("/search").get_data(as_text=True)
        self.assertIn("trust-amber", search)
        self.assertIn("ID verified", search)

        # A refused check goes back to the red end.
        owner.post("/id-checks/%s" % key, data={"decision": "rejected", "note": "New pictures needed"})
        detail = anon.get(detail_url).get_data(as_text=True)
        self.assertIn("trust-red", detail)
        self.assertIn("Not verified", detail)
        self.assertIn('style="left: 0%"', detail)

    def test_owner_confirms_name_for_a_foster_care_home(self):
        # A person in a foster care home: the owner of record has another name.
        self.name_result = {
            "checked": True, "matched": False, "kind": "", "owner": "STATE FOSTER AGENCY",
            "note": "Owner of record at the address: STATE FOSTER AGENCY",
            "at": "2026-12-23T04:00:00Z",
        }
        alice = self.client_for(self.alice)
        front = small_png()
        self.scan_front(alice, front)
        res = alice.post("/verify", data=self.license_form(license_front=(io.BytesIO(front), "front.png")),
                         content_type="multipart/form-data")
        self.assertEqual(res.status_code, 302)
        key = profiles.key(self.alice["id"])
        check = idcheck.get(self.alice["id"])
        self.assertFalse(check["name_check"]["matched"])
        self.assertFalse(check["name_check"]["confirmed"])
        page = alice.get("/verify?sent=1").get_data(as_text=True)
        self.assertIn("No match", page)
        self.assertIn("foster care home can still be confirmed", page)
        self.assertNotIn("Good standing", page)

        owner = self.client_for(self.owner)
        listing = owner.get("/id-checks").get_data(as_text=True)
        self.assertIn("STATE FOSTER AGENCY", listing)
        self.assertIn("Confirm the name by review", listing)
        self.assertIn("foster home", listing)

        # Owner verifies the check and confirms the name by review.
        res = owner.post("/id-checks/%s" % key, data={
            "decision": "verified", "note": "License address matches",
            "name_confirmed": "1"})
        self.assertEqual(res.status_code, 302)
        check = idcheck.get(self.alice["id"])
        self.assertEqual(check["status"], "verified")
        self.assertTrue(check["name_check"]["confirmed"])
        self.assertTrue(idcheck.good_standing(check))
        page = alice.get("/verify").get_data(as_text=True)
        self.assertIn("Confirmed", page)
        self.assertIn("Good standing", page)
        self.assertIn("confirmed by the owner review", page)
        self.assertIn("Good standing", alice.get("/dashboard").get_data(as_text=True))
        self.assertIn("Good standing", owner.get("/id-checks").get_data(as_text=True))
        self.add_card_for_sale(self.alice)
        self.assertIn("Good standing", self.client_for().get("/trade").get_data(as_text=True))

        # Checking the address again keeps the owner's confirmation.
        res = owner.post("/id-checks/%s/postal" % key)
        self.assertEqual(res.status_code, 302)
        self.assertTrue(idcheck.good_standing(idcheck.get(self.alice["id"])))

        # A new review without the box removes the confirmation and the mark.
        res = owner.post("/id-checks/%s" % key, data={"decision": "verified", "note": "ok"})
        self.assertEqual(res.status_code, 302)
        check = idcheck.get(self.alice["id"])
        self.assertFalse(check["name_check"]["confirmed"])
        self.assertFalse(idcheck.good_standing(check))
        self.assertNotIn("Good standing", alice.get("/dashboard").get_data(as_text=True))
        self.assertNotIn("Good standing", self.client_for().get("/trade").get_data(as_text=True))

    def test_license_pictures_stay_until_owner_approves(self):
        alice = self.client_for(self.alice)
        front = small_png()
        self.scan_front(alice, front)
        res = alice.post("/verify", data=self.license_form(license_front=(io.BytesIO(front), "front.png")),
                         content_type="multipart/form-data")
        self.assertEqual(res.status_code, 302)
        key = profiles.key(self.alice["id"])
        folder = accounts.root() / "id_checks" / key
        self.assertTrue((folder / "front.webp").is_file() and (folder / "back.webp").is_file())
        # A rejection keeps both pictures so the owner can look again.
        self.assertIsNotNone(idcheck.review(key, "rejected", "Picture is blurry"))
        self.assertTrue((folder / "front.webp").is_file() and (folder / "back.webp").is_file())
        check = idcheck.get(self.alice["id"])
        self.assertTrue(check["has_front"])
        self.assertTrue(check["has_back"])
        # An approval deletes both pictures; only the record stays.
        self.assertIsNotNone(idcheck.review(key, "verified", "Address matches"))
        self.assertFalse((folder / "front.webp").exists())
        self.assertFalse((folder / "back.webp").exists())
        check = idcheck.get(self.alice["id"])
        self.assertEqual(check["status"], "verified")
        self.assertFalse(check["has_front"])
        self.assertFalse(check["has_back"])
        self.assertEqual(alice.get("/id-check/%s/front" % key).status_code, 404)
        self.assertEqual(alice.get("/id-check/%s/back" % key).status_code, 404)

    def test_list_records_and_review_errors(self):
        alice = self.client_for(self.alice)
        front = small_png()
        self.scan_front(alice, front)
        res = alice.post("/verify", data=self.license_form(license_front=(io.BytesIO(front), "front.png")),
                         content_type="multipart/form-data")
        self.assertEqual(res.status_code, 302)
        rows = idcheck.list_records()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["email"], "alice@example.com")
        self.assertTrue(rows[0]["front_url"].startswith("/id-check/"))
        self.assertTrue(rows[0]["back_url"].startswith("/id-check/"))
        key = rows[0]["key"]
        with self.assertRaises(ValueError):
            idcheck.review(key, "maybe")
        self.assertIsNone(idcheck.review("0" * 32, "verified"))


if __name__ == "__main__":
    unittest.main()
