"""The picture search: pictures of a lower-grade card, and what they say."""

import io
import json
import os
import shutil
import sys
import tempfile
import unittest
import unittest.mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

import daily_tens  # noqa: E402
from grader import card_prices, photo_refs  # noqa: E402

GOOD = {"items": [{"link": "https://img.example/a.jpg",
                   "image": {"thumbnailLink": "https://img.example/a-t.jpg"},
                   "title": "Fleer 107"}]}
BRAVE = {"results": [{"properties": {"url": "https://img.example/b.jpg"},
                      "thumbnail": {"src": "https://img.example/b-t.jpg"},
                      "title": "Fleer 107"}]}


class ProviderTest(unittest.TestCase):
    def setUp(self):
        self.saved = {name: os.environ.pop(name, None)
                      for name in (photo_refs.GOOGLE_KEY, photo_refs.GOOGLE_CX,
                                   photo_refs.BRAVE_KEY, photo_refs.GROQ_KEY,
                                   photo_refs.GROQ_ALT_KEY)}

    def tearDown(self):
        for name, value in self.saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value

    def test_no_key_means_no_search(self):
        self.assertEqual(photo_refs.provider(), "")
        with self.assertRaises(photo_refs.PhotoRefsError) as caught:
            photo_refs.photos("Fleer 107 card")
        self.assertIn(photo_refs.GOOGLE_KEY, str(caught.exception))

    def test_google_is_asked_first(self):
        os.environ[photo_refs.GOOGLE_KEY] = "k"
        os.environ[photo_refs.GOOGLE_CX] = "cx"
        self.assertEqual(photo_refs.provider(), "google")
        os.environ[photo_refs.BRAVE_KEY] = "b"
        self.assertEqual(photo_refs.provider(), "google")

    def test_brave_is_the_fallback(self):
        os.environ[photo_refs.BRAVE_KEY] = "b"
        self.assertEqual(photo_refs.provider(), "brave")

    def test_groq_is_the_last_fallback(self):
        os.environ[photo_refs.GROQ_KEY] = "g"
        self.assertEqual(photo_refs.provider(), "groq")
        os.environ[photo_refs.BRAVE_KEY] = "b"
        self.assertEqual(photo_refs.provider(), "brave")

    def test_a_google_key_alone_is_not_a_search(self):
        os.environ[photo_refs.GOOGLE_KEY] = "k"
        self.assertEqual(photo_refs.provider(), "")


class SearchTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.saved = {name: os.environ.get(name) for name in
                      (photo_refs.GOOGLE_KEY, photo_refs.GOOGLE_CX, photo_refs.BRAVE_KEY,
                       photo_refs.GROQ_KEY, photo_refs.GROQ_ALT_KEY,
                       photo_refs.CACHE_ENV)}
        os.environ[photo_refs.CACHE_ENV] = self.root
        os.environ[photo_refs.GOOGLE_KEY] = "k"
        os.environ[photo_refs.GOOGLE_CX] = "cx"
        os.environ.pop(photo_refs.BRAVE_KEY, None)
        os.environ.pop(photo_refs.GROQ_KEY, None)
        os.environ.pop(photo_refs.GROQ_ALT_KEY, None)

    def tearDown(self):
        for name, value in self.saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        shutil.rmtree(self.root, ignore_errors=True)

    def test_a_google_answer_is_read_as_pictures(self):
        with unittest.mock.patch.object(photo_refs, "_get_json", return_value=GOOD):
            found = photo_refs.photos("Fleer 107 card")
        self.assertEqual([p["url"] for p in found], ["https://img.example/a.jpg"])
        self.assertEqual(found[0]["thumb"], "https://img.example/a-t.jpg")

    def test_one_query_costs_one_search_a_day(self):
        with unittest.mock.patch.object(photo_refs, "_get_json", return_value=GOOD) as get:
            photo_refs.photos("Fleer 107 card")
            photo_refs.photos("Fleer 107 card")
        self.assertEqual(get.call_count, 1)
        self.assertTrue(os.listdir(self.root))

    def test_a_brave_answer_is_read_as_pictures(self):
        os.environ.pop(photo_refs.GOOGLE_KEY, None)
        os.environ.pop(photo_refs.GOOGLE_CX, None)
        os.environ[photo_refs.BRAVE_KEY] = "b"
        with unittest.mock.patch.object(photo_refs, "_get_json", return_value=BRAVE):
            found = photo_refs.photos("Fleer 107 card")
        self.assertEqual([p["url"] for p in found], ["https://img.example/b.jpg"])

    def test_a_groq_answer_is_read_as_pictures(self):
        os.environ.pop(photo_refs.GOOGLE_KEY, None)
        os.environ.pop(photo_refs.GOOGLE_CX, None)
        os.environ.pop(photo_refs.BRAVE_KEY, None)
        os.environ[photo_refs.GROQ_KEY] = "g"
        answer = json.dumps({"photos": [
            {"url": "https://img.example/c.jpg",
             "thumb": "https://img.example/c-t.jpg", "title": "Fleer 107"},
            {"url": "javascript:alert(1)", "title": "bad"},
            {"url": "https://img.example/c.jpg", "title": "copy"},
        ]})
        with unittest.mock.patch.object(card_prices, "groq_chat",
                                         return_value=answer) as chat:
            found = photo_refs.photos("Fleer 107 card", 3)
        self.assertEqual([p["url"] for p in found], ["https://img.example/c.jpg"])
        self.assertEqual(found[0]["thumb"], "https://img.example/c-t.jpg")
        self.assertEqual(found[0]["title"], "Fleer 107")
        self.assertEqual(chat.call_count, 1)
        prompt = chat.call_args.args[0][0]["content"]
        self.assertIn("Fleer 107 card", prompt)
        self.assertIn("browser_search", prompt)
        self.assertIn("direct image", prompt)

    def test_a_groq_error_is_a_reason(self):
        os.environ.pop(photo_refs.GOOGLE_KEY, None)
        os.environ.pop(photo_refs.GOOGLE_CX, None)
        os.environ.pop(photo_refs.BRAVE_KEY, None)
        os.environ[photo_refs.GROQ_KEY] = "g"
        with unittest.mock.patch.object(
                card_prices, "groq_chat",
                side_effect=card_prices.PriceError("Groq rate limit reached")):
            with self.assertRaises(photo_refs.PhotoRefsError) as caught:
                photo_refs.photos("Fleer 107 card")
        self.assertIn("rate limit", str(caught.exception))

    def test_a_refused_key_is_a_reason(self):
        error = photo_refs.urllib.error.HTTPError("u", 403, "no", {}, io.BytesIO(b""))
        with unittest.mock.patch.object(photo_refs.urllib.request, "urlopen", side_effect=error):
            with self.assertRaises(photo_refs.PhotoRefsError) as caught:
                photo_refs.photos("Fleer 107 card")
        self.assertIn("key", str(caught.exception))


class ImageTest(unittest.TestCase):
    def test_an_address_that_is_not_the_web_is_refused(self):
        with self.assertRaises(photo_refs.PhotoRefsError):
            photo_refs.image_bytes("file:///C:/card.jpg")

    def test_a_picture_is_read_into_memory(self):
        answer = unittest.mock.MagicMock()
        answer.__enter__ = lambda self: self
        answer.__exit__ = lambda *a: False
        answer.read = lambda size: b"picture"
        with unittest.mock.patch.object(photo_refs.urllib.request, "urlopen", return_value=answer):
            self.assertEqual(photo_refs.image_bytes("https://img.example/a.jpg"), b"picture")

    def test_a_picture_that_is_too_large_is_refused(self):
        answer = unittest.mock.MagicMock()
        answer.__enter__ = lambda self: self
        answer.__exit__ = lambda *a: False
        answer.read = lambda size: b"x" * 5
        with unittest.mock.patch.object(photo_refs, "MAX_BYTES", 4), \
                unittest.mock.patch.object(photo_refs.urllib.request, "urlopen", return_value=answer):
            with self.assertRaises(photo_refs.PhotoRefsError):
                photo_refs.image_bytes("https://img.example/a.jpg")


