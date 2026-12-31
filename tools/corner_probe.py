"""Print corner scores and write zoomed corner crops for a photo or sample.

    python3 tools/corner_probe.py samples/sports-107.png --game sports
    python3 tools/corner_probe.py path/to/card.jpg --out /tmp/corners
"""

from __future__ import annotations

import argparse
import base64
import io
import sys
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from grader import pipeline, scales  # noqa: E402


def _image(data_url: str) -> Image.Image:
    raw = base64.b64decode(data_url.split(",", 1)[1])
    return Image.open(io.BytesIO(raw)).convert("RGB")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("photo")
    parser.add_argument("--game", default="")
    parser.add_argument("--out", default="")
    args = parser.parse_args()
    raw = Path(args.photo).read_bytes()
    res = pipeline.analyse_photo(raw, "front", game=args.game)
    grade = scales.grade_side(res["rect"], res["frame"], res["metrics"], "bgs")
    print("tight_scan", bool(res["detection"].get("tight_scan")))
    print("method", res["detection"].get("method"))
    print("corner_shape", res.get("corner_shape"), res.get("corner_shape_source"))
    print("corner_subgrade", grade["subgrades"]["corners"])
    for name, item in res["metrics"]["corners"].items():
        print(
            name,
            "grade", next(i["grade"] for i in grade["corners"]["items"] if i["id"] == name),
            "severity", item.get("severity"),
            "whitening", item.get("whitening_pct"),
            "blunt", item.get("blunt_severity"),
            "fray", item.get("fray_severity"),
            "ding", item.get("ding_severity"),
            "flaws", item.get("flaws"),
        )
    if args.out:
        out = Path(args.out)
        out.mkdir(parents=True, exist_ok=True)
        _image(res["rectified"]).save(out / "rectified.png")
        for name, view in (res.get("corner_views") or {}).items():
            if view.get("overlay"):
                _image(view["overlay"]).save(out / ("%s_overlay.png" % name))
            if view.get("crop"):
                _image(view["crop"]).save(out / ("%s_crop.png" % name))
        print("wrote", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
