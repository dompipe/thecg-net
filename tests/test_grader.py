"""Tests for the card grader.

Run from the project root:

    python3 -m unittest discover -s tests -t . -v

Every fixture is synthetic, so the expected geometry and damage are known to the
pixel; nothing here depends on a camera, a network or a card database.
"""

from __future__ import annotations

import base64
import io
import os
import tempfile
import unittest

import numpy as np
from PIL import Image

from grader import accounts, agreements, defects, detect, geometry, imaging, pictures, pipeline, scales, usage
from tests import synth


def make_photo(card, angle=2.5, perspective=0.02, canvas=(1200, 1560)):
    h, w = card.shape[:2]
    quad = synth.rotated_quad(canvas[0] / 2, canvas[1] / 2, w, h, angle, 1.0, perspective)
    return synth.compose(card, canvas, quad), quad


class TestImaging(unittest.TestCase):
    def test_box_blur_matches_naive_mean(self):
        rng = np.random.default_rng(3)
        a = rng.random((13, 17)).astype(np.float32)
        for radius in (1, 2, 4):
            padded = np.pad(a, radius, mode="edge")
            expected = np.zeros_like(a)
            for y in range(a.shape[0]):
                for x in range(a.shape[1]):
                    expected[y, x] = padded[y : y + 2 * radius + 1, x : x + 2 * radius + 1].mean()
            got = imaging.box_blur(a, radius)
            self.assertLess(float(np.abs(got - expected).max()), 1e-4)

    def test_box_blur_handles_1d(self):
        a = np.array([0, 0, 0, 9, 0, 0, 0], dtype=np.float32)
        out = imaging.box_blur(a, 1)
        self.assertEqual(out.shape, a.shape)
        self.assertAlmostEqual(float(out[3]), 3.0, places=5)

    def test_box_blur_tiled_path_matches_true_mean(self):
        # 2.6 MP crosses the tiled branch; check edges and all tile seams.
        rng = np.random.default_rng(7)
        a = (rng.random((1300, 2000)) * 255.0).astype(np.float32)
        r = 3
        got = imaging.box_blur(a, r)
        padded = np.pad(a.astype(np.float64), r, mode="edge")
        for y, x in ((0, 0), (0, 511), (0, 512), (511, 511), (512, 512),
                     (1023, 1535), (1024, 1999), (1299, 1999)):
            expected = padded[y : y + 2 * r + 1, x : x + 2 * r + 1].mean()
            self.assertAlmostEqual(float(got[y, x]), float(expected), delta=0.01)

    def test_surface_relief_leaves_float_input_unchanged(self):
        rgb = np.empty((64, 48, 3), dtype=np.float32)
        rgb[..., 0] = 200.0
        rgb[..., 1] = 150.0
        rgb[..., 2] = 100.0
        before = rgb.copy()
        out = pipeline._surface_relief(rgb)
        self.assertTrue(np.array_equal(rgb, before))
        self.assertEqual(out.shape, rgb.shape)
        self.assertEqual(out.dtype, np.uint8)

    def test_label_mask_separates_objects(self):
        mask = np.zeros((20, 20), bool)
        mask[2:6, 2:6] = True
        mask[10:18, 12:19] = True
        labels, stats = imaging.label_mask(mask)
        self.assertEqual(len(stats), 2)
        self.assertEqual(sorted(s["area"] for s in stats), [16, 56])

    def test_label_mask_keeps_diagonal_line_together(self):
        mask = np.zeros((20, 20), bool)
        for i in range(15):
            mask[i, i] = True
        _, stats = imaging.label_mask(mask)
        self.assertEqual(len(stats), 1)

    def test_phone_resolution_photo_is_not_resampled(self):
        arr = np.full((3024, 4032, 3), 40, np.uint8)
        buf = io.BytesIO()
        Image.fromarray(arr, "RGB").save(buf, format="PNG")
        out = imaging.decode_image(buf.getvalue())
        self.assertEqual(out.shape[:2], (3024, 4032))


class TestGeometry(unittest.TestCase):
    def test_order_quad_starts_top_left(self):
        pts = [[90, 80], [10, 12], [95, 15], [12, 85]]
        q = geometry.order_quad(pts)
        self.assertEqual(q[0].tolist(), [10, 12])
        self.assertEqual(q[1].tolist(), [95, 15])
        self.assertEqual(q[2].tolist(), [90, 80])
        self.assertEqual(q[3].tolist(), [12, 85])

    def test_homography_maps_corners_exactly(self):
        src = [[0, 0], [100, 0], [100, 140], [0, 140]]
        dst = [[20, 30], [180, 22], [190, 260], [12, 250]]
        m = geometry.homography(src, dst)
        for (x, y), (u, v) in zip(src, dst):
            p = m @ np.array([x, y, 1.0])
            self.assertAlmostEqual(p[0] / p[2], u, places=6)
            self.assertAlmostEqual(p[1] / p[2], v, places=6)

    def test_rectified_scale_uses_card_width(self):
        quad = np.array([[0, 0], [900, 0], [900, 1260], [0, 1260]], float)
        self.assertAlmostEqual(geometry.rectified_scale(quad, 1080), 900 / 1080, places=6)