class QueryTest(unittest.TestCase):
    def test_the_query_names_the_card_and_the_grade_on_the_label(self):
        card = {"name": "Terry Teagle", "set": "Base Set", "release": "Fleer",
                "number": "107", "year": "1986-87"}
        said = photo_refs.query_of(card, {"company": "BGS", "grade": "8"})
        self.assertEqual(said, "Terry Teagle Fleer Base Set 1986-87 #107 card BGS 8")

    def test_a_card_with_no_name_is_found_by_its_set(self):
        said = photo_refs.query_of({"set": "Base Set", "release": "Fleer",
                                    "number": "107", "year": "1986-87"})
        self.assertEqual(said, "Fleer Base Set 1986-87 #107 card")


class GradeTest(unittest.TestCase):
    def test_the_nearest_listed_grade_below_the_measurement(self):
        grades = [{"grade": "10", "company": "BGS"}, {"grade": "8", "company": "BGS"},
                  {"grade": "6", "company": "BGS"}]
        self.assertEqual(daily_tens.nearest_grade(grades, 8.5)["grade"], "8")

    def test_the_nearest_grade_when_none_is_below(self):
        grades = [{"grade": "9", "company": "BGS"}, {"grade": "7", "company": "BGS"}]
        self.assertEqual(daily_tens.nearest_grade(grades, 3.0)["grade"], "7")

    def test_no_grade_listed_is_no_answer(self):
        self.assertIsNone(daily_tens.nearest_grade([], 8.5))


class ReferenceCheckTest(unittest.TestCase):
    def rows(self, grade=8.5, corner=0.30):
        return [{"game": "sports", "number": "107", "set": "1986-87 Fleer", "year": "1986",
                 "grade": grade,
                 "severity": {"corners": corner, "edges": 0.30, "surface": 0.30,
                              "centering": 4.0}}]

    def refs(self):
        return [{"game": "sports", "number": "107",
                 "cardsight": {"name": "Terry Teagle", "release": "Fleer", "year": "1986-87",
                               "grades": [{"company": "BGS", "grade": "8", "price": 12.0}]}}]

    def test_the_card_is_set_against_the_pictures_of_its_lower_grade(self):
        def search(query, take):
            self.assertIn("Terry Teagle", query)
            self.assertIn("BGS 8", query)
            return [{"url": "https://img.example/%d.jpg" % i} for i in range(3)]

        def measure(raw, game):
            return {"severity": {"corners": 0.10, "edges": 0.10, "surface": 0.10}}

        out = daily_tens.reference_check(self.rows(), self.refs(), search=search,
                                         download=lambda url: b"x", measure=measure)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["photos"], 3)
        self.assertEqual(out[0]["against"]["grade"], "8")
        self.assertEqual(out[0]["reads"], "worse")

    def test_a_copy_that_wears_like_the_pictures_reads_the_same(self):
        def measure(raw, game):
            return {"severity": {"corners": 0.30, "edges": 0.30, "surface": 0.30}}

        out = daily_tens.reference_check(self.rows(), self.refs(),
                                         search=lambda q, n: [{"url": "https://i/1.jpg"}],
                                         download=lambda url: b"x", measure=measure)
        self.assertEqual(out[0]["reads"], "same")

    def test_a_search_that_fails_is_a_note(self):
        def search(query, take):
            raise photo_refs.PhotoRefsError("no picture search key")

        out = daily_tens.reference_check(self.rows(), self.refs(), search=search)
        self.assertEqual(len(out), 1)
        self.assertIn("no picture search key", out[0]["note"])
        self.assertNotIn("against", out[0])

    def test_a_reference_ten_is_not_searched(self):
        out = daily_tens.reference_check(self.rows(grade=10.0), self.refs(),
                                         search=lambda q, n: [])
        self.assertEqual(out, [])

    def test_a_run_never_passes_its_own_limit(self):
        rows = []
        for i in range(20):
            rows.append({"game": "magic", "number": str(i), "grade": 8.0,
                         "severity": {"corners": 1.0, "edges": 1.0, "surface": 1.0}})
        calls = {"n": 0}

        def search(query, take):
            calls["n"] += 1
            return []

        daily_tens.reference_check(rows, [], limit=3, search=search)
        self.assertEqual(calls["n"], 3)


