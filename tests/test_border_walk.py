"""The border is walked out from the inner line until it repeats or stops."""

import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from grader import borders  # noqa: E402

WHITE = 238.0
ART = (30.0, 60.0, 110.0)
RED = (200.0, 20.0, 20.0)


def card(border=40, keyline=None, width=400):
    """A white border with a design inside it, and one line of another colour."""
    height = int(round(width * 1.4))
    a = np.full((height, width, 3), WHITE, np.float32)
    a[border:height - border, border:width - border] = ART
    if keyline is not None:
        at, thick = keyline
        a[:, at:at + thick] = RED          # a line printed inside the left border
    return a


def frame_at(a, line=40):
    """Frame lines for a border of `line` pixels."""
    h, w = a.shape[:2]
    return {"left": float(line), "right": float(w - line),
            "top": float(line), "bottom": float(h - line)}


class WalkOutTest(unittest.TestCase):
    def test_the_walk_counts_out_to_the_edge(self):
        a = card()
        line_at = lambda i: a[:, i]  # noqa: E731
        ref = np.median(np.concatenate([line_at(i) for i in range(2, 10)]), axis=0)
        self.assertEqual(borders.walk_out(line_at, 40, ref), 40)

    def test_a_keyline_is_stepped_over_when_the_border_repeats(self):
        a = card(keyline=(15, 2))
        line_at = lambda i: a[:, i]  # noqa: E731
        ref = np.full(3, WHITE, np.float32)
        # 15 white, a red line, then white again out to the cut edge.
        self.assertEqual(borders.walk_out(line_at, 40, ref), 40)

    def test_the_walk_stops_where_the_pattern_stops(self):
        a = card(keyline=(15, 9))          # a band too wide to step over
        line_at = lambda i: a[:, i]  # noqa: E731
        ref = np.full(3, WHITE, np.float32)
        self.assertEqual(borders.walk_out(line_at, 40, ref), 16)   # the white outside the band


class PrintedBorderOutTest(unittest.TestCase):
    def test_a_border_is_read_from_the_inner_line(self):
        a = card()
        got = borders.printed_border_pcts(a, frame_at(a))
        self.assertAlmostEqual(got["left"], 100.0 * 40 / 399, places=1)
        self.assertAlmostEqual(got["right"], 100.0 * 40 / 399, places=1)
        self.assertAlmostEqual(got["top"], 100.0 * 40 / 559, places=1)

    def test_a_keyline_inside_the_border_does_not_shorten_it(self):
        a = card(keyline=(15, 2))
        inside = borders.printed_border_pcts(a, frame_at(a))
        edge_only = borders.printed_border_pcts(a)
        # From the inner line the border runs out whole; from the cut edge the
        # keyline stopped the count at 15 pixels.
        self.assertAlmostEqual(inside["left"], 100.0 * 40 / 399, places=1)
        self.assertAlmostEqual(edge_only["left"], 100.0 * 15 / 399, places=1)

    def test_a_wrong_inner_line_falls_back_to_the_edge_reading(self):
        a = card()
        wrong = frame_at(a, line=200)      # inside the design
        got = borders.printed_border_pcts(a, wrong)
        self.assertAlmostEqual(got["left"], 100.0 * 40 / 399, places=1)

    def test_no_frame_line_keeps_the_reading_from_the_edge(self):
        a = card()
        self.assertEqual(borders.printed_border_pcts(a), borders.printed_border_pcts(a, None))

    def test_a_patterned_border_falls_back_to_the_detector_lines(self):
        # A patterned border: the left side is striped right to the cut edge and
        # the right side has red bands, so the edge run of a row stops on the
        # first stripe and neither walk has a single colour to follow. The two
        # readings disagree; the lines the detector placed on the borders are
        # then the border width, not the shorter reading made even.
        h, w = 1400, 1000
        a = np.full((h, w, 3), WHITE, np.float32)
        a[40:h - 40, 40:w - 60] = ART
        for x in range(0, 120, 8):
            a[:, x:x + 4] = (32.0, 124.0, 184.0)     # stripes to the cut edge
        for y in range(0, h, 60):
            a[y:y + 30, w - 60:] = RED               # red bands on the right
        frame = {"left": 120.0, "right": w - 60.0, "top": 40.0, "bottom": h - 40.0}
        got = borders.printed_border_pcts(a, frame)
        self.assertAlmostEqual(got["left"], 100.0 * 120 / (w - 1), places=1)
        self.assertAlmostEqual(got["right"], 100.0 * 60 / (w - 1), places=1)

    def test_the_frame_lines_are_counted_from_the_cut_edge(self):
        a = card()
        lines = borders.side_lines(frame_at(a), a.shape[1], a.shape[0])
        # A frame line is a pixel from the left of the card; a side line is a
        # count from that side's own cut edge.
        self.assertEqual(lines["left"], 40)
        self.assertEqual(lines["right"], 40)
        self.assertEqual(borders.side_lines(None, 100, 140), {})
        self.assertEqual(borders.side_lines(frame_at(a, line=1), a.shape[1], a.shape[0]), {})


if __name__ == "__main__":
    unittest.main()
