"""Fit a grading profile from BGS-graded card photos.

You supply sharp photos of cards whose subgrades you already know. The tool runs
each photo through the same measurement pipeline the app uses, throws away
anything it cannot measure reliably (blurry, or an outline it is not sure of),
and then places each grade band where the cards of that grade actually measured.

The 10s are the anchor: whatever a BGS-10 card still measures is the tool's own
noise floor, so it is subtracted before a grade is chosen. Everything else is a
deviation from that point.

    python3 tools/calibrate.py --images photos --labels labels.csv
    python3 tools/calibrate.py --images photos --template      # write a blank CSV

labels.csv has one row per card side:

    file,side,centering,corners,edges,surface
    card01.jpg,front,10,9.5,9.5,10
    card01.jpg,back,9.5,9,9.5,10

Writes calibration.json next to the project root (or --out). The app loads it
automatically and falls back to its built-in tables when it is absent.
"""

from __future__ import annotations

import argparse
import base64
import csv
import datetime as dt
import io
import json
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PIL import Image  # noqa: E402

from grader import calibration, imaging, pipeline, scales  # noqa: E402

LADDER = [10.0, 9.5, 9.0, 8.5, 8.0, 7.5, 7.0, 6.5, 6.0, 5.5, 5.0, 4.5, 4.0, 3.5, 3.0, 2.5, 2.0, 1.5, 1.0]
FIELDS = ("file", "side", "centering", "corners", "edges", "surface")


# --------------------------------------------------------------------------- fit

def _median(values):
    return float(np.median(values)) if values else 0.0


def _pooled(values):
    """Make a sequence non-decreasing (a worse grade must not measure cleaner)."""
    stack = []
    for v in values:
        stack.append([float(v), 1])
        while len(stack) > 1 and stack[-2][0] / stack[-2][1] > stack[-1][0] / stack[-1][1]:
            total, count = stack.pop()
            stack[-1][0] += total
            stack[-1][1] += count
    return [total / count for total, count in stack]


def _interpolate(anchors: dict, floor: float = 0.0):
    """Deviations for every rung of the ladder, from the labelled anchors."""
    grades = sorted(anchors, reverse=True)
    out = {}
    for grade in LADDER:
        if grade in anchors:
            out[grade] = anchors[grade]
            continue
        better = [g for g in grades if g > grade]
        worse = [g for g in grades if g < grade]
        if better and worse:
            hi, lo = max(worse), min(better)
            t = (grade - lo) / (hi - lo) if hi != lo else 0.0
            out[grade] = anchors[lo] + t * (anchors[hi] - anchors[lo])
        elif better:  # below every measured card: keep its worst deviation
            out[grade] = anchors[min(better)]
        else:  # above the best measured card: the floor
            out[grade] = floor
    return out


def fit_metric(samples, ladder=LADDER):
    """samples: list of (grade, measured). Returns (bands, zero, detail).

    Needs at least two grades, and at least three cards at the top grade, before a
    curve means anything: one clean card is not a baseline.
    """
    if not samples:
        return None
    by_grade: dict[float, list[float]] = {}
    for grade, value in samples:
        by_grade.setdefault(float(grade), []).append(float(value))
    top = max(by_grade)
    if len(by_grade) < 2 or len(by_grade[top]) < 3:
        return None
    zero = float(np.percentile(by_grade[top], 90)) if len(by_grade[top]) >= 3 else _median(by_grade[top])
    zero = max(0.0, zero)

    order = sorted((g for g in by_grade if g < top), reverse=True)
    deviations = [_median([max(0.0, v - zero) for v in by_grade[g]]) for g in order]
    # if every worse card measured at or below the 10s, the labels and the
    # measurements disagree: refuse rather than emit a scale where all is 10
    if max(deviations) < 0.05:
        return None
    smoothed = _pooled(deviations)
    anchors = {top: 0.0}
    for grade, dev in zip(order, smoothed):
        anchors[grade] = float(dev)

    curve = _interpolate(anchors, floor=0.0)
    grades = sorted((g for g in curve if g <= top), reverse=True)
    bands = []
    previous = -1.0
    for i, grade in enumerate(grades):
        if i + 1 < len(grades):
            nxt = curve[grades[i + 1]]
            upper = curve[grade] + 0.5 * (nxt - curve[grade])
        else:
            upper = curve[grade] + max(1.0, 0.25 * curve[grade])
        # rungs below everything measured share one deviation: keep the bands
        # strictly increasing so every grade stays reachable
        upper = max(upper, curve[grade] + 1e-3, previous + 0.01)
        bands.append((upper, grade))
        previous = upper
    detail = {
        "zero": round(zero, 3),
        "samples": {("%g" % g): len(by_grade[g]) for g in sorted(by_grade, reverse=True)},
        "measured": {("%g" % g): round(_median(by_grade[g]), 3) for g in sorted(by_grade, reverse=True)},
    }
    return bands, zero, detail


