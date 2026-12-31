"""Wear and defect measurements on a rectified card image.

All distances are in rectified card pixels (1080 px wide by default). Inner
frame lines define border zones; surface defects are measured inside them.
"""

from __future__ import annotations

import os

import numpy as np

from . import corners as corner_inspect
from .geometry import CARD_WIDTH_MM, RECTIFIED_WIDTH
from .imaging import box_blur, dilate, erode, label_mask, luminance, png_data_url, robust_sigma, saturation

# --- border band geometry -------------------------------------------------
FRINGE = 3                    # px ignored at the card edge (warp blend, ringing, placement)
MODEL_EDGE_MARGIN = 10        # px from the edge where the border model is fitted
EDGE_WEAR_BAND = 14           # minimum px depth of the edge-wear band
BG_EDGE_GUARD = FRINGE + 6    # px strip where background-like means blend, not a chip
CUT_EDGE_GUARD = FRINGE + 1   # px strip where the cut line itself never counts
DARK_EDGE_GUARD = FRINGE + 6  # px strip where a dark line is the edge shadow, not a stain
BG_TRIANGLE_FILL_MAX = 0.70   # box fill at or below which a mat patch is a triangle
BG_TRIANGLE_MIN_HEIGHT = 16.0 # px height of a mat triangle that counts as missing card
BG_TRIANGLE_FRINGE = FRINGE + 3  # px of soft blend beside a shallow mat patch
DARK_MIN_RESIDUAL = 55.0      # RGB distance darker than the border for a stain
DARK_SIGMA_K = 2.0            # times the border threshold for a dark stain
CROSSBAR_PAD_FRAC = 0.012     # corner stops this share of card width past the crossbar
CORNER_COST_FRAC = 0.190      # corner wear is priced against this share of card width
EDGE_BAND_FRAC = 0.072        # maximum edge band depth as a share of card width
CORNER_AREA_FULL = 0.22       # damaged corner patch share scoring 100
EDGE_AREA_FULL = 0.25         # damaged edge zone share scoring 100
FRAME_EXCLUDE = 5             # px inside the frame line reserved for surface, not border
SURFACE_COVER_GAP = 60        # px frame-depth gap above which surface covers the blind strip
EDGE_WEAR_BAND_MIN_FRAC = 0.5  # wear depth is half the narrowest printed border
WEAR_DEPTH_MIN_PX = 6.0       # lower clamp on computed wear depth
WEAR_DEPTH_MAX_FRAC = 0.25    # upper clamp as a share of the short card side
ZONE_MID_RANGE = (0.2, 0.8)   # middle share of an edge used for border colour
CORNER_COST_MIN_PX = 60       # px floor of the corner pricing area

# --- surface scratches and specks ----------------------------------------
SCRATCH_MIN_LENGTH = 45.0     # px; shorter relief marks are print or grain
SCRATCH_MAX_THICKNESS = 14.0  # px band-pass footprint (~5 px wide mark)
SCRATCH_ASPECT = 3.0          # length / thickness below this is a dent
SCRATCH_MAX_FILL = 0.45       # printed ink fills its box; a scuff is two thin lines
SCRATCH_PAIR_MIN = 0.25       # weaker highlight/shadow lobe relative to the stronger
SCRATCH_GROUND = 12.0         # allowed ground std 20 px around a scratch
SCRATCH_AREA_FULL = 0.05      # scratch footprint share of the face scoring 100
SURFACE_PAIR_MIN_AREA = 24    # px, smallest relief pair component kept
SCRATCH_GROUND_RING_PX = 20   # px ring read around a candidate scratch
SNOW_MAX_PX = 9               # px, largest speck area
SNOW_STEP = 18.0              # levels a speck stands above its print ground
SNOW_PER_10K = 12.0           # specks per 10,000 printed px scoring 100
SNOW_DEAD = 1.0               # density below this is print grain
SNOW_WEIGHT = 45.0            # severity share of a full snow dusting
SMOOTH_STD = 6.0              # allowed local std of a flat print field
SNOW_RING = 8                 # px ring around a speck read for ground texture
SNOW_TEXTURE = 3.0            # allowed high-pass std on that ground
SNOW_MAX_EXTENT = 4           # px, largest speck bounding extent

# Surface is judged at 10x, the magnification card graders use. One rectified
# pixel is 63.5 mm / 1080 = 0.059 mm, coarser than a 10x loupe resolves.
SURFACE_GRADE_MAG = 10.0
SURFACE_RELIEF_R = 4          # px blur removed to get surface relief
SURFACE_RELIEF_MIN = 8.0      # relief step that always counts
SURFACE_RELIEF_K = 3.5        # ... or this many robust sigmas
SCRATCH_MAX_PIECE_FRAC = 0.01  # px, largest scratch area counted per mark (share of face)
SCRATCH_DEPTH_CAP = 3.0       # px, thickness counted in scratch area
SPECK_FLAT_MIN_SHARE = 0.8    # share of flat ground around a speck
SNOW_SIGMA_K = 6.0            # speck threshold in robust fine-noise sigmas
RECTIFIED_WIDTH_PX = RECTIFIED_WIDTH
GRADE_MM_PER_PX = CARD_WIDTH_MM / RECTIFIED_WIDTH_PX

# --- wear findings for the stage -----------------------------------------
FINDING_LIMIT = 5
FINDING_MODERATE = 10.0       # grade-severity units below which marks may group
FINDING_MERGE_GAP = 30.0      # px gap that joins two findings
FINDING_GROUP_SPAN = 220.0    # px maximum span of one group
FINDING_PAD = 4               # px padding around a finding box
FINDING_DMG_SCALE = 4.0       # damage percent to severity fallback for findings
FINDING_BEND_MIN_SEV = 0.5    # corner severity that can show a bend finding
NOTE_FOIL_PCT = 1.0           # foil share that adds a report note
NOTE_GLARE_PCT = 2.0          # glare share that adds a report note
SPOT_GROUP_GAP = 18.0
SPOT_GROUP_SPAN = 140.0
SPOT_GROUP_LIMIT = 20
SPOT_GROUP_MIN_COUNT = 2
FINDING_MIN_COMPONENT = 4     # px area of a border damage component in findings

# --- damage detection -----------------------------------------------------
DAMAGE_FLOOR = 24.0           # smallest RGB distance that counts as damage
BORDER_GLARE_TOL = 18.0       # glare this close to the border colour is the border
DAMAGE_SIGMA_K = 4.2          # damage threshold in robust noise sigmas
HUE_BREAK_FLOOR = 16.0        # smallest chroma shift that counts as colour breakup
CHROMA_SIGMA_K = 8.0          # chroma threshold in robust chroma sigmas
COLOUR_SMOOTH_R = 2           # px blur before reading hue
EXPECTED_RADIUS = 30          # px scale of the local illumination model
MIN_DAMAGE_PIXELS = 14        # px, smaller connected specks are print grain
DARK_DAMAGE_PIXELS = 260      # px, dark marks must be stain-sized
EDGE_RUN_MIN = 10             # px along an edge for a run to count as wear
EDGE_STRONG_K = 2.5           # strong deviation in multiples of the damage threshold

# --- bright white tips at the inner frame line -----------------------------
TIP_ANCHOR_PX = 2             # px from the frame line where a white tip starts
TIP_REACH_PX = 24             # px from the frame line over which a tip is read
TIP_MIN_AREA = 24             # px, smallest bright white tip
TIP_MAX_AREA = 600            # px, larger white regions are print or decals
TIP_MIN_DEPTH = 8             # px a tip reaches away from the frame line
TIP_MAX_FILL = 0.55           # bbox fill above which the mark is a patch, not a tip
TIP_MIN_COUNT = 3             # tips on one side needed before they count
TIP_LUM_MIN = 235.0           # bright white luminance
TIP_SAT_MAX = 0.12            # near-grey white
TIP_GRADE_GROUP = 3           # tips per group that costs TIP_GRADE_STEP
TIP_GRADE_STEP = 0.5          # edge grade points off per group
TIP_GRADE_FULL = 1.0          # edge grade points off with 4 or more tips
TIP_MIN_MAG = 16.0            # effective magnification needed to see white tips

# --- edge pitting ---------------------------------------------------------
# Small, sharp pits on the border edge are shorter than a wear run and often
# smaller than the print-grain floor, so the run and patch filters drop them.
# A compact, clearly off-colour spot in an edge zone counts as one pit.
PIT_MIN_AREA = 4              # px, smallest compact spot kept as a pit
PIT_MAX_AREA = 320            # px, largest spot read as a pit (bigger is wear)
PIT_MAX_SIDE = 32             # px, largest box side of a pit
PIT_MIN_FILL = 0.30           # share of its box a pit fills
PIT_MAX_ASPECT = 3.2          # longest / shortest box side of a pit
PIT_CONTRAST_MIN = 35.0       # RGB distance from the border that counts as a pit
PIT_CONTRAST_K = 1.45         # ... or this many damage thresholds
PIT_SEVERITY = 1.15           # edge severity cost added by one pit
EDGE_UNIFORM_WEAK_SHARE = 0.9  # weak share of a side that can be a measure offset
LIGHT_BAND_RUN = 10           # px unbroken weak run along an edge read as lighting
PRINT_THICKNESS = 10          # px depth that marks a region as printed design
TINT_TILE_CAP_FRAC = 0.04     # share of card area too big for a tint patch
PRINT_CAP_FRAC = 0.02         # share of card area too big for print fringe handling
STRONG_DESIGN_CONTRAST = 60.0
STRONG_DESIGN_K = 3.0
DESIGN_MARGIN_PX = 4
PRINT_FRINGE_RADIUS = 5        # px soft fringe around print excluded from wear
LARGE_REGION_MARGIN_PX = 6
WHITE_LUM_OFFSET = 26.0       # levels above expected for whitening
WHITE_SAT_MAX = 0.18
WHITE_LUM_MIN = 150.0
BORDER_WHITE_LUM = 208.0      # reference luminance above which whitening is unmeasurable
ZONE_MIN_VALID_PX = 120       # px visible area needed to score a corner or edge
NOTE_WHITE_BORDER = "border reads as white or silver, so new whitening cannot be separated from the border itself - corner and edge wear here is scored from chips, scuffs and colour changes only"

# --- surface wear inside guide lines -------------------------------------
SCUFF_MIN_AREA = SURFACE_PAIR_MIN_AREA  # px, smallest surface wear patch kept
SCUFF_MIN_SIDE = 3            # px, smallest bbox side of a wear patch
SCUFF_MIN_FILL = 0.35         # px share of bbox filled by a wear patch
SCUFF_RING = 14               # px ring read around a surface wear patch
SCUFF_RING_STD = 8.0          # allowed luminance std around a wear patch
SCUFF_WIDE_RING = 32          # px wider ring read around a wear patch
SCUFF_WIDE_STD = 6.0          # allowed luminance std in the wider ring
SCUFF_FOIL_MAX = 0.85         # foil share above which a patch is print sheen
SCUFF_CHUNK = 160             # px along a side read for the ground colour
SCUFF_STEP = 80               # px step along a side
SCUFF_MIN_SPAN = 24           # px shortest band chunk read for a ground colour
SCUFF_WINDOW_MIN = 120        # px inward depth read for the ground colour
SCUFF_WINDOW_PAD = 60         # px extra depth beyond the guide band
SCUFF_MIN_GROUND = 80         # px visible ground pixels needed for a chunk median
SCUFF_AREA_FULL = SCRATCH_AREA_FULL  # scuff area share of the face scoring 100
SCUFF_BOUNDARY_STRIP = 300    # px, longest wear patch allowed to touch the line
SCUFF_BORDER_DEPTH = 15.0     # px wear depth above which the line has a printed border
SCUFF_FOIL_SIDE = 6           # px, smallest patch side that can be print sheen
SCUFF_GROUND_DIST = DAMAGE_FLOOR  # RGB distance from the local ground that counts as wear
SCUFF_GROUND_K = 2.5          # ring colour spread multiple a wear patch must beat

# --- rubbed or faded print (lost ink density) -----------------------------
FADE_INK_MIN_SAT = 0.45       # flat saturation a printed ink needs to be a reference
FADE_INK_MIN_AREA = 1500      # px of flat ink needed for one ink colour
FADE_INKS_MAX = 4             # ink colours tested on one side
FADE_INK_GAP = 60.0           # RGB distance between two ink colours
FADE_HUE_TOL = 22.0           # deg hue a washed pixel keeps from its ink
FADE_SAT_LOW = 0.14           # lowest saturation that is still ink, not paper
FADE_SAT_RATIO = 0.50         # washed ink keeps at most this share of ink saturation
FADE_LUM_STEP = 45.0          # levels a washed patch sits above the full ink
FADE_WASHED_HUE_TOL = 12.0    # deg hue for a wash read against recovered full ink
FADE_WASHED_SAT_RATIO = 0.75  # saturation share for a wash against recovered full ink
FADE_WASHED_LUM_STEP = 30.0   # levels above recovered full ink for a washed patch
FADE_FULL_SAT = 0.90          # share of ink saturation that is still full ink
FADE_FULL_HUE = 8.0           # deg hue a still-full ink pixel may drift
FADE_TOUCH_PX = 25            # px reach from full ink for a washed patch to count
FADE_MIN_AREA = 20000         # px; a faded patch must be this big to count
FADE_MIN_SIDE = 120           # px shortest box side of a faded patch
FADE_MIN_FILL = 0.25          # share of its box a faded patch fills
FADE_AREA_FULL = 0.40         # faded share of the printed area scoring 100
FADE_PRINT_EDGE_PX = 8        # px reach from full ink for a printed edge contact
FADE_PRINT_EDGE_GRAD = 4.0    # levels per px colour step that a printed edge makes
FADE_PRINT_EDGE_MIN = 80      # px of contact band needed to call a printed edge

# --- fish eye print defects -----------------------------------------------
FISH_EYE_CORE_MIN = 6          # px area, smallest dark core kept
FISH_EYE_CORE_MAX = 500        # px area, largest dark core kept
FISH_EYE_CORE_ASPECT = 1.8     # largest core box width or height ratio
FISH_EYE_CORE_FILL = 0.5       # core area share of its box
FISH_EYE_BG_R = 20             # px blur radius of the local background
FISH_EYE_DROP = 30.0           # levels the core sits below the local background
FISH_EYE_HALO_NEAR = 3.0       # px inner halo band read around the core
FISH_EYE_HALO_R = 6            # px outer halo reach for the mark box
FISH_EYE_GROUND_W = 12         # px outer ground ring width past the halo
FISH_EYE_CORE_GAP = 45.0       # core-to-halo luminance step
FISH_EYE_HALO_RISE = 35.0      # halo-to-ground luminance step
FISH_EYE_HALO_SHARE = 0.2      # share of inner halo pixels that must be light
FISH_EYE_GROUND_STD = 14.0     # allowed luminance spread of the outer ground
FISH_EYE_SEVERITY = 2.5        # surface severity of one fish eye mark

# --- printed border patterns ---------------------------------------------
PATTERN_MIN_AREA = 24         # px; smaller stray specks are not pattern pieces
PATTERN_MIN_SIDE = 2          # px; a 1 px sliver is blend or JPEG ringing
PATTERN_MIN_CONTRAST = 60.0   # RGB distance from the border colour that starts a piece
PATTERN_FLAT_RMS = 45.0       # RGB rms allowed for flat ink
PATTERN_COLOUR_TOL = 55.0     # RGB distance between pieces of one pattern colour
PATTERN_SIZE_RATIO = 2.5      # largest width or height ratio inside one pattern
PATTERN_AREA_RATIO = 4.0      # largest area ratio inside one pattern
PATTERN_MIN_REPEATS = 3       # pieces in a regular row before it is a pattern
PATTERN_GAP_RATIO = 2.5       # largest gap ratio in a regular row
PATTERN_GAP_FACTOR = 3.0      # gap multiple that starts a new row
PATTERN_MIN_GAP_PX = 2.0      # px, smallest gap between pattern pieces
PATTERN_GAP_STD_MAX = 0.5     # gap std fraction of mean (+1 px) in a regular row
PATTERN_HALO = 6              # px around a pattern piece that are also print
PATTERN_FRINGE = 1            # px soft edge around pattern ink that is also print
PATTERN_KEYLINE_CONTRAST = 120.0  # RGB distance a printed keyline must reach
PATTERN_KEYLINE_LEN_FRAC = 0.85   # share of a side a keyline must run
PATTERN_KEYLINE_MAX_W = 24.0      # px; a keyline is a thin rule, not a band
PATTERN_KEYLINE_MIN_RATIO = 12.0  # length / thickness for a keyline
PATTERN_KEYLINE_MIN_FILL = 0.85   # share of its box a keyline fills
PATTERN_KEYLINE_EDGE_PX = 5       # px from the card edge where a keyline is not read
PATTERN_EVEN_DEPTH = 12.0         # px mean depth: thinner marks are scuffs
PATTERN_EVEN_LEN_FRAC = 0.25      # share of a side a side band must run
PATTERN_EVEN_MIN_AREA = 2500      # px; flat colour block threshold
PATTERN_EVEN_MIN_SIDE = 25.0      # px; minimum block width and length
PATTERN_EVEN_FILL = 0.5           # share of its box a colour block must fill
PATTERN_FLAT_CORE_MIN = 12        # px core area required for a flat ink mean
PATTERN_COLOUR_QUANT = 24         # levels per colour bin for border histogram
PATTERN_COLOUR_BINS = 11          # 0..10 per channel (24-level bins)
PATTERN_MAX_CLUSTERS = 4          # ink colours split out of one piece
PATTERN_BASE_BAND_RATIO = 3.0    # length / depth: a base colour must form a band
PATTERN_EVEN_CONTRAST = 90.0     # RGB distance a flat printed band needs from the border

# --- bent corners ---------------------------------------------------------
BEND_REACH_FRAC = 0.14        # corner patch reach as a share of card width
BEND_MIN_LINE_FRAC = 0.07     # shortest fold line as a share of card width
BEND_FULL_LINE_FRAC = 0.12    # line length that scores full bend strength
BEND_MIN_SCORE = 8.0          # line response below this is grain or lighting
BEND_FULL_SCORE = 90.0        # line response scoring full corner-bend severity
BEND_STEP_PX = 4.0            # half-width of the line step measurement
BEND_BROAD_PX = 16.0          # half-width of the lighting gradient subtracted
BEND_REACH_MIN_PX = 60        # px floor for corner patch reach
BEND_MIN_LINE_PX = 28.0       # px floor for the shortest fold line
BEND_SAMPLES = 48             # samples along a candidate fold line
BEND_SAMPLE_RANGE = (0.08, 0.92)
BEND_ANGLE_RANGE_DEG = 22.0
BEND_ANGLE_STEP_DEG = 3.0
BEND_ANGLES = tuple(np.deg2rad(np.arange(BEND_ANGLE_RANGE_DEG, 69.0, BEND_ANGLE_STEP_DEG)))
BEND_ROW_PAD_STEP = 2.0
BEND_ROW_MARGIN_PX = 2.0
BEND_MIN_ROW_D = 10.0
BEND_ROW_D_FRAC = 0.10
BEND_ROW_MAX_FRAC = 0.85
BEND_MIN_CONSISTENT = 0.55
BEND_ROW_COUNT = 12
BEND_STEP_SIGN = 4.0

