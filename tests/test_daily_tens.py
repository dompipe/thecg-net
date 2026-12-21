"""The daily ten-card run: the sample cards, and the report it writes."""

import datetime as dt
import json
import os
import shutil
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))
import daily_tens  # noqa: E402


class SamplesTest(unittest.TestCase):
    def test_ten_sample_cards_split_over_the_three_games(self):
        cards = daily_tens.samples()
        self.assertEqual(len(cards), 10)
        counts = {game: len([c for c in cards if c["game"] == game]) for game in daily_tens.GAMES}
        self.assertEqual(counts, {"pokemon": 3, "magic": 3, "sports": 4})

    def test_every_sample_photo_is_there(self):
        for card in daily_tens.samples():
            self.assertTrue(os.path.isfile(card["path"]), card["path"])

    def test_every_sample_names_its_card(self):
        for card in daily_tens.samples():
            self.assertTrue(str(card.get("number") or "").strip(), card)
            self.assertTrue(str(card.get("set") or "").strip(), card)

    def test_one_reference_ten_for_each_game(self):
        marked = daily_tens.mark_reference_tens(daily_tens.pick(daily_tens.samples()))
        self.assertEqual(sorted(t["game"] for t in marked), sorted(daily_tens.GAMES))

    def test_picking_keeps_all_ten_cards(self):
        cards = daily_tens.pick(daily_tens.samples())
        self.assertEqual(len(cards), 10)
        self.assertEqual(len([c for c in cards if c["reference_ten"]]), 3)


class TenVerdictTest(unittest.TestCase):
    def test_a_reference_ten_that_measures_ten_is_perfect(self):
        rows = [{"game": "pokemon", "number": "56", "set": "Base Set", "reference_ten": True,
                 "grade": 10.0, "subgrades": {"centering": 10.0, "corners": 10.0,
                                              "edges": 10.0, "surface": 10.0}}]
        verdict = daily_tens.ten_verdicts(rows)[0]
        self.assertTrue(verdict["perfect"])
        self.assertEqual(verdict["short"], {})

    def test_a_reference_ten_that_falls_short_names_the_aspect(self):
        rows = [{"game": "sports", "number": "107", "set": "1986-87 Fleer",
                 "reference_ten": True, "grade": 4.5,
                 "subgrades": {"centering": 7.0, "corners": 4.0, "edges": 5.0,
                              "surface": 10.0}}]
        verdict = daily_tens.ten_verdicts(rows)[0]
        self.assertFalse(verdict["perfect"])
        self.assertEqual(sorted(verdict["short"]), ["centering", "corners", "edges"])


class ReportTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.grade = unittest.mock.patch.object(
            daily_tens, "grade_path",
            return_value={"grade": 9.0, "subgrades": {"centering": 9.0, "corners": 9.5,
                                                      "edges": 9.5, "surface": 10.0},
                          "severity": {"corners": 0.3, "edges": 0.2, "surface": 0.1,
                                       "centering": 6.0},
                          "measurable": True, "needs_review": False})
        self.grade.start()

    def tearDown(self):
        self.grade.stop()
        shutil.rmtree(self.root, ignore_errors=True)

    def test_the_report_holds_ten_graded_cards_with_three_reference_tens(self):
        report = daily_tens.run(day=dt.date(2026, 12, 10), root=self.root, with_market=False)
        self.assertEqual(report["count"], 10)
        self.assertEqual(len(report["reference_tens"]), 3)
        self.assertEqual([r["grade"] for r in report["cards"]], [9.0] * 10)
        with open(report["report"], encoding="utf-8") as fh:
            saved = json.load(fh)
        self.assertEqual(saved["date"], "2026-12-10")
        self.assertEqual(saved["split"], {"pokemon": 3, "magic": 3, "sports": 4})
        self.assertEqual(os.path.basename(report["report"]), "2026-12-10.json")

    def test_a_sample_that_cannot_be_measured_is_reported_not_skipped(self):
        calls = {"n": 0}

        def measure(path, game, scale="bgs", card=None):
            calls["n"] += 1
            if calls["n"] == 1:
                raise ValueError("image is too small to grade")
            return {"grade": 9.0, "subgrades": {}, "severity": {},
                    "measurable": True, "needs_review": False}

        with unittest.mock.patch.object(daily_tens, "grade_path", side_effect=measure):
            report = daily_tens.run(day=dt.date(2026, 12, 10), root=self.root, with_market=False)
        self.assertEqual(report["count"], 10)
        notes = [r["note"] for r in report["cards"] if r.get("note")]
        self.assertTrue(notes)
        self.assertIn("could not be measured", notes[0])