class TestDetection(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.card, cls.truth = synth.make_card()
        cls.photo, cls.quad = make_photo(cls.card)

    def test_outline_accuracy(self):
        found = detect.detect_card_outline(self.photo)
        err = np.linalg.norm(found["bevel_quad"] - self.quad, axis=1)
        self.assertLess(float(err.max()), 3.0)
        self.assertGreater(
            geometry.polygon_area(found["quad"]), geometry.polygon_area(found["bevel_quad"])
        )
        self.assertGreaterEqual(found["boundary_margin_px"], 5.0)
        self.assertGreater(found["boundary_margin_px"], 7.0)
        self.assertGreater(found["confidence"], 0.6)
        self.assertLess(found["aspect_error"], 0.12)


    def test_highlighted_band_recovers_near_end_to_end_edges(self):
        centre = self.quad.mean(axis=0)
        inward = (centre - self.quad) / np.linalg.norm(centre - self.quad, axis=1)[:, None]
        proposed = self.quad + 12.0 * inward
        refined = detect.refine_outline_in_band(self.photo, proposed)
        error = np.linalg.norm(refined - self.quad, axis=1)
        self.assertLess(float(error.max()), 3.0)

    def test_expand_quad_outward_offsets_every_side_by_requested_margin(self):
        quad = np.array([[20, 30], [220, 30], [220, 310], [20, 310]], dtype=float)
        expanded = detect.expand_quad_outward(quad, 3.0)
        self.assertTrue(np.allclose(expanded, [[17, 27], [223, 27], [223, 313], [17, 313]]))

    def test_expand_quad_outward_only_moves_supported_sides(self):
        quad = np.array([[20, 30], [220, 30], [220, 310], [20, 310]], dtype=float)
        expanded = detect.expand_quad_outward(quad, 10.0, sides=("top", "left"))
        self.assertTrue(np.allclose(expanded, [[10, 20], [220, 20], [220, 310], [10, 310]]))

    def test_expand_quad_outward_rejects_more_than_thirty_pixels(self):
        quad = np.array([[20, 30], [220, 30], [220, 310], [20, 310]], dtype=float)
        with self.assertRaises(ValueError):
            detect.expand_quad_outward(quad, 30.1)

    def test_constructive_band_uses_long_edges_and_finds_corner_break(self):
        h, w = 420, 320
        card = np.full((h, w, 3), 238.0, dtype=np.float32)
        # Card surface outside the candidate edge strip provides one clean long edge.
        card[50:370, 50:270] = 55.0
        # Move the proposed top-left corner inward; the highlighted band still
        # contains the true horizontal and vertical edge segments.
        proposed = np.array([[66, 66], [254, 66], [254, 354], [66, 354]], dtype=float)
        refined = detect.refine_outline_in_band(card.astype(np.uint8), proposed)
        expected = np.array([[50, 50], [270, 50], [270, 370], [50, 370]], dtype=float)
        self.assertLess(float(np.linalg.norm(refined[0] - expected[0])), 2.0)
        self.assertLess(float(np.linalg.norm(refined[1] - expected[1])), 2.0)
        self.assertLess(float(np.linalg.norm(refined[2] - expected[2])), 2.0)
        self.assertLess(float(np.linalg.norm(refined[3] - expected[3])), 2.0)

    def test_manual_outline_detects_chromatic_boundary_inside_highlight_band(self):
        h, w = 420, 320
        photo = np.full((h, w, 3), 100, dtype=np.uint8)
        # Equal luminance, sharply different RGB: a luma-only edge detector
        # cannot reliably distinguish this card boundary from the grey mat.
        photo[50:370, 50:270] = (0, 170, 0)
        proposed = np.array([[66, 66], [254, 66], [254, 354], [66, 354]], dtype=float)
        refined = detect.refine_outline_in_band(photo, proposed)
        expected = np.array([[50, 50], [270, 50], [270, 370], [50, 370]], dtype=float)
        self.assertLess(float(np.linalg.norm(refined - expected, axis=1).max()), 2.0)

    def test_inner_frame_suggestion(self):
        res = pipeline.analyse_photo(synth.encode(self.photo, 96), "front")
        left, right, top, bottom = self.truth["borders"]
        w = self.truth["width"]
        scale = res["rect"]["w"] / w
        expected = {
            "left": left * scale,
            "right": res["rect"]["w"] - right * scale,
            "top": top * scale,
            "bottom": res["rect"]["h"] - bottom * scale,
        }
        for key, value in expected.items():
            self.assertAlmostEqual(res["frame"][key], value, delta=4.0, msg=key)
        self.assertGreater(min(res["frame"]["confidence"].values()), 0.5)

    def test_rotation_recovers_edges_beyond_twenty_pixel_search(self):
        photo = np.full((453, 341, 3), 90, dtype=np.uint8)
        actual = np.array([[17, 12], [322, 16], [321, 434], [28, 440]], float)
        card = np.full((422, 300, 3), 235, dtype=np.uint8)
        photo = synth.compose(card, (341, 453), actual)
        proposed = np.array([[42, 6], [336, 18], [318, 428], [24, 415]], float)
        refined = detect._refine_rectangle(photo, proposed, half=40.0)
        self.assertLess(float(np.linalg.norm(refined - actual, axis=1).max()), 3.0)

    def test_cutout_preserves_card_pixels_and_reports_geometry(self):
        from tools.cutout import extract_card
        card, report = extract_card(synth.encode(self.photo, fmt="PNG"))
        self.assertEqual(card.dtype, np.uint8)
        self.assertEqual(card.shape[1], report["width"])
        self.assertEqual(card.shape[0], report["height"])
        self.assertLess(float(np.linalg.norm(np.asarray(report["quad"]) - self.quad, axis=1).max()), 3.0)
        self.assertGreater(report["confidence"], 0.8)

    def test_cutout_flags_strong_lines_that_do_not_match_crop(self):
        from unittest.mock import patch
        from tools.cutout import extract_card
        checks = {}
        for i, name in enumerate(("top", "right", "bottom", "left")):
            points = self.quad[[i, (i + 1) % 4]].copy()
            checks[name] = {"found": True, "points": points.tolist()}
        checks["top"]["points"] = (self.quad[[0, 1]] + [0, 12]).tolist()
        with patch("grader.detect.inspect_outline_edges", return_value=checks):
            _, report = extract_card(synth.encode(self.photo, fmt="PNG"))
        self.assertTrue(report["needs_review"])
        self.assertLess(report["straight_edge_support"], 1.0)
        self.assertGreater(report["edge_alignment_error_px"]["top"], 3.0)

    def test_border_reference_takes_the_largest_colour_cluster(self):
        # A 1990 Fleer border: red bands, a blue star bar and a white block
        # side. The median of the eight patches falls between those colours, so
        # no patch sat near it, the votes read 0 and the border width could not
        # be read on any side - and a clean card was flagged "wear not graded".
        # The largest cluster, the four red patches, is the border colour.
        quad = np.array([[60.0, 20.0], [560.0, 20.0], [560.0, 720.0], [60.0, 720.0]])
        card = np.full((800, 640, 3), 200.0, np.float32)
        card[20:720, 60:560] = (40.0, 80.0, 140.0)          # printed area
        card[20:720, 560:620] = (236.0, 232.0, 220.0)       # white block border
        card[20:720, 60:120] = (32.0, 124.0, 184.0)         # blue star bar
        card[20:80, 120:620] = (204.0, 56.0, 54.0)          # red band, top
        card[660:720, 120:620] = (204.0, 56.0, 54.0)        # red band, bottom
        got = detect.border_reference(card.astype(np.uint8), quad)
        self.assertEqual(got["votes"], 4)
        for value, want in zip(got["colour"], (204.0, 56.0, 54.0)):
            self.assertAlmostEqual(float(value), want, delta=10.0)

    def test_border_reference_stays_on_the_prevalent_colour_when_corners_wear(self):
        # Four worn corners must not outvote the four clean side centers, and
        # the chosen border colour must stay on the side color.
        quad = np.array([[60.0, 20.0], [560.0, 20.0], [560.0, 720.0], [60.0, 720.0]])
        card = np.full((800, 640, 3), 200.0, np.float32)
        card[20:720, 60:560] = (242.0, 238.0, 226.0)
        for ys, xs in ((slice(20, 75), slice(60, 115)), (slice(20, 75), slice(505, 560)),
                       (slice(665, 720), slice(60, 115)), (slice(665, 720), slice(505, 560))):
            card[ys, xs] = (255.0, 255.0, 255.0)
        got = detect.border_reference(card.astype(np.uint8), quad)
        for value, want in zip(got["colour"], (242.0, 238.0, 226.0)):
            self.assertAlmostEqual(float(value), want, delta=6.0)
        self.assertEqual(got["votes"], 4)
        self.assertLess(got["spread"], 6.0)

    def test_small_image_rejected(self):
        with self.assertRaises(ValueError):
            pipeline.analyse_photo(synth.encode(np.zeros((40, 30, 3), np.uint8), fmt="PNG"))


class TestCenteringMath(unittest.TestCase):
    def test_known_40_60_split(self):
        frame = {"left": 72.0, "right": 972.0, "top": 56.0, "bottom": 1458.0}
        m = scales.centering_measure(1080, 1512, frame)
        self.assertAlmostEqual(m["left_px"], 72.0, places=3)
        self.assertAlmostEqual(m["right_px"], 108.0, places=3)
        self.assertAlmostEqual(m["left_pct"], 40.0, places=3)
        self.assertAlmostEqual(m["right_pct"], 60.0, places=3)
        # 40:60 is ten points off 50:50; PSA allows a 10 only to 55/45 (5 points)
        # on the front, and BGS allows 9.5 to 55/45 as well
        self.assertAlmostEqual(m["deviation_x"], 10.0, places=3)
        self.assertEqual(scales.centering_grade(m["deviation_x"], "psa"), 9.0)
        self.assertEqual(scales.centering_grade(m["deviation_x"], "bgs"), 8.0)
        # the reverse is judged more leniently by both companies: 40/60 still fits
        # a PSA 10 (75/25 allowed) and a BGS 9.5 (60/40 allowed; a BGS 10 back
        # stops at 55/45)
        self.assertEqual(scales.centering_grade(m["deviation_x"], "psa", side="back"), 10.0)
        self.assertEqual(scales.centering_grade(m["deviation_x"], "bgs", side="back"), 9.5)

    def test_pixel_perfect_50_50(self):
        frame = {"left": 90.0, "right": 990.0, "top": 90.0, "bottom": 1422.0}
        m = scales.centering_measure(1080, 1512, frame)
        self.assertEqual(m["deviation"], 0.0)
        self.assertEqual(scales.centering_grade(0.0, "psa"), 10.0)
        self.assertEqual(scales.centering_grade(0.0, "bgs"), 10.0)

    def test_half_pixel_difference_is_reported(self):
        frame = {"left": 100.5, "right": 979.5, "top": 100.0, "bottom": 1412.0}
        m = scales.centering_measure(1080, 1512, frame)
        self.assertAlmostEqual(m["left_px"], 100.5, places=3)
        self.assertAlmostEqual(m["right_px"], 100.5, places=3)
        self.assertEqual(m["deviation_x"], 0.0)

    def test_crossing_frame_rejected(self):
        with self.assertRaises(ValueError):
            scales.centering_measure(1080, 1512, {"left": 600, "right": 500, "top": 10, "bottom": 1400})


class TestGradingTables(unittest.TestCase):
    def test_severity_monotonic(self):
        grades = [scales.severity_grade(s) for s in (0, 1, 3, 6, 10, 20, 40, 80, 100)]
        self.assertEqual(grades, sorted(grades, reverse=True))
        self.assertEqual(grades[0], 10.0)
        self.assertEqual(grades[-1], 1.0)

    def test_overall_cannot_exceed_worst_by_more_than_half(self):
        self.assertEqual(scales.overall_grade({"a": 10, "b": 10, "c": 10, "d": 9}, "bgs"), 9.5)
        self.assertEqual(scales.overall_grade({"a": 10, "b": 10, "c": 9.5, "d": 9.5}, "bgs"), 9.5)
        self.assertEqual(scales.overall_grade({"a": 8, "b": 9, "c": 9, "d": 9}, "psa"), 8.0)

    def test_bgs_pristine_and_black_label(self):
        self.assertEqual(scales.overall_grade(
            {"centering": 10, "corners": 10, "edges": 10, "surface": 9.5}, "bgs"), 10.0)
        self.assertEqual(scales.overall_grade(
            {"centering": 9.5, "corners": 10, "edges": 10, "surface": 10}, "bgs"), 10.0)
        self.assertEqual(scales.bgs_designation(
            {"centering": 10, "corners": 10, "edges": 10, "surface": 10}), "Black Label")
        self.assertEqual(scales.bgs_designation(
            {"centering": 10, "corners": 10, "edges": 10, "surface": 9.5}), "Pristine")
        self.assertEqual(scales.bgs_designation(
            {"centering": 10, "corners": 9.5, "edges": 9.5, "surface": 10}), "")
        self.assertEqual(scales.overall_grade(
            {"centering": 10, "corners": 10, "edges": 9.5, "surface": 9.5}, "bgs"), 9.5)

    def test_bgs_overall_grade_weighs_the_subgrades_in_order(self):
        w = scales.SUBGRADE_WEIGHTS
        self.assertGreater(w["centering"], w["corners"])
        self.assertGreater(w["corners"], w["edges"])
        self.assertGreater(w["edges"], w["surface"])
        # The same four grades give a lower overall grade when the weak
        # subgrade is centering than when it is surface.
        self.assertEqual(scales.overall_grade(
            {"centering": 9.0, "corners": 9.5, "edges": 10.0, "surface": 10.0}, "bgs"), 9.0)
        self.assertEqual(scales.overall_grade(
            {"centering": 10.0, "corners": 9.5, "edges": 10.0, "surface": 9.0}, "bgs"), 9.5)
        # Two 9s on the heavier categories pull the grade down; on the lighter
        # two they do not.
        self.assertEqual(scales.overall_grade(
            {"centering": 9.0, "corners": 9.0, "edges": 9.5, "surface": 10.0}, "bgs"), 9.0)
        self.assertEqual(scales.overall_grade(
            {"centering": 10.0, "corners": 9.5, "edges": 9.0, "surface": 9.0}, "bgs"), 9.5)

    def test_psa_ten_requires_all_nines(self):
        self.assertEqual(scales.overall_grade({"a": 10, "b": 10, "c": 10, "d": 9.5}, "psa"), 10.0)
        self.assertEqual(scales.overall_grade({"a": 10, "b": 10, "c": 10, "d": 9.0}, "psa"), 9.0)

    def test_grade_api_metrics_override_unmeasurable_defaults(self):
        metrics = {
            "corners": {name: {"severity": 0.0} for name in ("tl", "tr", "bl", "br")},
            "edges": {name: {"severity": 0.0} for name in ("top", "right", "bottom", "left")},
            "surface": {"severity": 0.0},
        }
        result = pipeline.grade_request({
            "game": "sports",
            "scale": "bgs",
            "sides": {
                "front": {
                    "rect": {"w": 1080, "h": 1512},
                    "frame": {"left": 100, "right": 980, "top": 100, "bottom": 1412},
                    "metrics": metrics,
                    "measurable": False,
                    "outline_reliable": False,
                }
            },
        })
        front = result["sides"]["front"]
        self.assertEqual(front["subgrades"], {
            "centering": 10.0, "corners": 10.0, "edges": 10.0, "surface": 10.0,
        })
        self.assertEqual(front["grade"], 10.0)
        self.assertTrue(front["needs_review"])
        self.assertFalse(front["measurable"])

    def test_grade_api_keeps_four_ten_subgrades_as_ten(self):
        metrics = {
            "corners": {name: {"severity": 0.0} for name in ("tl", "tr", "bl", "br")},
            "edges": {name: {"severity": 0.0} for name in ("top", "right", "bottom", "left")},
            "surface": {"severity": 0.0},
        }
        result = pipeline.grade_request({
            "game": "sports",
            "scale": "bgs",
            "sides": {
                "front": {
                    "rect": {"w": 1080, "h": 1512},
                    "frame": {"left": 100, "right": 980, "top": 100, "bottom": 1412},
                    "metrics": metrics,
                    "measurable": True,
                    "outline_reliable": True,
                }
            },
        })
        self.assertEqual(result["sides"]["front"]["subgrades"], {
            "centering": 10.0, "corners": 10.0, "edges": 10.0, "surface": 10.0,
        })
        self.assertEqual(result["sides"]["front"]["grade"], 10.0)
        self.assertEqual(result["combined"]["grade"], 10.0)


class TestMeasurement(unittest.TestCase):
    def analyse(self, card):
        photo, _ = make_photo(card)
        return pipeline.analyse_photo(synth.encode(photo, 96), "front")

    def test_clean_card_is_undamaged(self):
        card, _ = synth.make_card()
        res = self.analyse(card)
        for cid, item in res["metrics"]["corners"].items():
            self.assertLess(item["severity"], 2.0, cid)
        for eid, item in res["metrics"]["edges"].items():
            self.assertLess(item["severity"], 2.0, eid)
        self.assertLess(res["metrics"]["surface"]["severity"], 1.0)
        self.assertEqual(res["metrics"]["surface"]["count"], 0)

    def test_corner_chip_lowers_only_that_corner(self):
        clean, _ = synth.make_card()
        chipped, _ = synth.make_card(seed=11, chip=("tr", 30))
        a = self.analyse(clean)["metrics"]["corners"]
        b = self.analyse(chipped)["metrics"]["corners"]
        self.assertGreater(b["tr"]["severity"], a["tr"]["severity"] + 3.0)
        self.assertLess(b["tl"]["severity"], 2.0)
        self.assertLess(b["bl"]["severity"], 2.0)
        self.assertGreater(b["tr"]["damage_pct"], 1.0)

    def test_bent_corner_fold_lowers_corner_below_ten(self):
        # A fold at the top right corner: the corner triangle is lighter, and
        # the fold line itself is a soft crease. Under a light this is the
        # highlight that a colour wear test cannot tell from a white border.
        clean, _ = synth.make_card(borders=(70, 70, 60, 60))
        bent = clean.astype(np.float32)
        h, w = bent.shape[:2]
        ys, xs = np.mgrid[0:h, 0:w]
        u = (w - 1) - xs
        v = ys
        tri = (u >= 0) & (v >= 0) & (u + v <= 90)
        bent[tri] += 40.0
        band = (np.abs(u + v - 90) <= 6) & (u >= -8) & (v >= -8) & (u + v <= 102)
        bent[band] -= 45.0
        bent = np.clip(bent, 0, 255).astype(np.uint8)
        a = self.analyse(clean)
        b = self.analyse(bent)
        self.assertLessEqual(a["metrics"]["corners"]["tr"]["severity"], 1.0)
        self.assertGreater(b["metrics"]["corners"]["tr"]["severity"], a["metrics"]["corners"]["tr"]["severity"] + 10.0)
        self.assertGreater(b["metrics"]["corners"]["tr"]["bend_score"], defects.BEND_MIN_SCORE)
        self.assertLess(b["metrics"]["corners"]["br"]["severity"], 2.0)
        grades = scales.grade_side(b["rect"], b["frame"], b["metrics"], "psa")
        self.assertLess(grades["subgrades"]["corners"], 10.0)
        self.assertTrue(any("bent or creased corner" in note for note in b["warnings"]))

    @staticmethod
    def relief_mark(card, x0, y0, x1, y1, width=3.0):
        """A mark in the surface: a lit edge with its shadow beside it."""
        out = card.astype(np.float32)
        synth.draw_line(out, (x0, y0), (x1, y1), width, (214, 206, 192))
        synth.draw_line(out, (x0, y0 + 3), (x1, y1 + 3), width, (58, 56, 66))
        return np.clip(out, 0, 255).astype(np.uint8)

    def test_scratch_is_detected_and_graded_below_clean(self):
        clean, _ = synth.make_card(900, borders=(60, 90, 46, 46), seed=7)
        card, _ = synth.make_card(900, borders=(60, 90, 46, 46), seed=7)
        a = self.analyse(synth.sheen(synth.print_grain(clean, 6.0, seed=3), strength=8.0))
        b = self.analyse(self.relief_mark(card, 80, 300, 620, 430, 2.2))
        self.assertEqual(a["metrics"]["surface"]["count"], 0)
        self.assertGreaterEqual(b["metrics"]["surface"]["count"], 1)
        self.assertGreater(
            b["metrics"]["surface"]["area_pct"], 0.05, "the long scratch should be measured"
        )

    def test_five_heavy_scratches_are_not_a_clean_surface(self):
        card, _ = synth.make_card(900, borders=(60, 90, 46, 46), seed=7)
        card = synth.sheen(synth.print_grain(card, 6.0, seed=3), strength=8.0)
        for i in range(6):
            card = self.relief_mark(card, 200, 200 + i * 60, 700, 950 + i * 60, 3.0)
        surface = self.analyse(card)["metrics"]["surface"]
        self.assertGreaterEqual(surface["count"], 4)
        self.assertGreater(surface["severity"], 15.0)

    def test_wear_findings_show_worst_and_group_close_marks(self):
        clean, _ = synth.make_card(900, borders=(60, 90, 46, 46), seed=7)
        self.assertEqual(self.analyse(clean)["findings"], [])
        card, _ = synth.make_card(900, borders=(60, 90, 46, 46), seed=7)
        card = synth.sheen(synth.print_grain(card, 6.0, seed=3), strength=8.0)
        for i in range(6):
            card = self.relief_mark(card, 200, 200 + i * 60, 700, 950 + i * 60, 3.0)
        res = self.analyse(card)
        findings = res["findings"]
        self.assertTrue(findings)
        self.assertLessEqual(len(findings), defects.FINDING_LIMIT)
        self.assertTrue(any(f["grouped"] for f in findings), findings)
        for f in findings:
            self.assertEqual(len(f["box"]), 4)
            self.assertGreaterEqual(f["box"][0], 0)
            self.assertGreaterEqual(f["box"][1], 0)
            self.assertLessEqual(f["box"][0] + f["box"][2], res["rect"]["w"])
            self.assertLessEqual(f["box"][1] + f["box"][3], res["rect"]["h"])

    def test_wear_findings_order_limit_and_group_score(self):
        size = 200
        zero = np.zeros((size, size), dtype=bool)
        fz = {
            "corner_zones": {k: zero for k in ("tl", "tr", "bl", "br")},
            "edge_zones": {k: zero for k in ("top", "bottom", "left", "right")},
        }
        damage = np.zeros((size, size), dtype=bool)
        edges = {}
        for name, sev in (("top", 20.0), ("right", 18.0), ("bottom", 16.0), ("left", 14.0)):
            mask = np.zeros((size, size), dtype=bool)
            mask[4:7, 10:13] = True
            fz["edge_zones"][name] = mask
            damage |= mask
            edges[name] = {"severity": sev, "damage_pct": sev / 4.0}
        marks = [
            {"box": [40, 40, 20, 4], "kind": "scratch", "length": 20, "severity": 6.0},
            {"box": [42, 46, 20, 4], "kind": "scratch", "length": 20, "severity": 7.0},
            {"box": [150, 150, 40, 4], "kind": "scratch", "length": 40, "severity": 8.0},
        ]

        def call(defect_list):
            surface = {"defects": defect_list, "spot_groups": [], "specks": 0,
                       "snow_severity": 0.0}
            return defects._wear_findings(damage, {}, edges, surface, fz, size, size)

        found = call(marks)
        self.assertEqual(len(found), defects.FINDING_LIMIT)
        self.assertEqual([f["severity"] for f in found], [20.0, 18.0, 16.0, 14.0, 13.0])
        grouped = [f for f in found if f["grouped"]]
        self.assertEqual(len(grouped), 1)
        self.assertEqual(grouped[0]["label"], "Scratches in one area")
        self.assertEqual(grouped[0]["count"], 2)
        for f in found:
            self.assertGreaterEqual(f["box"][0], 0)
            self.assertGreaterEqual(f["box"][1], 0)
            self.assertLessEqual(f["box"][0] + f["box"][2], size)
            self.assertLessEqual(f["box"][1] + f["box"][3], size)
        reversed_found = call(list(reversed(marks)))
        self.assertEqual([f["severity"] for f in reversed_found],
                         [20.0, 18.0, 16.0, 14.0, 13.0])

    def test_wear_findings_keep_major_marks_apart_and_score_spots(self):
        size = 200
        zero = np.zeros((size, size), dtype=bool)
        fz = {
            "corner_zones": {k: zero for k in ("tl", "tr", "bl", "br")},
            "edge_zones": {k: zero for k in ("top", "bottom", "left", "right")},
        }
        surface = {
            "defects": [
                {"box": [20, 20, 30, 4], "kind": "scratch", "length": 30, "severity": 2.0},
                {"box": [24, 26, 30, 4], "kind": "scratch", "length": 30, "severity": 3.0},
                {"box": [26, 20, 30, 4], "kind": "scratch", "length": 30, "severity": 18.0},
            ],
            "spot_groups": [], "specks": 0, "snow_severity": 0.0,
        }
        found = defects._wear_findings(zero, {}, {}, surface, fz, size, size)
        self.assertEqual(len(found), 2)
        self.assertEqual(found[0]["severity"], 18.0)
        self.assertFalse(found[0]["grouped"])
        self.assertEqual(found[1]["label"], "Scratches in one area")
        self.assertEqual(found[1]["count"], 2)
        self.assertEqual(found[1]["severity"], 5.0)

        spots = {
            "defects": [],
            "spot_groups": [{"box": [60, 60, 12, 12], "count": 4},
                            {"box": [120, 120, 3, 3], "count": 1}],
            "specks": 20, "snow_severity": 12.0,
        }
        found = defects._wear_findings(zero, {}, {}, spots, fz, size, size)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["label"], "Spots")
        self.assertTrue(found[0]["grouped"])
        self.assertEqual(found[0]["count"], 4)
        self.assertEqual(found[0]["severity"], 5.4)

    @staticmethod
    def eye_card():
        card, _ = synth.make_card(900, borders=(60, 90, 46, 46), seed=7)
        out = card.astype(np.float32)
        out[260:560, 200:700] = (70, 80, 100)  # quiet printed ground
        return out

    @staticmethod
    def draw_eye(out, cx, cy, core_r=5, halo=4, core=(20, 20, 24), ring=(242, 240, 232)):
        """Draw one fish eye print defect: a dark round core inside a light halo."""
        pad = int(core_r + halo + 2)
        ys, xs = np.mgrid[cy - pad:cy + pad + 1, cx - pad:cx + pad + 1]
        dist = np.hypot(xs - cx, ys - cy)
        patch = out[cy - pad:cy + pad + 1, cx - pad:cx + pad + 1]
        if halo:
            patch[dist <= core_r + halo] = ring
        patch[dist <= core_r] = core
        return out

    def test_fish_eye_print_defect_is_found_and_named(self):
        clean = self.analyse(np.clip(self.eye_card(), 0, 255).astype(np.uint8))
        self.assertEqual(clean["metrics"]["surface"]["counts"]["fish_eye"], 0)
        card = np.clip(self.draw_eye(self.eye_card(), 450, 400), 0, 255).astype(np.uint8)
        res = self.analyse(card)
        surface = res["metrics"]["surface"]
        self.assertEqual(surface["counts"]["fish_eye"], 1, surface)
        self.assertEqual(surface["counts"]["scratch"], 0)
        self.assertGreater(surface["count"], 0)
        self.assertGreater(surface["severity"], clean["metrics"]["surface"]["severity"] + 1.0)
        eyes = [f for f in res["findings"] if f["kind"] == "fish_eye"]
        self.assertEqual(len(eyes), 1, res["findings"])
        self.assertEqual(eyes[0]["label"], "Fish eye")
        self.assertIn("print defect", eyes[0]["detail"])
        grades = scales.grade_side(res["rect"], res["frame"], res["metrics"], "bgs")
        self.assertLess(grades["subgrades"]["surface"], 10.0)

    def test_a_small_or_white_fish_eye_is_found(self):
        for core_r, halo, ring in ((3, 3, (242, 240, 232)), (4, 4, (250, 250, 245)),
                                   (5, 1, (242, 240, 232))):
            with self.subTest(core_r=core_r, ring=ring):
                card = self.eye_card()
                self.draw_eye(card, 450, 400, core_r=core_r, halo=halo, ring=ring)
                surface = self.analyse(np.clip(card, 0, 255).astype(np.uint8))["metrics"]["surface"]
                self.assertEqual(surface["counts"]["fish_eye"], 1, surface)

    def test_plain_dark_dots_are_not_fish_eyes(self):
        # A dark dot with no light ring, or a dark dot on white print, is not a fish eye.
        card = self.eye_card()
        self.draw_eye(card, 450, 400, halo=0)
        surface = self.analyse(np.clip(card, 0, 255).astype(np.uint8))["metrics"]["surface"]
        self.assertEqual(surface["counts"]["fish_eye"], 0, surface)
        white = self.eye_card()
        white[260:560, 200:700] = (242, 240, 232)
        self.draw_eye(white, 450, 400, halo=0)
        surface = self.analyse(np.clip(white, 0, 255).astype(np.uint8))["metrics"]["surface"]
        self.assertEqual(surface["counts"]["fish_eye"], 0, surface)

    def test_several_fish_eyes_count_and_close_ones_group(self):
        card = self.eye_card()
        for cx in (300, 450, 600):
            self.draw_eye(card, cx, 400)
        res = self.analyse(np.clip(card, 0, 255).astype(np.uint8))
        surface = res["metrics"]["surface"]
        self.assertEqual(surface["counts"]["fish_eye"], 3, surface)
        self.assertGreater(surface["severity"], 7.0)
        eyes = [f for f in res["findings"] if f["kind"] == "fish_eye"]
        self.assertEqual(len(eyes), 3, res["findings"])

        close = self.eye_card()
        self.draw_eye(close, 450, 400)
        self.draw_eye(close, 494, 400)
        surface = self.analyse(np.clip(close, 0, 255).astype(np.uint8))
        found = [f for f in surface["findings"] if f["kind"] == "fish_eye"]
        self.assertTrue(any(f["grouped"] and f["label"] == "Fish eyes in one area" for f in found),
                        surface["findings"])

    def test_printed_lettering_is_not_surface_wear(self):
        # a letter is flat ink with a hard edge and nothing opposite it, so its
        # brightness matches a scratch and it used to be coined as one
        card, meta = synth.make_card(900, borders=(60, 90, 46, 46), seed=7)
        x0, y0, _x1, _y1 = meta["art"]
        out = card.astype(np.float32)
        for row in range(6):
            for col in range(3):
                top = y0 + 120 + row * 90
                left = x0 + 120 + col * 120
                out[top:top + 46, left:left + 9] = (232, 226, 206)
        surface = self.analyse(np.clip(out, 0, 255).astype(np.uint8))["metrics"]["surface"]
        self.assertEqual(surface["count"], 0)
        self.assertEqual(surface["specks"], 0)

    def test_snow_dusting_is_measured(self):
        card, meta = synth.make_card(900, borders=(60, 90, 46, 46), seed=7)
        x0, y0, x1, y1 = meta["art"]
        rng = np.random.default_rng(9)
        out = card.astype(np.float32)
        for _ in range(900):
            out[rng.integers(y0 + 4, y1 - 4), rng.integers(x0 + 4, x1 - 4)] += 55.0
        surface = self.analyse(np.clip(out, 0, 255).astype(np.uint8))["metrics"]["surface"]
        self.assertGreater(surface["specks"], 100)
        self.assertGreater(surface["severity"], 2.0)

    def test_clean_card_has_no_specks(self):
        card, _ = synth.make_card(900, borders=(60, 90, 46, 46))
        res = self.analyse(card)
        self.assertEqual(res["metrics"]["surface"]["specks"], 0)

    def test_halftone_print_texture_is_not_spots(self):
        # a printed photo screen: a grid of bright dots on red ink.
        # The card is clean; its print texture must not count as dust.
        card, meta = synth.make_card(900, borders=(60, 90, 46, 46), seed=7)
        x0, y0, x1, y1 = meta["art"]
        out = card.astype(np.float32)
        field = out[y0:y1, x0:x1]
        field[:] = (172, 62, 50)
        field[::3, ::3] += 34.0
        surface = self.analyse(np.clip(out, 0, 255).astype(np.uint8))["metrics"]["surface"]
        self.assertEqual(surface["specks"], 0)

    def test_colour_break_in_the_border_is_wear(self):
        # nearly the same brightness, a clearly different hue: a lost topcoat or
        # a colour break. A faint break (a few levels off the border colour) is
        # read as light, see TestBorderWearScoring.
        card, _ = synth.make_card(900, borders=(60, 90, 46, 46))
        patch = card.astype(np.float32)
        patch[200:280, 10:70] = np.array([150, 250, 220], np.float32)
        res = self.analyse(np.clip(patch, 0, 255).astype(np.uint8))
        self.assertGreater(res["metrics"]["edges"]["left"]["damage_pct"], 0.5)

    def test_foil_is_ignored(self):
        card, _ = synth.make_card(seed=13, foil=(60, 200, 500, 760))
        res = self.analyse(card)
        self.assertGreater(res["foil_pct"], 5.0)
        self.assertEqual(res["metrics"]["surface"]["count"], 0)
        self.assertLess(res["metrics"]["surface"]["severity"], 1.0)

    def test_grades_are_produced_for_both_sides(self):
        card, _ = synth.make_card()
        res = self.analyse(card)
        grades = pipeline.grade_request(
            {
                "scale": "bgs",
                "sides": {
                    "front": {"rect": res["rect"], "frame": res["frame"], "metrics": res["metrics"]},
                    "back": {"rect": res["rect"], "frame": res["frame"], "metrics": res["metrics"]},
                },
            }
        )
        self.assertIn("front", grades["sides"])
        self.assertIn("combined", grades)
        self.assertLessEqual(grades["combined"]["grade"], grades["sides"]["front"]["grade"] + 0.5)
        self.assertTrue(any("CARD" in line for line in grades["summary"]))