class CalibrationTest(unittest.TestCase):
    """A wear reading placed between the two ends a game's pictures measured."""

    def anchors(self):
        return {"high": {"wear": 0.10}, "low": {"wear": 0.40, "grade": "7"}}

    def test_a_reading_between_the_two_ends(self):
        self.assertEqual(daily_tens.calibrated_grade(0.25, self.anchors()), 8.5)

    def test_a_reading_at_the_top_is_a_ten(self):
        self.assertEqual(daily_tens.calibrated_grade(0.02, self.anchors()), 10.0)

    def test_a_reading_at_the_bottom_is_the_bottom_grade(self):
        self.assertEqual(daily_tens.calibrated_grade(0.90, self.anchors()), 7.0)

    def test_an_unmeasured_scale_is_not_used(self):
        self.assertIsNone(daily_tens.calibrated_grade(0.2, None))
        self.assertIsNone(daily_tens.calibrated_grade(0.2, {"high": {}, "low": {}}))

    def test_a_scale_the_wrong_way_round_is_not_used(self):
        turned = {"high": {"wear": 0.40}, "low": {"wear": 0.10, "grade": "7"}}
        self.assertIsNone(daily_tens.calibrated_grade(0.2, turned))

    def test_the_low_grade_is_the_listed_one_nearest_seven(self):
        grades = [{"grade": "10"}, {"grade": "4"}, {"grade": "8.5"}]
        self.assertEqual(daily_tens._low_grade(grades), "8.5")
        self.assertEqual(daily_tens._low_grade([]), "7")


class AnchorTest(unittest.TestCase):
    def rows(self):
        return [{"game": "sports", "number": "107", "set": "1986-87 Fleer", "year": "1986",
                 "grade": 9.5, "reference_ten": True,
                 "severity": {"corners": 0.0, "edges": 3.3, "surface": 0.0}}]

    def refs(self):
        return [{"game": "sports", "number": "107",
                 "cardsight": {"name": "Terry Teagle", "release": "Fleer", "year": "1986-87",
                               "grades": [{"company": "BGS", "grade": "10"},
                                          {"company": "BGS", "grade": "4"},
                                          {"company": "BGS", "grade": "7"}]}}]

    def test_both_ends_are_read_from_pictures_of_the_ten_card(self):
        asked = []

        def search(query, take):
            asked.append(query)
            return [{"url": "https://i/h.jpg" if "BGS 10" in query else "https://i/l.jpg"}]

        def measure(raw, game):
            wear = 0.05 if raw == b"high" else 0.45
            return {"severity": {"corners": wear, "edges": wear, "surface": wear}}

        ends = daily_tens.photo_anchors(self.rows(), self.refs(), search=search,
                                         download=lambda url: b"high" if url.endswith("h.jpg") else b"low",
                                         measure=measure)
        self.assertEqual(len(asked), 2)
        self.assertIn("BGS 10", asked[0])
        self.assertIn("BGS 7", asked[1])
        self.assertAlmostEqual(ends["sports"]["high"]["wear"], 0.05, 3)
        self.assertAlmostEqual(ends["sports"]["low"]["wear"], 0.45, 3)
        self.assertEqual(ends["sports"]["low"]["grade"], "7")

    def test_a_search_that_fails_leaves_that_end_unmeasured(self):
        def search(query, take):
            raise photo_refs.PhotoRefsError("no picture search key")

        ends = daily_tens.photo_anchors(self.rows(), self.refs(), search=search)
        self.assertIsNone(ends["sports"]["high"].get("wear"))
        self.assertIn("no picture search key", ends["sports"]["high"]["note"])
        self.assertIsNone(daily_tens.calibrated_grade(0.2, ends["sports"]))

    def test_only_the_ten_card_of_a_game_gives_the_ends(self):
        rows = self.rows()
        rows[0]["reference_ten"] = False
        ends = daily_tens.photo_anchors(rows, self.refs(), search=lambda q, n: [])
        self.assertEqual(ends, {})