# ---------------------------------------------------------------------- measuring

def acutance(data_url: str) -> float:
    """Edge sharpness on the rectified card, robust to sensor noise.

    The pipeline's own sharpness statistic is the variance of a Laplacian, which
    on a noisy capture measures the noise rather than the focus. This smooths the
    grain first and then looks at the strongest edges, so a soft photo scores low
    and a sharp one scores high regardless of ISO.
    """
    try:
        raw = base64.b64decode(data_url.split(",", 1)[1])
        arr = np.asarray(Image.open(io.BytesIO(raw)).convert("L"), dtype=np.float32)
    except Exception:
        return 0.0
    h, w = arr.shape
    inner = arr[int(0.1 * h) : int(0.9 * h), int(0.1 * w) : int(0.9 * w)]
    if inner.size < 1000:
        return 0.0
    smooth = imaging.box_blur(inner, 1)
    gx = np.abs(np.diff(smooth, axis=1)).ravel()
    gy = np.abs(np.diff(smooth, axis=0)).ravel()
    return float(np.percentile(np.concatenate([gx, gy]), 95))


def measure(path: str, side: str):
    """Run one photo through the pipeline. Returns (features, note)."""
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except OSError as exc:
        return None, "cannot read (%s)" % exc
    try:
        res = pipeline.analyse_photo(raw, side=side)
    except Exception as exc:  # a photo the pipeline refuses is simply skipped
        return None, "rejected: %s" % exc

    quality = res.get("quality") or {}
    sharp = quality.get("sharpness")
    conf = (res.get("detection") or {}).get("confidence", 0.0)
    if (res.get("detection") or {}).get("auto") and conf < 0.55:
        return None, "rejected: outline uncertain (%d%%)" % int(conf * 100)
    if float(res.get("glare_pct") or 0.0) > 6.0:
        return None, "rejected: %.1f%% glare" % float(res["glare_pct"])

    metrics = res["metrics"]
    cent = scales.centering_measure(res["rect"]["w"], res["rect"]["h"], res["frame"])
    return {
        "centering": float(cent["deviation"]),
        "corners": max(float(v.get("severity", 0.0)) for v in metrics["corners"].values()),
        "edges": max(float(v.get("severity", 0.0)) for v in metrics["edges"].values()),
        "surface": float(metrics["surface"].get("severity", 0.0)),
        "sharpness": round(acutance(res.get("rectified", "")), 2),
    }, "ok"


