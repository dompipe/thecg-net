"""The game named beside the overall grade comes from the card, not a default.

A sports card or a Magic card used to carry the page's default game into the
report, so the overall grade was labelled Pokémon. These tests pin the lookup:
the set decides, a game the caller names still wins, and an unknown card gets
the plain label instead of Pokémon.
"""

from __future__ import annotations

import unittest

from grader import games, pipeline, scales


METRICS = {
    "corners": {name: {"severity": 0.0, "damage_pct": 0.0} for name in ("tl", "tr", "bl", "br")},
    "edges": {name: {"severity": 0.0, "damage_pct": 0.0} for name in ("top", "right", "bottom", "left")},
    "surface": {"severity": 0.0, "count": 0, "area_pct": 0.0},
}
FRAME = {"left": 100, "right": 980, "top": 100, "bottom": 1412}
RECT = {"w": 1080, "h": 1512}


def grade(card=None, game=None) -> dict:
    payload = {"scale": "bgs", "sides": {"front": {"rect": RECT, "frame": FRAME, "metrics": METRICS}}}
    if card is not None:
        payload["card"] = card
    if game is not None:
        payload["game"] = game
    return pipeline.grade_request(payload)


class TestGameFromTheCard(unittest.TestCase):
    def test_the_catalog_set_decides(self):
        self.assertEqual(games.resolve({"set": "Base Set"}), "pokemon")
        self.assertEqual(games.resolve({"set": "Alpha"}), "magic")
        self.assertEqual(games.resolve({"set": "1986-87 Fleer"}), "sports")

    def test_known_sets_are_named(self):
        self.assertEqual(games.resolve({"set": "Jungle"}), "pokemon")
        self.assertEqual(games.resolve({"set": "Scars of Mirrodin"}), "magic")
        self.assertEqual(games.resolve({"set": "Panini Prizm"}), "sports")

    def test_the_card_can_carry_its_game(self):
        self.assertEqual(games.resolve({"set": "Unlisted", "game": "sports"}), "sports")
        self.assertEqual(games.resolve({"game": "Magic: The Gathering"}), "magic")

    def test_a_named_game_wins(self):
        self.assertEqual(games.resolve({"set": "Base Set"}, "sports"), "sports")
        self.assertEqual(games.resolve({"set": "Base Set"}, "tcg"), "tcg")
        self.assertEqual(games.resolve({}, "other"), "other")
        self.assertEqual(games.label("tcg"), "TCG")
        self.assertEqual(games.label("other"), "Other")

    def test_a_sports_maker_is_sports(self):
        self.assertEqual(games.resolve({"maker": "Topps", "set": "Series 1"}), "sports")

    def test_unknown_is_neutral_not_pokemon(self):
        self.assertEqual(games.resolve({}), "")
        self.assertEqual(games.resolve(None), "")
        self.assertEqual(games.label(""), "Card")
        self.assertEqual(games.label(None), "Card")
        self.assertNotEqual(games.label(games.resolve({})), "Pokémon")


class TestTheReportNamesTheGame(unittest.TestCase):
    def test_a_magic_card_says_magic(self):
        result = grade({"set": "Alpha", "number": "68"})
        self.assertEqual(result["game"], "magic")
        self.assertEqual(result["game_label"], "Magic: The Gathering")
        self.assertIn("CARD (Magic: The Gathering)", "\n".join(result["summary"]))

    def test_a_pokemon_card_says_pokemon(self):
        result = grade({"set": "Base Set", "number": "56"})
        self.assertEqual(result["game_label"], "Pokémon")
        self.assertIn("CARD (Pokémon)", "\n".join(result["summary"]))

    def test_a_sports_card_says_sports(self):
        result = grade({"set": "1986-87 Fleer", "number": "107"})
        self.assertEqual(result["game_label"], "Sports Cards")
        self.assertIn("CARD (Sports Cards)", "\n".join(result["summary"]))

    def test_an_unknown_card_is_not_called_pokemon(self):
        result = grade({"set": "No Such Set", "number": "1"})
        self.assertEqual(result["game"], "")
        self.assertEqual(result["game_label"], "Card")
        card_lines = [line for line in result["summary"] if line.startswith("CARD")]
        self.assertTrue(card_lines)
        self.assertNotIn("Pokémon", "\n".join(result["summary"]))


class TestThePanelIsNotHardcoded(unittest.TestCase):
    """The grade panel must print the label from the answer, not a fixed word.

    A literal in the panel is what kept saying Pokémon after the server had the
    game right, so the line that draws the type is checked here.
    """

    def setUp(self):
        import os

        self.root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    def test_the_panel_type_comes_from_the_grade_answer(self):
        import io

        with io.open(self.root + "/static/app.js", encoding="utf-8") as fh:
            source = fh.read()
        lines = [line for line in source.splitlines() if "slab-profile" in line]
        self.assertTrue(lines, "the panel line for the type is gone")
        for line in lines:
            self.assertIn("game_label", line,
                          "the panel line must read the answer: %s" % line.strip())
        # No fixed kind of card is printed beside the grade. The maker list in
        # the page names Pokémon, so only the panel line is held to this.
        self.assertNotIn('slab-profile">Pokémon', source)

    def test_the_panel_never_drops_centering(self):
        import io

        with io.open(self.root + "/static/app.js", encoding="utf-8") as fh:
            source = fh.read()
        # The panel used to replace the whole centering card with "not measured".
        self.assertNotIn('pill amber">not measured', source)
        self.assertIn("listed border frame", source)

    def test_the_page_asks_for_the_current_script(self):
        """A browser that kept an old app.js gets a new address for the new one."""
        import app as flask_app

        client = flask_app.app.test_client()
        html = client.get("/grader").get_data(as_text=True)
        self.assertIn("app.js?v=%s" % flask_app.BUILD, html)
        served = client.get("/static/app.js?v=%s" % flask_app.BUILD).get_data(as_text=True)
        self.assertIn("grades.game_label", served)


class TestSummaryText(unittest.TestCase):
    def test_the_overall_grade_carries_the_type(self):
        lines = scales.build_summary({"sides": {}}, {"grade": 10.0, "subgrades": {
            "centering": 10.0, "corners": 10.0, "edges": 10.0, "surface": 10.0}}, "bgs",
            "Sports Cards")
        self.assertIn("CARD (Sports Cards) 10", "\n".join(lines))

    def test_no_type_gives_a_plain_card_line(self):
        lines = scales.build_summary({"sides": {}}, {"grade": 10.0, "subgrades": {
            "centering": 10.0, "corners": 10.0, "edges": 10.0, "surface": 10.0}}, "bgs", None)
        text = "\n".join(lines)
        self.assertIn("CARD 10", text)
        self.assertNotIn("Pokémon", text)


if __name__ == "__main__":
    unittest.main()
