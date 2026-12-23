"""Name-at-address check against public property records (PropRaven)."""

from __future__ import annotations

import io
import json
import os
import sys
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from grader import namecheck  # noqa: E402

NO_KEY = {"PROPRAVEN_API_KEY": "", "PROPRAVEN_API_BASE": ""}
WITH_KEY = {"PROPRAVEN_API_KEY": "pz_test_key", "PROPRAVEN_API_BASE": ""}


class FakeResponse:
    def __init__(self, data):
        self._body = json.dumps(data).encode("utf-8")

    def read(self, limit=-1):
        return self._body[:limit] if limit and limit > 0 else self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class NameCheckTest(unittest.TestCase):
    def test_owner_names_are_read_from_the_batch_answer(self):
        data = {"items": [
            {"query": "12 Main St, Austin TX 78701", "match_type": "address",
             "parcel": {"id": "48:453:1", "owner_name": "Smith John & Smith Jane"}},
        ], "lookups_charged": 1}
        self.assertEqual(namecheck.parse_lookup(data), ["Smith John & Smith Jane"])
        self.assertEqual(namecheck.parse_lookup({"items": [{"parcel": None}]}), [])
        self.assertEqual(namecheck.parse_lookup({"items": []}), [])
        self.assertEqual(namecheck.parse_lookup({}), [])
        self.assertEqual(namecheck.parse_lookup(None), [])

    def test_last_name_at_the_address_matches(self):
        result = namecheck.match_owner(["SMITH JOHN & SMITH JANE"], "Smith")
        self.assertTrue(result["matched"])
        self.assertEqual(result["kind"], "resident")
        self.assertIn("SMITH", result["owner"])
        # Compound and short surnames still work.
        self.assertTrue(namecheck.match_owner(["O'BRIEN PATRICK"], "O'Brien")["matched"])
        self.assertTrue(namecheck.match_owner(["VAN DER BERG JAN"], "Van Der Berg")["matched"])
        self.assertFalse(namecheck.match_owner(["JONES CARL"], "Smith")["matched"])
        self.assertFalse(namecheck.match_owner([], "Smith")["matched"])

    def test_business_name_at_the_address_matches(self):
        out = namecheck.match_owner(["ACME HOLDINGS LLC"], "Smith")
        self.assertTrue(out["matched"])
        self.assertEqual(out["kind"], "business")
        self.assertEqual(out["owner"], "ACME HOLDINGS LLC")
        # A business that carries the last name is a business match too.
        out = namecheck.match_owner(["SMITH PROPERTIES LLC"], "Smith")
        self.assertTrue(out["matched"])
        self.assertEqual(out["kind"], "business")

    def test_check_name_reads_and_classifies(self):
        with unittest.mock.patch.dict(os.environ, WITH_KEY):
            self.assertTrue(namecheck.configured())
            with unittest.mock.patch.object(namecheck, "_owner_names", return_value=["SMITH JOHN"]) as lookup:
                out = namecheck.check_name("12 Main St", "Austin", "tx", "78701-1234", "Smith", "Alice")
        self.assertTrue(out["checked"])
        self.assertTrue(out["matched"])
        self.assertEqual(out["kind"], "resident")
        self.assertEqual(out["owner"], "SMITH JOHN")
        self.assertEqual(lookup.call_args[0][0], "12 Main St, Austin TX 78701")

        with unittest.mock.patch.dict(os.environ, WITH_KEY):
            with unittest.mock.patch.object(namecheck, "_owner_names", return_value=["JONES CARL"]):
                out = namecheck.check_name("12 Main St", "Austin", "TX", "78701", "Smith")
        self.assertTrue(out["checked"])
        self.assertFalse(out["matched"])
        self.assertIn("JONES CARL", out["note"])

    def test_missing_key_and_errors_never_block_the_send(self):
        with unittest.mock.patch.dict(os.environ, NO_KEY):
            self.assertFalse(namecheck.configured())
            with unittest.mock.patch.object(namecheck, "_owner_names") as lookup:
                out = namecheck.check_name("12 Main St", "Austin", "TX", "78701", "Smith")
        self.assertFalse(out["checked"])
        self.assertIn("not set up", out["note"])
        lookup.assert_not_called()

        with unittest.mock.patch.dict(os.environ, WITH_KEY):
            with unittest.mock.patch.object(namecheck, "_owner_names", side_effect=OSError("down")):
                out = namecheck.check_name("12 Main St", "Austin", "TX", "78701", "Smith")
        self.assertFalse(out["checked"])
        self.assertIn("did not answer", out["note"])

        with unittest.mock.patch.dict(os.environ, WITH_KEY):
            with unittest.mock.patch.object(namecheck, "_owner_names") as lookup:
                out = namecheck.check_name("", "Austin", "TX", "", "")
        self.assertFalse(out["checked"])
        self.assertIn("not complete", out["note"])
        lookup.assert_not_called()

    def test_lookup_request_uses_bearer_key_and_keeps_key_in_header(self):
        answer = {"items": [{"parcel": {"owner_name": "SMITH JOHN"}}]}
        with unittest.mock.patch.dict(os.environ, WITH_KEY):
            with unittest.mock.patch.object(namecheck.urllib.request, "urlopen",
                                            return_value=FakeResponse(answer)) as opened:
                owners = namecheck._owner_names("12 Main St, Austin TX 78701")
        self.assertEqual(owners, ["SMITH JOHN"])
        request = opened.call_args[0][0]
        self.assertEqual(request.full_url, "https://propraven.com/api/v1/lookup/batch")
        self.assertEqual(request.get_header("Authorization"), "Bearer pz_test_key")
        self.assertEqual(json.loads(request.data.decode("utf-8")),
                         {"queries": ["12 Main St, Austin TX 78701"]})


if __name__ == "__main__":
    unittest.main()