class TestPhotoLikeCapture(unittest.TestCase):
    """A camera adds vignetting, sheen, print grain and JPEG; none of that is wear."""

    def analyse(self, card):
        h, w = card.shape[:2]
        quad = synth.rotated_quad(750, 975, w * 0.86, h * 0.86, 2.5, 1.0, 0.02)
        photo = synth.compose(card, (1500, 1950), quad)
        return pipeline.analyse_photo(synth.capture(photo), "front")

    def grades(self, res):
        return scales.grade_side(res["rect"], res["frame"], res["metrics"], "bgs")

    def test_clean_card_survives_camera_artifacts(self):
        card, _ = synth.make_card(900, borders=(60, 90, 46, 46))
        res = self.analyse(synth.sheen(synth.print_grain(card, 6.0)))
        g = self.grades(res)
        self.assertEqual(g["subgrades"]["corners"], 10.0)
        self.assertEqual(g["subgrades"]["edges"], 10.0)
        self.assertGreaterEqual(g["subgrades"]["surface"], 9.5)

    def test_clean_rounded_tcg_corners_are_not_a_fold(self):
        card, _ = synth.make_card(900, borders=(60, 90, 46, 46), round_corners=24)
        photo, _ = make_photo(card)
        res = pipeline.analyse_photo(synth.capture(photo), "front", game="pokemon")
        for name, item in res["metrics"]["corners"].items():
            self.assertLess(item["severity"], 2.0, name)
            self.assertLessEqual(item.get("bend_score", 0.0), defects.BEND_MIN_SCORE, name)

    def test_uneven_lighting_is_not_wear(self):
        # a shadow falling across one side used to be modelled as if the card were
        # brightly lit there, so the whole shaded side read as 100% worn
        card, _ = synth.make_card(900, borders=(60, 90, 46, 46))
        h, w = card.shape[:2]
        ys, xs = np.mgrid[0:h, 0:w]
        ramp = np.clip(xs / (0.45 * w), 0, 1)[..., None]
        shadowed = np.clip(card.astype(np.float32) * (0.55 + 0.45 * ramp), 0, 255).astype(np.uint8)
        res = self.analyse(shadowed)
        g = self.grades(res)
        self.assertEqual(g["subgrades"]["corners"], 10.0)
        self.assertGreaterEqual(g["subgrades"]["edges"], 9.5)
        for corner in res["metrics"]["corners"].values():
            self.assertLess(corner["damage_pct"], 5.0)

    def test_border_scuff_is_still_caught(self):
        card, _ = synth.make_card(900, borders=(60, 90, 46, 46))
        scuffed = card.astype(np.float32)
        synth.draw_line(scuffed, (10, 300), (16, 430), 4.0, (196, 190, 178))
        scuffed = np.clip(scuffed, 0, 255).astype(np.uint8)
        res = self.analyse(synth.sheen(synth.print_grain(scuffed, 6.0)))
        g = self.grades(res)
        # The scuff covers about 0.8% of the left border band on this capture.
        # The share is a fraction of the whole band, so the grade is what shows
        # the scuff was seen and charged; the share only has to be above the
        # patch size that the wear rule needs.
        self.assertGreater(res["metrics"]["edges"]["left"]["damage_pct"], 0.5)
        self.assertLess(g["subgrades"]["edges"], 9.5)

    def test_printed_text_on_the_border_is_not_wear(self):
        card, _ = synth.make_card(900, borders=(60, 90, 46, 46))
        h, w = card.shape[:2]
        printed = card.astype(np.float32)
        for i in range(12):
            x = 400 + i * 9
            printed[h - 30 : h - 16, x : x + 4] = np.array([52, 48, 44], np.float32)
        printed = np.clip(printed, 0, 255).astype(np.uint8)
        res = self.analyse(synth.sheen(synth.print_grain(printed, 6.0)))
        g = self.grades(res)
        self.assertGreaterEqual(g["subgrades"]["edges"], 9.5)

    def test_rounded_card_corners_are_neutralised(self):
        card, _ = synth.make_card(900, borders=(60, 90, 46, 46), round_corners=40)
        res = self.analyse(synth.sheen(synth.print_grain(card, 6.0)))
        self.assertTrue(res["corner_radius"], "the rounded corners should be measured")
        g = self.grades(res)
        self.assertGreaterEqual(g["subgrades"]["corners"], 9.5)
        # the photo is left alone: the corners still show the mat the card was
        # photographed on, rather than being painted over with border colour
        img = Image.open(io.BytesIO(base64.b64decode(res["rectified"].split(",")[1])))
        for xy in ((2, 2), (img.width - 3, 2), (2, img.height - 3), (img.width - 3, img.height - 3)):
            px = img.getpixel(xy)
            self.assertLess(sum(px[:3]) / 3.0, 90.0, "corner was painted over")

    def test_square_corners_are_left_alone(self):
        card, _ = synth.make_card(900, borders=(60, 90, 46, 46))
        res = self.analyse(synth.sheen(synth.print_grain(card, 6.0)))
        self.assertEqual(res["corner_radius"], {})

    def test_corner_chip_still_costs_the_corner(self):
        chipped, _ = synth.make_card(900, borders=(60, 90, 46, 46), chip=("tl", 26))
        res = self.analyse(synth.sheen(synth.print_grain(chipped, 6.0)))
        g = self.grades(res)
        self.assertLess(g["subgrades"]["corners"], 9.5)
        worst = [c for c in g["corners"]["items"] if c["id"] == "tl"][0]
        self.assertGreater(worst["damage_pct"], 0.4)

    def test_sticker_striped_border_is_not_wear_or_a_fold(self):
        # A 1987-sticker-like card: red and white stripes down the right
        # border, blue elsewhere. The stripes must not read as edge or corner
        # wear, and their straight edges must not read as a bent corner, even
        # after a phone capture softens the stripe edges.
        card, _ = synth.make_card(1080, borders=(100, 100, 100, 100))
        out = card.astype(np.float32)
        for y in range(0, 1512, 28):
            out[y:y + 14, 980:1080] = (196, 34, 42)
        out[0:100, 0:980] = (30, 58, 138)
        out[1412:1512, 0:980] = (30, 58, 138)
        out[0:1512, 0:100] = (30, 58, 138)
        res = self.analyse(np.clip(out, 0, 255).astype(np.uint8))
        g = self.grades(res)
        self.assertEqual(g["subgrades"]["edges"], 10.0)
        self.assertEqual(g["subgrades"]["corners"], 10.0)
        self.assertFalse(any("bent or creased" in w for w in res["warnings"]), res["warnings"])


class TestCornerShape(unittest.TestCase):
    """Corner shape comes from the photo, with a game fallback when unsure."""

    def analyse(self, card, game):
        h, w = card.shape[:2]
        quad = synth.rotated_quad(500, 650, w, h, 1.5, 1.0, 0.01)
        photo = synth.compose(card, (1000, 1300), quad)
        return pipeline.analyse_photo(synth.capture(photo, quality=92), "front", game=game)

    def test_a_small_corner_arc_is_still_rounded_from_the_photo(self):
        card, _ = synth.make_card(600, round_corners=6)
        res = self.analyse(card, "pokemon")
        self.assertEqual(res["corner_shape"], "rounded")
        self.assertEqual(res["corner_shape_source"], "photo")
        self.assertTrue(res["corner_radius"])

    def test_plain_corners_on_a_sports_card_fall_back_to_square(self):
        card, _ = synth.make_card(600)
        res = self.analyse(card, "sports")
        self.assertEqual(res["corner_shape"], "square")
        self.assertEqual(res["corner_shape_source"], "fallback")
        self.assertEqual(res["corner_radius"], {})

    def test_plain_corners_on_a_tcg_card_fall_back_to_rounded(self):
        card, _ = synth.make_card(600)
        res = self.analyse(card, "pokemon")
        self.assertEqual(res["corner_shape"], "rounded")
        self.assertEqual(res["corner_shape_source"], "fallback")


class TestAskewBorder(unittest.TestCase):
    """A border line tilted so one end is wider is reported as a centering issue."""

    @staticmethod
    def tilted_card(tilt=24):
        card, _ = synth.make_card(900, borders=(60, 90, 46, 46))
        out = card.astype(np.float32).copy()
        h, w = out.shape[:2]
        bx = (60 + tilt * np.arange(h) / max(h - 1, 1)).astype(int)
        out[np.arange(w)[None, :] < bx[:, None]] = np.array(synth.BORDER, np.float32)
        return np.clip(out, 0, 255).astype(np.uint8)

    def analyse(self, card):
        quad = synth.rotated_quad(500, 650, card.shape[1], card.shape[0], 1.5, 1.0, 0.01)
        photo = synth.compose(card, (1000, 1300), quad)
        return pipeline.analyse_photo(synth.capture(photo, quality=92), "front", game="pokemon")

    def test_a_tilted_left_border_is_reported(self):
        res = self.analyse(self.tilted_card(24))
        tilt = res["border_tilt"]
        self.assertTrue(tilt["found"])
        worst = tilt["worst"]
        self.assertEqual(worst["side"], "left")
        self.assertEqual(worst["wide_end"], "bottom")
        self.assertEqual(worst["narrow_end"], "top")
        self.assertGreater(worst["px"], 10.0)
        self.assertGreater(worst["pct"], 0.4)
        self.assertTrue(any("askew" in w for w in res["warnings"]), res["warnings"])

    def test_a_clean_card_has_no_tilt_report(self):
        card, _ = synth.make_card(900, borders=(60, 90, 46, 46))
        res = self.analyse(card)
        self.assertFalse(res["border_tilt"]["found"])
        self.assertFalse(any("askew" in w for w in res["warnings"]), res["warnings"])

    def test_the_tilt_reaches_the_centering_report_and_summary(self):
        res = self.analyse(self.tilted_card(24))
        graded = pipeline.grade_request({
            "game": "pokemon", "scale": "bgs",
            "sides": {"front": {
                "rect": res["rect"], "frame": res["frame"], "metrics": res["metrics"],
                "border_tilt": res["border_tilt"],
            }},
        })
        cent = graded["sides"]["front"]["centering"]
        self.assertEqual(cent.get("tilt_side"), "left")
        self.assertGreater(cent.get("tilt_px", 0.0), 10.0)
        self.assertTrue(any("askew" in line.lower() for line in graded["summary"]),
                        graded["summary"])