# --- surface colour map ---------------------------------------------------
COLOUR_LEVEL = 8.0            # levels: first contour and step between bands
COLOUR_GROUND_R = 36          # px radius of the flat-ink ground colour
COLOUR_SOFT_R = 10            # px blur that removes print grain from colour
COLOUR_PROBE_R = 2            # px blur of the relief probe that finds flat ink
COLOUR_FLAT_R = 3             # px radius over which that relief is read
COLOUR_FLAT_MAX = 5.0         # levels minimum mean relief of flat ink
COLOUR_FLAT_K = 3.5           # grain + this many sigmas allowance
COLOUR_GROUND_MIN = 0.35      # share of flat pixels in the window for a ground
COLOUR_GROUND_SPREAD = 10.0   # levels allowed colour spread of final ground
COLOUR_SPREAD_WIDE = 16.0     # levels allowed colour spread of first ground
COLOUR_MIN_PIXELS = 40        # px; smaller colour specks are print texture
COLOUR_BANDS = (              # band colours, lowest band first
    (56, 189, 248),           # 8-16 levels: blue
    (34, 197, 94),            # 16-24: green
    (234, 179, 8),            # 24-32: amber
    (249, 115, 22),           # 32-40: orange
    (239, 68, 68),            # 40-48: red
    (240, 171, 252),          # 48 levels and up: pink
)
COLOUR_FILL_ALPHA = 130       # contour band fill alpha, 0-255
COLOUR_LINE = (255, 255, 255, 235)  # contour line on a band edge


# ---------------------------------------------------------------------------
# masks
# ---------------------------------------------------------------------------

def colour_channels(rgb: np.ndarray):
    """Opponent colour channels: red-green and (red+green)-blue.

    A crack in the coating, ink breakup or a stress line often changes hue while
    leaving brightness almost untouched, so a luminance-only measurement cannot
    see it. These two channels make that change measurable on its own.
    """
    a = np.asarray(rgb, dtype=np.float32)
    return a[..., 0] - a[..., 1], 0.5 * (a[..., 0] + a[..., 1]) - a[..., 2]


def colour_break(actual: np.ndarray, expected: np.ndarray) -> np.ndarray:
    """Hue-and-chroma distance between a pixel and its expected colour."""
    ar, ab = colour_channels(actual)
    er, eb = colour_channels(expected)
    return np.sqrt((ar - er) ** 2 + (ab - eb) ** 2)


def foil_mask(rgb: np.ndarray, sat: np.ndarray | None = None) -> np.ndarray:
    """Detect iridescent foil/holo sheen: rapid circular hue spread + chroma."""
    a = rgb.astype(np.float32)
    if sat is None:
        sat = saturation(a)
    r, g, b = a[..., 0], a[..., 1], a[..., 2]
    ang = np.arctan2(np.sqrt(3.0) * (g - b), 2.0 * r - g - b)
    cs = box_blur(np.cos(ang), 3)
    sn = box_blur(np.sin(ang), 3)
    spread = 1.0 - np.sqrt(cs * cs + sn * sn)
    m = (spread > 0.62) & (sat > 0.25)
    return dilate(m, 2)


def glare_mask(lum: np.ndarray, sat: np.ndarray) -> np.ndarray:
    """Specular highlights only.

    A highlight is much brighter than its neighbourhood and relatively thick; a
    white hairline scratch is also very bright, but thin, so the area/length
    test keeps scratches out of this mask.
    """
    local = lum - box_blur(lum, 25)
    hot = (lum > 244.0) & (sat < 0.12) & (local > 10.0)
    if not hot.any():
        return np.zeros_like(hot)
    labels, stats = label_mask(hot)
    keep = []
    for st in stats:
        length = max(st["width"], st["height"])
        if st["area"] < 300 or st["area"] / max(length, 1) < 10.0:
            continue
        keep.append(st["label"])
    if not keep:
        return np.zeros_like(hot)
    return dilate(np.isin(labels, keep), 2)


def _corner_bg_depth(bglike: np.ndarray, x0: int, y0: int, sx: int, sy: int, w: int, h: int, cap: float) -> int:
    """How far background runs along one corner diagonal."""
    depth = 0
    for i in range(0, int(cap * 1.8) + 1):
        x = int(np.clip(x0 + sx * i, 0, w - 1))
        y = int(np.clip(y0 + sy * i, 0, h - 1))
        if bglike[y, x]:
            depth = i
        elif depth:
            break
    return depth


def corner_wedges(rgb: np.ndarray, bg_color, bg_spread: float, max_frac: float = 0.06, rounded: bool = True):
    """Masks of rounded-corner background wedges; returns (union_mask, info).

    A faint arc counts: a short background run of one pixel along the corner
    diagonal is enough when three or more corners agree, so a small corner
    radius is still read as rounded.
    """
    h, w = rgb.shape[:2]
    if not rounded:
        return np.zeros((h, w), dtype=bool), {}
    a = rgb.astype(np.float32)
    bg = np.asarray(bg_color, dtype=np.float32).reshape(3)
    thr = float(np.clip(4.0 * bg_spread, 26.0, 70.0))
    bglike = np.sqrt(np.sum((a - bg) ** 2, axis=2)) < thr

    # The probe trusts bg_color. When the card border is close to that colour,
    # the border itself reads as background, so a wedge there is not an arc.
    strips = (
        rgb[2:min(9, h), int(0.3 * w):int(0.7 * w)],
        rgb[max(0, h - 9):h - 2, int(0.3 * w):int(0.7 * w)],
        rgb[int(0.3 * h):int(0.7 * h), 2:min(9, w)],
        rgb[int(0.3 * h):int(0.7 * h), max(0, w - 9):w - 2],
    )
    flat = [s.reshape(-1, 3) for s in strips if s.size]
    if flat:
        border = np.median(np.concatenate(flat), axis=0).astype(np.float32)
        if float(np.linalg.norm(border - bg)) < thr:
            return np.zeros((h, w), dtype=bool), {}

    cap = max(6.0, min(max_frac, 0.045) * w)
    corners = {
        "tl": (0, 0, 1, 1),
        "tr": (w - 1, 0, -1, 1),
        "bl": (0, h - 1, 1, -1),
        "br": (w - 1, h - 1, -1, -1),
    }
    ys, xs = np.mgrid[0:h, 0:w].astype(np.float32)
    cand = {}
    for name, (x0, y0, sx, sy) in corners.items():
        depth = _corner_bg_depth(bglike, x0, y0, sx, sy, w, h, cap)
        # Background that runs the whole probe means the border colour matches
        # the mat, not a round corner arc: a real arc stops on the card border.
        if depth >= int(cap * 1.8):
            continue
        if depth >= 1:
            # Generous radius: cover the blurred arc edge around the wedge.
            cand[name] = float(min(cap, 3.5 * (depth + 1)))

    # a single chipped corner looks exactly like a rounded one, so only fill when
    # the card rounds its corners consistently: three or more corners that agree
    if len(cand) < 3:
        return np.zeros((h, w), dtype=bool), {}
    med = float(np.median(list(cand.values())))
    if med < 6.0:
        return np.zeros((h, w), dtype=bool), {}
    keep = {k: v for k, v in cand.items() if 0.6 * med <= v <= 1.6 * med}
    if len(keep) < 3:
        return np.zeros((h, w), dtype=bool), {}

    info = {}
    mask = np.zeros((h, w), dtype=bool)
    for name, r in keep.items():
        x0, y0, sx, sy = corners[name]
        cx = r if sx > 0 else w - 1 - r
        cy = r if sy > 0 else h - 1 - r
        quad = ((xs <= cx) if sx > 0 else (xs >= cx)) & ((ys <= cy) if sy > 0 else (ys >= cy))
        d = np.hypot(xs - cx, ys - cy)
        # reach a pixel inside the measured arc and dilate past it: the arc is a
        # blurred, JPEG-fringed step, and any sliver of it left uncovered is read
        # as a scratch drawn along the corner
        sub = quad & (d > r - 1.0)
        if not sub.any():
            continue
        info[name] = {"radius": round(r, 1), "mask": dilate(sub, 3)}
        mask |= info[name]["mask"]
    return mask, info


def build_context(rgb: np.ndarray, bg_color, bg_spread: float) -> dict:
    h, w = rgb.shape[:2]
    a = rgb.astype(np.float32)
    lum = luminance(a)
    sat = saturation(a)

    bg = np.asarray(bg_color, dtype=np.float32).reshape(3)
    bg_thr = float(np.clip(4.0 * bg_spread, 26.0, 70.0))
    bglike = np.sqrt(np.sum((a - bg) ** 2, axis=2)) < bg_thr

    foil = foil_mask(a, sat)
    glare = glare_mask(lum, sat)
    # a generous margin keeps the foil patch's own border out of the analysis
    # the margin around glare must cover its own soft edge, or the step at the
    # edge of a highlight is measured as a scratch
    protect = dilate(foil, 5) | dilate(glare, 7)

    return {
        "rgb": a,
        "lum": lum,
        "sat": sat,
        "bglike": bglike,
        "foil": foil,
        "glare": glare,
        "protect": protect,
        "width": w,
        "height": h,
        "crossbar_pad": max(4, int(round(CROSSBAR_PAD_FRAC * w))),
        "edge_band": max(24, int(round(EDGE_BAND_FRAC * w))),
        "foil_pct": round(float(foil.mean()) * 100.0, 2),
        "glare_pct": round(float(glare.mean()) * 100.0, 2),
    }


# ---------------------------------------------------------------------------
# zones derived from the inner-frame lines
# ---------------------------------------------------------------------------

def _frame_lines(ctx: dict, frame: dict) -> tuple[float, float, float, float]:
    """Inner frame lines (left, right, top, bottom) in card pixels."""
    w = ctx["width"]
    h = ctx["height"]
    left = float(np.clip(float(frame.get("left", 0.06 * w)), 0, w - 1))
    right = float(np.clip(float(frame.get("right", 0.94 * w)), 0, w - 1))
    top = float(np.clip(float(frame.get("top", 0.05 * h)), 0, h - 1))
    bottom = float(np.clip(float(frame.get("bottom", 0.95 * h)), 0, h - 1))
    return left, right, top, bottom


def frame_limits(ctx: dict, frame: dict) -> dict:
    """Inner limits of the four border zones, derived from the frame lines."""
    w = ctx["width"]
    h = ctx["height"]
    band = ctx["edge_band"]
    f = FRINGE
    # The zone stops outside the frame line (the guide line at the inner edge of
    # the printed border) on every side. A border narrower than the guard leaves
    # no border zone, so wear there is surface wear, never edge or corner wear.
    line_l, line_r, line_t, line_b = _frame_lines(ctx, frame)
    left = np.clip(line_l - 4.0, f, f + band)
    right = np.clip(line_r + 4.0, w - f - band, w - f)
    top = np.clip(line_t - 4.0, f, f + band)
    bottom = np.clip(line_b + 4.0, h - f - band, h - f)
    return {
        "left": float(left),
        "right": float(right),
        "top": float(top),
        "bottom": float(bottom),
    }


def _edge_zone_masks(x, y, inner, lim: dict, pad: int, w: int, h: int):
    """Four edge strips between the crossbar cuts, plus their middle 60%."""
    edge_zones = {
        "top": inner & (y < lim["top"]) & (x >= lim["left"] + pad) & (x < lim["right"] - pad),
        "bottom": inner & (y >= lim["bottom"]) & (x >= lim["left"] + pad) & (x < lim["right"] - pad),
        "left": inner & (x < lim["left"]) & (y >= lim["top"] + pad) & (y < lim["bottom"] - pad),
        "right": inner & (x >= lim["right"]) & (y >= lim["top"] + pad) & (y < lim["bottom"] - pad),
    }
    lo, hi = ZONE_MID_RANGE
    edge_mids = {
        "top": edge_zones["top"] & (x >= lo * w) & (x < hi * w),
        "bottom": edge_zones["bottom"] & (x >= lo * w) & (x < hi * w),
        "left": edge_zones["left"] & (y >= lo * h) & (y < hi * h),
        "right": edge_zones["right"] & (y >= lo * h) & (y < hi * h),
    }
    return edge_zones, edge_mids


def _corner_zone_masks(x, y, inner, lim: dict) -> dict:
    """Four corner patches ending at the guide lines."""
    return {
        "tl": inner & (x < lim["left"]) & (y < lim["top"]),
        "tr": inner & (x >= lim["right"]) & (y < lim["top"]),
        "bl": inner & (x < lim["left"]) & (y >= lim["bottom"]),
        "br": inner & (x >= lim["right"]) & (y >= lim["bottom"]),
    }


def _corner_cost_masks(x, y, inner, lim: dict, w: int, h: int, cost: int) -> dict:
    """Worn area a corner is priced against: the corner's own border stretch."""
    return {
        "tl": inner & (x < cost) & (y < cost) & ((x < lim["left"]) | (y < lim["top"])),
        "tr": inner & (x >= w - cost) & (y < cost) & ((x >= lim["right"]) | (y < lim["top"])),
        "bl": inner & (x < cost) & (y >= h - cost) & ((x < lim["left"]) | (y >= lim["bottom"])),
        "br": inner & (x >= w - cost) & (y >= h - cost) & ((x >= lim["right"]) | (y >= lim["bottom"])),
    }


def _zones(ctx: dict, frame: dict) -> dict:
    """Build edge and corner zone masks from the inner frame lines."""
    w = ctx["width"]
    h = ctx["height"]
    pad = ctx["crossbar_pad"]
    f = FRINGE
    lim = frame_limits(ctx, frame)
    x = np.arange(w, dtype=np.int32)[None, :]
    y = np.arange(h, dtype=np.int32)[:, None]
    inner = (x >= f) & (x < w - f) & (y >= f) & (y < h - f)
    edge_zones, edge_mids = _edge_zone_masks(x, y, inner, lim, pad, w, h)
    corner_zones = _corner_zone_masks(x, y, inner, lim)
    cost = max(CORNER_COST_MIN_PX, int(round(CORNER_COST_FRAC * w)))
    corner_cost = _corner_cost_masks(x, y, inner, lim, w, h, cost)
    adjacent = {
        "tl": ("top", "left"),
        "tr": ("top", "right"),
        "bl": ("bottom", "left"),
        "br": ("bottom", "right"),
    }
    return {
        "limits": lim,
        "clear": ~ctx["protect"],
        "edge_zones": edge_zones,
        "edge_mids": edge_mids,
        "corner_zones": corner_zones,
        "corner_cost_area": {k: int(v.sum()) for k, v in corner_cost.items()},
        "adjacent": adjacent,
    }


def _border_refs(ctx: dict, fz: dict) -> dict:
    a = ctx["rgb"]
    protect = ctx["protect"]
    bglike = ctx["bglike"]
    refs = {}
    for name in ("top", "bottom", "left", "right"):
        mask = fz["edge_mids"][name]
        # An outline can clip a sliver of the mat along one side, and on a white
        # border against a dark mat that sliver is the darkest thing in the zone.
        # Left in, it set the reference to the background: the border then read
        # as wear all along the side, and one dark reference switched whitening
        # on for the whole card, so a white border was scored as whitening
        # everywhere. What the card lies on is never part of its border.
        base = mask & ~bglike
        if int(base.sum()) < 30:
            base = mask
        if base.any() and float(protect[base].mean()) < 0.6 and int((base & ~protect).sum()) >= 30:
            base = base & ~protect
        px = a[base]
        if px.shape[0] < 30:
            px = a[fz["edge_zones"][name]]
        if px.shape[0] == 0:
            px = np.array([[128.0, 128.0, 128.0]], np.float32)
        refs[name] = np.median(px, axis=0).astype(np.float32)
    return refs


def _ref_lum_sat(ref: np.ndarray) -> tuple[float, float]:
    r = np.asarray(ref, dtype=np.float32)
    lum = 0.299 * r[0] + 0.587 * r[1] + 0.114 * r[2]
    mx = float(r.max())
    mn = float(r.min())
    return float(lum), (mx - mn) / max(mx, 1e-3)


def _band_mask(ctx: dict, fz: dict) -> np.ndarray:
    """Every pixel that is measured as border, on all four sides."""
    w = ctx["width"]
    h = ctx["height"]
    lim = fz["limits"]
    f = FRINGE
    x = np.arange(w, dtype=np.int32)[None, :]
    y = np.arange(h, dtype=np.int32)[:, None]
    inner = (x >= f) & (x < w - f) & (y >= f) & (y < h - f)
    return inner & (
        (x < lim["left"]) | (x >= lim["right"]) | (y < lim["top"]) | (y >= lim["bottom"])
    )


def _local_band_mean(a: np.ndarray, weight_mask: np.ndarray, mid: np.ndarray) -> np.ndarray:
    """Border colour near each pixel, averaged over weighted band pixels only."""
    wm = weight_mask.astype(np.float32)
    den = box_blur(wm, EXPECTED_RADIUS)[..., None]
    num = box_blur(a * wm[..., None], EXPECTED_RADIUS)
    return np.where(den > 1e-3, num / np.maximum(den, 1e-6), mid).astype(np.float32)


def _band_smooth_mask(a: np.ndarray, fit: np.ndarray) -> np.ndarray:
    """Band pixels smooth enough to model lighting without following print."""
    blur3 = np.stack([box_blur(a[..., c], 2) for c in range(a.shape[2])], axis=2)
    detail = np.sqrt(((a - blur3) ** 2).sum(axis=2))
    detail_sigma = robust_sigma(detail, fit) if int(fit.sum()) >= 200 else 0.0
    smooth = fit & (detail <= max(2.5 * detail_sigma, 10.0))
    if int(smooth.sum()) < 400:
        smooth = fit
    return smooth


def _band_model(ctx: dict, fz: dict) -> dict:
    """Local border colour model, its residual and noise-calibrated threshold."""
    a = ctx["rgb"]
    band = _band_mask(ctx, fz) & ~ctx["protect"]
    inside = band & (_edge_distance(ctx) >= MODEL_EDGE_MARGIN) & ~ctx["bglike"]
    fit = inside if int(inside.sum()) >= 400 else band
    mid = np.median(a[fit], axis=0) if int(fit.sum()) >= 200 else np.array([128.0, 128.0, 128.0], np.float32)
    mid = mid.astype(np.float32)
    if not band.any():
        return {
            "expected": np.broadcast_to(mid, a.shape).astype(np.float32),
            "residual": np.zeros((ctx["height"], ctx["width"]), np.float32),
            "threshold": DAMAGE_FLOOR,
            "sigma": 0.0,
            "median": mid,
            "fit": fit,
        }
    smooth = _band_smooth_mask(a, fit)
    expected = _local_band_mean(a, smooth, mid)
    first = np.sqrt(((a - expected) ** 2).sum(axis=2))
    noise = robust_sigma(first, smooth)
    expected = _local_band_mean(a, smooth & (first <= max(3.0 * noise, 20.0)), mid)
    resid = np.sqrt(((a - expected) ** 2).sum(axis=2))
    sigma = robust_sigma(resid, fit)
    threshold = float(max(DAMAGE_FLOOR, DAMAGE_SIGMA_K * sigma))
    return {
        "expected": expected,
        "residual": resid,
        "threshold": threshold,
        "sigma": sigma,
        "median": mid,
        "fit": fit,
    }


def tint_patches(mask: np.ndarray, ctx: dict) -> np.ndarray:
    """Keep colour breaks that are patch-sized and away from large print regions."""
    if not mask.any():
        return mask
    labels, stats = label_mask(mask)
    cap = int(0.04 * ctx["width"] * ctx["height"])
    print_cap = int(0.02 * ctx["width"] * ctx["height"])
    # A colour break can only be a patch. A solid block of another colour is a
    # printed element, and the pennant in the suite sat just under the old cap and
    # was scored as a corner full of wear. A clouded edge can cover just as much
    # area, but it is thin, so the depth test keeps it.
    solid = _solid_labels(mask)
    large = [st["label"] for st in stats if st["area"] > print_cap and st["label"] in solid]
    if large:
        mask = mask & ~dilate(np.isin(labels, large), LARGE_REGION_MARGIN_PX)
        if not mask.any():
            return mask
        labels, stats = label_mask(mask)
        solid = _solid_labels(mask)
    keep = [
        st["label"]
        for st in stats
        if MIN_DAMAGE_PIXELS <= st["area"] <= cap
        and not (st["area"] > print_cap and st["label"] in solid)
    ]
    return np.isin(labels, keep) if keep else np.zeros_like(mask)