def read_labels(path: str):
    rows = []
    with open(path, "r", encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            if not row:
                continue
            name = (row.get("file") or row.get("image") or "").strip()
            if not name or name.startswith("#"):
                continue
            item = {"file": name, "side": (row.get("side") or "front").strip().lower() or "front"}
            for metric in ("centering", "corners", "edges", "surface"):
                value = (row.get(metric) or "").strip()
                item[metric] = float(value) if value else None
            rows.append(item)
    return rows


def template(images_dir: str, out_path: str):
    names = sorted(
        f for f in os.listdir(images_dir)
        if f.lower().endswith((".jpg", ".jpeg", ".png", ".webp"))
    )
    with open(out_path, "w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(FIELDS)
        for name in names:
            writer.writerow([name, "front", "", "", "", ""])
    print("wrote %s with %d photo(s); fill in the BGS subgrades and run again" % (out_path, len(names)))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Fit a grading profile from BGS-graded card photos.")
    ap.add_argument("--images", required=True, help="folder holding the card photos")
    ap.add_argument("--labels", help="CSV of file,side,centering,corners,edges,surface")
    ap.add_argument("--out", default=os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "calibration.json"))
    ap.add_argument(
        "--min-sharpness",
        type=float,
        default=0.0,
        help="absolute sharpness floor; by default the cut is relative to your own batch (55%% of the median)",
    )
    ap.add_argument("--scale", default="bgs", choices=sorted(scales.CENTERING_BANDS))
    ap.add_argument("--template", action="store_true", help="write a blank labels CSV for the folder and exit")
    args = ap.parse_args(argv)

    if not os.path.isdir(args.images):
        print("no such folder: %s" % args.images, file=sys.stderr)
        return 2
    if args.template:
        template(args.images, args.labels or "labels.csv")
        return 0
    if not args.labels:
        print("--labels is required (or use --template to create one)", file=sys.stderr)
        return 2

    rows = read_labels(args.labels)
    if not rows:
        print("no labelled rows in %s" % args.labels, file=sys.stderr)
        return 2

    measured = []
    skipped = []
    for row in rows:
        path = os.path.join(args.images, row["file"])
        features, note = measure(path, row["side"])
        if features is None:
            skipped.append("%s (%s): %s" % (row["file"], row["side"], note))
            continue
        measured.append((row, features))

    # sharpness is only comparable within one batch, so the cut is relative to the
    # sharpest cards here as well as to the app's own softness warning
    sharpness = [f["sharpness"] for _, f in measured if f.get("sharpness") is not None]
    cut = args.min_sharpness
    if sharpness:
        cut = max(cut, 0.55 * float(np.median(sharpness)))
    collected = {"centering": [], "corners": [], "edges": [], "surface": []}
    for row, features in measured:
        sharp = features.get("sharpness")
        if sharp is not None and float(sharp) < cut:
            skipped.append("%s (%s): rejected: blurry (sharpness %s < %.1f)" % (row["file"], row["side"], sharp, cut))
            continue
        for metric in collected:
            if row[metric] is not None:
                collected[metric].append((row[metric], features[metric]))

    print("read %d row(s); %d measured; %d skipped (sharpness cut %.1f)" % (
        len(rows), len(rows) - len(skipped), len(skipped), cut))
    for line in skipped:
        print("  skip " + line)

    profile = {
        "version": 1,
        "created": dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat(),
        "scale": args.scale,
        "source": {
            "cards": len(rows) - len(skipped),
            "rows": len(rows),
            "skipped": len(skipped),
            "min_sharpness": args.min_sharpness,
        },
        "wear": {},
        "centering": {},
        "detail": {},
    }

    ok = True
    for metric in ("corners", "edges", "surface"):
        fitted = fit_metric(collected[metric])
        if not fitted:
            print(
                "%s: not enough to fit (need 3 cards at the top grade and at least "
                "two grades) - keeping the built-in scale" % metric
            )
            ok = False
            continue
        bands, zero, detail = fitted
        profile["wear"][metric] = {"zero": round(zero, 3), "bands": [[round(u, 3), g] for u, g in bands]}
        profile["detail"][metric] = detail
        print("\n%s: %d sample(s), zero point %.2f, %d bands" % (metric, len(collected[metric]), zero, len(bands)))
        top_grade = max(g for _, g in bands)
        print("  a card measuring %.2f or less now grades %s" % (bands[0][0], top_grade))
        for upper, grade in bands[:6]:
            print("    <= %6.2f -> %s" % (upper, grade))

    cent_samples = collected["centering"]
    if len({float(g) for g, _ in cent_samples}) < 2 or sum(1 for g, _ in cent_samples if g == max(g for g, _ in cent_samples)) < 3:
        if cent_samples:
            print("\ncentering: needs 3 cards at the top grade and two grades - keeping the built-in bands")
        cent_samples = []
    if cent_samples:
        anchors = {}
        by_grade = {}
        for grade, dev in cent_samples:
            by_grade.setdefault(float(grade), []).append(float(dev))
        for grade in sorted(by_grade, reverse=True):
            anchors[grade] = _median(by_grade[grade])
        order = sorted(anchors, reverse=True)
        pooled = _pooled([anchors[g] for g in order])
        curve = _interpolate({g: v for g, v in zip(order, pooled)}, floor=0.0)
        grades = [g for g in LADDER if g <= max(order)]
        bands = []
        previous = -1.0
        for i, grade in enumerate(grades):
            if i + 1 < len(grades):
                nxt = curve[grades[i + 1]]
                upper = curve[grade] + 0.5 * (nxt - curve[grade])
            else:
                upper = curve[grade] + max(1.0, 0.25 * curve[grade])
            upper = max(upper, curve[grade] + 0.05, previous + 0.05)
            bands.append([round(upper, 3), grade])
            previous = upper
        profile["centering"][args.scale] = bands
        profile["detail"]["centering"] = {
            ("%g" % g): round(_median(by_grade[g]), 3) for g in sorted(by_grade, reverse=True)
        }
        print("\ncentering: %d sample(s), %d bands" % (len(cent_samples), len(bands)))
        for upper, grade in bands[:6]:
            print("    <= %6.2f pts -> %s" % (upper, grade))

    if not profile["wear"] and not profile["centering"]:
        print("\nnothing could be fitted - no profile written", file=sys.stderr)
        return 1

    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump(profile, fh, indent=2)
        fh.write("\n")
    print("\nwrote %s" % args.out)
    if not ok:
        print("note: some subgrades kept their built-in scale because there were no labels for them")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
