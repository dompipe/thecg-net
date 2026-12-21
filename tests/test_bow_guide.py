"""Bow guide: a curved trace of the outer edge and of the printed inner border."""

from __future__ import annotations

import unittest

import numpy as np

from grader import detect

MAT = (20, 200, 30)


def bowed_card(bow: float, w: int = 540, h: int = 756) -> np.ndarray:
    """A card whose printed border sags by ``bow`` px in the middle of each side."""
    img = np.full((h, w, 3), (26, 30, 44), np.uint8)
    ys = np.arange(h, dtype=np.float32)[:, None] / (h - 1)
    xs = np.arange(w, dtype=np.float32)[None, :]
    sag = bow * 4.0 * ys * (1.0 - ys)
    left = 58.0 + sag
    right = (w - 1) - 58.0 - sag
    inside = (xs >= left) & (xs <= right) & (ys * (h - 1) >= 70) & (ys * (h - 1) <= h - 71)
    img[inside] = (240, 240, 244)
    return img


def intruded_card(bow: float, w: int = 540, h: int = 756) -> np.ndarray:
    """A plain card face with the mat eating ``bow`` px into the middle of a side."""
    img = np.full((h, w, 3), 246, np.uint8)
    ys = np.arange(h, dtype=np.float32)[:, None] / (h - 1)
    depth = bow * 4.0 * ys * (1.0 - ys)
    xs = np.arange(w, dtype=np.float32)[None, :]
    img[xs < depth] = MAT
    return img


class TestBowGuide(unittest.TestCase):
    def test_flat_card_reports_no_bow(self):
        card = bowed_card(0.0)
        frame = detect.suggest_inner_frame(card)
        bow = detect.bow_profile(card, frame, MAT, 1.0)
        self.assertTrue(bow["inner"]["left"]["found"])
        self.assertLess(bow["inner"]["left"]["bow_px"], 1.5)
        self.assertIsNone(bow["note"])

    def test_bowed_inner_border_is_traced(self):
        card = bowed_card(12.0)
        frame = detect.suggest_inner_frame(card)
        bow = detect.bow_profile(card, frame, MAT, 1.0)
        side = bow["inner"]["left"]
        self.assertTrue(side["found"])
        self.assertAlmostEqual(side["bow_px"], 12.0, delta=2.0)
        self.assertGreaterEqual(len(side["points"]), 5)
        # the traced curve sags towards the card centre in the middle of the side
        mid = min(side["points"], key=lambda p: abs(p[1] - 0.5 * 755))
        self.assertGreater(mid[0], side["points"][0][0] + 6.0)
        self.assertIn("bowed", bow["note"])

    def test_average_frame_sits_on_the_curved_border_mean(self):
        card = bowed_card(12.0)
        raw = detect.suggest_inner_frame(card)
        bow = detect.bow_profile(card, raw, MAT, 1.0)
        frame = detect.average_frame(raw, bow, 540, 756)
        curve = [point[0] for point in bow["inner"]["left"]["points"]]
        self.assertAlmostEqual(frame["left"], float(np.mean(curve)), delta=1.5)
        # a straight border of the same width sits at 58 px plus two thirds of the bow
        self.assertAlmostEqual(frame["left"], 66.0, delta=1.5)
        self.assertLess(abs(frame["left"] - 66.0), abs(raw["left"] - 66.0))
        self.assertLess(frame["shift"]["left"], 0.0)

    def test_average_frame_leaves_a_flat_border_alone(self):
        card = bowed_card(0.0)
        raw = detect.suggest_inner_frame(card)
        bow = detect.bow_profile(card, raw, MAT, 1.0)
        frame = detect.average_frame(raw, bow, 540, 756)
        for side in ("left", "right", "top", "bottom"):
            self.assertAlmostEqual(frame[side], raw[side], delta=0.5)
        self.assertEqual(frame["shift"], {})
        self.assertEqual(frame["confidence"], raw["confidence"])

    def test_background_intrusion_is_traced_as_the_outer_edge(self):
        card = intruded_card(12.0)
        frame = detect.suggest_inner_frame(card)
        bow = detect.bow_profile(card, frame, MAT, 1.0)
        side = bow["outer"]["left"]
        self.assertTrue(side["found"])
        self.assertAlmostEqual(side["bow_px"], 12.0, delta=2.5)
        self.assertGreater(side["points"][8][0], side["points"][0][0] + 6.0)
        self.assertGreaterEqual(bow["worst"]["bow_pct"], detect.BOW_WARN_PCT)


if __name__ == "__main__":
    unittest.main()