def _border_glare_cleared(ctx: dict, fz: dict, refs: dict) -> np.ndarray:
    """Remove glare that is only the border's own colour; print glare stays protected."""
    glare = ctx["glare"]
    if not glare.any():
        return glare
    band = _band_mask(ctx, fz)
    if not (glare & band).any():
        return glare
    a = ctx["rgb"]
    nearest = None
    for ref in refs.values():
        d = np.sqrt(((a - np.asarray(ref, dtype=np.float32).reshape(3)) ** 2).sum(axis=2))
        nearest = d if nearest is None else np.minimum(nearest, d)
    return glare & ~(band & (nearest <= BORDER_GLARE_TOL))


def _edge_distance(ctx: dict) -> np.ndarray:
    """Rectified pixels from the nearest point of the card's outer edge."""
    cached = ctx.get("_edge_dist")
    if cached is not None:
        return cached
    w, h = ctx["width"], ctx["height"]
    xs = np.arange(w, dtype=np.int32)[None, :]
    ys = np.arange(h, dtype=np.int32)[:, None]
    dist = np.minimum(np.minimum(xs, ys), np.minimum((w - 1) - xs, (h - 1) - ys))
    ctx["_edge_dist"] = dist
    return dist


def _erode(mask: np.ndarray, times: int = PRINT_THICKNESS) -> np.ndarray:
    """Strip `times` pixels off a mask's border (4-connectivity)."""
    out = np.asarray(mask, dtype=bool)
    for _ in range(max(0, times)):
        if not out.any():
            break
        out = out & ~dilate(~out, 1)
    return out


def _solid_labels(hot: np.ndarray) -> set[int]:
    """Labels of regions deep enough to be printed design, not wear.

    A clouded, whitened edge is continuous round the card, so its area grows with
    the damage until it is bigger than any design cap and was dismissed as
    printing - the most worn card read as the cleanest. Its bounding box is the
    whole card, so neither size nor box separates it from print. Eroding does: a
    banner, a team block or the art region is tens of pixels deep and survives,
    a worn edge is a handful of pixels wide and disappears.
    """
    labels, _ = label_mask(hot)
    core = _erode(hot)
    return set(int(v) for v in np.unique(labels[core]) if v) if core.any() else set()


def _print_fringe(hot: np.ndarray, cap: int, radius: int = PRINT_FRINGE_RADIUS,
                  picture: np.ndarray | None = None,
                  printed: np.ndarray | None = None) -> np.ndarray:
    """Soft edge of a printed region that is far too big to be wear."""
    if not hot.any():
        return np.zeros_like(hot)
    labels, stats = label_mask(hot)
    solid = _solid_labels(hot)
    big = []
    for st in stats:
        label = st["label"]
        if st["area"] <= cap or label not in solid:
            continue
        if picture is not None and printed is not None:
            region = labels == label
            # A large region that lies only in the border band is wear unless
            # it overlaps a printed border pattern.
            if not (region & picture).any() and not (region & printed).any():
                continue
        big.append(label)
    if not big:
        return np.zeros_like(hot)
    return dilate(np.isin(labels, big), radius)


def _regular_pieces(values: list[float]) -> list[int]:
    """Positions from a sorted list that sit in one evenly spaced row."""
    if len(values) < PATTERN_MIN_REPEATS:
        return []
    vals = [float(v) for v in values]
    gaps = np.diff(np.asarray(vals, dtype=np.float32))
    positive = gaps[gaps > 0]
    if positive.size == 0:
        return []
    usual = float(np.median(positive))
    runs = []
    start = 0
    for i, gap in enumerate(gaps, start=1):
        if gap <= 0 or gap < PATTERN_MIN_GAP_PX or gap > PATTERN_GAP_FACTOR * usual:
            runs.append((start, i))
            start = i
    runs.append((start, len(vals)))
    keep = []
    for a, b in runs:
        if b - a < PATTERN_MIN_REPEATS:
            continue
        part = gaps[a:b - 1]
        if part.min() < PATTERN_MIN_GAP_PX or part.max() > PATTERN_GAP_RATIO * part.min():
            continue
        if float(part.std()) > PATTERN_GAP_STD_MAX * float(part.mean()) + 1.0:
            continue
        keep.extend(range(a, b))
    return keep


def _pattern_line(pieces: list[dict], fixed: str, free: str, tol: float) -> list[int]:
    """Indices of pieces that repeat evenly along one line of the border."""
    order = sorted(range(len(pieces)), key=lambda i: pieces[i][fixed])
    clusters = []
    cur = []
    start = None
    for i in order:
        value = pieces[i][fixed]
        if start is None or value - start <= tol:
            cur.append(i)
            if start is None:
                start = value
        else:
            clusters.append(cur)
            cur = [i]
            start = value
    if cur:
        clusters.append(cur)
    out = []
    for cl in clusters:
        if len(cl) < PATTERN_MIN_REPEATS:
            continue
        cl.sort(key=lambda i: pieces[i][free])
        for k in _regular_pieces([pieces[i][free] for i in cl]):
            out.append(cl[k])
    return out


def _flat_colour(patch: np.ndarray, sub: np.ndarray):
    """Mean colour of a flat ink piece; soft edges are judged on the core."""
    px = patch[sub]
    if px.size == 0:
        return None
    mean = px.mean(axis=0)
    rms = float(np.sqrt(((px - mean) ** 2).sum(axis=1).mean()))
    if rms <= PATTERN_FLAT_RMS:
        return mean
    # A photo or JPEG gives a printed edge a soft fringe in mixed colours.
    # Test the flat core of the piece before calling it wear. A merged
    # two-colour region has no flat core and is split by colour below.
    rad = 2
    padded = np.pad(sub, rad, mode="constant", constant_values=False)
    core = erode(padded, rad)[rad:-rad, rad:-rad]
    if int(core.sum()) < PATTERN_FLAT_CORE_MIN:
        return None
    cpx = patch[core]
    mean = cpx.mean(axis=0)
    rms = float(np.sqrt(((cpx - mean) ** 2).sum(axis=1).mean()))
    return mean if rms <= PATTERN_FLAT_RMS else None


def _colour_clusters(vals: np.ndarray) -> list[np.ndarray]:
    """Up to four well-separated ink colours in a multi-colour region."""
    q = np.clip(vals, 0, 255).astype(np.int32) // 32
    keys = q[:, 0] * 64 + q[:, 1] * 8 + q[:, 2]
    counts = np.bincount(keys, minlength=512)
    floor = max(8.0, 0.08 * float(len(vals)))
    centres = []
    for key in np.argsort(counts)[::-1]:
        if counts[key] < floor:
            break
        mean = vals[keys == key].mean(axis=0).astype(np.float32)
        if all(float(np.sqrt(((mean - c) ** 2).sum())) > PATTERN_COLOUR_TOL for c in centres):
            centres.append(mean)
        if len(centres) >= PATTERN_MAX_CLUSTERS:
            break
    return centres


def _pattern_pieces(a: np.ndarray, cand: np.ndarray) -> list[dict]:
    """Flat ink pieces in a candidate mask; touching colours are split."""
    labels, stats = label_mask(cand)
    pieces = []

    def add(mean, x0, y0, x1, y1, sub):
        area = float(sub.sum())
        pieces.append({
            "label": len(pieces), "mean": mean,
            "cx": (x0 + x1) / 2.0, "cy": (y0 + y1) / 2.0,
            "w": float(x1 - x0 + 1), "h": float(y1 - y0 + 1),
            "area": area, "fill": area / float((x1 - x0 + 1) * (y1 - y0 + 1)),
            "box": (x0, y0, x1, y1),
        })

    for st in stats:
        if st["area"] < PATTERN_MIN_AREA:
            continue
        x0, y0, x1, y1 = st["x0"], st["y0"], st["x1"], st["y1"]
        if x1 - x0 + 1 < PATTERN_MIN_SIDE or y1 - y0 + 1 < PATTERN_MIN_SIDE:
            continue
        patch = a[y0:y1 + 1, x0:x1 + 1]
        sub = labels[y0:y1 + 1, x0:x1 + 1] == st["label"]
        mean = _flat_colour(patch, sub)
        if mean is not None:
            add(mean, x0, y0, x1, y1, sub)
            continue
        # Two adjacent ink colours (red and blue stripes, no base gap) form
        # one component. Split it by colour so each stripe is its own piece.
        for centre in _colour_clusters(patch[sub]):
            near = ((patch - centre.reshape(1, 1, 3)) ** 2).sum(axis=2) <= PATTERN_COLOUR_TOL ** 2
            cmask = sub & near
            if int(cmask.sum()) < PATTERN_MIN_AREA:
                continue
            clabels, cstats = label_mask(cmask)
            for cst in cstats:
                if cst["area"] < PATTERN_MIN_AREA:
                    continue
                cx0, cy0, cx1, cy1 = cst["x0"], cst["y0"], cst["x1"], cst["y1"]
                if cx1 - cx0 + 1 < PATTERN_MIN_SIDE or cy1 - cy0 + 1 < PATTERN_MIN_SIDE:
                    continue
                csub = clabels[cy0:cy1 + 1, cx0:cx1 + 1] == cst["label"]
                cpatch = patch[cy0:cy1 + 1, cx0:cx1 + 1]
                cpx = cpatch[csub]
                cmean = cpx.mean(axis=0)
                if float(np.sqrt(((cpx - cmean) ** 2).sum(axis=1).mean())) > PATTERN_FLAT_RMS:
                    continue
                add(cmean, x0 + cx0, y0 + cy0, x0 + cx1, y0 + cy1, csub)
    return pieces


def _pattern_ink_mask(a: np.ndarray, region: np.ndarray, colours: list) -> np.ndarray:
    """Pattern-colour pixels and a thin fringe inside a pattern region."""
    out = np.zeros(region.shape, dtype=bool)
    ys, xs = np.nonzero(region)
    if ys.size == 0:
        return out
    y0, y1 = int(ys.min()), int(ys.max())
    x0, x1 = int(xs.min()), int(xs.max())
    sub = region[y0:y1 + 1, x0:x1 + 1]
    patch = a[y0:y1 + 1, x0:x1 + 1]
    near = np.zeros(sub.shape, dtype=bool)
    for colour in colours:
        c = np.asarray(colour, dtype=np.float32).reshape(1, 1, 3)
        near |= ((patch - c) ** 2).sum(axis=2) <= PATTERN_COLOUR_TOL ** 2
    ink = near & sub
    if not ink.any():
        return out
    out[y0:y1 + 1, x0:x1 + 1] = dilate(ink, PATTERN_FRINGE) & sub
    return out


def _same_pattern_group(first: dict, other: dict) -> bool:
    """True when two flat pieces share colour and size within pattern tolerances."""
    if float(np.sqrt(((first["mean"] - other["mean"]) ** 2).sum())) > PATTERN_COLOUR_TOL:
        return False
    if max(first["w"] / other["w"], other["w"] / first["w"]) > PATTERN_SIZE_RATIO:
        return False
    if max(first["h"] / other["h"], other["h"] / first["h"]) > PATTERN_SIZE_RATIO:
        return False
    return max(first["area"] / other["area"], other["area"] / first["area"]) <= PATTERN_AREA_RATIO


def _pattern_groups(pieces: list[dict]) -> list[list[int]]:
    """Group piece indices that could belong to one repeating pattern."""
    used: set[int] = set()
    groups: list[list[int]] = []
    for i, first in enumerate(pieces):
        if i in used:
            continue
        group = [i]
        used.add(i)
        for j in range(i + 1, len(pieces)):
            if j not in used and _same_pattern_group(first, pieces[j]):
                group.append(j)
                used.add(j)
        groups.append(group)
    return groups


def _mostly_background(piece: dict, cand: np.ndarray, bglike: np.ndarray | None) -> bool:
    """A flat piece that is mostly the mat is missing card, not print."""
    if bglike is None:
        return False
    x0, y0, x1, y1 = piece["box"]
    part = cand[y0:y1 + 1, x0:x1 + 1] & bglike[y0:y1 + 1, x0:x1 + 1]
    return float(part.sum()) >= 0.5 * max(float(piece["area"]), 1.0)


def _group_pattern_choice(group: list[int], pieces: list[dict]) -> set[int]:
    """Labels of a repeating group: evenly spaced rows plus touching pieces."""
    g = [pieces[i] for i in group]
    if len(g) < PATTERN_MIN_REPEATS:
        return set()
    tol_x = max(4.0, 0.15 * float(np.median([p["w"] for p in g])))
    tol_y = max(4.0, 0.15 * float(np.median([p["h"] for p in g])))
    picked = set(_pattern_line(g, "cy", "cx", tol_y))
    picked.update(_pattern_line(g, "cx", "cy", tol_x))
    if not picked:
        return set()
    ids = {g[k]["label"] for k in picked}
    boxes = [g[k]["box"] for k in picked]
    for k, piece in enumerate(g):
        if piece["label"] in ids:
            continue
        x0, y0, x1, y1 = piece["box"]
        for bx0, by0, bx1, by1 in boxes:
            if (x0 <= bx1 + PATTERN_HALO and bx0 <= x1 + PATTERN_HALO
                    and y0 <= by1 + PATTERN_HALO and by0 <= y1 + PATTERN_HALO):
                ids.add(piece["label"])
                break
    return ids


def _repeating_choices(pieces: list[dict]) -> set[int]:
    """Labels chosen by the repeating ink pattern rule."""
    chosen: set[int] = set()
    for group in _pattern_groups(pieces):
        chosen.update(_group_pattern_choice(group, pieces))
    return chosen


def _even_border_shape(piece: dict, side_idx: int, side_len: float) -> tuple[bool, bool]:
    """(long band, large block) shape test for one flat border piece."""
    x0, y0, x1, y1 = piece["box"]
    bw, bh = x1 - x0 + 1.0, y1 - y0 + 1.0
    area = float(piece["area"])
    along_px = bh if side_idx < 2 else bw
    # Mean depth, not box depth: one stray connected pixel must not turn a thin
    # worn edge into a printed band.
    depth_px = area / max(along_px, 1.0)
    fill = area / max(bw * bh, 1.0)
    long_band = (along_px >= PATTERN_EVEN_LEN_FRAC * side_len
                 and depth_px >= PATTERN_EVEN_DEPTH)
    big_block = (area >= PATTERN_EVEN_MIN_AREA
                 and min(bw, bh) >= PATTERN_EVEN_MIN_SIDE
                 and fill >= PATTERN_EVEN_FILL)
    return long_band, big_block


def _border_span(piece: dict, side_idx: int, w: int, h: int,
                 inner_limit: float | None) -> tuple[bool, bool, float]:
    """(touches guide line, touches card edge, along length) for a border piece."""
    x0, y0, x1, y1 = piece["box"]
    if side_idx == 0:
        touches = inner_limit is not None and x1 >= inner_limit - 2.0
        anchored = x0 <= FRINGE + 2.0
        along = y1 - y0 + 1.0
    elif side_idx == 1:
        touches = inner_limit is not None and x0 <= inner_limit + 2.0
        anchored = x1 >= w - 1 - FRINGE - 2.0
        along = y1 - y0 + 1.0
    elif side_idx == 2:
        touches = inner_limit is not None and y1 >= inner_limit - 2.0
        anchored = y0 <= FRINGE + 2.0
        along = x1 - x0 + 1.0
    else:
        touches = inner_limit is not None and y0 <= inner_limit + 2.0
        anchored = y1 >= h - 1 - FRINGE - 2.0
        along = x1 - x0 + 1.0
    return touches, anchored, along


def _is_border_patch_spill(piece: dict, side_idx: int, side_len: float, w: int, h: int,
                           inner_limit: float | None) -> bool:
    """True for a short patch that reaches only the guide line or only the card edge."""
    if inner_limit is None:
        return False
    touches, anchored, along = _border_span(piece, side_idx, w, h, inner_limit)
    short = along < PATTERN_EVEN_LEN_FRAC * side_len
    # Printed border blocks span the border from the card edge to the guide
    # line, or run for a long stretch of the side. A short patch touching only
    # one of the two boundaries is wear.
    return short and (touches != anchored)


def _is_even_border_piece(piece: dict, side_idx: int, side_len: float, base: np.ndarray,
                          dominant, contrast: float, cand: np.ndarray,
                          bglike: np.ndarray | None, w: int, h: int,
                          inner_limit: float | None = None,
                          allow_dominant: bool = False) -> bool:
    """True for a long side band or large flat block of one even colour."""
    if float(np.sqrt(((piece["mean"] - base) ** 2).sum())) < PATTERN_EVEN_CONTRAST:
        return False
    if (not allow_dominant and dominant is not None
            and float(np.sqrt(((piece["mean"] - dominant) ** 2).sum())) <= contrast):
        return False
    long_band, big_block = _even_border_shape(piece, side_idx, side_len)
    if not (long_band or big_block):
        return False
    if _is_border_patch_spill(piece, side_idx, side_len, w, h, inner_limit):
        return False
    # A white band or stripe can match the mat it lies on. A compact
    # background-coloured block can be a missing corner, but a long band down
    # the border is print.
    return long_band or not _mostly_background(piece, cand, bglike)


def _even_choices(pieces: list[dict], chosen: set[int], side_idx: int, side_len: float,
                  base: np.ndarray, dominant, contrast: float, cand: np.ndarray,
                  bglike: np.ndarray | None, w: int, h: int,
                  inner_limit: float | None = None,
                  allow_dominant: bool = False) -> set[int]:
    """Add flat even-colour border design to the chosen labels."""
    out = set(chosen)
    for piece in pieces:
        if piece["label"] in out:
            continue
        if _is_even_border_piece(piece, side_idx, side_len, base, dominant, contrast, cand,
                                 bglike, w, h, inner_limit, allow_dominant):
            out.add(piece["label"])
    return out


def _pattern_region_box(boxes: list[tuple]) -> tuple[float, float, float, float]:
    """Outer box around pattern pieces, grown by their usual gaps and fringe."""
    x0 = min(b[0] for b in boxes) - PATTERN_HALO
    y0 = min(b[1] for b in boxes) - PATTERN_HALO
    x1 = max(b[2] for b in boxes) + PATTERN_HALO
    y1 = max(b[3] for b in boxes) + PATTERN_HALO
    if len(boxes) >= 2:
        rows = sorted(boxes, key=lambda b: b[1])
        gaps = [rows[i + 1][1] - rows[i][3] - 1 for i in range(len(rows) - 1)]
        gaps = [g for g in gaps if g >= 0]
        if gaps:
            pad = float(np.median(gaps))
            y0 -= pad
            y1 += pad
        cols = sorted(boxes, key=lambda b: b[0])
        gaps = [cols[i + 1][0] - cols[i][2] - 1 for i in range(len(cols) - 1)]
        gaps = [g for g in gaps if g > 0]
        if gaps:
            centres = [(b[0] + b[2]) / 2.0 for b in boxes]
            if max(centres) - min(centres) > 2.0:
                pad = float(np.median(gaps))
                x0 -= pad
                x1 += pad
    return x0, y0, x1, y1


