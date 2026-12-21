"""Published PSA and Beckett (BGS) centering tolerances, front and back.

A ratio such as 55/45 is the larger border over the total, so it is 5 points off
50:50; that is the unit the grader reports. The worse axis decides the grade.
Front and back are graded separately because their limits differ.

PSA prints the same tolerance for both its 5 and 4 and for 3 and 2, so a shared
row yields the best grade that tolerance allows. PSA 1 (Poor) has no centering
rule. Beckett publishes no half-point rows; a measurement between two rows lands
on the lower grade. Beckett's table gives Pristine 10 a 50/50 front ("no visible
offset"), but measured BGS centering 10 slabs sit at 52/48 or better, so the BGS
front 10 row uses 52/48 (2 points off centre). Beckett's current standards page
gives Pristine 10 back centering as 55/45 (the older scale page said 60/40).

Sources verified 2026-12-20:
* PSA: https://www.psacard.com/gradingstandards
* Beckett: https://www.beckett.com/grading-standards
* Cross-check: https://www.centeringcheck.com/grading-standards

This tool is an independent measuring aid, not affiliated with PSA or Beckett.
"""

from __future__ import annotations

EVIDENCE_DATE = "2026-12-20"

SOURCES = {
    "psa": {
        "name": "PSA",
        "standards": "https://www.psacard.com/gradingstandards",
        "table": "https://www.centeringcheck.com/grading-standards",
    },
    "bgs": {
        "name": "Beckett (BGS)",
        "standards": "https://www.beckett.com/grading-standards",
        "table": "https://www.centeringcheck.com/grading-standards",
    },
}


def ratio_to_points(ratio: str) -> float:
    """'55/45' -> 5.0 points off 50:50."""
    big, small = (float(part) for part in ratio.split("/"))
    return (big - small) / 2.0


# (grade, front ratio, back ratio) exactly as published
PUBLISHED_CENTERING = {
    "psa": [
        (10.0, "55/45", "75/25"),
        (9.0, "60/40", "90/10"),
        (8.0, "65/35", "90/10"),
        (7.0, "70/30", "90/10"),
        (6.0, "80/20", "90/10"),
        (5.0, "85/15", "90/10"),
        (4.0, "85/15", "90/10"),
        (3.0, "90/10", "90/10"),
        (2.0, "90/10", "90/10"),
        (1.0, None, None),  # PSA publishes no centering limit for grade 1
    ],
    "bgs": [
        (10.0, "52/48", "55/45"),
        (9.5, "55/45", "60/40"),
        (9.0, "55/45", "70/30"),
        (8.0, "60/40", "80/20"),
        (7.0, "65/35", "90/10"),
        (6.0, "70/30", "95/5"),
        (5.0, "75/25", "95/5"),
        (4.0, "80/20", None),
        (3.0, "85/15", None),
        (2.0, "90/10", None),
        (1.0, None, None),  # "100/0 or offcut" - no upper bound to measure against
    ],
}

def _bands(scale: str, side: str):
    """[(max points off centre, grade)] ascending, best grade kept per limit."""
    ladder = PUBLISHED_CENTERING[scale]
    out = []
    for grade, front, back in ladder:
        ratio = front if side == "front" else back
        points = 100.0 if ratio is None else ratio_to_points(ratio)
        if out and points <= out[-1][0]:
            continue  # a duplicate limit: keep the better grade already stored
        out.append((points, grade))
    if not out:
        out = [(100.0, 1.0)]
    return out


CENTERING = {scale: {"front": _bands(scale, "front"), "back": _bands(scale, "back")} for scale in PUBLISHED_CENTERING}


