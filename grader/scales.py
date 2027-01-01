"""Grading tables, centering arithmetic and report assembly.

Centering uses the published PSA and Beckett tables (see standards.py). Wear
subgrades use this tool's documented severity bands. This is an independent
measurement aid, not affiliated with any grading company.
"""

from __future__ import annotations

import numpy as np

from . import calibration, standards
from .geometry import CARD_ASPECT, RECTIFIED_WIDTH

SCALE_LABELS = {"psa": "PSA-style", "bgs": "BGS-style"}
DEFAULT_SCALE = "bgs"
SUBGRADE_KEYS = ("centering", "corners", "edges", "surface")

# Published front-centering bands, kept for scale validation and tool choices.
CENTERING_BANDS = {
    scale: standards.CENTERING[scale]["front"] for scale in standards.CENTERING
}

# Wear severity (0 = pristine, 100 = severe) to subgrade.
SEVERITY_BANDS = [
    (1.0, 10.0),
    (2.0, 9.5),
    (3.5, 9.0),
    (5.5, 8.5),
    (8.0, 8.0),
    (11.0, 7.5),
    (14.5, 7.0),
    (18.5, 6.5),
    (23.0, 6.0),
    (28.0, 5.5),
    (34.0, 5.0),
    (40.0, 4.5),
    (47.0, 4.0),
    (54.0, 3.5),
    (62.0, 3.0),
    (70.0, 2.5),
    (79.0, 2.0),
    (88.0, 1.5),
    (101.0, 1.0),
]

LOWEST_GRADE = 1.0
BGS_BLACK_LABEL = "Black Label"
BGS_PRISTINE = "Pristine"
BGS_DESIGNATIONS = (BGS_BLACK_LABEL, BGS_PRISTINE)
CORNER_IDS = ("tl", "tr", "bl", "br")
EDGE_IDS = ("top", "right", "bottom", "left")

# Overall grade weights for the BGS-style mean: 40/30/20/10 % when all present.
SUBGRADE_WEIGHTS = {
    "centering": 4.0,
    "corners": 3.0,
    "edges": 2.0,
    "surface": 1.0,
}


def severity_grade(severity: float, metric: str | None = None, profile: dict | None = None) -> float:
    """Wear severity to subgrade, through a fitted profile when one is loaded.

    Corner-area masks include adjacent edge pixels and printed artwork. Their
    raw severity is therefore normalized more conservatively than edge/surface
    severity before it is mapped to a grade.
    """
    sev = max(0.0, float(severity))
    if metric == "corners":
        sev *= 0.25
    if metric and profile:
        bands, zero = calibration.bands_for(profile, metric, SEVERITY_BANDS)
        return calibration.wear_grade(sev, bands, zero)
    for upper, grade in SEVERITY_BANDS:
        if sev <= upper:
            return grade
    return LOWEST_GRADE


def centering_bands(scale: str, side: str = "front", profile: dict | None = None):
    """Centering bands: fitted profile first, then the published front/back table."""
    if profile:
        item = (profile.get("centering") or {}).get(scale)
        if isinstance(item, list) and item:
            return [(float(u), float(g)) for u, g in item]
    table = standards.CENTERING.get(scale)
    if table:
        return table.get(side) or table["front"]
    return CENTERING_BANDS.get(scale, CENTERING_BANDS[DEFAULT_SCALE])


def centering_grade(
    deviation: float, scale: str, profile: dict | None = None, side: str = "front"
) -> float:
    """Centering grade from points off 50:50 for the given side and scale."""
    return calibration.centering_grade(deviation, centering_bands(scale, side, profile))


def _frame_lines(frame: dict, w: float, h: float) -> tuple[float, float, float, float]:
    left = float(np.clip(frame.get("left"), 0.0, w))
    right = float(np.clip(frame.get("right"), 0.0, w))
    top = float(np.clip(frame.get("top"), 0.0, h))
    bottom = float(np.clip(frame.get("bottom"), 0.0, h))
    if right <= left + 2 or bottom <= top + 2:
        raise ValueError("inner frame lines cross or leave no printed area")
    return left, right, top, bottom


