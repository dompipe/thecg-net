"""Stateless analysis pipeline: photo in, measurements out."""

from __future__ import annotations

import time

import numpy as np
from PIL import Image

from . import borders, calibration, card_prices, defects, detect, games, geometry, imaging, scales

RECT_WIDTH = geometry.RECTIFIED_WIDTH
TCG_GAMES = games.LABELS

# --- input and outline limits --------------------------------------------
MIN_PHOTO_SIDE_PX = 120       # px, smallest photo accepted
OUTLINE_MARGIN_MAX_PX = 30.0  # px, largest allowed outline guide margin
OUTLINE_ASPECT_RISK = 0.06    # aspect error that triggers an aspect repair/sure-check
OUTLINE_AGREEMENT_FRAC = 0.10  # share of short side where surface look must agree
SURFACE_LOOK_CONFIDENCE = 0.70  # colour confidence below this checks the relief look
OUTLINE_SURE = 0.55           # confidence at or above this is a positive card find
BOUNDARY_MARGIN_DEFAULT_PX = 6.0
ASPECT_WARN_ERROR = 0.18      # aspect error that adds a warning
BOW_MOVE_MIN_PX = 0.05        # bow offset that counts as moved
TRACE_MAX_WORST_FRAC = 0.10   # traced boundary must stay this close to the outline
RECT_TRIM_WARN_PX = 6         # px rect trim that adds a warning
SIDES = ("front", "back")

# --- crop of mat left inside the rectified card ---------------------------
CROP_BG_SIGMA_SPREAD = 3.0    # background mask spread in bg_spread units
CROP_BG_SPREAD_MIN = 36.0     # levels
CROP_TRIM_LIMIT_FRAC = 0.12   # share of a side scanned for mat
CROP_LINE_SHARE = 0.9         # share of a line that must look like mat
CROP_MIN_SIDE_PX = 8          # px minimum crop side after trimming

# --- warp guide -----------------------------------------------------------
BOW_MAX_FRAC = 0.20           # of short side; a deeper arc folds the warp
WARP_MIN_FRAC = 0.004         # edge bow or corner shift below this is photo noise
WARP_FULL_FRAC = 0.08         # bow or corner shift scoring full warp severity

# --- centering frame and warnings ----------------------------------------
BORDER_TINY_WIDTH_PX = 4.0    # px, border narrower than this adds outline warning
BORDER_MAX_SPREAD = 12.0      # levels, border colour spread that warns
BORDER_WEAR_MIN_PCT = 0.5     # damage pct that marks a worn fuzzy border
CENTERING_REF_MIN_TOTAL = 0.5  # % total border needed to build a centering reference
CUT_BOW_DAMAGE_PCT = 5.0      # edge damage that explains a false bow note


def _to_u8(arr: np.ndarray) -> np.ndarray:
    """Clamp and round an image array to uint8."""
    return np.clip(np.round(arr), 0, 255).astype(np.uint8)


def _trim_bounds(bg: np.ndarray, h: int, w: int) -> dict:
    """Count mat-looking lines along each edge, limited to 12% of the side."""
    limit_y, limit_x = int(CROP_TRIM_LIMIT_FRAC * h), int(CROP_TRIM_LIMIT_FRAC * w)
    trim = {"top": 0, "bottom": 0, "left": 0, "right": 0}
    while trim["top"] < limit_y and bg[trim["top"]].mean() >= CROP_LINE_SHARE:
        trim["top"] += 1
    while trim["bottom"] < limit_y and bg[h - 1 - trim["bottom"]].mean() >= CROP_LINE_SHARE:
        trim["bottom"] += 1
    while trim["left"] < limit_x and bg[:, trim["left"]].mean() >= CROP_LINE_SHARE:
        trim["left"] += 1
    while trim["right"] < limit_x and bg[:, w - 1 - trim["right"]].mean() >= CROP_LINE_SHARE:
        trim["right"] += 1
    return trim


def _fit_card(rect_u8: np.ndarray, bg_color, bg_spread) -> tuple:
    """Cut mat left inside the rectified card and stretch the card back to size."""
    a = np.asarray(rect_u8, dtype=np.float32)
    h, w = a.shape[:2]
    ref = np.asarray(bg_color, dtype=np.float32).reshape(1, 1, 3)
    spread = max(float(bg_spread) * CROP_BG_SIGMA_SPREAD, CROP_BG_SPREAD_MIN)
    bg = np.linalg.norm(a - ref, axis=-1) <= spread
    trim = _trim_bounds(bg, h, w)
    if not any(trim.values()):
        return rect_u8, trim
    # One pixel inside the found edge leaves the antialiased print/mat line out.
    top = min(trim["top"] + 1, h - CROP_MIN_SIDE_PX)
    left = min(trim["left"] + 1, w - CROP_MIN_SIDE_PX)
    bottom = max(h - trim["bottom"] - 1, top + CROP_MIN_SIDE_PX)
    right = max(w - trim["right"] - 1, left + CROP_MIN_SIDE_PX)
    crop = np.clip(a[top:bottom, left:right], 0, 255).astype(np.uint8)
    image = Image.fromarray(crop).resize((w, h), Image.LANCZOS)
    return np.asarray(image, dtype=np.uint8), trim


def _surface_relief(rgb: np.ndarray) -> np.ndarray:
    """The photo with its slow shading removed, so a card edge shows as a ridge.

    A white border on a white page, or one edge sitting in a highlight, has
    almost no colour step to trace, but its bevel still throws light one way and
    shade the other. Tracing on the relief finds those edges, and the outer
    border of a card is the boldest ridge in it.
    """
    arr = np.asarray(rgb)
    # Build luminance without casting the whole RGB photo to float32. In-place
    # working buffers keep the peak low on a 24 MP frame.
    lum = np.array(arr[..., 0], dtype=np.float32, copy=True)
    lum *= np.float32(0.299)
    tmp = np.array(arr[..., 1], dtype=np.float32, copy=True)
    tmp *= np.float32(0.587)
    lum += tmp
    tmp[...] = arr[..., 2]
    tmp *= np.float32(0.114)
    lum += tmp
    del tmp
    blur = imaging.box_blur(lum, 8)
    lum -= blur
    del blur
    relief = lum
    # One scale for the whole picture lets a bright, busy patch set it, and the
    # border beside that patch then reads thin. The ridge is scaled by the
    # strength around it instead, so the border keeps the same boldness in
    # shade, in mid tone and in a highlight. The floor stops a flat, empty
    # area from having its grain lifted into false edges.
    quiet = float(np.percentile(np.abs(relief), 90))
    scale = imaging.box_blur(np.abs(relief), 24)
    scale *= np.float32(1.6)
    floor = max(quiet * 0.45, 1.0)
    np.maximum(scale, np.float32(floor), out=scale)
    np.divide(relief, scale, out=relief)
    del scale
    relief *= np.float32(64.0)
    relief += np.float32(128.0)
    np.clip(relief, 0.0, 255.0, out=relief)
    v = relief.astype(np.uint8)
    del relief
    return np.repeat(v[:, :, None], 3, axis=2)


