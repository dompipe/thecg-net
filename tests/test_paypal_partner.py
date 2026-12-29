"""PayPal partner onboarding, refunds, debug IDs and declined-payment retry."""

from __future__ import annotations

import datetime as dt
import email.message
import io
import json
import os
import sys
import tempfile
import unittest
import unittest.mock
import urllib.error

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as web  # noqa: E402
from grader import accounts, agreements, escrow, onboarding, paypal, profiles, sellers  # noqa: E402

NOW = dt.datetime(2026, 12, 29, 12, 0, tzinfo=dt.timezone.utc)
GOOD_MERCHANT = {
    "merchant_id": "MERCH123",
    "tracking_id": "a" * 32,
    "payments_receivable": True,
    "primary_email_confirmed": True,
    "oauth_integrations": [{
        "integration_type": "OAUTH_THIRD_PARTY",
        "integration_method": "PAYPAL",
        "oauth_third_party": [{
            "scopes": [
                "https://uri.paypal.com/services/payments/delay-funds-disbursement",
                "https://uri.paypal.com/services/payments/realtimepayment",
                "https://uri.paypal.com/services/payments/refund",
            ],
        }],
    }],
}
PARTNER_ENV = {
    "PAYPAL_ENV": "sandbox",
    "PAYPAL_API_BASE": "https://api-m.paypal.test",
    "PAYPAL_CLIENT_ID": "test-client-id",
    "CARDER_PAYPAL_CLIENT_ID": "",
    "PAYPAL_CLIENT_SECRET": "test-client-secret",
    "CARDER_PAYPAL_CLIENT_SECRET": "",
    "PAYPAL_PARTNER_BN_CODE": "BNTEST",
    "PAYPAL_PARTNER_MERCHANT_ID": "PARTNER123",
    "PAYPAL_ESCROW": "1",
}


class FakeAnswer:
    def __init__(self, payload, debug_id="DEBUG123"):
        self._body = json.dumps(payload).encode("utf-8")
        self.headers = {"PayPal-Debug-Id": debug_id}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def getcode(self):
        return 200

    def read(self):
        return self._body


