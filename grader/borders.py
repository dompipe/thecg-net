"""Per-card printed-border catalog and photo border measurement.

Each copy of one card has the same printed border width: the gap from the card
edge to the inner frame line. The catalog stores that width in percent, and a
photo supplies where this copy was cut. Together they place the centering frame.

Catalog CSV columns:
    game,set,number,side,border_left_pct,border_right_pct,border_top_pct,
    border_bottom_pct,source,note
``number`` or ``set`` may be ``*`` for a whole set or a shared border.
"""

from __future__ import annotations

import csv
import os
import unicodedata

import numpy as np

from .geometry import CARD_HEIGHT_MM, CARD_WIDTH_MM

ENV = "CARDER_BORDERS"
DEFAULT_PATH = "borders.csv"

FIELDS = (
    "game", "set", "number", "side",
    "border_left_pct", "border_right_pct", "border_top_pct", "border_bottom_pct",
    "source", "note",
)
BORDER_FIELDS = ("left", "right", "top", "bottom")

# How far a photo's border may sit from the catalog before a warning, in pct.
TOLERANCE_PCT = 1.0

CARD_MM = (CARD_WIDTH_MM, CARD_HEIGHT_MM)  # width, height of a standard card (2.5 x 3.5 in)
WIDEST_MM = 9.0       # wider than any printed card border
NARROWEST_MM = 0.15   # thinner readings are noise, not a border

# Photo border-reading thresholds.
BORDER_TOL = 42.0       # RGB distance still counted as border colour
BORDER_MAJORITY = 0.6   # share of a line that must match the border colour
REPEAT_WINDOW = 3       # other-colour lines a border may cross
EDGE_BLEND = 5          # edge lines where print blends with the mat
MAX_BORDER_PCT = 0.12   # widest printable border as a share of a side
INNER_FLOOR = 3         # inner lines nearer the edge are ignored
SPLIT_LIMIT = 0.45      # side may differ from the border width by this share
TOTAL_LIMIT = 0.6       # side may miss the listed total by this many percent

# Minimum line samples for a reliable median and scanning stride.
MIN_LINE_STEP = 600
MIN_BORDER_PX = 2
MIN_EDGE_SAMPLES = 8
PAIR_DISAGREE_SHARE = 0.7  # one_width: sides may differ by <= 0.7 * mean

# Plain-border measurement: a solid outer border of any colour is read from
# the card edge inward, so white, cream, yellow, green, blue, purple, gray,
# black and gold borders are all measured the same way. Lines where print
# meets the border give its true width; lines where the inner area has the
# same colour cross later, so the most common low width is the border. This is
# a fallback when the detector's inner line gives no usable border frame (for
# example a cream border around a cream text area on a 1990 Fleer back, or a
# coloured Pokemon border around an art box of another colour).
PLAIN_TOL = 35.0        # RGB levels that leave the border colour
PLAIN_RUN = 3           # pixels that must leave the border colour
PLAIN_START_PX = 8      # edge pixels ignored (cut and antialias)
PLAIN_MIN_LINES = 12    # lines with a readable crossing needed per side
PLAIN_BIN_PX = 2.0
PLAIN_CLUSTER_PX = 5.0
PLAIN_REF_TOL = 60.0    # line edge colour may differ this far from the side's

# Askew inner border: one border line tilted so one end of its side is wider.
TILT_WARN_PX = 4.5       # px width change from one end of the side to the other
TILT_WARN_PCT = 0.4      # ... and as a share of the card width
TILT_MAX_RMS = 1.6       # px; a straight tilt fits the side, a step does not
TILT_EDGE_TRIM = 0.12    # share skipped at each end: the corner borders join there
TILT_MIN_SAMPLES = 12    # valid lines needed for a fit
TILT_MIN_WIDTH_PX = 8.0  # median border width needed to trust a width reading
TILT_ENDS = {
    "left": ("top", "bottom"),
    "right": ("top", "bottom"),
    "top": ("left", "right"),
    "bottom": ("left", "right"),
}