def _axis_share(near: float, far: float) -> float:
    return 100.0 * near / max(near + far, 1e-6)


def centering_measure(rect_w: float, rect_h: float, frame: dict, reference: dict | None = None) -> dict:
    """Border widths and deviation from an even split, in rectified pixels.

    ``frame`` holds inner-frame line positions: left/right x, top/bottom y.
    ``reference`` gives the split of a well-centered copy of the set, default
    50/50. A set designed off centre is graded against its own border split.
    """
    ref_left = 50.0 if not reference else float(reference.get("left_pct", 50.0))
    ref_top = 50.0 if not reference else float(reference.get("top_pct", 50.0))
    w, h = float(rect_w), float(rect_h)
    left_line, right_line, top_line, bottom_line = _frame_lines(frame, w, h)

    left, right = left_line, w - right_line
    top, bottom = top_line, h - bottom_line
    left_pct, top_pct = _axis_share(left, right), _axis_share(top, bottom)
    dev_x = abs(left_pct - ref_left)
    dev_y = abs(top_pct - ref_top)

    return {
        "left_px": round(left, 1),
        "right_px": round(right, 1),
        "top_px": round(top, 1),
        "bottom_px": round(bottom, 1),
        "left_pct": round(left_pct, 2),
        "right_pct": round(100.0 - left_pct, 2),
        "top_pct": round(top_pct, 2),
        "bottom_pct": round(100.0 - top_pct, 2),
        "deviation_x": round(dev_x, 2),
        "deviation_y": round(dev_y, 2),
        "deviation": round(max(dev_x, dev_y), 2),
        "frame_px": {
            "left": round(left_line, 1),
            "right": round(right_line, 1),
            "top": round(top_line, 1),
            "bottom": round(bottom_line, 1),
        },
    }


def _psa_overall(vals: list[float]) -> float:
    low = vals[0]
    if low >= 9.5:
        return 10.0
    if low >= 8.5 and len(vals) > 1 and vals[1] >= 9.5:
        return 9.0
    return max(LOWEST_GRADE, float(int(np.floor(low))))


def _is_bgs_pristine(vals: list[float]) -> bool:
    """Three 10 subgrades and one 9.5 is a Pristine 10 on Beckett's scale."""
    return len(vals) == 4 and vals[0] >= 9.5 and sum(1 for v in vals if v >= 10.0) >= 3


def _bgs_overall(subgrades: dict, vals: list[float]) -> float:
    if _is_bgs_pristine(vals):
        return 10.0
    low = vals[0]
    weight_sum = 0.0
    weighted = 0.0
    for key, value in subgrades.items():
        if value is None:
            continue
        weight = SUBGRADE_WEIGHTS.get(str(key).lower(), LOWEST_GRADE)
        weight_sum += weight
        weighted += weight * float(value)
    mean = weighted / weight_sum
    return max(LOWEST_GRADE, min(float(np.floor(mean * 2.0) / 2.0), low + 0.5))


def overall_grade(subgrades: dict, scale: str) -> float | None:
    """Subgrades to one card grade; None when nothing could be graded.

    BGS-style: three 10s and one 9.5 make a Pristine 10; otherwise a weighted mean
    rounded down to the half point, capped half a point above the worst subgrade.
    PSA-style: follows the lowest subgrade.
    """
    vals = sorted(float(v) for v in subgrades.values() if v is not None)
    if not vals:
        return None
    if scale == "psa":
        return _psa_overall(vals)
    return _bgs_overall(subgrades, vals)


def bgs_designation(subgrades: dict) -> str:
    """BGS label tier: Black Label for four 10s, Pristine for three 10s and a 9.5."""
    vals = sorted(float(v) for v in subgrades.values() if v is not None)
    if len(vals) != 4:
        return ""
    if min(vals) >= 10.0:
        return BGS_BLACK_LABEL
    return BGS_PRISTINE if _is_bgs_pristine(vals) else ""