class PayPalPartnerTest(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self._patch = unittest.mock.patch.dict(os.environ, {"CARDER_DATA": self._temp.name})
        self._patch.start()
        self.addCleanup(self._patch.stop)
        self.alice = {"id": "alice-id", "email": "alice@example.com", "name": "Alice"}
        self.bob = {"id": "bob-id", "email": "bob@example.com", "name": "Bob"}
        for user in (self.alice, self.bob):
            profiles.save_profile(user)
            agreements.record(user)
        profiles.set_paypal_email(self.alice, "alice-pay@example.com")
        self.alice_key = profiles.key(self.alice["id"])
        self.bob_key = profiles.key(self.bob["id"])

    def client_for(self, user=None):
        client = web.app.test_client()
        if user:
            with client.session_transaction() as sess:
                sess["user"] = user
                sess["agreed"] = agreements.JOIN_VERSION
        return client

    def add_card(self, user, name="Partner Card", price=150.0):
        payload = {
            "game": "sports", "set": "1986-87 Fleer", "number": "57",
            "name": name, "year": "1986-87", "scale": "psa",
            "grade": 9.0, "side": "front",
        }
        accounts.add(user["id"], dict(payload, side="back"), side="back")
        front = accounts.add(user["id"], payload, side="front")[0]
        accounts.set_details(user["id"], front["id"], price=price)
        accounts.set_for_sale(user["id"], front["id"], True)
        return accounts.get_by_key(profiles.key(user["id"]), front["id"])

    def save_held_sale(self, card_id, order_id="SALEHOLD9"):
        sale = {
            "card_id": card_id, "title": "1986-87 Fleer Partner Card #57",
            "seller_key": self.alice_key, "buyer_key": self.bob_key,
            "amount": "150.00", "escrow": True, "capture_id": "CAP123456",
            "disbursement_mode": "DELAYED", "release_status": "waiting",
            "paid_at": "2026-12-20T00:00:00Z",
        }
        sellers.save_sale(order_id, sale)
        accounts.mark_sold_by_key(self.alice_key, card_id, {
            "buyer_key": self.bob_key, "amount": "150.00", "escrow": True,
            "capture_id": "CAP123456", "paid_at": "2026-12-20T00:00:00Z"})
        return sale

    def test_debug_id_logged_on_success_and_error(self):
        with unittest.mock.patch.object(paypal.urllib.request, "urlopen",
                                        return_value=FakeAnswer({"ok": True})):
            answer = paypal._request("GET", "https://api-m.paypal.test/v2/checkout/orders")
        self.assertEqual(answer, {"ok": True})
        self.assertEqual(paypal.last_debug_id(), "DEBUG123")
        log_path = os.path.join(self._temp.name, "paypal_debug.log")
        with open(log_path, encoding="utf-8") as fh:
            self.assertIn("DEBUG123", fh.read())

        body = io.BytesIO(json.dumps({
            "name": "UNPROCESSABLE_ENTITY",
            "message": "The requested action could not be performed.",
            "details": [{"issue": "INSTRUMENT_DECLINED"}],
        }).encode("utf-8"))
        headers = email.message.Message()
        headers["PayPal-Debug-Id"] = "DBGERR"
        failure = urllib.error.HTTPError(
            "https://api-m.paypal.test/v2/checkout/orders/ORDER1/capture",
            422, "Unprocessable Entity", headers, body)
        with unittest.mock.patch.object(paypal.urllib.request, "urlopen", side_effect=failure):
            with self.assertRaises(paypal.PayPalError) as caught:
                paypal._request("POST", "https://api-m.paypal.test/v2/checkout/orders/ORDER1/capture",
                                body={})
        self.assertEqual(caught.exception.issue, "INSTRUMENT_DECLINED")
        self.assertEqual(caught.exception.debug_id, "DBGERR")
        self.assertTrue(paypal.is_instrument_declined(caught.exception))
        self.assertEqual(paypal.last_debug_id(), "DBGERR")

    def test_refund_capture_full_and_partial(self):
        with unittest.mock.patch.dict(os.environ, {
                "PAYPAL_PARTNER_BN_CODE": "BNTEST",
                "PAYPAL_API_BASE": "https://api-m.paypal.test"}), \
                unittest.mock.patch.object(paypal, "token", return_value="access-token"), \
                unittest.mock.patch.object(paypal, "_request", return_value={
                    "id": "REF123", "status": "COMPLETED"}) as request:
            answer = paypal.refund_capture("CAP123456", amount="25.50",
                                           note_to_payer="Partial refund")
            self.assertEqual(answer["id"], "REF123")
            args, kwargs = request.call_args
            self.assertEqual(args, ("POST", "https://api-m.paypal.test/v2/payments/captures/CAP123456/refund"))
            self.assertEqual(kwargs["token"], "access-token")
            self.assertEqual(kwargs["body"], {
                "amount": {"currency_code": "USD", "value": "25.50"},
                "note_to_payer": "Partial refund",
            })
            self.assertEqual(kwargs["headers"]["PayPal-Partner-Attribution-Id"], "BNTEST")

            request.reset_mock()
            paypal.refund_capture("CAP123456")
            self.assertEqual(request.call_args.kwargs["body"], {})
        with self.assertRaises(paypal.PayPalError):
            paypal.refund_capture("bad id")

    def test_partner_referral_and_merchant_integration_requests(self):
        with unittest.mock.patch.dict(os.environ, {
                "PAYPAL_PARTNER_BN_CODE": "BNTEST",
                "PAYPAL_API_BASE": "https://api-m.paypal.test"}), \
                unittest.mock.patch.object(paypal, "token", return_value="access-token"), \
                unittest.mock.patch.object(paypal, "_request", return_value={
                    "links": [
                        {"rel": "action_url", "href": "https://paypal.test/onboard"},
                        {"rel": "self", "href": "https://api-m.paypal.test/referrals/1"},
                    ]}) as request:
            answer = paypal.create_partner_referral(
                "a" * 32, "https://thecg.net/seller/paypal/return")
            self.assertEqual(answer["action_url"], "https://paypal.test/onboard")
            args, kwargs = request.call_args
            self.assertEqual(args, ("POST", "https://api-m.paypal.test/v2/customer/partner-referrals"))
            body = kwargs["body"]
            self.assertEqual(body["tracking_id"], "a" * 32)
            self.assertEqual(body["partner_config_override"]["return_url"],
                             "https://thecg.net/seller/paypal/return")
            self.assertEqual(body["products"], ["PPCP"])
            features = body["operations"][0]["api_integration_preference"][
                "rest_api_integration"]["third_party_details"]["features"]
            self.assertEqual(features, ["PAYMENT", "REFUND", "DELAY_FUNDS_DISBURSEMENT"])
            self.assertEqual(body["legal_consents"],
                             [{"type": "SHARE_DATA_CONSENT", "granted": True}])
            self.assertEqual(kwargs["headers"]["PayPal-Partner-Attribution-Id"], "BNTEST")

            request.reset_mock()
            request.return_value = GOOD_MERCHANT
            got = paypal.get_merchant_integration("PARTNER123", "MERCH123")
            self.assertEqual(got["merchant_id"], "MERCH123")
            args, kwargs = request.call_args
            self.assertEqual(args, ("GET", "https://api-m.paypal.test/v1/customer/partners/PARTNER123/merchant-integrations/MERCH123"))
            self.assertEqual(kwargs["token"], "access-token")

    def test_onboarding_return_and_verify_checks(self):
        with unittest.mock.patch.dict(os.environ, PARTNER_ENV), \
                unittest.mock.patch.object(paypal, "create_partner_referral",
                                           return_value={
                                               "tracking_id": self.alice_key,
                                               "action_url": "https://paypal.test/onboard",
                                           }):
            onboarding.start_onboarding(self.alice_key, "https://thecg.net/seller/paypal/return")
        record = onboarding.handle_return(self.alice_key, {
            "merchantId": self.alice_key, "merchantIdInPayPal": "MERCH123",
            "permissionsGranted": "true", "isEmailConfirmed": "true",
        })
        self.assertEqual(record["merchant_id"], "MERCH123")
        self.assertFalse(record["ready"])

        with unittest.mock.patch.dict(os.environ, PARTNER_ENV):
            verified = onboarding.verify(self.alice_key, fetch=lambda p, m: GOOD_MERCHANT)
            self.assertTrue(verified["ready"])
            self.assertTrue(verified["checks"]["permission_delayed_disbursement"])
            self.assertTrue(onboarding.seller_ready(self.alice_key))

            missing = json.loads(json.dumps(GOOD_MERCHANT))
            missing["oauth_integrations"][0]["oauth_third_party"][0]["scopes"] = [
                "https://uri.paypal.com/services/payments/realtimepayment"]
            not_ready = onboarding.verify(self.alice_key, fetch=lambda p, m: missing)
            self.assertFalse(not_ready["ready"])
            self.assertFalse(not_ready["checks"]["permission_refund"])
            self.assertFalse(onboarding.seller_ready(self.alice_key))

        with self.assertRaises(ValueError):
            onboarding.handle_return(self.alice_key, {
                "merchantId": "another-key", "merchantIdInPayPal": "MERCH123"})

    def test_onboarding_routes_and_checkout_gate(self):
        card = self.add_card(self.alice, "Gate Card", price=125.5)
        url = "/trade/card/%s/%s" % (self.alice_key, card["id"])
        alice = self.client_for(self.alice)
        bob = self.client_for(self.bob)
        anon = self.client_for()
        with unittest.mock.patch.dict(os.environ, PARTNER_ENV):
            res = anon.get("/seller/paypal/connect")
            self.assertEqual(res.status_code, 302)
            self.assertIn("/login", res.headers["Location"])

            # A seller who has not passed the checks cannot take card payments.
            res = bob.get("/pay/card/%s/%s" % (self.alice_key, card["id"]))
            self.assertEqual(res.status_code, 302)
            self.assertEqual(res.headers["Location"], url + "?pay=selleronboard")
            html = bob.get(url).get_data(as_text=True)
            self.assertIn("This seller is not set up for PayPal card payments yet.", html)
            self.assertNotIn("/pay/card/%s/%s" % (self.alice_key, card["id"]), html)
            html = alice.get("/trade").get_data(as_text=True)
            self.assertIn("/seller/paypal/connect", html)
            self.assertIn("Connect PayPal", html)

            with unittest.mock.patch.object(web.paypal, "create_partner_referral",
                                            return_value={
                                                "tracking_id": self.alice_key,
                                                "action_url": "https://paypal.test/onboard",
                                            }) as referral:
                res = alice.get("/seller/paypal/connect")
            self.assertEqual(res.status_code, 302)
            self.assertEqual(res.headers["Location"], "https://paypal.test/onboard")
            self.assertEqual(referral.call_args[0][0], self.alice_key)
            self.assertTrue(referral.call_args[0][1].endswith("/seller/paypal/return"))
            self.assertEqual(onboarding.read(self.alice_key)["tracking_id"], self.alice_key)

            with unittest.mock.patch.object(web.paypal, "get_merchant_integration",
                                            return_value=GOOD_MERCHANT):
                res = alice.get("/seller/paypal/return?" + "&".join([
                    "merchantId=" + self.alice_key,
                    "merchantIdInPayPal=MERCH123",
                    "permissionsGranted=true",
                    "isEmailConfirmed=true",
                ]))
            self.assertEqual(res.status_code, 302)
            self.assertEqual(res.headers["Location"], "/trade?paypal=onboard_ok")
            self.assertTrue(onboarding.seller_ready(self.alice_key))
            html = alice.get("/trade?paypal=onboard_ok").get_data(as_text=True)
            self.assertIn("PayPal payouts verified", html)
            self.assertIn("PayPal connected and verified for card payouts.", html)

            # A verified seller can start an escrowed card payment.
            captured = {
                "status": "COMPLETED",
                "purchase_units": [{"payments": {"captures": [{
                    "id": "CAPGATE1", "status": "COMPLETED", "disbursement_mode": "DELAYED",
                }]}}],
            }
            with unittest.mock.patch.object(web.paypal, "create_order",
                                            return_value={"id": "GATEORDER1",
                                                          "approve_url": "https://paypal.test/gate"}) as create, \
                    unittest.mock.patch.object(web.paypal, "capture_order",
                                               return_value=captured):
                res = bob.get("/pay/card/%s/%s" % (self.alice_key, card["id"]))
                self.assertEqual(res.status_code, 302)
                self.assertEqual(res.headers["Location"], "https://paypal.test/gate")
                self.assertEqual(create.call_args.kwargs["payee_email"], "alice-pay@example.com")
                self.assertTrue(create.call_args.kwargs["escrow"])
                res = bob.get("/paypal/return?token=GATEORDER1")
                self.assertEqual(res.status_code, 302)
                self.assertEqual(res.headers["Location"], url + "?pay=success")
            sale = sellers.read_sale("GATEORDER1")
            self.assertTrue(sale["escrow"])
            self.assertEqual(sale["capture_id"], "CAPGATE1")

    def test_refund_route_stops_release(self):
        card = self.add_card(self.alice, "Refund Card", price=150.0)
        self.save_held_sale(card["id"])
        escrow.mark_shipped("SALEHOLD9", now=NOW)
        url = "/trade/card/%s/%s" % (self.alice_key, card["id"])
        alice = self.client_for(self.alice)
        bob = self.client_for(self.bob)
        anon = self.client_for()
        html = alice.get(url).get_data(as_text=True)
        self.assertIn("/sale/SALEHOLD9/refund", html)
        self.assertIn("Refund buyer", html)
        html = bob.get(url).get_data(as_text=True)
        self.assertNotIn("/sale/SALEHOLD9/refund", html)

        res = bob.post("/sale/SALEHOLD9/refund")
        self.assertEqual(res.status_code, 403)
        res = anon.post("/sale/SALEHOLD9/refund")
        self.assertEqual(res.status_code, 302)
        self.assertIn("/login", res.headers["Location"])

        with unittest.mock.patch.object(web.paypal, "refund_capture", return_value={
                "id": "REFUND1", "status": "COMPLETED",
                "amount": {"currency_code": "USD", "value": "150.00"}}) as refund, \
                unittest.mock.patch.object(web.paypal, "last_debug_id", return_value="DBGREF"):
            res = alice.post("/sale/SALEHOLD9/refund")
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], url + "?sale=refunded")
        refund.assert_called_once_with("CAP123456", note_to_payer="")
        sale = sellers.read_sale("SALEHOLD9")
        self.assertEqual(sale["refund_id"], "REFUND1")
        self.assertEqual(sale["refund_status"], "COMPLETED")
        self.assertEqual(sale["refund_amount"], "150.00")
        self.assertEqual(sale["refund_debug_id"], "DBGREF")
        self.assertEqual(sale["release_status"], "refunded")
        self.assertTrue(escrow.is_refunded(sale))
        self.assertEqual(escrow.status_for(sale)["label"], "Refunded")
        self.assertFalse(escrow.status_for(sale)["can_ship"])

        calls = []
        outcome = escrow.release_due(now=NOW + dt.timedelta(days=10),
                                     release_func=lambda cid: calls.append(cid) or {})
        self.assertEqual(outcome["released"], [])
        self.assertEqual(calls, [])

        html = alice.get(url + "?sale=refunded").get_data(as_text=True)
        self.assertIn("Refund sent. PayPal returns the money to the buyer", html)
        self.assertIn("Refunded", html)
        self.assertNotIn("/sale/SALEHOLD9/ship", html)
        self.assertNotIn("/sale/SALEHOLD9/refund", html)

        res = alice.post("/sale/SALEHOLD9/refund")
        self.assertEqual(res.headers["Location"], url + "?sale=alreadyrefunded")

        res = alice.post("/sale/SALEHOLD9/ship")
        self.assertEqual(res.headers["Location"], url + "?sale=alreadyrefunded")
        self.assertTrue(sellers.read_sale("SALEHOLD9")["shipped_at"])

    def test_instrument_declined_restarts_payment(self):
        card = self.add_card(self.alice, "Decline Card", price=50.0)
        url = "/trade/card/%s/%s" % (self.alice_key, card["id"])
        bob = self.client_for(self.bob)
        with unittest.mock.patch.dict(os.environ, {
                "PAYPAL_PARTNER_BN_CODE": "", "PAYPAL_PARTNER_MERCHANT_ID": "",
                "PAYPAL_ESCROW": ""}), \
                unittest.mock.patch.object(web.paypal, "marketplace_ready", return_value=True), \
                unittest.mock.patch.object(web.paypal, "create_order",
                                           return_value={"id": "DECLINE1",
                                                         "approve_url": "https://paypal.test/decline"}), \
                unittest.mock.patch.object(web.paypal, "capture_order",
                                           side_effect=paypal.PayPalError(
                                               "declined", issue="INSTRUMENT_DECLINED",
                                               debug_id="DBGDECLINE")):
            res = bob.get("/pay/card/%s/%s" % (self.alice_key, card["id"]))
            self.assertEqual(res.status_code, 302)
            res = bob.get("/paypal/return?token=DECLINE1")
            self.assertEqual(res.status_code, 302)
            self.assertEqual(res.headers["Location"], url + "?pay=declined")
            self.assertTrue(accounts.get_by_key(self.alice_key, card["id"])["for_sale"])
            self.assertIsNone(sellers.read_sale("DECLINE1"))
            html = bob.get(url + "?pay=declined").get_data(as_text=True)
            self.assertIn("Your payment method was declined. Choose another payment method and try again.", html)
            self.assertIn("Pay $50.00 with PayPal", html)
            self.assertIn("/pay/card/%s/%s" % (self.alice_key, card["id"]), html)


if __name__ == "__main__":
    unittest.main()
