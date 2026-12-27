"""The printed-border catalog: the listed row, the check, and the frame.

The catalog is a CSV of printed border widths, one row for a card or one for a
whole set. It places the centering frame, so a wrong row mis-centres every copy
of that card. These tests pin the three parts that matter and need no photos and
no image store: which row a card gets, which readings are accepted, and where
the four frame lines land.
"""

from __future__ import annotations

import io
import os
import tempfile
import unittest

import numpy as np

from grader import borders, pipeline, scales

HEADER = ("game,set,number,side,border_left_pct,border_right_pct,"
          "border_top_pct,border_bottom_pct,source,note\n")

ROWS = (
    "magic,Alpha,*,front,5.25,5.25,3.76,3.76,40 images,set row\n"
    "magic,Alpha,68,front,5.4,5.4,3.8,3.8,4 images,card row\n"
    "pokemon,Base Set,4,front,3.26,3.26,2.33,2.33,4 images,card row\n"
)

RECT_W = 1080.0
RECT_H = 1512.0


def catalog() -> str:
    """A small catalog in the system temp folder, and its path."""
    handle, path = tempfile.mkstemp(suffix=".csv", prefix="borders-test-")
    with os.fdopen(handle, "w", encoding="utf-8", newline="") as fh:
        fh.write(HEADER + ROWS)
    return path


class CatalogTest(unittest.TestCase):
    def setUp(self):
        self.path = catalog()
        self.rows = borders.load(self.path)

    def tearDown(self):
        try:
            os.unlink(self.path)
        except OSError:
            pass

    def test_the_catalog_is_read(self):
        self.assertIsNotNone(self.rows)
        self.assertEqual(len(self.rows), 3)

    def test_a_number_with_a_set_size_matches_its_own_row(self):
        row = borders.lookup(self.rows, "magic", "Alpha", "68/295")
        self.assertEqual(row["number"], "68")

    def test_a_card_without_its_own_row_uses_the_set_row(self):
        row = borders.lookup(self.rows, "magic", "Alpha", "12")
        self.assertEqual(row["number"], "*")
        self.assertAlmostEqual(row["pcts"]["left"], 5.25)

    def test_names_match_through_case_and_punctuation(self):
        self.assertEqual(borders.normalise_set("Alpha Edition"), "alpha edition")
        self.assertEqual(borders.normalise_set("1986-87 Fleer"), "1986-87 fleer")
        # The accent is not part of the name.
        self.assertEqual(borders.normalise_set("Pokémon"), "pokemon")
        self.assertEqual(borders.normalise_number("#004/102"), "4")
        row = borders.lookup(self.rows, "POKÉMON", "base set", "004/102")
        self.assertEqual(row["number"], "4")

    def test_an_unknown_card_has_no_row(self):
        self.assertIsNone(borders.lookup(self.rows, "sports", "Nowhere", "1"))

    def test_a_half_filled_row_is_skipped(self):
        handle, path = tempfile.mkstemp(suffix=".csv", prefix="borders-test-")
        try:
            with os.fdopen(handle, "w", encoding="utf-8", newline="") as fh:
                fh.write(HEADER + "magic,Alpha,*,front,,,,,\n")
            self.assertIsNone(borders.load(path))
        finally:
            os.unlink(path)

    def test_listed_uses_the_real_catalog(self):
        old = os.environ.get(borders.ENV)
        os.environ[borders.ENV] = self.path
        try:
            row = borders.listed({"game": "magic", "set": "Alpha", "number": "68"}, "magic")
            self.assertEqual(row["number"], "68")
            self.assertAlmostEqual(row["pcts"]["top"], 3.8)
            self.assertIsNone(borders.listed(None, "magic"))
        finally:
            if old is None:
                os.environ.pop(borders.ENV, None)
            else:
                os.environ[borders.ENV] = old


