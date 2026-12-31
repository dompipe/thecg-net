"""Centering measured against borders drawn by hand, in pixels.

A card is drawn with known border widths, laid on a bed of a known colour and put
through the same call the site makes. Nothing here is a photo, so the grader has
nowhere to hide: the drawn penalty is known to 0.01 and any difference is its own.

The tolerance is the instrument's own resolution, one pixel of the source card.
Moving one border edge by one source pixel moves the split penalty by
100 * other / (left + right)^2 points:

* 900 px wide card, 60/46 px borders: one pixel moves the penalty up to about
  0.55 points, so 0.6 points is one pixel.
* 571 px wide card, 20/18 px borders (the smallest real sample): one pixel
  moves the penalty up to about 1.4 points, so 1.5 points is one pixel.

A card whose border is the same colour as the bed has no edge in the picture. The
honest answer there is "centering not measured", and that is what these tests
require, not a number invented from a guessed outline.
"""

from __future__ import annotations

import unittest

import numpy as np

from grader import pipeline
from tests import synth
from tools import border_truth as truth

DARK_BORDER = truth.DARK_BORDER
DARK_BED = truth.DARK_BED
LIGHT_BED = truth.LIGHT_BED


def analyse(borders, bed, border_colour=None, width: int = 900) -> dict:
    card, info = synth.make_card(width=width, borders=borders, border_colour=border_colour)
    quad = synth.rotated_quad(700, 920, width, info["height"], angle_deg=1.5, perspective=0.01)
    photo = synth.compose(card, (1400, 1840), quad, mat=bed)
    return pipeline.analyse_photo(synth.capture(photo, quality=90), side="front", game="pokemon")


class KnownBorderTest(unittest.TestCase):
    def check(self, borders, bed, border_colour=None, width=900, penalty=0.6, side=1.0):
        found = analyse(borders, bed, border_colour, width)
        height = int(round(width * 1.4))
        want = truth.drawn(borders, width, height)
        got = truth.read(found)
        self.assertTrue(found.get("centering_measured", True), found.get("centering_note"))
        for name in ("left", "right", "top", "bottom"):
            self.assertAlmostEqual(got[name], want[name], delta=side,
                                   msg="%s border: drawn %.2f%%, read %.2f%%"
                                       % (name, want[name], got[name]))
        self.assertAlmostEqual(got["penalty"], want["penalty"], delta=penalty,
                               msg="penalty: drawn %.2f, read %.2f" % (want["penalty"], got["penalty"]))
        return found, got

    def test_a_card_with_drawn_borders_is_measured_as_drawn(self):
        for borders in ((60, 60, 46, 46), (60, 90, 46, 46), (90, 60, 46, 46), (60, 60, 90, 46)):
            with self.subTest(borders=borders):
                self.check(borders, synth.MAT)

    def test_an_even_card_reads_as_centred_and_nothing_else_does(self):
        _, even = self.check((60, 60, 46, 46), synth.MAT, penalty=0.6)
        _, off = self.check((60, 90, 46, 46), synth.MAT, penalty=0.6)
        self.assertLess(even["penalty"], off["penalty"])
        self.assertGreater(off["penalty"], 9.0)

    def test_a_dark_border_on_a_dark_bed_refuses_to_score_centering(self):
        found = analyse((60, 60, 46, 46), DARK_BED, DARK_BORDER)
        self.assertFalse(found["centering_measured"])
        self.assertTrue(found["centering_note"])
        self.assertNotIn("centering", found["metrics"])

    def test_a_light_border_on_a_light_bed_refuses_to_score_centering(self):
        found = analyse((60, 90, 46, 46), LIGHT_BED, synth.BORDER)
        self.assertFalse(found["centering_measured"])
        self.assertTrue(found["centering_note"])

    def test_a_contrasting_bed_is_still_measured(self):
        found, got = self.check((60, 90, 46, 46), synth.MAT, penalty=0.6)
        self.assertTrue(found["centering_measured"])


class SmallSampleTest(unittest.TestCase):
    """The smallest real sample: 571 px wide, a 20 px border."""

    def test_a_narrow_border_at_sample_size_is_measured_as_drawn(self):
        found = analyse((20, 20, 18, 18), synth.MAT, None, 571)
        want = truth.drawn((20, 20, 18, 18), 571, int(round(571 * 1.4)))
        got = truth.read(found)
        self.assertTrue(found.get("centering_measured", True), found.get("centering_note"))
        for name in ("left", "right", "top", "bottom"):
            self.assertAlmostEqual(got[name], want[name], delta=0.6,
                                   msg="%s border: drawn %.2f%%, read %.2f%%"
                                       % (name, want[name], got[name]))
        self.assertAlmostEqual(got["penalty"], want["penalty"], delta=1.5,
                               msg="penalty: drawn %.2f, read %.2f" % (want["penalty"], got["penalty"]))


class SubPixelTest(unittest.TestCase):
    """The reading must not move when the card moves by a fraction of a pixel."""

    def test_a_quarter_pixel_shift_moves_the_answer_by_less(self):
        values = []
        for shift in (0.0, 0.25, 0.5):
            card, info = synth.make_card(width=900, borders=(60, 60, 46, 46))
            quad = truth.synth.rotated_quad(700 + shift, 920 + shift, 900, info["height"])
            photo = synth.compose(card, (1400, 1840), quad, mat=synth.MAT)
            found = pipeline.analyse_photo(synth.capture(photo, quality=90), side="front",
                                           game="pokemon")
            got = truth.read(found)
            values.append((got["left"], got["right"]))
        widths = [abs(left - right) for left, right in values]
        self.assertLess(max(widths), 1.0,
                        "left and right must stay equal when the card shifts: %s" % (values,))


if __name__ == "__main__":
    unittest.main()