def _is_keyline(piece: dict, side_idx: int, w: int, h: int, base: np.ndarray) -> bool:
    """True for a single flat, straight, high-contrast rule along almost a whole side."""
    x0, y0, x1, y1 = piece["box"]
    bw, bh = x1 - x0 + 1.0, y1 - y0 + 1.0
    if min(x0, w - 1 - x1, y0, h - 1 - y1) <= FRINGE + PATTERN_KEYLINE_EDGE_PX:
        return False
    if side_idx < 2:
        long_px, short_px = bh, bw
        need = PATTERN_KEYLINE_LEN_FRAC * (h - 2 * FRINGE)
    else:
        long_px, short_px = bw, bh
        need = PATTERN_KEYLINE_LEN_FRAC * (w - 2 * FRINGE)
    if long_px < need or short_px > PATTERN_KEYLINE_MAX_W or long_px < PATTERN_KEYLINE_MIN_RATIO * short_px:
        return False
    if piece["fill"] < PATTERN_KEYLINE_MIN_FILL:
        return False
    return float(np.sqrt(((piece["mean"] - base) ** 2).sum())) >= PATTERN_KEYLINE_CONTRAST


def _keyline_mask(a: np.ndarray, pieces: list[dict], chosen: set[int], base: np.ndarray,
                  side_idx: int, w: int, h: int, xs, ys, side_band: np.ndarray) -> np.ndarray:
    """Mask of printed keyline rules on one side."""
    out = np.zeros(side_band.shape, dtype=bool)
    for piece in pieces:
        if piece["label"] in chosen or not _is_keyline(piece, side_idx, w, h, base):
            continue
        x0, y0, x1, y1 = piece["box"]
        line = ((xs >= x0 - PATTERN_HALO) & (xs <= x1 + PATTERN_HALO)
                & (ys >= y0 - PATTERN_HALO) & (ys <= y1 + PATTERN_HALO)) & side_band
        out |= _pattern_ink_mask(a, line, [piece["mean"]])
    return out


def _base_is_print(base_mask: np.ndarray, base: np.ndarray, dominant: np.ndarray | None,
                   side_idx: int, side_len: float, w: int, h: int,
                   inner_limit: float | None) -> bool:
    """True when one base colour itself forms a band-like printed piece."""
    if (dominant is not None
            and float(np.sqrt(((base - dominant) ** 2).sum())) < PATTERN_EVEN_CONTRAST):
        return False
    _labels, stats = label_mask(base_mask)
    for st in stats:
        area = float(st["area"])
        if area < PATTERN_MIN_AREA:
            continue
        piece = {"box": (st["x0"], st["y0"], st["x1"], st["y1"]), "area": area}
        long_band, big_block = _even_border_shape(piece, side_idx, side_len)
        if not (long_band or big_block):
            continue
        touches, anchored, along = _border_span(piece, side_idx, w, h, inner_limit)
        # The base colour must span the border from the card edge to the guide
        # line. A local patch on one boundary is damage.
        if not (touches and anchored):
            continue
        depth = area / max(along, 1.0)
        if along >= PATTERN_BASE_BAND_RATIO * max(depth, 1.0):
            return True
    return False


def _side_pattern_mask(a: np.ndarray, fit: np.ndarray, side_band: np.ndarray, base: np.ndarray,
                       side_idx: int, contrast: float, xs: np.ndarray, ys: np.ndarray,
                       bglike: np.ndarray | None = None,
                       dominant: np.ndarray | None = None,
                       inner_limit: float | None = None) -> np.ndarray:
    """Pattern, keyline and even-colour border print of one side, read against one base colour."""
    h, w = a.shape[:2]
    out = np.zeros((h, w), dtype=bool)
    dist = np.sqrt(((a - base.reshape(1, 1, 3)) ** 2).sum(axis=2))
    cand = fit & (dist > contrast)
    if int(cand.sum()) < PATTERN_MIN_AREA:
        return out
    pieces = _pattern_pieces(a, cand)
    if not pieces:
        return out
    chosen = _repeating_choices(pieces)
    side_len = (h if side_idx < 2 else w) - 2 * FRINGE
    # A base colour that forms a real border band may mask the side's dominant
    # colour as printed design. A small blob or thin strip may not.
    allow_dominant = _base_is_print(fit & (dist <= contrast), base, dominant, side_idx, side_len,
                                    w, h, inner_limit)
    chosen = _even_choices(pieces, chosen, side_idx, side_len, base, dominant, contrast, cand,
                           bglike, w, h, inner_limit, allow_dominant)
    if chosen:
        chosen_pieces = [p for p in pieces if p["label"] in chosen]
        x0, y0, x1, y1 = _pattern_region_box([p["box"] for p in chosen_pieces])
        region = ((xs >= x0) & (xs <= x1) & (ys >= y0) & (ys <= y1)) & side_band
        colours = [base] + [p["mean"] for p in chosen_pieces]
        out |= _pattern_ink_mask(a, region, colours)
    out |= _keyline_mask(a, pieces, chosen, base, side_idx, w, h, xs, ys, side_band)
    return out


def _border_base_colours(vals: np.ndarray, contrast: float):
    """Side base colours: (bases to try, dominant colour)."""
    q = np.clip(vals, 0, 255).astype(np.int32) // PATTERN_COLOUR_QUANT
    bins = PATTERN_COLOUR_BINS
    keys = q[:, 0] * (bins * bins) + q[:, 1] * bins + q[:, 2]
    counts = np.bincount(keys, minlength=bins ** 3)
    top = int(np.argmax(counts))
    base = vals[keys == top].mean(axis=0).astype(np.float32)
    rest = vals[np.linalg.norm(vals - base, axis=1) > contrast]
    bases = [base]
    if len(rest) >= PATTERN_MIN_AREA:
        rq = np.clip(rest, 0, 255).astype(np.int32) // PATTERN_COLOUR_QUANT
        rkeys = rq[:, 0] * (bins * bins) + rq[:, 1] * bins + rq[:, 2]
        rcounts = np.bincount(rkeys, minlength=bins ** 3)
        other = rest[rkeys == int(np.argmax(rcounts))].mean(axis=0).astype(np.float32)
        if float(np.sqrt(((other - base) ** 2).sum())) > contrast:
            bases.append(other)
    return bases, base


def _side_bands_for_pattern(ctx: dict, frame: dict, xs, ys, h: int, w: int):
    """The four border bands and their inner limits, or None when frame is unusable."""
    inner = (xs >= FRINGE) & (xs < w - FRINGE) & (ys >= FRINGE) & (ys < h - FRINGE)
    try:
        lim = frame_limits(ctx, frame)
    except (TypeError, ValueError):
        return None
    bands = (
        inner & (xs < lim["left"]),
        inner & (xs >= lim["right"]),
        inner & (ys < lim["top"]),
        inner & (ys >= lim["bottom"]),
    )
    limits = (lim["left"], lim["right"], lim["top"], lim["bottom"])
    return bands, limits


def _print_pattern_mask(ctx: dict, model: dict, frame: dict) -> np.ndarray:
    """Print-coloured pixels of repeating border patterns, even bands and keylines."""
    a = ctx["rgb"]
    h, w = a.shape[:2]
    xs = np.arange(w, dtype=np.int32)[None, :]
    ys = np.arange(h, dtype=np.int32)[:, None]
    found = _side_bands_for_pattern(ctx, frame, xs, ys, h, w)
    pattern = np.zeros((h, w), dtype=bool)
    if found is None:
        return pattern
    side_bands, inner_limits = found
    contrast = max(PATTERN_MIN_CONTRAST, 2.0 * float(model["threshold"]))
    for side_idx, (side_band, inner_limit) in enumerate(zip(side_bands, inner_limits)):
        # Glare and foil can split a printed band; only operator exclusions and
        # rounded-corner wedges hide print.
        fit = side_band & ~ctx["exclude"]
        if int(fit.sum()) < PATTERN_MIN_AREA:
            continue
        bases, dominant = _border_base_colours(a[fit], contrast)
        for base in bases:
            mask = _side_pattern_mask(a, fit, side_band, base, side_idx, contrast, xs, ys,
                                      ctx["bglike"], dominant, inner_limit)
            if mask.any():
                pattern |= mask
                break
    return pattern


def _keep_patches(mask: np.ndarray, min_area: int, ctx: dict) -> np.ndarray:
    """Keep connected patches in [min_area, cap] that are not solid print."""
    if not mask.any():
        return np.zeros_like(mask)
    labels, stats = label_mask(mask)
    cap = int(TINT_TILE_CAP_FRAC * ctx["width"] * ctx["height"])
    solid = _solid_labels(mask)
    keep = [
        st["label"]
        for st in stats
        if st["area"] >= min_area and not (st["area"] > cap and st["label"] in solid)
    ]
    return np.isin(labels, keep) if keep else np.zeros_like(mask)


def _near_edge_mask(ctx: dict) -> np.ndarray:
    """Pixels within wear depth of the card edge and inside the border band."""
    band = ctx.get("band")
    if band is None:
        band = np.ones((ctx["height"], ctx["width"]), dtype=bool)
    depth = float(ctx.get("wear_depth", EDGE_WEAR_BAND))
    return band & (_edge_distance(ctx) <= depth)


def _light_dark_masks(ctx: dict, model: dict, exp_lum, near_edge: np.ndarray):
    """Bright wear and dark stain masks before patch filtering."""
    hot = model["residual"] > model["threshold"]
    light = (hot & (ctx["lum"] >= exp_lum) & (_edge_distance(ctx) > CUT_EDGE_GUARD) & near_edge)
    dark = (
        hot & (ctx["lum"] < exp_lum) & ctx["band"]
        & (_edge_distance(ctx) > DARK_EDGE_GUARD)
        & (model["residual"] > max(DARK_MIN_RESIDUAL, DARK_SIGMA_K * model["threshold"]))
    )
    return light, dark


def _tint_mask(ctx: dict, model: dict, near_edge: np.ndarray, exp_lum: np.ndarray) -> np.ndarray:
    """Colour-break candidates read against the bordered colour in local shade."""
    base = np.asarray(model["median"], dtype=np.float32).reshape(3)
    base_lum = max(float(luminance(base[None, None, :])[0, 0]), 1.0)
    shade = np.clip(exp_lum / base_lum, 0.35, 2.6)[..., None]
    hue = colour_break(box_blur(ctx["rgb"], COLOUR_SMOOTH_R), base[None, None, :] * shade)
    hue_noise = robust_sigma(hue, model.get("fit"))
    return (
        (hue > max(HUE_BREAK_FLOOR, 0.75 * model["threshold"], CHROMA_SIGMA_K * hue_noise))
        & (ctx["sat"] < 0.5)
        & ~ctx["protect"]
        & (_edge_distance(ctx) > BG_EDGE_GUARD)
        & near_edge
    )


def _white_mask(ctx: dict, near_edge: np.ndarray, exp_lum: np.ndarray) -> np.ndarray:
    """Whitening pixels: light, near-grey and near the card edge."""
    return (
        (ctx["lum"] > exp_lum + WHITE_LUM_OFFSET)
        & (ctx["sat"] < WHITE_SAT_MAX)
        & (ctx["lum"] > WHITE_LUM_MIN)
        & (_edge_distance(ctx) > CUT_EDGE_GUARD)
        & near_edge
    )


def _design_block_mask(ctx: dict, model: dict) -> np.ndarray | None:
    """Pixels of strong, large, deep design regions that must not count as wear."""
    strong = model["residual"] > max(STRONG_DESIGN_CONTRAST, STRONG_DESIGN_K * model["threshold"])
    if not strong.any():
        return None
    labels, stats = label_mask(strong)
    solid = _solid_labels(strong)
    cap = int(PRINT_CAP_FRAC * ctx["width"] * ctx["height"])
    design = [st["label"] for st in stats if st["area"] >= cap and st["label"] in solid]
    if not design:
        return None
    return dilate(np.isin(labels, design), DESIGN_MARGIN_PX)


def _debug_damage(ctx: dict, light, bglike, white, dark, damage) -> None:
    """Optional CARDER_DAMAGE_DEBUG printout of raw mask extents."""
    if not os.environ.get("CARDER_DAMAGE_DEBUG"):
        return
    for label, mask in (("light", light), ("bglike", bglike), ("whiten", white),
                        ("dark", dark), ("final", damage | dark)):
        count = int(mask.sum())
        if not count:
            continue
        ys, xs = np.nonzero(mask)
        print("  %-7s %6d  x %5d-%5d  y %5d-%5d  rgb %s" % (
            label, count, xs.min(), xs.max(), ys.min(), ys.max(),
            np.asarray(ctx["rgb"])[ys, xs].mean(axis=0).astype(int).tolist()))


def _edge_pits(raw: np.ndarray, ctx: dict, fz: dict, model: dict,
               pattern: np.ndarray | None) -> tuple[np.ndarray, dict]:
    """Compact, high-contrast pits in the edge zones, and their counts.

    A pit is a small isolated spot on the border of the card edge: a tiny
    nick, dent or pinhole. It is too short for the edge run rule and often
    below the general patch floor, so it is found here from the raw wear
    pixels and added back to the edge measurement.
    """
    out = np.zeros(raw.shape, dtype=bool)
    counts = {name: 0 for name in fz["edge_zones"]}
    zones = fz["edge_zones"]
    zone_any = np.zeros(raw.shape, dtype=bool)
    for zone in zones.values():
        zone_any |= zone
    threshold = float(model["threshold"])
    contrast = np.maximum(PIT_CONTRAST_MIN, PIT_CONTRAST_K * threshold)
    candidate = raw & zone_any & (model["residual"] >= contrast)
    if pattern is not None:
        candidate &= ~pattern
    if not candidate.any():
        return out, counts
    labels, stats = label_mask(candidate)
    for st in stats:
        area = int(st["area"])
        bw = int(st["width"])
        bh = int(st["height"])
        if area < PIT_MIN_AREA or area > PIT_MAX_AREA:
            continue
        if bw <= 0 or bh <= 0 or max(bw, bh) > PIT_MAX_SIDE:
            continue
        if area / float(bw * bh) < PIT_MIN_FILL:
            continue
        if max(bw, bh) / float(max(min(bw, bh), 1)) > PIT_MAX_ASPECT:
            continue
        comp = labels == int(st["label"])
        touched = [name for name, zone in zones.items() if (zone & comp).any()]
        if not touched:
            continue
        name = max(touched, key=lambda n: int((zones[n] & comp).sum()))
        out |= comp & zones[name]
        counts[name] += 1
    return out, counts


def _damage(ctx: dict, model: dict, whitening: bool, pattern: np.ndarray | None = None,
            fz: dict | None = None) -> tuple[np.ndarray, np.ndarray, dict]:
    """Pixels that do not belong to the border's local colour, plus edge pits."""
    exp_lum = luminance(model["expected"])
    near_edge = _near_edge_mask(ctx)
    light, dark = _light_dark_masks(ctx, model, exp_lum, near_edge)
    tint = _tint_mask(ctx, model, near_edge, exp_lum)
    # A border pixel can match the mat colour because it is white or cream
    # print, not because the card is missing there. Missing card differs from
    # the border's own local colour too.
    bglike = (
        ctx["bglike"]
        & (model["residual"] > model["threshold"])
        & (_edge_distance(ctx) > BG_EDGE_GUARD)
        & near_edge
    )
    white = np.zeros_like(light)
    damage = light | bglike | tint_patches(tint, ctx)
    if whitening:
        white = _white_mask(ctx, near_edge, exp_lum)
        damage |= white
    damage &= ~ctx["protect"]
    dark = dark & ~ctx["protect"]
    blocked = _design_block_mask(ctx, model)
    if blocked is not None:
        damage &= ~blocked
        dark &= ~blocked
    cap = int(PRINT_CAP_FRAC * ctx["width"] * ctx["height"])
    picture = ~ctx["band"] & (_edge_distance(ctx) > FRINGE)
    fringe = _print_fringe(model["residual"] > model["threshold"], cap,
                           picture=picture, printed=pattern)
    if fringe.any():
        damage &= ~fringe
        dark &= ~fringe
    # Raw wear before the patch and run filters: compact pits are found here so
    # the general print-grain floor does not hide them.
    raw = damage | dark
    if pattern is not None and pattern.any():
        raw &= ~pattern
    pits, pit_counts = (np.zeros_like(damage), {})
    if fz is not None:
        pits, pit_counts = _edge_pits(raw, ctx, fz, model, pattern)
    damage = _keep_patches(damage, MIN_DAMAGE_PIXELS, ctx)
    dark = _keep_patches(dark, DARK_DAMAGE_PIXELS, ctx)
    _debug_damage(ctx, light, bglike, white, dark, damage)
    damage = damage | dark
    if pattern is not None and pattern.any():
        damage &= ~pattern
    return damage, pits, pit_counts


# ---------------------------------------------------------------------------
# corners / edges
# ---------------------------------------------------------------------------

def _corner_condition(ctx: dict, mask: np.ndarray, model: dict, whitening: bool,
                      clear: np.ndarray) -> dict:
    """How much of a corner is actually visible, and what hides the rest.

    A highlight sitting on a corner is excluded from grading, as it must be:
    the highlight is not wear, and its soft edge would otherwise read as a
    scratch. But the corner must not then look clean just because little of it
    could be measured. This reports the share covered by glare, the share left
    visible around it, and the whitening seen beside it, so a glare-limited
    corner is called out as glare and a bright worn edge as whitening.
    """
    zone = int(mask.sum())
    if zone <= 0:
        return {"glare_pct": 0.0, "visible_pct": 0.0, "whitening_pct": 0.0, "blocked": None}
    glare = float((mask & ctx["glare"]).sum()) / float(zone)
    visible = float((mask & clear).sum()) / float(zone)
    white = 0.0
    if whitening:
        exp_lum = luminance(model["expected"])
        hot = (
            mask
            & clear
            & (ctx["lum"] > exp_lum + 26.0)
            & (ctx["sat"] < 0.18)
            & (ctx["lum"] > 150.0)
        )
        white = float(hot.sum()) / float(zone)
    return {
        "glare_pct": round(glare * 100.0, 1),
        "visible_pct": round(visible * 100.0, 1),
        "whitening_pct": round(white * 100.0, 1),
        "blocked": "glare" if glare >= 0.20 and visible <= 0.55 else None,
    }


def _sample_patch(patch: np.ndarray, xs: np.ndarray, ys: np.ndarray) -> np.ndarray:
    """Bilinear samples of a corner patch, clipped to the patch."""
    h, w = patch.shape
    xs = np.clip(xs, 0.0, w - 1.001)
    ys = np.clip(ys, 0.0, h - 1.001)
    x0 = np.floor(xs).astype(int)
    y0 = np.floor(ys).astype(int)
    fx = xs - x0
    fy = ys - y0
    top = patch[y0, x0] * (1.0 - fx) + patch[y0, x0 + 1] * fx
    bottom = patch[y0 + 1, x0] * (1.0 - fx) + patch[y0 + 1, x0 + 1] * fx
    return top * (1.0 - fy) + bottom * fy


def _corner_patch(lum: np.ndarray, name: str, reach: int) -> np.ndarray:
    """A square patch at one card corner, with the corner at [0, 0]."""
    h, w = lum.shape
    r = int(min(reach, h, w))
    rows = slice(0, r) if "t" in name else slice(h - r, h)
    cols = slice(0, r) if name[1] == "l" else slice(w - r, w)
    patch = lum[rows, cols]
    if "t" not in name:
        patch = patch[::-1, :]
    if name[1] != "l":
        patch = patch[:, ::-1]
    return np.ascontiguousarray(patch)


