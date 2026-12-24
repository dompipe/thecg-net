"""Make the two phone web app icons in static/icons/."""

from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "static" / "icons"


def draw(size: int) -> Image.Image:
    img = Image.new("RGB", (size, size), "#0f1219")
    d = ImageDraw.Draw(img)
    u = size / 28.0
    d.rounded_rectangle([4 * u, 2 * u, 24 * u, 26 * u], radius=3 * u,
                        outline="#3a4254", width=max(2, int(round(1.5 * u))))
    d.rounded_rectangle([7 * u, 5 * u, 21 * u, 23 * u], radius=1.5 * u,
                        outline="#ffb020", width=max(2, int(round(1.6 * u))))
    w = max(2, int(round(1.8 * u)))
    d.line([14 * u, 9 * u, 14 * u, 19 * u], fill="#5cc8ff", width=w)
    d.line([9 * u, 14 * u, 19 * u, 14 * u], fill="#5cc8ff", width=w)
    return img


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for size in (192, 512):
        draw(size).save(OUT / ("icon-%d.png" % size), "PNG")
    print("icons written")


if __name__ == "__main__":
    main()
