"""Hand-count the printed border of a sample, and hold it against the grader.

The centering read is checked against the pixels: the border on each side is
counted by walking in from the cut edge of the card, at several lines of that
side, and the median of the counts says how far the print sits off centre. The
number printed here is the same number a grader means by "points off 50:50", so it
can be held against the frame the pipeline placed.

A sample image is the card alone, so its own edge is the cut edge of the card and
the count starts on the first pixel. The image is not put on a mat here: a mat is
white, and the border of a Magic or a sports card is white too, so the two would
run together and the count would start inside the design.

This is a count, not an instrument: one pixel of a 23 px border is two points, so
the number moves with the scale of the card in the photo. The spread printed with
each card is the range the count takes when the scan lines and the first pixels
skipped are varied - it says how much of the number is the card and how much is
the counting. A card whose spread is a point or more cannot settle a difference
of a fraction of a point.

    py -3 tools/border_check.py                 every sample
    py -3 tools/border_check.py pokemon-56.png  one sample
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from grader import imaging  # noqa: E402
from tools.daily_tens import samples  # noqa: E402

BORDER_TOL = 26       # colour distance still counted as the border colour
LINES = 9             # scan lines per side, spread over the middle of the side
# The first pixels of a scan are the cut edge, part card and part whatever the
# card lay on. The border colour is read a few pixels in, and the count starts
# there, so the blend is not read as a colour change.
SKIP = 3
REF_SPAN = 4


def _reference(line, start: int, step: int, skip: int = SKIP):
    """The border colour a few pixels in from this cut edge."""
    picks = [line[start + step * i] for i in range(skip, skip + REF_SPAN)]
    return np.median(np.asarray(picks), axis=0)


def _run(line, start: int, step: int, ref) -> int:
    """Pixels of the border colour that run inwards from this cut edge."""
    count = 0
    i = start
    while 0 <= i < len(line) and np.abs(line[i] - ref).max() <= BORDER_TOL:
        count += 1
        i += step
    return count


def _count(rgb, skip: int, lines: int) -> dict:
    """One setting of the count: how many lines, and how many pixels skipped."""
    h, w = rgb.shape[:2]
    widths = {"left": [], "right": [], "top": [], "bottom": []}
    for k in range(1, lines + 1):
        row = h * k // (lines + 1)
        col = w * k // (lines + 1)
        for side, line, start, step in (("left", rgb[row], 0, 1),
                                        ("right", rgb[row], w - 1, -1)):
            ref = _reference(line, start, step, skip)
            widths[side].append(skip + _run(line, start + step * skip, step, ref))
        for side, line, start, step in (("top", rgb[:, col], 0, 1),
                                        ("bottom", rgb[:, col], h - 1, -1)):
            ref = _reference(line, start, step, skip)
            widths[side].append(skip + _run(line, start + step * skip, step, ref))
    out = {side: float(np.median(values)) for side, values in widths.items()}
    x = 100.0 * out["left"] / max(out["left"] + out["right"], 1e-6)
    y = 100.0 * out["top"] / max(out["top"] + out["bottom"], 1e-6)
    out["off_x"] = abs(x - 50.0)
    out["off_y"] = abs(y - 50.0)
    out["off"] = max(out["off_x"], out["off_y"])
    return out


def hand_count(rgb) -> dict:
    """The printed border on each side, in pixels, and how sure that count is.

    The number is the median count at the standard setting. `spread` is how far it
    travels when the settings change, so a small difference between two tools is
    never read as a defect when the count itself moves more than the difference.
    """
    out = _count(rgb, SKIP, LINES)
    tried = [_count(rgb, skip, lines)["off"]
             for skip in (SKIP - 1, SKIP, SKIP + 1) for lines in (5, 9, 15)]
    for side in ("left", "right", "top", "bottom"):
        out[side] = int(round(out[side]))
    out["off_x"] = round(out["off_x"], 2)
    out["off_y"] = round(out["off_y"], 2)
    out["off"] = round(out["off"], 2)
    out["spread"] = round(max(tried) - min(tried), 2)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Count a sample's printed border by hand.")
    ap.add_argument("files", nargs="*", help="sample file names (default: every sample)")
    args = ap.parse_args(argv)
    wanted = set(args.files)
    for card in samples():
        name = card["file"]
        if wanted and name not in wanted:
            continue
        with open(ROOT / "samples" / name, "rb") as fh:
            rgb = imaging.decode_image(fh.read())
        counted = hand_count(rgb)
        print("%-16s %-8s L %3d R %3d T %3d B %3d  off x %5.2f y %5.2f -> %.2f points  (spread %.2f)"
              % (name, card["game"], counted["left"], counted["right"], counted["top"],
                 counted["bottom"], counted["off_x"], counted["off_y"], counted["off"],
                 counted["spread"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