def _corner_angle_score(patch: np.ndarray, ignore_patch: np.ndarray | None, alpha: float,
                        r: int, min_len: float, full_len: float, ts: np.ndarray) -> float:
    """Best fold-line score for one candidate angle in one corner patch."""
    delta = BEND_STEP_PX
    broad = BEND_BROAD_PX
    ca, sa = float(np.cos(alpha)), float(np.sin(alpha))
    max_d = BEND_ROW_MAX_FRAC * r * min(ca, sa) - BEND_ROW_MARGIN_PX
    min_d = max(BEND_MIN_ROW_D, BEND_ROW_D_FRAC * r)
    if max_d <= min_d:
        return 0.0
    ds = np.arange(min_d, max_d, BEND_ROW_PAD_STEP)
    u = ds[:, None] * ((1.0 - ts) / ca)[None, :]
    v = ds[:, None] * (ts / sa)[None, :]
    nu, nv = ca, sa
    ok = (
        (u - broad * nu >= 0.0) & (u + broad * nu <= r - 1.001)
        & (v - broad * nv >= 0.0) & (v + broad * nv <= r - 1.001)
    )
    if ignore_patch is not None:
        blocked = np.zeros_like(ok)
        for du, dv in (
            (0.0, 0.0), (delta * nu, delta * nv), (-delta * nu, -delta * nv),
            (broad * nu, broad * nv), (-broad * nu, -broad * nv),
        ):
            blocked |= _sample_patch(ignore_patch, u + du, v + dv) > 0.01
        ok &= ~blocked
    counts = ok.sum(axis=1)
    rows = counts >= BEND_ROW_COUNT
    if not rows.any():
        return 0.0
    u, v, ok, counts, d_keep = u[rows], v[rows], ok[rows], counts[rows], ds[rows]
    length = d_keep * float(np.hypot(1.0 / ca, 1.0 / sa))
    long_enough = length >= min_len
    if not long_enough.any():
        return 0.0
    u, v, ok = u[long_enough], v[long_enough], ok[long_enough]
    length, counts = length[long_enough], counts[long_enough]
    centre = _sample_patch(patch, u, v)
    plus = _sample_patch(patch, u + delta * nu, v + delta * nv)
    minus = _sample_patch(patch, u - delta * nu, v - delta * nv)
    bp = _sample_patch(patch, u + broad * nu, v + broad * nv)
    bm = _sample_patch(patch, u - broad * nu, v - broad * nv)
    step = np.where(ok, plus - minus, np.nan)
    s = np.nanmedian(step, axis=1)
    sign = np.where(s >= 0.0, 1.0, -1.0)
    with np.errstate(invalid="ignore"):
        consistent = np.nansum((step * sign[:, None]) > BEND_STEP_SIGN, axis=1) / np.maximum(counts, 1)
    ridge = np.where(ok, centre - 0.5 * (plus + minus), np.nan)
    broad_step = np.where(ok, bp - bm, np.nan)
    b = np.nanmedian(broad_step, axis=1)
    sharp = np.abs(s) - np.abs(b) * (delta / broad)
    rsharp = np.nanmedian(np.abs(ridge), axis=1) - np.abs(b) * (2.0 / broad)
    scores = np.maximum(sharp, rsharp) * consistent * np.minimum(1.0, length / full_len)
    scores = np.where(consistent >= BEND_MIN_CONSISTENT, scores, 0.0)
    return float(np.nanmax(scores)) if scores.size else 0.0


def corner_bend_scores(ctx: dict) -> dict:
    """Strongest straight fold or crease line in each corner patch."""
    lum = box_blur(np.asarray(ctx["lum"], dtype=np.float32), 1)
    w = ctx["width"]
    reach = max(BEND_REACH_MIN_PX, int(round(BEND_REACH_FRAC * w)))
    min_len = max(BEND_MIN_LINE_PX, BEND_MIN_LINE_FRAC * w)
    full_len = max(min_len + 1.0, BEND_FULL_LINE_FRAC * w)
    ts = np.linspace(*BEND_SAMPLE_RANGE, BEND_SAMPLES)
    ignore = ctx.get("exclude")
    ignore_f = None if ignore is None else np.asarray(ignore, dtype=np.float32)
    out = {}
    for name in ("tl", "tr", "bl", "br"):
        patch = _corner_patch(lum, name, reach)
        ignore_patch = None if ignore_f is None else _corner_patch(ignore_f, name, reach)
        r = patch.shape[0]
        best = 0.0
        for alpha in BEND_ANGLES:
            score = _corner_angle_score(patch, ignore_patch, float(alpha), r, min_len, full_len, ts)
            best = max(best, score)
        out[name] = round(best, 2)
    return out


def bend_severity(score: float) -> float:
    """Corner severity from the strongest fold line, 0 when none was found."""
    if score <= BEND_MIN_SCORE:
        return 0.0
    return float(min(100.0, 100.0 * (score - BEND_MIN_SCORE) / (BEND_FULL_SCORE - BEND_MIN_SCORE)))


def measure_corners(ctx: dict, refs: dict, whitening: bool, fz: dict, damage_cache: dict,
                    model: dict) -> dict:
    items = {}
    clear = fz["clear"]

    for name, mask in fz["corner_zones"].items():
        condition = _corner_condition(ctx, mask, model, whitening, clear)
        valid = mask & clear
        area = int(valid.sum())
        if area < ZONE_MIN_VALID_PX:
            items[name] = {"id": name, "damage_pct": 0.0, "excess_pct": 0.0, "severity": 0.0,
                           **condition}
            continue
        a, b = fz["adjacent"][name]
        damage = damage_cache[a] | damage_cache[b]
        frac = float(damage[valid].sum()) / float(area)
        ref_hits = 0.0
        ref_area = 0.0
        for edge in (a, b):
            emask = fz["edge_mids"][edge] & clear
            ref_area += float(emask.sum())
            ref_hits += float((damage_cache[a] | damage_cache[b])[emask].sum())
        ref_frac = ref_hits / max(ref_area, 1.0)
        excess = max(0.0, frac - ref_frac)
        severity = 100.0 * (0.7 * excess + 0.3 * frac) / CORNER_AREA_FULL
        items[name] = {
            "id": name,
            "damage_pct": round(frac * 100.0, 3),
            "excess_pct": round(excess * 100.0, 3),
            "severity": round(min(100.0, severity), 3),
            **condition,
        }
    return items


def measure_corners_as_edges(ctx: dict, fz: dict, damage_cache: dict, model: dict) -> dict:
    """Measure TCG corners with the same local damage rule as an edge band."""
    items = {}
    clear = fz["clear"]
    for name, mask in fz["corner_zones"].items():
        condition = _corner_condition(ctx, mask, model, True, clear)
        valid = mask & clear
        area = int(valid.sum())
        a, b = fz["adjacent"][name]
        damage = damage_cache[a] | damage_cache[b]
        frac = float(damage[valid].sum()) / float(area) if area else 0.0
        cost = float(fz.get("corner_cost_area", {}).get(name, area)) or float(area or 1)
        items[name] = {
            "id": name,
            "damage_pct": round(frac * 100.0, 3),
            "excess_pct": round(frac * 100.0, 3),
            "severity": round(min(100.0, 100.0 * (frac * area) / (EDGE_AREA_FULL * cost)), 3),
            **condition,
        }
    return items


def _side_runs(damage: np.ndarray, name: str, strong: np.ndarray | None = None) -> np.ndarray:
    """Damage inside one edge zone that counts as wear along the side.

    A side runs across the top and bottom edges and down the left and right
    edges. Every cross-section of the edge band that holds damage is one
    deviation. A run shorter than EDGE_RUN_MIN is skipped as a cut fleck; a run
    of EDGE_RUN_MIN or more counts as wear. A shorter run still counts when it
    holds a strong deviation (see EDGE_STRONG_K).
    """
    sub = np.asarray(damage, dtype=bool)
    if not sub.any():
        return sub
    vertical = name in ("left", "right")
    axis = 1 if vertical else 0
    profile = sub.any(axis=axis)
    strong_profile = None if strong is None else (sub & np.asarray(strong, dtype=bool)).any(axis=axis)
    changes = np.diff(np.concatenate(([0], profile.astype(np.int8), [0])))
    keep = np.zeros_like(profile)
    for start, end in zip(np.flatnonzero(changes == 1), np.flatnonzero(changes == -1)):
        if end - start >= EDGE_RUN_MIN or (strong_profile is not None and strong_profile[start:end].any()):
            keep[start:end] = True
    if vertical:
        return sub & keep[:, None]
    return sub & keep[None, :]


def _drop_uniform_weak_side(
    ctx: dict, fz: dict, damage: np.ndarray, strong: np.ndarray
) -> np.ndarray:
    """Drop a weak deviation that runs without a break along a whole side.

    Every cross-section of the side holds the same small offset (below
    EDGE_STRONG_K times the threshold). The expected border colour is then one
    damage step wrong along that side, so this is a measure offset, not wear.
    Only the band present in every cross-section (the offset itself) is cleared,
    on the whole side, corners included, and the side scores 10. Strong pixels
    stay, and a weak run that stops part way sits in other rows or columns, so
    it still counts.
    """
    sub_all = np.asarray(damage, dtype=bool)
    strong = np.asarray(strong, dtype=bool)
    if not sub_all.any():
        return sub_all
    band = _band_mask(ctx, fz)
    lim = fz["limits"]
    x = np.arange(ctx["width"], dtype=np.int32)[None, :]
    y = np.arange(ctx["height"], dtype=np.int32)[:, None]
    sides = (
        ("left", band & (x < lim["left"])),
        ("right", band & (x >= lim["right"])),
        ("top", band & (y < lim["top"])),
        ("bottom", band & (y >= lim["bottom"])),
    )
    out = sub_all.copy()
    for name, side_all in sides:
        zone = fz["edge_zones"].get(name)
        if zone is None:
            continue
        sub = out & zone
        if not sub.any():
            continue
        vertical = name in ("left", "right")
        axis = 1 if vertical else 0
        zone_profile = zone.any(axis=axis)
        if not zone_profile.any() or not sub.any(axis=axis)[zone_profile].all():
            continue
        weak = sub & ~strong
        if float(weak.sum()) < EDGE_UNIFORM_WEAK_SHARE * float(sub.sum()):
            continue
        if vertical:
            # columns present in every cross-section down the side
            base = weak[zone_profile, :].all(axis=0)
            drop = base[None, :]
        else:
            # rows present in every cross-section across the side
            base = weak[:, zone_profile].all(axis=1)
            drop = base[:, None]
        if not base.any():
            continue
        out &= ~(side_all & ~strong & drop)
    return out


def _run_cover(mask: np.ndarray, sub: np.ndarray, run: int) -> np.ndarray:
    """Pixels of `sub` that sit in a run of `run` or more True values of `mask`
    along its columns."""
    cols = mask.shape[1]
    if cols < run:
        return np.zeros_like(sub)
    c = np.cumsum(mask.astype(np.int32), axis=1)
    before = np.zeros_like(c)
    before[:, run:] = c[:, :-run]
    full = ((c - before) == run).astype(np.int32)
    cs = np.zeros((mask.shape[0], cols + run + 1), np.int32)
    cs[:, 1:cols + 1] = np.cumsum(full, axis=1)
    cover = (cs[:, run:run + cols] - cs[:, :cols]) > 0
    return sub & cover


def _drop_light_bands(damage: np.ndarray, strong: np.ndarray, ctx: dict, fz: dict) -> np.ndarray:
    """Drop faint deviations that run along an edge as a continuous band.

    A weak deviation (below EDGE_STRONG_K times the damage threshold) is not
    clearly off the border colour: it could be the light. When it runs without
    a break for LIGHT_BAND_RUN px along an edge, it is read as lighting and
    cleared together with the faint pixels connected to it, so the corner ends
    of the band go too. A faint patch at a corner that is not part of such a
    band is still corner wear, and a strong deviation is never cleared.
    """
    out = np.asarray(damage, dtype=bool).copy()
    weak = out & ~np.asarray(strong, dtype=bool)
    if not weak.any():
        return out
    seeds = np.zeros_like(weak)
    for name, along in (("top", 1), ("bottom", 1), ("left", 0), ("right", 0)):
        zone = fz["edge_zones"].get(name)
        if zone is None:
            continue
        sub = np.moveaxis(weak & zone, along, 1)
        if not sub.any():
            continue
        covered = _run_cover(sub, sub, LIGHT_BAND_RUN)
        seeds |= np.moveaxis(covered, 1, along)
    if not seeds.any():
        return out
    labels, _stats = label_mask(weak)
    hit = np.unique(labels[seeds])
    hit = hit[hit > 0]
    if hit.size:
        out &= ~np.isin(labels, hit)
    return out


def measure_edges(ctx: dict, refs: dict, whitening: bool, fz: dict, damage_cache: dict,
                  pit_counts: dict | None = None, tip_masks: dict | None = None,
                  tip_counts: dict | None = None) -> dict:
    items = {}
    clear = fz["clear"]
    for name, mask in fz["edge_zones"].items():
        valid = mask & clear
        area = int(valid.sum())
        pits = int((pit_counts or {}).get(name, 0) or 0)
        tips = int((tip_counts or {}).get(name, 0) or 0)
        tip_points = _white_tip_deduction(tips)
        tip_mask = (tip_masks or {}).get(name)
        if area < ZONE_MIN_VALID_PX:
            items[name] = {"id": name, "damage_pct": 0.0, "severity": 0.0, "pits": pits,
                           "white_tips": tips, "tip_deduction": tip_points}
            continue
        damage = damage_cache[name]
        # White tip groups cost fixed grade points, not pixel-area severity.
        plain = damage if tip_mask is None else damage & ~tip_mask
        frac = float(plain[valid].sum()) / float(area)
        severity = 100.0 * frac / EDGE_AREA_FULL + PIT_SEVERITY * pits
        items[name] = {
            "id": name,
            "damage_pct": round(frac * 100.0, 3),
            "severity": round(min(100.0, severity), 3),
            "pits": pits,
            "white_tips": tips,
            "tip_deduction": tip_points,
        }
    return items


# ---------------------------------------------------------------------------
# surface
# ---------------------------------------------------------------------------

def _components(mask: np.ndarray, min_area: int, measure: np.ndarray | None = None):
    """Label the response mask and report true pixel areas."""
    if not mask.any():
        return [], None
    labels, stats = label_mask(mask)
    if not stats:
        return [], labels
    source = mask if measure is None else measure
    counts = np.bincount(labels[source], minlength=len(stats) + 1)
    out = []
    for st in stats:
        area = int(counts[st["label"]])
        if area < min_area:
            continue
        length = float(st["length"])
        out.append(
            {
                "label": int(st["label"]),
                "area": area,
                "x0": int(st["x0"]),
                "y0": int(st["y0"]),
                "x1": int(st["x1"]),
                "y1": int(st["y1"]),
                "length": length,
                "thickness": area / max(length, 1.0),
            }
        )
    return out, labels


def _union_box(boxes) -> list[int]:
    xs0 = [int(b[0]) for b in boxes]
    ys0 = [int(b[1]) for b in boxes]
    xs1 = [int(b[0]) + int(b[2]) for b in boxes]
    ys1 = [int(b[1]) + int(b[3]) for b in boxes]
    x0, y0 = min(xs0), min(ys0)
    x1, y1 = max(xs1), max(ys1)
    return [x0, y0, max(1, x1 - x0), max(1, y1 - y0)]


def _box_gap(a, b) -> float:
    """Gap between two boxes (0 when they touch)."""
    dx = max(0.0, max(a[0], b[0]) - min(a[0] + a[2], b[0] + b[2]))
    dy = max(0.0, max(a[1], b[1]) - min(a[1] + a[3], b[1] + b[3]))
    return float(np.hypot(dx, dy))


def _cluster_items(items, gap: float, max_span: float, box_of=lambda item: item):
    """Group items whose boxes are close, without letting a group sprawl.

    A seed that is already longer than max_span (a scratch across much of the
    card) may still take close neighbours, but it stops at 1.5 times its own
    span so a cluster cannot walk across the whole card. All close neighbours
    join in one pass per expansion, so a large dusting stays fast.
    """
    remaining = sorted(items, key=lambda item: int(box_of(item)[0]))
    groups = []
    while remaining:
        seed = remaining.pop(0)
        group = [seed]
        seed_box = box_of(seed)
        limit = max(max_span, 1.5 * max(seed_box[2], seed_box[3]))
        while True:
            union = _union_box([box_of(item) for item in group])
            neighbours = []
            right = union[0] + union[2] + gap
            for i, item in enumerate(remaining):
                box = box_of(item)
                if box[0] > right:
                    break
                d = _box_gap(union, box)
                if d > gap:
                    continue
                merged = _union_box([union, box])
                if max(merged[2], merged[3]) > limit:
                    continue
                neighbours.append((d, i))
            if not neighbours:
                break
            neighbours.sort(key=lambda pair: pair[0])
            chosen = set()
            for _, i in neighbours:
                merged = _union_box([union, box_of(remaining[i])])
                if max(merged[2], merged[3]) > limit:
                    continue
                chosen.add(i)
                group.append(remaining[i])
                union = merged
            if not chosen:
                break
            remaining = [item for i, item in enumerate(remaining) if i not in chosen]
        groups.append(group)
    return groups


def _pad_box(box, pad: int, width: int, height: int) -> list[int]:
    x0 = max(0, int(box[0]) - pad)
    y0 = max(0, int(box[1]) - pad)
    x1 = min(width, int(box[0]) + int(box[2]) + pad)
    y1 = min(height, int(box[1]) + int(box[3]) + pad)
    return [x0, y0, max(1, x1 - x0), max(1, y1 - y0)]


def _printed_area(ctx: dict, frame: dict) -> np.ndarray:
    """The printed area inside the inner frame, minus its own hard edge.

    The outer border is not part of this. Print sits on the border - team
    banners, a pennant, a colour block - and every one of those is a hard edge,
    a colour field and a texture that the surface detector has to keep rejecting.
    The border is there to show the edge and the corners, so that is all it is
    used for. Wear on the picture side starts FRAME_EXCLUDE (5) px inside the
    guide line: past that point it is surface wear, not edge or corner wear.
    """
    w = ctx["width"]
    h = ctx["height"]
    x = np.arange(w, dtype=np.int32)[None, :]
    y = np.arange(h, dtype=np.int32)[:, None]
    left, right, top, bottom = _frame_lines(ctx, frame)
    # The border stage only measures a band along each card edge. When a frame
    # line sits far deeper than that band (a border detector landing on print),
    # the strip between the band and the line belongs to no stage and damage
    # there is never measured. Surface starts at the inner edge of the border
    # band on that side, so the whole card is covered by one stage or the other.
    inner = float(FRINGE + ctx["edge_band"])
    deep = inner + SURFACE_COVER_GAP
    if left > deep:
        left = inner
    if (w - 1) - right > deep:
        right = (w - 1) - inner
    if top > deep:
        top = inner
    if (h - 1) - bottom > deep:
        bottom = (h - 1) - inner
    return (
        (x >= left + FRAME_EXCLUDE)
        & (x <= right - FRAME_EXCLUDE)
        & (y >= top + FRAME_EXCLUDE)
        & (y <= bottom - FRAME_EXCLUDE)
    )


def _guide_band_sides(ctx: dict, frame: dict) -> list[tuple]:
    """Inner guide strips (line + guard to wear depth) as integer slices per side."""
    w = ctx["width"]
    h = ctx["height"]
    left, right, top, bottom = _frame_lines(ctx, frame)
    depth = float(ctx.get("wear_depth", EDGE_WEAR_BAND))
    lo = float(FRAME_EXCLUDE)

    def span(a: int, b: int, limit: int) -> tuple[int, int]:
        return max(0, min(a, limit)), max(0, min(b, limit))

    y0, y1 = span(int(np.ceil(top + lo)), int(np.floor(bottom - lo)) + 1, h)
    x0, x1 = span(int(np.ceil(left + lo)), int(np.floor(right - lo)) + 1, w)
    l0, l1 = span(int(np.ceil(left + lo)), int(np.floor(left + lo + depth)) + 1, w)
    r0, r1 = span(int(np.ceil(right - lo - depth)), int(np.floor(right - lo)) + 1, w)
    t0, t1 = span(int(np.ceil(top + lo)), int(np.floor(top + lo + depth)) + 1, h)
    b0, b1 = span(int(np.ceil(bottom - lo - depth)), int(np.floor(bottom - lo)) + 1, h)
    return [
        ("left", "v", l0, l1, y0, y1),
        ("right", "v", r0, r1, y0, y1),
        ("top", "h", t0, t1, x0, x1),
        ("bottom", "h", b0, b1, x0, x1),
    ]


