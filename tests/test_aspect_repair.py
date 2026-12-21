"""A card outline is finished from the card's own proportion.

A card edge is not always visible: a white border on a white page, a shadow along
one side, a sleeve. The sides the photo shows keep their measured place; the
sides it does not are completed from the 2.5 x 3.5 proportion - and the repair
refuses when that would mean moving a side absurdly, because then the outline is
wrong in some way the ratio cannot know about.
"""

from __future__ import annotations

import unittest

import numpy as np

from grader import detect, geometry, imaging
from tests import synth

CARD_PX = 900
BORDERS = (60, 90, 46, 46)


def photo():
    img, _ = synth.make_card(width=CARD_PX, borders=BORDERS)
    quad = synth.rotated_quad(600, 780, CARD_PX, int(CARD_PX * 1.4), 1.5, 1.0, 0.01)
    raw = synth.capture(synth.compose(img, (1200, 1560), quad), quality=90)
    return raw, geometry.order_quad(quad)


class TestAspectRepair(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw, cls.truth = photo()
        cls.rgb = imaging.decode_image(cls.raw)

    def repair(self, quad):
        return detect.repair_card_aspect(self.rgb, quad)

    def dropped(self, px: float):
        quad = np.asarray(self.truth, dtype=np.float64).copy()
        quad[2, 1] += px
        quad[3, 1] += px
        return self.repair(quad)

    def test_a_good_outline_is_left_alone(self):
        fixed, info = self.dropped(0)
        self.assertFalse(info["adjusted"])
        self.assertFalse(info["repaired"])
        self.assertLess(float(np.abs(fixed - self.truth).max()), 0.5)

    def test_a_sloppy_side_is_snapped_back_onto_its_edge(self):
        fixed, info = self.dropped(20)
        self.assertFalse(info["repaired"], "the photo still shows this edge")
        self.assertTrue(info["adjusted"])
        self.assertLess(float(np.abs(fixed - self.truth).max()), 1.5)

    def test_a_missing_side_is_completed_from_the_proportion(self):
        fixed, info = self.dropped(40)
        self.assertTrue(info["repaired"])
        self.assertEqual(info["inferred"], ["bottom"])
        self.assertAlmostEqual(info["aspect_after"], geometry.CARD_ASPECT, delta=0.01)
        # the synthetic card is a hair over 1.4 in its own photo, so the repaired
        # bottom lands within a percent of the drawn one, not on it
        self.assertLess(abs(float(fixed[2, 1]) - float(self.truth[2, 1])), 14.0)
        self.assertLess(abs(float(fixed[3, 1]) - float(self.truth[3, 1])), 14.0)

    def test_an_outline_with_no_anchor_is_not_invented(self):
        centre = self.truth.mean(axis=0)
        delta = self.truth - centre
        length = np.linalg.norm(delta, axis=1, keepdims=True)
        loose = centre + delta * ((length + 70.0) / length)
        fixed, info = self.repair(loose)
        self.assertFalse(info["repaired"])
        self.assertLess(float(np.abs(fixed - loose).max()), 1.0)

    def test_one_wild_side_is_finished_from_the_other_three(self):
        bad = np.asarray(self.truth, dtype=np.float64).copy()
        bad[2, 1] += 380.0
        bad[3, 1] += 380.0
        fixed, info = self.repair(bad)
        self.assertTrue(info["repaired"], "three real sides pin the fourth")
        self.assertEqual(info["inferred"], ["bottom"])
        self.assertAlmostEqual(info["aspect_after"], geometry.CARD_ASPECT, delta=0.01)
        self.assertLess(float(np.abs(fixed - self.truth).max()), 14.0)

    def test_two_wild_sides_are_not_solved_by_one_ratio(self):
        bad = np.asarray(self.truth, dtype=np.float64).copy()
        bad[2, 1] += 380.0
        bad[3, 1] += 380.0
        bad[0, 1] += 380.0
        bad[1, 1] += 380.0
        fixed, info = self.repair(bad)
        self.assertFalse(info["repaired"], "the ratio cannot say which side moved")
        self.assertLess(float(np.abs(fixed - bad).max()), 2.0)


if __name__ == "__main__":
    unittest.main()