def _better_outline(ridge: dict, found: dict) -> bool:
    """Whether the surface-look outline is the better one.

    The card is the outer object in the photo and its outline must measure like
    a card, so a ridge outline that is not card-shaped is never taken. It must
    also agree with the colour outline to within a tenth of the card: the second
    view corrects a side, it does not find a different card. When the two views
    disagree that far, the photo does not say where the card is, and an unsure
    colour reading stays unsure instead of being replaced.
    """
    if abs(float(ridge.get("aspect_error", 0.0))) > 0.06:
        return False
    try:
        a = np.asarray(ridge["bevel_quad"], dtype=np.float64).reshape(4, 2)
        b = np.asarray(found["bevel_quad"], dtype=np.float64).reshape(4, 2)
    except (KeyError, ValueError):
        return False
    short_side = float(geometry.side_lengths(b).min())
    worst = float(np.max(np.linalg.norm(a - b, axis=1)))
    if worst > OUTLINE_AGREEMENT_FRAC * max(short_side, 1.0):
        return False
    return float(ridge.get("confidence", 0.0)) > float(found.get("confidence", 0.0)) + 1e-6


def _detect_outline(rgb: np.ndarray) -> tuple[dict, str, np.ndarray]:
    """The card outline: the colours lead, the surface look is always checked.

    The card's own colours carry the printed border the wear stage measures, so
    they are the first view. The surface look is the same edges seen as relief:
    the outer border is a bold ridge there, where a printed shape is not, and a
    bright patch cannot flatten it. Whenever the colour outline comes back
    unsure - low confidence, a wrong proportion, or no card at all - the edges
    are traced again in the surface look, and the stronger outline is used. A
    miss in one view then cannot lose the card. The picture the edges came from
    is returned too, so the repair of a missing side reads the same view.
    """
    try:
        found = detect.detect_card_outline(rgb)
    except detect.DetectionError:
        found = None
    unsure = found is None or (
        float(found.get("confidence", 0.0)) < SURFACE_LOOK_CONFIDENCE
        or float(found.get("aspect_error", 0.0)) > 0.06
    )
    if not unsure:
        return found, "colour", rgb
    relief = _surface_relief(rgb)
    try:
        ridge = detect.detect_card_outline(rgb, look=relief)
    except detect.DetectionError:
        if found is None:
            raise
        return found, "colour", rgb
    if found is None:
        # The colours could not separate the card from its surroundings at all,
        # so this outline comes from one view only. It is returned as a last
        # resort, capped at 0.5 so it is not called a sure find: the card then
        # starts with the default card box, unless the aspect repair completes a
        # missing side and lifts its confidence.
        ridge = dict(ridge)
        ridge["confidence"] = min(float(ridge.get("confidence", 0.0)), 0.5)
        return ridge, "surface", relief
    if _better_outline(ridge, found):
        # The surface look places the sides, but a photo whose colours show no
        # border is still an unsure reading: a shadow or a blur can leave a
        # relief ridge where there is no card edge to trust. The confidence the
        # colours gave is kept, so the flag for review that a low-confidence
        # outline sets is not lost by the second view.
        ridge = dict(ridge)
        ridge["confidence"] = min(
            float(ridge.get("confidence", 0.0)), float(found.get("confidence", 0.0))
        )
        return ridge, "surface", relief
    return found, "colour", rgb


def _warp_severity(frac: float) -> float:
    """Severity from a warp measured as a share of the card width."""
    if frac <= WARP_MIN_FRAC:
        return 0.0
    return float(min(100.0, 100.0 * (frac - WARP_MIN_FRAC) / (WARP_FULL_FRAC - WARP_MIN_FRAC)))


def _warp_metrics(traced: dict | None, quad) -> dict | None:
    """Per-edge bow and per-corner shift from the traced card boundary."""
    if not traced or int(traced.get("found", 0)) < 3:
        return None
    lengths = geometry.side_lengths(quad)
    width = float((lengths[0] + lengths[2]) * 0.5)
    if width <= 1.0:
        return None
    sides = {}
    for name in ("top", "right", "bottom", "left"):
        side = (traced.get("sides") or {}).get(name) or {}
        bow = float(side.get("bow_px", 0.0)) if side.get("found") else 0.0
        frac = bow / width
        sides[name] = {
            "bow_px": round(bow, 1),
            "bow_pct": round(frac * 100.0, 2),
            "severity": round(_warp_severity(frac), 3),
        }
    corners = {}
    pts = geometry.order_quad(quad)
    index = {"tl": 0, "tr": 1, "br": 2, "bl": 3}
    for name, i in index.items():
        point = (traced.get("corners") or {}).get(name)
        if point is None:
            shift = 0.0
        else:
            shift = float(np.hypot(float(point[0]) - float(pts[i][0]),
                                   float(point[1]) - float(pts[i][1])))
        frac = shift / width
        corners[name] = {
            "shift_px": round(shift, 1),
            "shift_pct": round(frac * 100.0, 2),
            "severity": round(_warp_severity(frac), 3),
        }
    return {"width_px": round(width, 1), "sides": sides, "corners": corners}


def _apply_warp_severity(wear: dict, warp: dict | None) -> None:
    """A warped edge or corner cannot score 10 just because it has no colour wear."""
    if not warp:
        return
    for name, info in warp["sides"].items():
        item = wear.get("edges", {}).get(name)
        if not isinstance(item, dict):
            continue
        item["warp_px"] = info["bow_px"]
        item["warp_pct"] = info["bow_pct"]
        if info["severity"] > float(item.get("severity", 0.0)):
            item["severity"] = info["severity"]
            item["warp_lowered"] = True
    adjacent = {
        "tl": ("top", "left"),
        "tr": ("top", "right"),
        "bl": ("bottom", "left"),
        "br": ("bottom", "right"),
    }
    for name, info in warp["corners"].items():
        item = wear.get("corners", {}).get(name)
        if not isinstance(item, dict):
            continue
        # A corner is warped when both sides that meet there bow; a single
        # bowed side only lowers that edge, not the two sharp corners on it.
        sides = adjacent.get(name, ())
        if not all(warp["sides"].get(side, {}).get("severity", 0.0) > 0.0 for side in sides):
            continue
        item["warp_px"] = info["shift_px"]
        item["warp_pct"] = info["shift_pct"]
        if info["severity"] > float(item.get("severity", 0.0)):
            item["severity"] = info["severity"]
            item["warp_lowered"] = True