def known_designation(value) -> str:
    """A stored pill label, or empty for any other value."""
    text = str(value or "").strip()
    return text if text in BGS_DESIGNATIONS else ""


def label_tier_designation(value) -> str:
    """Map Beckett label tier words to a card pill label."""
    key = str(value or "").strip().lower().replace("_", " ").replace("-", " ")
    if key in ("black", "black label"):
        return BGS_BLACK_LABEL
    if key in ("gold", "gold label", "pristine"):
        return BGS_PRISTINE
    return ""


def _centering_item(rect_w, rect_h, frame, scale, profile, side, centering_ok, reference,
                    border_tilt=None) -> dict:
    cent = centering_measure(rect_w, rect_h, frame, reference)
    cent["grade"] = centering_grade(cent["deviation"], scale, profile, side)
    cent["tolerance"] = "front" if side != "back" else "back"
    cent["measured"] = bool(centering_ok)
    cent["frame_source"] = "photo" if centering_ok else "listed border"
    worst = (border_tilt or {}).get("worst") if isinstance(border_tilt, dict) else None
    if worst:
        cent["tilt_side"] = str(worst.get("side", ""))
        cent["tilt_wide_end"] = str(worst.get("wide_end", ""))
        cent["tilt_narrow_end"] = str(worst.get("narrow_end", ""))
        cent["tilt_px"] = float(worst.get("px", 0.0))
        cent["tilt_pct"] = float(worst.get("pct", 0.0))
    return cent


def _corner_grade(severity: float, scale: str, profile: dict | None) -> float:
    """Scale-aware corner estimate; PSA-style allows more holistic tolerance.

    PSA does not publish corner subgrades. Its corner number here is an
    internal contribution estimate, not an official PSA subgrade formula.
    BGS-style retains the stricter measured corner subgrade.
    """
    sev = max(0.0, float(severity))
    if scale == "psa":
        sev *= 0.65
    return severity_grade(sev, "corners", profile)


def _corner_rows(metrics: dict, profile: dict | None, scale: str) -> list[dict]:
    rows = []
    for cid in CORNER_IDS:
        item = metrics.get("corners", {}).get(cid, {"severity": 0.0, "damage_pct": 0.0})
        rows.append(
            {
                "id": cid,
                "severity": float(item.get("severity", 0.0)),
                "damage_pct": float(item.get("damage_pct", 0.0)),
                "bend_score": float(item.get("bend_score", 0.0)),
                "bend_lowered": bool(item.get("bend_lowered", False)),
                "warp_px": float(item.get("warp_px", 0.0)),
                "warp_pct": float(item.get("warp_pct", 0.0)),
                "warp_lowered": bool(item.get("warp_lowered", False)),
                "grade": _corner_grade(item.get("severity", 0.0), scale, profile),
            }
        )
    return rows


def _edge_rows(metrics: dict, profile: dict | None) -> list[dict]:
    rows = []
    for eid in EDGE_IDS:
        item = metrics.get("edges", {}).get(eid, {"severity": 0.0, "damage_pct": 0.0})
        tip_points = float(item.get("tip_deduction", 0.0) or 0.0)
        base = severity_grade(item.get("severity", 0.0), "edges", profile)
        rows.append(
            {
                "id": eid,
                "severity": float(item.get("severity", 0.0)),
                "damage_pct": float(item.get("damage_pct", 0.0)),
                "pits": int(item.get("pits", 0) or 0),
                "white_tips": int(item.get("white_tips", 0) or 0),
                "tip_deduction": tip_points,
                "warp_px": float(item.get("warp_px", 0.0)),
                "warp_pct": float(item.get("warp_pct", 0.0)),
                "warp_lowered": bool(item.get("warp_lowered", False)),
                "grade": max(LOWEST_GRADE, round(base - tip_points, 1)),
            }
        )
    return rows