def _guide_edges(sides: list[tuple]) -> tuple[int, int, int, int]:
    """Outer integer edges (left, right, top, bottom) of the four guide bands."""
    by_side = {side: (a0, a1) for side, _orient, a0, a1, _s0, _s1 in sides}
    return (by_side["left"][0], by_side["right"][1] - 1,
            by_side["top"][0], by_side["bottom"][1] - 1)


def _scuff_mask(ctx: dict, sides: list[tuple], usable: np.ndarray) -> np.ndarray:
    """Residual pixels of the guide bands against chunked local ground colours."""
    h, w = ctx["height"], ctx["width"]
    rgb = ctx["rgb"]
    mask = np.zeros((h, w), dtype=bool)
    for side, orient, a0, a1, s0, s1 in sides:
        if a1 <= a0 or s1 <= s0:
            continue
        depth = a1 - a0
        reach = max(SCUFF_WINDOW_MIN, depth + SCUFF_WINDOW_PAD)
        start = s0
        while start < s1:
            end = min(start + SCUFF_CHUNK, s1)
            if end - start >= SCUFF_MIN_SPAN:
                if orient == "v":
                    band = (slice(start, end), slice(a0, a1))
                    if side == "left":
                        ground = (slice(start, end), slice(a0, min(w, a0 + reach)))
                    else:
                        ground = (slice(start, end), slice(max(0, a1 - reach), a1))
                else:
                    band = (slice(a0, a1), slice(start, end))
                    if side == "top":
                        ground = (slice(a0, min(h, a0 + reach)), slice(start, end))
                    else:
                        ground = (slice(max(0, a1 - reach), a1), slice(start, end))
                gvalid = usable[ground]
                if int(gvalid.sum()) >= SCUFF_MIN_GROUND:
                    base = np.median(rgb[ground][gvalid], axis=0)
                    res = np.sqrt(((rgb[band] - base) ** 2).sum(axis=2))
                    bvalid = usable[band]
                    sigma = robust_sigma(res, bvalid)
                    thr = max(DAMAGE_FLOOR, DAMAGE_SIGMA_K * sigma)
                    mask[band] |= (res > thr) & bvalid
            start += SCUFF_STEP
    return mask


def _scuff_border_print(c: dict, edges: tuple[int, int, int, int]) -> bool:
    """True when a guide-line-touching patch is a long strip of printed border."""
    x0, y0, x1, y1 = c["x0"], c["y0"], c["x1"], c["y1"]
    bw, bh = x1 - x0 + 1, y1 - y0 + 1
    edge_l, edge_r, edge_t, edge_b = edges
    touch_lr = x0 <= edge_l or x1 >= edge_r
    touch_tb = y0 <= edge_t or y1 >= edge_b
    if touch_lr and bh >= 3 * bw and bh > SCUFF_BOUNDARY_STRIP:
        return True
    if touch_tb and bw >= 3 * bh and bw > SCUFF_BOUNDARY_STRIP:
        return True
    return False


def _ring_values(arr: np.ndarray, c: dict, radius: int,
                 valid: np.ndarray | None = None) -> np.ndarray:
    """Pixels of the ground in a ring around a blob, the blob itself left out."""
    h, w = arr.shape[:2]
    y0 = max(c["y0"] - radius, 0)
    y1 = min(c["y1"] + radius, h - 1)
    x0 = max(c["x0"] - radius, 0)
    x1 = min(c["x1"] + radius, w - 1)
    patch = arr[y0:y1 + 1, x0:x1 + 1]
    ring = np.ones(patch.shape[:2], dtype=bool)
    ring[c["y0"] - y0: c["y1"] - y0 + 1, c["x0"] - x0: c["x1"] - x0 + 1] = False
    if valid is not None:
        ring &= valid[y0:y1 + 1, x0:x1 + 1]
    return patch[ring]


def _scuff_ground_gap(rgb: np.ndarray, c: dict, labels: np.ndarray,
                      valid: np.ndarray) -> tuple[float, float]:
    """Distance of a blob from its ring ground, and the colour spread of that ground."""
    ring = _ring_values(rgb, c, SCUFF_RING, valid)
    window = (slice(c["y0"], c["y1"] + 1), slice(c["x0"], c["x1"] + 1))
    cols = rgb[window][labels[window] == c["label"]]
    if ring.shape[0] < 40 or cols.shape[0] == 0:
        return 0.0, 0.0
    ground = np.median(ring, axis=0).astype(np.float32)
    gap = float(np.median(np.sqrt(((cols - ground) ** 2).sum(axis=1))))
    spread = float(np.sqrt(((ring - ground) ** 2).sum(axis=1).mean()))
    return gap, spread


def _scuff_candidates(ctx: dict, frame: dict, usable: np.ndarray, valid_area: float,
                      blocked: np.ndarray) -> tuple[list[dict], float]:
    """Wear patches inside the guide lines: surface wear, not edge or corner wear."""
    rgb = ctx["rgb"]
    lum = ctx["lum"]
    sides = _guide_band_sides(ctx, frame)
    mask = _scuff_mask(ctx, sides, usable) & ~blocked
    parts, labels = _components(mask, SCUFF_MIN_AREA)
    edges = _guide_edges(sides)
    # A near-edge guide line (almost no border) keeps its whole band. On a
    # normal border, long strips that touch the line are printed border.
    wide_border = float(ctx.get("wear_depth", 0.0)) > SCUFF_BORDER_DEPTH
    foil = ctx.get("foil")
    marks: list[dict] = []
    total_area = 0.0
    for c in parts:
        x0, y0, x1, y1 = c["x0"], c["y0"], c["x1"], c["y1"]
        bw, bh = x1 - x0 + 1, y1 - y0 + 1
        if min(bw, bh) < SCUFF_MIN_SIDE:
            continue
        if c["area"] / float(bw * bh) < SCUFF_MIN_FILL:
            continue
        if labels is None:
            continue
        if wide_border and _scuff_border_print(c, edges):
            continue
        if _flat_around(lum, c, SCUFF_RING, usable) > SCUFF_RING_STD:
            continue
        if _flat_around(lum, c, SCUFF_WIDE_RING, usable) > SCUFF_WIDE_STD:
            continue
        # Print keeps the colour of the ground next to it. A mark that matches
        # its own ring, or that sits inside the ring's colour noise, is a print
        # shape, not wear, however far the chunk ground of the band sits from it.
        gap, spread = _scuff_ground_gap(rgb, c, labels, usable)
        if gap <= max(SCUFF_GROUND_DIST, SCUFF_GROUND_K * spread):
            continue
        window = (slice(y0, y1 + 1), slice(x0, x1 + 1))
        if (
            min(bw, bh) > SCUFF_FOIL_SIDE
            and foil is not None
            and float(foil[window].mean()) > SCUFF_FOIL_MAX
        ):
            continue
        area = int(c["area"])
        share = area / valid_area
        total_area += float(area)
        marks.append({
            "box": [int(x0), int(y0), int(bw), int(bh)],
            "kind": "scuff",
            "colour": False,
            "length": 0.0,
            "thickness": round(float(c["thickness"]), 1),
            "area": area,
            "area_pct": round(share * 100.0, 4),
            "severity": round(100.0 * share / SCUFF_AREA_FULL, 3),
        })
    return marks, total_area


def _hue_sat(a: np.ndarray):
    """Hue (degrees) and saturation (0-1) of a float RGB image."""
    r, g, b = a[..., 0], a[..., 1], a[..., 2]
    mx = a.max(axis=2)
    mn = a.min(axis=2)
    sat = np.where(mx > 1.0, (mx - mn) / np.maximum(mx, 1.0), 0.0)
    hue = (np.degrees(np.arctan2(np.sqrt(3.0) * (g - b), 2.0 * r - g - b)) + 360.0) % 360.0
    return hue, sat


def _ink_palette(soft: np.ndarray, flat: np.ndarray, valid: np.ndarray) -> list[tuple[np.ndarray, bool]]:
    """Reference flat ink colours, strongest first, with a soft-wash flag."""
    ink_px = valid & flat & (_hue_sat(soft)[1] >= FADE_INK_MIN_SAT)
    vals = soft[ink_px]
    if vals.shape[0] < FADE_INK_MIN_AREA:
        return []
    q = np.clip(vals, 0, 255).astype(np.int32) // 32
    keys = q[:, 0] * 64 + q[:, 1] * 8 + q[:, 2]
    counts = np.bincount(keys, minlength=512)
    floor = max(FADE_INK_MIN_AREA, int(0.15 * len(vals)))
    order = np.argsort(counts)[::-1]
    inks: list[tuple[np.ndarray, bool]] = []
    for key in order:
        if counts[key] < floor:
            break
        med = np.median(vals[keys == key], axis=0).astype(np.float32)
        if all(float(np.sqrt(((med - i) ** 2).sum())) > FADE_INK_GAP for i, _soft in inks):
            inks.append((med, False))
        if len(inks) >= FADE_INKS_MAX:
            break
    # A heavily washed ink can be the most common flat colour on the card. Its
    # full-strength ink is then the most common darker, more saturated flat
    # colour of the same hue, and that is the reference the wash is read against.
    for med, _soft in list(inks):
        if len(inks) >= FADE_INKS_MAX:
            break
        med_h, med_s = _hue_sat(med.reshape(1, 1, 3))
        for key in order:
            if counts[key] < FADE_INK_MIN_AREA:
                break
            cand = np.median(vals[keys == key], axis=0).astype(np.float32)
            if any(float(np.sqrt(((cand - i) ** 2).sum())) <= FADE_INK_GAP for i, _soft in inks):
                continue
            cand_h, cand_s = _hue_sat(cand.reshape(1, 1, 3))
            dh = abs((float(cand_h[0, 0]) - float(med_h[0, 0]) + 180.0) % 360.0 - 180.0)
            if dh <= FADE_WASHED_HUE_TOL and float(cand_s[0, 0]) > float(med_s[0, 0]) + 0.05:
                inks.append((cand, True))
                break
    return inks


def _fade_candidates(ctx: dict, valid: np.ndarray, valid_area: float) -> tuple[list[dict], float]:
    """Rubbed or faded print: a large smooth area of one ink washed out to paper.

    Ink that lost density keeps the hue of the full ink but is much lighter and
    much less saturated, drifting toward the paper. Art, print and small tint
    patches do not make one large flat area of that washed colour, so a patch
    has to be big to count as faded print.
    """
    flat, soft = _colour_flat_mask(ctx["rgb"], valid)
    hue, sat = _hue_sat(soft)
    lum = luminance(soft)
    pale = np.zeros(flat.shape, dtype=bool)
    near = np.zeros(flat.shape, dtype=bool)
    printed = np.zeros(flat.shape, dtype=bool)
    gx = np.zeros_like(soft)
    gx[:, 1:-1] = (soft[:, 2:] - soft[:, :-2]) * 0.5
    gy = np.zeros_like(soft)
    gy[1:-1, :] = (soft[2:, :] - soft[:-2, :]) * 0.5
    grad = np.sqrt((gx * gx).sum(axis=2) + (gy * gy).sum(axis=2))
    for ink, soft_wash in _ink_palette(soft, flat, valid):
        ink_h, ink_s = _hue_sat(ink.reshape(1, 1, 3))
        ink_lum = float(luminance(ink.reshape(1, 1, 3))[0, 0])
        dh = np.abs((hue - float(ink_h[0, 0]) + 180.0) % 360.0 - 180.0)
        hue_tol = FADE_WASHED_HUE_TOL if soft_wash else FADE_HUE_TOL
        sat_ratio = FADE_WASHED_SAT_RATIO if soft_wash else FADE_SAT_RATIO
        lum_step = FADE_WASHED_LUM_STEP if soft_wash else FADE_LUM_STEP
        washed = (
            flat
            & (dh <= hue_tol)
            & (sat >= FADE_SAT_LOW)
            & (sat <= sat_ratio * float(ink_s[0, 0]))
            & (lum >= ink_lum + lum_step)
        )
        # A washed patch belongs to the same printed field as ink that is still
        # full. A lighter block printed as its own colour (a tint band, a second
        # design tone) does not touch full ink of that colour and is not counted.
        full = (
            flat
            & (dh <= FADE_FULL_HUE)
            & (sat >= FADE_FULL_SAT * float(ink_s[0, 0]))
        )
        if not full.any():
            continue
        pale |= washed
        near |= dilate(full, FADE_TOUCH_PX)
        # A pale printed colour field that meets full ink of the same hue across
        # a crisp print edge is design, not ink that lost density. A wash fades
        # into the full ink across a soft edge.
        band = (dilate(full, FADE_PRINT_EDGE_PX)
                & dilate(washed, FADE_PRINT_EDGE_PX) & ~(full & washed))
        edge = grad[band]
        if (edge.size >= FADE_PRINT_EDGE_MIN
                and float(np.median(edge)) >= FADE_PRINT_EDGE_GRAD):
            printed |= dilate(full, 2 * FADE_PRINT_EDGE_PX) & washed
    marks: list[dict] = []
    total_area = 0.0
    parts, labels = _components(pale, FADE_MIN_AREA)
    for c in parts:
        bw, bh = c["x1"] - c["x0"] + 1, c["y1"] - c["y0"] + 1
        if min(bw, bh) < FADE_MIN_SIDE:
            continue
        if c["area"] / float(bw * bh) < FADE_MIN_FILL:
            continue
        if labels is None or not ((labels == c["label"]) & near).any():
            continue
        if ((labels == c["label"]) & printed).any():
            continue
        area = int(c["area"])
        share = area / valid_area
        total_area += float(area)
        marks.append({
            "box": [int(c["x0"]), int(c["y0"]), int(bw), int(bh)],
            "kind": "fade",
            "colour": False,
            "length": float(max(bw, bh)),
            "thickness": 0.0,
            "area": area,
            "area_pct": round(share * 100.0, 4),
            "severity": round(100.0 * share / FADE_AREA_FULL, 3),
        })
    return marks, total_area


def _median3(arr: np.ndarray) -> np.ndarray:
    """3x3 median: a one-pixel speck disappears, an edge does not."""
    padded = np.pad(arr, 1, mode="edge")
    h, w = arr.shape
    stack = [padded[dy:dy + h, dx:dx + w] for dy in range(3) for dx in range(3)]
    return np.median(np.stack(stack), axis=0)


def _flat_around(lum: np.ndarray, c: dict, radius: int, valid: np.ndarray | None = None) -> float:
    """Std of the ground in a ring around a blob, the blob itself left out."""
    vals = _ring_values(lum, c, radius, valid)
    if vals.shape[0] < 40:
        return 999.0
    return float(vals.std())


def _scratch_candidates(pair_mask: np.ndarray, hi: np.ndarray, lo: np.ndarray, valid_area: float,
                        lum: np.ndarray, w: int, h: int):
    """Scratch marks from relief pairs: (scratches, marks, area)."""
    scratches, marks = [], []
    scratch_area = 0.0
    max_piece = SCRATCH_MAX_PIECE_FRAC * valid_area
    pair_parts, _ = _components(pair_mask, SURFACE_PAIR_MIN_AREA)
    for c in pair_parts:
        # A component touching the rectified edge is warp fringe, not a defect.
        if c["x0"] < FRINGE or c["y0"] < FRINGE or c["x1"] > w - 1 - FRINGE or c["y1"] > h - 1 - FRINGE:
            continue
        window = (slice(c["y0"], c["y1"] + 1), slice(c["x0"], c["x1"] + 1))
        n_hi, n_lo = int(hi[window].sum()), int(lo[window].sum())
        if max(n_hi, n_lo) == 0 or min(n_hi, n_lo) / float(max(n_hi, n_lo)) < SCRATCH_PAIR_MIN:
            continue
        length, thickness = c["length"], c["thickness"]
        bw, bh = c["x1"] - c["x0"] + 1, c["y1"] - c["y0"] + 1
        fill = c["area"] / float(bw * bh)
        if not (
            length >= SCRATCH_MIN_LENGTH
            and thickness <= SCRATCH_MAX_THICKNESS
            and length / max(thickness, 1e-3) >= SCRATCH_ASPECT
            and fill <= SCRATCH_MAX_FILL
        ):
            continue
        ring = _ring_values(lum, c, SCRATCH_GROUND_RING_PX)
        if ring.shape[0] < 40 or float(ring.std()) > SCRATCH_GROUND:
            continue
        # A scratch is a pair of thin lines on the ground. A filled patch whose
        # own outline makes the relief pair splits its box median from ground.
        patch = lum[c["y0"]:c["y1"] + 1, c["x0"]:c["x1"] + 1]
        if abs(float(np.median(patch)) - float(np.median(ring))) > DAMAGE_FLOOR:
            continue
        scratches.append(c)
        piece = float(min(length * min(thickness, SCRATCH_DEPTH_CAP), max_piece))
        scratch_area += piece
        marks.append({
            "box": [c["x0"], c["y0"], bw, bh],
            "kind": "scratch",
            "colour": False,
            "length": round(float(length), 1),
            "thickness": round(float(thickness), 1),
            "area": int(c["area"]),
            "severity": round(100.0 * (piece / valid_area) / SCRATCH_AREA_FULL, 3),
        })
    return scratches, marks, scratch_area


def _speck_candidates(speck_mask: np.ndarray, flat: np.ndarray, fine: np.ndarray):
    """Count print specks and collect their boxes."""
    specks = 0
    spot_boxes = []
    parts, _ = _components(speck_mask, 1)
    for c in parts:
        if c["area"] > SNOW_MAX_PX:
            continue
        if max(c["x1"] - c["x0"], c["y1"] - c["y0"]) > SNOW_MAX_EXTENT:
            continue
        near = flat[max(c["y0"] - 1, 0): c["y1"] + 2, max(c["x0"] - 1, 0): c["x1"] + 2]
        if near.size == 0 or float(near.mean()) < SPECK_FLAT_MIN_SHARE:
            continue
        if _flat_around(fine, c, SNOW_RING) > SNOW_TEXTURE:
            continue
        specks += 1
        spot_boxes.append([
            int(c["x0"]), int(c["y0"]),
            int(c["x1"] - c["x0"] + 1), int(c["y1"] - c["y0"] + 1),
        ])
    return specks, spot_boxes


def _spot_groups(spot_boxes: list[list[int]]) -> list[dict]:
    """Cluster close specks into spot groups, worst first, capped for the stage."""
    groups = [
        {"box": _union_box(group), "count": len(group)}
        for group in _cluster_items(spot_boxes, SPOT_GROUP_GAP, SPOT_GROUP_SPAN)
        if len(group) >= SPOT_GROUP_MIN_COUNT
    ]
    groups.sort(key=lambda g: (-g["count"], g["box"][1], g["box"][0]))
    return groups[:SPOT_GROUP_LIMIT]


