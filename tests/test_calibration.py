"""Tests for the BGS-anchored calibration profile."""

from __future__ import annotations

import json
import os
import tempfile
import unittest

from grader import calibration, scales
from tools import calibrate


def side_metrics(corner=0.0, edge=0.0, surface=0.0):
    corners = {k: {"severity": corner, "damage_pct": 0.0} for k in ("tl", "tr", "bl", "br")}
    edges = {k: {"severity": edge, "damage_pct": 0.0} for k in ("top", "right", "bottom", "left")}
    return {"corners": corners, "edges": edges, "surface": {"severity": surface, "count": 0}}


class TestFit(unittest.TestCase):
    def test_tens_become_the_zero_point(self):
        samples = [(10.0, 0.4), (10.0, 0.6), (10.0, 0.8)]
        samples += [(9.5, 2.0)] * 3 + [(9.0, 4.5)] * 3
        bands, zero, _ = calibrate.fit_metric(samples)
        self.assertAlmostEqual(zero, 0.76, places=2)
        self.assertEqual(calibration.wear_grade(0.8, bands, zero), 10.0)
        self.assertLess(calibration.wear_grade(2.0, bands, zero), 10.0)
        self.assertLess(
            calibration.wear_grade(4.5, bands, zero),
            calibration.wear_grade(2.0, bands, zero),
        )

    def test_bands_are_monotonic_even_when_the_data_is_not(self):
        # 8.0 measures cleaner than 9.0 here; the fit must not reward that
        samples = [(10.0, 0.2)] * 3 + [(9.0, 5.0)] * 3 + [(8.0, 1.0)] * 3
        bands, zero, _ = calibrate.fit_metric(samples)
        grades = [g for _, g in bands]
        values = [u for u, _ in bands]
        self.assertEqual(values, sorted(values))
        self.assertLessEqual(calibration.wear_grade(5.0, bands, zero), 9.0)

    def test_missing_rungs_are_interpolated(self):
        samples = [(10.0, 0.1)] * 3 + [(7.0, 9.0)] * 3
        bands, zero, _ = calibrate.fit_metric(samples)
        self.assertEqual(calibration.wear_grade(0.1, bands, zero), 10.0)
        mid = calibration.wear_grade(4.5, bands, zero)
        self.assertTrue(9.9 > mid > 6.9, mid)

    def test_no_samples_means_no_fit(self):
        self.assertIsNone(calibrate.fit_metric([]))


class TestProfile(unittest.TestCase):
    def profile(self):
        bands, zero, _ = calibrate.fit_metric(
            [(10.0, 1.2)] * 3 + [(9.5, 3.0)] * 3 + [(9.0, 5.0)] * 3 + [(8.0, 9.0)] * 3
        )
        return {
            "version": 1,
            "created": "2026-10-24T00:00:00+00:00",
            "scale": "bgs",
            "wear": {"corners": {"zero": zero, "bands": [[u, g] for u, g in bands]}},
            "centering": {"bgs": [[5.0, 10.0], [10.0, 9.5], [100.0, 8.0]]},
        }

    def test_profile_raises_a_clean_card_to_ten(self):
        rect = {"w": 1080, "h": 1512}
        frame = {"left": 60, "right": 1020, "top": 60, "bottom": 1450}
        plain = scales.grade_side(rect, frame, side_metrics(corner=1.5))
        fitted = scales.grade_side(rect, frame, side_metrics(corner=1.5), profile=self.profile())
        self.assertLess(plain["subgrades"]["corners"], 10.0)
        self.assertEqual(fitted["subgrades"]["corners"], 10.0)

    def test_profile_keeps_wear_graded_low(self):
        fitted = scales.grade_side(
            {"w": 1080, "h": 1512},
            {"left": 60, "right": 1020, "top": 60, "bottom": 1450},
            side_metrics(corner=7.0),
            profile=self.profile(),
        )
        self.assertLessEqual(fitted["subgrades"]["corners"], 8.5)
        self.assertLess(fitted["subgrades"]["corners"], 10.0)

    def test_centering_bands_come_from_the_profile(self):
        self.assertEqual(scales.centering_grade(4.0, "bgs", self.profile()), 10.0)
        self.assertEqual(scales.centering_grade(9.0, "bgs", self.profile()), 9.5)
        self.assertEqual(scales.centering_grade(20.0, "bgs", self.profile()), 8.0)
        # without the profile the published BGS table applies: 4 points is 9.5
        self.assertEqual(scales.centering_grade(4.0, "bgs"), 9.5)

    def test_load_rejects_unknown_shapes(self):
        with tempfile.TemporaryDirectory() as tmp:
            good = os.path.join(tmp, "a.json")
            with open(good, "w", encoding="utf-8") as fh:
                json.dump(self.profile(), fh)
            self.assertIsNotNone(calibration.load(good))

            bad = os.path.join(tmp, "b.json")
            with open(bad, "w", encoding="utf-8") as fh:
                json.dump({"version": 99}, fh)
            self.assertIsNone(calibration.load(bad))
            self.assertIsNone(calibration.load(os.path.join(tmp, "missing.json")))


if __name__ == "__main__":
    unittest.main()