class PlainBorderTest(unittest.TestCase):
    """A plain border of any colour is measured from the card edge inward."""

    COLOURS = {
        "white": (240, 234, 220),
        "yellow": (238, 208, 84),
        "green": (70, 150, 80),
        "blue": (40, 80, 160),
        "purple": (190, 50, 150),
        "gray": (168, 170, 174),
    }

    def make_card(self, colour=(240, 234, 220), left=70, right=30, top=55, bottom=58):
        a = np.full((1512, 1080, 3), colour, np.float32)
        a[top:1512 - bottom, left:1080 - right] = colour
        # Red print blocks touch the inner edge top and bottom; the middle stays
        # the same colour as the border, like a 1990 Fleer back.
        a[top:top + 140, left:1080 - right] = (214, 70, 92)
        a[1512 - bottom - 120:1512 - bottom, left:1080 - right] = (205, 60, 90)
        for y in range(300, 1330, 90):
            a[y:y + 16, 150:930] = (40, 60, 130)
        return a.astype(np.uint8)

    def assert_border_read(self, colour):
        got = borders.card_border_pcts(self.make_card(colour=colour))
        self.assertIsNotNone(got)
        self.assertAlmostEqual(got["left"], 100.0 * 70 / 1079, delta=0.4)
        self.assertAlmostEqual(got["right"], 100.0 * 30 / 1079, delta=0.4)
        self.assertAlmostEqual(got["top"], 100.0 * 55 / 1511, delta=0.3)
        self.assertAlmostEqual(got["bottom"], 100.0 * 58 / 1511, delta=0.3)
        ok, why = borders.plausible(got)
        self.assertTrue(ok, why)

    def test_white_border_widths_are_read(self):
        self.assert_border_read(self.COLOURS["white"])

    def test_pokemon_border_colours_are_read(self):
        for name in ("yellow", "green", "blue", "purple", "gray"):
            with self.subTest(colour=name):
                self.assert_border_read(self.COLOURS[name])

    def test_art_to_the_edge_without_a_plain_border_is_not_read(self):
        rng = np.random.default_rng(5)
        art = rng.integers(0, 256, size=(1512, 1080, 3), dtype=np.uint8)
        self.assertIsNone(borders.card_border_pcts(art))

    def test_the_plain_border_frame_replaces_a_bad_inner_line(self):
        for name in ("white", "purple"):
            with self.subTest(colour=name):
                warnings = []
                frame, measured, note = pipeline._centering_frame(
                    self.make_card(colour=self.COLOURS[name]),
                    {"left": 114.0, "right": 758.0, "top": 443.0, "bottom": 1239.0},
                    {}, {"confidence": {}}, None, np.array([32, 35, 40], np.float32),
                    None, 1512, warnings,
                )
                self.assertTrue(measured, note)
                self.assertAlmostEqual(frame["left"], 70.0, delta=3.0)
                self.assertAlmostEqual(frame["right"], 1050.0, delta=3.0)
                self.assertAlmostEqual(frame["top"], 55.0, delta=3.0)
                self.assertAlmostEqual(frame["bottom"], 1454.0, delta=3.0)


class PlausibleTest(unittest.TestCase):
    """A border reading is a real card, not a walk that ran into the print."""

    def test_an_even_border_is_accepted(self):
        ok, why = borders.plausible({"left": 3.26, "right": 3.26, "top": 2.33, "bottom": 2.33})
        self.assertTrue(ok, why)

    def test_a_cut_a_little_off_centre_is_accepted(self):
        # 53:47 on the sides and 48:52 top to bottom: a real cut.
        ok, why = borders.plausible({"left": 3.45, "right": 3.07, "top": 2.24, "bottom": 2.42})
        self.assertTrue(ok, why)

    def test_a_border_wider_than_any_card_is_refused(self):
        # 15 percent of a 63 mm card is 9.45 mm of border, which no card prints.
        ok, why = borders.plausible({"left": 15.0, "right": 15.0, "top": 3.0, "bottom": 3.0})
        self.assertFalse(ok)
        self.assertIn("wider than any card", why)

    def test_no_border_at_all_is_refused(self):
        ok, why = borders.plausible({"left": 0.05, "right": 3.0, "top": 2.3, "bottom": 2.3})
        self.assertFalse(ok)
        self.assertIn("too thin", why)

    def test_a_wild_split_is_refused(self):
        # 25:75 down a border that is even is the frame detector on the artwork.
        ok, why = borders.plausible({"left": 6.0, "right": 2.0, "top": 3.76, "bottom": 3.76})
        self.assertFalse(ok)
        self.assertIn("where the border is", why)

    def test_the_listed_width_is_the_judge(self):
        # 7.7 against 4.0 is a split a photo may show on its own terms, but the
        # printed border of this card is 5.25, so the walk has run into the print.
        reading = {"left": 7.7, "right": 4.0, "top": 3.76, "bottom": 3.76}
        ok_alone, why_alone = borders.plausible(reading)
        self.assertTrue(ok_alone, why_alone)
        listed = {"left": 5.25, "right": 5.25, "top": 3.76, "bottom": 3.76}
        ok, why = borders.plausible(reading, listed)
        self.assertFalse(ok)
        self.assertIn("where the border is 5.25", why)