def _surface_row(metrics: dict, profile: dict | None) -> dict:
    surface_metrics = metrics.get("surface", {}) or {}
    surface_sev = float(surface_metrics.get("severity", 0.0))
    return {
        "severity": surface_sev,
        "grade": severity_grade(surface_sev, "surface", profile),
        "count": int(surface_metrics.get("count", 0)),
        "specks": int(surface_metrics.get("specks", 0)),
        "area_pct": float(surface_metrics.get("area_pct", 0.0)),
    }


def grade_side(
    rect: dict,
    frame: dict,
    metrics: dict,
    scale: str = "bgs",
    profile: dict | None = None,
    side: str = "front",
    measurable: bool = True,
    centering_ok: bool = True,
    game: str = "pokemon",
    centering_reference: dict | None = None,
    border_tilt: dict | None = None,
) -> dict:
    """Combine centering and wear measurements into subgrades for one side.

    ``measurable`` and ``centering_ok`` are review flags. They never replace
    measured values with a synthetic grade; every score comes from the frame
    and wear severity.
    """
    rect_w = float(rect.get("w", RECTIFIED_WIDTH))
    rect_h = float(rect.get("h", rect_w * CARD_ASPECT))
    cent = _centering_item(rect_w, rect_h, frame, scale, profile, side,
                           centering_ok, centering_reference, border_tilt)
    corners = _corner_rows(metrics, profile, scale)
    edges = _edge_rows(metrics, profile)
    worst_corner = max(corners, key=lambda c: c["severity"])
    worst_edge = min(edges, key=lambda e: (e["grade"], -e["severity"]))
    surface = _surface_row(metrics, profile)

    subgrades = {
        "centering": cent["grade"],
        "corners": _corner_grade(worst_corner["severity"], scale, profile),
        "edges": worst_edge["grade"],
        "surface": surface["grade"],
    }
    return {
        "centering": cent,
        "corners": {"grade": subgrades["corners"], "worst": worst_corner["id"], "items": corners},
        "edges": {"grade": subgrades["edges"], "worst": worst_edge["id"], "items": edges},
        "surface": surface,
        "subgrades": subgrades,
        "grade": overall_grade(subgrades, scale),
        "designation": bgs_designation(subgrades) if scale == "bgs" else "",
        "measurable": measurable,
        "outline_reliable": centering_ok,
        "needs_review": not measurable or not centering_ok,
        "scale": scale,
        "game": game,
        "corner_profile": "%s corner grading" % game,
    }


def combine_sides(side_results: dict, scale: str) -> dict | None:
    """Worst-case merge of the graded sides into one card grade."""
    present = {k: v for k, v in side_results.items() if v}
    if not present:
        return None
    subs = {}
    for key in SUBGRADE_KEYS:
        graded = [v["subgrades"][key] for v in present.values() if v["subgrades"].get(key) is not None]
        subs[key] = min(graded) if graded else None
    return {
        "subgrades": subs,
        "grade": overall_grade(subs, scale),
        "designation": bgs_designation(subs) if scale == "bgs" else "",
        "scale": scale,
        "sides": sorted(present.keys()),
    }


def _fmt_grade(g: float | None) -> str:
    """A subgrade as text; 'not measured' when there is no number."""
    if g is None:
        return "not measured"
    return ("%.1f" % g).rstrip("0").rstrip(".") if g != int(g) else "%d" % int(g)