class TestScannedCrop(unittest.TestCase):
    """A tight, clean scan is gradeable, printed banners are not wear."""

    def analyse(self, card):
        h, w = card.shape[:2]
        rim = 10
        img = np.full((h + 2 * rim, w + 2 * rim, 3), 18, np.float32)
        img[rim : rim + h, rim : rim + w] = card
        raw = synth.encode(np.clip(img, 0, 255).astype(np.uint8), fmt="PNG")
        return pipeline.analyse_photo(raw, "front")

    def grades(self, res):
        return scales.grade_side(res["rect"], res["frame"], res["metrics"], "bgs")

    def test_500px_scan_is_measurable(self):
        card, _ = synth.make_card(500, borders=(30, 40, 24, 24))
        res = self.analyse(card)
        self.assertTrue(res["measurable"], res["measure_note"])
        g = self.grades(res)
        self.assertEqual(g["subgrades"]["corners"], 10.0)
        self.assertEqual(g["subgrades"]["edges"], 10.0)
        self.assertEqual(g["subgrades"]["surface"], 10.0)

    def test_printed_banner_on_the_border_is_not_wear(self):
        card, _ = synth.make_card(500, borders=(30, 40, 24, 24))
        banner = card.astype(np.float32)
        banner[0:95, 0:210] = np.array([250, 214, 40], np.float32)
        banner[600:700, 300:500] = np.array([40, 150, 70], np.float32)
        res = self.analyse(np.clip(banner, 0, 255).astype(np.uint8))
        g = self.grades(res)
        self.assertEqual(g["subgrades"]["corners"], 10.0)
        self.assertGreaterEqual(g["subgrades"]["surface"], 9.5)
        for corner in res["metrics"]["corners"].values():
            self.assertLess(corner["damage_pct"], 1.0)


class TestRightAngleOutline(unittest.TestCase):
    """The card is found as the outermost right-angled rectangle.

    A white border lying on a white scan bed cannot be separated by colour, so
    the masks fall to the printed area - a rectangle, but not the card. The
    right-angle search looks for edges instead and takes the outermost rectangle
    that measures like a card, which is the one bounded by the card's own edge.
    """

    def scan(self, card, bg, rim=8):
        h, w = card.shape[:2]
        img = np.full((h + 2 * rim, w + 2 * rim, 3), bg, np.float32)
        img[rim : rim + h, rim : rim + w] = card
        return synth.encode(np.clip(img, 0, 255).astype(np.uint8), fmt="PNG")

    def card(self):
        return synth.make_card(500, borders=(50, 55, 24, 26), round_corners=14)[0]

    def test_border_same_colour_as_the_scan_bed(self):
        res = pipeline.analyse_photo(self.scan(self.card(), (240, 240, 235)), "front")
        self.assertTrue(res["measurable"], res["measure_note"])
        self.assertEqual(res["detection"]["method"], "rotation+line-fit")
        self.assertAlmostEqual(res["quality"]["card_width_px"], 500.0, delta=12.0)
        g = scales.grade_side(res["rect"], res["frame"], res["metrics"], "bgs")
        self.assertEqual(g["subgrades"]["corners"], 10.0)
        self.assertGreaterEqual(g["subgrades"]["surface"], 9.5)
        # A white border on a white bed has no edge to find, so the outline's top
        # and bottom land on the printed area and any wear number taken from them
        # is about the print, not the card's border. The tool has to say that
        # instead of scoring the clean card as worn. Wear on a known card and
        # frame is scored in TestBorderWearScoring.
        self.assertTrue(
            any("no card border was found inside the outline" in w for w in res["warnings"]),
            res["warnings"],
        )

    def test_banner_over_two_corners_still_gives_the_border_colour(self):
        card = self.card().astype(np.float32)
        card[0:95, 0:210] = np.array([250, 214, 40], np.float32)      # pennant, top left
        card[600:700, 300:500] = np.array([40, 150, 70], np.float32)   # team banner, bottom right
        res = pipeline.analyse_photo(
            self.scan(np.clip(card, 0, 255).astype(np.uint8), (18, 18, 18)), "front"
        )
        border = res["detection"]["border"]
        for got, want in zip(border["colour"], (242, 238, 226)):
            self.assertLess(abs(got - want), 8.0)
        self.assertLess(abs(border["widths"]["left"] - 50.0), 8.0)
        self.assertLess(abs(border["widths"]["top"] - 24.0), 8.0)
        self.assertEqual(res["metrics"]["surface"]["count"], 0)

    def test_corner_colour_and_border_width(self):
        res = pipeline.analyse_photo(self.scan(self.card(), (18, 18, 18)), "front")
        border = res["detection"]["border"]
        for got, want in zip(border["colour"], (242, 238, 226)):
            self.assertLess(abs(got - want), 8.0)
        widths = border["widths"]
        self.assertLess(abs(widths["left"] - 50.0), 8.0)
        self.assertLess(abs(widths["right"] - 55.0), 8.0)
        self.assertLess(abs(widths["top"] - 24.0), 8.0)
        self.assertLess(abs(widths["bottom"] - 26.0), 8.0)
        self.assertAlmostEqual(border["spread"], 0.0, delta=3.0)


class TestPrintedDesign(unittest.TestCase):
    """Print that spills onto the border is design, not wear.

    The band where a printed pennant's ink fades into the white border is a thin,
    isolated patch of intermediate colour, which is exactly what a colour break
    and a chip look like. It used to cost a clean card a whole corner subgrade.
    """

    def photo(self, card):
        quad = synth.rotated_quad(650, 900, card.shape[1], int(card.shape[0] * 1.4),
                                  angle_deg=2.5, perspective=0.03)
        photo = synth.compose(card, (1300, 1800), quad)
        return synth.capture(photo, quality=88, blur=0)

    def test_pennant_over_the_border_is_not_wear(self):
        card, _ = synth.make_card(700, borders=(70, 78, 30, 32), seed=4, round_corners=12)
        painted = card.astype(np.float32)
        painted[0:120, 0:250] = np.array([248, 212, 40], np.float32)
        res = pipeline.analyse_photo(self.photo(np.clip(painted, 0, 255).astype(np.uint8)), "front")
        # On this photo the outline does not land on the card's own border: the
        # tool finds no card border inside it on any side, so it reports that and
        # grades no wear there. The printed band itself is scored on a known card
        # and frame in TestBorderWearScoring, where no outline stands in between.
        self.assertFalse(res["measurable"])
        self.assertIn("no card border was found", res["measure_note"])

    def test_a_chip_is_still_wear(self):
        card, _ = synth.make_card(700, borders=(70, 78, 30, 32), seed=4, round_corners=12,
                                  chip=("tl", 26))
        res = pipeline.analyse_photo(self.photo(card), "front")
        g = scales.grade_side(res["rect"], res["frame"], res["metrics"], "bgs")
        self.assertLess(g["subgrades"]["corners"], 10.0)
        self.assertGreater(res["metrics"]["corners"]["tl"]["damage_pct"], 0.5)


