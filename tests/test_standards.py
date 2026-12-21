"""The centering tables must match what PSA and Beckett publish."""

from __future__ import annotations

import unittest

from grader import scales, standards


class TestPublishedCentering(unittest.TestCase):
    def test_ratios_convert_to_points_off_centre(self):
        self.assertAlmostEqual(standards.ratio_to_points("55/45"), 5.0)
        self.assertAlmostEqual(standards.ratio_to_points("75/25"), 25.0)
        self.assertAlmostEqual(standards.ratio_to_points("50/50"), 0.0)
        self.assertAlmostEqual(standards.ratio_to_points("90/10"), 40.0)

    def test_psa_front(self):
        # 10 = 55/45, 9 = 60/40, 8 = 65/35, 7 = 70/30, 6 = 80/20
        self.assertEqual(scales.centering_grade(5.0, "psa"), 10.0)
        self.assertEqual(scales.centering_grade(5.5, "psa"), 9.0)
        self.assertEqual(scales.centering_grade(10.0, "psa"), 9.0)
        self.assertEqual(scales.centering_grade(15.0, "psa"), 8.0)
        self.assertEqual(scales.centering_grade(20.0, "psa"), 7.0)
        self.assertEqual(scales.centering_grade(30.0, "psa"), 6.0)

    def test_psa_back_is_much_looser(self):
        # a 10 may be 75/25 on the reverse: 25 points, against 5 on the front
        self.assertEqual(scales.centering_grade(25.0, "psa", side="back"), 10.0)
        self.assertEqual(scales.centering_grade(25.5, "psa", side="back"), 9.0)
        self.assertEqual(scales.centering_grade(25.0, "psa", side="front"), 6.0)

    def test_bgs_front(self):
        # 10 = 52/48, 9.5 = 55/45, 8 = 60/40, 7 = 65/35, 6 = 70/30
        self.assertEqual(scales.centering_grade(0.0, "bgs"), 10.0)
        self.assertEqual(scales.centering_grade(2.0, "bgs"), 10.0)
        self.assertEqual(scales.centering_grade(2.5, "bgs"), 9.5)
        self.assertEqual(scales.centering_grade(5.0, "bgs"), 9.5)
        self.assertEqual(scales.centering_grade(6.0, "bgs"), 8.0)
        self.assertEqual(scales.centering_grade(10.0, "bgs"), 8.0)
        self.assertEqual(scales.centering_grade(15.0, "bgs"), 7.0)
        self.assertEqual(scales.centering_grade(20.0, "bgs"), 6.0)

    def test_bgs_back(self):
        # 10 allows 55/45 on the reverse, 9.5 allows 60/40, 9 allows 70/30
        self.assertEqual(scales.centering_grade(5.0, "bgs", side="back"), 10.0)
        self.assertEqual(scales.centering_grade(6.0, "bgs", side="back"), 9.5)
        self.assertEqual(scales.centering_grade(10.0, "bgs", side="back"), 9.5)
        self.assertEqual(scales.centering_grade(12.0, "bgs", side="back"), 9.0)
        self.assertEqual(scales.centering_grade(25.0, "bgs", side="back"), 8.0)

    def test_published_strings_are_the_source_of_truth(self):
        psa = dict((grade, (front, back)) for grade, front, back in standards.PUBLISHED_CENTERING["psa"])
        bgs = dict((grade, (front, back)) for grade, front, back in standards.PUBLISHED_CENTERING["bgs"])
        self.assertEqual(psa[10.0], ("55/45", "75/25"))
        self.assertEqual(psa[9.0], ("60/40", "90/10"))
        self.assertEqual(psa[6.0], ("80/20", "90/10"))
        self.assertEqual(psa[1.0], (None, None))
        self.assertEqual(bgs[10.0], ("52/48", "55/45"))
        self.assertEqual(bgs[9.5], ("55/45", "60/40"))
        self.assertEqual(bgs[9.0], ("55/45", "70/30"))
        self.assertEqual(bgs[8.0], ("60/40", "80/20"))

    def test_one_shared_tolerance_keeps_the_better_grade(self):
        # PSA prints 85/15 for both 5 and 4, and 90/10 for both 3 and 2
        self.assertEqual(scales.centering_grade(35.0, "psa"), 5.0)
        self.assertEqual(scales.centering_grade(40.0, "psa"), 3.0)
        self.assertEqual(scales.centering_grade(100.0, "psa"), 1.0)

    def test_bgs_front_ten_threshold_is_52_48(self):
        self.assertAlmostEqual(standards.ratio_to_points("52/48"), 2.0)
        self.assertEqual(scales.centering_grade(2.0, "bgs"), 10.0)
        self.assertEqual(scales.centering_grade(2.1, "bgs"), 9.5)

    def test_tables_are_monotonic(self):
        for scale in ("psa", "bgs"):
            for side in ("front", "back"):
                bands = standards.CENTERING[scale][side]
                limits = [limit for limit, _ in bands]
                grades = [grade for _, grade in bands]
                self.assertEqual(limits, sorted(limits), (scale, side))
                self.assertEqual(grades, sorted(grades, reverse=True), (scale, side))

    def test_profile_still_overrides_published(self):
        profile = {"version": 1, "centering": {"bgs": [[8.0, 10.0], [100.0, 8.0]]}}
        self.assertEqual(scales.centering_grade(7.0, "bgs", profile), 10.0)
        self.assertEqual(scales.centering_grade(7.0, "bgs"), 8.0)

    def test_sources_are_recorded(self):
        for scale in ("psa", "bgs"):
            self.assertIn("http", standards.SOURCES[scale]["standards"])
        self.assertTrue(standards.EVIDENCE_DATE)


if __name__ == "__main__":
    unittest.main()