def _fish_eye_candidates(lum: np.ndarray, valid: np.ndarray, valid_area: float,
                         w: int, h: int) -> tuple[list[dict], float]:
    """Fish eye print defects: a small dark round core inside a light halo."""
    smooth = box_blur(lum, 1)
    base = box_blur(smooth, FISH_EYE_BG_R)
    dark = ((base - smooth) > FISH_EYE_DROP) & valid
    parts, labels = _components(dark, FISH_EYE_CORE_MIN)
    marks: list[dict] = []
    total_area = 0.0
    for c in parts:
        if labels is None or c["area"] > FISH_EYE_CORE_MAX:
            continue
        bw, bh = c["x1"] - c["x0"] + 1, c["y1"] - c["y0"] + 1
        if max(bw, bh) > FISH_EYE_CORE_ASPECT * min(bw, bh):
            continue
        if c["area"] < FISH_EYE_CORE_FILL * bw * bh:
            continue
        radius = float(np.sqrt(c["area"] / np.pi))
        win = labels[c["y0"]:c["y1"] + 1, c["x0"]:c["x1"] + 1] == c["label"]
        yy, xx = np.nonzero(win)
        if yy.size == 0:
            continue
        cy = c["y0"] + float(yy.mean())
        cx = c["x0"] + float(xx.mean())
        outer = radius + FISH_EYE_HALO_R
        reach = outer + FISH_EYE_GROUND_W + 2.0
        y0 = max(0, int(np.floor(cy - reach)))
        y1 = min(h, int(np.ceil(cy + reach)) + 1)
        x0 = max(0, int(np.floor(cx - reach)))
        x1 = min(w, int(np.ceil(cx + reach)) + 1)
        if y1 <= y0 or x1 <= x0:
            continue
        gy, gx = np.mgrid[y0:y1, x0:x1]
        dist = np.hypot(gx - cx, gy - cy)
        local_valid = valid[y0:y1, x0:x1]
        soft = smooth[y0:y1, x0:x1]
        halo_sel = ((dist >= radius + 0.5) & (dist <= radius + FISH_EYE_HALO_NEAR)
                    & local_valid)
        ground_sel = (dist >= outer + 2.0) & (dist <= reach) & local_valid
        core_pix = lum[c["y0"]:c["y1"] + 1, c["x0"]:c["x1"] + 1][win]
        if int(halo_sel.sum()) < 20 or int(ground_sel.sum()) < 40:
            continue
        core_lum = float(np.median(core_pix))
        halo_vals = soft[halo_sel]
        ground_vals = soft[ground_sel]
        ground_lum = float(np.median(ground_vals))
        if float(ground_vals.std()) > FISH_EYE_GROUND_STD:
            continue
        halo_lum = float(np.percentile(halo_vals, 80))
        if halo_lum - ground_lum < FISH_EYE_HALO_RISE:
            continue
        light = float((halo_vals > ground_lum + 0.5 * FISH_EYE_HALO_RISE).mean())
        if light < FISH_EYE_HALO_SHARE:
            continue
        if halo_lum - core_lum < FISH_EYE_CORE_GAP:
            continue
        bx0 = max(0, int(round(cx - outer)))
        by0 = max(0, int(round(cy - outer)))
        bx1 = min(w - 1, int(round(cx + outer)))
        by1 = min(h - 1, int(round(cy + outer)))
        mark_w, mark_h = bx1 - bx0 + 1, by1 - by0 + 1
        footprint = int(round(np.pi * outer * outer))
        share = footprint / valid_area
        total_area += float(footprint)
        marks.append({
            "box": [bx0, by0, mark_w, mark_h],
            "kind": "fish_eye",
            "colour": False,
            "length": round(float(max(mark_w, mark_h)), 1),
            "thickness": round(2.0 * radius, 1),
            "area": footprint,
            "area_pct": round(share * 100.0, 4),
            "severity": round(FISH_EYE_SEVERITY, 3),
        })
    return marks, total_area


def measure_surface(ctx: dict, frame: dict) -> dict:
    """Score scratches, surface wear, fish eyes and print specks inside the frame."""
    h, w = ctx["height"], ctx["width"]
    lum = ctx["lum"]
    valid = _printed_area(ctx, frame) & ~ctx["protect"]
    valid_area = float(max(valid.sum(), 1))

    # Relief: a scratch throws light one way and shadow the other; flat ink does not.
    sharp = lum - box_blur(lum, SURFACE_RELIEF_R)
    sigma_sharp = robust_sigma(np.abs(sharp), valid)
    t_sharp = max(SURFACE_RELIEF_MIN, SURFACE_RELIEF_K * sigma_sharp)
    hi, lo = sharp > t_sharp, sharp < -t_sharp
    pair_mask = (hi | lo) & valid

    # Specks are judged against the print ground: a 3x3 median removes a speck
    # and keeps edges, and a speck must sit on quiet print.
    med = _median3(lum)
    fine = lum - med
    sigma_fine = robust_sigma(fine, valid)
    speck_mask = (fine > max(SNOW_STEP, SNOW_SIGMA_K * sigma_fine)) & valid
    med_mean = box_blur(med, SURFACE_RELIEF_R)
    med_var = np.maximum(box_blur(med * med, SURFACE_RELIEF_R) - med_mean * med_mean, 0.0)
    flat = (np.sqrt(med_var) <= SMOOTH_STD) & valid

    scratches, marks, scratch_area = _scratch_candidates(pair_mask, hi, lo, valid_area, lum, w, h)
    specks, spot_boxes = _speck_candidates(speck_mask, flat, fine)
    spot_groups = _spot_groups(spot_boxes)
    # One printed-area mask with the operator's excluded pixels removed, for
    # both the fish eye finder and the scuff finder.
    usable = _printed_area(ctx, frame)
    extra = ctx.get("exclude")
    if extra is not None:
        usable &= ~np.asarray(extra, dtype=bool)
    # A fish eye's light halo can look like a hue break, so foil and glare
    # protection stay out of this finder; its round core and quiet ground do
    # the rejecting instead.
    fish_eyes, fish_area = _fish_eye_candidates(lum, usable, valid_area, w, h)
    blocked = np.zeros((h, w), dtype=bool)
    for mark in marks + fish_eyes:
        bx, by, bw, bh = _pad_box(mark["box"], 2, w, h)
        blocked[by:by + bh, bx:bx + bw] = True
    scuffs, scuff_area = _scuff_candidates(ctx, frame, usable, valid_area, blocked)
    fades, fade_area = _fade_candidates(ctx, valid, valid_area)
    marks = marks + scuffs + fish_eyes + fades
    snow_rate = specks / (valid_area / 10000.0)
    snow_severity = SNOW_WEIGHT * float(np.clip((snow_rate - SNOW_DEAD) / SNOW_PER_10K, 0.0, 1.0))
    scuff_severity = 100.0 * (scuff_area / valid_area) / SCUFF_AREA_FULL
    fade_severity = 100.0 * (fade_area / valid_area) / FADE_AREA_FULL
    fish_severity = FISH_EYE_SEVERITY * len(fish_eyes)
    severity = (100.0 * (scratch_area / valid_area) / SCRATCH_AREA_FULL
                + snow_severity + scuff_severity + fade_severity + fish_severity)
    return {
        "severity": round(min(100.0, severity), 3),
        "snow_severity": round(snow_severity, 3),
        "area_pct": round((scratch_area + scuff_area + fish_area + fade_area) / valid_area * 100.0, 4),
        "count": len(scratches) + len(scuffs) + len(fish_eyes) + len(fades),
        "specks": specks,
        "defects": marks,
        "spot_groups": spot_groups,
        "counts": {"scratch": len(scratches), "spot": specks, "crease": 0,
                   "scuff": len(scuffs), "fade": len(fades), "fish_eye": len(fish_eyes)},
        "colour_break": 0,
        "noise_sigma": round(float(sigma_fine), 2),
        "graded_mag": SURFACE_GRADE_MAG,
        "mm_per_px": round(GRADE_MM_PER_PX, 3),
    }


CORNER_FINDING_NAMES = {"tl": "top-left", "tr": "top-right", "bl": "bottom-left", "br": "bottom-right"}
EDGE_FINDING_NAMES = {"top": "top", "bottom": "bottom", "left": "left", "right": "right"}
BEND_FINDING_SEV = FINDING_BEND_MIN_SEV


def _border_finding_candidates(kind: str, zones: dict, metrics: dict, names: dict,
                               damage: np.ndarray) -> list[dict]:
    """Wear candidates from the measured damage mask of edges or corners."""
    out = []
    for name, mask in zones.items():
        item = metrics.get(name) or {}
        sev = float(item.get("severity", 0.0) or 0.0)
        dmg = float(item.get("damage_pct", 0.0) or 0.0)
        sub = damage & mask
        stats = []
        if sub.any():
            _, stats = label_mask(sub)
            stats = [st for st in stats if st["area"] >= FINDING_MIN_COMPONENT]
        if not stats:
            if kind == "corner" and sev > BEND_FINDING_SEV and (
                item.get("bend_lowered") or float(item.get("bend_score", 0.0) or 0.0) >= BEND_MIN_SCORE
            ):
                ys, xs = np.nonzero(mask)
                if xs.size:
                    box = [int(xs.min()), int(ys.min()),
                           int(xs.max() - xs.min() + 1), int(ys.max() - ys.min() + 1)]
                    out.append({
                        "box": box, "kind": "corner", "category": "bend",
                        "label": "%s corner bend" % names[name].title(),
                        "detail": "fold or crease", "score": sev,
                        "count": 1, "grouped": False, "locked": True,
                    })
            continue
        boxes = [[int(st["x0"]), int(st["y0"]), int(st["width"]), int(st["height"])] for st in stats]
        areas = {tuple(b): int(st["area"]) for b, st in zip(boxes, stats)}
        total_area = float(sum(st["area"] for st in stats)) or 1.0
        tips = int(item.get("white_tips", 0) or 0)
        zone_score = sev if sev > 0.0 else min(100.0, dmg * FINDING_DMG_SCALE)
        if zone_score <= 0.0 and tips > 0:
            zone_score = min(100.0, 8.0 * tips)
        for group in _cluster_items(boxes, FINDING_MERGE_GAP, FINDING_GROUP_SPAN):
            group_area = float(sum(areas.get(tuple(b), 1) for b in group))
            score = zone_score * ((group_area / total_area) ** 0.5)
            label = "%s %s wear" % (names[name].title(), kind)
            if len(group) > 1:
                detail = "%d marks in one area" % len(group)
                if dmg > 0.0:
                    detail += " · %.2f%% wear" % dmg
            else:
                detail = "%.2f%% wear" % dmg if dmg > 0.0 else ""
            if tips > 0:
                detail = (detail + " · %d white tips" % tips) if detail else "%d white tips" % tips
            out.append({
                "box": _union_box(group), "kind": kind, "category": "%s:%s" % (kind, name),
                "label": label, "detail": detail, "score": score,
                "count": len(group), "grouped": len(group) > 1, "locked": True,
            })
    return out


def _surface_finding_candidates(surface: dict) -> list[dict]:
    """Finding candidates from surface marks (scratches, wear, fish eyes, specks)."""
    out = []
    for mark in surface.get("defects") or []:
        box = mark.get("box")
        if not isinstance(box, (list, tuple)) or len(box) != 4:
            continue
        kind = mark.get("kind") or "scratch"
        length = float(mark.get("length", 0.0) or 0.0)
        score = float(mark.get("severity", 0.0) or 0.0)
        if score <= 0.0:
            score = min(40.0, length / 8.0)
        title = {"crease": "Crease", "scuff": "Surface wear",
                 "fade": "Faded print", "fish_eye": "Fish eye"}.get(kind, "Scratch")
        if kind == "fish_eye":
            detail = "print defect · %.0f px across" % length if length > 0.0 else "print defect"
        elif kind in ("scuff", "fade"):
            detail = "%.2f%% of printed area" % float(mark.get("area_pct", 0.0) or 0.0)
        else:
            detail = "%.0f px" % length if length > 0.0 else ""
        out.append({
            "box": [int(v) for v in box], "kind": kind, "category": "surface:%s" % kind,
            "label": title, "detail": detail,
            "score": score, "count": 1, "grouped": False, "locked": False,
        })
    for group in surface.get("spot_groups") or []:
        box = group.get("box")
        count = int(group.get("count", 0) or 0)
        if not isinstance(box, (list, tuple)) or len(box) != 4 or count < SPOT_GROUP_MIN_COUNT:
            continue
        specks = max(int(surface.get("specks", 0) or 0), count)
        snow_sev = float(surface.get("snow_severity", 0.0) or 0.0)
        score = snow_sev * ((count / float(specks)) ** 0.5)
        out.append({
            "box": [int(v) for v in box], "kind": "spot", "category": "surface:spot",
            "label": "Spots", "detail": "%d spots in one area" % count,
            "score": score, "count": count, "grouped": True, "locked": True,
        })
    return out


def _group_moderate_findings(candidates: list[dict]) -> list[dict]:
    """Keep severe marks apart; group close moderate surface marks."""
    out: list[dict] = []
    surface_moderate: dict[str, list[dict]] = {}
    for candidate in candidates:
        if candidate["locked"] or candidate["score"] >= FINDING_MODERATE:
            out.append(candidate)
        else:
            surface_moderate.setdefault(candidate["category"], []).append(candidate)
    for items in surface_moderate.values():
        for group in _cluster_items(items, FINDING_MERGE_GAP, FINDING_GROUP_SPAN,
                                    lambda c: c["box"]):
            if len(group) == 1:
                out.append(group[0])
                continue
            score = sum(c["score"] for c in group)
            kinds = {c["kind"] for c in group}
            if kinds == {"scratch"}:
                label = "Scratches in one area"
            elif kinds == {"fish_eye"}:
                label = "Fish eyes in one area"
            else:
                label = "Surface marks in one area"
            out.append({
                "box": _union_box([c["box"] for c in group]),
                "kind": group[0]["kind"],
                "category": group[0]["category"],
                "label": label,
                "detail": "%d close marks" % len(group),
                "score": min(100.0, score),
                "count": sum(int(c.get("count", 1)) for c in group),
                "grouped": True,
            })
    return out


def _wear_findings(damage: np.ndarray, corners: dict, edges: dict, surface: dict,
                   fz: dict, width: int, height: int) -> list[dict]:
    """The worst wear marks in rectified pixels, with close moderate ones grouped."""
    candidates = _border_finding_candidates(
        "corner", fz.get("corner_zones", {}), corners, CORNER_FINDING_NAMES, damage
    )
    candidates += _border_finding_candidates(
        "edge", fz.get("edge_zones", {}), edges, EDGE_FINDING_NAMES, damage
    )
    candidates += _surface_finding_candidates(surface)
    out = _group_moderate_findings(candidates)
    out.sort(key=lambda c: (-float(c["score"]), c["box"][1], c["box"][0]))
    findings = []
    for candidate in out[:FINDING_LIMIT]:
        findings.append({
            "box": _pad_box(candidate["box"], FINDING_PAD, width, height),
            "kind": candidate["kind"],
            "label": candidate["label"],
            "detail": candidate.get("detail", ""),
            "severity": round(float(candidate["score"]), 1),
            "count": int(candidate.get("count", 1)),
            "grouped": bool(candidate.get("grouped", False)),
        })
    return findings


def _disc_mask(ctx: dict, points) -> np.ndarray:
    """Only the operator's clicked-away discs, without foil or glare."""
    h = ctx["height"]
    w = ctx["width"]
    out = np.zeros((h, w), dtype=bool)
    for point in points[:2000]:
        try:
            x, y, r = (float(v) for v in list(point)[:3])
        except (TypeError, ValueError, IndexError):
            continue
        if not np.isfinite([x, y, r]).all():
            continue
        r = float(np.clip(r, 1.0, 64.0))
        x0 = max(0, int(np.floor(x - r)))
        x1 = min(w, int(np.ceil(x + r)) + 1)
        y0 = max(0, int(np.floor(y - r)))
        y1 = min(h, int(np.ceil(y + r)) + 1)
        if x1 <= x0 or y1 <= y0:
            continue
        yy, xx = np.ogrid[y0:y1, x0:x1]
        out[y0:y1, x0:x1] |= (xx - x) ** 2 + (yy - y) ** 2 <= r * r
    return out


def _prepare_context(rgb: np.ndarray, bg_color, bg_spread: float, frame: dict, exclude, ignore):
    """Build the measurement context, zones, border refs and glare-cleared mask."""
    ctx = build_context(rgb, bg_color, bg_spread)
    extra = np.zeros((ctx["height"], ctx["width"]), dtype=bool)
    if exclude is not None:
        extra |= np.asarray(exclude, dtype=bool)
    if ignore:
        extra |= _disc_mask(ctx, ignore)
    # exclude = rounded wedges and clicked-away pixels only. Foil and glare stay
    # in protect for wear tests but must not hide a fold line from bend search.
    ctx["exclude"] = extra.copy()
    ctx["protect"] = ctx["protect"] | extra
    fz = _zones(ctx, frame)
    ctx["band"] = _band_mask(ctx, fz)
    refs = _border_refs(ctx, fz)
    glare = _border_glare_cleared(ctx, fz, refs)
    if int(glare.sum()) != int(ctx["glare"].sum()):
        ctx["glare"] = glare
        ctx["glare_pct"] = round(float(glare.mean()) * 100.0, 2)
        ctx["protect"] = dilate(ctx["foil"], 5) | dilate(glare, 7) | extra
        fz = _zones(ctx, frame)
        ctx["band"] = _band_mask(ctx, fz)
        refs = _border_refs(ctx, fz)
    return ctx, fz, refs


def _wear_depth(rgb: np.ndarray, frame: dict) -> float:
    """How deep wear can run: half the narrowest printed border, clamped."""
    try:
        w_px, h_px = float(rgb.shape[1]), float(rgb.shape[0])
        borders_px = (
            float(frame.get("left", 0.0)),
            w_px - float(frame.get("right", w_px)),
            float(frame.get("top", 0.0)),
            h_px - float(frame.get("bottom", h_px)),
        )
        depth = max(float(EDGE_WEAR_BAND), EDGE_WEAR_BAND_MIN_FRAC * min(borders_px))
    except (TypeError, ValueError):
        depth = float(EDGE_WEAR_BAND)
    return float(max(WEAR_DEPTH_MIN_PX, min(depth, WEAR_DEPTH_MAX_FRAC * min(rgb.shape[:2]))))


def _strong_mask(ctx: dict, model: dict) -> np.ndarray:
    """Pixels clearly off the border colour locally or against its median."""
    strong_cut = EDGE_STRONG_K * model["threshold"]
    base = np.asarray(model["median"], dtype=np.float32).reshape(3)
    return (
        (model["residual"] >= strong_cut)
        | (np.sqrt(np.sum((ctx["rgb"] - base) ** 2, axis=2)) >= strong_cut)
    )


def _apply_edge_runs(damage: np.ndarray, fz: dict, strong: np.ndarray) -> np.ndarray:
    """Drop short weak runs along edges; keep corner zones untouched."""
    for name, zone in fz["edge_zones"].items():
        sub = damage & zone
        if sub.any():
            damage = (damage & ~zone) | _side_runs(sub, name, strong)
    return damage


