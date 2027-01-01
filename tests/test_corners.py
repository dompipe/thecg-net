"""Corner flaw inspection: tight scans, whitening, blunting, chips, crops.

Every card here is synthetic except the labelled sample-scan checks, which use
the repository's own sample pictures as real tight crops.
"""

from __future__ import annotations

import io
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

from grader import corners, detect, pipeline, scales
from tests import synth
from tests.test_grader import make_photo

ROOT = Path(__file__).resolve().parents[1]
SAMPLES = ROOT / "samples"


def _grade(res):
    return scales.grade_side(res["rect"], res["frame"], res["metrics"], "bgs")


def _rectified(res):
    import base64
    raw = base64.b64decode(res["rectified"].split(",", 1)[1])
    return np.asarray(Image.open(io.BytesIO(raw)).convert("RGB"))


class TestTightScanOutline(unittest.TestCase):
    def test_card_scan_is_recognised_and_keeps_the_outer_border(self):
        card, _ = synth.make_card(500, borders=(36, 40, 28, 28), border_colour=(30, 46, 96))
        self.assertTrue(detect.tight_card_scan(card))
        res = pipeline.analyse_photo(synth.encode(card, fmt="PNG"), "front", game="pokemon")
        self.assertTrue(res["detection"].get("tight_scan"))
        rect = _rectified(res)
        # The outer border of a dark-border scan must survive rectification.
        corner = rect[8:20, 8:20].mean(axis=(0, 1))
        self.assertLess(float(corner[0]), 80.0, corner)
        self.assertGreater(float(corner[2]), 60.0, corner)
        g = _grade(res)
        self.assertEqual(g["subgrades"]["corners"], 10.0)

    def test_card_that_nearly_fills_a_card_shaped_photo_is_not_a_scan(self):
        card, _ = synth.make_card(900, borders=(60, 90, 46, 46))
        quad = synth.rotated_quad(500, 650, card.shape[1], card.shape[0], 1.5, 1.0, 0.01)
        photo = synth.compose(card, (1000, 1300), quad)
        raw = synth.capture(photo, quality=92)
        rgb = np.asarray(Image.open(io.BytesIO(raw)).convert("RGB"))
        self.assertTrue(detect.photo_card_aspect(rgb))
        res = pipeline.analyse_photo(raw, "front", game="pokemon")
        self.assertFalse(res["detection"].get("tight_scan"))
        self.assertFalse(res["border_tilt"]["found"])

    def test_photo_on_a_mat_is_not_treated_as_a_scan(self):
        card, _ = synth.make_card()
        photo, _ = make_photo(card)
        self.assertFalse(detect.tight_card_scan(photo))
        res = pipeline.analyse_photo(synth.encode(photo, 96), "front")
        self.assertFalse(res["detection"].get("tight_scan"))
        for item in res["metrics"]["corners"].values():
            self.assertLess(item["severity"], 2.0)

    def test_sample_sports_scan_keeps_the_printed_outer_border(self):
        raw = (SAMPLES / "sports-107.png").read_bytes()
        rgb = np.asarray(Image.open(io.BytesIO(raw)).convert("RGB"))
        self.assertTrue(detect.tight_card_scan(rgb), "sample scan should read as a tight crop")
        res = pipeline.analyse_photo(raw, "front", game="sports")
        rect = _rectified(res)
        # Fleer red border, not the inner photo window.
        top = rect[6:16, 200:400].mean(axis=(0, 1))
        self.assertGreater(float(top[0]), 140.0, top)
        self.assertLess(float(top[2]), 120.0, top)
        g = _grade(res)
        self.assertGreaterEqual(g["subgrades"]["corners"], 9.5)

    def test_clean_pokemon_scan_is_not_marked_bent(self):
        raw = (SAMPLES / "pokemon-82.png").read_bytes()
        res = pipeline.analyse_photo(raw, "front", game="pokemon")
        self.assertTrue(res["detection"].get("tight_scan"))
        for name, item in res["metrics"]["corners"].items():
            self.assertFalse(item.get("bend_lowered"), "%s %s" % (name, item))
            self.assertLessEqual(float(item.get("bend_score", 0.0)), 8.0, name)
        g = _grade(res)
        self.assertGreaterEqual(g["subgrades"]["corners"], 9.5)