def _clamp_outline_bow(bow, short_side: float) -> list[float]:
    limit = max(1.0, BOW_MAX_FRAC * short_side)
    return [float(min(limit, max(-limit, value))) for value in bow]


def _bowed_sides(quad, depths) -> dict:
    """Four side curves through the corners, sagging by ``depths`` at the middle.

    ``depths`` is (top, right, bottom, left) in photo pixels along that side's
    outward normal, so a positive depth bows the side away from the card. Each
    curve is the quadratic through both corners whose midpoint is the depth, in
    the p0/p1/normal form the Coons warp reads.
    """
    pts = np.asarray(quad, dtype=np.float64).reshape(4, 2)
    centre = pts.mean(axis=0)
    # bottom runs BL to BR because the warp reads its p0 as the bottom-left corner
    ends = {
        "top": (pts[0], pts[1]),
        "right": (pts[1], pts[2]),
        "bottom": (pts[3], pts[2]),
        "left": (pts[0], pts[3]),
    }
    sides = {}
    for name, depth in zip(("top", "right", "bottom", "left"), depths):
        p0, p1 = ends[name]
        d = p1 - p0
        normal = np.array([d[1], -d[0]], dtype=np.float64)
        length = float(np.hypot(normal[0], normal[1])) or 1.0
        normal = normal / length
        if float(np.dot(normal, (p0 + p1) * 0.5 - centre)) < 0.0:
            normal = -normal
        sides[name] = {
            "p0": p0,
            "p1": p1,
            "normal": normal,
            "coef": [-4.0 * depth, 4.0 * depth, 0.0],
            "bow_px": abs(float(depth)),
        }
    return sides


def _placed_outline(rgb: np.ndarray, quad, exact_quad: bool, outline_margin_px: float):
    """The outline the user placed: validated, refined unless exact, and its guide.

    The guide needs a little surrounding room, but grading that background as
    card material would create false chips and skew centering.
    """
    proposed = detect.validate_quad(rgb, quad)
    edge = proposed if exact_quad else detect.refine_outline_in_band(rgb, proposed)
    guide = (detect.expand_quad_outward(edge, outline_margin_px)
             if outline_margin_px else proposed)
    return edge, guide


def _rounded_quad(quad) -> list[list[float]]:
    """Quad corners rounded to two decimals for JSON."""
    return [[round(float(x), 2), round(float(y), 2)] for x, y in quad]


def _validate_outline_options(outline_margin_px, outline_bow):
    """Validate the guide margin and bow offsets; returns normalized bow or None."""
    if not np.isfinite(outline_margin_px) or not 0.0 <= outline_margin_px <= OUTLINE_MARGIN_MAX_PX:
        raise ValueError("outline margin must be between 0 and 30 photo pixels")
    if outline_bow is not None:
        if not isinstance(outline_bow, (list, tuple)) or len(outline_bow) != 4:
            raise ValueError("bow must be four side offsets")
        try:
            outline_bow = [float(value) for value in outline_bow]
        except (TypeError, ValueError):
            raise ValueError("bow offsets must be numbers") from None
        if not all(np.isfinite(value) for value in outline_bow):
            raise ValueError("bow offsets must be finite")
    return outline_bow


def _found_detection(found: dict, edge_look: str, detect_mode, auto: bool) -> dict:
    """Public detection record for a positively found outline."""
    bevel = found.get("bevel_quad", found["quad"])
    detection = {
        "auto": auto,
        "method": found["method"],
        "confidence": round(found["confidence"], 3),
        "look": edge_look,
        "rms": round(found["rms"], 3),
        "inlier_ratio": round(found["inlier_ratio"], 3),
        "aspect": round(found["aspect"], 4),
        "aspect_error": round(found["aspect_error"], 4),
        "angle": round(float(found.get("angle", 0.0)), 2),
        "right_angle_error": found.get("right_angle_error"),
        "border": found.get("border"),
        "bevel_quad": _rounded_quad(bevel),
        "boundary_margin_px": found.get("boundary_margin_px", 0.0),
        "surface_support": round(float(found["confidence"]), 3) if edge_look == "surface" else 0.0,
    }
    if detect_mode == "surface" and edge_look == "surface":
        detection["method"] = (
            "surface relief" if found["method"] == "auto" else found["method"] + "+relief"
        )
    return detection


def _repair_aspect(detection: dict, found: dict, look_img: np.ndarray, card_quad: np.ndarray,
                   boundary_quad: np.ndarray, h: int, w: int, warnings: list[str]):
    """Repair a missing side from the card aspect when confidence or shape is poor."""
    if not (found["confidence"] < OUTLINE_SURE or found.get("aspect_error", 0.0) > OUTLINE_ASPECT_RISK):
        return card_quad, boundary_quad
    candidate, repair = detect.repair_card_aspect(look_img, card_quad)
    if not repair["adjusted"]:
        return card_quad, boundary_quad
    card_quad = candidate
    boundary_quad = detect.expand_quad(
        card_quad, float(found.get("boundary_margin_px", BOUNDARY_MARGIN_DEFAULT_PX)), h, w
    )
    if not geometry.box_corners_ok(boundary_quad):
        boundary_quad = card_quad.copy()
    detection["bevel_quad"] = _rounded_quad(card_quad)
    detection["aspect_repair"] = repair
    if repair["repaired"]:
        detection.update({
            "method": found["method"] + "+aspect",
            "confidence": round(max(float(found["confidence"]), repair["confidence"]), 3),
        })
        warnings.append(
            "no edge was found on the card's %s, so that part of the outline was completed "
            "from the card's 2.5x3.5 proportion - check the outline before trusting the "
            "corner and edge numbers" % " and ".join(repair["inferred"])
        )
    else:
        detection["method"] = found["method"] + "+snap"
    lengths = geometry.side_lengths(card_quad)
    width = float((lengths[0] + lengths[2]) * 0.5)
    height = float((lengths[1] + lengths[3]) * 0.5)
    aspect = height / max(width, 1e-9)
    detection["aspect"] = round(aspect, 4)
    detection["aspect_error"] = round(abs(aspect / geometry.CARD_ASPECT - 1.0), 4)
    return card_quad, boundary_quad


def _not_card_reasons(sure: bool, square: bool, card_like: bool, confidence: float) -> str:
    """Explain why an automatic outline is not a sure card box."""
    reasons = []
    if not sure:
        reasons.append("the outline is only a guess at %.0f%% confidence" % (100.0 * confidence))
    if not square:
        reasons.append("the automatic outline's corners are not square")
    if not card_like:
        reasons.append("the automatic outline does not measure 2.5x3.5")
    return "; ".join(reasons)