class TestBorderWearScoring(unittest.TestCase):
    """Wear on a known card and frame, with no outline finder in the way.

    The photo tests above find the card first, and on a card whose border has no
    edge of its own that outline can land on the printed area, which moves every
    border number away from the card's own border. These cases hand the wear
    stage the rectified card and the printed frame directly, so a scuff, a
    printed band and a clean border are graded as themselves.
    """

    BORDERS = (100, 100, 100, 100)

    def card(self, **kwargs):
        kwargs.setdefault("borders", self.BORDERS)
        return synth.make_card(1080, **kwargs)[0]

    def frame(self, card):
        left, right, top, bottom = self.BORDERS
        return {
            "left": left,
            "right": card.shape[1] - right,
            "top": top,
            "bottom": card.shape[0] - bottom,
        }

    def grades(self, card, source_scale=1.6):
        frame = self.frame(card)
        metrics = defects.analyse(
            card, synth.MAT, 1.0, frame, corner_as_edge=True, source_scale=source_scale
        )
        g = scales.grade_side(
            {"w": card.shape[1], "h": card.shape[0]}, frame, metrics, "bgs"
        )
        return metrics, g

    def test_clean_border_scores_ten(self):
        metrics, g = self.grades(self.card())
        self.assertEqual(g["subgrades"]["edges"], 10.0)
        self.assertEqual(g["subgrades"]["corners"], 10.0)
        for edge in metrics["edges"].values():
            self.assertEqual(edge["damage_pct"], 0.0)

    def test_a_border_the_same_colour_as_the_mat_is_not_wear(self):
        # A white or cream border can match the bed it lies on. That match is
        # the border's own colour, not missing card or wear.
        card = self.card()
        bg = tuple(int(v) for v in card[50, 50])
        metrics = defects.analyse(card, bg, 1.0, self.frame(card), corner_as_edge=True)
        for name, item in metrics["edges"].items():
            self.assertEqual(item["damage_pct"], 0.0, name)
        for name, item in metrics["corners"].items():
            self.assertEqual(item["damage_pct"], 0.0, name)
        self.assertFalse(any(f["kind"] in ("edge", "corner") for f in metrics["findings"]))

    def test_a_multicolour_printed_border_with_a_white_stripe_is_not_wear(self):
        # A Fleer-style border: red, blue and white bands right up to the guide
        # line, with the white band matching the white mat. Printed colour is
        # design, not edge or corner wear.
        card = self.card().astype(np.float32)
        for x0, x1 in ((0, 100), (980, 1080)):
            card[3:300, x0:x1] = (220, 75, 50)
            card[300:600, x0:x1] = (40, 100, 160)
            card[600:1000, x0:x1] = (254, 253, 238)
            card[1000:1300, x0:x1] = (40, 100, 160)
            card[1300:1508, x0:x1] = (220, 75, 50)
        card[3:100, 3:1077] = (220, 75, 50)
        card[1412:1508, 3:1077] = (220, 75, 50)
        clean = np.clip(card, 0, 255).astype(np.uint8)
        metrics = defects.analyse(clean, (255, 255, 255), 1.0, self.frame(clean), corner_as_edge=True)
        grade = scales.grade_side(
            {"w": clean.shape[1], "h": clean.shape[0]}, self.frame(clean), metrics, "bgs"
        )
        self.assertEqual(grade["subgrades"]["edges"], 10.0)
        self.assertEqual(grade["subgrades"]["corners"], 10.0)
        for name, item in metrics["edges"].items():
            self.assertEqual(item["damage_pct"], 0.0, name)
        for name, item in metrics["corners"].items():
            self.assertEqual(item["damage_pct"], 0.0, name)
        self.assertFalse(any(f["kind"] in ("edge", "corner") for f in metrics["findings"]))

    def test_a_thin_dark_edge_shadow_along_the_right_edge_is_not_wear(self):
        # The card edge in a holder casts a dark shadow on the outer ~0.5 mm.
        # On a white border that line is the edge, not a stain or wear.
        card = self.card(border_colour=(236, 234, 228)).astype(np.float32)
        card[:, -7:] = (175, 174, 162)
        metrics, g = self.grades(np.clip(card, 0, 255).astype(np.uint8))
        self.assertEqual(metrics["edges"]["right"]["damage_pct"], 0.0, metrics["edges"]["right"])
        self.assertEqual(g["subgrades"]["edges"], 10.0)
        self.assertFalse(any(f["label"] == "Right edge wear" for f in metrics["findings"]))

    def test_a_dark_stain_inside_the_edge_shadow_guard_still_counts(self):
        card = self.card(border_colour=(236, 234, 228)).astype(np.float32)
        card[420:450, 1030:1055] = (150, 148, 138)
        metrics, g = self.grades(np.clip(card, 0, 255).astype(np.uint8))
        self.assertGreater(metrics["edges"]["right"]["damage_pct"], 0.0)
        self.assertLess(g["subgrades"]["edges"], 10.0)

    def test_a_shallow_background_triangle_on_the_right_edge_is_not_wear(self):
        # A long, shallow triangle of mat colour along the right edge is the
        # background showing at the edge, not a missing wedge of card. Judge it
        # by the triangle's height, not its long edge.
        card = self.card(border_colour=(236, 234, 228)).astype(np.float32)
        h, w = card.shape[:2]
        for y in range(360, 841):
            depth = int(round(12.0 * (1.0 - abs(y - 600) / 240.0)))
            if depth > 0:
                card[y, w - depth:w] = synth.MAT
        card = np.clip(card, 0, 255).astype(np.uint8)
        metrics, g = self.grades(card)
        self.assertEqual(metrics["edges"]["right"]["damage_pct"], 0.0, metrics["edges"]["right"])
        self.assertEqual(g["subgrades"]["edges"], 10.0)
        self.assertFalse(any(f["label"] == "Right edge wear" for f in metrics["findings"]))

    def test_a_soft_antialiased_background_triangle_on_the_right_edge_is_not_wear(self):
        # The photo blends the mat into the border in a few grey pixels beside
        # the mat patch. Those blend pixels are the background edge, not wear.
        card = self.card(border_colour=(236, 234, 228)).astype(np.float32)
        h, w = card.shape[:2]
        mat = np.asarray(synth.MAT, dtype=np.float32)
        for y in range(360, 841):
            depth = int(round(12.0 * (1.0 - abs(y - 600) / 240.0)))
            if depth <= 0:
                continue
            for k in range(1, 7):
                col = w - depth - k
                if col >= 0:
                    alpha = k / 7.0
                    card[y, col] = card[y, col] * alpha + mat * (1.0 - alpha)
            card[y, w - depth:w] = synth.MAT
        card = np.clip(card, 0, 255).astype(np.uint8)
        metrics, g = self.grades(card)
        self.assertEqual(metrics["edges"]["right"]["damage_pct"], 0.0,
                         metrics["edges"]["right"])
        self.assertEqual(g["subgrades"]["edges"], 10.0)
        self.assertFalse(any(f["label"] == "Right edge wear" for f in metrics["findings"]))

    def test_a_shallow_background_corner_triangle_is_not_wear(self):
        # A small triangular mat-coloured corner (a little under 1 mm high on
        # the rectified card) is background at the card edge, not a chip.
        card = self.card(border_colour=(236, 234, 228)).astype(np.float32)
        h, w = card.shape[:2]
        for dy in range(18):
            width = 18 - dy
            card[h - 1 - dy, w - width:w] = synth.MAT
        card = np.clip(card, 0, 255).astype(np.uint8)
        metrics, g = self.grades(card)
        self.assertEqual(metrics["corners"]["br"]["damage_pct"], 0.0, metrics["corners"]["br"])
        self.assertEqual(g["subgrades"]["corners"], 10.0)

    def test_a_wide_uniform_strong_edge_strip_is_wear(self):
        # A brighter strip along the whole edge is damage at every width, not
        # only when it is too thin to resemble a printed band.
        for width in (10, 15, 20, 30, 40):
            with self.subTest(width=width):
                card = self.card(border_colour=(96, 98, 104)).astype(np.float32)
                card[:, -width:] += 40.0
                metrics, g = self.grades(np.clip(card, 0, 255).astype(np.uint8))
                self.assertGreater(metrics["edges"]["right"]["damage_pct"], 0.0)
                self.assertLess(g["subgrades"]["edges"], 10.0)

    def test_a_large_colour_loss_patch_on_the_edge_is_wear(self):
        # A patch on the outer edge that stops before the guide line is damage,
        # even when it is as large as a printed colour block.
        for width in (30, 40, 60):
            with self.subTest(width=width):
                card = self.card(border_colour=(96, 98, 104)).astype(np.float32)
                card[400:480, 0:width] = (244, 232, 211)
                metrics, g = self.grades(np.clip(card, 0, 255).astype(np.uint8))
                self.assertGreater(metrics["edges"]["left"]["damage_pct"], 0.0)
                self.assertLess(g["subgrades"]["edges"], 10.0)

    def test_colour_noise_on_a_clean_border_is_not_wear(self):
        # A phone photo or a JPEG save leaves chroma noise on the border: the
        # hue of one pixel swings far from its neighbour while the colour itself
        # hardly moves. That noise is not a colour break and must not mark wear
        # or lower a grade; a real colour break still counts (see
        # test_colour_break_in_the_border_is_wear).
        card = self.card(borders=(100, 100, 100, 100), border_colour=(96, 98, 104))
        base = card.astype(np.float32)
        for sigma in (8.0, 12.0):
            rng = np.random.default_rng(12)
            shift = rng.normal(0.0, sigma, base.shape)
            noisy = base + shift - shift.mean(axis=2)[..., None]
            metrics, g = self.grades(np.clip(noisy, 0, 255).astype(np.uint8))
            for name, item in metrics["corners"].items():
                self.assertLess(item["damage_pct"], 0.2, (sigma, name))
            for name, item in metrics["edges"].items():
                self.assertLess(item["damage_pct"], 0.2, (sigma, name))
            self.assertFalse(any(f["kind"] in ("corner", "edge") for f in metrics["findings"]), sigma)
            self.assertEqual(g["subgrades"]["corners"], 10.0, sigma)
            self.assertEqual(g["subgrades"]["edges"], 10.0, sigma)

    def test_a_scuff_on_the_border_is_wear(self):
        card = self.card().astype(np.float32)
        synth.draw_line(card, (10, 400), (16, 900), 4.0, (196, 190, 178))
        metrics, g = self.grades(np.clip(card, 0, 255).astype(np.uint8))
        self.assertGreater(metrics["edges"]["left"]["damage_pct"], 1.0)
        self.assertLess(g["subgrades"]["edges"], 9.5)

    def test_a_printed_band_on_the_border_is_not_wear(self):
        card = self.card().astype(np.float32)
        card[0:110, 0:300] = np.array([248, 212, 40], np.float32)
        metrics, g = self.grades(np.clip(card, 0, 255).astype(np.uint8))
        self.assertEqual(g["subgrades"]["corners"], 10.0)
        self.assertEqual(g["subgrades"]["edges"], 10.0)
        for corner in metrics["corners"].values():
            self.assertLess(corner["damage_pct"], 1.0)

    def test_a_chip_is_still_wear(self):
        metrics, g = self.grades(self.card(chip=("tl", 40)))
        self.assertLess(g["subgrades"]["corners"], 9.5)
        self.assertGreater(metrics["corners"]["tl"]["damage_pct"], 0.5)

    FAINT = (114, 116, 122)

    def marked(self, marks, colour=(236, 234, 228)):
        """A grey-bordered card with deviation rectangles ((x0, x1), (y0, y1))."""
        card = self.card(border_colour=(96, 98, 104)).astype(np.float32)
        for (x0, x1), (y0, y1) in marks:
            card[y0:y1, x0:x1] = colour
        return np.clip(card, 0, 255).astype(np.uint8)

    SIDES = {
        "left": (5, 400, True),
        "right": (1054, 400, True),
        "top": (400, 5, False),
        "bottom": (400, 1486, False),
    }

    def side_mark(self, side, start, length):
        x0, y0, vertical = self.SIDES[side]
        if vertical:
            return (x0, x0 + 20), (start, start + length)
        return (start, start + length), (y0, y0 + 20)

    def test_one_or_two_faint_deviations_in_a_row_on_a_side_are_skipped(self):
        for side in self.SIDES:
            for along in (1, 2):
                metrics, g = self.grades(self.marked([self.side_mark(side, 400, along)], self.FAINT))
                self.assertEqual(metrics["edges"][side]["damage_pct"], 0.0, (side, along))
                self.assertFalse(any(f["kind"] == "edge" for f in metrics["findings"]), (side, along))
                self.assertEqual(g["subgrades"]["edges"], 10.0)
        # two single deviations apart are still only one in a row each
        marks = [self.side_mark("left", 400, 1), self.side_mark("left", 410, 1)]
        metrics, _ = self.grades(self.marked(marks, self.FAINT))
        self.assertEqual(metrics["edges"]["left"]["damage_pct"], 0.0)
        self.assertFalse(metrics["findings"])

    def test_a_short_faint_run_is_skipped_and_a_strong_shorter_one_counts(self):
        labels = {"left": "Left", "right": "Right", "top": "Top", "bottom": "Bottom"}
        strong = (236, 234, 228)
        for side in self.SIDES:
            # three faint rows in a row are under the 10 px run threshold
            metrics, g = self.grades(self.marked([self.side_mark(side, 400, 3)], self.FAINT))
            self.assertEqual(metrics["edges"][side]["damage_pct"], 0.0, side)
            self.assertFalse(any(f["label"] == "%s edge wear" % labels[side]
                                 for f in metrics["findings"]), side)
            self.assertEqual(g["subgrades"]["edges"], 10.0, side)
            # the same short run, clearly discoloured, still counts
            metrics, _ = self.grades(self.marked([self.side_mark(side, 400, 3)], strong))
            self.assertGreater(metrics["edges"][side]["damage_pct"], 0.0, side)
            self.assertTrue(
                any(f["label"] == "%s edge wear" % labels[side] for f in metrics["findings"]),
                side,
            )
        # a skipped pair beside a counted run on the same side stays skipped
        card = self.marked([self.side_mark("left", 400, 3)], strong).astype(np.float32)
        (x0, x1), (y0, y1) = self.side_mark("left", 500, 2)
        card[y0:y1, x0:x1] = self.FAINT
        metrics, _ = self.grades(np.clip(card, 0, 255).astype(np.uint8))
        found = [f for f in metrics["findings"] if f["label"] == "Left edge wear"]
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["count"], 1)

    def test_a_printed_stripe_pattern_on_the_right_border_is_not_wear(self):
        # Like the 1987 sticker: a red and white striped border down the right
        # side, stripes and corners included. The print is not wear.
        card = self.card().astype(np.float32)
        for y in range(0, 1512, 28):
            card[y:y + 14, 980:1080] = (196, 34, 42)
        metrics, g = self.grades(np.clip(card, 0, 255).astype(np.uint8))
        self.assertEqual(metrics["edges"]["right"]["damage_pct"], 0.0)
        for corner in ("tr", "br"):
            self.assertEqual(metrics["corners"][corner]["damage_pct"], 0.0, corner)
        self.assertEqual(g["subgrades"]["edges"], 10.0)
        self.assertEqual(g["subgrades"]["corners"], 10.0)

    def test_a_printed_stripe_or_block_pattern_across_the_border_is_not_wear(self):
        # flat vertical stripes across the right border on a red field
        card = self.card(border_colour=(196, 34, 42)).astype(np.float32)
        for k in range(5):
            card[100:1412, 985 + k * 20:985 + k * 20 + 10] = (242, 238, 226)
        metrics, g = self.grades(np.clip(card, 0, 255).astype(np.uint8))
        self.assertEqual(metrics["edges"]["right"]["damage_pct"], 0.0)
        self.assertEqual(g["subgrades"]["edges"], 10.0)
        # repeated red blocks down a white border
        card = self.card().astype(np.float32)
        for y in range(100, 1412, 40):
            card[y:y + 20, 1000:1080] = (196, 34, 42)
        metrics, g = self.grades(np.clip(card, 0, 255).astype(np.uint8))
        self.assertEqual(metrics["edges"]["right"]["damage_pct"], 0.0)
        self.assertEqual(g["subgrades"]["edges"], 10.0)

    def test_a_printed_block_border_with_an_inner_white_strip_is_not_wear(self):
        # A 1990 Fleer right border: a white strip of border lies along the
        # frame line, then red blocks with white gaps between them. The strip
        # joins every white gap into one comb-shaped piece, so the white
        # pieces do not repeat; read against white, the red blocks repeat
        # cleanly. The blocks and the gaps are print, not edge wear.
        red = (204, 56, 54)
        card = self.card(borders=(214, 69, 87, 60)).astype(np.float32)
        for y in range(132, 1452, 170):
            card[y:y + 100, 1022:1078] = red
        frame = {"left": 214.0, "right": 1080.0 - 69.0, "top": 87.0, "bottom": 1512.0 - 60.0}
        clean = np.clip(card, 0, 255).astype(np.uint8)
        metrics = defects.analyse(clean, synth.MAT, 1.0, frame, corner_as_edge=True)
        g = scales.grade_side({"w": 1080, "h": 1512}, frame, metrics, "bgs")
        self.assertEqual(metrics["edges"]["right"]["damage_pct"], 0.0, metrics["edges"]["right"])
        self.assertFalse(any(f["label"] == "Right edge wear" for f in metrics["findings"]))
        self.assertEqual(g["subgrades"]["edges"], 10.0)
        self.assertEqual(g["subgrades"]["corners"], 10.0)

    def test_a_printed_keyline_on_the_right_border_is_not_wear(self):
        # one solid printed rule down the border, not a repeating motif
        card = self.card().astype(np.float32)
        card[100:1412, 1035:1041] = (196, 34, 42)
        metrics, g = self.grades(np.clip(card, 0, 255).astype(np.uint8))
        self.assertEqual(metrics["edges"]["right"]["damage_pct"], 0.0)
        self.assertEqual(g["subgrades"]["edges"], 10.0)

    def test_a_long_even_colour_band_on_the_edge_is_set_border_not_wear(self):
        # A flat band of one colour running down the border is the set's own
        # border design too, not a scuff. It runs over a quarter of the side
        # and is deeper than a scratch.
        card = self.card().astype(np.float32)
        card[150:1350, 1010:1030] = (196, 34, 42)
        metrics, g = self.grades(np.clip(card, 0, 255).astype(np.uint8))
        self.assertEqual(metrics["edges"]["right"]["damage_pct"], 0.0)
        self.assertFalse(any(f["kind"] == "edge" for f in metrics["findings"]))
        self.assertEqual(g["subgrades"]["edges"], 10.0)

    def test_a_large_even_colour_block_on_the_corner_is_set_border_not_wear(self):
        # A flat colour block over the corner border is printed design too.
        card = self.card().astype(np.float32)
        card[10:70, 1010:1070] = (196, 34, 42)
        metrics, g = self.grades(np.clip(card, 0, 255).astype(np.uint8))
        self.assertEqual(metrics["corners"]["tr"]["damage_pct"], 0.0)
        self.assertEqual(metrics["edges"]["right"]["damage_pct"], 0.0)
        self.assertFalse(any(f["kind"] in ("edge", "corner") for f in metrics["findings"]))
        self.assertEqual(g["subgrades"]["edges"], 10.0)
        self.assertEqual(g["subgrades"]["corners"], 10.0)

    def test_a_corner_scuff_of_even_colour_is_still_wear(self):
        # A scuff 41 rectified px square is wear, not a printed border block.
        card = self.card().astype(np.float32)
        card[0:34, 0:34] = (200, 204, 214)
        metrics, g = self.grades(np.clip(card, 0, 255).astype(np.uint8))
        self.assertGreater(metrics["corners"]["tl"]["damage_pct"], 2.0)
        self.assertLess(g["subgrades"]["corners"], 10.0)

    def test_wear_inside_the_guide_line_is_surface_wear(self):
        # The printed frame line is the guide line. Marks on the picture side
        # of it, from 5 px inside it, are surface wear: they count in the
        # surface stage and are named as spots, never as edge or corner wear.
        card = self.card().astype(np.float32)
        card[100:1412, 100:980] = (70, 80, 100)     # flat printed picture
        specks = [(112, 300), (112, 311), (113, 322), (112, 333), (113, 344),
                  (112, 112), (113, 123), (112, 134), (114, 145), (113, 156)]
        for x, y in specks:
            card[y, x] = (250, 250, 245)
        metrics, g = self.grades(np.clip(card, 0, 255).astype(np.uint8))
        self.assertGreaterEqual(metrics["surface"]["specks"], 8)
        spot = [f for f in metrics["findings"] if f["kind"] == "spot"]
        self.assertTrue(spot, metrics["findings"])
        self.assertTrue(any(f["label"] == "Spots" for f in spot))
        for name, item in metrics["edges"].items():
            self.assertEqual(item["damage_pct"], 0.0, name)
        for name, item in metrics["corners"].items():
            self.assertEqual(item["damage_pct"], 0.0, name)
        self.assertFalse(any(f["kind"] in ("edge", "corner") for f in metrics["findings"]))

    def test_a_scuff_inside_the_guide_line_is_surface_wear(self):
        # A scuff or colour-loss patch on the picture side of the guide line is
        # surface wear: it counts in the surface stage and is named as such.
        card = self.card(border_colour=(96, 98, 104)).astype(np.float32)
        card[100:1412, 100:980] = (70, 80, 100)
        card[300:500, 110:140] = (236, 234, 228)
        metrics, g = self.grades(np.clip(card, 0, 255).astype(np.uint8))
        self.assertEqual(metrics["surface"]["counts"]["scuff"], 1, metrics["surface"])
        self.assertGreater(metrics["surface"]["severity"], 1.0)
        self.assertGreater(metrics["surface"]["area_pct"], 0.1)
        self.assertLess(g["subgrades"]["surface"], 10.0)
        wear = [f for f in metrics["findings"] if f["kind"] == "scuff"]
        self.assertTrue(wear, metrics["findings"])
        self.assertEqual(wear[0]["label"], "Surface wear")
        for name, item in metrics["edges"].items():
            self.assertEqual(item["damage_pct"], 0.0, name)
        for name, item in metrics["corners"].items():
            self.assertEqual(item["damage_pct"], 0.0, name)
        self.assertFalse(any(f["kind"] in ("edge", "corner") for f in metrics["findings"]))

    def test_a_faded_print_patch_is_surface_wear(self):
        # A big flat ink field half washed out by fading: ink that lost its
        # density keeps the hue but is much lighter and paler, and the wash
        # fades into the full ink across a soft edge.
        card = self.card(border_colour=(96, 98, 104)).astype(np.float32)
        card[100:1412, 100:980] = (70, 80, 100)
        ink = np.array([198, 45, 78], np.float32)
        wash = np.array([239, 190, 193], np.float32)
        xx = np.mgrid[150:560, 140:940][1]
        t = np.clip((xx - 500) / 38.0, 0, 1)
        t = t * t * (3 - 2 * t)
        card[150:560, 140:940] = ink + (wash - ink) * t[..., None]
        metrics, g = self.grades(np.clip(card, 0, 255).astype(np.uint8))
        self.assertEqual(metrics["surface"]["counts"]["fade"], 1, metrics["surface"])
        self.assertGreater(metrics["surface"]["severity"], 5.0)
        self.assertLess(g["subgrades"]["surface"], 10.0)
        fade = [f for f in metrics["findings"] if f["kind"] == "fade"]
        self.assertTrue(fade, metrics["findings"])
        self.assertEqual(fade[0]["label"], "Faded print")
        self.assertFalse(any(f["kind"] in ("edge", "corner") for f in metrics["findings"]))

    def test_a_deep_frame_line_leaves_no_blind_strip(self):
        # A border detector that lands on print can put a frame line far inside
        # the card. The strip between the border band and that line must still
        # be measured, or damage there is seen by no stage at all.
        card = self.card(border_colour=(96, 98, 104)).astype(np.float32)
        card[100:1412, 100:980] = (70, 80, 100)
        ink = np.array([198, 45, 78], np.float32)
        wash = np.array([239, 190, 193], np.float32)
        xx = np.mgrid[90:400, 140:940][1]
        t = np.clip((xx - 500) / 38.0, 0, 1)
        t = t * t * (3 - 2 * t)
        card[90:400, 140:940] = ink + (wash - ink) * t[..., None]
        frame = {"left": 100.0, "right": 980.0, "top": 452.0, "bottom": 1412.0}
        metrics = defects.analyse(np.clip(card, 0, 255).astype(np.uint8),
                                  synth.MAT, 1.0, frame, corner_as_edge=True)
        self.assertEqual(metrics["surface"]["counts"]["fade"], 1, metrics["surface"])

    def test_a_two_tone_printed_block_is_not_faded_print(self):
        # Two flat pinkish-red blocks of the same print are design: the pale
        # block keeps too much of the ink's own saturation to be washed out.
        card = self.card(border_colour=(96, 98, 104)).astype(np.float32)
        card[100:1412, 100:980] = (70, 80, 100)
        card[150:560, 140:940] = (198, 45, 78)
        card[150:560, 560:940] = (205, 120, 112)
        metrics, _ = self.grades(np.clip(card, 0, 255).astype(np.uint8))
        self.assertEqual(metrics["surface"]["counts"]["fade"], 0, metrics["surface"])
        self.assertFalse(any(f["kind"] == "fade" for f in metrics["findings"]))

    def test_a_washed_field_that_is_most_of_the_ink_is_faded_print(self):
        # A pale wash can cover more of the card than the ink that is still
        # full. The full ink is then a smaller share of the flat colour and
        # must still be found to read the wash against.
        card = self.card(border_colour=(96, 98, 104)).astype(np.float32)
        card[100:1412, 100:980] = (70, 80, 100)
        ink = np.array([198, 45, 78], np.float32)
        wash = np.array([218, 106, 119], np.float32)
        xx = np.mgrid[150:560, 140:940][1]
        t = np.clip((840 - xx) / 45.0, 0, 1)
        t = t * t * (3 - 2 * t)
        card[150:560, 140:940] = ink + (wash - ink) * t[..., None]
        metrics, g = self.grades(np.clip(card, 0, 255).astype(np.uint8))
        self.assertEqual(metrics["surface"]["counts"]["fade"], 1, metrics["surface"])
        self.assertLess(g["subgrades"]["surface"], 10.0)

    def test_a_printed_pale_colour_field_is_design_not_faded_print(self):
        # A card that is meant to be coloured this way: a pale printed field
        # next to a full-strength band of the same hue, joined by a crisp print
        # edge. It is design, not ink that lost density.
        card = self.card(border_colour=(96, 98, 104)).astype(np.float32)
        card[100:1412, 100:980] = (70, 80, 100)
        card[150:900, 140:940] = (239, 190, 193)
        card[150:300, 140:940] = (198, 45, 78)
        metrics, g = self.grades(np.clip(card, 0, 255).astype(np.uint8))
        self.assertEqual(metrics["surface"]["counts"]["fade"], 0, metrics["surface"])
        self.assertFalse(any(f["kind"] == "fade" for f in metrics["findings"]))
        self.assertEqual(g["subgrades"]["surface"], 10.0)

    def test_a_lighter_printed_band_away_from_full_ink_is_not_faded_print(self):
        # A tint band printed in its own colour, with no full ink beside it, is
        # part of the design and not a washed patch of another ink field.
        card = self.card(border_colour=(96, 98, 104)).astype(np.float32)
        card[100:1412, 100:980] = (70, 80, 100)
        card[150:560, 140:440] = (198, 45, 78)
        card[800:900, 140:940] = (218, 106, 119)
        metrics, _ = self.grades(np.clip(card, 0, 255).astype(np.uint8))
        self.assertEqual(metrics["surface"]["counts"]["fade"], 0, metrics["surface"])

    def test_a_narrow_scuff_inside_the_guide_line_is_surface_wear(self):
        # A thin wear patch just inside a normal guide line still counts.
        card = self.card(border_colour=(96, 98, 104)).astype(np.float32)
        card[100:1412, 100:980] = (70, 80, 100)
        card[300:500, 106:116] = (236, 234, 228)
        metrics, _ = self.grades(np.clip(card, 0, 255).astype(np.uint8))
        self.assertEqual(metrics["surface"]["counts"]["scuff"], 1, metrics["surface"])
        self.assertTrue(any(f["label"] == "Surface wear" for f in metrics["findings"]))
        self.assertFalse(any(f["kind"] in ("edge", "corner") for f in metrics["findings"]))

    def _white_tips(self, card, rows, into_picture=True, inside=0):
        for y0 in rows:
            for k in range(24):
                depth = max(1, int(round(18 * (1.0 - k / 24.0))))
                if into_picture:
                    card[y0 + k, 980 - inside - depth:981 - inside] = (250, 250, 245)
                else:
                    card[y0 + k, 980:980 + depth] = (250, 250, 245)

    def test_four_white_tips_pointing_into_the_picture_take_one_point(self):
        # Bright white tips that start on the inner border line and point into
        # the picture are edge wear. Four tips take one edge grade point.
        card = self.card(border_colour=(96, 98, 104)).astype(np.float32)
        card[100:1412, 100:980] = (70, 80, 100)
        self._white_tips(card, (300, 500, 700, 900))
        metrics, g = self.grades(np.clip(card, 0, 255).astype(np.uint8))
        self.assertEqual(metrics["edges"]["right"]["white_tips"], 4,
                         metrics["edges"]["right"])
        self.assertEqual(metrics["edges"]["right"]["tip_deduction"], 1.0,
                         metrics["edges"]["right"])
        self.assertEqual(g["subgrades"]["edges"], 9.0, g["subgrades"])
        self.assertEqual(g["edges"]["worst"], "right", g["edges"])
        self.assertEqual(metrics["surface"]["counts"]["scuff"], 0, metrics["surface"])
        self.assertTrue(any(f["label"] == "Right edge wear" for f in metrics["findings"]))
        self.assertFalse(any(f["label"] == "Surface wear" for f in metrics["findings"]))

    def test_three_white_tips_on_one_edge_take_half_a_point(self):
        # Three tips on one edge are edge wear and take 0.5 edge grade point.
        card = self.card(border_colour=(96, 98, 104)).astype(np.float32)
        card[100:1412, 100:980] = (70, 80, 100)
        self._white_tips(card, (300, 500, 700))
        metrics, g = self.grades(np.clip(card, 0, 255).astype(np.uint8))
        self.assertEqual(metrics["edges"]["right"]["white_tips"], 3,
                         metrics["edges"]["right"])
        self.assertEqual(metrics["edges"]["right"]["tip_deduction"], 0.5,
                         metrics["edges"]["right"])
        self.assertEqual(g["subgrades"]["edges"], 9.5, g["subgrades"])
        self.assertTrue(any(f["label"] == "Right edge wear" for f in metrics["findings"]))

    def test_white_tips_are_not_seen_below_16x(self):
        # At the 10x grading view (source_scale 1.0) the photo has too little
        # detail for white tips, so they are not seen at all.
        card = self.card(border_colour=(96, 98, 104)).astype(np.float32)
        card[100:1412, 100:980] = (70, 80, 100)
        self._white_tips(card, (300, 500, 700, 900))
        metrics, g = self.grades(np.clip(card, 0, 255).astype(np.uint8), source_scale=1.0)
        self.assertEqual(metrics["edges"]["right"]["white_tips"], 0,
                         metrics["edges"]["right"])
        self.assertEqual(g["subgrades"]["edges"], 10.0, g["subgrades"])
        self.assertFalse(any(f["kind"] in ("edge", "corner") for f in metrics["findings"]))

    def test_two_white_tips_on_one_edge_are_not_edge_wear(self):
        # Two tips are too few to show edge wear.
        card = self.card(border_colour=(96, 98, 104)).astype(np.float32)
        card[100:1412, 100:980] = (70, 80, 100)
        self._white_tips(card, (300, 500))
        metrics, g = self.grades(np.clip(card, 0, 255).astype(np.uint8))
        self.assertEqual(metrics["edges"]["right"]["white_tips"], 0,
                         metrics["edges"]["right"])
        self.assertEqual(metrics["edges"]["right"]["damage_pct"], 0.0,
                         metrics["edges"]["right"])
        self.assertEqual(g["subgrades"]["edges"], 10.0, g["subgrades"])
        self.assertFalse(any(f["kind"] in ("edge", "corner") for f in metrics["findings"]))

    def test_white_tips_pointing_into_the_border_are_not_edge_wear(self):
        # A tip that points back into the border band does not count, even when
        # many show on one edge far from the outer cut edge.
        card = self.card(border_colour=(96, 98, 104)).astype(np.float32)
        card[100:1412, 100:980] = (70, 80, 100)
        self._white_tips(card, (300, 500, 700, 900), into_picture=False)
        metrics, g = self.grades(np.clip(card, 0, 255).astype(np.uint8))
        self.assertEqual(metrics["edges"]["right"]["white_tips"], 0,
                         metrics["edges"]["right"])
        self.assertEqual(metrics["edges"]["right"]["damage_pct"], 0.0,
                         metrics["edges"]["right"])
        self.assertEqual(g["subgrades"]["edges"], 10.0, g["subgrades"])
        self.assertFalse(any(f["kind"] in ("edge", "corner") for f in metrics["findings"]))

    def test_white_tips_two_px_inside_the_frame_line_are_edge_wear(self):
        # Tips that start within two pixels of the inner border line count as
        # edge wear, while one five pixels inside stays surface wear (test below).
        card = self.card(border_colour=(96, 98, 104)).astype(np.float32)
        card[100:1412, 100:980] = (70, 80, 100)
        self._white_tips(card, (300, 500, 700, 900), inside=2)
        metrics, g = self.grades(np.clip(card, 0, 255).astype(np.uint8))
        self.assertEqual(metrics["edges"]["right"]["white_tips"], 4,
                         metrics["edges"]["right"])
        self.assertEqual(g["subgrades"]["edges"], 9.0, g["subgrades"])
        self.assertEqual(metrics["surface"]["counts"]["scuff"], 0, metrics["surface"])
        self.assertTrue(any(f["label"] == "Right edge wear" for f in metrics["findings"]))

    def test_white_scuff_at_five_px_inside_the_guide_line_is_surface_wear(self):
        # Bright white wear starts 5 px inside the line and must not be hidden
        # as glare or dropped for touching the edge of the printed area.
        card = self.card(border_colour=(96, 98, 104)).astype(np.float32)
        card[100:1412, 100:980] = (70, 80, 100)
        card[200:400, 105:125] = (250, 250, 245)
        metrics, _ = self.grades(np.clip(card, 0, 255).astype(np.uint8))
        self.assertEqual(metrics["surface"]["counts"]["scuff"], 1, metrics["surface"])
        self.assertTrue(any(f["label"] == "Surface wear" for f in metrics["findings"]))
        for name, item in metrics["edges"].items():
            self.assertEqual(item["damage_pct"], 0.0, name)
        for name, item in metrics["corners"].items():
            self.assertEqual(item["damage_pct"], 0.0, name)
        self.assertFalse(any(f["kind"] in ("edge", "corner") for f in metrics["findings"]))

    def test_a_print_highlight_near_the_guide_line_is_not_surface_wear(self):
        # A lighter patch that matches the print around it is design, not wear,
        # even when the wider band ground sits a little further away.
        card = self.card(border_colour=(96, 98, 104)).astype(np.float32)
        card[100:1412, 100:980] = (220, 215, 200)
        card[300:451, 105:154] = (227, 222, 207)
        card[350:401, 119:140] = (236, 231, 216)
        metrics, _ = self.grades(np.clip(card, 0, 255).astype(np.uint8))
        self.assertEqual(metrics["surface"]["counts"]["scuff"], 0, metrics["surface"])
        self.assertFalse(any(f["label"] == "Surface wear" for f in metrics["findings"]))

    def test_a_coloured_scuff_at_five_px_inside_the_guide_line_is_surface_wear(self):
        # A saturated mark that starts 5 px inside the line is wear too; colour
        # alone must not mark it as printed border.
        card = self.card(border_colour=(96, 98, 104)).astype(np.float32)
        card[100:1412, 100:980] = (70, 80, 100)
        card[300:500, 105:125] = (180, 40, 40)
        metrics, _ = self.grades(np.clip(card, 0, 255).astype(np.uint8))
        self.assertEqual(metrics["surface"]["counts"]["scuff"], 1, metrics["surface"])
        self.assertTrue(any(f["label"] == "Surface wear" for f in metrics["findings"]))
        for name, item in metrics["edges"].items():
            self.assertEqual(item["damage_pct"], 0.0, name)
        for name, item in metrics["corners"].items():
            self.assertEqual(item["damage_pct"], 0.0, name)

    def test_a_dark_solid_scuff_inside_the_guide_line_is_surface_wear(self):
        # A filled dark patch is wear, not a scratch outline. Its own relief
        # pair must not hide it from the surface-wear stage.
        for x0, x1 in ((110, 140), (105, 125)):
            with self.subTest(x0=x0):
                card = self.card(border_colour=(96, 98, 104)).astype(np.float32)
                card[100:1412, 100:980] = (70, 80, 100)
                card[300:500, x0:x1] = (30, 30, 35)
                metrics, _ = self.grades(np.clip(card, 0, 255).astype(np.uint8))
                self.assertEqual(metrics["surface"]["counts"]["scuff"], 1, metrics["surface"])
                self.assertEqual(metrics["surface"]["counts"]["scratch"], 0)
                self.assertTrue(any(f["label"] == "Surface wear" for f in metrics["findings"]))
                self.assertFalse(any(f["label"] == "Scratch" for f in metrics["findings"]))

    def test_a_fish_eye_in_a_guide_band_is_only_a_fish_eye(self):
        # A fish eye near the frame line sits in the surface-wear band. It is a
        # fish eye, and must not also count as a scuff.
        card = self.card().astype(np.float32)
        card[100:1412, 100:980] = (70, 80, 100)
        cx, cy, core_r, halo = 125, 400, 5, 4
        pad = core_r + halo + 2
        ys, xs = np.mgrid[cy - pad:cy + pad + 1, cx - pad:cx + pad + 1]
        dist = np.hypot(xs - cx, ys - cy)
        patch = card[cy - pad:cy + pad + 1, cx - pad:cx + pad + 1]
        patch[dist <= core_r + halo] = (242, 240, 232)
        patch[dist <= core_r] = (20, 20, 24)
        metrics, _g = self.grades(np.clip(card, 0, 255).astype(np.uint8))
        surface = metrics["surface"]
        self.assertEqual(surface["counts"]["fish_eye"], 1, surface)
        self.assertEqual(surface["counts"]["scuff"], 0, surface)
        self.assertEqual(surface["count"], 1, surface)
        self.assertAlmostEqual(surface["severity"], defects.FISH_EYE_SEVERITY, places=2)
        self.assertTrue(any(f["kind"] == "fish_eye" and f["label"] == "Fish eye"
                            for f in metrics["findings"]), metrics["findings"])
        self.assertFalse(any(f["label"] == "Surface wear" for f in metrics["findings"]))

    def test_border_wear_does_not_go_inside_a_near_edge_guide_line(self):
        # A card with almost no printed border has its guide line near the card
        # edge. A bright mark inside that line is surface wear, not edge wear.
        base, _ = synth.make_card(1080, borders=(0, 0, 0, 0))
        card = base.astype(np.float32)
        card[300:500, 5:14] = (240, 238, 230)
        frame = {"left": 6.0, "right": 1074.0, "top": 6.0, "bottom": 1506.0}
        metrics = defects.analyse(np.clip(card, 0, 255).astype(np.uint8),
                                  synth.MAT, 1.0, frame, corner_as_edge=True)
        for name, item in metrics["edges"].items():
            self.assertEqual(item["damage_pct"], 0.0, name)
        for name, item in metrics["corners"].items():
            self.assertEqual(item["damage_pct"], 0.0, name)
        self.assertFalse(any(f["kind"] in ("edge", "corner") for f in metrics["findings"]))

    def test_a_long_straight_scuff_on_the_border_is_wear(self):
        # A real 4 px scuff can run straight and long; only a high-contrast
        # rule that runs almost the whole side is a printed keyline.
        card = self.card().astype(np.float32)
        synth.draw_line(card, (1054, 200), (1054, 1200), 4.0, (196, 190, 178))
        metrics, g = self.grades(np.clip(card, 0, 255).astype(np.uint8))
        self.assertGreater(metrics["edges"]["right"]["damage_pct"], 1.0)
        self.assertLess(g["subgrades"]["edges"], 9.5)

    def thin_band(self, side, start, length, depth=6):
        x0, y0, vertical = self.SIDES[side]
        if vertical:
            return (x0, x0 + depth), (start, start + length)
        return (start, start + length), (y0, y0 + depth)

    def test_a_faint_band_that_runs_along_a_side_is_light(self):
        # A faint change (below 2.5 times the damage threshold) that runs
        # without a break for 10 px or more along an edge is the light, not
        # wear: no mark, no grade cost, corner ends included.
        for side in self.SIDES:
            band = self.thin_band(side, 300, 200)
            metrics, g = self.grades(self.marked([band], self.FAINT))
            self.assertEqual(metrics["edges"][side]["damage_pct"], 0.0, side)
            self.assertFalse(metrics["findings"], side)
            self.assertEqual(g["subgrades"]["edges"], 10.0, side)
            # the same band, clearly discoloured, is still wear
            metrics, g = self.grades(self.marked([band], (150, 152, 158)))
            self.assertGreater(metrics["edges"][side]["damage_pct"], 0.0, side)
            self.assertTrue(
                any(f["label"] == "%s edge wear" % side.title() for f in metrics["findings"]), side
            )
            # a faint band shorter than 10 px is skipped as a cut fleck
            metrics, _ = self.grades(self.marked([self.thin_band(side, 300, 9)], self.FAINT))
            self.assertEqual(metrics["edges"][side]["damage_pct"], 0.0, side)
            # a faint run the other way (deep across the border, 6 px along the
            # side) is under the 10 px run threshold, so it does not count either
            x0, y0, vertical = self.SIDES[side]
            across = ((x0, x0 + 30), (y0, y0 + 6)) if vertical else ((x0, x0 + 6), (y0, y0 + 30))
            metrics, _ = self.grades(self.marked([across], self.FAINT))
            self.assertEqual(metrics["edges"][side]["damage_pct"], 0.0, side)
        # a faint band that runs through the corner zones is light there too
        metrics, g = self.grades(self.marked([((0, 1080), (5, 11))], self.FAINT))
        self.assertEqual(metrics["edges"]["top"]["damage_pct"], 0.0)
        for corner in ("tl", "tr"):
            self.assertEqual(metrics["corners"][corner]["damage_pct"], 0.0, corner)
        self.assertFalse(metrics["findings"])
        self.assertEqual(g["subgrades"]["corners"], 10.0)

    def test_a_two_colour_printed_stripe_pattern_is_not_wear_or_a_fold(self):
        # red and blue stripes touch with no border colour between them
        card = self.card().astype(np.float32)
        for k in range(10):
            card[0:1512, 980 + k * 10:990 + k * 10] = (196, 34, 42) if k % 2 == 0 else (30, 58, 138)
        metrics, g = self.grades(np.clip(card, 0, 255).astype(np.uint8))
        self.assertEqual(g["subgrades"]["edges"], 10.0)
        self.assertEqual(g["subgrades"]["corners"], 10.0)
        for name, corner in metrics["corners"].items():
            self.assertLessEqual(corner.get("bend_score", 0.0), defects.BEND_MIN_SCORE, name)

    def test_a_printed_stripe_border_on_each_side_is_not_wear(self):
        for side in ("left", "right", "top", "bottom"):
            card = self.card().astype(np.float32)
            if side in ("left", "right"):
                x0, x1 = (0, 100) if side == "left" else (980, 1080)
                for y in range(0, 1512, 28):
                    card[y:y + 14, x0:x1] = (196, 34, 42)
            else:
                y0, y1 = (0, 100) if side == "top" else (1412, 1512)
                for x in range(0, 1080, 28):
                    card[y0:y1, x:x + 14] = (196, 34, 42)
            metrics, g = self.grades(np.clip(card, 0, 255).astype(np.uint8))
            self.assertEqual(g["subgrades"]["edges"], 10.0, side)
            self.assertEqual(g["subgrades"]["corners"], 10.0, side)

    def test_a_real_scuff_still_counts_beside_a_printed_pattern(self):
        card = self.card().astype(np.float32)
        for y in range(0, 1512, 28):
            card[y:y + 14, 980:1080] = (196, 34, 42)
        synth.draw_line(card, (10, 400), (16, 900), 4.0, (196, 190, 178))
        metrics, g = self.grades(np.clip(card, 0, 255).astype(np.uint8))
        self.assertEqual(metrics["edges"]["right"]["damage_pct"], 0.0)
        self.assertGreater(metrics["edges"]["left"]["damage_pct"], 1.0)
        self.assertLess(g["subgrades"]["edges"], 9.5)

    def test_a_strong_single_deviation_counts_as_wear(self):
        for side in self.SIDES:
            metrics, _ = self.grades(self.marked([self.side_mark(side, 400, 1)]))
            self.assertGreater(metrics["edges"][side]["damage_pct"], 0.0, side)
        metrics, _ = self.grades(self.marked([self.side_mark("left", 400, 2)]))
        self.assertGreater(metrics["edges"]["left"]["damage_pct"], 0.0)
        # The cutoff is 2.5 times the 24-level threshold: a residual of 52 is
        # skipped, a residual of 62 counts.
        metrics, _ = self.grades(self.marked([self.side_mark("left", 400, 1)], (126, 128, 134)))
        self.assertEqual(metrics["edges"]["left"]["damage_pct"], 0.0)
        metrics, _ = self.grades(self.marked([self.side_mark("left", 400, 1)], (132, 134, 140)))
        self.assertGreater(metrics["edges"]["left"]["damage_pct"], 0.0)

    def test_a_uniform_weak_deviation_along_a_whole_side_scores_ten(self):
        # An endless +1: every cross-section of the side has the same small
        # offset. It is a measure offset, not wear, so the side and its
        # corners score 10.
        for side in ("left", "right", "top", "bottom"):
            card = self.card(border_colour=(96, 98, 104)).astype(np.float32)
            if side == "left":
                card[:, 0:10] += 18.0
            elif side == "right":
                card[:, -10:] += 18.0
            elif side == "top":
                card[:10, :] += 18.0
            else:
                card[-10:, :] += 18.0
            metrics, g = self.grades(np.clip(card, 0, 255).astype(np.uint8))
            self.assertEqual(metrics["edges"][side]["damage_pct"], 0.0, side)
            self.assertEqual(g["subgrades"]["edges"], 10.0, side)
            self.assertEqual(g["subgrades"]["corners"], 10.0, side)
            self.assertFalse(metrics["findings"], side)

    def test_a_uniform_strong_deviation_along_a_whole_side_still_counts(self):
        card = self.card(border_colour=(96, 98, 104)).astype(np.float32)
        card[:, -10:] += 40.0
        metrics, g = self.grades(np.clip(card, 0, 255).astype(np.uint8))
        self.assertGreater(metrics["edges"]["right"]["damage_pct"], 0.0)
        self.assertLess(g["subgrades"]["edges"], 10.0)

    def test_a_uniform_weak_side_and_a_faint_patch_read_as_light_but_clear_marks_count(self):
        # The uniform offset is one faint band along the edge; a faint patch
        # inward of it is another. Both are continuous and not clearly off the
        # border colour, so both are light and the right edge scores 10. A
        # clearly discoloured patch on the same side is wear, and a weak mark
        # in the corner (not part of an edge band) is still corner wear.
        card = self.card(border_colour=(96, 98, 104)).astype(np.float32)
        card[:, -10:] += 18.0
        card[400:420, 1035:1074] = self.FAINT
        card[30:60, 1040:1060] = self.FAINT
        metrics, g = self.grades(np.clip(card, 0, 255).astype(np.uint8))
        self.assertEqual(metrics["edges"]["right"]["damage_pct"], 0.0)
        self.assertFalse(any(f["label"] == "Right edge wear" for f in metrics["findings"]))
        self.assertEqual(g["subgrades"]["edges"], 10.0)
        self.assertGreater(metrics["corners"]["tr"]["damage_pct"], 0.0)
        card[500:520, 1035:1074] = (150, 152, 158)
        metrics, g = self.grades(np.clip(card, 0, 255).astype(np.uint8))
        self.assertGreater(metrics["edges"]["right"]["damage_pct"], 0.0)
        self.assertTrue(any(f["label"] == "Right edge wear" for f in metrics["findings"]))
        self.assertLess(g["subgrades"]["edges"], 10.0)
        self.assertGreater(metrics["corners"]["tr"]["damage_pct"], 0.0)