class TestCornerInspection(unittest.TestCase):
    def test_clean_scan_has_corner_crops_and_a_ten(self):
        card, _ = synth.make_card(520, borders=(34, 38, 26, 26), border_colour=(28, 52, 110))
        res = pipeline.analyse_photo(synth.encode(card, fmt="PNG"), "front", game="pokemon")
        views = res.get("corner_views") or {}
        self.assertEqual(sorted(views), ["bl", "br", "tl", "tr"])
        for name, view in views.items():
            self.assertTrue(str(view.get("crop", "")).startswith("data:image/png"), name)
            self.assertTrue(str(view.get("overlay", "")).startswith("data:image/png"), name)
        g = _grade(res)
        self.assertEqual(g["subgrades"]["corners"], 10.0)
        for name, item in res["metrics"]["corners"].items():
            if float(item.get("apex_damage_pct", 0.0)) == 0.0:
                self.assertEqual(float(item["severity"]), 0.0, name)

    def test_whitened_corner_scores_below_a_clean_corner(self):
        card, _ = synth.make_card(520, borders=(34, 38, 26, 26), border_colour=(28, 52, 110))
        worn = card.copy()
        worn[:34, :34] = (232, 232, 228)
        clean = pipeline.analyse_photo(synth.encode(card, fmt="PNG"), "front", game="pokemon")
        dirty = pipeline.analyse_photo(synth.encode(worn, fmt="PNG"), "front", game="pokemon")
        self.assertGreater(
            dirty["metrics"]["corners"]["tl"]["severity"],
            clean["metrics"]["corners"]["tl"]["severity"] + 8.0,
        )
        self.assertGreater(dirty["metrics"]["corners"]["tl"]["whitening_pct"], 8.0)
        self.assertLess(dirty["metrics"]["corners"]["br"]["severity"], 2.0)
        self.assertIn("whitening", dirty["metrics"]["corners"]["tl"].get("flaws") or [])
        g = _grade(dirty)
        self.assertLess(g["subgrades"]["corners"], 9.5)

    def test_one_blunted_corner_is_worse_than_the_others(self):
        card, _ = synth.make_card(560, borders=(40, 44, 30, 30), round_corners=16)
        h, w = card.shape[:2]
        ys, xs = np.mgrid[0:h, 0:w]
        # Extra rounding on the top-right corner only.
        blunt = (xs >= w - 42) & (ys < 42) & (np.hypot(xs - (w - 1 - 42), ys - 42) > 42)
        worn = card.copy()
        worn[blunt] = synth.MAT
        photo, _ = make_photo(worn)
        res = pipeline.analyse_photo(synth.encode(photo, 96), "front", game="pokemon")
        tr = res["metrics"]["corners"]["tr"]
        others = [res["metrics"]["corners"][name]["severity"] for name in ("tl", "bl", "br")]
        self.assertGreater(tr["severity"], max(others) + 3.0, res["metrics"]["corners"])
        self.assertGreater(float(tr.get("blunt_severity", 0.0)), 2.0)

    def test_chipped_corner_still_costs_that_corner(self):
        card, _ = synth.make_card(seed=11, chip=("tr", 30))
        photo, _ = make_photo(card)
        res = pipeline.analyse_photo(synth.encode(photo, 96), "front")
        self.assertGreater(res["metrics"]["corners"]["tr"]["severity"], 3.0)
        self.assertLess(res["metrics"]["corners"]["tl"]["severity"], 2.0)
        g = _grade(res)
        self.assertLess(g["subgrades"]["corners"], 9.5)

    def test_round_corner_fill_is_not_whitening(self):
        card, _ = synth.make_card(500, borders=(40, 40, 28, 28), border_colour=(24, 24, 24),
                                  round_corners=22)
        # A scan of a round-corner card on a white page.
        page = np.full_like(card, 255)
        h, w = card.shape[:2]
        ys, xs = np.mgrid[0:h, 0:w]
        cx = np.clip(xs, 22, w - 1 - 22)
        cy = np.clip(ys, 22, h - 1 - 22)
        page[np.hypot(xs - cx, ys - cy) <= 22] = card[np.hypot(xs - cx, ys - cy) <= 22]
        fill = corners.corner_fill_mask(page)
        self.assertIsNotNone(fill)
        res = pipeline.analyse_photo(synth.encode(page, fmt="PNG"), "front", game="magic")
        for name, item in res["metrics"]["corners"].items():
            self.assertLess(item["severity"], 3.0, "%s %s" % (name, item))
            self.assertNotIn("whitening", item.get("flaws") or [])


    def test_square_mode_scores_round_cut_as_missing_material(self):
        card, _ = synth.make_card(
            500, borders=(40, 40, 28, 28), border_colour=(24, 24, 24),
            round_corners=22,
        )
        photo, _ = make_photo(card)
        raw = synth.encode(photo, 96)
        rounded = pipeline.analyse_photo(raw, "front", game="magic", corner_shape="rounded")
        square = pipeline.analyse_photo(raw, "front", game="magic", corner_shape="square")
        self.assertEqual(rounded["corner_shape"], "rounded")
        self.assertEqual(square["corner_shape"], "square")
        for name in ("tl", "tr", "bl", "br"):
            self.assertGreater(
                square["metrics"]["corners"][name]["severity"],
                rounded["metrics"]["corners"][name]["severity"] + 8.0,
                name,
            )

    def test_white_outer_border_ignores_rounded_inner_picture_frame(self):
        # The card cut is square; only the printed picture window is rounded.
        # The white cardstock band must be measured from the outside corner.
        from PIL import ImageDraw
        image = Image.new("RGB", (120, 120), (238, 238, 232))
        draw = ImageDraw.Draw(image)
        draw.rounded_rectangle((22, 22, 119, 119), radius=28, fill=(20, 20, 24))
        patch = np.asarray(image)
        reference = corners._outer_white_border_reference(patch)
        self.assertIsNotNone(reference)
        region, side_x, side_y, valid, _ = corners._outer_white_border_geometry(
            patch, reference
        )
        self.assertTrue(valid)
        self.assertGreater(side_x, 10.0)
        self.assertGreater(side_y, 10.0)
        self.assertAlmostEqual(side_x / side_y, 1.0, delta=0.20)
        self.assertTrue(region[5, 5])
        self.assertFalse(region[40, 40])

    
    def test_white_border_geometry_keeps_non_right_angle_measurable_for_penalty(self):
        # A slightly slanted printed-window edge is measurable, but must not
        # be rounded to a perfect square-corner result.
        from PIL import ImageDraw
        image = Image.new("RGB", (120, 120), (238, 238, 232))
        draw = ImageDraw.Draw(image)
        draw.polygon([(22, 22), (119, 26), (119, 119), (22, 119)], fill=(20, 20, 24))
        patch = np.asarray(image)
        reference = corners._outer_white_border_reference(patch)
        self.assertIsNotNone(reference)
        _, _, _, valid, orth_error = corners._outer_white_border_geometry(patch, reference)
        self.assertTrue(valid)
        self.assertGreater(orth_error, 0.25)

    def test_rectification_keeps_measured_side_ratio(self):
        photo = np.full((340, 240, 3), 245, dtype=np.uint8)
        quad = np.asarray([[20, 20], [220, 20], [220, 320], [20, 320]], dtype=np.float64)
        rect, rect_h = pipeline._warp_and_trim(
            photo, quad, [0.0, 0.0, 0.0, 0.0], False,
            (245, 245, 245), 0.0, True, {}, [],
        )
        self.assertEqual(rect_h, 1620)
        self.assertEqual(rect.shape[:2], (1620, pipeline.RECT_WIDTH))


if __name__ == "__main__":
    unittest.main()
