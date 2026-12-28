import unittest
from pathlib import Path

from grader import border_id

ROOT = Path(__file__).resolve().parents[1]


class TrainAndIdentifyTest(unittest.TestCase):
    def test_one_image_per_group_and_matching_outline(self):
        entries = [
            {"sport": "pokemon", "year": "1999", "maker": "Wizards of the Coast",
             "image": ROOT / "samples" / "pokemon-56.png"},
            {"sport": "pokemon", "year": "1999", "maker": "Wizards of the Coast",
             "image": ROOT / "samples" / "pokemon-82.png"},
            {"sport": "sports", "year": "1986", "maker": "Fleer",
             "image": ROOT / "samples" / "sports-107.png"},
        ]
        model = border_id.train(entries)
        self.assertEqual(len(model["labels"]), 2)
        got = border_id.identify(ROOT / "samples" / "pokemon-56.png", model=model)
        self.assertTrue(got["known"])
        self.assertEqual((got["sport"], got["year"], got["maker"]),
                         ("pokemon", "1999", "wizards of the coast"))

    def test_extract_has_colourless_outline(self):
        got = border_id.extract_outline(ROOT / "samples" / "magic-68.png")
        self.assertEqual(got["outline"].shape, (border_id.OUTLINE_H, border_id.OUTLINE_W))
        self.assertEqual(got["outline"].dtype, bool)
        self.assertTrue(got["outline"].any())
        self.assertLess(got["box"][0], got["box"][2])
        self.assertLess(got["box"][1], got["box"][3])


if __name__ == "__main__":
    unittest.main()
