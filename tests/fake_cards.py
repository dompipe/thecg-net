"""Fake test cards with warped edges, curled corners, fuzz and cuts.

These are synthetic photos with known defects, used by the fake-card tests and
to make the picture sheet in ``diagnostics/fake-cards``. Run from the project
root:

    py -3 -m tests.fake_cards
"""

from __future__ import annotations

import pathlib

import numpy as np
from PIL import Image, ImageDraw

from grader import detect, imaging, pipeline
from tests import synth

MAT = synth.MAT
BORDERS = (70, 70, 60, 60)
BORDER_COLOUR = (70, 105, 165)
CARD_W = 900


def base_card() -> np.ndarray:
    card, _ = synth.make_card(
        CARD_W, borders=BORDERS, border_colour=BORDER_COLOUR, seed=7
    )
    # Fine print texture in the picture only, so a clean fake card reads as a
    # sharp photo instead of a soft, smooth drawing.
    h, w = card.shape[:2]
    ys, xs = np.mgrid[0:h, 0:w]
    checker = (((xs // 2 + ys // 2) % 2) * 2 - 1).astype(np.float32)
    inner = (xs > 90) & (xs < w - 90) & (ys > 90) & (ys < h - 90)
    card = np.clip(
        card.astype(np.float32) + (checker * 28.0 * inner)[..., None], 0, 255
    ).astype(np.uint8)
    return synth.print_grain(card, 5.0, seed=3)


def _sample(arr: np.ndarray, xs: np.ndarray, ys: np.ndarray) -> np.ndarray:
    h, w = arr.shape[:2]
    inside = (xs >= 0) & (xs <= w - 1.001) & (ys >= 0) & (ys <= h - 1.001)
    out = np.empty(xs.shape + (3,), np.float32)
    out[:] = np.asarray(MAT, np.float32)
    if np.any(inside):
        out[inside] = synth.sample_bilinear(
            arr, xs[inside] + 0.5, ys[inside] + 0.5
        )
    return np.clip(out, 0, 255).astype(np.uint8)


def warp_card(
    card: np.ndarray,
    bow_top: float = 0.0,
    bow_bottom: float = 0.0,
    bow_left: float = 0.0,
    bow_right: float = 0.0,
    corner_lift: float = 0.0,
) -> np.ndarray:
    """Curve the card's outer edges, or curl its top-right corner inward."""
    h, w = card.shape[:2]
    ys, xs = np.mgrid[0:h, 0:w].astype(np.float32)
    xn = xs / (w - 1.0)
    yn = ys / (h - 1.0)
    sx = np.sin(np.pi * np.clip(xn, 0, 1))
    sy = np.sin(np.pi * np.clip(yn, 0, 1))
    top = bow_top * sx
    bottom = (h - 1) - bow_bottom * sx
    left = bow_left * sy
    right = (w - 1) - bow_right * sy
    if corner_lift:
        d2 = ((1.0 - xn) ** 2 + yn ** 2) / (0.42 ** 2)
        bump = np.exp(-d2)
        top = top + 1.5 * corner_lift * bump
        right = right - 1.5 * corner_lift * bump
    inside = (xs >= left) & (xs <= right) & (ys >= top) & (ys <= bottom)
    u = (xs - left) / np.maximum(right - left, 1.0) * (w - 1)
    v = (ys - top) / np.maximum(bottom - top, 1.0) * (h - 1)
    out = _sample(card, u, v)
    out[~inside] = MAT
    return out.astype(np.uint8)


def cut_corner(card: np.ndarray, corner: str = "tr", size: float = 55) -> np.ndarray:
    """Cut a straight triangle off one corner."""
    out = card.astype(np.float32).copy()
    h, w = out.shape[:2]
    ys, xs = np.mgrid[0:h, 0:w]
    u = (w - 1 - xs) if "r" in corner else xs
    v = ys if corner[0] == "t" else (h - 1 - ys)
    mask = (u >= 0) & (v >= 0) & (u + v <= size)
    out[mask] = MAT
    return np.clip(out, 0, 255).astype(np.uint8)


def cut_edge(
    card: np.ndarray, side: str = "bottom", depth: float = 35, width: float = 160
) -> np.ndarray:
    """Cut a triangular notch out of one edge."""
    out = card.astype(np.float32).copy()
    h, w = out.shape[:2]
    ys, xs = np.mgrid[0:h, 0:w]
    if side == "bottom":
        dist = (h - 1) - ys
        along = np.abs(xs - w / 2.0)
    elif side == "top":
        dist = ys
        along = np.abs(xs - w / 2.0)
    elif side == "right":
        dist = (w - 1) - xs
        along = np.abs(ys - h / 2.0)
    else:
        dist = xs
        along = np.abs(ys - h / 2.0)
    mask = (dist < depth) & (along < width / 2.0)
    mask &= dist * (width / 2.0) + along * depth < depth * (width / 2.0)
    out[mask] = MAT
    return np.clip(out, 0, 255).astype(np.uint8)


def fuzzy_edges(card: np.ndarray, depth: float = 4.0, seed: int = 5) -> np.ndarray:
    """Ragged pale fibres along the card edge, like a frayed or fuzzy cut."""
    out = card.astype(np.float32).copy()
    h, w = out.shape[:2]
    rng = np.random.default_rng(seed)
    ys, xs = np.mgrid[0:h, 0:w]
    dist = np.minimum.reduce([xs, ys, (w - 1) - xs, (h - 1) - ys]).astype(np.float32)
    noise = rng.random((h, w)).astype(np.float32)
    mask = dist < (depth * noise + 0.3)
    mix = rng.uniform(0.30, 0.85, (h, w, 1)).astype(np.float32)
    pale = np.array([225, 220, 205], np.float32)
    out[mask] = out[mask] * (1 - mix[mask]) + pale * mix[mask]
    return np.clip(out, 0, 255).astype(np.uint8)


def photo_of(card: np.ndarray, blur: int = 1, noise: float = 2.6, quality: int = 86) -> bytes:
    quad = synth.rotated_quad(600, 780, CARD_W, int(CARD_W * 1.4), 1.5, 1.0, 0.01)
    framed = synth.compose(card, (1200, 1560), quad)
    return synth.capture(framed, vignette=0.13, blur=blur, noise=noise, quality=quality)


def cases() -> list[tuple[str, np.ndarray, dict]]:
    base = base_card()
    return [
        ("clean", base, {}),
        ("warp_top_10", warp_card(base, bow_top=10), {}),
        ("warp_top_25", warp_card(base, bow_top=25), {}),
        ("warp_all_20", warp_card(base, 20, 20, 20, 20), {}),
        ("warp_top_10_bow", warp_card(base, bow_top=10), {"bow": [0.5, 0.0, 0.0, 0.0]}),
        ("warp_top_25_bow", warp_card(base, bow_top=25), {"bow": [0.5, 0.0, 0.0, 0.0]}),
        ("warp_all_20_bow", warp_card(base, 20, 20, 20, 20), {"bow": [0.5, 0.5, 0.5, 0.5]}),
        ("corner_curl_25", warp_card(base, corner_lift=25), {}),
        ("corner_curl_25_manual", warp_card(base, corner_lift=25), {"manual": True}),
        ("corner_curl_25_manual_bow", warp_card(base, corner_lift=25),
         {"manual": True, "bow": [0.5, 0.5, 0.5, 0.5]}),
        ("corner_curl_50", warp_card(base, corner_lift=50), {}),
        ("cut_corner_55", cut_corner(base, size=55), {}),
        ("cut_edge_35", cut_edge(base, depth=35, width=160), {}),
        ("fuzzy_edges_5", fuzzy_edges(base, 5.0), {}),
        ("fuzzy_blur_3", base, {"blur": 3, "noise": 5.0, "quality": 70}),
    ]


def grade(card: np.ndarray, manual: bool = False, bow=None, **capture) -> tuple[dict, dict]:
    raw = photo_of(card, **capture)
    quad = None
    if manual:
        rgb = imaging.decode_image(raw)
        found = detect.detect_card_outline(rgb)
        quad = np.asarray(found.get("bevel_quad", found["quad"]), float).tolist()
    res = pipeline.analyse_photo(
        raw, "front", game="sports", quad=quad, exact_quad=bool(manual), outline_bow=bow
    )
    grades = pipeline.grade_request(
        {
            "game": "sports",
            "scale": "psa",
            "sides": {
                "front": {
                    "rect": res["rect"],
                    "frame": res["frame"],
                    "metrics": res["metrics"],
                    "measurable": res["measurable"],
                    "outline_reliable": res["outline_reliable"],
                    "centering_measured": res["centering_measured"],
                    "centering_reference": res["centering_reference"],
                }
            },
        }
    )
    return res, grades


def summary(label: str, res: dict, grades: dict) -> str:
    side = grades["sides"]["front"]
    subs = side["subgrades"]
    corners = res["metrics"]["corners"]
    edges = res["metrics"]["edges"]
    worst_c = max(corners.items(), key=lambda kv: kv[1]["severity"])
    worst_e = max(edges.items(), key=lambda kv: kv[1]["severity"])
    warp = res.get("warp") or {}
    bow = {k: v.get("bow_px", 0.0) for k, v in (warp.get("sides") or {}).items()}
    return (
        "%-15s C=%-4s corners=%-4s edges=%-4s surface=%-4s | "
        "worstC %s %.0f | worstE %s %.0f | bow %s | warnings=%d"
        % (
            label,
            subs["centering"],
            subs["corners"],
            subs["edges"],
            subs["surface"],
            worst_c[0],
            worst_c[1]["severity"],
            worst_e[0],
            worst_e[1]["severity"],
            bow,
            len(res["warnings"]),
        )
    )


def save_pictures(folder: pathlib.Path | None = None) -> list[pathlib.Path]:
    """Write one photo per fake card and a labelled contact sheet."""
    root = pathlib.Path(__file__).resolve().parent.parent
    folder = folder or (root / "diagnostics" / "fake-cards")
    folder.mkdir(parents=True, exist_ok=True)
    written = []
    thumbs = []
    for label, card, capture in cases():
        photo_args = {
            key: value for key, value in capture.items()
            if key in ("blur", "noise", "quality")
        }
        raw = photo_of(card, **photo_args)
        path = folder / (label + ".jpg")
        path.write_bytes(raw)
        written.append(path)
        thumbs.append((label, Image.open(path).convert("RGB")))
    cell_w, cell_h = 300, 390
    cols = 3
    rows = (len(thumbs) + cols - 1) // cols
    sheet = Image.new("RGB", (cell_w * cols, cell_h * rows), (28, 30, 34))
    draw = ImageDraw.Draw(sheet)
    for i, (label, img) in enumerate(thumbs):
        x = (i % cols) * cell_w
        y = (i // cols) * cell_h
        sheet.paste(img.resize((cell_w, cell_h), Image.LANCZOS), (x, y))
        draw.rectangle((x, y, x + cell_w, y + 22), fill=(0, 0, 0))
        draw.text((x + 6, y + 5), label, fill=(255, 235, 120))
    sheet_path = folder / "contact-sheet.jpg"
    sheet.save(sheet_path, quality=86)
    written.append(sheet_path)
    return written


if __name__ == "__main__":
    for label, card, capture in cases():
        res, grades = grade(card, **capture)
        print(summary(label, res, grades))
    paths = save_pictures()
    print("pictures:", len(paths), "in", paths[0].parent)