def _fallback_outline(rgb: np.ndarray, detection: dict, found: dict, confidence: float,
                      why: str, warnings: list[str]):
    """Default card box when no positive outline was found and none was placed."""
    card_quad = detect.fallback_quad(rgb)
    detection.update({
        "found_method": found["method"],
        "found_confidence": round(confidence, 3),
        "default_outline": True,
        "method": "fallback",
        "confidence": 0.0,
        "bevel_quad": _rounded_quad(card_quad),
        "boundary_margin_px": 0.0,
        "surface_support": 0.0,
    })
    warnings.append(
        "the card was not positively found (%s) - a default 2.5x3.5 outline with 90 degree "
        "corners was used; drag it onto the card edge and analyse again" % why
    )
    not_measurable = (
        "the card was not positively found (%s), so corners, edges and surface were not "
        "graded - drag the default 2.5x3.5 outline onto the card edge and analyse again" % why
    )
    return card_quad, card_quad.copy(), detection, not_measurable


def _auto_outline(rgb: np.ndarray, quad, detect_mode, exact_quad: bool, outline_margin_px: float,
                  h: int, w: int, warnings: list[str]):
    """Detect the outline, repair or replace it; returns quad, guide, detection, note."""
    detection = {"auto": quad is None, "method": "manual", "confidence": 1.0}
    not_measurable = None
    try:
        found, edge_look, look_img = _detect_outline(rgb)
        card_quad = found.get("bevel_quad", found["quad"])
        boundary_quad = found["quad"]
        detection = _found_detection(found, edge_look, detect_mode, quad is None)
        card_quad, boundary_quad = _repair_aspect(
            detection, found, look_img, card_quad, boundary_quad, h, w, warnings
        )
        # A positive find is a 90-degree box at the card's own 2.5 x 3.5 ratio.
        sure = float(detection["confidence"]) >= OUTLINE_SURE
        square = geometry.box_corners_ok(
            card_quad,
            90.0 - geometry.BOX_RIGHT_ANGLE_TOL_DEG,
            90.0 + geometry.BOX_RIGHT_ANGLE_TOL_DEG,
        )
        card_like = geometry.box_card_ratio_error(card_quad) <= geometry.BOX_CARD_RATIO_TOL
        if not (sure and square and card_like):
            found_conf = float(detection["confidence"])
            why = _not_card_reasons(sure, square, card_like, found_conf)
            if quad is not None:
                card_quad, boundary_quad = _placed_outline(rgb, quad, exact_quad, outline_margin_px)
                detection = {"auto": False, "method": "manual", "confidence": 1.0, "surface_support": 0.0}
                warnings.append(
                    "the surface edge check did not find a sure 90 degree card box "
                    "(%s) - your outline was kept" % why
                )
            else:
                card_quad, boundary_quad, detection, not_measurable = _fallback_outline(
                    rgb, detection, found, found_conf, why, warnings
                )
    except detect.DetectionError as exc:
        kept = None
        if quad is not None:
            try:
                kept = _placed_outline(rgb, quad, exact_quad, outline_margin_px)
            except detect.DetectionError:
                kept = None
        if kept is not None:
            card_quad, boundary_quad = kept
            detection = {"auto": False, "method": "manual", "confidence": 1.0, "surface_support": 0.0}
            warnings.append(
                "the surface edge check could not find the card (%s) - your outline was kept" % exc
            )
        else:
            card_quad = detect.fallback_quad(rgb)
            boundary_quad = card_quad.copy()
            detection.update({"method": "fallback", "confidence": 0.0, "default_outline": True})
            warnings.append("%s - a default outline was used, adjust it manually" % exc)
            not_measurable = (
                "the card outline could not be found, so corners, edges and surface were not "
                "graded - drag the corners of the default 2.5x3.5 outline onto the card and "
                "analyse again"
            )
    return card_quad, boundary_quad, detection, not_measurable


def _traced_boundary(rgb: np.ndarray, card_quad: np.ndarray, bg_color, bg_spread: float,
                     bow_moved: bool, card_width: float):
    """Follow the card boundary only for a hand-set bow, within tolerance."""
    if not bow_moved:
        return None
    try:
        candidate = detect.trace_card_sides(rgb, card_quad, bg_color, bg_spread)
    except Exception:
        candidate = None
    if candidate and int(candidate.get("found", 0)) >= 3 and card_width > 1.0:
        if float(candidate.get("worst_px", 0.0)) <= TRACE_MAX_WORST_FRAC * card_width:
            return candidate
    return None


def _warp_and_trim(rgb: np.ndarray, card_quad: np.ndarray, bow_px: list[float], bow_moved: bool,
                   bg_color, bg_spread: float, exact_quad: bool, detection: dict,
                   warnings: list[str]):
    """Rectify the card, trim mat left by the outline and report a large trim."""
    # Preserve the measured side ratio. A fixed 5:7 destination silently
    # stretched any manually outlined card with a different true proportion.
    lengths = geometry.side_lengths(card_quad)
    measured_width = float((lengths[0] + lengths[2]) * 0.5)
    measured_height = float((lengths[1] + lengths[3]) * 0.5)
    if measured_width <= 1e-9 or measured_height <= 1e-9:
        raise ValueError("card outline has invalid side lengths")
    measured_height_width = measured_height / measured_width
    rect_h = max(1, int(round(RECT_WIDTH * measured_height_width)))
    if bow_moved:
        warped = geometry.warp_to_rect_bowed(rgb, _bowed_sides(card_quad, bow_px), RECT_WIDTH, rect_h)
    else:
        warped = geometry.warp_to_rect(rgb, card_quad, RECT_WIDTH, rect_h)
    rect_u8 = _to_u8(warped)
    if exact_quad:
        trim = {"top": 0, "bottom": 0, "left": 0, "right": 0}
    else:
        rect_u8, trim = _fit_card(rect_u8, bg_color, bg_spread)
    if any(trim.values()):
        detection["rect_trim"] = trim
        if max(trim.values()) > RECT_TRIM_WARN_PX:
            warnings.append(
                "the outline sits %d-%d px outside the card, so the card's own edge was "
                "found and used instead - drag the outline onto the card edge for an exact "
                "outline" % (min(trim.values()), max(trim.values()))
            )
    return rect_u8, rect_h


def _read_printed_frame(rect_u8: np.ndarray, frame: dict, printed, listed_pcts, suggestion: dict,
                        rect_h: int, warnings: list[str]) -> dict:
    """Replace the detector frame with the photographed printed border when plausible."""
    if printed:
        ok, why = borders.plausible(printed, listed_pcts)
        if ok:
            frame = borders.frame_from_pcts(printed, RECT_WIDTH, rect_h)
            frame["confidence"] = suggestion.get("confidence", {})
        else:
            warnings.append(
                "the border read from this photo is not usable (%s), so the centering "
                "frame came from the border detector - check the outline and the lighting"
                % why
            )
    return frame