class CalibrationInRunTest(unittest.TestCase):
    """The run places the cards below each ten between the ends its pictures gave."""

    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.grade = unittest.mock.patch.object(
            daily_tens, "grade_path",
            return_value={"grade": 9.0, "subgrades": {"corners": 9.0},
                          "severity": {"corners": 0.25, "edges": 0.25, "surface": 0.25},
                          "measurable": True, "needs_review": False})
        self.grade.start()
        self.ends = {game: {"high": {"wear": 0.10, "photos": 2},
                            "low": {"wear": 0.40, "grade": "7", "photos": 2}}
                     for game in daily_tens.GAMES}
        self.patches = [
            unittest.mock.patch.object(photo_refs, "provider", return_value="google"),
            unittest.mock.patch.object(daily_tens, "photo_anchors", return_value=self.ends),
            unittest.mock.patch.object(daily_tens, "reference_check", return_value=[]),
        ]
        for patch in self.patches:
            patch.start()

    def tearDown(self):
        for patch in self.patches:
            patch.stop()
        self.grade.stop()
        shutil.rmtree(self.root, ignore_errors=True)

    def test_the_ten_cards_keep_their_grade_and_the_others_are_placed(self):
        report = daily_tens.run(day=daily_tens.dt.date(2026, 12, 10), root=self.root)
        heroes = [r for r in report["cards"] if r["reference_ten"]]
        others = [r for r in report["cards"] if not r["reference_ten"]]
        self.assertEqual(len(heroes), 3)
        self.assertEqual(len(others), 7)
        self.assertEqual([r["grade"] for r in heroes], [9.0] * 3)
        self.assertEqual([r["grade"] for r in others], [8.5] * 7)
        self.assertEqual([r["measured_grade"] for r in others], [9.0] * 7)
        self.assertEqual(sorted(report["anchors"]), sorted(daily_tens.GAMES))


class ReportTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.saved = {name: os.environ.pop(name, None)
                      for name in (photo_refs.GOOGLE_KEY, photo_refs.GOOGLE_CX,
                                   photo_refs.BRAVE_KEY, photo_refs.GROQ_KEY,
                                   photo_refs.GROQ_ALT_KEY)}
        self.grade = unittest.mock.patch.object(
            daily_tens, "grade_path",
            return_value={"grade": 9.0, "subgrades": {}, "severity": {},
                          "measurable": True, "needs_review": False})
        self.grade.start()

    def tearDown(self):
        self.grade.stop()
        for name, value in self.saved.items():
            if value is not None:
                os.environ[name] = value
        shutil.rmtree(self.root, ignore_errors=True)

    def test_a_run_with_no_key_says_so_and_still_writes_the_report(self):
        report = daily_tens.run(day=daily_tens.dt.date(2026, 12, 10), root=self.root)
        self.assertEqual(report["count"], 10)
        self.assertEqual(report["photo_refs"], [])
        self.assertEqual(report["anchors"], {})
        self.assertTrue(report["photo_refs_note"] or report["anchors_note"])
        self.assertIn("picture search key", report["anchors_note"] + report["photo_refs_note"])


if __name__ == "__main__":
    unittest.main()