def catalog_path() -> str:
    return os.environ.get(ENV) or os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), DEFAULT_PATH
    )


def normalise_set(value) -> str:
    """Lowercase, accent-free, punctuation-trimmed set name for matching."""
    text = str(value or "").strip().lower()
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.replace("&", " and ").replace("'", "").replace(".", "")
    return " ".join(text.split())


def normalise_number(value) -> str:
    """Collector number without set size: '004/102' and '4' are one card."""
    text = str(value or "").strip().lower().lstrip("#").strip()
    text = text.split("/", 1)[0]
    text = " ".join(text.split())
    if text.isdigit():
        text = str(int(text))
    return text


def key(game, set_name, number, side) -> tuple:
    return (
        normalise_set(game),
        normalise_set(set_name),
        normalise_number(number),
        str(side or "front").lower(),
    )


def _parse_row(row: dict) -> dict | None:
    try:
        pcts = {name: float(row["border_%s_pct" % name]) for name in BORDER_FIELDS}
    except (TypeError, ValueError, KeyError):
        return None
    if any(not 0.0 <= value <= 45.0 for value in pcts.values()):
        return None
    return {
        "game": normalise_set(row.get("game")),
        "set": normalise_set(row.get("set")),
        "number": normalise_number(row.get("number")),
        "side": str(row.get("side") or "front").strip().lower(),
        "pcts": pcts,
        "source": (row.get("source") or "").strip(),
        "note": (row.get("note") or "").strip(),
    }


def load(path: str | None = None) -> dict | None:
    """Read the catalog, or None when there is no usable file."""
    target = path or catalog_path()
    try:
        with open(target, "r", encoding="utf-8", newline="") as fh:
            rows = {}
            for row in csv.DictReader(fh):
                parsed = _parse_row(row)
                if parsed is None:
                    continue
                rows[key(row.get("game"), row.get("set"), row.get("number"), row.get("side"))] = parsed
    except OSError:
        return None
    return rows or None


def lookup(rows: dict | None, game, set_name, number, side: str = "front"):
    """Find one card's row: the card itself first, then its set or game default."""
    if not rows:
        return None
    game_k = normalise_set(game)
    set_k = normalise_set(set_name)
    number_k = normalise_number(number)
    side_k = str(side or "front").lower()
    tries = [
        (game_k, set_k, number_k, side_k),
        (game_k, set_k, "*", side_k),
        (game_k, "*", number_k, side_k),
        (game_k, "*", "*", side_k),
    ]
    if side_k != "front":
        tries += [
            (game_k, set_k, number_k, "front"),
            (game_k, set_k, "*", "front"),
        ]
    for candidate in tries:
        if candidate in rows:
            return rows[candidate]
    return None


def _matches(line, ref) -> bool:
    """True when enough of a pixel line matches the border colour."""
    return float((np.linalg.norm(line - ref, axis=-1) <= BORDER_TOL).mean()) >= BORDER_MAJORITY


def walk_out(line_at, start: int, ref) -> int:
    """Count border-coloured lines outside the inner line at ``start``."""
    width = 0
    gap = 0
    for i in range(start - 1, -1, -1):
        if _matches(line_at(i), ref):
            width += 1 + gap
            gap = 0
        else:
            gap += 1
            if gap > REPEAT_WINDOW:
                break
    return width


def side_lines(inner: dict | None, w: int, h: int) -> dict:
    """Inner border of each side, as a distance from that side's cut edge."""
    if not isinstance(inner, dict):
        return {}
    try:
        lines = {
            "left": int(round(float(inner["left"]))),
            "right": int(round(w - float(inner["right"]))),
            "top": int(round(float(inner["top"]))),
            "bottom": int(round(h - float(inner["bottom"]))),
        }
    except (KeyError, TypeError, ValueError):
        return {}
    return {
        name: value for name, value in lines.items()
        if INNER_FLOOR <= value < (w if name in ("left", "right") else h)
    }