def _centering_frame(rect_u8: np.ndarray, frame: dict, detection: dict, suggestion: dict,
                     listed_pcts, bg_color, card, rect_h: int, warnings: list[str]):
    """Measure the printed border and centering frame; report why centering may be unset."""
    centering_measured = True
    centering_note = None
    border_colour = None
    if isinstance(detection.get("border"), dict):
        border_colour = detection["border"].get("colour")
    border_on_bed = False
    if border_colour is not None:
        try:
            border_on_bed = float(np.linalg.norm(
                np.asarray(border_colour, dtype=np.float32)[:3]
                - np.asarray(bg_color, dtype=np.float32)[:3])) <= borders.BORDER_TOL
        except (TypeError, ValueError):
            border_on_bed = False
    if border_on_bed:
        centering_measured = False
        centering_note = (
            "The card's border is the same colour as the surface it lies on, so its "
            "edge cannot be found and centering was not measured. Photograph the "
            "card on a surface of another colour."
        )
        warnings.append(centering_note)

    printed = borders.printed_border_pcts(rect_u8, frame, border_colour)
    # A plain border of any colour (white, cream, yellow, green, blue, purple,
    # gray) on an inner area of the same colour, or an outline that sits a few
    # pixels outside the card, can defeat the detector's inner line. The plain
    # border itself is measured from the card edge inward and its frame is used
    # when the four sides give a plausible card border.
    if centering_measured:
        plain = borders.card_border_pcts(rect_u8)
        if plain and borders.plausible(plain, listed_pcts)[0]:
            printed = plain
    if not printed and centering_measured:
        centering_measured = False
        centering_note = (
            "The printed border could not be read on this photo, so centering was "
            "not measured. Usually the border is the same colour as the surface "
            "the card lies on, or the card's edge is worn; a photo of the card on "
            "a surface of another colour measures it."
        )
        warnings.append(centering_note)
    frame = _read_printed_frame(rect_u8, frame, printed, listed_pcts, suggestion, rect_h, warnings)
    return _validate_centering_frame(
        frame, rect_h, listed_pcts, suggestion, centering_measured, centering_note, warnings, card
    )


def _validate_centering_frame(frame, rect_h, listed_pcts, suggestion,
                              centering_measured, centering_note, warnings, card):
    if centering_measured:
        ok, why = borders.plausible(borders.measured_pcts(frame, RECT_WIDTH, rect_h))
        if not ok:
            centering_measured = False
            centering_note = (
                "This photo does not give a border to measure from (%s), so the frame marks "
                "the outer edge only and centering is not measured - adjust the outline or "
                "use a photo of the whole card on a plain background." % why
            )
            warnings.append(
                "centering is not measured on this photo: %s - the outline is probably not "
                "on the card edge" % why
            )
    if listed_pcts is not None and centering_measured:
        ok, why = borders.plausible(borders.measured_pcts(frame, RECT_WIDTH, rect_h), listed_pcts)
        if not ok:
            frame = borders.frame_from_pcts(listed_pcts, RECT_WIDTH, rect_h)
            frame["confidence"] = suggestion.get("confidence", {})
            centering_measured = False
            centering_note = (
                "The printed border could not be read on this photo (%s), so the frame is "
                "the listed border placed evenly on the card. It is used for the wear zones "
                "only; centering is not measured." % why
            )
            warnings.append(
                "no border line on this photo is usable (%s), so the frame is the listed "
                "%s border centred on the card and the centering is an assumption, not a "
                "measurement - use a photo of the whole card on a plain background"
                % (why, borders.describe(card))
            )
    return frame, centering_measured, centering_note


def _catalog_reference(card, game: str, side: str, frame: dict, rect_h: int, warnings: list[str]):
    """Let a listed catalog border set the frame and report any mismatch."""
    reference = None
    if not isinstance(card, dict):
        return frame, reference
    reference = borders.reference(card, game, side, frame, RECT_WIDTH, rect_h)
    if reference is None:
        warnings.append(
            "no border is listed for %s in the border catalog - the centering "
            "frame came from this photo" % borders.describe(card)
        )
        return frame, reference
    listed = reference["frame"]
    listed["confidence"] = frame.get("confidence", {})
    frame = listed
    if not reference["flush"]:
        warnings.append(
            "the border listed for %s set the frame width; this photo's own border "
            "reads up to %.1f%% of the card wider or narrower, so the line found on "
            "the photo may be the artwork edge - check the outline, and the catalog "
            "row if the card is not that card"
            % (reference["card"], reference["max_delta_pct"])
        )
    reference = {k: v for k, v in reference.items() if k != "frame"}
    return frame, reference


def _tilt_note(border_tilt: dict | None) -> str | None:
    """Warn text for an askew inner border, or None when no side is tilted."""
    worst = (border_tilt or {}).get("worst")
    if not worst:
        return None
    return (
        "the printed inner border is askew: the %s border is %.1f px wider at the %s "
        "than at the %s (%.2f%% of the card width). This is a centering issue; the "
        "centering line sits at the mean border width along the side"
        % (worst["side"], worst["px"], worst["wide_end"], worst["narrow_end"], worst["pct"])
    )


def _append_bow_warnings(warnings: list[str], bow_note, warp: dict | None, wear: dict) -> None:
    """Add the bow note, or a measured warp note, with the cut-notch exception."""
    if bow_note:
        traced_bow = max(
            (info["bow_pct"] for info in (warp or {}).get("sides", {}).values()),
            default=0.0,
        )
        cut_damage = max(
            (float(item.get("damage_pct", 0.0)) for item in wear["edges"].values()),
            default=0.0,
        )
        if not (warp and traced_bow < detect.BOW_WARN_PCT and cut_damage >= CUT_BOW_DAMAGE_PCT):
            warnings.append(bow_note)
    if warp and not bow_note:
        worst_side = max(warp["sides"].items(), key=lambda kv: kv[1]["bow_px"])
        if worst_side[1]["severity"] > 0.0:
            warnings.append(
                "the card edge is warped: its %s edge runs %.1f px off a straight line "
                "(%.1f%% of the card width)"
                % (worst_side[0], worst_side[1]["bow_px"], worst_side[1]["bow_pct"])
            )


def _outline_reliable(detection: dict) -> bool:
    """Outline is reliable when manual, sure, and not finished from too few sides."""
    reliable = detection.get("method") == "manual" or detection.get("confidence", 0.0) >= OUTLINE_SURE
    if (detection.get("aspect_repair") or {}).get("anchored_sides", 4) < 3:
        reliable = False
    return reliable