def _summary_centering(c: dict) -> list[str]:
    lines = []
    if c.get("measured") is False:
        lines.append(
            "  Centering frame from the listed printed border - no border could be "
            "read on this photo"
        )
    lines.append(
        "  Centering L/R %s/%s px (%s%% / %s%%)  dev %s pts  -> %s"
        % (
            _fmt_grade(c["left_px"]),
            _fmt_grade(c["right_px"]),
            c["left_pct"],
            c["right_pct"],
            c["deviation_x"],
            _fmt_grade(c["grade"]),
        )
    )
    lines.append(
        "  Centering T/B %s/%s px (%s%% / %s%%)  dev %s pts"
        % (
            _fmt_grade(c["top_px"]),
            _fmt_grade(c["bottom_px"]),
            c["top_pct"],
            c["bottom_pct"],
            c["deviation_y"],
        )
    )
    if c.get("tilt_side"):
        lines.append(
            "  Inner border askew: %s border %.1f px wider at the %s than at the %s (%.2f%%)"
            % (c["tilt_side"], float(c.get("tilt_px") or 0.0),
               c.get("tilt_wide_end"), c.get("tilt_narrow_end"), float(c.get("tilt_pct") or 0.0))
        )
    return lines


def _summary_items(prefix: str, items: list[dict]) -> str:
    return "  %s  %s" % (
        prefix,
        "  ".join("%s %s" % (k, _fmt_grade(v["grade"])) for k, v in {i["id"]: i for i in items}.items()),
    )


def _summary_side(side: str, data: dict) -> list[str]:
    c = data["centering"]
    s = data["surface"]
    sub = data["subgrades"]
    lines = ["", side.upper()]
    lines.extend(_summary_centering(c))
    lines.append(_summary_items("Corners", data["corners"]["items"]))
    lines.append(
        "  Edges    %s"
        % "  ".join("%s %s" % (k, _fmt_grade(v["grade"]))
                    for k, v in {i["id"]: i for i in data["edges"]["items"]}.items())
    )
    lines.append(
        "  Surface  %s  (%d surface marks, %d specks, %.3f%% of area)"
        % (_fmt_grade(s["grade"]), s["count"], s.get("specks", 0), s["area_pct"])
    )
    lines.append(
        "  SIDE GRADE %s (estimate)   [C %s / corners %s / edges %s / surface %s]"
        % (
            _fmt_grade(data["grade"]),
            _fmt_grade(sub["centering"]),
            _fmt_grade(sub["corners"]),
            _fmt_grade(sub["edges"]),
            _fmt_grade(sub["surface"]),
        )
    )
    if data.get("needs_review"):
        lines.append(
            "  REVIEW: outline confidence is low; displayed grades use the "
            "measured values, so verify the outline before relying on them."
        )
    return lines


def _summary_combined(combined: dict, game_label: str | None) -> list[str]:
    sub = combined["subgrades"]
    lines = [""]
    if combined.get("grade") is None:
        lines.append("CARD grade unavailable: no measured subgrades were supplied.")
    designation = combined.get("designation")
    lines.append(
        "CARD%s %s%s (estimate)   [centering %s / corners %s / edges %s / surface %s]"
        % (
            " (%s)" % game_label if game_label else "",
            _fmt_grade(combined["grade"]),
            " %s" % designation if designation else "",
            _fmt_grade(sub["centering"]),
            _fmt_grade(sub["corners"]),
            _fmt_grade(sub["edges"]),
            _fmt_grade(sub["surface"]),
        )
    )
    return lines


def build_summary(result: dict, combined: dict | None, scale: str, game_label: str | None = None) -> list[str]:
    """Human-readable report lines for one side and the combined grade."""
    label = SCALE_LABELS.get(scale, scale)
    prefix = "%s The Card Game" % game_label if game_label else "The Card Game"
    lines = ["%s report (%s scale)" % (prefix, label), "=" * 42]
    for side in ("front", "back"):
        data = result.get("sides", {}).get(side)
        if data:
            lines.extend(_summary_side(side, data))
    if combined:
        lines.extend(_summary_combined(combined, game_label))
    warnings = result.get("warnings") or []
    if warnings:
        lines.append("")
        lines.append("Capture warnings:")
        lines.extend("  - %s" % w for w in warnings)
    lines.append("")
    lines.append(
        "Measurements are in rectified card pixels (card warped to %s x %s)."
        % (result.get("rect", {}).get("w", "?"), result.get("rect", {}).get("h", "?"))
    )
    lines.append("Independent measurement aid - not affiliated with any grading company.")
    return lines
