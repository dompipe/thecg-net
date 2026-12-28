"""Collect border samples, train the small border identifier, and identify cards.

    py -3 tools/border_id.py collect --max-new 50
    py -3 tools/border_id.py train
    py -3 tools/border_id.py identify card.jpg
    py -3 tools/border_id.py show card.jpg --outline outline.png

Sports Card Pro is read at no more than 10 requests a minute. One card image
is kept for each sport, year and maker group. The trained gallery stores only
colourless outline maps in border_model.json.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from grader import border_id, imaging  # noqa: E402

SITE = "https://www.sportscardspro.com"
SEARCH_URL = SITE + "/api/search?q=%s"
USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
QUERIES = (
    "Basketball Cards", "Baseball Cards", "Football Cards", "Hockey Cards",
    "Soccer Cards", "Racing Cards", "Wrestling Cards", "Golf Cards",
    "Tennis Cards", "Boxing Cards",
)
MAKERS = (
    "Upper Deck", "O-Pee-Chee", "Wizards of the Coast", "Press Pass",
    "Collect-A-Card", "Action Packed", "SkyBox", "Pro Set", "ProCards",
    "Allen & Ginter", "Stadium Club", "Playoff", "Pacific", "Bowman", "Topps",
    "Fleer", "Panini", "Donruss", "Score", "Hoops", "Leaf", "Star", "Classic",
    "Courtside", "Rittenhouse", "Cryptozoic", "Konami", "Bandai", "Hasbro",
    "Goudey", "Play Ball", "Chicle", "Mayo", "Post", "Hostess", "Bazooka",
    "Cracker Jack",
)
MAKER_CANON = {name.lower(): name for name in MAKERS}
PER_MINUTE = 10          # network requests per 60 seconds
WINDOW_SECONDS = 60.0
DEFAULT_DATA = ROOT / "data" / "border_id"


class RateLimiter:
    """Allow at most PER_MINUTE requests in any rolling 60-second window."""

    def __init__(self, path: Path, per_minute: int = PER_MINUTE,
                 window: float = WINDOW_SECONDS, clock=time.time, sleep=time.sleep):
        self.path = Path(path)
        self.per_minute = max(1, int(per_minute))
        self.window = float(window)
        self.clock = clock
        self.sleep = sleep
        self.events = self._load()

    def _load(self) -> list[float]:
        try:
            rows = json.loads(self.path.read_text(encoding="utf-8"))
            return [float(v) for v in rows if isinstance(v, (int, float))]
        except (OSError, ValueError, TypeError):
            return []

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(json.dumps(self.events), encoding="utf-8")
        tmp.replace(self.path)

    def acquire(self) -> None:
        """Wait for a free slot, then record this request."""
        while True:
            now = self.clock()
            self.events = [t for t in self.events if now - t < self.window]
            if len(self.events) < self.per_minute:
                self.events.append(now)
                self._save()
                return
            wait = self.window - (now - min(self.events))
            self.sleep(max(0.05, wait))


def clean_maker(text: str) -> str:
    """Maker name from the console text after the year."""
    tail = re.sub(r"^[-–/]\d{2,4}\b", "", str(text or "").strip()).strip(" -")
    lowered = tail.lower()
    best = None
    for name in MAKERS:
        pos = lowered.find(name.lower())
        if pos >= 0 and (best is None or pos < best[0]):
            best = (pos, name)
    if best:
        return best[1]
    word = re.split(r"[\s/(,]+", tail.strip())[0] if tail.strip() else ""
    return word[:1].upper() + word[1:].lower() if word else ""


def parse_console(console: str, category: str) -> dict | None:
    """Sport, year and maker from a Sports Card Pro console name."""
    text = str(console or "").strip()
    category = str(category or "").strip().lower()
    sport = category[:-6] if category.endswith("-cards") else category
    sport = sport.replace("-", " ").strip()
    match = re.search(r"\b(19|20)\d{2}\b", text)
    if not sport or not match:
        return None
    year = match.group(0)
    maker = clean_maker(text[match.end():])
    if not maker:
        return None
    return {"sport": sport, "year": year, "maker": maker, "console": text}


def fetch_bytes(url: str, timeout: int = 25) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as res:
        return res.read(8 * 1024 * 1024)


def _load_manifest(path: Path) -> list[dict]:
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return rows if isinstance(rows, list) else []


def _save_manifest(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(rows, indent=2), encoding="utf-8")
    tmp.replace(path)


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(text or "").lower()).strip("-") or "unknown"


def collect(data_dir: Path, max_new: int = 50, queries=QUERIES,
            fetch=fetch_bytes, limiter: RateLimiter | None = None,
            log=print) -> dict:
    """Find one image per sport/year/maker group and save it."""
    data_dir = Path(data_dir)
    images_dir = data_dir / "images"
    manifest_path = data_dir / "samples.json"
    rows = _load_manifest(manifest_path)
    seen = {border_id.label_key(row) for row in rows}
    limiter = limiter or RateLimiter(data_dir / "rate.json")
    added, skipped = 0, 0
    stop = False
    for query in queries:
        if stop:
            break
        try:
            limiter.acquire()
            data = json.loads(fetch(SEARCH_URL % urllib.parse.quote(query)).decode("utf-8"))
        except Exception as exc:  # noqa: BLE001 - a failed query is skipped
            log("query failed: %s (%s)" % (query, exc))
            continue
        products = data.get("products") if isinstance(data, dict) else None
        for product in products or []:
            if stop or added >= max_new:
                stop = True
                break
            if not isinstance(product, dict):
                continue
            name = str(product.get("productName") or "")
            image_url = str(product.get("imageUri") or "")
            if not image_url or "[" in name:
                continue
            label = parse_console(product.get("consoleName"), product.get("category"))
            if not label:
                continue
            group = border_id.label_key(label)
            if group in seen:
                continue
            try:
                limiter.acquire()
                raw = fetch(image_url)
                got = border_id.extract_outline(raw)
            except Exception as exc:  # noqa: BLE001 - bad sample skipped
                skipped += 1
                log("skip %s %s %s: %s" % (label["sport"], label["year"], label["maker"], exc))
                continue
            if got["quality"] < border_id.MIN_QUALITY:
                skipped += 1
                continue
            product_id = re.sub(r"[^a-z0-9_-]+", "-", str(product.get("id") or "0"))
            rel = Path("images") / _slug(label["sport"]) / _slug(label["year"]) \
                / _slug(label["maker"]) / (product_id + ".jpg")
            target = data_dir / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(raw)
            rows.append({
                "sport": label["sport"], "year": label["year"], "maker": label["maker"],
                "console": label["console"], "product": name,
                "product_id": str(product.get("id") or ""),
                "image_url": image_url,
                "source_url": SITE + "/game/" + urllib.parse.quote(str(product.get("id") or "")),
                "file": rel.as_posix(),
                "peels": got.get("peels", 0),
                "box": list(got["box"]),
                "quality": got["quality"],
            })
            seen.add(group)
            added += 1
            _save_manifest(manifest_path, rows)
            log("[%d/%d] %s %s %s  %s" % (
                added, max_new, label["sport"], label["year"], label["maker"], name))
    return {"added": added, "skipped": skipped, "total": len(rows),
            "groups": len({border_id.label_key(r) for r in rows})}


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
    p_collect = sub.add_parser("collect", help="collect one image per sport, year and maker")
    p_collect.add_argument("--max-new", type=int, default=50)
    p_collect.add_argument("--data", default=str(DEFAULT_DATA))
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

    if args.command == "collect":
        result = collect(Path(args.data), max_new=args.max_new)
        print("done: added %d, skipped %d, images %d, groups %d" % (
            result["added"], result["skipped"], result["total"], result["groups"]))
        return 0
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
