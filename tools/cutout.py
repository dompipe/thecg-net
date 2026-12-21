"""Extract and straighten a card without retouching its grading evidence.

Run: python -m tools.cutout input.jpg output.png
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
from PIL import Image

from grader import detect, geometry, imaging


def extract_card(raw: bytes) -> tuple[np.ndarray, dict]:
    rgb = imaging.decode_image(raw)
    found = detect.detect_card_outline(rgb)
    quad = found["bevel_quad"]
    checks = detect.inspect_outline_edges(rgb, quad)
    # A strong nearby line is not evidence that the crop itself is aligned.
    # Compare fitted endpoints with each proposed side in source-photo pixels.
    alignment = {}
    for i, name in enumerate(("top", "right", "bottom", "left")):
        edge = checks[name]
        direction = quad[(i + 1) % 4] - quad[i]
        direction = direction / np.linalg.norm(direction)
        points = np.asarray(edge["points"], dtype=float)
        error = (float(np.max(np.abs(geometry.point_line_distance(points, quad[i], direction))))
                 if edge["found"] and points.shape == (2, 2) else None)
        alignment[name] = error
    aligned = {name: error is not None and error <= 3.0
               for name, error in alignment.items()}
    straight = sum(aligned.values()) / 4.0
    lengths = geometry.side_lengths(quad)
    aspect = float((lengths[1] + lengths[3]) / (lengths[0] + lengths[2]))
    ratio = max(0.0, 1.0 - abs(aspect - geometry.CARD_ASPECT) / geometry.CARD_ASPECT / 0.25)
    # Detector confidence incorporates edge contrast/support and line-fit error.
    confidence = 0.45 * straight + 0.20 * ratio + 0.35 * found["confidence"]
    height_px, width_px = rgb.shape[:2]
    in_bounds = bool(np.all((quad[:, 0] >= 0) & (quad[:, 0] <= width_px - 1)
                            & (quad[:, 1] >= 0) & (quad[:, 1] <= height_px - 1)))
    width = max(2, int(round((lengths[0] + lengths[2]) / 2)))
    height = max(2, int(round((lengths[1] + lengths[3]) / 2)))
    card = np.clip(geometry.warp_to_rect(rgb, quad, width, height), 0, 255).astype(np.uint8)
    report = {
        "quad": quad.tolist(),
        "confidence": round(confidence, 4),
        "needs_review": confidence < 0.8 or straight < 1.0 or not in_bounds,
        "edge_alignment_error_px": {name: round(error, 3) if error is not None else None
                                    for name, error in alignment.items()},
        "in_bounds": in_bounds,
        "straight_edge_support": straight,
        "aspect_agreement": round(ratio, 4),
        "detector_confidence": round(found["confidence"], 4),
        "width": width,
        "height": height,
    }
    return card, report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path, help="New PNG file (existing files are not overwritten)")
    args = parser.parse_args()
    if args.output.suffix.lower() != ".png":
        parser.error("output must be PNG to avoid adding JPEG artifacts")
    card, report = extract_card(args.input.read_bytes())
    with args.output.open("xb") as output:
        Image.fromarray(card).save(output, format="PNG")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