def _drop_background_triangles(ctx: dict, damage: np.ndarray) -> np.ndarray:
    """Drop shallow mat-coloured triangles at edges and corners.

    The mat shows through as a triangle when the outline or a rounded corner
    leaves a sliver of background at the card boundary. Such a patch is not
    missing card: judge it by the triangle's height (twice its area over its
    longest side), not by the long edge or hypotenuse. A deep triangle, such
    as a real corner chip, stays as wear.
    """
    band = ctx.get("band")
    if band is None:
        return damage
    mask = ctx["bglike"] & band & ~ctx["protect"]
    if not mask.any():
        return damage
    h, w = mask.shape
    labels, stats = label_mask(mask)
    present = set(int(v) for v in np.unique(labels[damage & mask]) if v > 0)
    if not present:
        return damage
    drop, deep = [], []
    for st in stats:
        label = int(st["label"])
        if label not in present:
            continue
        area = int(st["area"])
        bw = int(st["width"])
        bh = int(st["height"])
        if area < MIN_DAMAGE_PIXELS or bw <= 0 or bh <= 0:
            continue
        if min(int(st["x0"]), int(st["y0"]),
               w - 1 - int(st["x1"]), h - 1 - int(st["y1"])) > FRINGE + 1:
            continue
        if float(area) / float(bw * bh) > BG_TRIANGLE_FILL_MAX:
            continue
        height = 2.0 * float(area) / max(float(np.hypot(bw, bh)), 1.0)
        if height < BG_TRIANGLE_MIN_HEIGHT:
            drop.append(label)
        else:
            deep.append(label)
    if not drop and not deep:
        return damage
    out = damage
    if drop:
        # The photo blends the mat into the card border in a few soft pixels
        # beside the patch. That blend belongs to the background edge too.
        near = dilate(np.isin(labels, drop), BG_TRIANGLE_FRINGE)
        out = out & ~near
    if deep:
        # A deep mat triangle is a real chip; its full triangle counts, not
        # only the strip that happened to pass the edge guard.
        out |= np.isin(labels, deep) & mask
    return out


def _frame_white_tips(ctx: dict, frame: dict) -> dict[str, np.ndarray]:
    """Bright white tips that start on an inner frame line.

    A small pointed white mark that begins on the inner border line (within
    TIP_ANCHOR_PX) and points into the picture is edge wear. TIP_MIN_COUNT or
    more tips must show together on the same side. Tips that point back into
    the border band, big white print, solid blocks and marks well inside the
    picture are not tips. Returns the tip mask and tip count for each side.
    """
    h, w = ctx["height"], ctx["width"]
    left, right, top, bottom = _frame_lines(ctx, frame)
    bright = (
        (ctx["lum"] >= TIP_LUM_MIN)
        & (ctx["sat"] <= TIP_SAT_MAX)
        & ~ctx["exclude"]
    )
    if not bright.any():
        return {}, {}
    xs = np.arange(w, dtype=np.float32)[None, :]
    ys = np.arange(h, dtype=np.float32)[:, None]
    side_span = (ys >= top + FRINGE) & (ys <= bottom - FRINGE)
    cross_span = (xs >= left + FRINGE) & (xs <= right - FRINGE)
    near = (
        ((np.abs(xs - left) <= TIP_REACH_PX) & side_span)
        | ((np.abs(xs - right) <= TIP_REACH_PX) & side_span)
        | ((np.abs(ys - top) <= TIP_REACH_PX) & cross_span)
        | ((np.abs(ys - bottom) <= TIP_REACH_PX) & cross_span)
    )
    mask = bright & near
    if not mask.any():
        return {}, {}
    labels, stats = label_mask(mask)
    per_side: dict[str, list[np.ndarray]] = {}

    def gap(a: int, b: int, line: float) -> float:
        if b < line:
            return line - b
        if a > line:
            return a - line
        return 0.0

    for st in stats:
        area = int(st["area"])
        if area < TIP_MIN_AREA or area > TIP_MAX_AREA:
            continue
        x0, y0, x1, y1 = int(st["x0"]), int(st["y0"]), int(st["x1"]), int(st["y1"])
        bw, bh = x1 - x0 + 1, y1 - y0 + 1
        if float(area) / float(bw * bh) > TIP_MAX_FILL:
            continue
        gaps = {
            "left": gap(x0, x1, left),
            "right": gap(x0, x1, right),
            "top": gap(y0, y1, top),
            "bottom": gap(y0, y1, bottom),
        }
        side = min(gaps, key=gaps.get)
        if gaps[side] > TIP_ANCHOR_PX:
            continue
        depth = bw if side in ("left", "right") else bh
        if depth < TIP_MIN_DEPTH:
            continue
        keep = labels == int(st["label"])
        py, px = np.nonzero(keep)
        # The tip must reach from the line into the picture, not into the border.
        if side == "left":
            inward = float(px.max()) - left
        elif side == "right":
            inward = right - float(px.min())
        elif side == "top":
            inward = float(py.max()) - top
        else:
            inward = bottom - float(py.min())
        if inward < TIP_MIN_DEPTH:
            continue
        per_side.setdefault(side, []).append(keep)
    out: dict[str, np.ndarray] = {}
    counts: dict[str, int] = {}
    for side, items in per_side.items():
        if len(items) < TIP_MIN_COUNT:
            continue
        side_mask = np.zeros((h, w), dtype=bool)
        for item in items:
            side_mask |= item
        out[side] = side_mask
        counts[side] = len(items)
    return out, counts


def _white_tip_deduction(count: int) -> float:
    """Edge grade points off for bright white tip groups.

    Three tips cost 0.5 point. Four or more tips cost 1 point, plus 0.5 for
    every full group of three tips above four.
    """
    if count < TIP_MIN_COUNT:
        return 0.0
    if count == TIP_MIN_COUNT:
        return TIP_GRADE_STEP
    return TIP_GRADE_FULL + TIP_GRADE_STEP * ((count - TIP_MIN_COUNT - 1) // TIP_GRADE_GROUP)


def _apply_bends(ctx: dict, corners: dict, pattern: np.ndarray) -> None:
    """Add corner bend scores; printed pattern edges never count as folds."""
    ctx["exclude"] = ctx["exclude"] | pattern
    for name, bend in corner_bend_scores(ctx).items():
        item = corners.get(name)
        if not isinstance(item, dict):
            continue
        item["bend_score"] = round(float(bend), 2)
        severity = bend_severity(float(bend))
        if severity > float(item.get("severity", 0.0)):
            item["severity"] = round(severity, 3)
            item["bend_lowered"] = True


def _analysis_notes(ctx: dict, corners: dict, whitening: bool) -> list[str]:
    """Report notes for low-confidence or limited measurements."""
    notes = []
    if not whitening:
        notes.append(NOTE_WHITE_BORDER)
    if ctx["foil_pct"] > NOTE_FOIL_PCT:
        notes.append(
            "%.1f%% of the card looks like foil/holo sheen - those pixels are "
            "excluded from surface grading" % ctx["foil_pct"]
        )
    if ctx["glare_pct"] > NOTE_GLARE_PCT:
        notes.append("%.1f%% of the card is glare and was excluded" % ctx["glare_pct"])
    glare_corners = [
        "%s (%.0f%%)" % (name.upper(), item["glare_pct"])
        for name, item in corners.items()
        if item.get("blocked") == "glare"
    ]
    if glare_corners:
        notes.append(
            "glare covers the %s corner - wear there is measured on the visible "
            "pixels around the highlight, but wear beneath it cannot be seen"
            % ", ".join(glare_corners)
        )
    bent_corners = [
        "%s (line strength %.0f)" % (name.upper(), item["bend_score"])
        for name, item in corners.items()
        if item.get("bend_lowered")
    ]
    if bent_corners:
        notes.append(
            "a bent or creased corner was found at %s - a straight fold line "
            "in the corner lowers that corner's grade" % ", ".join(bent_corners)
        )
    return notes


def _analysis_result(ctx: dict, fz: dict, refs: dict, model: dict,
                     damage: np.ndarray, corners: dict, edges: dict, surface: dict,
                     findings: list[dict], notes: list[str],
                     corner_views: dict | None = None) -> dict:
    """Assemble the public measurement result."""
    return {
        "corners": corners,
        "edges": edges,
        "surface": surface,
        "foil_pct": ctx["foil_pct"],
        "glare_pct": ctx["glare_pct"],
        "whitening_measurable": ctx["whitening"],
        "notes": notes,
        "border_refs": {k: [int(v[0]), int(v[1]), int(v[2])] for k, v in refs.items()},
        "damage_threshold": round(float(model["threshold"]), 1),
        "damage_sigma": round(float(model["sigma"]), 2),
        "zones": _zone_boxes(fz),
        "findings": findings,
        "pixels": _pixel_map(ctx, damage),
        "colour_map": colour_map(ctx),
        "corner_views": corner_views or {},
    }


def analyse(
    rgb: np.ndarray,
    bg_color,
    bg_spread: float,
    frame: dict,
    exclude=None,
    corner_as_edge: bool = False,
    ignore=None,
    source_scale: float = 1.0,
    tight_scan: bool = False,
    corner_radius: dict | None = None,
    corner_shape: str = "rounded",
) -> dict:
    """Run every wear measurement on a rectified RGB card image.

    ``source_scale`` is source photo pixels per rectified pixel. The 1080 px
    rectified card is the 10x grading view, so 16x detail needs a source photo
    card about 1.6 times wider than the rectified image.
    """
    ctx, fz, refs = _prepare_context(rgb, bg_color, bg_spread, frame, exclude, ignore)
    fill = corner_inspect.corner_fill_mask(rgb) if tight_scan else None
    if fill is not None:
        ctx["exclude"] = ctx["exclude"] | fill
        ctx["protect"] = ctx["protect"] | fill
        fz["clear"] = fz["clear"] & ~fill
    ctx["wear_depth"] = _wear_depth(rgb, frame)
    ref_lums = [_ref_lum_sat(r)[0] for r in refs.values()]
    whitening = not (min(ref_lums) > BORDER_WHITE_LUM)
    ctx["whitening"] = whitening

    model = _band_model(ctx, fz)
    pattern = _print_pattern_mask(ctx, model, frame)
    damage, pits, pit_counts = _damage(ctx, model, whitening, pattern, fz)
    strong = _strong_mask(ctx, model)
    # An endless weak offset along a whole side is a measure error, and a faint
    # unbroken run along an edge is lighting; clear both before reading runs.
    damage = _drop_uniform_weak_side(ctx, fz, damage, strong)
    damage = _drop_light_bands(damage, strong, ctx, fz)
    damage = _apply_edge_runs(damage, fz, strong)
    damage = _drop_background_triangles(ctx, damage)
    # Bright white tips that start on an inner border line and point into the
    # picture are edge wear when TIP_MIN_COUNT or more show on one side. They
    # are only seen when the photo can show the card at TIP_MIN_MAG or more.
    if SURFACE_GRADE_MAG * float(source_scale) >= TIP_MIN_MAG:
        tips, tip_counts = _frame_white_tips(ctx, frame)
    else:
        tips, tip_counts = {}, {}
    if tips:
        all_tips = np.zeros_like(damage)
        for side, tip_mask in tips.items():
            damage |= tip_mask
            fz["edge_zones"][side] = fz["edge_zones"][side] | tip_mask
            all_tips |= tip_mask
        ctx["exclude"] = ctx["exclude"] | all_tips
        ctx["protect"] = ctx["protect"] | all_tips
        # The tip is damage, not glare or foil: keep it in the measured zone.
        fz["clear"] = (~ctx["protect"]) | all_tips
    # Pits are real edge damage even when they are too short for a wear run.
    damage = damage | pits
    damage_cache = {k: damage for k in ("top", "bottom", "left", "right")}
    corners = (
        measure_corners_as_edges(ctx, fz, damage_cache, model)
        if corner_as_edge
        else measure_corners(ctx, refs, whitening, fz, damage_cache, model)
    )
    _apply_bends(ctx, corners, pattern)
    inspected = corner_inspect.inspect(
        rgb, bg_color, bg_spread, corners,
        corner_radius=corner_radius, tight_scan=tight_scan,\n        corner_shape=corner_shape,\n    )
    corners = inspected["corners"]
    edges = measure_edges(ctx, refs, whitening, fz, damage_cache, pit_counts,
                          tip_masks=tips, tip_counts=tip_counts)
    surface = measure_surface(ctx, frame)
    findings = _wear_findings(damage, corners, edges, surface, fz, ctx["width"], ctx["height"])
    notes = _analysis_notes(ctx, corners, whitening)
    notes.extend(inspected.get("notes") or [])
    return _analysis_result(
        ctx, fz, refs, model, damage, corners, edges, surface, findings, notes,
        inspected.get("views"),
    )


def _zone_boxes(fz: dict) -> dict:
    """Zone masks as [x, y, w, h] boxes in rectified pixels, for the stage overlay."""

    def box(mask):
        ys, xs = np.nonzero(mask)
        if xs.size == 0:
            return None
        x0, x1 = int(xs.min()), int(xs.max())
        y0, y1 = int(ys.min()), int(ys.max())
        return [x0, y0, x1 - x0 + 1, y1 - y0 + 1]

    corners = {}
    for name, mask in fz["corner_zones"].items():
        b = box(mask)
        if b:
            corners[name] = b
    edges = {}
    for name, mask in fz["edge_zones"].items():
        b = box(mask)
        if b:
            edges[name] = b
    return {"corners": corners, "edges": edges}


def _pixel_map(ctx: dict, mask: np.ndarray) -> str:
    """The out-of-place pixels as a transparent PNG the stage can lay over the card."""
    h = ctx["height"]
    w = ctx["width"]
    rgba = np.zeros((h, w, 4), dtype=np.uint8)
    hot = dilate(mask, 1)
    rgba[hot] = (248, 113, 113, 205)
    return png_data_url(rgba)


# ---------------------------------------------------------------------------
# colour topography: the whole card's flat ink, read against the ink around it
# ---------------------------------------------------------------------------
# A card's history leaves colour that the print never put there: a stain, a
# water tide mark, a rubbed or cleaned patch, a touched-up corner, the edge of
# a sun-faded area. On flat ink such a mark is only a few levels off, so the
# map reads every flat spot against the flat ink around it and contours from
# COLOUR_LEVEL up: each band is COLOUR_LEVEL levels wider than the band below
# it. Sharp print edges and detail are not flat, so the art does not bury the
# map. Glare, foil and excluded pixels give no reading.
COLOUR_LEVEL = 8.0          # levels: first contour, and the step between bands
COLOUR_GROUND_R = 36        # px: radius of the flat-ink ground colour
COLOUR_SOFT_R = 10          # px: blur that takes print grain off the colour read
COLOUR_PROBE_R = 2          # px: blur of the relief probe that finds flat ink
COLOUR_FLAT_R = 3           # px: radius over which that relief is read
COLOUR_FLAT_MAX = 5.0       # least mean colour relief (levels) of flat ink
COLOUR_FLAT_K = 3.5         # ... raised to grain + this many sigmas on grainy photos
COLOUR_GROUND_MIN = 0.35    # share of flat pixels in the window that makes a ground
COLOUR_GROUND_SPREAD = 10.0  # allowed colour spread of the final ground (levels)
COLOUR_SPREAD_WIDE = 16.0   # ... of the first ground, which still holds a mark
COLOUR_MIN_PIXELS = 40      # px: smaller colour specks are print texture, not a mark
COLOUR_BANDS = (            # band colours, lowest band first
    (56, 189, 248),         # 8-16 levels: blue
    (34, 197, 94),          # 16-24: green
    (234, 179, 8),          # 24-32: amber
    (249, 115, 22),         # 32-40: orange
    (239, 68, 68),          # 40-48: red
    (240, 171, 252),        # 48 levels and up: pink
)
COLOUR_FILL_ALPHA = 130     # contour band fill, 0-255
COLOUR_LINE = (255, 255, 255, 235)  # contour line on a band edge


def _colour_ground(soft: np.ndarray, wm: np.ndarray):
    """Ground colour, flat share and colour spread of the ink that weighs `wm`.

    The ground is the mean soft colour of the weighted ink in a
    COLOUR_GROUND_R window; the spread is the RMS distance of that ink from
    the ground. One window, three arrays: both colour-map passes read them.
    """
    den = box_blur(wm, COLOUR_GROUND_R)
    den3 = np.maximum(den[..., None], 1e-6)
    w3 = wm[..., None]
    g1 = box_blur(soft * w3, COLOUR_GROUND_R) / den3
    g2 = box_blur((soft * soft) * w3, COLOUR_GROUND_R) / den3
    spread = np.sqrt(np.maximum(np.sum(g2 - g1 * g1, axis=2), 0.0))
    return g1, den, spread


def _colour_flat_mask(rgb: np.ndarray, valid: np.ndarray):
    """Flat-ink mask (colour steady over a few pixels) and soft colour."""
    probe = box_blur(rgb, COLOUR_PROBE_R)
    relief = np.sqrt(np.sum((rgb - probe) ** 2, axis=2))
    local = box_blur(relief, COLOUR_FLAT_R)
    soft = box_blur(rgb, COLOUR_SOFT_R)
    vals = local[valid]
    grain = float(np.median(vals)) if vals.size else 0.0
    limit = max(COLOUR_FLAT_MAX, grain + COLOUR_FLAT_K * robust_sigma(vals))
    return valid & (local <= limit), soft


def _colour_deviation(soft: np.ndarray, flat: np.ndarray):
    """Two-pass local ground colour: (ok mask, colour deviation)."""
    g1, den, spread = _colour_ground(soft, flat.astype(np.float32))
    ok = flat & (den >= COLOUR_GROUND_MIN) & (spread <= COLOUR_SPREAD_WIDE)
    dev = np.where(ok, np.sqrt(np.sum((soft - g1) ** 2, axis=2)), 0.0)
    # Read the ground again without pixels a full band off, so a mark's own
    # colour does not pull the ground toward it.
    wm = (ok & (dev < COLOUR_LEVEL)).astype(np.float32)
    g1, den, spread = _colour_ground(soft, wm)
    ok = flat & (den >= COLOUR_GROUND_MIN) & (spread <= COLOUR_GROUND_SPREAD)
    dev = np.where(ok, np.sqrt(np.sum((soft - g1) ** 2, axis=2)), 0.0)
    return ok, dev


def _colour_band_filter(band: np.ndarray) -> np.ndarray:
    """Drop bands smaller than COLOUR_MIN_PIXELS; grow kept patches by 1 px."""
    if not (band > 0).any():
        return band
    lab, _st = label_mask(band > 0)
    areas = np.bincount(lab.ravel(), minlength=int(lab.max()) + 1)
    keep = areas >= COLOUR_MIN_PIXELS
    keep[0] = False
    return np.where(dilate(keep[lab], 1), band, 0)


def _colour_overlay(band: np.ndarray, h: int, w: int) -> np.ndarray:
    """RGBA overlay: translucent band fill and white contour lines."""
    change = np.zeros((h, w), dtype=bool)
    dx = band[:, 1:] != band[:, :-1]
    change[:, 1:] |= dx
    change[:, :-1] |= dx
    dy = band[1:, :] != band[:-1, :]
    change[1:, :] |= dy
    change[:-1, :] |= dy
    line = change & (band > 0)
    rgba = np.zeros((h, w, 4), dtype=np.uint8)
    for k, col in enumerate(COLOUR_BANDS, start=1):
        m = band == k
        if m.any():
            rgba[m] = (col[0], col[1], col[2], COLOUR_FILL_ALPHA)
    rgba[line] = COLOUR_LINE
    return rgba


def colour_map(ctx: dict) -> dict:
    """Colour topography: contour bands of flat-ink colour change on the card."""
    rgb = ctx["rgb"]
    h, w = int(ctx["height"]), int(ctx["width"])
    valid = ~ctx["protect"]
    f = FRINGE
    valid[:f, :] = False
    valid[h - f:, :] = False
    valid[:, :f] = False
    valid[:, w - f:] = False
    flat, soft = _colour_flat_mask(rgb, valid)
    ok, dev = _colour_deviation(soft, flat)
    band = np.minimum((dev / COLOUR_LEVEL).astype(np.int32), len(COLOUR_BANDS))
    band = _colour_band_filter(band)
    rgba = _colour_overlay(band, h, w)
    measured = int(ok.sum())
    hot = int((band > 0).sum())
    pct = 100.0 * hot / measured if measured else 0.0
    return {
        "level": int(COLOUR_LEVEL),
        "pct": round(pct, 2),
        "measured_pct": round(100.0 * measured / float(h * w), 1),
        "overlay": png_data_url(rgba),
    }
