import tempfile
import unittest
from pathlib import Path

from grader import border_id
from tools import border_id as tool

ROOT = Path(__file__).resolve().parents[1]


class ConsoleParseTest(unittest.TestCase):
    def test_year_maker_and_sport_are_read(self):
        got = tool.parse_console("Basketball Cards 1986 Fleer Sticker", "basketball-cards")
        self.assertEqual(got["sport"], "basketball")
        self.assertEqual(got["year"], "1986")
        self.assertEqual(got["maker"], "Fleer")

    def test_makers_with_more_than_one_word(self):
        got = tool.parse_console("Baseball Cards 1989 Upper Deck", "baseball-cards")
        self.assertEqual(got["maker"], "Upper Deck")
        got = tool.parse_console("Hockey Cards 1984 O-Pee-Chee", "hockey-cards")
        self.assertEqual(got["maker"], "O-Pee-Chee")

    def test_no_year_is_ignored(self):
        self.assertIsNone(tool.parse_console("Basketball Cards Fleer", "basketball-cards"))


class RateLimitTest(unittest.TestCase):
    def test_ten_requests_a_minute(self):
        now = {"t": 0.0}
        slept = []

        def clock():
            return now["t"]

        def sleep(seconds):
            slept.append(seconds)
            now["t"] += seconds

        with tempfile.TemporaryDirectory() as tmp:
            limiter = tool.RateLimiter(Path(tmp) / "rate.json", clock=clock, sleep=sleep)
            self.assertEqual(limiter.per_minute, 10)
            for _ in range(10):
                limiter.acquire()
            self.assertEqual(slept, [])
            limiter.acquire()
            self.assertEqual(len(slept), 1)
            self.assertGreaterEqual(now["t"], 60.0)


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
