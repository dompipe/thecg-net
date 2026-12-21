"""Known borders, drawn in pixels, read back through the grading path.

This is the instrument the centering read is judged by. A card is drawn with
borders of a known width, put on a bed of a known colour, and graded by the same
call the site makes. The frame the grader places must land on the drawn border: no
pinning, no clamp, no per-card rule, at the image sizes real samples have, on a
light border and a dark one, on a matching bed and a contrasting one.

    py -3 tools/border_truth.py

The point of it: on a drawn, perfectly centred card the true penalty is 0.00, so
anything the tool prints there is its own error, with no photo to blame.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from grader import pipeline  # noqa: E402
from tests import synth  # noqa: E402

DARK_BORDER = (28, 28, 30)
DARK_BED = (24, 24, 26)
LIGHT_BED = (243, 241, 236)

CASES = (
    ("even, light border, dark bed", 900, (60, 60, 46, 46), synth.BORDER, synth.MAT),
    ("off centre, light, dark bed", 900, (60, 90, 46, 46), synth.BORDER, synth.MAT),
    ("narrow, sample size 571", 571, (20, 20, 18, 18), synth.BORDER, synth.MAT),
    ("even, dark border, dark bed", 900, (60, 60, 46, 46), DARK_BORDER, DARK_BED),
    ("off centre, dark, dark bed", 900, (60, 90, 46, 46), DARK_BORDER, DARK_BED),
    ("off centre, light border, light bed", 900, (60, 90, 46, 46), synth.BORDER, LIGHT_BED),
)


def analyse(width: int, borders, border_colour, bed) -> dict:
    card, info = synth.make_card(width=width, borders=borders, border_colour=border_colour)
    quad = synth.rotated_quad(700, 920, width, info["height"], angle_deg=1.5, perspective=0.01)
    photo = synth.compose(card, (1400, 1840), quad, mat=bed)
    return pipeline.analyse_photo(synth.capture(photo, quality=90), side="front", game="pokemon")


def drawn(borders, width: int, height: int) -> dict:
    left, right, top, bottom = borders
    x = 100.0 * left / float(left + right)
    y = 100.0 * top / float(top + bottom)
    return {"left": 100.0 * left / width, "right": 100.0 * right / width,
            "top": 100.0 * top / height, "bottom": 100.0 * bottom / height,
            "penalty": max(abs(x - 50.0), abs(y - 50.0))}


def read(found: dict) -> dict:
    frame = found["frame"]
    rw = float(found.get("rect", {}).get("w") or pipeline.RECT_WIDTH)
    rh = float(found.get("rect", {}).get("h") or rw * 1.4)
    widths = {"left": 100.0 * float(frame["left"]) / rw,
              "right": 100.0 * (rw - float(frame["right"])) / rw,
              "top": 100.0 * float(frame["top"]) / rh,
              "bottom": 100.0 * (rh - float(frame["bottom"])) / rh}
    x = 100.0 * widths["left"] / max(widths["left"] + widths["right"], 1e-6)
    y = 100.0 * widths["top"] / max(widths["top"] + widths["bottom"], 1e-6)
    widths["penalty"] = max(abs(x - 50.0), abs(y - 50.0))
    return widths


def main() -> int:
    worst = 0.0
    for label, width, borders, colour, bed in CASES:
        found = analyse(width, borders, colour, bed)
        want = drawn(borders, width, int(round(width * 1.4)))
        got = read(found)
        if not found.get("centering_measured", True):
            print("%-34s drawn penalty %5.2f  centering unmeasured  ok" % (
                label, want["penalty"]))
            continue
        error = got["penalty"] - want["penalty"]
        worst = max(worst, abs(error))
        print("%-34s drawn penalty %5.2f  read %5.2f  error %+5.2f" % (
            label, want["penalty"], got["penalty"], error))
        print("%-34s drawn %s" % ("", {k: round(v, 2) for k, v in want.items()
                                       if k != "penalty"}))
        print("%-34s read  %s" % ("", {k: round(v, 2) for k, v in got.items()
                                       if k != "penalty"}))
    print("worst error on a readable drawn card: %+.2f points" % worst)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