def _border_width_guard(not_measurable, border: dict, wear: dict, warnings: list[str]):
    """Flag wear as ungraded when no border was found and the edge shows no wear."""
    widths = border.get("widths") or {}
    # No card border when most sides read none; one bogus side (a printed
    # design on the border) must not turn the card measurable again.
    tiny = sum(1 for value in widths.values() if float(value) <= 1.0)
    if not (not_measurable is None and widths and tiny >= 3):
        return not_measurable
    border_ok = int(border.get("votes", 0)) > 0 and float(border.get("spread", 0.0)) <= BORDER_MAX_SPREAD
    edge_damage = [float(item.get("damage_pct", 0.0)) for item in wear["edges"].values()]
    corner_damage = [float(item.get("damage_pct", 0.0)) for item in wear["corners"].values()]
    worn_edge = border_ok and (
        (bool(edge_damage) and max(edge_damage) > BORDER_WEAR_MIN_PCT)
        or (bool(corner_damage) and max(corner_damage) > BORDER_WEAR_MIN_PCT)
    )
    if worn_edge:
        warnings.append(
            "the card border is worn or fuzzy, so the border width could not be "
            "read; corners and edges were still graded from the card edge"
        )
        return not_measurable
    not_measurable = (
        "no card border was found inside the outline on any side, so corners, "
        "edges and surface were not graded - the outline is probably on the "
        "mat or the printed area, so drag it onto the card edge and analyse again"
    )
    warnings.append(not_measurable)
    return not_measurable


def _border_edge_warnings(not_measurable, border: dict, widths: dict, centering_measured: bool,
                          warnings: list[str]) -> None:
    """Outline hints when border width is missing or inconsistent."""
    if not_measurable is not None or not widths or centering_measured:
        return
    if min(widths.values()) < BORDER_TINY_WIDTH_PX:
        warnings.append(
            "no card border was found inside the outline - it may be sitting on the "
            "printed area instead of the card edge, so check the outline"
        )
    elif float(border.get("spread", 0.0)) > BORDER_MAX_SPREAD:
        warnings.append(
            "the border colour is not consistent around the card (%.0f levels of "
            "spread) - the outline may not be on the card edge" % float(border["spread"])
        )


def _centering_reference(listed_pcts) -> dict | None:
    """Where a well-centered copy of this set puts its printed border."""
    if not listed_pcts:
        return None
    total_x = float(listed_pcts["left"]) + float(listed_pcts["right"])
    total_y = float(listed_pcts["top"]) + float(listed_pcts["bottom"])
    if total_x <= CENTERING_REF_MIN_TOTAL or total_y <= CENTERING_REF_MIN_TOTAL:
        return None
    return {
        "left_pct": round(100.0 * float(listed_pcts["left"]) / total_x, 2),
        "top_pct": round(100.0 * float(listed_pcts["top"]) / total_y, 2),
    }



def _groq_surface_review(rect_u8: np.ndarray, surface: dict) -> dict:
    """Ask Groq to reject false-positive surface marks only; never assess corners."""
    if float(surface.get("area_pct", 0.0) or 0.0) <= 2.0:
        return surface
    marks = surface.get("defects") or []
    if not marks or not card_prices.groq_configured():
        return surface

    candidates = []
    for index, mark in enumerate(marks):
        if not isinstance(mark, dict):
            continue
        candidates.append({
            "id": index,
            "kind": str(mark.get("kind") or "scratch"),
            "box": mark.get("box"),
            "length_px": mark.get("length", 0),
            "area_pct": mark.get("area_pct", 0),
            "severity": mark.get("severity", 0),
        })
    if not candidates:
        return surface

    data_url = imaging.png_data_url(rect_u8)
    if not data_url:
        return surface
    prompt = (
        "Review ONLY the listed candidate defects on the card's printed surface. "
        "Do not grade, inspect, describe, or make decisions about corners, edges, "
        "centering, or corner shape. The task is to identify candidate surface marks "
        "that are clearly false positives caused by printed artwork, normal ink or "
        "texture, foil/reflection, glare, shadow, compression, or image noise. "
        "Reject a candidate only when the image clearly shows it is not physical "
        "surface damage. Keep uncertain candidates. Do not invent candidates or "
        "change their measurements. Return JSON only in this exact form: "
        '{"rejected_ids":[integer,...]}. Candidate list: %s'
        % candidates
    )
    try:
        answer = card_prices.groq_vision([{
            "role": "user",
            "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": data_url}},
            ],
        }])
        parsed = card_prices.groq_json(answer, key="rejected_ids")
        rejected = parsed.get("rejected_ids") if isinstance(parsed, dict) else None
        if not isinstance(rejected, list):
            return surface
        valid_ids = {item["id"] for item in candidates}
        rejected_ids = {
            value for value in rejected
            if isinstance(value, int) and not isinstance(value, bool) and value in valid_ids
        }
        if not rejected_ids:
            surface["groq_review"] = {
                "checked": True, "removed": 0,
                "model": card_prices.groq_vision_model(),
            }
            return surface

        kept = [
            mark for index, mark in enumerate(marks)
            if index not in rejected_ids and isinstance(mark, dict)
        ]
        counts = dict(surface.get("counts") or {})
        for kind in ("scratch", "scuff", "fade", "fish_eye"):
            counts[kind] = sum(1 for mark in kept if mark.get("kind") == kind)
        surface["defects"] = kept
        surface["counts"] = counts
        surface["count"] = len(kept)
        surface["severity"] = round(min(
            100.0,
            float(surface.get("snow_severity", 0.0) or 0.0)
            + sum(float(mark.get("severity", 0.0) or 0.0) for mark in kept),
        ), 3)
        surface["groq_review"] = {
            "checked": True, "removed": len(rejected_ids),
            "model": card_prices.groq_vision_model(),
        }
        return surface
    except Exception as exc:
        surface["groq_review"] = {
            "checked": False, "removed": 0, "note": str(exc)[:240],
        }
        return surface