class TestColourMap(unittest.TestCase):
    """The colour map: contour bands of flat-ink colour change, 8 levels up."""

    GREY = (96, 98, 104)
    BORDERS = (100, 100, 100, 100)

    def card(self):
        return synth.make_card(1080, borders=self.BORDERS, border_colour=self.GREY)[0]

    def map_of(self, card):
        return defects.colour_map(defects.build_context(card, synth.MAT, 1.0))

    def overlay(self, cm):
        self.assertTrue(cm["overlay"].startswith("data:image/png;base64,"))
        raw = base64.b64decode(cm["overlay"].split(",")[1])
        return np.asarray(Image.open(io.BytesIO(raw)).convert("RGBA"))

    def test_the_map_starts_at_eight_levels_and_a_clean_border_is_empty(self):
        cm = self.map_of(self.card())
        self.assertEqual(cm["level"], 8)
        rgba = self.overlay(cm)
        self.assertEqual(rgba.shape, (1512, 1080, 4))
        self.assertGreater(cm["measured_pct"], 50.0)
        self.assertEqual(int((rgba[200:1300, 20:80, 3] > 0).sum()), 0)

    def test_a_faint_mark_on_flat_ink_is_contoured_in_bands(self):
        card = self.card().astype(np.float32)
        card[300:330, 40:70] += 14.0   # 24 colour levels on the grey border
        cm = self.map_of(np.clip(card, 0, 255).astype(np.uint8))
        rgba = self.overlay(cm)
        inside = rgba[300:330, 40:70]
        self.assertGreater(int((inside[..., 3] > 0).sum()), 300)
        allowed = [tuple(c) for c in defects.COLOUR_BANDS] + [(255, 255, 255)]
        for px in inside[inside[..., 3] > 0]:
            self.assertIn(tuple(int(v) for v in px[:3]), allowed)
        self.assertGreater(cm["pct"], 0.0)

    def test_a_mark_under_eight_levels_is_not_contoured(self):
        card = self.card().astype(np.float32)
        card[300:330, 40:70] += 4.0    # 7 colour levels: under the first contour
        cm = self.map_of(np.clip(card, 0, 255).astype(np.uint8))
        rgba = self.overlay(cm)
        self.assertEqual(int((rgba[300:330, 40:70, 3] > 0).sum()), 0)

    def test_a_wide_faded_block_on_the_border_shows_its_contour(self):
        card = self.card().astype(np.float32)
        card[600:850, 30:90] += 16.0   # 28 colour levels over a 250 x 60 block
        cm = self.map_of(np.clip(card, 0, 255).astype(np.uint8))
        rgba = self.overlay(cm)
        self.assertGreater(int((rgba[600:850, 30:90, 3] > 0).sum()), 500)
        self.assertGreater(cm["pct"], 0.0)


