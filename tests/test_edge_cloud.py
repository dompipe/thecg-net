"""Edge clouding: wear on the card's own border pixels must be measured.

A worn edge whitens its first pixels. Three things used to hide it, and each is
pinned here: the band started 8 px inside the card, the border model was fitted
on the very pixels the wear sits in so it learned the cloud as the border's
colour, and a wide enough cloud grew past the "this is printed design" area cap.
"""

from __future__ import annotations

import unittest

import numpy as np

from grader import pipeline
from tests import synth

BORDER = (30, 46, 96)      # a dark blue border: whitening is measurable on it
BORDERS = (60, 90, 46, 46)
CARD_PX = 900


def card(width: int = CARD_PX, borders=BORDERS) -> np.ndarray:
    img, _ = synth.make_card(width=width, borders=borders)
    h, w = img.shape[:2]
    left, right, top, bottom = borders
    ys, xs = np.mgrid[0:h, 0:w]
    border_px = (xs < left) | (xs >= w - right) | (ys < top) | (ys >= h - bottom)
    out = img.astype(np.float32)
    out[border_px] = np.asarray(BORDER, np.float32)
    out[border_px] += np.random.default_rng(4).normal(0, 2.0, (int(border_px.sum()), 3))
    return np.clip(out, 0, 255).astype(np.uint8)


def worn(img: np.ndarray, px: int = 4, lift: float = 0.8) -> np.ndarray:
    """Whitening that follows the card's own edge, ``px`` deep."""
    out = img.astype(np.float32)
    h, w = out.shape[:2]
    ys, xs = np.mgrid[0:h, 0:w]
    dist = np.minimum.reduce([xs, ys, (w - 1) - xs, (h - 1) - ys])
    mask = dist < px
    out[mask] = np.clip(out[mask] * (1.0 - lift) + 235.0 * lift, 0, 255)
    return out.astype(np.uint8)


def scuffed_corners(img: np.ndarray, size: int = 34, lift: float = 0.8) -> np.ndarray:
    out = img.astype(np.float32)
    h, w = out.shape[:2]
    ys, xs = np.mgrid[0:h, 0:w]
    for cx, cy, sx, sy in ((0, 0, 1, 1), (w - 1, 0, -1, 1), (0, h - 1, 1, -1), (w - 1, h - 1, -1, -1)):
        mask = (
            ((xs - cx) * sx >= 0) & ((xs - cx) * sx < size)
            & ((ys - cy) * sy >= 0) & ((ys - cy) * sy < size)
        )
        out[mask] = np.clip(out[mask] * (1.0 - lift) + 235.0 * lift, 0, 255)
    return out.astype(np.uint8)


def photo(img: np.ndarray, vignette: float = 0.0, blur: int = 0, quality: int = 95) -> bytes:
    quad = synth.rotated_quad(600, 780, CARD_PX, int(CARD_PX * 1.4), 1.5, 1.0, 0.01)
    framed = synth.compose(img, (1200, 1560), quad)
    return synth.capture(framed, vignette=vignette, blur=blur, quality=quality)


def measure(img: np.ndarray, **capture) -> dict:
    return pipeline.analyse_photo(photo(img, **capture), "front")


class TestEdgeCloud(unittest.TestCase):
    def test_a_clean_card_has_nothing_to_report(self):
        for label, capture in (
            ("sharp", {}),
            ("phone", {"vignette": 0.13, "blur": 1, "quality": 80}),
        ):
            res = measure(card(), **capture)
            for name, item in res["metrics"]["edges"].items():
                self.assertLess(item["damage_pct"], 0.2, "%s edge %s: %s" % (label, name, item))
            for name, item in res["metrics"]["corners"].items():
                self.assertLess(item["damage_pct"], 0.2, "%s corner %s: %s" % (label, name, item))

    def test_a_worn_edge_is_measured(self):
        # A cloud six pixels deep: the first four pixels are the cut strip the
        # rectifier cannot measure, so the cloud sits in the measured zone. A
        # shallower cloud leaves only a faint blend band, which is read as light
        # (see README, Light or wear).
        res = measure(worn(card(), 6))
        edges = res["metrics"]["edges"]
        for name in ("top", "bottom", "left", "right"):
            self.assertGreater(edges[name]["damage_pct"], 1.0, "%s edge: %s" % (name, edges[name]))

    def test_a_blurred_photograph_does_not_hide_the_cloud(self):
        """The regression: a hazy edge on a phone capture read as 0.00%."""
        res = measure(worn(card(), 4), vignette=0.13, blur=1, quality=80)
        edges = res["metrics"]["edges"]
        for name in ("top", "bottom", "left", "right"):
            self.assertGreater(edges[name]["damage_pct"], 1.0, "%s edge: %s" % (name, edges[name]))

    def test_the_frame_stays_on_the_printed_border(self):
        """The worn strip must not be taken for the printed frame line."""
        res = measure(worn(card(), 4), vignette=0.13, blur=1, quality=80)
        print_top = BORDERS[2] / CARD_PX * pipeline.RECT_WIDTH
        self.assertAlmostEqual(res["frame"]["top"], print_top, delta=5.0)

    def test_a_corner_scuff_is_still_wear(self):
        res = measure(scuffed_corners(card()))
        for name, item in res["metrics"]["corners"].items():
            self.assertGreater(item["damage_pct"], 2.0, "%s corner: %s" % (name, item))


if __name__ == "__main__":
    unittest.main()
