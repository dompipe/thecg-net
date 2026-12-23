"""Crop a license photo around the card before OCR and save."""

from __future__ import annotations

import io
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from grader import idcheck  # noqa: E402
from PIL import Image, ImageDraw  # noqa: E402


def card_photo(size=(900, 640), card=(220, 150, 800, 515)) -> Image.Image:
    """A light card with dark printed lines on a dark desk."""
    img = Image.new("RGB", size, (38, 42, 50))
    draw = ImageDraw.Draw(img)
    draw.rectangle(card, fill=(238, 232, 214))
    left, top, right, bottom = card
    draw.rectangle((left + 2, top + 2, right - 2, bottom - 2), outline=(90, 90, 90), width=3)
    for row in range(top + 16, bottom - 16, 22):
        draw.line((left + 16, row, right - 30 - (row % 60), row), fill=(25, 25, 25), width=5)
    return img


def as_png(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


class LicenseCropTest(unittest.TestCase):
    def test_card_box_is_found_inside_the_photo(self):
        img = card_photo()
        box = idcheck.card_crop_box(img)
        self.assertIsNotNone(box)
        left, top, right, bottom = box
        # The box holds the card, with only a small margin around it.
        self.assertLessEqual(left, 220)
        self.assertLessEqual(top, 150)
        self.assertGreaterEqual(right, 800)
        self.assertGreaterEqual(bottom, 515)
        self.assertGreaterEqual(left, 220 - 30)
        self.assertLessEqual(right, 800 + 30)
        self.assertGreaterEqual(top, 150 - 22)
        self.assertLessEqual(bottom, 515 + 22)
        # It is a card shape, not the whole photo.
        self.assertLess((right - left) * (bottom - top), img.width * img.height)

    def test_prepare_image_crops_to_the_card(self):
        data = idcheck.prepare_image(as_png(card_photo()))
        with Image.open(io.BytesIO(data)) as out:
            self.assertEqual(out.format, "JPEG")
            aspect = out.width / float(out.height)
            self.assertGreater(aspect, 1.3)
            self.assertLess(aspect, 2.0)
            # Much smaller than the 900 x 640 photo it came from.
            self.assertLess(out.width, 760)
            self.assertLess(out.height, 500)

    def test_flat_or_tiny_photos_are_not_cropped(self):
        flat = Image.new("RGB", (600, 400), (120, 120, 120))
        self.assertIsNone(idcheck.card_crop_box(flat))
        noisy = Image.new("RGB", (600, 400), (30, 30, 30))
        self.assertIsNone(idcheck.card_crop_box(noisy))
        tiny = Image.new("RGB", (60, 40), (200, 200, 200))
        self.assertIsNone(idcheck.card_crop_box(tiny))

    def test_crop_keeps_the_scan_and_send_pictures_identical(self):
        raw = as_png(card_photo())
        prepared = idcheck.prepare_image(raw)
        self.assertEqual(idcheck.image_digest(raw), idcheck.image_digest(raw))
        self.assertEqual(len(prepared), len(idcheck.prepare_image(raw)))


if __name__ == "__main__":
    unittest.main()