class FrameTest(unittest.TestCase):
    """The listed percentages become the four lines the centering uses."""

    def test_percentages_become_lines(self):
        frame = borders.frame_from_pcts(
            {"left": 5.25, "right": 5.25, "top": 3.76, "bottom": 3.76}, RECT_W, RECT_H
        )
        self.assertAlmostEqual(frame["left"], 0.0525 * RECT_W, places=6)
        self.assertAlmostEqual(frame["right"], RECT_W - 0.0525 * RECT_W, places=6)
        self.assertAlmostEqual(frame["top"], 0.0376 * RECT_H, places=6)
        self.assertAlmostEqual(frame["bottom"], RECT_H - 0.0376 * RECT_H, places=6)

    def test_the_lines_read_back_as_the_same_percentages(self):
        pcts = {"left": 5.25, "right": 4.9, "top": 3.76, "bottom": 3.5}
        back = borders.measured_pcts(borders.frame_from_pcts(pcts, RECT_W, RECT_H), RECT_W, RECT_H)
        for name in borders.BORDER_FIELDS:
            self.assertAlmostEqual(back[name], pcts[name], places=6)

    def test_an_even_listed_border_reads_as_perfect_centering(self):
        frame = borders.frame_from_pcts(
            {"left": 3.26, "right": 3.26, "top": 2.33, "bottom": 2.33}, RECT_W, RECT_H
        )
        cent = scales.centering_measure(RECT_W, RECT_H, frame)
        self.assertEqual(cent["deviation_x"], 0.0)
        self.assertEqual(cent["deviation"], 0.0)
        self.assertEqual(scales.centering_grade(cent["deviation"], "bgs"), 10.0)

    def test_the_catalog_width_and_the_photo_split_are_fitted_together(self):
        # The photo reads a 10.8% total where the print is 10.5%, and its split
        # is 54:46. The fitted frame keeps the split and the listed total.
        fitted = borders.fit_frame(
            {"left": 5.25, "right": 5.25, "top": 3.76, "bottom": 3.76},
            {"left": 5.83, "right": 4.97, "top": 3.76, "bottom": 3.76},
            RECT_W, RECT_H,
        )
        pcts = fitted["fitted_pct"]
        self.assertAlmostEqual(pcts["left"] + pcts["right"], 10.5, places=2)
        self.assertGreater(pcts["left"], pcts["right"])
        self.assertAlmostEqual(fitted["scale"]["left_right"], 0.972, places=2)
        cent = scales.centering_measure(RECT_W, RECT_H, fitted["frame"])
        self.assertAlmostEqual(cent["left_pct"], 54.0, delta=0.6)


