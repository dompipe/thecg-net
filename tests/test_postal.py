"""US address record check for a license address: USPS first, US Census fallback."""

from __future__ import annotations

import os
import sys
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from grader import postal  # noqa: E402

NO_USPS = {"USPS_CLIENT_ID": "", "USPS_CLIENT_SECRET": "", "USPS_API_BASE": ""}
WITH_USPS = {"USPS_CLIENT_ID": "test-id", "USPS_CLIENT_SECRET": "test-secret",
             "USPS_API_BASE": ""}


class PostalTest(unittest.TestCase):
    def setUp(self):
        postal._TOKEN.update({"value": "", "until": 0.0})

    def test_usps_answer_matched_and_not_matched(self):
        data = {
            "address": {"streetAddress": "12 MAIN ST", "city": "AUSTIN", "state": "TX",
                        "ZIPCode": "78701", "ZIPPlus4": "1234"},
            "additionalInfo": {"DPVConfirmation": "Y"},
        }
        out = postal.parse_usps(data)
        self.assertTrue(out["matched"])
        self.assertEqual(out["standardized"], "12 MAIN ST, AUSTIN, TX 78701-1234")
        for code in ("D", "S"):
            data["additionalInfo"]["DPVConfirmation"] = code
            self.assertTrue(postal.parse_usps(data)["matched"], code)
        data["additionalInfo"]["DPVConfirmation"] = "N"
        out = postal.parse_usps(data)
        self.assertFalse(out["matched"])
        self.assertIn("DPV N", out["note"])
        self.assertFalse(postal.parse_usps({})["matched"])
        self.assertFalse(postal.parse_usps({"address": {"streetAddress": "12 MAIN ST"}})["matched"])

    def test_census_answer_matched_and_not_matched(self):
        data = {"result": {"addressMatches": [{"matchedAddress": "12 MAIN ST, AUSTIN, TX, 78701"}]}}
        out = postal.parse_census(data)
        self.assertTrue(out["matched"])
        self.assertEqual(out["standardized"], "12 MAIN ST, AUSTIN, TX, 78701")
        self.assertFalse(postal.parse_census({"result": {"addressMatches": []}})["matched"])
        self.assertFalse(postal.parse_census({"result": {}})["matched"])

    def test_usps_is_used_when_keys_are_set(self):
        with unittest.mock.patch.dict(os.environ, WITH_USPS):
            self.assertTrue(postal.configured())
            usps = {"matched": True, "standardized": "12 MAIN ST, AUSTIN, TX 78701-1234", "note": ""}
            with unittest.mock.patch.object(postal, "_usps_check", return_value=usps) as check:
                with unittest.mock.patch.object(postal, "_census_check") as census:
                    out = postal.check_address("12 Main St", "Austin", "tx", "78701-9999")
        self.assertTrue(out["checked"])
        self.assertTrue(out["matched"])
        self.assertEqual(out["source"], "USPS")
        self.assertEqual(out["standardized"], "12 MAIN ST, AUSTIN, TX 78701-1234")
        self.assertEqual(check.call_args[0], ("12 Main St", "Austin", "TX", "78701"))
        census.assert_not_called()

    def test_usps_no_match_is_final(self):
        with unittest.mock.patch.dict(os.environ, WITH_USPS):
            usps = {"matched": False, "standardized": "", "note": "USPS did not find this address."}
            with unittest.mock.patch.object(postal, "_usps_check", return_value=usps):
                with unittest.mock.patch.object(postal, "_census_check") as census:
                    out = postal.check_address("1 Nowhere", "Austin", "TX", "78701")
        self.assertTrue(out["checked"])
        self.assertFalse(out["matched"])
        self.assertEqual(out["source"], "USPS")
        census.assert_not_called()

    def test_census_is_used_without_usps_keys(self):
        with unittest.mock.patch.dict(os.environ, NO_USPS):
            self.assertFalse(postal.configured())
            census = {"matched": True, "standardized": "12 MAIN ST, AUSTIN, TX, 78701", "note": ""}
            with unittest.mock.patch.object(postal, "_census_check", return_value=census) as check:
                with unittest.mock.patch.object(postal, "_usps_check") as usps:
                    out = postal.check_address("12 Main St", "Austin", "TX", "78701")
        self.assertTrue(out["checked"])
        self.assertTrue(out["matched"])
        self.assertEqual(out["source"], "US Census")
        usps.assert_not_called()

    def test_usps_error_falls_back_to_census(self):
        with unittest.mock.patch.dict(os.environ, WITH_USPS):
            census = {"matched": True, "standardized": "12 MAIN ST, AUSTIN, TX, 78701", "note": ""}
            with unittest.mock.patch.object(postal, "_usps_check", side_effect=OSError("down")):
                with unittest.mock.patch.object(postal, "_census_check", return_value=census):
                    out = postal.check_address("12 Main St", "Austin", "TX", "78701")
        self.assertTrue(out["checked"])
        self.assertEqual(out["source"], "US Census")

    def test_failed_checks_never_raise(self):
        with unittest.mock.patch.dict(os.environ, WITH_USPS):
            with unittest.mock.patch.object(postal, "_usps_check", side_effect=OSError("down")):
                with unittest.mock.patch.object(postal, "_census_check", side_effect=OSError("down")):
                    out = postal.check_address("12 Main St", "Austin", "TX", "78701")
        self.assertFalse(out["checked"])
        self.assertFalse(out["matched"])
        self.assertIn("did not answer", out["note"])
        self.assertTrue(out["at"])
        # An incomplete address is refused before any network call.
        with unittest.mock.patch.object(postal, "_census_check") as census:
            out = postal.check_address("", "Austin", "TX", "")
        self.assertFalse(out["checked"])
        self.assertIn("not complete", out["note"])
        census.assert_not_called()

    def test_usps_token_is_cached_in_memory(self):
        with unittest.mock.patch.dict(os.environ, WITH_USPS):
            answer = {"access_token": "tok-123", "expires_in": 28800}
            with unittest.mock.patch.object(postal, "_request_json", return_value=answer) as req:
                self.assertEqual(postal._usps_token(), "tok-123")
                self.assertEqual(postal._usps_token(), "tok-123")
            self.assertEqual(req.call_count, 1)
            sent = req.call_args.kwargs
            self.assertEqual(sent["method"], "POST")
            self.assertIn(b"client_credentials", sent["data"])
            self.assertNotIn(b"test-id", sent["data"].replace(b"test-id", b""))  # id is sent, never logged
            url = req.call_args.args[0]
            self.assertTrue(url.endswith("/oauth2/v3/token"))
        postal._TOKEN.update({"value": "", "until": 0.0})


if __name__ == "__main__":
    unittest.main()
