"""BGS label tiers stay consistent across scales, saved lists and pages."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as web  # noqa: E402
from grader import accounts, agreements, market, profiles, scales  # noqa: E402


class DesignationTest(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self._env = unittest.mock.patch.dict(os.environ, {"CARDER_DATA": self._temp.name})
        self._env.start()
        self.addCleanup(self._env.stop)
        self.profile = {"id": "u1", "email": "u1@example.com", "name": "User One"}
        profiles.save_profile(self.profile)
        self.profile_key = profiles.key("u1")
        self.list_key = accounts.key("u1")
        self.subs = {"centering": 10.0, "corners": 10.0, "edges": 10.0, "surface": 10.0}

    def save_card(self, **overrides):
        payload = {"game": "pokemon", "set": "Base Set", "number": "4", "name": "Charizard",
                   "scale": "bgs", "grade": 10.0, "subgrades": self.subs}
        payload.update(overrides)
        sale = bool(payload.pop("for_sale", False))
        accounts.add("u1", dict(payload, side="back"), side="back")
        front = accounts.add("u1", payload)[0]
        if sale:
            accounts.set_for_sale("u1", front["id"], True)
        return next(row for row in accounts.read("u1") if row["id"] == front["id"])

    def client_for(self, user=None):
        client = web.app.test_client()
        if user:
            with client.session_transaction() as sess:
                sess["user"] = user
                sess["agreed"] = agreements.JOIN_VERSION
        return client

    def test_bgs_tiers_follow_the_subgrades(self):
        self.assertEqual(scales.bgs_designation(self.subs), "Black Label")
        self.assertEqual(scales.bgs_designation(dict(self.subs, surface=9.5)), "Pristine")
        self.assertEqual(scales.bgs_designation(dict(self.subs, surface=9.0)), "")
        self.assertEqual(scales.bgs_designation(
            {"centering": 10.0, "corners": 10.0, "edges": 10.0}), "")
        self.assertEqual(scales.overall_grade(dict(self.subs, surface=9.5), "bgs"), 10.0)

    def test_saved_card_keeps_and_recomputes_the_tier(self):
        card = self.save_card(subgrades=dict(self.subs, surface=9.5))
        self.assertEqual(card["designation"], "Pristine")
        self.assertEqual(accounts.read("u1")[0]["designation"], "Pristine")
        self.assertEqual(accounts.read_by_key(self.list_key)[0]["designation"], "Pristine")
        card_file = accounts.folder() / (self.list_key + ".json")
        data = json.loads(card_file.read_text(encoding="utf-8"))
        data["cards"][0].pop("designation", None)
        card_file.write_text(json.dumps(data), encoding="utf-8")
        self.assertEqual(accounts.read_by_key(self.list_key)[0]["designation"], "Pristine")
        psa = self.save_card(number="5", scale="psa", subgrades=self.subs)
        self.assertEqual(psa["designation"], "")

    def test_slab_label_tier_is_saved_and_only_for_bgs(self):
        self.assertEqual(scales.label_tier_designation("black"), "Black Label")
        self.assertEqual(scales.label_tier_designation("gold"), "Pristine")
        self.assertEqual(scales.label_tier_designation("rose"), "")
        low = {"centering": 9.5, "corners": 9.5, "edges": 9.5, "surface": 9.5}
        slab = self.save_card(number="6", grade=9.5, subgrades=low, designation="Black Label")
        self.assertEqual(slab["designation"], "Black Label")
        self.assertEqual(accounts.read("u1")[0]["designation"], "Black Label")
        psa = self.save_card(number="7", scale="psa", subgrades=self.subs, designation="Pristine")
        self.assertEqual(psa["designation"], "")
        made_up = self.save_card(number="8", subgrades=dict(self.subs, surface=9.5), designation="Fake")
        self.assertEqual(made_up["designation"], "Pristine")
        plain = self.save_card(number="9", subgrades=self.subs, designation="Fake")
        self.assertEqual(plain["designation"], "Black Label")

    def test_card_page_shows_known_tiers_and_rejects_others(self):
        answer = {"card": {"name": "Test", "number": "4", "year": "1999"},
                  "grades": [], "population": {"total": 0, "companies": {}},
                  "raw": {"sold": None, "asked": None}, "period": "90d"}
        client = self.client_for()
        with unittest.mock.patch.object(market, "market", return_value=answer):
            for tier, css in (("Pristine", "pill pristine"), ("Black Label", "pill black-label")):
                html = client.get("/card?number=4&grade=10&designation=" + tier.replace(" ", "%20")
                                  ).get_data(as_text=True)
                self.assertIn(tier, html)
                self.assertIn(css, html)
            bad = client.get("/card?number=4&grade=10&designation=Fake%20Tier").get_data(as_text=True)
            self.assertNotIn("Fake Tier", bad)
        error = market.MarketSeveral("more than one card", [
            {"name": "A", "number": "4"}, {"name": "B", "number": "4"}])
        with unittest.mock.patch.object(market, "market", side_effect=error):
            html = client.get("/card?number=4&grade=10&designation=Pristine").get_data(as_text=True)
        self.assertIn("designation=Pristine", html)

    def test_list_detail_and_dashboard_show_tier_and_estimate(self):
        card = self.save_card(
            for_sale=True, price=50.0,
            photo_permission={"active": True, "version": "2026-12-16-promotion"},
            subgrades=dict(self.subs, surface=9.5),
        )
        client = self.client_for()
        trade = client.get("/trade").get_data(as_text=True)
        self.assertIn("Pristine", trade)
        self.assertIn("pill pristine", trade)
        self.assertIn("(estimate)", trade)
        detail = client.get("/trade/card/%s/%s" % (self.profile_key, card["id"])).get_data(as_text=True)
        self.assertIn("Pristine", detail)
        self.assertIn("pill pristine", detail)
        self.assertIn("(estimate)", detail)
        dashboard = self.client_for(self.profile).get("/dashboard").get_data(as_text=True)
        self.assertIn("Pristine", dashboard)
        self.assertIn("pill pristine", dashboard)
        self.assertIn("(estimate)", dashboard)


if __name__ == "__main__":
    unittest.main()
