"""Tests for the $2 submission worksheet: page, sample, PayPal, PDF and print view."""

import os
import re
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as web  # noqa: E402
from grader import accounts, agreements, formpdf, forms as grading_forms, profiles, sellers  # noqa: E402

CAPTURED = {"status": "COMPLETED", "purchase_units": [{"payments": {"captures": [{
    "id": "CAPFORM1", "status": "COMPLETED"}]}}]}


class FormsTest(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self._patch = unittest.mock.patch.dict(os.environ, {"CARDER_DATA": self._temp.name})
        self._patch.start()
        self.addCleanup(self._patch.stop)
        self.alice = {"id": "alice-id", "email": "alice@example.com", "name": "Alice",
                      "picture": "https://example.com/a.png"}
        self.bob = {"id": "bob-id", "email": "bob@example.com", "name": "Bob",
                    "picture": "https://example.com/b.png"}
        profiles.save_profile(self.alice)
        profiles.save_profile(self.bob)
        agreements.record(self.alice)
        agreements.record(self.bob)
        self.alice_key = profiles.key(self.alice["id"])

    def client_for(self, user=None):
        client = web.app.test_client()
        if user:
            with client.session_transaction() as sess:
                sess["user"] = user
                sess["agreed"] = agreements.JOIN_VERSION
        return client

    def base_form(self, **over):
        data = {
            "grader": "PSA",
            "name": "Alice", "email": "alice@example.com", "phone": "555-0100",
            "account": "", "address": "1 Main St", "city": "Springfield",
            "state": "IL", "zip": "62701", "country": "United States",
            "service": "Regular", "grading_type": "Grading",
            "return_shipping": "Standard Domestic",
            "year": ["1999"], "set_name": ["Base Set"], "number": ["4"],
            "player": ["Charizard"], "qty": ["1"], "min_grade": [""],
            "value": ["150.00"],
        }
        data.update(over)
        return data

    def clean_values(self, **over):
        values = {
            "grader": "PSA", "service": "Value", "grading_type": "Grading",
            "return_shipping": "PSA return shipping",
            "contact": {"name": "Alice", "email": "alice@example.com", "phone": "555-0100",
                        "account": "", "address": "1 Main St", "city": "Springfield",
                        "state": "IL", "zip": "62701", "country": "United States"},
            "cards": [{"year": "1999", "set_name": "Base Set", "number": "4",
                       "player": "Charizard", "qty": "1", "min_grade": "", "value": "150.00"}],
        }
        values.update(over)
        return values

    def make_paid_record(self, **over):
        submission, errors = grading_forms.validate(self.clean_values(**over))
        self.assertEqual(errors, [])
        record = grading_forms.create(self.alice_key, submission)
        grading_forms.mark_paid(record["token"], "ORDERMANUAL1", "CAPMANUAL1")
        return grading_forms.read(record["token"])

    def test_forms_page_signed_out_and_signed_in(self):
        anon = self.client_for()
        res = anon.get("/forms")
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)
        for text in ("$2", "We make your PSA or BGS submission worksheet for $2",
                     "Sign in to start", "Sign in and make a worksheet",
                     "/login?next=/forms", "PayPal handles the payment",
                     "site-footer", "/forms", "Worksheet, not the official form",
                     "BGS accepts only its own official submission form. PSA card submissions are made online.",
                     "/forms/sample.pdf?grader=PSA", "/forms/sample.pdf?grader=BGS",
                     "PSA sample PDF", "BGS sample PDF",
                     "https://www.psacard.com/submissions",
                     "https://www.beckett.com/grading/submit"):
            self.assertIn(text, html)
        self.assertNotIn('id="grading-form"', html)
        self.assertEqual(web._login_next("/forms"), "/forms")

        alice = self.client_for(self.alice)
        res = alice.get("/forms")
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)
        for text in ('id="grading-form"', 'action="/forms"', 'name="grader"',
                     'value="PSA"', 'value="BGS"', 'name="service"', "Value", "Regular",
                     "Super Express", "Priority", "Add another card",
                     "Pay $2.00 and make my worksheet PDF", 'value="Alice"',
                     'value="alice@example.com"', "forms.js", "forms.css",
                     "not an official PSA or BGS form", "site-footer",
                     "Worksheet, not the official form",
                     "This is a worksheet, not the official form.",
                     'data-ff-progress="1"', 'data-ff-progress="5"',
                     "Review &amp; pay", 'data-ff-step="1"', 'data-ff-step="5"',
                     "data-ff-next", "data-ff-back", "Next: your details",
                     "Next: service", "Next: cards", "Next: review",
                     'id="ff-review"', 'data-errors="0"'):
            self.assertIn(text, html)
        self.assertEqual(html.count('data-ff-step="'), 5)
        # The sample links and the worksheet notice show before payment, in the
        # notice box and again in the review step beside the Pay button.
        self.assertGreaterEqual(html.count("/forms/sample.pdf?grader=PSA"), 2)
        self.assertGreaterEqual(html.count("/forms/sample.pdf?grader=BGS"), 2)
        self.assertIn('href="/forms"', anon.get("/guide").get_data(as_text=True))

    def test_sample_pdf_before_payment_is_free_and_marked_sample(self):
        anon = self.client_for()
        for grader in ("PSA", "BGS"):
            res = anon.get("/forms/sample.pdf?grader=" + grader)
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.mimetype, "application/pdf")
            pdf = res.data
            self.assertTrue(pdf.startswith(b"%PDF-1.4"))
            self.assertIn(("%s SUBMISSION WORKSHEET" % grader).encode("ascii"), pdf)
            self.assertIn(b"SAMPLE", pdf)
            self.assertIn(b"Sample Collector", pdf)
            self.assertIn(b"sample@example.com", pdf)
            self.assertIn(b"BGS accepts only its official form", pdf)
            self.assertIn(b"PSA card submissions are made online", pdf)
            self.assertNotIn(b"alice@example.com", pdf)
            self.assertTrue(res.headers["Content-Disposition"].startswith("inline;"))
            self.assertIn("sample-%s-submission-worksheet.pdf" % grader.lower(),
                          res.headers["Content-Disposition"])
        html = anon.get("/forms").get_data(as_text=True)
        self.assertIn("/forms/sample.pdf?grader=PSA", html)
        self.assertIn("/forms/sample.pdf?grader=BGS", html)
        self.assertIn(b"PSA SUBMISSION WORKSHEET", anon.get("/forms/sample.pdf").data)
        self.assertEqual(anon.get("/forms/sample.pdf?grader=NOPE").status_code, 404)

    def test_payment_flow_makes_pdf_and_print_view(self):
        alice = self.client_for(self.alice)
        bob = self.client_for(self.bob)
        anon = self.client_for()
        with unittest.mock.patch.object(web.paypal, "configured", return_value=True), \
                unittest.mock.patch.object(
                    web.paypal, "create_order",
                    return_value={"id": "FORMORDER123",
                                  "approve_url": "https://paypal.test/form"}) as create:
            res = alice.post("/forms", data=self.base_form())
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], "https://paypal.test/form")
        args = create.call_args[0]
        self.assertEqual(args[0], "2.00")
        self.assertEqual(args[1], "PSA submission worksheet PDF")
        self.assertTrue(args[2].startswith("form-"))
        self.assertTrue(args[3].endswith("/paypal/return"))
        self.assertTrue(args[4].endswith("/paypal/cancel"))
        order = sellers.read_order("FORMORDER123")
        self.assertEqual(order["purpose"], "form_fill")
        self.assertEqual(order["amount"], "2.00")
        self.assertEqual(order["user_key"], self.alice_key)
        token = order["form_token"]
        record = grading_forms.read(token)
        self.assertFalse(record["paid"])
        self.assertEqual(record["cards"][0]["player"], "Charizard")
        self.assertEqual(record["service"], "Regular")
        self.assertEqual(record["grading_type"], "Grading")

        # Unpaid forms do not open, and the PDF is not for sale without payment.
        res = alice.get("/forms/" + token)
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], "/forms?pay=pending")
        self.assertEqual(alice.get("/forms/" + token + "/pdf").status_code, 404)
        self.assertEqual(alice.get("/forms/" + token + "/print").status_code, 404)

        # Another user cannot capture or open this order.
        with unittest.mock.patch.object(web.paypal, "capture_order") as capture:
            res = bob.get("/paypal/return?token=FORMORDER123")
        self.assertEqual(res.status_code, 302)
        self.assertIn("/forms?pay=error", res.headers["Location"])
        capture.assert_not_called()
        self.assertFalse(grading_forms.read(token)["paid"])

        # PayPal confirms the $2 capture; the form opens.
        with unittest.mock.patch.object(web.paypal, "capture_order",
                                        return_value=CAPTURED) as capture:
            res = alice.get("/paypal/return?token=FORMORDER123")
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], "/forms/%s?pay=success" % token)
        capture.assert_called_once_with("FORMORDER123")
        record = grading_forms.read(token)
        self.assertTrue(record["paid"])
        self.assertEqual(record["capture_id"], "CAPFORM1")
        self.assertIsNone(sellers.read_order("FORMORDER123"))

        res = alice.get("/forms/" + token + "?pay=success")
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)
        for text in ("Payment received", "Your PSA submission worksheet is ready",
                     "Download the worksheet PDF", "Print the worksheet",
                     "This is a worksheet, not the official form.",
                     "BGS accepts only its official form. PSA card submissions are made online.",
                     "/forms/%s/pdf" % token, "/forms/%s/print" % token,
                     "Charizard", "Base Set", "$150.00", "Paid $2.00", "site-footer"):
            self.assertIn(text, html)

        res = alice.get("/forms/" + token + "/pdf")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.mimetype, "application/pdf")
        pdf = res.data
        self.assertTrue(pdf.startswith(b"%PDF-1.4"))
        self.assertTrue(pdf.rstrip().endswith(b"%%EOF"))
        for text in (b"PSA SUBMISSION WORKSHEET", b"Charizard", b"Base Set", b"$150.00",
                     b"Prepared worksheet from thecg.net", b"not an official PSA or BGS form",
                     b"BGS accepts only its official form", b"PSA card submissions are made online"):
            self.assertIn(text, pdf)
        self.assertNotIn(b"SAMPLE", pdf)
        self.assertIn("attachment;", res.headers["Content-Disposition"])
        self.assertIn("PSA-submission-form-%s.pdf" % token[:8].upper(),
                      res.headers["Content-Disposition"])
        inline = alice.get("/forms/" + token + "/pdf?inline=1")
        self.assertTrue(inline.headers["Content-Disposition"].startswith("inline;"))

        res = alice.get("/forms/" + token + "/print")
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)
        for text in ("PSA SUBMISSION WORKSHEET", "Charizard", "window.print()",
                     "Print / Save as PDF", "Total declared value",
                     "not an official PSA or BGS form",
                     "BGS accepts only its official form. PSA card submissions are made online."):
            self.assertIn(text, html)

        # Other accounts and signed-out visitors cannot open the paid form.
        self.assertEqual(bob.get("/forms/" + token).status_code, 404)
        self.assertEqual(bob.get("/forms/" + token + "/pdf").status_code, 404)
        self.assertEqual(bob.get("/forms/" + token + "/print").status_code, 404)
        res = anon.get("/forms/" + token)
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], "/login?next=/forms")
        self.assertEqual(anon.get("/forms/" + token + "/pdf").status_code, 302)
        self.assertEqual(alice.get("/forms/" + "0" * 24 + "/pdf").status_code, 404)

        # The paid form is listed on the forms page and can be downloaded again.
        html = alice.get("/forms").get_data(as_text=True)
        self.assertIn("Your finished worksheets", html)
        self.assertIn("/forms/%s/pdf" % token, html)
        self.assertEqual(alice.get("/forms/" + token + "/pdf").status_code, 200)

    def test_bgs_form_validation_totals_and_pdf(self):
        alice = self.client_for(self.alice)
        # No card lines: refuse and keep the typed name.
        res = alice.post("/forms", data=self.base_form(
            year=[""], set_name=[""], number=[""], player=[""], qty=[""], value=[""]))
        self.assertEqual(res.status_code, 400)
        html = res.get_data(as_text=True)
        self.assertIn("Check these fields", html)
        self.assertIn("Add at least one card.", html)
        self.assertIn('value="Alice"', html)
        self.assertIn('data-errors="1"', html)
        self.assertIn("Pay $2.00 and make my worksheet PDF", html)
        # BGS needs a submission type and a return shipping method.
        res = alice.post("/forms", data=self.base_form(
            grader="BGS", service="Priority", grading_type="", return_shipping=""))
        self.assertEqual(res.status_code, 400)
        html = res.get_data(as_text=True)
        self.assertIn("Choose Grading or Authentic Only for BGS.", html)
        self.assertIn("Choose a BGS return shipping method.", html)
        # Bad email, bad value and a service level from the other grader.
        res = alice.post("/forms", data=self.base_form(email="bad", value=["abc"]))
        self.assertEqual(res.status_code, 400)
        html = res.get_data(as_text=True)
        self.assertIn("Enter a valid email address.", html)
        self.assertIn("declared value must be a dollar amount", html)
        res = alice.post("/forms", data=self.base_form(service="Priority"))
        self.assertEqual(res.status_code, 400)
        self.assertIn("Choose a PSA service level.", res.get_data(as_text=True))
        # Too many card lines.
        many = dict(self.base_form(
            year=["1999"] * 26, set_name=["Base"] * 26, number=["1"] * 26,
            player=["Pikachu"] * 26, qty=["1"] * 26, value=["5.00"] * 26,
            min_grade=[""] * 26))
        res = alice.post("/forms", data=many)
        self.assertEqual(res.status_code, 400)
        self.assertIn("up to 25 card lines", res.get_data(as_text=True))
        with unittest.mock.patch.object(web.paypal, "configured", return_value=True), \
                unittest.mock.patch.object(web.paypal, "create_order") as create:
            res = alice.post("/forms", data=many)
        create.assert_not_called()

        # A valid BGS form with two lines and quantities.
        data = self.base_form(
            grader="BGS", service="Express", grading_type="Authentic Only",
            return_shipping="Expedited Domestic", account="BGS-7788",
            year=["1999", "2020"], set_name=["Base Set", "Pokemon Sword & Shield"],
            number=["4", "SV107"], player=["Charizard", "Charizard VMAX"],
            qty=["2", "1"], min_grade=["9.5", "No Minimum Grade"],
            value=["50.00", "100.50"])
        with unittest.mock.patch.object(web.paypal, "configured", return_value=True), \
                unittest.mock.patch.object(
                    web.paypal, "create_order",
                    return_value={"id": "FORMORDERBGS1",
                                  "approve_url": "https://paypal.test/form2"}) as create, \
                unittest.mock.patch.object(web.paypal, "capture_order",
                                           return_value=CAPTURED):
            res = alice.post("/forms", data=data)
            self.assertEqual(res.status_code, 302)
            self.assertEqual(create.call_args[0][0], "2.00")
            self.assertEqual(create.call_args[0][1], "BGS submission worksheet PDF")
            token = sellers.read_order("FORMORDERBGS1")["form_token"]
            res = alice.get("/paypal/return?token=FORMORDERBGS1")
            self.assertEqual(res.status_code, 302)
        record = grading_forms.read(token)
        self.assertTrue(record["paid"])
        self.assertEqual(record["grader"], "BGS")
        self.assertEqual(record["grading_type"], "Authentic Only")
        self.assertEqual(record["return_shipping"], "Expedited Domestic")
        self.assertEqual(record["cards"][0]["min_grade"], "9.5")
        self.assertEqual(record["cards"][0]["value"], 50.0)

        view = grading_forms.view(record)
        self.assertEqual(view["totals"]["lines"], 2)
        self.assertEqual(view["totals"]["quantity"], 3)
        self.assertEqual(view["totals"]["declared"], 200.5)
        self.assertEqual(view["totals"]["declared_text"], "$200.50")
        pdf = alice.get("/forms/%s/pdf" % token).data
        for text in (b"BGS SUBMISSION WORKSHEET", b"BGS \\(Beckett Grading Services\\)",
                     b"Authentic Only", b"Expedited Domestic", b"BGS-7788",
                     b"9.5", b"No Minimum Grade", b"$200.50", b"Cards: 3",
                     b"Min grade", b"Charizard VMAX"):
            self.assertIn(text, pdf)
        self.assertNotIn(b"SAMPLE", pdf)
        html = alice.get("/forms/%s/print" % token).get_data(as_text=True)
        for text in ("BGS SUBMISSION WORKSHEET", "Authentic Only", "Expedited Domestic",
                     "BGS-7788", "9.5", "$200.50", "Charizard VMAX"):
            self.assertIn(text, html)

    def test_cancel_tampered_order_and_paypal_not_ready(self):
        alice = self.client_for(self.alice)
        with unittest.mock.patch.object(web.paypal, "configured", return_value=True), \
                unittest.mock.patch.object(
                    web.paypal, "create_order",
                    return_value={"id": "FORMCANCEL1",
                                  "approve_url": "https://paypal.test/form3"}):
            res = alice.post("/forms", data=self.base_form())
        self.assertEqual(res.status_code, 302)
        token = sellers.read_order("FORMCANCEL1")["form_token"]
        res = alice.get("/paypal/cancel?token=FORMCANCEL1")
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], "/forms?pay=cancel")
        self.assertIsNone(sellers.read_order("FORMCANCEL1"))
        self.assertIsNone(grading_forms.read(token))
        html = alice.get("/forms?pay=cancel").get_data(as_text=True)
        self.assertIn("Payment cancelled", html)

        # An order whose amount is not $2 must not unlock the form.
        submission, errors = grading_forms.validate(self.clean_values())
        self.assertEqual(errors, [])
        record = grading_forms.create(self.alice_key, submission)
        sellers.save_order({"order_id": "FORMBAD1", "user_key": self.alice_key,
                            "purpose": "form_fill", "amount": "1.00",
                            "form_token": record["token"]})
        with unittest.mock.patch.object(web.paypal, "capture_order") as capture:
            res = alice.get("/paypal/return?token=FORMBAD1")
        self.assertEqual(res.status_code, 302)
        self.assertIn("/forms?pay=error", res.headers["Location"])
        capture.assert_not_called()
        self.assertFalse(grading_forms.read(record["token"])["paid"])
        html = alice.get("/forms?pay=error").get_data(as_text=True)
        self.assertIn("The payment did not complete", html)

        # When PayPal is not set up, the form says so and starts no payment.
        with unittest.mock.patch.object(web.paypal, "configured", return_value=False), \
                unittest.mock.patch.object(web.paypal, "create_order") as create:
            res = alice.post("/forms", data=self.base_form())
        self.assertEqual(res.status_code, 200)
        self.assertIn("PayPal checkout is not set up yet", res.get_data(as_text=True))
        create.assert_not_called()
        anon = self.client_for()
        res = anon.post("/forms", data=self.base_form())
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], "/login?next=/forms")

    def test_pdf_escapes_text_and_adds_continuation_page(self):
        cards = [{"year": "1999", "set_name": "Pok\u00e9mon Base", "number": str(i),
                  "player": "A (B) \\ C" if i == 1 else "Pikachu %d" % i,
                  "qty": "1", "min_grade": "", "value": "5.00"} for i in range(1, 13)]
        record = self.make_paid_record(cards=cards)
        pdf = formpdf.build(record)
        self.assertTrue(pdf.startswith(b"%PDF-1.4"))
        self.assertTrue(pdf.rstrip().endswith(b"%%EOF"))
        self.assertEqual(pdf.count(b"%PDF-"), 1)
        self.assertIn(b"A \\(B\\) \\\\ C", pdf)
        self.assertIn(b"Pok\xe9mon Base", pdf)
        self.assertIn(b"Pikachu 12", pdf)
        self.assertIn(b"Page 1 of 2", pdf)
        self.assertIn(b"Page 2 of 2", pdf)
        self.assertIn(b"PSA SUBMISSION WORKSHEET \\(continued\\)", pdf)
        match = re.search(rb"startxref\n(\d+)\n%%EOF", pdf)
        self.assertIsNotNone(match)
        offset = int(match.group(1))
        self.assertEqual(pdf[offset:offset + 4], b"xref")
        self.assertIn(b"trailer\n<< /Size", pdf)


if __name__ == "__main__":
    unittest.main()