def _result_record(side: str, game: str, h: int, w: int, rect_h: int, card_quad, boundary_quad,
                   bow_px: list[float], detection: dict, rect_u8: np.ndarray, frame: dict,
                   wear: dict, warp: dict | None, bow: dict, border_tilt: dict, wedge_info: dict,
                   corners_rounded: bool, corner_shape_source: str, centering_reference, reference, quality: dict,
                   not_measurable, centering_measured: bool, centering_note,
                   outline_reliable: bool, warnings: list[str], started: float) -> dict:
    """Build the public analysis response."""
    quad_used = boundary_quad if boundary_quad is not None else card_quad
    # Report dimensions measured from the detected outline before rectification.
    side_lengths = geometry.side_lengths(card_quad)
    measured_width = float((side_lengths[0] + side_lengths[2]) * 0.5)
    measured_height = float((side_lengths[1] + side_lengths[3]) * 0.5)
    short_side = min(measured_width, measured_height)
    measured_ratio = (
        {"width": round(measured_width / short_side, 4),
         "height": round(measured_height / short_side, 4)}
        if short_side > 1e-9 else None
    )
    return {
        "side": side,
        "game": game,
        "game_label": games.label(game),
        # The corner shape comes from the measured corner arcs, not from the game:
        # sports cards can have round corners and TCG cards can have square ones.
        "corner_shape": "rounded" if corners_rounded else "square",
        "corner_shape_source": corner_shape_source,
        "source": {"w": int(w), "h": int(h)},
        "rect": {"w": RECT_WIDTH, "h": rect_h},
        "detected_sides_px": {
            "top": round(float(side_lengths[0]), 2),
            "right": round(float(side_lengths[1]), 2),
            "bottom": round(float(side_lengths[2]), 2),
            "left": round(float(side_lengths[3]), 2),
        },
        "detected_side_ratio": measured_ratio,
        "detected_height_width_ratio": round(measured_height / measured_width, 5)
            if measured_width > 1e-9 else None,
        "source_scale": round(geometry.rectified_scale(card_quad, RECT_WIDTH), 4),
        "outline_scale": 1.0,
        "quad": _rounded_quad(quad_used),
        "edge_quad": _rounded_quad(card_quad),
        "warp_quad": _rounded_quad(card_quad),
        "outline_bow": [round(value, 2) for value in bow_px],
        "detection": detection,
        "rectified": imaging.png_data_url(rect_u8),
        "frame": {
            "left": float(frame["left"]),
            "right": float(frame["right"]),
            "top": float(frame["top"]),
            "bottom": float(frame["bottom"]),
            "confidence": {k: round(v, 2) for k, v in frame["confidence"].items()},
        },
        "metrics": {
            "corners": wear["corners"],
            "edges": wear["edges"],
            "surface": wear["surface"],
        },
        "warp": warp,
        "foil_pct": wear["foil_pct"],
        "glare_pct": wear["glare_pct"],
        "bow": bow,
        "border_tilt": border_tilt,
        "whitening_measurable": wear["whitening_measurable"],
        "corner_radius": {k: v["radius"] for k, v in wedge_info.items()},
        "corner_rule": "edge-style" if corners_rounded else "corner-style",
        "centering_reference": centering_reference,
        "border_refs": wear["border_refs"],
        "reference": reference,
        "reference_image": None,
        "damage_threshold": wear["damage_threshold"],
        "damage_sigma": wear["damage_sigma"],
        "zones": wear["zones"],
        "findings": wear["findings"],
        "pixels": wear["pixels"],
        "colour_map": wear["colour_map"],
        "corner_views": wear.get("corner_views") or {},
        "quality": quality,
        "measurable": not_measurable is None,
        "centering_measured": centering_measured,
        "centering_note": centering_note,
        "outline_reliable": outline_reliable,
        "measure_note": not_measurable,
        "warnings": warnings,
        "timing_ms": int((time.time() - started) * 1000),
    }


def _prepare_photo(raw: bytes, outline_margin_px: float, outline_bow):
    """Validate options, start the timer and decode the photo."""
    outline_bow = _validate_outline_options(outline_margin_px, outline_bow)
    started = time.time()
    rgb = imaging.decode_image(raw)
    h, w = rgb.shape[:2]
    if min(h, w) < MIN_PHOTO_SIDE_PX:
        raise ValueError("image is too small to grade")
    return rgb, h, w, outline_bow, started


def _initial_outline(rgb, quad, detect_mode, exact_quad, outline_margin_px, h, w, warnings):
    """Automatic outline, or the outline placed by the browser."""
    if quad is None or detect_mode == "surface":
        return _auto_outline(rgb, quad, detect_mode, exact_quad, outline_margin_px, h, w, warnings)
    card_quad, boundary_quad = _placed_outline(rgb, quad, exact_quad, outline_margin_px)
    return card_quad, boundary_quad, {"auto": False, "method": "manual", "confidence": 1.0}, None


def _outline_bow_plan(card_quad, outline_bow, detection) -> tuple[float, list[float], bool]:
    """Clamp the hand-set bow, record it and report if it moves the outline."""
    lengths = geometry.side_lengths(card_quad)
    short_side = float(lengths.min())
    card_width = float((lengths[0] + lengths[2]) * 0.5)
    bow_px = (_clamp_outline_bow(outline_bow, short_side)
              if outline_bow is not None else [0.0, 0.0, 0.0, 0.0])
    detection["outline_bow"] = [round(value, 1) for value in bow_px]
    bow_moved = any(abs(value) > BOW_MOVE_MIN_PX for value in bow_px)
    return card_width, bow_px, bow_moved


def _frame_and_bow(rect_u8, bg_color, bg_spread, rect_h: int, game: str = "",
                   corner_shape: str | None = None):
    """Corner wedges, border suggestion, bow profile and first centering frame.

    An explicit user-selected shape takes precedence over automatic photo
    detection. Without an override, matching corner arcs and the game fallback
    retain the existing automatic behaviour.
    """
    if corner_shape in ("round", "rounded", "square"):
        corners_rounded = corner_shape != "square"
        source = "user"
    else:
        _, probe_info = defects.corner_wedges(rect_u8, bg_color, bg_spread, rounded=True)
        if probe_info:
            corners_rounded, source = True, "photo"
        else:
            corners_rounded, source = game != "sports", "fallback"
    wedges, wedge_info = defects.corner_wedges(
        rect_u8, bg_color, bg_spread, rounded=corners_rounded
    )
    suggestion = detect.suggest_inner_frame(rect_u8)
    bow = detect.bow_profile(rect_u8, suggestion, bg_color, bg_spread)
    frame = detect.average_frame(suggestion, bow, RECT_WIDTH, rect_h)
    return wedges, wedge_info, corners_rounded, source, suggestion, bow, frame

def _append_aspect_warning(detection: dict, warnings: list[str]) -> None:
    aspect_err = detection.get("aspect_error")
    if aspect_err is not None and aspect_err > ASPECT_WARN_ERROR:
        warnings.append(
            "card outline measures %.1f%% off a 2.5x3.5 aspect - perspective or a "
            "cropped edge can skew every measurement" % (aspect_err * 100.0)
        )