class CardSightTest(unittest.TestCase):
    def test_only_the_cards_below_ten_are_read(self):
        rows = [{"game": "pokemon", "number": "56", "set": "Base Set", "year": "1999", "grade": 10.0},
                {"game": "sports", "number": "69", "set": "1986-87 Fleer", "year": "1986",
                 "grade": 8.5}]
        good = {"card": {"name": "Terry Teagle"}, "population": {"total": 1200, "companies": {}},
                "grades": [{"company": "BGS", "grade": "9", "price": 12.0, "basis": "sold"}]}
        with unittest.mock.patch.object(daily_tens.market, "market", return_value=good) as read:
            refs = daily_tens.cardsight_refs(rows, key="test")
        self.assertEqual(read.call_count, 1)
        self.assertEqual(len(refs), 1)
        self.assertEqual(refs[0]["number"], "69")
        self.assertEqual(refs[0]["cardsight"]["grades"][0]["grade"], "9")
        self.assertEqual(refs[0]["cardsight"]["population"], 1200)

    def test_a_failed_read_is_a_note_not_a_crash(self):
        rows = [{"game": "magic", "number": "68", "set": "Alpha", "year": "1993", "grade": 9.5}]
        boom = daily_tens.market.MarketError("no key for CardSight")
        with unittest.mock.patch.object(daily_tens.market, "market", side_effect=boom):
            refs = daily_tens.cardsight_refs(rows)
        self.assertEqual(len(refs), 1)
        self.assertIn("no key", refs[0]["note"])
        self.assertNotIn("cardsight", refs[0])

    def test_no_image_search_is_used_at_all(self):
        for name in ("collect_examples", "search_photos", "fetch_photo"):
            self.assertFalse(hasattr(daily_tens, name), name)


class StoreGoneTest(unittest.TestCase):
    def test_the_image_store_modules_are_gone(self):
        import importlib
        for name in ("grader.catalog", "grader.reference"):
            with self.assertRaises(ImportError, msg=name):
                importlib.import_module(name)

    def test_the_image_store_routes_are_gone(self):
        import app
        rules = {rule.rule for rule in app.app.url_map.iter_rules()}
        for route in ("/card_images/<path:name>", "/api/sets", "/api/reference"):
            self.assertNotIn(route, rules, route)


class DrawTest(unittest.TestCase):
    """The day's ten are drawn at random, and the split and the ten always hold."""

    def setUp(self):
        self.root = tempfile.mkdtemp()
        rows = []
        for game, count in (("pokemon", 5), ("magic", 4), ("sports", 6)):
            for i in range(count):
                rows.append({"game": game, "file": "%s-%d.png" % (game, i),
                             "set": "Base Set", "number": str(i + 1),
                             "reference_ten": i == 0})
        with open(os.path.join(self.root, "samples.json"), "w", encoding="utf-8") as fh:
            json.dump(rows, fh)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def draw(self, seed):
        return daily_tens.pick(daily_tens.samples(self.root), seed=seed)

    def test_the_draw_is_three_three_and_four(self):
        cards = self.draw(20261210)
        self.assertEqual(len(cards), 10)
        counts = {game: len([c for c in cards if c["game"] == game]) for game in daily_tens.GAMES}
        self.assertEqual(counts, {"pokemon": 3, "magic": 3, "sports": 4})

    def test_the_reference_ten_of_each_game_is_always_drawn(self):
        for seed in (1, 2, 3, 20261210):
            cards = self.draw(seed)
            tens = [c for c in cards if c["reference_ten"]]
            self.assertEqual(sorted(c["game"] for c in tens), sorted(daily_tens.GAMES))
            for card in tens:
                self.assertEqual(card["number"], "1")

    def test_one_date_draws_the_same_ten_again(self):
        first = [(c["game"], c["number"]) for c in self.draw(20261210)]
        again = [(c["game"], c["number"]) for c in self.draw(20261210)]
        self.assertEqual(first, again)

    def test_another_date_draws_another_ten(self):
        days = {tuple((c["game"], c["number"]) for c in self.draw(seed))
                for seed in (20261210, 20261211, 20261212, 20261213)}
        self.assertGreater(len(days), 1)

    def test_a_run_uses_the_date_as_its_draw(self):
        with unittest.mock.patch.object(daily_tens, "grade_path",
                                        return_value={"grade": 9.0, "subgrades": {},
                                                      "severity": {}, "measurable": True,
                                                      "needs_review": False}):
            report = daily_tens.run(day=dt.date(2026, 12, 10), root=self.root,
                                    with_market=False, with_photos=False)
        self.assertEqual(report["split"], {"pokemon": 3, "magic": 3, "sports": 4})
        self.assertEqual(len(report["reference_tens"]), 3)


if __name__ == "__main__":
    unittest.main()
