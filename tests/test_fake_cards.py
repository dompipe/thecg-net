"""Fake card photos with warps, curled corners, fuzz and cuts."""

from __future__ import annotations

import pathlib
import tempfile
import unittest

from grader import geometry
from tests import fake_cards


class TestFakeCards(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.results = {}
        for label, card, capture in fake_cards.cases():
            cls.results[label] = fake_cards.grade(card, **capture)

    def side(self, label):
        return self.results[label][1]["sides"]["front"]

    def res(self, label):
        return self.results[label][0]

    def test_clean_fake_card_scores_ten_with_no_warnings(self):
        res = self.res("clean")
        side = self.side("clean")
        self.assertEqual(side["subgrades"], {
            "centering": 10.0, "corners": 10.0, "edges": 10.0, "surface": 10.0,
        })
        self.assertEqual(res["warnings"], [])
        self.assertTrue(res["measurable"])
        self.assertIsNone(res["warp"])
        self.assertEqual(res["outline_bow"], [0.0, 0.0, 0.0, 0.0])

    def test_photo_bow_is_ignored_unless_the_bow_mark_is_moved(self):
        # A curved card edge in the photo is not a bow by itself: the tool keeps
        # the straight warp, adds no warp penalty and does not say the card is
        # bowed. Only a moved bow mark makes the card bowed.
        for label in ("warp_top_10", "warp_top_25", "warp_all_20", "corner_curl_25"):
            res = self.res(label)
            self.assertIsNone(res["warp"], label)
            self.assertEqual(res["outline_bow"], [0.0, 0.0, 0.0, 0.0], label)
            for name, item in res["metrics"]["edges"].items():
                self.assertFalse(item.get("warp_lowered", False), (label, name))
            for name, item in res["metrics"]["corners"].items():
                self.assertFalse(item.get("warp_lowered", False), (label, name))
            self.assertFalse(
                any(("warped" in w or "bowed" in w) for w in res["warnings"]),
                (label, res["warnings"]),
            )
            self.assertIsNone((res.get("bow") or {}).get("note"), label)

    def test_moved_bow_lowers_the_warped_edge_and_is_reported(self):
        res = self.res("warp_top_10_bow")
        side = self.side("warp_top_10_bow")
        self.assertLess(side["subgrades"]["edges"], 10.0)
        self.assertGreaterEqual(side["subgrades"]["corners"], 9.5)
        top = res["metrics"]["edges"]["top"]
        self.assertTrue(top.get("warp_lowered"))
        self.assertIsNotNone(res["warp"])
        self.assertGreater(res["warp"]["sides"]["top"]["bow_px"], 5.0)
        self.assertTrue(any("warped" in w or "bowed" in w for w in res["warnings"]))

    def test_stronger_moved_bow_lowers_the_edge_more(self):
        mild = self.side("warp_top_10_bow")["subgrades"]["edges"]
        strong = self.side("warp_top_25_bow")["subgrades"]["edges"]
        self.assertLess(strong, mild)
        self.assertLess(strong, 6.0)
        self.assertGreater(self.res("warp_top_25_bow")["warp"]["sides"]["top"]["bow_px"], 20.0)

    def test_moved_bow_on_all_edges_lowers_all_edges_and_corners(self):
        res = self.res("warp_all_20_bow")
        side = self.side("warp_all_20_bow")
        self.assertLess(side["subgrades"]["edges"], 10.0)
        self.assertLess(side["subgrades"]["corners"], 10.0)
        for name in ("top", "right", "bottom", "left"):
            self.assertTrue(res["metrics"]["edges"][name].get("warp_lowered"), name)
            self.assertGreater(res["warp"]["sides"][name]["bow_px"], 10.0, name)
        for name in ("tl", "tr", "bl", "br"):
            self.assertTrue(res["metrics"]["corners"][name].get("warp_lowered"), name)

    def test_small_curled_corner_finds_a_square_auto_outline(self):
        res = self.res("corner_curl_25")
        self.assertTrue(res["detection"]["auto"])
        self.assertFalse(any("not square" in w for w in res["warnings"]), res["warnings"])
        angles = geometry.corner_angles(res["detection"]["bevel_quad"])
        for angle in angles:
            self.assertAlmostEqual(angle, 90.0, delta=5.0, msg=str(angles))

    def test_curled_corner_lowers_that_corner_and_its_edges(self):
        res = self.res("corner_curl_25_manual_bow")
        side = self.side("corner_curl_25_manual_bow")
        self.assertTrue(res["measurable"])
        corners = {c["id"]: c for c in side["corners"]["items"]}
        edges = {e["id"]: e for e in side["edges"]["items"]}
        self.assertLess(corners["tr"]["grade"], 10.0)
        self.assertTrue(edges["top"].get("warp_lowered"))
        self.assertTrue(edges["right"].get("warp_lowered"))
        self.assertLess(edges["top"]["grade"], 10.0)
        self.assertLess(edges["right"]["grade"], 10.0)
        self.assertGreater(res["warp"]["corners"]["tr"]["shift_px"], 5.0)
        for other in ("tl", "bl", "br"):
            self.assertFalse(corners[other].get("warp_lowered", False), other)

    def test_manual_outline_curled_corner_does_not_blame_other_corners(self):
        res = self.res("corner_curl_25_manual_bow")
        side = self.side("corner_curl_25_manual_bow")
        self.assertFalse(res["detection"]["auto"])
        corners = {c["id"]: c for c in side["corners"]["items"]}
        edges = {e["id"]: e for e in side["edges"]["items"]}
        self.assertLess(corners["tr"]["grade"], 10.0)
        self.assertTrue(edges["top"].get("warp_lowered"))
        self.assertTrue(edges["right"].get("warp_lowered"))
        self.assertLess(edges["top"]["grade"], 10.0)
        self.assertLess(edges["right"]["grade"], 10.0)
        for other in ("tl", "bl", "br"):
            self.assertFalse(corners[other].get("warp_lowered", False), other)

    def test_cut_corner_is_detected(self):
        side = self.side("cut_corner_55")
        corners = {c["id"]: c for c in side["corners"]["items"]}
        self.assertLess(corners["tr"]["grade"], 5.0)
        self.assertGreater(corners["tr"]["damage_pct"], 1.0)
        self.assertEqual(side["subgrades"]["edges"], 10.0)

    def test_cut_edge_is_detected_without_a_false_bow_warning(self):
        res = self.res("cut_edge_35")
        side = self.side("cut_edge_35")
        edges = {e["id"]: e for e in side["edges"]["items"]}
        self.assertLess(edges["bottom"]["grade"], 10.0)
        self.assertGreater(edges["bottom"]["damage_pct"], 1.0)
        self.assertFalse(edges["bottom"].get("warp_lowered"))
        self.assertFalse(any("looks bowed" in w for w in res["warnings"]))

    def test_fuzzy_edges_are_graded_and_warned(self):
        # Pale frayed fibres along the edge are a faint, continuous band, so the
        # edges read them as light and score 10. The corner patches still catch
        # the fibres, and the warning still names the fuzzy border.
        res = self.res("fuzzy_edges_5")
        side = self.side("fuzzy_edges_5")
        self.assertTrue(res["measurable"])
        self.assertEqual(side["subgrades"]["edges"], 10.0)
        self.assertLess(side["subgrades"]["corners"], 10.0)
        self.assertFalse(any("not graded" in w for w in res["warnings"]))
        self.assertTrue(any("worn or fuzzy" in w for w in res["warnings"]))

    def test_blurred_photo_warns_about_softness(self):
        res = self.res("fuzzy_blur_3")
        self.assertTrue(res["measurable"])
        self.assertTrue(any("soft or out of focus" in w for w in res["warnings"]))

    def test_picture_sheet_is_written(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = fake_cards.save_pictures(pathlib.Path(tmp))
            names = {p.name for p in paths}
            self.assertIn("contact-sheet.jpg", names)
            self.assertIn("warp_top_10.jpg", names)
            self.assertIn("corner_curl_25.jpg", names)
            self.assertIn("corner_curl_25_manual.jpg", names)
            self.assertIn("fuzzy_edges_5.jpg", names)
            self.assertIn("cut_corner_55.jpg", names)
            self.assertIn("cut_edge_35.jpg", names)
            self.assertTrue((pathlib.Path(tmp) / "contact-sheet.jpg").stat().st_size > 1000)


if __name__ == "__main__":
    unittest.main()