def analyse_photo(
    raw: bytes,
    side: str = "front",
    quad=None,
    game: str = "",
    outline_margin_px: float = 0.0,
    detect_mode=None,
    corner_shape=None,
    ignore=None,
    exact_quad: bool = False,
    outline_bow=None,
    card=None,
) -> dict:
    """Analyse one side photo and return measurements, guides and flags."""
    game = games.resolve(card, game)
    rgb, h, w, outline_bow, started = _prepare_photo(raw, outline_margin_px, outline_bow)
    warnings: list[str] = []
    card_quad, boundary_quad, detection, not_measurable = _initial_outline(
        rgb, quad, detect_mode, exact_quad, outline_margin_px, h, w, warnings
    )
    tight_scan = bool(quad is None or detect_mode == "surface") and detect.tight_card_scan(rgb)
    if tight_scan and card_quad is not None and detect.quad_has_surround(rgb, card_quad):
        # The detector already found the card, and a mat or rim is still
        # outside it. Using the picture frame would swallow that surround.
        tight_scan = False
    if tight_scan:
        # The photo is the card. An outline that sits on the inner printed
        # frame would crop the real corners away, so the scan frame is used.
        card_quad = detect.scan_quad(rgb)
        boundary_quad = card_quad.copy()
        detection = dict(detection)
        detection["tight_scan"] = True
        detection["method"] = (
            "scan-frame" if detection.get("method") in (None, "fallback", "manual")
            else str(detection.get("method")) + "+scan"
        )
        detection["confidence"] = max(float(detection.get("confidence", 0.0)), 0.85)
        detection["bevel_quad"] = _rounded_quad(card_quad)
        detection["default_outline"] = False
        not_measurable = None
        warnings = [w for w in warnings if "default" not in w and "not positively found" not in w]
        warnings.append(
            "this photo is a tight card scan, so the card edge is the picture frame "
            "and the corners are read from the scan itself"
        )
    bg_color, bg_spread = detect.background_stats(rgb)
    if tight_scan:
        # The photo edge is the printed border, not a mat. Using that colour as
        # background would mark the border as empty and hide corner wear.
        bg_color, bg_spread = detect.SCAN_BG_COLOR, detect.SCAN_BG_SPREAD
        exact_quad = True
    card_width, bow_px, bow_moved = _outline_bow_plan(card_quad, outline_bow, detection)
    traced = _traced_boundary(rgb, card_quad, bg_color, bg_spread, bow_moved, card_width)
    rect_u8, rect_h = _warp_and_trim(
        rgb, card_quad, bow_px, bow_moved, bg_color, bg_spread, exact_quad, detection, warnings
    )
    wedges, wedge_info, corners_rounded, corner_shape_source, suggestion, bow, frame = _frame_and_bow(
        rect_u8, bg_color, bg_spread, rect_h, game, corner_shape=corner_shape
    )
    bow["shift"] = frame["shift"]
    if not bow_moved:
        bow["note"] = None
    bow_note = bow["note"]

    row = borders.listed(card, game, side) if isinstance(card, dict) else None
    listed_pcts = row["pcts"] if row else None
    frame, centering_measured, centering_note = _centering_frame(
        rect_u8, frame, detection, suggestion, listed_pcts, bg_color, card, rect_h, warnings
    )
    frame, reference = _catalog_reference(card, game, side, frame, rect_h, warnings)
    border_tilt = borders.border_tilt(rect_u8)
    wear = defects.analyse(
        rect_u8, bg_color, bg_spread, frame,
        exclude=wedges, corner_as_edge=corners_rounded, ignore=ignore,
        source_scale=geometry.rectified_scale(card_quad, RECT_WIDTH),
        tight_scan=bool(detection.get("tight_scan")),
        corner_radius={k: v["radius"] for k, v in wedge_info.items()},
        corner_shape="rounded" if corners_rounded else "square",
    )
    wear["surface"] = _groq_surface_review(rect_u8, wear["surface"])
    warp = _warp_metrics(traced, card_quad) if bow_moved else None
    _apply_warp_severity(wear, warp)
    quality = detect.capture_quality(rect_u8, card_quad, rgb, wear["glare_pct"])
    warnings.extend(quality["warnings"])
    warnings.extend(wear["notes"])
    _append_bow_warnings(warnings, bow_note, warp, wear)
    tilt_note = _tilt_note(border_tilt)
    if tilt_note:
        warnings.append(tilt_note)
    if not_measurable:
        warnings.append(not_measurable)
    outline_reliable = _outline_reliable(detection)
    border = detection.get("border") or {}
    widths = border.get("widths") or {}
    if not detection.get("tight_scan"):
        not_measurable = _border_width_guard(not_measurable, border, wear, warnings)
    _border_edge_warnings(not_measurable, border, widths, centering_measured, warnings)
    _append_aspect_warning(detection, warnings)
    centering_reference = _centering_reference(listed_pcts)
    return _result_record(
        side, game, h, w, rect_h, card_quad, boundary_quad, bow_px, detection, rect_u8, frame,
        wear, warp, bow, border_tilt, wedge_info, corners_rounded, corner_shape_source,
        centering_reference, reference, quality,
        not_measurable, centering_measured, centering_note, outline_reliable, warnings, started,
    )


def _grade_side_payload(side: str, item: dict, scale: str, profile: dict | None, game: str) -> dict:
    """Validate one side payload and grade it."""
    metrics = item.get("metrics") or {}
    if not isinstance(metrics, dict) or not metrics:
        raise ValueError("%s has no measurements to grade" % side)
    if not isinstance(item.get("frame"), dict):
        raise ValueError("%s has no inner-frame positions" % side)
    return scales.grade_side(
        item.get("rect") or {"w": RECT_WIDTH, "h": round(RECT_WIDTH * geometry.CARD_ASPECT)},
        item.get("frame") or {},
        metrics,
        scale,
        profile=profile,
        side=side,
        measurable=bool(item.get("measurable", True)),
        centering_ok=bool(item.get("outline_reliable", True))
        and bool(item.get("centering_measured", True)),
        game=game,
        centering_reference=item.get("centering_reference"),
        border_tilt=item.get("border_tilt"),
    )


def _card_result(scale: str, game: str, profile: dict | None, side_results: dict,
                 combined: dict | None) -> dict:
    """Assemble the grade response before its text summary."""
    return {
        "scale": scale,
        "scale_label": scales.SCALE_LABELS.get(scale, scale),
        "game": game,
        "game_label": games.label(game),
        "corner_profile": "%s corner grading" % TCG_GAMES.get(game, "Card"),
        "calibration": {
            "active": bool(profile),
            "cards": (profile or {}).get("source", {}).get("cards"),
            "created": (profile or {}).get("created"),
        },
        "sides": {k: v for k, v in side_results.items() if v},
        "combined": combined,
    }


def grade_request(payload: dict) -> dict:
    """Grade the analysed sides from the numbers the browser holds."""
    game = games.resolve(payload.get("card"), payload.get("game"))
    scale = payload.get("scale", "bgs")
    if scale not in scales.CENTERING_BANDS:
        scale = "bgs"
    profile = calibration.load()
    sides_payload = payload.get("sides") or {}
    side_results: dict[str, dict | None] = {"front": None, "back": None}
    for side in SIDES:
        item = sides_payload.get(side)
        if item:
            side_results[side] = _grade_side_payload(side, item, scale, profile, game)
    combined = scales.combine_sides(side_results, scale)
    result = _card_result(scale, game, profile, side_results, combined)
    result["summary"] = scales.build_summary(result, combined, scale, games.label(game) if game else None)
    return result
