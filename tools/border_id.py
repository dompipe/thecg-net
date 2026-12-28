"""Train the small border identifier and identify cards.

    py -3 tools/border_id.py train
    py -3 tools/border_id.py identify card.jpg
    py -3 tools/border_id.py show card.jpg --outline outline.png

Direct Sports Card Pro collection is removed. Only Groq may read Sports Card
Pro. The trained gallery stores only colourless outline maps in
border_model.json.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from grader import border_id  # noqa: E402

DEFAULT_DATA = ROOT / "data" / "border_id"


def _load_manifest(path: Path) -> list[dict]:
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return rows if isinstance(rows, list) else []


def train(data_dir: Path, model_path: Path | None = None, log=print) -> dict:
    data_dir = Path(data_dir)
    manifest = _load_manifest(data_dir / "samples.json")

    def loader(entry):
        return (data_dir / entry["file"]).read_bytes()

    model = border_id.train(manifest, image_loader=loader)
    target = border_id.save(model, model_path)
    log("trained %d groups, skipped %d -> %s" % (
        len(model["labels"]), len(model.get("skipped") or []), target))
    return model


def _outline_png(outline: np.ndarray, path: str) -> None:
    pixels = np.where(outline[:, :, None], 0, 255).astype(np.uint8).repeat(3, axis=2)
    Image.fromarray(pixels).resize(
        (border_id.OUTLINE_W * 4, border_id.OUTLINE_H * 4),
        Image.Resampling.NEAREST,
    ).save(path)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Identify cards by their inner picture border.")
    sub = ap.add_subparsers(dest="command", required=True)
    p_train = sub.add_parser("train", help="train the outline gallery")
    p_train.add_argument("--data", default=str(DEFAULT_DATA))
    p_train.add_argument("--model", default=None)
    p_id = sub.add_parser("identify", help="identify one card image")
    p_id.add_argument("image")
    p_id.add_argument("--model", default=None)
    p_show = sub.add_parser("show", help="write the colourless outline map")
    p_show.add_argument("image")
    p_show.add_argument("--outline", required=True)
    args = ap.parse_args(argv)

    if args.command == "train":
        train(Path(args.data), Path(args.model) if args.model else None)
        return 0
    if args.command == "show":
        got = border_id.extract_outline(args.image)
        _outline_png(got["outline"], args.outline)
        print("box %s quality %.3f peels %s -> %s" % (
            got["box"], got["quality"], got.get("peels"), args.outline))
        return 0
    result = border_id.identify(args.image, border_id.load(args.model)
                                if args.model else None)
    if not result.get("matches"):
        print("not identified:", result.get("reason") or "no match")
        return 1
    print("known: %s  quality %.3f  score %.3f" % (
        result.get("known"), result.get("quality", 0.0), result.get("score", 0.0)))
    for row in result["matches"]:
        print("  %-10s %-4s %-16s %.3f" % (
            row["sport"], row["year"], row["maker"], row["score"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