class TestNoStrongPixelStays500Free(unittest.TestCase):
    """A capture with nothing big enough to call print must still answer.

    The print/design exclusion is skipped when the border has no strongly
    differing region at all - an almost white card on an almost white bed, a
    blank scan, a card photographed so flat that nothing stands out. That path
    used to raise instead of returning, and the failure surfaced as a generic
    "internal error" with no clue what the photo was.
    """

    def analyse(self, arr):
        return pipeline.analyse_photo(synth.encode(np.ascontiguousarray(arr), fmt="PNG"), "front")

    def test_flat_captures_answer(self):
        cases = {
            "blank white": np.full((700, 500, 3), 255, np.uint8),
            "flat grey": np.full((700, 500, 3), 128, np.uint8),
            "thin strip": np.full((900, 200, 3), 40, np.uint8),
        }
        for name, arr in cases.items():
            with self.subTest(case=name):
                res = self.analyse(arr)
                self.assertFalse(res["measurable"])
                self.assertTrue(res["measure_note"])

    def test_almost_white_card_on_almost_white_bed(self):
        card, _ = synth.make_card(500, borders=(50, 55, 24, 26), round_corners=14)
        washed = card.astype(np.float32) * 0.15 + 210.0
        img = np.full((728, 528, 3), 250.0, np.float32)
        img[14:714, 14:514] = washed
        res = self.analyse(np.clip(img, 0, 255).astype(np.uint8))
        self.assertIn("measurable", res)
        self.assertIn("detection", res)


class TestUnmeasurableCapture(unittest.TestCase):
    """A guessed outline must never turn a perfect card into a 1."""

    def analyse(self, scale):
        card, _ = synth.make_card(900, borders=(60, 90, 46, 46))
        photo = synth.compose(
            card, (1500, 1950), synth.rotated_quad(750, 975, 900 * scale, 1260 * scale)
        )
        return pipeline.analyse_photo(synth.capture(photo), "front")

    def test_good_capture_is_measurable(self):
        res = self.analyse(1.0)
        self.assertTrue(res["measurable"])
        self.assertIsNone(res["measure_note"])

    def test_uncertain_outline_preserves_metrics_and_sets_review_flag(self):
        res = self.analyse(0.35)
        self.assertFalse(res["measurable"])
        self.assertIn("outline", (res["measure_note"] or "").lower())
        graded = pipeline.grade_request(
            {
                "scale": "bgs",
                "sides": {
                    "front": {
                        "rect": res["rect"],
                        "frame": res["frame"],
                        "metrics": res["metrics"],
                        "measurable": res["measurable"],
                        "outline_reliable": res["outline_reliable"],
                    }
                },
            }
        )
        front = graded["sides"]["front"]
        # The low-confidence flag asks for review, but measurements stay authoritative.
        self.assertTrue(front["needs_review"])
        self.assertFalse(front["measurable"])
        self.assertEqual(front["subgrades"]["corners"], scales.severity_grade(
            max(item["severity"] for item in front["corners"]["items"]), "corners"
        ))
        self.assertEqual(front["subgrades"]["edges"], scales.severity_grade(
            max(item["severity"] for item in front["edges"]["items"]), "edges"
        ))
        self.assertEqual(front["subgrades"]["surface"], scales.severity_grade(
            front["surface"]["severity"], "surface"
        ))

    def test_manual_outline_keeps_centering(self):
        res = self.analyse(0.35)
        graded = pipeline.grade_request(
            {
                "scale": "bgs",
                "sides": {
                    "front": {
                        "rect": res["rect"],
                        "frame": res["frame"],
                        "metrics": res["metrics"],
                        "measurable": False,
                        "outline_reliable": True,
                    }
                },
            }
        )
        front = graded["sides"]["front"]
        self.assertIsNotNone(front["subgrades"]["centering"])
        self.assertEqual(front["subgrades"]["corners"], scales.severity_grade(
            max(item["severity"] for item in front["corners"]["items"]), "corners"
        ))
        self.assertTrue(front["needs_review"])


class TestOutlineBow(unittest.TestCase):
    # TL, TR, BR, BL: the order the client sends and the warp reads.
    QUAD = [[100.0, 100.0], [400.0, 100.0], [400.0, 500.0], [100.0, 500.0]]

    @staticmethod
    def midpoint(side):
        mid = (np.asarray(side["p0"]) + np.asarray(side["p1"])) / 2.0
        return mid + np.asarray(side["normal"]) * np.polyval(side["coef"], 0.5)

    def test_top_mark_sags_away_from_the_card(self):
        sides = pipeline._bowed_sides(self.QUAD, [12.0, 0.0, 0.0, 0.0])
        point = self.midpoint(sides["top"])
        self.assertAlmostEqual(point[0], 250.0, delta=1e-6)
        self.assertAlmostEqual(point[1], 88.0, delta=1e-6)

    def test_bottom_mark_sags_down_even_though_its_corners_run_left_to_right(self):
        sides = pipeline._bowed_sides(self.QUAD, [0.0, 0.0, 12.0, 0.0])
        self.assertAlmostEqual(self.midpoint(sides["bottom"])[1], 512.0, delta=1e-6)

    def test_negative_mark_bends_towards_the_card(self):
        sides = pipeline._bowed_sides(self.QUAD, [0.0, -20.0, 0.0, 0.0])
        self.assertAlmostEqual(self.midpoint(sides["right"])[0], 380.0, delta=1e-6)

    def test_depth_is_capped_at_a_fifth_of_the_short_side(self):
        out = pipeline._clamp_outline_bow([500.0, -500.0, 0.0, 0.0], 300.0)
        self.assertEqual(out, [60.0, -60.0, 0.0, 0.0])