def _first_crossing(dist, limit: int | None = None, tol: float = BORDER_TOL) -> float:
    """Fractional pixel where a colour profile leaves the border colour."""
    n = len(dist) if limit is None else min(len(dist), int(limit))
    i = 0
    while i < n and i < EDGE_BLEND and dist[i] > tol:
        i += 1
    last = -1
    while i < n and dist[i] <= tol:
        last = i
        i += 1
    if last < 0 or i >= n:
        return 0.0
    before, after = float(dist[i - 1]), float(dist[i])
    if after <= before:
        return float(last + 1)
    return float(last + 1) + (tol - before) / (after - before)


def one_width(pair) -> bool:
    """True when two sides of one axis read as the same printed border width."""
    a, b = float(pair[0]), float(pair[1])
    if a < MIN_BORDER_PX or b < MIN_BORDER_PX:
        return False
    return abs(a - b) <= PAIR_DISAGREE_SHARE * ((a + b) / 2.0)


def _line_widths(a: np.ndarray, name: str) -> list[float]:
    """Border width of each scanned line of one side, in pixels."""
    h, w = a.shape[:2]
    if name in ("left", "right"):
        arr = a if name == "left" else a[:, ::-1]
        refs = np.median(arr[:, 1:5], axis=1)
        dist = np.linalg.norm(arr - refs[:, None, :], axis=2)
        step = max(1, h // MIN_LINE_STEP)
        limit = max(6, int(MAX_BORDER_PCT * w))
        return [_first_crossing(dist[row], limit) for row in range(0, h, step)]
    arr = a if name == "top" else a[::-1, :]
    refs = np.median(arr[1:5, :], axis=0)
    dist = np.linalg.norm(arr - refs[None, :, :], axis=2)
    step = max(1, w // MIN_LINE_STEP)
    limit = max(6, int(MAX_BORDER_PCT * h))
    return [_first_crossing(dist[:, col], limit) for col in range(0, w, step)]


def _edge_reading(a: np.ndarray, name: str) -> float:
    """Median cut-edge border width of one side, or 0 when unreadable."""
    widths = _line_widths(a, name)
    good = [value for value in widths if value >= MIN_BORDER_PX]
    needed = max(MIN_EDGE_SAMPLES, len(widths) // 4)
    return float(np.median(good)) if len(good) >= needed else 0.0


def _side_reference(a: np.ndarray, name: str, h: int, w: int) -> np.ndarray:
    """Border colour of a side, read at mid height/width away from the edge."""
    if name in ("left", "right"):
        rows = a[int(0.35 * h):int(0.65 * h), 2:10]
    else:
        rows = a[2:10, int(0.35 * w):int(0.65 * w)]
    return np.median(rows.reshape(-1, rows.shape[-1]), axis=0)


def _walk_reading(a: np.ndarray, name: str, line_at, start, h: int, w: int, border_rgb) -> int:
    """Border width counted out from the detector's inner line, or 0."""
    if start is None:
        return 0
    ref = _side_reference(a, name, h, w)
    found = walk_out(line_at, start, ref)
    if found < MIN_BORDER_PX and border_rgb is not None:
        colour = np.asarray(border_rgb, dtype=np.float32).reshape(-1)[:3]
        if colour.shape[0] == 3:
            found = walk_out(line_at, start, colour)
    return found


def _axis_reading(pair_walk: tuple, pair_edge: tuple, inner_pair: tuple) -> tuple[tuple, bool]:
    """Pick one axis reading from the walk and edge pairs; report if walk won."""
    gap = abs((pair_edge[0] + pair_edge[1]) - (pair_walk[0] + pair_walk[1]))
    if min(pair_edge) >= MIN_BORDER_PX and min(pair_walk) >= MIN_BORDER_PX and gap <= 2 * EDGE_BLEND:
        return pair_edge, False
    if one_width(pair_walk):
        return pair_walk, True
    if one_width(pair_edge):
        return pair_edge, False
    candidates = [pair_walk, pair_edge]
    chosen = min((p for p in candidates if max(p) >= MIN_BORDER_PX), key=sum,
                 default=(0, 0))
    if max(chosen) >= MIN_BORDER_PX:
        a_val, b_val = chosen
        if a_val >= MIN_BORDER_PX and b_val >= MIN_BORDER_PX and not one_width(chosen):
            if inner_pair[0] and inner_pair[1]:
                chosen = inner_pair
            else:
                chosen = (min(a_val, b_val), min(a_val, b_val))
    return chosen, True


def _blend_walk_starts(widths_pair: dict, from_walk: dict, lines: dict) -> None:
    """Average a walk reading with its detector inner line when they agree."""
    for name in BORDER_FIELDS:
        axis = "left" if name in ("left", "right") else "top"
        inner = lines.get(name)
        if (from_walk.get(axis) and widths_pair[name] >= MIN_BORDER_PX and inner
                and abs(widths_pair[name] - inner) <= 2 * EDGE_BLEND):
            widths_pair[name] = 0.5 * (widths_pair[name] + inner)


def _fill_missing_sides(widths_pair: dict) -> None:
    """A side with no readable border takes its opposite's width."""
    for a_side, b_side in (("left", "right"), ("top", "bottom")):
        for side, other in ((a_side, b_side), (b_side, a_side)):
            if widths_pair[side] < MIN_BORDER_PX and widths_pair[other] >= MIN_BORDER_PX:
                widths_pair[side] = widths_pair[other]


def printed_border_pcts(rgb, inner: dict | None = None, border_rgb=None) -> dict | None:
    """Measure the printed border of a rectified card, in percent of each side.

    Two readings are taken per side: the cut-edge median (follows a border whose
    colour changes along a side) and a walk from the detector's inner line (steps
    over a keyline). The cut-edge reading decides when the two agree; the walk
    wins when a worn strip or keyline cut the edge run short. Returns None when
    no side shows a border.
    """
    a = np.asarray(rgb, dtype=np.float32)
    if a.ndim == 3 and a.shape[2] > 3:
        a = a[:, :, :3]
    h, w = a.shape[:2]
    if h < 20 or w < 20:
        return None

    lines = side_lines(inner, w, h)
    edge = {name: _edge_reading(a, name) for name in BORDER_FIELDS}
    side_defs = {
        "left": lambda i: a[:, i],
        "right": lambda i: a[:, w - 1 - i],
        "top": lambda i: a[i, :],
        "bottom": lambda i: a[h - 1 - i, :],
    }
    walk = {
        name: _walk_reading(a, name, side_defs[name], lines.get(name), h, w, border_rgb)
        for name in BORDER_FIELDS
    }
    if os.environ.get("CARDER_BORDER_DEBUG"):
        print("  edge %s walk %s lines %s" % (
            {k: int(v) for k, v in edge.items()},
            {k: int(v) for k, v in walk.items()},
            lines,
        ))

    widths_pair: dict = {}
    from_walk: dict = {}
    for a_side, b_side in (("left", "right"), ("top", "bottom")):
        chosen, walked = _axis_reading(
            (walk[a_side], walk[b_side]),
            (edge[a_side], edge[b_side]),
            (lines.get(a_side), lines.get(b_side)),
        )
        widths_pair[a_side], widths_pair[b_side] = chosen
        from_walk[a_side] = walked

    _blend_walk_starts(widths_pair, from_walk, lines)
    _fill_missing_sides(widths_pair)
    if min(widths_pair.values()) < MIN_BORDER_PX:
        return None
    return {
        "left": 100.0 * widths_pair["left"] / max(w - 1, 1),
        "right": 100.0 * widths_pair["right"] / max(w - 1, 1),
        "top": 100.0 * widths_pair["top"] / max(h - 1, 1),
        "bottom": 100.0 * widths_pair["bottom"] / max(h - 1, 1),
    }


def _tilt_fit(widths) -> dict | None:
    """Straight line through the border widths along one side, or None.

    The ends of the side are skipped because the corner border joins there.
    A tilted line is a straight slope, so the widths must sit close to the
    fitted line; a step or a patch fails the residual check.
    """
    w = np.asarray(widths, dtype=float)
    n = int(w.size)
    if n < TILT_MIN_SAMPLES:
        return None
    t = np.arange(n, dtype=float) / max(n - 1, 1)
    keep = (w >= MIN_BORDER_PX) & (t >= TILT_EDGE_TRIM) & (t <= 1.0 - TILT_EDGE_TRIM)
    if int(keep.sum()) < TILT_MIN_SAMPLES:
        return None
    tt, ww = t[keep], w[keep]
    coef = np.polyfit(tt, ww, 1)
    for _ in range(3):
        resid = ww - np.polyval(coef, tt)
        med = float(np.median(resid))
        mad = float(np.median(np.abs(resid - med)) * 1.4826)
        nk = np.abs(resid - med) <= max(1.5, 3.0 * mad)
        if nk.all() or int(nk.sum()) < TILT_MIN_SAMPLES:
            break
        tt, ww = tt[nk], ww[nk]
        coef = np.polyfit(tt, ww, 1)
    resid = ww - np.polyval(coef, tt)
    return {
        "slope_px": float(np.polyval(coef, 1.0) - np.polyval(coef, 0.0)),
        "rms_px": float(np.sqrt(np.mean(resid ** 2))),
        "median_px": float(np.median(ww)),
        "width_start": float(np.polyval(coef, 0.0)),
        "width_end": float(np.polyval(coef, 1.0)),
    }


def border_tilt(rgb) -> dict:
    """Find an askew printed border: one side wider at one end than the other.

    Each side is read line by line from the cut edge. A tilted inner border
    gives a straight slope in the border width along the side. The result
    holds every tilted side and the worst one, with which end is wider.
    """
    a = np.asarray(rgb, dtype=np.float32)
    if a.ndim == 3 and a.shape[2] > 3:
        a = a[:, :, :3]
    h, w = a.shape[:2]
    empty = {"found": False, "sides": {}, "worst": None}
    if h < 40 or w < 40:
        return empty
    sides = {}
    for name in BORDER_FIELDS:
        fit = _tilt_fit(_line_widths(a, name))
        if fit is None or fit["median_px"] < TILT_MIN_WIDTH_PX:
            continue
        px = abs(fit["slope_px"])
        pct = 100.0 * px / max(w, 1)
        if px < TILT_WARN_PX or pct < TILT_WARN_PCT or fit["rms_px"] > TILT_MAX_RMS:
            continue
        end0, end1 = TILT_ENDS[name]
        wide_end, narrow_end = (end1, end0) if fit["width_end"] > fit["width_start"] else (end0, end1)
        sides[name] = {
            "side": name,
            "px": round(px, 1),
            "pct": round(pct, 2),
            "wide_end": wide_end,
            "narrow_end": narrow_end,
            "rms_px": round(fit["rms_px"], 2),
        }
    if not sides:
        return empty
    worst = max(sides.values(), key=lambda row: row["px"])
    return {"found": True, "sides": sides, "worst": worst}


def _side_width(a: np.ndarray, name: str) -> float:
    """Most common width of a plain border along one side, in pixels."""
    if name in ("left", "right"):
        lines = a if name == "left" else a[:, ::-1, :]
    else:
        lines = np.transpose(a if name == "top" else a[::-1, :, :], (1, 0, 2))
    n_lines, n_len = lines.shape[0], lines.shape[1]
    if n_lines < PLAIN_MIN_LINES or n_len < PLAIN_START_PX + PLAIN_RUN + 2:
        return 0.0
    refs = np.median(lines[:, 4:12, :], axis=1)
    # A plain border is one colour along most of the side. Art that runs to
    # the cut edge changes colour line by line and is not a border.
    side_colour = np.median(refs, axis=0)
    valid = np.linalg.norm(refs - side_colour, axis=1) <= PLAIN_REF_TOL
    if int(valid.sum()) < max(PLAIN_MIN_LINES, n_lines // 4):
        return 0.0
    limit = min(n_len, max(PLAIN_START_PX + PLAIN_RUN + 1, int(round(MAX_BORDER_PCT * n_len))))
    segs = lines[valid, PLAIN_START_PX:limit, :]
    refs_v = refs[valid]
    if segs.shape[1] <= PLAIN_RUN:
        return 0.0
    away = np.linalg.norm(segs - refs_v[:, None, :], axis=2) > PLAIN_TOL
    run = away[:, :-2] & away[:, 1:-1] & away[:, 2:]
    has = run.any(axis=1)
    if int(has.sum()) < PLAIN_MIN_LINES:
        return 0.0
    widths = PLAIN_START_PX + np.argmax(run[has], axis=1).astype(np.float32)
    if widths.size == 0:
        return 0.0
    # The border's true width is a cluster of crossings where print starts;
    # crossings deeper in the card (same-colour inner area) are not the border.
    bins = np.floor(widths / PLAIN_BIN_PX).astype(int)
    counts = np.bincount(bins)
    centre = (int(counts.argmax()) + 0.5) * PLAIN_BIN_PX
    close = widths[np.abs(widths - centre) <= PLAIN_CLUSTER_PX]
    if close.size < PLAIN_MIN_LINES:
        close = widths
    width = float(np.median(close))
    # A crossing at the first scanned pixel means there is no solid border
    # between the cut edge and the print (noise or art at the edge).
    return width if width >= PLAIN_START_PX + PLAIN_RUN else 0.0


def card_border_pcts(rgb) -> dict | None:
    """Measure a plain outer border of any colour, in percent of each side.

    Returns None when a side has no readable plain border, so the caller can
    keep the existing reading. The widths are validated with ``plausible``
    before they become the centering frame.
    """
    a = np.asarray(rgb, dtype=np.float32)
    if a.ndim == 3 and a.shape[2] > 3:
        a = a[:, :, :3]
    h, w = a.shape[:2]
    if h < 20 or w < 20:
        return None
    widths = {name: _side_width(a, name) for name in BORDER_FIELDS}
    if min(widths.values()) < MIN_BORDER_PX:
        return None
    return {
        "left": 100.0 * widths["left"] / max(w - 1, 1),
        "right": 100.0 * widths["right"] / max(w - 1, 1),
        "top": 100.0 * widths["top"] / max(h - 1, 1),
        "bottom": 100.0 * widths["bottom"] / max(h - 1, 1),
    }


def _mm_problem(pcts: dict) -> str | None:
    """Return a message when a border width is outside printable millimetres."""
    for i, (a, b) in enumerate((("left", "right"), ("top", "bottom"))):
        for side in (a, b):
            mm = float(pcts[side]) / 100.0 * CARD_MM[i]
            if mm > WIDEST_MM:
                return "the %s border reads %.1f mm, wider than any card prints" % (side, mm)
            if mm < NARROWEST_MM:
                return "the %s border reads %.2f mm, too thin to be a border" % (side, mm)
    return None


def plausible(pcts: dict, catalog_pcts: dict | None = None) -> tuple:
    """Check that a border reading is a real card border, not a bad walk."""
    problem = _mm_problem(pcts)
    if problem:
        return False, problem
    for a, b in (("left", "right"), ("top", "bottom")):
        width = ((float(catalog_pcts[a]) + float(catalog_pcts[b])) / 2.0 if catalog_pcts
                 else (float(pcts[a]) + float(pcts[b])) / 2.0)
        if width <= 0.3:
            return False, "the %s/%s border is too small to read" % (a, b)
        limit = max(TOTAL_LIMIT, SPLIT_LIMIT * width)
        for side in (a, b):
            off = abs(float(pcts[side]) - width)
            if off > limit:
                return False, "the %s side reads %.2f%% where the border is %.2f%%" % (
                    side, float(pcts[side]), width)
    return True, "ok"


def listed(card: dict | None, game, side: str = "front"):
    """The catalog row for a card, or None."""
    if not isinstance(card, dict):
        return None
    return lookup(load(), card.get("game") or game, card.get("set"), card.get("number"),
                  card.get("side") or side)


def frame_from_pcts(pcts: dict, rect_w: float, rect_h: float) -> dict:
    """Four inner-frame line positions from four border widths in percent."""
    w, h = float(rect_w), float(rect_h)
    return {
        "left": float(pcts["left"]) / 100.0 * w,
        "right": w - float(pcts["right"]) / 100.0 * w,
        "top": float(pcts["top"]) / 100.0 * h,
        "bottom": h - float(pcts["bottom"]) / 100.0 * h,
    }


def fit_frame(catalog_pcts: dict, measured_pcts: dict, rect_w: float, rect_h: float) -> dict:
    """Fit frame lines from the photo's split and the catalog's printed width."""
    w, h = float(rect_w), float(rect_h)
    fitted: dict = {}
    scale: dict = {}
    for a, b in (("left", "right"), ("top", "bottom")):
        seen = float(measured_pcts[a]) + float(measured_pcts[b])
        listed_total = float(catalog_pcts[a]) + float(catalog_pcts[b])
        k = listed_total / seen if seen > 0.5 else 1.0
        fitted[a] = float(measured_pcts[a]) * k
        fitted[b] = float(measured_pcts[b]) * k
        scale[a + "_" + b] = round(k, 3)
    return {
        "frame": {
            "left": fitted["left"] / 100.0 * w,
            "right": w - fitted["right"] / 100.0 * w,
            "top": fitted["top"] / 100.0 * h,
            "bottom": h - fitted["bottom"] / 100.0 * h,
        },
        "fitted_pct": {name: round(value, 2) for name, value in fitted.items()},
        "scale": scale,
    }


def measured_pcts(frame: dict, rect_w: float, rect_h: float) -> dict:
    """The four border widths a frame implies, as percentages of the card."""
    w, h = float(rect_w), float(rect_h)
    return {
        "left": 100.0 * float(frame["left"]) / w,
        "right": 100.0 * (w - float(frame["right"])) / w,
        "top": 100.0 * float(frame["top"]) / h,
        "bottom": 100.0 * (h - float(frame["bottom"])) / h,
    }


def describe(card: dict) -> str:
    parts = [str(card.get(name) or "").strip() for name in ("game", "set", "number")]
    text = " ".join(part for part in parts if part)
    return text or "this card"


def reference(card: dict, game, side, frame, rect_w, rect_h, tolerance_pct=TOLERANCE_PCT):
    """Look up a card in the catalog and fit its centering frame.

    Returns None when the catalog has no row. Otherwise reports the listed
    border, the measured border, their difference per side, and the fitted
    frame.
    """
    if not isinstance(card, dict):
        return None
    row = lookup(
        load(),
        card.get("game") or game,
        card.get("set"),
        card.get("number"),
        card.get("side") or side,
    )
    if row is None:
        return None
    try:
        measured = measured_pcts(frame, rect_w, rect_h)
    except (KeyError, TypeError, ValueError, ZeroDivisionError):
        return None
    expected = {name: float(row["pcts"][name]) for name in BORDER_FIELDS}
    delta = {name: round(measured[name] - expected[name], 2) for name in BORDER_FIELDS}
    max_delta = max(abs(value) for value in delta.values())
    fitted = fit_frame(expected, measured, rect_w, rect_h)
    return {
        "matched": True,
        "card": describe(card),
        "game": row["game"],
        "set": row["set"],
        "number": row["number"],
        "side": row["side"],
        "expected_pct": expected,
        "measured_pct": {name: round(value, 2) for name, value in measured.items()},
        "delta_pct": delta,
        "max_delta_pct": round(max_delta, 2),
        "tolerance_pct": float(tolerance_pct),
        "flush": max_delta <= float(tolerance_pct),
        "source": row["source"],
        "note": row["note"],
        "fitted_pct": fitted["fitted_pct"],
        "scale": fitted["scale"],
        "frame": fitted["frame"],
    }