class ReferenceTest(unittest.TestCase):
    """The reference reports the listed border and where the frame goes."""

    def setUp(self):
        self.path = catalog()
        self.old = os.environ.get(borders.ENV)
        os.environ[borders.ENV] = self.path

    def tearDown(self):
        if self.old is None:
            os.environ.pop(borders.ENV, None)
        else:
            os.environ[borders.ENV] = self.old
        try:
            os.unlink(self.path)
        except OSError:
            pass

    def test_a_listed_card_reports_its_row_and_a_frame(self):
        frame = borders.frame_from_pcts(
            {"left": 5.4, "right": 5.4, "top": 3.8, "bottom": 3.8}, RECT_W, RECT_H
        )
        ref = borders.reference({"game": "magic", "set": "Alpha", "number": "68"},
                                "magic", "front", frame, RECT_W, RECT_H)
        self.assertTrue(ref["matched"])
        self.assertEqual(ref["number"], "68")
        self.assertAlmostEqual(ref["expected_pct"]["left"], 5.4)
        self.assertTrue(ref["flush"])
        self.assertAlmostEqual(ref["frame"]["left"], 0.054 * RECT_W, places=4)
        self.assertAlmostEqual(ref["frame"]["top"], 0.038 * RECT_H, places=4)

    def test_a_photo_far_from_the_print_says_so(self):
        wide = borders.frame_from_pcts(
            {"left": 9.0, "right": 9.0, "top": 6.0, "bottom": 6.0}, RECT_W, RECT_H
        )
        ref = borders.reference({"game": "magic", "set": "Alpha", "number": "68"},
                                "magic", "front", wide, RECT_W, RECT_H)
        self.assertFalse(ref["flush"])
        self.assertGreater(ref["max_delta_pct"], ref["tolerance_pct"])

    def test_an_unlisted_card_has_no_reference(self):
        frame = borders.frame_from_pcts(
            {"left": 5.4, "right": 5.4, "top": 3.8, "bottom": 3.8}, RECT_W, RECT_H
        )
        self.assertIsNone(borders.reference({"game": "sports", "set": "Nowhere", "number": "1"},
                                            "sports", "front", frame, RECT_W, RECT_H))


class CenteringAlwaysCountsTest(unittest.TestCase):
    """An unsure outline must not remove centering from the grade."""

    def metrics(self):
        return {
            "corners": {name: {"severity": 0.0} for name in ("tl", "tr", "bl", "br")},
            "edges": {name: {"severity": 0.0} for name in ("top", "right", "bottom", "left")},
            "surface": {"severity": 0.0, "count": 0, "area_pct": 0.0},
        }

    def test_a_frame_from_the_listed_border_still_grades_centering(self):
        frame = borders.frame_from_pcts(
            {"left": 3.26, "right": 3.26, "top": 2.33, "bottom": 2.33}, RECT_W, RECT_H
        )
        side = scales.grade_side({"w": RECT_W, "h": RECT_H}, frame, self.metrics(),
                                 "bgs", centering_ok=False)
        self.assertEqual(side["subgrades"]["centering"], 10.0)
        self.assertFalse(side["centering"]["measured"])
        self.assertEqual(side["centering"]["frame_source"], "listed border")

    def test_the_api_keeps_centering_when_the_photo_gave_no_border(self):
        from grader import pipeline

        frame = borders.frame_from_pcts(
            {"left": 4.6, "right": 1.9, "top": 2.33, "bottom": 2.33}, RECT_W, RECT_H
        )
        result = pipeline.grade_request({"scale": "bgs", "sides": {"front": {
            "rect": {"w": RECT_W, "h": RECT_H},
            "frame": frame,
            "metrics": self.metrics(),
            "measurable": False,
            "centering_measured": False,
        }}})
        front = result["sides"]["front"]
        self.assertIsNotNone(front["subgrades"]["centering"])
        self.assertLess(front["subgrades"]["centering"], 10.0)
        self.assertEqual(front["centering"]["frame_source"], "listed border")
        text = "\n".join(result["summary"])
        self.assertIn("Centering L/R", text)
        self.assertNotIn("Centering not measured", text)

    def test_an_off_centre_listed_frame_is_scored_not_dropped(self):
        frame = borders.frame_from_pcts(
            {"left": 4.6, "right": 1.9, "top": 2.33, "bottom": 2.33}, RECT_W, RECT_H
        )
        side = scales.grade_side({"w": RECT_W, "h": RECT_H}, frame, self.metrics(),
                                 "bgs", centering_ok=False)
        self.assertIsNotNone(side["subgrades"]["centering"])
        self.assertLess(side["subgrades"]["centering"], 10.0)


if __name__ == "__main__":
    unittest.main()