class TestApi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import app as app_module

        cls._temp = tempfile.TemporaryDirectory()
        cls._old_data = os.environ.get("CARDER_DATA")
        os.environ["CARDER_DATA"] = cls._temp.name
        app_module.app.config.update(TESTING=True)
        cls.client = app_module.app.test_client()
        cls.user = {"id": "test-user", "email": "test@example.com", "name": "Test User"}
        usage.credit_pass(cls.user)
        with cls.client.session_transaction() as sess:
            sess["user"] = cls.user
            sess["agreed"] = agreements.JOIN_VERSION

    @classmethod
    def tearDownClass(cls):
        if cls._old_data is None:
            os.environ.pop("CARDER_DATA", None)
        else:
            os.environ["CARDER_DATA"] = cls._old_data
        cls._temp.cleanup()

    def test_health(self):
        res = self.client.get("/api/health")
        self.assertEqual(res.status_code, 200)
        body = res.get_json()
        self.assertTrue(body["ok"])
        # the running code reports which build it is, so a half-finished upload
        # can be spotted instead of guessed at
        self.assertRegex(body["build"], r"^[0-9a-f]{8}$")

    def test_analyze_reports_its_build(self):
        card, _ = synth.make_card()
        photo, _ = make_photo(card)
        res = self.client.post(
            "/api/analyze", json={"side": "front", "image": synth.data_url(photo, "PNG")}
        )
        self.assertEqual(res.get_json()["build"], self.client.get("/api/health").get_json()["build"])

    def test_manual_outline_bow_bends_the_rectified_photo(self):
        card, _ = synth.make_card()
        photo, quad = make_photo(card, angle=0.0, perspective=0.0)
        quad = np.asarray(quad).tolist()
        image = synth.data_url(photo, "PNG")
        flat = self.client.post(
            "/api/analyze",
            json={"side": "front", "image": image, "quad": quad, "exact_quad": True},
        )
        self.assertEqual(flat.status_code, 200)
        straight = flat.get_json()
        self.assertEqual(straight["outline_bow"], [0.0, 0.0, 0.0, 0.0])

        bent = self.client.post(
            "/api/analyze",
            json={
                "side": "front", "image": image, "quad": quad, "exact_quad": True,
                "bow": [0, 18, 0, 0],
            },
        )
        self.assertEqual(bent.status_code, 200)
        body = bent.get_json()
        self.assertEqual(body["outline_bow"], [0.0, 18.0, 0.0, 0.0])
        self.assertNotEqual(body["rectified"], straight["rectified"])

    def test_bad_outline_bow_is_rejected(self):
        card, _ = synth.make_card()
        photo, quad = make_photo(card)
        quad = np.asarray(quad).tolist()
        image = synth.data_url(photo, "PNG")
        for bow in ([1, 2, 3], ["x", 0, 0, 0]):
            res = self.client.post(
                "/api/analyze", json={"side": "front", "image": image, "quad": quad, "bow": bow}
            )
            self.assertEqual(res.status_code, 400, bow)

    def test_required_module_list_matches_the_package(self):
        # the check that turns a half-finished upload into a readable error must
        # not itself go stale when a module is added
        import app as app_module

        listed = set(app_module.REQUIRED_MODULES)
        on_disk = {name[:-3] for name in os.listdir(os.path.join(os.path.dirname(app_module.__file__), "grader")) if name.endswith(".py")}
        self.assertEqual(on_disk - listed, set())
        self.assertEqual(app_module._missing_modules(), [])

    def test_index_serves_assets(self):
        res = self.client.get("/grader")
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)
        self.assertIn("stage", html)
        self.assertIn("app.js", html)

    def test_analyze_round_trip(self):
        card, _ = synth.make_card()
        photo, _ = make_photo(card)
        res = self.client.post(
            "/api/analyze", json={"side": "front", "image": synth.data_url(photo, "PNG")}
        )
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True)[:400])
        data = res.get_json()
        for key in ("rect", "frame", "metrics", "rectified", "quality", "colour_map"):
            self.assertIn(key, data)
        self.assertTrue(data["rectified"].startswith("data:image/png;base64,"))
        self.assertEqual(data["colour_map"]["level"], 8)
        self.assertTrue(data["colour_map"]["overlay"].startswith("data:image/png;base64,"))
        self.assertEqual(len(data["quad"]), 4)
        self.assertIn("quota", data)
        self.assertTrue(data["quota"]["unlimited"])
        self.assertIsNone(data["quota"]["remaining_cards"])
        self.assertIn("charged_seconds", data)
        self.assertGreaterEqual(data["charged_seconds"], 0)

        graded = self.client.post(
            "/api/grade",
            json={
                "scale": "psa",
                "sides": {"front": {"rect": data["rect"], "frame": data["frame"], "metrics": data["metrics"]}},
            },
        )
        self.assertEqual(graded.status_code, 200)
        body = graded.get_json()
        self.assertIn("centering", body["sides"]["front"])
        self.assertTrue(body["summary"])
        self.assertIn("quota", body)
        self.assertIn("charged_seconds", body)

    def test_manual_quad_is_honoured(self):
        card, _ = synth.make_card()
        photo, quad = make_photo(card)
        res = self.client.post(
            "/api/analyze",
            json={
                "side": "back",
                "image": synth.data_url(photo, "PNG"),
                "quad": quad.tolist(),
            },
        )
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertFalse(data["detection"]["auto"])
        self.assertLess(
            float(np.max(np.abs(np.array(data["quad"]) - quad))), 0.01
        )
        graded = self.client.post(
            "/api/analyze",
            json={
                "side": "back",
                "image": synth.data_url(photo, "PNG"),
                "quad": quad.tolist(),
                "game": "sports",
                "outline_margin_px": 10,
            },
        )
        self.assertEqual(graded.status_code, 200)
        graded_data = graded.get_json()
        self.assertEqual(graded_data["corner_shape"], "square")
        grading_quad = np.asarray(graded_data["edge_quad"], dtype=float)
        guide_quad = np.asarray(graded_data["quad"], dtype=float)
        np.testing.assert_allclose(guide_quad, detect.expand_quad_outward(grading_quad, 10), atol=0.03)
        np.testing.assert_allclose(grading_quad, data["edge_quad"], atol=0.01)

    def test_manual_outline_adds_five_photo_pixels_once(self):
        photo = np.full((420, 320, 3), 40, dtype=np.uint8)
        photo[50:370, 50:270] = 220
        quad = [[50, 50], [270, 50], [270, 370], [50, 370]]
        res = self.client.post(
            "/api/analyze",
            json={"side": "front", "image": synth.data_url(photo, "PNG"),
                  "quad": quad, "game": "sports", "outline_margin_px": 5},
        )
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True)[:400])
        data = res.get_json()
        refined = detect.refine_outline_in_band(photo, np.asarray(quad, dtype=float))
        expected = detect.expand_quad_outward(refined, 5.0)
        np.testing.assert_allclose(np.asarray(data["edge_quad"]), refined, atol=0.01)
        np.testing.assert_allclose(np.asarray(data["quad"]), expected, atol=0.01)

    def test_buffered_guide_keeps_background_out_of_sports_edge_measurement(self):
        card, _ = synth.make_card(500, borders=(30, 40, 24, 24))
        photo = np.full((760, 560, 3), 30, dtype=np.uint8)
        photo[30:730, 30:530] = card
        edge = [[30, 30], [530, 30], [530, 730], [30, 730]]
        buffered = [[25, 25], [535, 25], [535, 735], [25, 735]]
        results = []
        for quad, margin in ((edge, 0), (edge, 5), (buffered, 0)):
            res = self.client.post("/api/analyze", json={
                "side": "front", "image": synth.data_url(photo, "PNG"),
                "quad": quad, "game": "sports", "outline_margin_px": margin,
            })
            self.assertEqual(res.status_code, 200, res.get_data(as_text=True)[:400])
            results.append(res.get_json())
        for other in results[1:]:
            np.testing.assert_allclose(results[0]["edge_quad"], other["edge_quad"], atol=1.0)
            for side in ("top", "right", "bottom", "left"):
                self.assertLess(abs(results[0]["metrics"]["edges"][side]["damage_pct"]
                                    - other["metrics"]["edges"][side]["damage_pct"]), 1.0)

    def test_bad_requests(self):
        self.assertEqual(self.client.post("/api/analyze", json={}).status_code, 400)
        self.assertEqual(self.client.post("/api/analyze", json={"image": "x" * 80}).status_code, 400)
        res = self.client.post(
            "/api/grade",
            json={
                "sides": {
                    "front": {
                        "rect": {"w": 1080, "h": 1512},
                        "frame": {"left": 900, "right": 100, "top": 10, "bottom": 1500},
                        "metrics": {},
                    }
                }
            },
        )
        self.assertEqual(res.status_code, 422)

    def test_unsupported_payload_rejected(self):
        res = self.client.post("/api/analyze", json={"side": "front", "image": "data:image/png;base64,AAAA"})
        self.assertEqual(res.status_code, 400)

    def test_a_visitor_gets_one_free_card_without_sign_in(self):
        import app as app_module

        anon = app_module.app.test_client()
        res = anon.get("/api/quota")
        self.assertEqual(res.status_code, 200)
        quota = res.get_json()["quota"]
        self.assertTrue(quota["guest"])
        self.assertEqual(usage.GUEST_FREE_CARDS, 1)
        self.assertEqual(quota["free_cards"], usage.GUEST_FREE_CARDS)
        self.assertEqual(quota["remaining_cards"], usage.GUEST_FREE_CARDS)
        # The browser gets a visitor cookie that holds a random 32 hex hash.
        cookie = res.headers.get("Set-Cookie", "")
        self.assertIn("carder_visitor=", cookie)
        self.assertIn("HttpOnly", cookie)
        # The grader page opens for a visitor without sign-in.
        page = anon.get("/grader")
        self.assertEqual(page.status_code, 200)
        self.assertIn("one card free each day", page.get_data(as_text=True))
        # Grading routes check the payload for a visitor.
        res = anon.post("/api/analyze", json={})
        self.assertEqual(res.status_code, 400)
        res = anon.post("/api/grade", json={})
        self.assertNotIn(res.status_code, (401, 402))
        # The old time counter no longer uses a card.
        res = anon.post("/api/usage/time", json={"seconds": 1, "source": "camera"})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json()["quota"]["remaining_cards"], usage.GUEST_FREE_CARDS)

    def test_graded_photo_is_kept_once_in_the_user_folder(self):
        import app as app_module

        client = app_module.app.test_client()
        user = {"id": "photo-user", "email": "photo@example.com", "name": "Photo User"}
        with client.session_transaction() as sess:
            sess["user"] = user
            sess["agreed"] = agreements.JOIN_VERSION
        card, _ = synth.make_card()
        photo, _ = make_photo(card)
        image = synth.data_url(photo, "PNG")
        raw = imaging.decode_data_url(image)
        res = client.post("/api/analyze", json={"side": "front", "image": image})
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True)[:400])
        saved = list(pictures.folder(user["id"]).glob("*"))
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0].suffix, ".webp")
        self.assertNotEqual(saved[0].read_bytes(), raw)
        self.assertTrue(saved[0].read_bytes().startswith(b"RIFF"))
        self.assertEqual(saved[0].read_bytes()[8:12], b"WEBP")
        res = client.post("/api/analyze", json={"side": "back", "image": image})
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True)[:400])
        self.assertEqual(len(list(pictures.folder(user["id"]).glob("*"))), 1)
        # The same exact photo again uses no second free card.
        self.assertEqual(res.get_json()["quota"]["cards_used"], 1)
        self.assertEqual(res.get_json()["quota"]["remaining_cards"], usage.FREE_CARDS - 1)

    def test_stored_photo_is_used_without_uploading_again(self):
        import app as app_module

        client = app_module.app.test_client()
        user = {"id": "photo-reuse", "email": "reuse@example.com", "name": "Reuse User"}
        with client.session_transaction() as sess:
            sess["user"] = user
            sess["agreed"] = agreements.JOIN_VERSION
        card, _ = synth.make_card()
        photo, _ = make_photo(card)
        image = synth.data_url(photo, "PNG")
        raw = imaging.decode_data_url(image)
        saved = pictures.save(user["id"], raw, "front")
        res = client.post("/api/analyze", json={"side": "front", "photo": saved.name})
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True)[:400])
        self.assertEqual(res.get_json()["photo"], saved.name)
        self.assertEqual(len(list(pictures.folder(user["id"]).glob("*"))), 1)
        # A kept photo name wins over an uploaded image in the same request.
        res = client.post("/api/analyze", json={"side": "front", "photo": saved.name,
                                                 "image": "data:image/png;base64,AAAA"})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json()["photo"], saved.name)
        # Other users' names, unknown names and path tricks are not used.
        other = pictures.save("other-photo-reuse", raw, "front")
        for name in (other.name, "missing.png", "../" + saved.name):
            res = client.post("/api/analyze", json={"side": "front", "photo": name})
            self.assertEqual(res.status_code, 400, name)

    def test_live_quota_shows_free_cards_and_the_old_timer_does_not_use_them(self):
        import app as app_module

        client = app_module.app.test_client()
        user = {"id": "timer-user", "email": "timer@example.com", "name": "Timer User"}
        with client.session_transaction() as sess:
            sess["user"] = user
            sess["agreed"] = agreements.JOIN_VERSION

        res = client.get("/api/quota")
        self.assertEqual(res.status_code, 200)
        quota = res.get_json()["quota"]
        self.assertEqual(quota["free_cards"], 4)
        self.assertEqual(quota["remaining_cards"], 4)
        self.assertEqual(quota["free_cards"], usage.GUEST_FREE_CARDS + 3)
        self.assertFalse(quota["unlimited"])

        res = client.post("/api/usage/time", json={"seconds": 5.25, "source": "camera"})
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        body = res.get_json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["quota"]["remaining_cards"], usage.FREE_CARDS)

        for bad in ({"seconds": -1, "source": "camera"},
                    {"seconds": 31, "source": "camera"},
                    {"seconds": "x", "source": "camera"},
                    {"seconds": 1, "source": "other"},
                    {"seconds": 1}):
            res = client.post("/api/usage/time", json=bad)
            self.assertEqual(res.status_code, 400, bad)

        for n in range(usage.FREE_CARDS):
            usage.charge_card(user, "photo%d" % n)
        res = client.post("/api/usage/time", json={"seconds": 1, "source": "centering"})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json()["quota"]["remaining_cards"], 0)

        usage.credit_pass(user)
        res = client.post("/api/usage/time", json={"seconds": 30, "source": "camera"})
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        quota = res.get_json()["quota"]
        self.assertTrue(quota["unlimited"])
        self.assertEqual(quota["unlimited_reason"], "pass")

    def test_grading_stops_when_the_daily_free_cards_are_used(self):
        import app as app_module

        client = app_module.app.test_client()
        user = {"id": "quota-user", "email": "quota@example.com", "name": "Quota User"}
        with client.session_transaction() as sess:
            sess["user"] = user
            sess["agreed"] = agreements.JOIN_VERSION
        card, _ = synth.make_card()
        photo, _ = make_photo(card)
        image = synth.data_url(photo, "PNG")
        # The first 4 different photos work and use the 4 free cards.
        for _n in range(usage.FREE_CARDS):
            res = client.post("/api/analyze", json={"side": "front", "image": image})
            self.assertEqual(res.status_code, 200, res.get_data(as_text=True)[:400])
        self.assertEqual(res.get_json()["quota"]["cards_used"], 1)
        # Repeating that same exact photo stays free, even with no card left.
        res = client.post("/api/analyze", json={"side": "front", "image": image})
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True)[:400])
        self.assertEqual(res.get_json()["quota"]["cards_used"], 1)
        # Fill the day with 4 different photos, then a 5th new photo is refused.
        for n in range(1, usage.FREE_CARDS):
            usage.charge_card(user, "other-photo-%d" % n)
        res = client.post("/api/analyze", json={"side": "front", "image": image})
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True)[:400])
        self.assertEqual(res.get_json()["quota"]["remaining_cards"], 0)

        user2 = {"id": "quota-user2", "email": "quota2@example.com", "name": "Quota Two"}
        with client.session_transaction() as sess:
            sess["user"] = user2
            sess["agreed"] = agreements.JOIN_VERSION
        for n in range(usage.FREE_CARDS):
            usage.charge_card(user2, "used-photo-%d" % n)
        res = client.post("/api/analyze", json={"side": "front", "image": image})
        self.assertEqual(res.status_code, 402)
        body = res.get_json()
        self.assertIn("4 free gradings", body["error"])
        self.assertIn("Join Gold and pay $10 for 30 days of grading and selling", body["error"])
        self.assertEqual(body["quota"]["remaining_cards"], 0)
        self.assertTrue(body["pay_url"])

        usage.credit_pass(user2)
        res = client.post("/api/analyze", json={"side": "front", "image": image})
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True)[:400])
        pass_quota = res.get_json()["quota"]
        self.assertTrue(pass_quota["unlimited"])
        self.assertEqual(pass_quota["unlimited_reason"], "pass")
        self.assertGreater(pass_quota["pass_days_left"], 0)

        owner_client = app_module.app.test_client()
        owner = {"id": "owner-user", "email": "baboonxiv@gmail.com", "name": "Owner"}
        with owner_client.session_transaction() as sess:
            sess["user"] = owner
            sess["agreed"] = agreements.JOIN_VERSION
        for n in range(20):
            usage.charge_card(owner, "owner-photo-%d" % n)
        res = owner_client.post("/api/analyze", json={"side": "front", "image": image})
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True)[:400])
        self.assertTrue(res.get_json()["quota"]["unlimited"])

    def test_visitor_sample_card_opens_free_and_keeps_the_free_card(self):
        import app as app_module

        anon = app_module.app.test_client()
        page = anon.get("/grader").get_data(as_text=True)
        self.assertIn("sample-kareem-abdul-jabbar-sticker.webp", page)
        self.assertIn("BGS 10 Kareem Abdul-Jabbar sticker", page)
        self.assertIn('id="btn-sample"', page)
        self.assertIn("window.SAMPLE_CARD", page)
        # The extra Camera and Upload buttons below the canvas are gone.
        self.assertNotIn('id="btn-camera2"', page)
        self.assertNotIn("Choose file", page)
        # A signed-in account gets no sample card.
        signed_in = self.client.get("/grader").get_data(as_text=True)
        self.assertNotIn("sample-kareem-abdul-jabbar-sticker.webp", signed_in)
        self.assertNotIn("window.SAMPLE_CARD", signed_in)

        path = os.path.join(os.path.dirname(os.path.abspath(app_module.__file__)),
                            "static", app_module.SAMPLE_CARD_NAME)
        with open(path, "rb") as fh:
            raw = fh.read()
        image = "data:image/webp;base64," + base64.b64encode(raw).decode("ascii")

        # The sample grades for a visitor and uses no free card.
        res = anon.post("/api/analyze", json={"side": "front", "image": image})
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True)[:400])
        body = res.get_json()
        self.assertTrue(body.get("sample"))
        self.assertEqual(body["quota"]["cards_used"], 0)
        self.assertEqual(body["quota"]["remaining_cards"], usage.GUEST_FREE_CARDS)
        self.assertNotIn("photo", body)
        self.assertEqual(anon.get("/api/photos").get_json()["photos"], [])

        # The visitor's own card still uses the one free card.
        card, _ = synth.make_card()
        photo, _ = make_photo(card)
        own = synth.data_url(photo, "PNG")
        res = anon.post("/api/analyze", json={"side": "front", "image": own})
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True)[:400])
        self.assertEqual(res.get_json()["quota"]["remaining_cards"], 0)

        # With the free card used, the sample still works; a new own photo does not.
        res = anon.post("/api/analyze", json={"side": "front", "image": image})
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True)[:400])
        self.assertTrue(res.get_json()["sample"])
        self.assertEqual(res.get_json()["quota"]["remaining_cards"], 0)
        photo2, _ = make_photo(card, angle=5.0)
        res = anon.post("/api/analyze", json={"side": "front", "image": synth.data_url(photo2, "PNG")})
        self.assertEqual(res.status_code, 401)


if __name__ == "__main__":
    unittest.main()
