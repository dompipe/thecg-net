"""Optional grading profile fitted from graded examples.

A profile anchors each wear metric on cards graded 10 (the tool's noise floor)
and maps worse grades to measured wear. Without one, built-in tables are used.
"""

from __future__ import annotations

import json
import os

PROFILE_ENV = "CARDER_CALIBRATION"
DEFAULT_PATH = "calibration.json"


def profile_path() -> str:
    return os.environ.get(PROFILE_ENV) or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), DEFAULT_PATH)


def load(path: str | None = None) -> dict | None:
    """Load a fitted profile, or None when there isn't one."""
    target = path or profile_path()
    try:
        with open(target, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("version") != 1:
        return None
    return data


def wear_grade(severity: float, bands, zero: float = 0.0) -> float:
    """Severity to subgrade, with the profile's zero point removed first."""
    sev = max(0.0, float(severity) - float(zero))
    for upper, grade in bands:
        if sev <= float(upper):
            return float(grade)
    return float(bands[-1][1]) if bands else 1.0


def centering_grade(deviation: float, bands) -> float:
    dev = abs(float(deviation))
    for upper, grade in bands:
        if dev <= float(upper) + 1e-9:
            return float(grade)
    return float(bands[-1][1]) if bands else 1.0


def bands_for(profile: dict | None, metric: str, fallback):
    """Fitted bands for one wear metric, or the built-in ones."""
    if not profile:
        return fallback, 0.0
    item = (profile.get("wear") or {}).get(metric)
    if not isinstance(item, dict) or not item.get("bands"):
        return fallback, 0.0
    bands = [(float(u), float(g)) for u, g in item["bands"]]
    return bands, float(item.get("zero", 0.0))
